"""Android wireless debugging service discovery and endpoint parsing."""

from __future__ import annotations

import asyncio
import ipaddress

from zeroconf import ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

ADB_CONNECT_TYPES = {"_adb._tcp", "_adb-tls-connect._tcp"}
ADB_SERVICE_TYPES = ADB_CONNECT_TYPES | {"_adb-tls-pairing._tcp"}


async def browse_adb_services():
    services = set()

    def receive(zeroconf, service_type, name, state_change):
        if state_change is ServiceStateChange.Removed:
            services.discard((service_type, name))
        else:
            services.add((service_type, name))

    types = sorted(f"{service}.local." for service in ADB_SERVICE_TYPES)
    async with AsyncZeroconf() as mdns:
        browser = AsyncServiceBrowser(mdns.zeroconf, types, handlers=[receive])
        try:
            await asyncio.sleep(0.75)
            found = sorted(services)
            records = await asyncio.gather(
                *(mdns.async_get_service_info(kind, name, timeout=500) for kind, name in found)
            )
        finally:
            await browser.async_cancel()
    return [
        {
            "instance": info.name.removesuffix("." + info.type),
            "type": info.type.removesuffix(".local."),
            "address": f"[{ip}]:{info.port}" if ":" in ip else f"{ip}:{info.port}",
        }
        for info in records
        if info and info.port
        for ip in info.parsed_scoped_addresses()
    ]


def parse_adb_services(stdout):
    services = {}
    for line in stdout.splitlines():
        fields = line.rsplit(maxsplit=2)
        if len(fields) != 3:
            continue
        instance, service_type, address = fields
        service_type = service_type.rstrip(".")
        if service_type not in ADB_SERVICE_TYPES:
            continue
        host, separator, port = address.rpartition(":")
        if not separator or not port.isascii() or not port.isdecimal():
            continue
        if len(port) > 5 or not 0 < int(port) <= 65535:
            continue
        try:
            ip = ipaddress.ip_address(host.removeprefix("[").removesuffix("]"))
        except ValueError:
            continue
        address = f"[{ip}]:{int(port)}" if ip.version == 6 else f"{ip}:{int(port)}"
        key = instance, service_type, address
        services[key] = {"instance": instance, "type": service_type, "address": address}
    return list(services.values())

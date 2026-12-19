from __future__ import annotations

import asyncio
import hashlib
import re
import shlex
import time
import uuid
from pathlib import Path

from .config import Config
from .errors import AridaError
from .mdns import ADB_CONNECT_TYPES, browse_adb_services, parse_adb_services
from .process import CommandResult, Runner
from .state import Store


class ADB:
    def __init__(self, config: Config, runner: Runner, store: Store):
        self.config, self.runner, self.store = config, runner, store
        self.locks: dict[str, asyncio.Lock] = {}
        self.forwards: dict[str, dict] = {}
        self.mdns_lock = asyncio.Lock()
        self.mdns_cache = None
        self.mdns_expires = 0.0

    async def host(self, args, *, timeout=30, **kwargs):
        return await self.runner.run([self.config.adb, *args], timeout=timeout, **kwargs)

    async def devices(self, *, discover=False):
        if discover:
            result, services = await asyncio.gather(
                self.host(["devices", "-l"]), self.mdns_services(optional=True)
            )
        else:
            result, services = await self.host(["devices", "-l"]), []
        addresses_by_serial = {}
        for service in services:
            if service["type"] in ADB_CONNECT_TYPES:
                serial = f"{service['instance']}.{service['type']}"
                addresses_by_serial.setdefault(serial, []).append(service["address"])
        devices = []
        aliases = {}
        for record in self.store.list("device"):
            for endpoint in record["endpoints"]:
                aliases.setdefault(endpoint, record["id"])
        known = set()
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) < 2 or fields[0] in ("List", "*"):
                continue
            serial, state = fields[:2]
            properties = dict(part.split(":", 1) for part in fields[2:] if ":" in part)
            addresses = addresses_by_serial.get(serial.rstrip("."), [])
            devices.append(
                {
                    "id": aliases.get(serial, serial),
                    "endpoint": serial,
                    "state": state,
                    **properties,
                }
            )
            known.update(addresses)
            known.add(serial)
            if addresses:
                devices[-1]["mdns_address"] = addresses[0]
        for service in services:
            address = service["address"]
            if service["type"] in ADB_CONNECT_TYPES and address not in known:
                devices.append(
                    {"id": address, "endpoint": address, "state": "discovered", "mdns": service}
                )
                known.add(address)
        return devices

    async def resolve(self, device_id: str) -> str:
        if not device_id.strip():
            raise AridaError("DEVICE_REQUIRED", "An explicit device_id is required")
        aliases = {x["id"]: x for x in self.store.list("device")}
        if device_id not in aliases:
            return device_id
        online = {d["endpoint"] for d in await self.devices() if d["state"] == "device"}
        for endpoint in aliases[device_id]["endpoints"]:
            if endpoint in online:
                return endpoint
        raise AridaError("DEVICE_OFFLINE", f"No endpoint is online for {device_id}")

    async def bind(self, name: str, endpoints: list[str]):
        if not endpoints or len(set(endpoints)) != len(endpoints):
            raise AridaError("INVALID_ARGUMENT", "Supply distinct endpoints in preferred order")
        boot_ids = []
        for endpoint in endpoints:
            result = await self.shell(endpoint, ["cat", "/proc/sys/kernel/random/boot_id"])
            boot_ids.append(result.stdout.strip())
        if len(set(boot_ids)) != 1 or not boot_ids[0]:
            raise AridaError("DEVICE_MISMATCH", "Endpoints do not identify the same running device")
        record = {"id": name, "endpoints": endpoints}
        self.store.put("device", name, record)
        return record

    async def run(self, endpoint, args, *, timeout=30, **kwargs):
        return await self.host(["-s", endpoint, *args], timeout=timeout, **kwargs)

    async def shell(
        self,
        endpoint: str,
        argv: list[str] | None = None,
        *,
        script: str = "",
        root=False,
        timeout=30,
        **kwargs,
    ):
        command = script if script else shlex.join(argv or [])
        if root:
            command = "su -c " + shlex.quote(command)
        return await self.run(endpoint, ["shell", command], timeout=timeout, **kwargs)

    async def info(self, endpoint):
        result = await self.shell(endpoint, ["getprop"])
        props = dict(re.findall(r"^\[([^\]]+)\]: \[(.*)\]$", result.stdout, re.MULTILINE))
        probes = {}
        for name, args, root in [
            ("root", ["id"], True),
            ("selinux", ["getenforce"], False),
            ("page_size", ["getconf", "PAGESIZE"], False),
            ("boot_id", ["cat", "/proc/sys/kernel/random/boot_id"], False),
        ]:
            try:
                probes[name] = (
                    await self.shell(endpoint, args, root=root, timeout=5)
                ).stdout.strip()
            except AridaError as exc:
                probes[name] = {"error": exc.as_dict()}
        return {
            "endpoint": endpoint,
            "properties": props,
            "probes": probes,
            "hardware_certified": False,
        }

    async def mdns_services(self, *, optional=False):
        async with self.mdns_lock:
            if time.monotonic() >= self.mdns_expires:
                try:
                    self.mdns_cache = await self.discover_mdns()
                except AridaError as exc:
                    self.mdns_cache = exc
                self.mdns_expires = time.monotonic() + 2
            result = self.mdns_cache
        if isinstance(result, AridaError):
            if optional:
                return []
            raise result
        return result["services"] if optional else result

    async def discover_mdns(self):
        try:
            result = await self.host(["mdns", "services"], timeout=2)
        except AridaError as exc:
            result = CommandResult(0, "", str(exc), 0)
        services = parse_adb_services(result.stdout)
        if services:
            return {**result.as_dict(), "services": services, "source": "adb"}
        started = time.monotonic()
        try:
            services = await browse_adb_services()
        except OSError as exc:
            raise AridaError("MDNS_UNAVAILABLE", str(exc), adb=result.stderr.strip()) from exc
        stdout = "\n".join(f"{s['instance']}\t{s['type']}\t{s['address']}" for s in services)
        elapsed = result.elapsed_ms + round((time.monotonic() - started) * 1000)
        return {
            **CommandResult(0, stdout, "", elapsed).as_dict(),
            "services": services,
            "source": "zeroconf",
        }

    async def wireless(self, action, address="", pairing_code=""):
        if action == "discover":
            return await self.mdns_services()
        if not address:
            raise AridaError("INVALID_ARGUMENT", "An address is required")
        if action == "pair":
            args = ["pair", address, pairing_code] if pairing_code else ["pair", address]
        else:
            args = [action, address]
        result = await self.host(args, timeout=20)
        message = (result.stdout + "\n" + result.stderr).strip()
        if any(x in message.lower() for x in ("failed", "cannot connect", "unable")):
            raise AridaError("CONNECTION_FAILED", message)
        self.mdns_expires = 0.0
        return result.as_dict()

    async def forward(self, endpoint: str, remote: str, reverse=False, local="tcp:0"):
        direction = "reverse" if reverse else "forward"
        result = await self.run(endpoint, [direction, "--no-rebind", local, remote])
        if local == "tcp:0":
            local = "tcp:" + result.stdout.strip()
        key = uuid.uuid4().hex
        lease = {
            "id": key,
            "endpoint": endpoint,
            "direction": direction,
            "local": local,
            "remote": remote,
        }
        self.forwards[key] = lease
        return lease

    async def remove_forward(self, key: str):
        lease = self.forwards.get(key)
        if not lease:
            raise AridaError("NOT_FOUND", "No owned forwarding lease with that ID")
        await self.run(lease["endpoint"], [lease["direction"], "--remove", lease["local"]])
        self.forwards.pop(key)
        return {"removed": key}

    async def screenshot(self, endpoint):
        key, path = self.store.artifact_path(".png")
        try:
            await self.run(
                endpoint,
                ["exec-out", "screencap", "-p"],
                output=path,
                output_limit=self.config.artifact_limit,
            )
            return self.store.artifact(key, path, "image/png")
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    async def capture(self, endpoint, argv, suffix, mime, timeout, root=False):
        key, path = self.store.artifact_path(suffix)
        command = shlex.join(argv)
        if root:
            command = "su -c " + shlex.quote(command)
        try:
            await self.run(
                endpoint,
                ["exec-out", command],
                output=path,
                timeout=timeout,
                output_limit=self.config.artifact_limit,
            )
            return self.store.artifact(key, path, mime)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    async def transfer(
        self, endpoint, direction, local_path, remote_path, root=False, verify=False, timeout=600
    ):
        local = Path(local_path).expanduser().resolve()
        staged = local.with_name(f".{local.name}.{uuid.uuid4().hex}.part")
        if direction == "push" and not local.is_file():
            raise AridaError("NOT_FOUND", f"Local file not found: {local}")
        if direction == "pull":
            local.parent.mkdir(parents=True, exist_ok=True)
            if local.exists():
                raise AridaError("ALREADY_EXISTS", f"Destination already exists: {local}")
        try:
            if root and direction == "push":
                temporary = f"/data/local/tmp/arida-{uuid.uuid4().hex}"
                try:
                    await self.run(endpoint, ["push", str(local), temporary], timeout=timeout)
                    await self.shell(
                        endpoint, ["cp", "--", temporary, remote_path], root=True, timeout=timeout
                    )
                finally:
                    try:
                        await self.shell(
                            endpoint, ["rm", "-f", "--", temporary], timeout=5, check=False
                        )
                    except AridaError:
                        pass
            elif root:
                command = "su -c " + shlex.quote(shlex.join(["cat", "--", remote_path]))
                await self.run(
                    endpoint,
                    ["exec-out", command],
                    output=staged,
                    timeout=timeout,
                    output_limit=self.config.artifact_limit,
                )
            else:
                args = (
                    ["push", str(local), remote_path]
                    if direction == "push"
                    else ["pull", remote_path, str(staged)]
                )
                await self.run(endpoint, args, timeout=timeout)
            value = {"direction": direction, "local_path": str(local), "remote_path": remote_path}
            if verify:

                def digest():
                    with (staged if direction == "pull" else local).open("rb") as file:
                        return hashlib.file_digest(file, "sha256").hexdigest()

                local_hash = await asyncio.to_thread(digest)
                remote = await self.shell(endpoint, ["sha256sum", "--", remote_path], root=root)
                if local_hash != remote.stdout.split()[0]:
                    raise AridaError(
                        "CHECKSUM_MISMATCH", "Transferred file checksum does not match"
                    )
                value["sha256"] = local_hash
            if direction == "pull":
                staged.rename(local)
            return value
        finally:
            staged.unlink(missing_ok=True)

    async def log_record(self, endpoint, duration, filters):
        key, path = self.store.artifact_path(".log")
        try:
            await self.run(
                endpoint,
                ["logcat", "-v", "threadtime", *filters],
                output=path,
                timeout=duration,
                output_limit=self.config.artifact_limit,
            )
        except AridaError as exc:
            if exc.code != "TIMEOUT":
                raise
        finally:
            # Retain collected data even when a user cancels the task.
            if path.exists():
                artifact = self.store.artifact(key, path, "text/plain", endpoint=endpoint)
        return artifact

    async def install(self, endpoint, paths, replace=True, grant=False):
        files = [str(Path(p).expanduser().resolve()) for p in paths]
        if not files or any(not Path(p).is_file() for p in files):
            raise AridaError("NOT_FOUND", "Supply one or more existing APK files")
        args = ["install-multiple" if len(files) > 1 else "install"]
        args += ["-r"] if replace else []
        args += ["-g"] if grant else []
        async with self.locks.setdefault(endpoint, asyncio.Lock()):
            result = await self.run(endpoint, args + files, timeout=600)
        if "Failure [" in result.stdout:
            raise AridaError("INSTALL_FAILED", result.stdout.strip())
        return result.as_dict()

    async def record(self, endpoint, duration=30, bitrate=8_000_000):
        tag = "arida-" + uuid.uuid4().hex
        remote, pidfile = f"/data/local/tmp/{tag}.mp4", f"/data/local/tmp/{tag}.pid"
        script = (
            f"screenrecord --time-limit {duration} --bit-rate {bitrate} {remote} & "
            f"p=$!; echo $p > {pidfile}; wait $p"
        )
        completed = False
        try:
            await self.shell(endpoint, script=script, timeout=duration + 20)
            completed = True
            key, path = self.store.artifact_path(".mp4")
            await self.run(endpoint, ["pull", remote, str(path)], timeout=120)
            return self.store.artifact(key, path, "video/mp4")
        finally:
            # Match our unique output path before signalling the remote process.
            cleanup = (
                f"if [ -f {pidfile} ]; then p=$(cat {pidfile}); "
                f"if [ -r /proc/$p/cmdline ] && tr '\\000' ' ' < /proc/$p/cmdline "
                f"| grep -Fq {tag}; then kill -2 $p; fi; fi; rm -f {pidfile}"
            )
            try:
                await self.shell(endpoint, script=cleanup, timeout=5, check=False)
                if completed:
                    await self.shell(endpoint, ["rm", "-f", remote], timeout=5, check=False)
            except AridaError:
                pass

    async def ui_tree(self, endpoint):
        remote = f"/data/local/tmp/arida-ui-{uuid.uuid4().hex}.xml"
        try:
            await self.shell(endpoint, ["uiautomator", "dump", remote])
            result = await self.shell(endpoint, ["cat", remote])
            return result.stdout
        finally:
            await self.shell(endpoint, ["rm", "-f", remote], check=False)

    async def ui_find(self, endpoint, selector, timeout=10, click=False):
        import xml.etree.ElementTree as ET

        deadline = time.monotonic() + timeout
        while True:
            root = ET.fromstring(await self.ui_tree(endpoint))
            matches = [
                dict(n.attrib)
                for n in root.iter("node")
                if all(n.get(k) == v for k, v in selector.items())
            ]
            if matches:
                if click:
                    numbers = list(map(int, re.findall(r"\d+", matches[0].get("bounds", ""))))
                    if len(numbers) != 4:
                        raise AridaError("UI_BOUNDS", "Matched node has no usable bounds")
                    x1, y1, x2, y2 = numbers
                    await self.shell(
                        endpoint, ["input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2)]
                    )
                return matches
            if time.monotonic() >= deadline:
                return []
            await asyncio.sleep(0.3)

    async def close(self):
        for key in list(self.forwards):
            try:
                await self.remove_forward(key)
            except AridaError:
                pass

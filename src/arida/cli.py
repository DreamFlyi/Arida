from __future__ import annotations

import asyncio
import json
import shlex
import sys

from .errors import AridaError
from .service import Service

HELP = """Commands:
  devices                              list USB and wireless ADB endpoints
  discover                             list wireless ADB services found over mDNS
  pair HOST:PORT [PAIRING_CODE]        pair wireless debugging
  connect HOST:PORT                    connect a paired wireless endpoint
  disconnect HOST:PORT                 disconnect a wireless endpoint
  bind NAME SERIAL [IP:PORT]           bind multiple endpoints of one running phone
  select DEVICE_ID                     select a default endpoint for this console
  info [DEVICE_ID]                     show Android version, root and page size
  shell [DEVICE_ID] COMMAND [ARGS...]  run an Android shell command
  root  [DEVICE_ID] COMMAND [ARGS...]  run a root shell command
  frida deploy [DEVICE_ID] [FILE]      deploy the bundled server or FILE
  frida start [DEVICE_ID]              reuse or deploy frida-server, then connect
  frida status [DEVICE_ID]             show managed server status
  frida stop [DEVICE_ID]               stop the managed server
  doctor                               inspect local ADB and Frida versions
  help                                 show this message
  quit                                 exit the console
"""


class Console:
    def __init__(self, service: Service):
        self.service = service
        self.selected = ""

    async def device(self, value="", devices=None):
        target = value or self.selected
        if target:
            return await self.service.adb.resolve(target)
        if devices is None:
            devices = await self.service.adb.devices()
        online = [item for item in devices if item["state"] == "device"]
        if len(online) == 1:
            return online[0]["endpoint"]
        if not online:
            raise AridaError("DEVICE_REQUIRED", "No online device. Connect a phone first.")
        listing = ", ".join(item["id"] for item in online)
        raise AridaError("DEVICE_REQUIRED", f"Select a device: {listing}")

    async def execute(self, line: str):
        args = shlex.split(line)
        if not args:
            return True
        command, rest = args[0].lower(), args[1:]
        if command in ("quit", "exit", "q"):
            return False
        if command in ("help", "?"):
            print(HELP)
        elif command == "devices":
            result = await self.service.adb.devices(discover=True)
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif command == "discover":
            result = await self.service.adb.wireless("discover")
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif command == "pair":
            if not rest:
                print("Usage: pair HOST:PORT [PAIRING_CODE]")
            else:
                result = await self.service.adb.wireless(
                    "pair", rest[0], rest[1] if len(rest) > 1 else ""
                )
                print(json.dumps(result, indent=2, ensure_ascii=False))
                print(
                    "Run devices to check the connection. If needed, run "
                    "connect DEVICE_IP:ADB_PORT (the pairing and connection ports differ)."
                )
        elif command in ("connect", "disconnect"):
            if not rest:
                print(f"Usage: {command} HOST:PORT")
            else:
                result = await self.service.adb.wireless(command, rest[0])
                print(json.dumps(result, indent=2, ensure_ascii=False))
        elif command == "bind":
            if len(rest) < 2:
                print("Usage: bind NAME SERIAL [IP:PORT]")
            else:
                print(
                    json.dumps(
                        await self.service.adb.bind(rest[0], rest[1:]), indent=2, ensure_ascii=False
                    )
                )
        elif command == "select":
            if not rest:
                print("Usage: select DEVICE_ID")
            else:
                self.selected = rest[0]
                print(f"Selected {self.selected}")
        elif command == "info":
            endpoint = await self.device(rest[0] if rest else "")
            print(json.dumps(await self.service.adb.info(endpoint), indent=2, ensure_ascii=False))
        elif command in ("shell", "root"):
            if not rest:
                print(f"Usage: {command} [DEVICE_ID] COMMAND [ARGS...]")
            else:
                devices = await self.service.adb.devices()
                online = {
                    value
                    for d in devices
                    if d["state"] == "device"
                    for value in (d["id"], d["endpoint"])
                }
                device_id, words = (
                    (rest[0], rest[1:])
                    if len(rest) > 1 and rest[0] in online | {self.selected}
                    else ("", rest)
                )
                if not words:
                    print(f"Usage: {command} [DEVICE_ID] COMMAND [ARGS...]")
                else:
                    endpoint = await self.device(device_id, devices)
                    result = await self.service.adb.shell(endpoint, words, root=command == "root")
                    print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
                    if result.stderr:
                        print(result.stderr, file=sys.stderr)
        elif command == "frida":
            if not rest or rest[0] not in {"deploy", "start", "status", "stop"}:
                print("Usage: frida deploy|start|status|stop [DEVICE_ID] [FILE]")
            else:
                action, values = rest[0], rest[1:]
                endpoint = await self.device(values[0] if values else "")
                if action == "deploy":
                    result = await self.service.server_deploy(
                        endpoint, values[1] if len(values) > 1 else ""
                    )
                elif action == "start":
                    result = await self.service.server_start(endpoint)
                elif action == "status":
                    result = await self.service.server_status(endpoint)
                else:
                    result = await self.service.server_stop(endpoint)
                print(json.dumps(result, indent=2, ensure_ascii=False))
        elif command == "doctor":
            print(json.dumps(await self.service.doctor(), indent=2, ensure_ascii=False))
        else:
            print(f"Unknown command: {command}. Type help.")
        return True

    async def run(self):
        print("Arida Android console. Type help for commands.")
        print(f"Bundled Frida server: {self.service.config.frida_server}")
        print("For Wi-Fi: pair IP:PAIR_PORT CODE, then check devices or run discover.")
        try:
            print(json.dumps(await self.service.adb.devices(discover=True), ensure_ascii=False))
        except AridaError as exc:
            print(f"ADB unavailable: {exc}")
        while True:
            try:
                line = await asyncio.to_thread(
                    input, f"arida{(' [' + self.selected + ']') if self.selected else ''}> "
                )
            except (EOFError, KeyboardInterrupt):
                print()
                break
            try:
                if not await self.execute(line):
                    break
            except (AridaError, OSError, ValueError) as exc:
                message = exc.as_dict() if isinstance(exc, AridaError) else str(exc)
                print(f"Error: {message}", file=sys.stderr)
        await self.service.close()

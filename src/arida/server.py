from __future__ import annotations

import asyncio
import base64
import functools
import json
import shlex
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent
from pydantic import Field

from .config import Config
from .errors import AridaError
from .service import Service

Seconds = Annotated[float, Field(gt=0, le=86400)]
Port = Annotated[int, Field(ge=1, le=65535)]
Limit = Annotated[int, Field(ge=1, le=1000)]


def create_server(config: Config | None = None, *, port=8765) -> FastMCP:
    service: Service | None = None

    @asynccontextmanager
    async def lifespan(server):
        nonlocal service
        service = Service(config)
        try:
            yield service
        finally:
            await service.close()
            service = None

    mcp = FastMCP(
        "Arida",
        lifespan=lifespan,
        host="127.0.0.1",
        port=port,
        instructions="ADB and Frida for rooted Android. Always select device_id explicitly. "
        "Long operations return task IDs. Read events by cursor. After a lost Frida worker, "
        "disconnect and reconnect; old session/script handles are invalid.",
    )

    def s() -> Service:
        if service is None:
            raise RuntimeError("Service is not running")
        return service

    def tool(fn):
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            request_id = uuid.uuid4().hex
            started = time.monotonic()
            try:
                data = await fn(*args, **kwargs)
                payload = {"ok": True, "request_id": request_id, "data": data}
                failed = False
            except Exception as exc:
                error = (
                    exc.as_dict()
                    if isinstance(exc, AridaError)
                    else {"code": type(exc).__name__, "message": str(exc)}
                )
                payload = {"ok": False, "request_id": request_id, "error": error}
                failed = True
            payload["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(payload))],
                structuredContent=payload,
                isError=failed,
            )

        # The SDK validates arguments using the original signature via __wrapped__.
        mcp.add_tool(wrapped, structured_output=False)
        return fn

    @tool
    async def doctor() -> dict:
        """Report local ADB/Frida versions and configuration without contacting a phone."""
        return await s().doctor()

    @tool
    async def device_list() -> list:
        """List connected ADB endpoints and mDNS services awaiting a connection."""
        return await s().adb.devices(discover=True)

    @tool
    async def device_info(device_id: str) -> dict:
        """Read Android properties, root access, SELinux, page size and boot identity."""
        return await s().adb.info(await s().adb.resolve(device_id))

    @tool
    async def device_bind(name: str, endpoints: list[str]) -> dict:
        """Bind USB/Wi-Fi endpoints of the same booted phone; order determines preference."""
        return await s().adb.bind(name, endpoints)

    @tool
    async def device_wireless(
        action: Literal["pair", "connect", "disconnect", "discover"],
        address: str = "",
        pairing_code: str = "",
    ) -> dict:
        """Discover mDNS services, or pair, connect or disconnect a specific host:port."""
        return await s().adb.wireless(action, address, pairing_code)

    @tool
    async def adb_command(
        device_id: str, arguments: list[str], timeout: Seconds = 30, background: bool = False
    ) -> dict:
        """Execute a device-scoped adb command, including reboot, root, tcpip and bugreport.

        Global server commands and device-selection flags are not accepted here.
        """
        if (
            not arguments
            or arguments[0].startswith("-")
            or arguments[0]
            in {"kill-server", "start-server", "server", "devices", "connect", "disconnect", "pair"}
        ):
            raise AridaError("INVALID_ARGUMENT", "Supply a device-scoped adb command")
        endpoint = await s().adb.resolve(device_id)

        async def execute():
            return (await s().adb.run(endpoint, arguments, timeout=timeout)).as_dict()

        return s().tasks.start("adb.command", execute, endpoint) if background else await execute()

    @tool
    async def adb_shell(
        device_id: str,
        argv: list[str],
        root: bool = False,
        timeout: Seconds = 30,
        background: bool = False,
    ) -> dict:
        """Execute an Android command with individually quoted arguments."""
        endpoint = await s().adb.resolve(device_id)

        async def execute():
            return (await s().adb.shell(endpoint, argv, root=root, timeout=timeout)).as_dict()

        return s().tasks.start("adb.shell", execute, endpoint) if background else await execute()

    @tool
    async def adb_script(
        device_id: str,
        script: str,
        root: bool = False,
        timeout: Seconds = 30,
        background: bool = False,
    ) -> dict:
        """Execute an intentional Android shell script, including pipes/redirection.

        Cancellation stops the local adb client; scripts must manage remote descendants.
        """
        endpoint = await s().adb.resolve(device_id)

        async def execute():
            return (
                await s().adb.shell(endpoint, script=script, root=root, timeout=timeout)
            ).as_dict()

        return s().tasks.start("adb.script", execute, endpoint) if background else await execute()

    @tool
    async def port_forward(
        device_id: str, remote: str, local: str = "tcp:0", reverse: bool = False
    ) -> dict:
        """Create an owned ADB forward/reverse mapping; tcp:0 allocates an available local port."""
        return await s().adb.forward(await s().adb.resolve(device_id), remote, reverse, local)

    @tool
    async def port_release(lease_id: str) -> dict:
        """Remove a forwarding mapping created by this service."""
        return await s().adb.remove_forward(lease_id)

    @tool
    async def app_install(
        device_id: str, apk_paths: list[str], replace: bool = True, grant_permissions: bool = False
    ) -> dict:
        """Install one APK or a split APK set. Returns a cancellable task."""
        endpoint = await s().adb.resolve(device_id)
        return s().tasks.start(
            "app.install",
            lambda: s().adb.install(endpoint, apk_paths, replace, grant_permissions),
            endpoint,
        )

    @tool
    async def app_manage(
        device_id: str,
        action: Literal[
            "list", "info", "paths", "start", "stop", "clear", "uninstall", "enable", "disable"
        ],
        package: str = "",
        component: str = "",
    ) -> dict:
        """List, inspect or change an application. clear/uninstall remove application data."""
        endpoint = await s().adb.resolve(device_id)
        if action != "list" and not package:
            raise AridaError("INVALID_ARGUMENT", "package is required")
        commands = {
            "list": ["pm", "list", "packages", "-f"],
            "info": ["dumpsys", "package", package],
            "paths": ["pm", "path", package],
            "stop": ["am", "force-stop", package],
            "clear": ["pm", "clear", package],
            "enable": ["pm", "enable", package],
            "disable": ["pm", "disable-user", "--user", "0", package],
            "start": (
                ["am", "start", "-n", component]
                if component
                else ["monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"]
            ),
        }
        if action == "uninstall":
            return (await s().adb.run(endpoint, ["uninstall", package], timeout=120)).as_dict()
        return (await s().adb.shell(endpoint, commands[action])).as_dict()

    @tool
    async def file_transfer(
        device_id: str,
        direction: Literal["push", "pull"],
        local_path: str,
        remote_path: str,
        root: bool = False,
        verify: bool = False,
        timeout: Seconds = 600,
    ) -> dict:
        """Transfer a file with optional root access and SHA-256 verification. Returns a task."""
        endpoint = await s().adb.resolve(device_id)
        return s().tasks.start(
            "file." + direction,
            lambda: s().adb.transfer(
                endpoint, direction, local_path, remote_path, root, verify, timeout
            ),
            endpoint,
        )

    @tool
    async def file_manage(
        device_id: str,
        action: Literal["list", "stat", "read", "mkdir", "move", "copy", "delete"],
        path: str,
        destination: str = "",
        root: bool = False,
    ) -> dict:
        """Manage remote files. read is bounded text; use capture for binary/large files."""
        commands = {
            "list": ["ls", "-la", "--", path],
            "stat": ["stat", "--", path],
            "read": ["head", "-c", str(s().config.output_limit), "--", path],
            "mkdir": ["mkdir", "-p", "--", path],
            "move": ["mv", "--", path, destination],
            "copy": ["cp", "-R", "--", path, destination],
            "delete": ["rm", "-r", "--", path],
        }
        if action in ("move", "copy") and not destination:
            raise AridaError("INVALID_ARGUMENT", "destination is required")
        return (
            await s().adb.shell(await s().adb.resolve(device_id), commands[action], root=root)
        ).as_dict()

    @tool
    async def file_write(
        device_id: str, path: str, data_base64: str, root: bool = False, append: bool = False
    ) -> dict:
        """Write binary or UTF-8 bytes supplied as base64 to a remote file."""
        data = base64.b64decode(data_base64, validate=True)
        operator = ">>" if append else ">"
        return (
            await s().adb.shell(
                await s().adb.resolve(device_id),
                script=f"cat {operator} {shlex.quote(path)}",
                root=root,
                stdin=data,
            )
        ).as_dict()

    @tool
    async def capture(
        device_id: str,
        argv: list[str],
        root: bool = False,
        suffix: Literal[".bin", ".txt", ".json", ".tar", ".perfetto-trace"] = ".bin",
        timeout: Seconds = 60,
    ) -> dict:
        """Stream exec-out bytes to an artifact, including root files and tar archives."""
        endpoint = await s().adb.resolve(device_id)
        return s().tasks.start(
            "capture",
            lambda: s().adb.capture(
                endpoint, argv, suffix, "application/octet-stream", timeout, root
            ),
            endpoint,
        )

    @tool
    async def screenshot(device_id: str) -> dict:
        """Capture a PNG to a local artifact; retrieve using artifact_read."""
        return await s().adb.screenshot(await s().adb.resolve(device_id))

    @tool
    async def screen_record(
        device_id: str,
        duration: Annotated[int, Field(ge=1, le=180)] = 30,
        bitrate: Annotated[int, Field(ge=100000, le=100000000)] = 8000000,
    ) -> dict:
        """Record an MP4 as a task. Cancellation signals the owned remote recording process."""
        endpoint = await s().adb.resolve(device_id)
        return s().tasks.start(
            "screen.record", lambda: s().adb.record(endpoint, duration, bitrate), endpoint
        )

    @tool
    async def input_event(
        device_id: str, action: Literal["tap", "swipe", "keyevent", "text"], values: list[str]
    ) -> dict:
        """Send input arguments: tap [x,y], swipe [x1,y1,x2,y2,ms], keyevent [code], text [text].

        Android input text supports limited characters. For Unicode use ui_text with a helper.
        """
        if action == "text":
            values = [x.replace(" ", "%s") for x in values]
        return (
            await s().adb.shell(await s().adb.resolve(device_id), ["input", action, *values])
        ).as_dict()

    @tool
    async def ui_query(
        device_id: str,
        selector: dict[str, str] | None = None,
        click: bool = False,
        timeout: Seconds = 10,
    ) -> dict:
        """Return UI XML or match exact Android node attributes (text, resource-id, class).

        With click=True click the first match. An empty selector never performs a click.
        """
        endpoint = await s().adb.resolve(device_id)
        if not selector:
            if click:
                raise AridaError("INVALID_ARGUMENT", "A selector is required for clicking")
            return {"xml": await s().adb.ui_tree(endpoint)}
        return {"nodes": await s().adb.ui_find(endpoint, selector, timeout, click)}

    @tool
    async def ui_text(
        device_id: str, text: str, ime: str = "com.android.adbkeyboard/.AdbIME"
    ) -> dict:
        """Type Unicode using an installed ADBKeyboard-compatible IME; restore the previous IME."""
        endpoint = await s().adb.resolve(device_id)
        old = (
            await s().adb.shell(endpoint, ["settings", "get", "secure", "default_input_method"])
        ).stdout.strip()
        try:
            await s().adb.shell(endpoint, ["ime", "enable", ime])
            await s().adb.shell(endpoint, ["ime", "set", ime])
            data = base64.b64encode(text.encode()).decode()
            return (
                await s().adb.shell(
                    endpoint, ["am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", data]
                )
            ).as_dict()
        finally:
            if old and old != "null":
                await s().adb.shell(endpoint, ["ime", "set", old], check=False)

    @tool
    async def logcat(
        device_id: str,
        lines: Annotated[int, Field(ge=1, le=10000)] = 500,
        filters: list[str] | None = None,
        pid: int | None = None,
    ) -> dict:
        """Read a bounded logcat snapshot, optionally filtering by PID and tag priorities."""
        args = ["logcat", "-d", "-t", str(lines), "-v", "threadtime"]
        if pid is not None:
            args += ["--pid", str(pid)]
        return (
            await s().adb.run(await s().adb.resolve(device_id), args + (filters or []))
        ).as_dict()

    @tool
    async def logcat_record(
        device_id: str, duration: Seconds = 60, filters: list[str] | None = None
    ) -> dict:
        """Collect logcat to an artifact as a task. Cancellation preserves already captured data."""
        endpoint = await s().adb.resolve(device_id)
        return s().tasks.start(
            "logcat.record", lambda: s().adb.log_record(endpoint, duration, filters or []), endpoint
        )

    @tool
    async def system_info(
        device_id: str,
        section: Literal[
            "battery", "memory", "cpu", "storage", "network", "activity", "window", "processes"
        ],
    ) -> dict:
        """Read common system diagnostics."""
        args = {
            "battery": ["dumpsys", "battery"],
            "memory": ["cat", "/proc/meminfo"],
            "cpu": ["top", "-b", "-n", "1"],
            "storage": ["df", "-k"],
            "network": ["ip", "addr"],
            "activity": ["dumpsys", "activity"],
            "window": ["dumpsys", "window"],
            "processes": ["ps", "-A"],
        }
        return (await s().adb.shell(await s().adb.resolve(device_id), args[section])).as_dict()

    @tool
    async def frida_server(
        device_id: str,
        action: Literal["deploy", "start", "stop", "status"],
        local_path: str = "",
        port: Port = 27042,
    ) -> dict:
        """Start by reusing a matching device server or deploying the configured binary."""
        endpoint = await s().adb.resolve(device_id)
        if action == "deploy":
            return await s().server_deploy(endpoint, local_path)
        if action == "start":
            return await s().server_start(endpoint, port)
        if action == "stop":
            return await s().server_stop(endpoint)
        return await s().server_status(endpoint)

    @tool
    async def frida_connect(device_id: str, port: Port = 27042, disconnect: bool = False) -> dict:
        """Connect Frida over ADB. Disconnect invalidates this endpoint's handles."""
        endpoint = await s().adb.resolve(device_id)
        return (
            await s().frida.disconnect(endpoint)
            if disconnect
            else await s().frida.connect(endpoint, port)
        )

    @tool
    async def workflow_instrument(
        device_id: str, package: str, source: str = "", apk_paths: list[str] | None = None
    ) -> dict:
        """Optionally install, spawn, attach, load a script/agent and resume. Returns a task."""
        endpoint = await s().adb.resolve(device_id)
        return s().tasks.start(
            "workflow.instrument",
            lambda: s().instrument(endpoint, package, source, apk_paths),
            endpoint,
        )

    @tool
    async def frida_processes(
        device_id: str,
        applications: bool = False,
        scope: Literal["minimal", "metadata", "full"] = "minimal",
    ) -> list:
        """Enumerate processes or applications through Frida."""
        return await s().frida.call(
            await s().adb.resolve(device_id),
            "applications" if applications else "processes",
            {"scope": scope},
        )

    @tool
    async def frida_spawn(
        device_id: str, program: str, resume_after: Annotated[int, Field(ge=1, le=300)] = 30
    ) -> dict:
        """Spawn a suspended application; auto-resume after the lease to avoid leaving it frozen."""
        return await s().frida.call(
            await s().adb.resolve(device_id),
            "spawn",
            {"program": program, "resume_after": resume_after},
        )

    @tool
    async def frida_process(
        device_id: str, pid: int, action: Literal["attach", "resume", "kill"]
    ) -> dict:
        """Attach to, resume or terminate a process. Attach returns a managed session_id."""
        return await s().frida.call(await s().adb.resolve(device_id), action, {"pid": pid})

    @tool
    async def frida_sessions(device_id: str, detach_session: str = "") -> dict:
        """List sessions, or explicitly detach one session and its scripts."""
        endpoint = await s().adb.resolve(device_id)
        if detach_session:
            return await s().frida.call(endpoint, "detach", {"session_id": detach_session})
        return {"sessions": await s().frida.call(endpoint, "sessions")}

    @tool
    async def frida_gating(
        device_id: str,
        enabled: bool,
        session_id: str = "",
        duration: Annotated[int, Field(ge=1, le=300)] = 30,
    ) -> dict:
        """Lease spawn gating, or child gating for a session. Lease expiry disables gating."""
        return await s().frida.call(
            await s().adb.resolve(device_id),
            "gating",
            {"enabled": enabled, "session_id": session_id, "duration": duration},
        )

    @tool
    async def frida_pending(device_id: str) -> dict:
        """List pending spawned and child processes that can be attached to or resumed."""
        return await s().frida.call(await s().adb.resolve(device_id), "pending")

    @tool
    async def frida_script_load(
        device_id: str,
        session_id: str,
        source: str = "",
        file_path: str = "",
        name: str = "user",
        java_bridge: bool = True,
        runtime: Literal["qjs", "v8"] = "qjs",
    ) -> dict:
        """Load persistent JS from source or a UTF-8 file, with optional bundled Java bridge."""
        if file_path:
            source = Path(file_path).read_text(encoding="utf-8")
        if not source:
            raise AridaError("INVALID_ARGUMENT", "source or file_path is required")
        return await s().frida.call(
            await s().adb.resolve(device_id),
            "load",
            {
                "session_id": session_id,
                "source": source,
                "name": name,
                "java_bridge": java_bridge,
                "runtime": runtime,
            },
        )

    @tool
    async def frida_script_unload(device_id: str, script_id: str) -> dict:
        """Unload a script and remove its hooks."""
        return await s().frida.call(
            await s().adb.resolve(device_id), "unload", {"script_id": script_id}
        )

    @tool
    async def frida_rpc(
        device_id: str, script_id: str, method: str, args: list | None = None, timeout: Seconds = 30
    ) -> dict:
        """Call an exact exported RPC name and await its Promise. Binary results use base64."""
        result = await s().frida.call(
            await s().adb.resolve(device_id),
            "rpc",
            {"script_id": script_id, "method": method, "args": args or []},
            timeout,
        )
        return {"result": result}

    @tool
    async def frida_post(
        device_id: str, script_id: str, message: dict, data_base64: str = ""
    ) -> dict:
        """Post a message and optional binary data to a script's recv handler."""
        return await s().frida.call(
            await s().adb.resolve(device_id),
            "post",
            {"script_id": script_id, "message": message, "data_base64": data_base64},
        )

    @tool
    async def frida_agent_load(device_id: str, session_id: str) -> dict:
        """Load the inspection agent for Java, Native, memory, hooks and Stalker RPCs."""
        return await s().frida.load_agent(await s().adb.resolve(device_id), session_id)

    @tool
    async def frida_exports(device_id: str, script_id: str) -> dict:
        """Discover available RPC method names on a loaded script."""
        return {
            "exports": await s().frida.call(
                await s().adb.resolve(device_id), "exports", {"script_id": script_id}
            )
        }

    @tool
    async def event_read(
        cursor: Annotated[int, Field(ge=0)] = 0,
        limit: Limit = 100,
        source: str = "",
        wait_seconds: Annotated[float, Field(ge=0, le=20)] = 0,
    ) -> dict:
        """Read Frida/task events without deleting them. Preserve next_cursor between reads."""
        deadline = time.monotonic() + wait_seconds
        while True:
            result = s().events.read(cursor, limit, source)
            if result["events"] or time.monotonic() >= deadline:
                return result
            await asyncio.sleep(0.1)

    @tool
    async def task_get(task_id: str = "", limit: Limit = 50) -> dict:
        """Get a task result or list recent tasks. Results survive service restarts."""
        return (
            s().store.get("task", task_id) if task_id else {"tasks": s().store.list("task")[:limit]}
        )

    @tool
    async def task_cancel(task_id: str) -> dict:
        """Cancel a task and wait for its local cleanup to complete."""
        return await s().tasks.cancel(task_id)

    @tool
    async def artifact_read(
        artifact_id: str,
        offset: Annotated[int, Field(ge=0)] = 0,
        length: Annotated[int, Field(ge=1, le=1048576)] = 65536,
    ) -> dict:
        """Read an artifact in base64 chunks; local clients may also use its absolute path."""
        return s().read_artifact(artifact_id, offset, length)

    @tool
    async def artifact_list(limit: Limit = 50) -> dict:
        """List recent captured artifacts."""
        return {"artifacts": s().store.list("artifact")[:limit]}

    @tool
    async def artifact_delete(artifact_id: str) -> dict:
        """Delete a captured artifact and its index entry to release disk space."""
        return s().delete_artifact(artifact_id)

    @tool
    async def diagnostics_export() -> dict:
        """Export local diagnostic information and recent task states to a JSON artifact."""
        return s().export_diagnostics(await s().doctor())

    @mcp.resource("arida://artifacts/{artifact_id}")
    async def artifact_metadata(artifact_id: str) -> str:
        """Artifact metadata; use artifact_read for bounded binary retrieval."""
        return json.dumps(s().store.get("artifact", artifact_id))

    @mcp.resource("arida://agent/api")
    def agent_api() -> str:
        """Built-in inspection agent RPC signatures and examples."""
        from importlib.resources import files

        return files("arida").joinpath("agents", "API.md").read_text("utf-8")

    return mcp

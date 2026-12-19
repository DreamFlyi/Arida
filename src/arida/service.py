from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.metadata
import json
import logging
import os
import re
import shlex
import uuid
from contextlib import suppress
from pathlib import Path

from .adb import ADB
from .config import Config
from .errors import AridaError
from .frida import Frida
from .process import Runner
from .state import Events, Store, Tasks

log = logging.getLogger(__name__)
SERVER_PREFIX = "/data/local/tmp/arida-frida-"


class Service:
    def __init__(self, config: Config | None = None):
        self.config = config or Config()
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.lease = (self.config.data_dir / "service.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self.lease.seek(0, os.SEEK_END)
                if self.lease.tell() == 0:
                    self.lease.write(b"\0")
                    self.lease.flush()
                self.lease.seek(0)
                msvcrt.locking(self.lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lease.close()
            base = self.config.data_dir
            self.config.data_dir = base / "instances" / f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
            self.config.data_dir.mkdir(parents=True, exist_ok=True)
            log.info("Data directory is in use; using an isolated instance directory")
            self.lease = (self.config.data_dir / "service.lock").open("a+b")
            if os.name == "nt":
                import msvcrt

                self.lease.write(b"\0")
                self.lease.flush()
                self.lease.seek(0)
                msvcrt.locking(self.lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.store = Store(self.config.data_dir)
        self.events = Events(self.config.event_capacity, self.config.event_bytes)
        self.runner = Runner(self.config.output_limit, self.config.concurrency)
        self.adb = ADB(self.config, self.runner, self.store)
        self.frida = Frida(self.adb, self.events)
        self.tasks = Tasks(self.store, self.events, self.config.max_tasks)
        self.server_locks: dict[str, asyncio.Lock] = {}

    async def doctor(self):
        server = self.config.frida_server
        result = {
            "version": importlib.metadata.version("arida-mcp"),
            "frida": importlib.metadata.version("frida"),
            "data_dir": str(self.config.data_dir.resolve()),
            "frida_server": {
                "path": str(server),
                "exists": server.is_file(),
                "size": server.stat().st_size if server.is_file() else 0,
            },
            "device_tests": "not_run",
        }
        try:
            result["adb"] = (await self.adb.host(["version"], timeout=5)).as_dict()
        except AridaError as exc:
            result["adb"] = {"error": exc.as_dict()}
        return result

    async def server_deploy(self, endpoint, local_path):
        async with self.server_locks.setdefault(endpoint, asyncio.Lock()):
            try:
                previous = await self.server_status(endpoint)
            except AridaError as exc:
                if exc.code != "FRIDA_SERVER_NOT_DEPLOYED":
                    raise
            else:
                if previous["running"]:
                    raise AridaError("RESOURCE_BUSY", "Stop the managed server before replacing it")
            source = Path(local_path).expanduser() if local_path else self.config.frida_server
            return await self._deploy_server(endpoint, source)

    @staticmethod
    async def _server_digest(source: Path):
        def checksum():
            try:
                with source.open("rb") as stream:
                    return hashlib.file_digest(stream, "sha256").hexdigest()
            except (FileNotFoundError, IsADirectoryError) as exc:
                raise AridaError(
                    "NOT_FOUND", "Supply the uncompressed Android frida-server executable"
                ) from exc

        return await asyncio.to_thread(checksum)

    @staticmethod
    def _server_record(endpoint: str, digest: str, version: str):
        return {
            "endpoint": endpoint,
            "path": SERVER_PREFIX + digest[:16],
            "version": version,
            "sha256": digest,
        }

    async def _verify_remote_server(self, endpoint, record):
        remote = shlex.quote(record["path"])
        result = await self.adb.shell(
            endpoint,
            script=f"if [ -f {remote} ] && [ -x {remote} ]; then sha256sum {remote}; fi",
            root=True,
        )
        return result.stdout.split(maxsplit=1)[:1] == [record["sha256"]]

    async def _deploy_server(self, endpoint, source):
        source = source.resolve()
        digest = await self._server_digest(source)
        expected = importlib.metadata.version("frida")
        record = self._server_record(endpoint, digest, expected)
        remote = record["path"]
        if await self._verify_remote_server(endpoint, record):
            await self._check_server_version(endpoint, remote, expected)
        else:
            staging = remote + ".part-" + uuid.uuid4().hex
            try:
                await self.adb.run(endpoint, ["push", str(source), staging], timeout=180)
                checksum = await self.adb.shell(endpoint, ["sha256sum", staging], root=True)
                if checksum.stdout.split(maxsplit=1)[:1] != [digest]:
                    raise AridaError("FRIDA_CHECKSUM_MISMATCH", "Uploaded server checksum differs")
                await self.adb.shell(endpoint, ["chmod", "755", staging], root=True)
                await self._check_server_version(endpoint, staging, expected)
                await self.adb.shell(endpoint, ["mv", "-f", staging, remote], root=True)
            except BaseException:
                with suppress(AridaError):
                    await self.adb.shell(endpoint, ["rm", "-f", staging], root=True, timeout=5)
                raise
        self._save_server(record)
        return record

    async def _check_server_version(self, endpoint, path, expected):
        result = await self.adb.shell(endpoint, [path, "--version"], root=True)
        actual = result.stdout.strip()
        if actual != expected:
            raise AridaError(
                "FRIDA_VERSION_MISMATCH",
                "Server and Python binding versions differ",
                expected=expected,
                actual=actual,
                remote_path=path,
            )

    async def _server_process(self, endpoint, record):
        path = shlex.quote(record["path"])
        pid, port = record.get("pid"), record.get("port")
        cached = ""
        if isinstance(pid, int) and pid > 1 and isinstance(port, int) and 0 < port <= 65535:
            cached = (
                f'if [ "$(readlink /proc/{pid}/exe)" = {path} ]; then '
                f"printf '%s %s\\n' {pid} {port}; exit; fi; "
            )
        # Recover a launch made from another ADB transport or Arida instance.
        scan = f"""\
processes=$(ps -A -o PID,ARGS) || exit
printf '%s\\n' "$processes" | awk -v path={path} '
    $2 == path && $3 == "-l" && $4 ~ /^127[.]0[.]0[.]1:[0-9]+$/ {{ print $1, substr($4, 11) }}
' | while read -r pid port; do
    [ "$(readlink "/proc/$pid/exe")" = {path} ] || continue
    printf '%s %s\\n' "$pid" "$port"
    break
done
"""
        result = await self.adb.shell(endpoint, script=cached + scan, root=True)
        fields = result.stdout.split()
        if len(fields) == 2 and all(re.fullmatch(r"[0-9]+", field) for field in fields):
            pid, port = map(int, fields)
            if pid > 1 and 0 < port <= 65535:
                return {"pid": pid, "port": port, "running": True}
        return {"running": False}

    async def server_status(self, endpoint):
        expected = importlib.metadata.version("frida")
        candidates = self.store.list("server")
        candidates.sort(key=lambda record: record["endpoint"] != endpoint)
        seen = set()
        for candidate in candidates:
            digest = candidate.get("sha256", "")
            if (
                digest in seen
                or candidate["version"] != expected
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
            ):
                continue
            seen.add(digest)
            record = self._server_record(endpoint, digest, expected)
            process = None
            if candidate["endpoint"] == endpoint and candidate.get("pid"):
                process = await self._server_process(endpoint, {**candidate, **record})
                if process["running"]:
                    return {**record, **process}
            if await self._verify_remote_server(endpoint, record):
                return {**record, **(process or await self._server_process(endpoint, record))}

        # The bundle also identifies a previous deployment when the local database is empty.
        source = self.config.frida_server
        if source.is_file():
            digest = await self._server_digest(source)
            record = self._server_record(endpoint, digest, expected)
            if digest not in seen and await self._verify_remote_server(endpoint, record):
                await self._check_server_version(endpoint, record["path"], expected)
                return {**record, **await self._server_process(endpoint, record)}
        raise AridaError(
            "FRIDA_SERVER_NOT_DEPLOYED", "No matching Arida frida-server on the device"
        )

    async def server_start(self, endpoint, port=27042):
        if not isinstance(port, int) or not 0 < port <= 65535:
            raise AridaError("INVALID_ARGUMENT", "Frida port must be between 1 and 65535")
        async with self.server_locks.setdefault(endpoint, asyncio.Lock()):
            return await self._start_server(endpoint, port)

    async def _start_server(self, endpoint, port):
        try:
            record = await self.server_status(endpoint)
        except AridaError as exc:
            if exc.code != "FRIDA_SERVER_NOT_DEPLOYED":
                raise
            record = await self._deploy_server(endpoint, self.config.frida_server)
        if record.get("running"):
            self._save_server(record)
            return {**record, "connection": await self.frida.connect(endpoint, record["port"])}

        await self.frida.disconnect(endpoint)
        remote = shlex.quote(record["path"])
        script = f"nohup {remote} -l 127.0.0.1:{port} >{remote}.log 2>&1 </dev/null & echo $!"
        result = await self.adb.shell(endpoint, script=script, root=True)
        pid = result.stdout.strip().splitlines()[-1:]
        if not pid or not re.fullmatch(r"[0-9]+", pid[0]) or int(pid[0]) <= 1:
            raise AridaError("SERVER_START_FAILED", "Android did not return a valid server PID")
        record.update(pid=int(pid[0]), port=port)
        self._save_server(record)
        try:
            connection = await self.frida.connect(endpoint, port, wait_for_server=10)
            process = await self._server_process(endpoint, record)
            if not process["running"] or process["port"] != port:
                await self.frida.disconnect(endpoint)
                raise AridaError("FRIDA_SERVER_EXITED", "The managed Frida Server did not stay up")
        except AridaError as exc:
            details = ""
            with suppress(AridaError):
                result = await self.adb.shell(
                    endpoint,
                    ["tail", "-c", "8192", record["path"] + ".log"],
                    root=True,
                    timeout=3,
                )
                details = result.stdout.strip()
            raise AridaError(
                "SERVER_START_FAILED", details or str(exc), cause=exc.as_dict()
            ) from exc
        return {**record, **process, "connection": connection}

    def _save_server(self, record):
        self.store.put(
            "server",
            record["endpoint"],
            {key: value for key, value in record.items() if key != "running"},
        )

    async def server_stop(self, endpoint):
        async with self.server_locks.setdefault(endpoint, asyncio.Lock()):
            record = await self.server_status(endpoint)
            await self.frida.disconnect(endpoint)
            if record["running"]:
                pid = record["pid"]
                path = shlex.quote(record["path"])
                script = f'if [ "$(readlink /proc/{pid}/exe)" = {path} ]; then kill -TERM {pid}; fi'
                await self.adb.shell(endpoint, script=script, root=True)
            record.pop("pid", None)
            self._save_server(record)
            return {"stopped": endpoint}

    async def instrument(self, endpoint, package, source="", apk_paths=None):
        if apk_paths:
            await self.adb.install(endpoint, apk_paths)
        spawned = await self.frida.call(endpoint, "spawn", {"program": package, "resume_after": 60})
        session = None
        try:
            session = await self.frida.call(endpoint, "attach", {"pid": spawned["pid"]})
            if source:
                script = await self.frida.call(
                    endpoint,
                    "load",
                    {"session_id": session["session_id"], "source": source, "name": "workflow"},
                )
            else:
                script = await self.frida.load_agent(endpoint, session["session_id"])
            await self.frida.call(endpoint, "resume", {"pid": spawned["pid"]})
            return {"endpoint": endpoint, "pid": spawned["pid"], **session, **script}
        except BaseException:
            try:
                if session:
                    await self.frida.call(endpoint, "detach", session, timeout=5)
                await self.frida.call(endpoint, "resume", {"pid": spawned["pid"]}, timeout=5)
            except (AridaError, OSError):
                pass
            raise

    def delete_artifact(self, key):
        record = self.store.get("artifact", key)
        Path(record["path"]).unlink(missing_ok=True)
        self.store.db.execute("DELETE FROM records WHERE kind='artifact' AND id=?", (key,))
        self.store.db.commit()
        return {"deleted": key}

    def read_artifact(self, key, offset=0, length=65536):
        record = self.store.get("artifact", key)
        with Path(record["path"]).open("rb") as file:
            file.seek(offset)
            data = file.read(length)
        return {
            "artifact": record,
            "offset": offset,
            "data_base64": base64.b64encode(data).decode(),
            "next_offset": offset + len(data),
            "eof": offset + len(data) >= record["size"],
        }

    async def close(self):
        await self.tasks.close()
        try:
            await self.frida.close()
            await self.adb.close()
        finally:
            self.store.close()
            self.lease.close()

    def export_diagnostics(self, doctor):
        key, path = self.store.artifact_path(".json")
        path.write_text(
            json.dumps({"doctor": doctor, "tasks": self.store.list("task")[:50]}, indent=2),
            encoding="utf-8",
        )
        return self.store.artifact(key, path, "application/json")

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from importlib.resources import files

from .adb import ADB
from .errors import AridaError
from .process import terminate_tree
from .state import Events
from .windows import ProcessJob

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, address: str, source: str, events: Events):
        self.address, self.source, self.events = address, source, events
        self.process = None
        self.reader = None
        self.stderr = None
        self.pending = {}
        self.lock = asyncio.Lock()
        self.job = None
        self.monitor = None

    async def start(self):
        args = (
            [sys.executable, "--worker", self.address]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "arida", "--worker", self.address]
        )
        options = (
            {"creationflags": subprocess.CREATE_NO_WINDOW}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        self.process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4 * 1024 * 1024,
            **options,
        )
        try:
            self.job = ProcessJob(self.process.pid)
        except BaseException:
            await terminate_tree(self.process)
            raise
        self.monitor = asyncio.create_task(self.reap_helpers())
        self.reader = asyncio.create_task(self.read())
        self.stderr = asyncio.create_task(self.read_errors())

    async def reap_helpers(self):
        while self.process.returncode is None:
            await asyncio.sleep(0.1)
        self.job.close()

    async def read_errors(self):
        while chunk := await self.process.stderr.read(8192):
            log.warning("Frida worker %s: %s", self.source, chunk.decode("utf-8", "replace"))

    async def read(self):
        try:
            while line := await self.process.stdout.readline():
                message = json.loads(line)
                if "event" in message:
                    self.events.put(message["event"], message, self.source)
                else:
                    future = self.pending.pop(message.get("id"), None)
                    if future and not future.done():
                        future.set_result(message)
        except (ValueError, OSError) as exc:
            log.error("Frida worker protocol failed: %s", exc)
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(AridaError("WORKER_LOST", "Frida worker exited"))
            self.pending.clear()
            self.events.put("worker.exited", {"sessions_invalidated": True}, self.source)

    async def call(self, operation, params=None, timeout=30):
        async with self.lock:
            if self.process is None:
                await self.start()
            if self.process.returncode is not None:
                raise AridaError("WORKER_LOST", "Frida worker exited; reconnect to create sessions")
            key = uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            self.pending[key] = future
            try:
                async with asyncio.timeout(timeout):
                    data = json.dumps({"id": key, "operation": operation, "params": params or {}})
                    self.process.stdin.write((data + "\n").encode())
                    await self.process.stdin.drain()
                    reply = await future
                if "error" in reply:
                    raise AridaError(
                        "FRIDA_ERROR", reply["error"]["message"], frida_error=reply["error"]["code"]
                    )
                return reply.get("result")
            except TimeoutError as exc:
                await self.stop()
                raise AridaError(
                    "TIMEOUT",
                    "Frida worker timed out; its sessions are invalid",
                    result_unknown=True,
                ) from exc
            except asyncio.CancelledError:
                await self.stop()
                raise
            finally:
                self.pending.pop(key, None)

    async def stop(self):
        if self.job:
            self.job.close()
        if self.process:
            await terminate_tree(self.process)
        for job in (self.reader, self.stderr, self.monitor):
            if job and not job.done():
                job.cancel()
        await asyncio.gather(
            *(j for j in (self.reader, self.stderr, self.monitor) if j), return_exceptions=True
        )


class Frida:
    def __init__(self, adb: ADB, events: Events):
        self.adb, self.events = adb, events
        self.workers: dict[str, Worker] = {}
        self.connections = {}
        self.locks = {}

    async def connect(self, endpoint: str, remote_port=27042, *, wait_for_server=0):
        async with self.locks.setdefault(endpoint, asyncio.Lock()):
            remote = f"tcp:{remote_port}"
            if worker := self.workers.get(endpoint):
                lease = self.connections[endpoint]
                if lease["remote"] != remote:
                    raise AridaError(
                        "RESOURCE_BUSY", "Disconnect the existing Frida connection first"
                    )
                result = await worker.call("ping", timeout=15)
                return {**result, "endpoint": endpoint, "forward": lease}
            lease = await self.adb.forward(endpoint, remote)
            worker = Worker("127.0.0.1:" + lease["local"].split(":")[1], endpoint, self.events)
            try:
                deadline = time.monotonic() + (wait_for_server or 15)
                while True:
                    try:
                        timeout = max(0.01, deadline - time.monotonic())
                        result = await worker.call("ping", timeout=timeout)
                        break
                    except AridaError as exc:
                        remaining = deadline - time.monotonic()
                        if not wait_for_server or exc.code != "FRIDA_ERROR" or remaining <= 0:
                            raise
                        await asyncio.sleep(min(0.2, remaining))
            except BaseException:
                try:
                    await worker.stop()
                finally:
                    with suppress(AridaError, OSError):
                        await self.adb.remove_forward(lease["id"])
                raise
            self.workers[endpoint] = worker
            self.connections[endpoint] = lease
            return {**result, "endpoint": endpoint, "forward": lease}

    async def call(self, endpoint, operation, params=None, timeout=30):
        if endpoint not in self.workers:
            await self.connect(endpoint)
        return await self.workers[endpoint].call(operation, params, timeout)

    async def disconnect(self, endpoint):
        async with self.locks.setdefault(endpoint, asyncio.Lock()):
            worker = self.workers.pop(endpoint, None)
            lease = self.connections.pop(endpoint, None)
            try:
                if worker:
                    try:
                        with suppress(AridaError, OSError):
                            await worker.call("close", timeout=5)
                    finally:
                        await worker.stop()
            finally:
                if lease:
                    await self.adb.remove_forward(lease["id"])
        return {"disconnected": endpoint, "sessions_invalidated": True}

    async def load_agent(self, endpoint, session_id):
        source = files("arida").joinpath("agents", "core.js").read_text(encoding="utf-8")
        return await self.call(
            endpoint, "load", {"session_id": session_id, "source": source, "name": "arida-core"}
        )

    async def close(self):
        for endpoint in list(self.workers):
            try:
                await self.disconnect(endpoint)
            except AridaError:
                pass

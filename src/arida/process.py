from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .errors import AridaError, command_error


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    elapsed_ms: int
    truncated: bool = False
    bytes_written: int = 0

    def as_dict(self):
        return asdict(self)


async def terminate_tree(proc: asyncio.subprocess.Process):
    if proc.returncode is not None:
        return
    if os.name == "nt":
        killer = await asyncio.create_subprocess_exec(
            "taskkill.exe",
            "/PID",
            str(proc.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            await asyncio.wait_for(killer.wait(), 5)
        except TimeoutError:
            killer.kill()
            await killer.wait()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


class Runner:
    def __init__(self, limit: int = 2 * 1024 * 1024, concurrency: int = 8):
        self.limit = limit
        self.slots = asyncio.Semaphore(concurrency)

    async def run(
        self,
        args: list[str],
        *,
        timeout: float = 30,
        output: Path | None = None,
        output_limit: int = 2 * 1024**3,
        check: bool = True,
        stdin: bytes | None = None,
    ) -> CommandResult:
        async with self.slots:
            return await self._run(args, timeout, output, output_limit, check, stdin)

    async def _run(self, args, timeout, output, output_limit, check, stdin):
        started = time.monotonic()
        options = (
            {"creationflags": subprocess.CREATE_NO_WINDOW}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **options,
            )
        except FileNotFoundError as exc:
            raise AridaError("EXECUTABLE_NOT_FOUND", f"Executable not found: {args[0]}") from exc
        truncated = False
        written = 0

        async def drain(stream, file=None):
            nonlocal truncated, written
            buf = bytearray()
            while chunk := await stream.read(65536):
                if file:
                    written += len(chunk)
                    if written > output_limit:
                        raise AridaError("ARTIFACT_LIMIT", "Output file exceeded its size limit")
                    file.write(chunk)
                else:
                    remaining = max(0, self.limit - len(buf))
                    buf.extend(chunk[:remaining])
                    truncated |= len(chunk) > remaining
            return bytes(buf)

        async def feed():
            if stdin is not None:
                try:
                    proc.stdin.write(stdin)
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    proc.stdin.close()

        file = None
        jobs = []
        try:
            if output:
                output.parent.mkdir(parents=True, exist_ok=True)
                file = output.open("xb")
            jobs = [
                asyncio.create_task(drain(proc.stdout, file)),
                asyncio.create_task(drain(proc.stderr)),
                asyncio.create_task(feed()),
                asyncio.create_task(proc.wait()),
            ]
            async with asyncio.timeout(timeout):
                stdout, stderr, _, code = await asyncio.gather(*jobs)
            result = CommandResult(
                code,
                stdout.decode("utf-8", "replace"),
                stderr.decode("utf-8", "replace"),
                round((time.monotonic() - started) * 1000),
                truncated,
                written,
            )
            if check and code:
                raise command_error(result.stderr or result.stdout, code)
            return result
        except TimeoutError as exc:
            raise AridaError(
                "TIMEOUT",
                "Command timed out; remote effects may already have occurred",
                timeout=timeout,
                result_unknown=True,
            ) from exc
        finally:
            await terminate_tree(proc)
            for job in jobs:
                if not job.done():
                    job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            if file:
                file.close()

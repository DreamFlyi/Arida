"""Test the built executable over MCP without accessing a phone."""

import asyncio
import json
import os
import subprocess
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from arida.windows import ProcessJob


async def main():
    executable = Path(__file__).resolve().parents[1] / "dist" / "arida" / "arida.exe"
    worker = await asyncio.create_subprocess_exec(
        str(executable),
        "--worker",
        "127.0.0.1:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    job = ProcessJob(worker.pid)
    try:
        worker.stdin.write(b'{"id":"smoke","operation":"ping","params":{}}\n')
        await worker.stdin.drain()
        reply = json.loads(await asyncio.wait_for(worker.stdout.readline(), 15))
        assert reply["id"] == "smoke", reply
        assert reply["error"]["code"] not in {"ModuleNotFoundError", "ImportError"}, reply
    finally:
        job.close()
        await asyncio.wait_for(worker.communicate(), 5)
    with tempfile.TemporaryDirectory(prefix="arida-package-") as data:
        env = {**os.environ, "ARIDA_DATA_DIR": data, "ARIDA_ADB": "arida-test-missing-adb.exe"}
        parameters = StdioServerParameters(command=str(executable), env=env)
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = await client.list_tools()
                report = await client.call_tool("doctor", {})
                assert not report.isError, report
                assert report.structuredContent["data"]["frida"] == "17.26.1"
                api = await client.read_resource("arida://agent/api")
                assert "hookNative" in api.contents[0].text
                print(
                    json.dumps(
                        {
                            "executable": str(executable),
                            "tools": len(tools.tools),
                            "protocol": "passed",
                            "phone_access": False,
                        },
                        indent=2,
                    )
                )


if __name__ == "__main__":
    asyncio.run(main())

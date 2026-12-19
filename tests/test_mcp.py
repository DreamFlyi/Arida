import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_real_stdio_protocol_tools_resources_and_errors(tmp_path):
    env = {**os.environ, "ARIDA_DATA_DIR": str(tmp_path), "ARIDA_ADB": "arida-no-such-adb.exe"}
    parameters = StdioServerParameters(command=sys.executable, args=["-m", "arida"], env=env)
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            names = {t.name for t in tools.tools}
            assert {"adb_shell", "frida_rpc", "task_cancel", "artifact_read"} <= names
            result = await client.call_tool("doctor", {})
            assert not result.isError
            assert (
                result.structuredContent["data"]["adb"]["error"]["code"] == "EXECUTABLE_NOT_FOUND"
            )
            assert result.structuredContent["data"]["frida_server"]["exists"]
            assert result.structuredContent["data"]["frida_server"]["size"] > 0
            bad = await client.call_tool("adb_shell", {"device_id": "fake", "argv": ["id"]})
            assert bad.isError
            assert bad.structuredContent["error"]["code"] == "EXECUTABLE_NOT_FOUND"
            invalid = await client.call_tool("event_read", {"limit": -1})
            assert invalid.isError
            resource = await client.read_resource("arida://agent/api")
            assert "hookJava" in resource.contents[0].text
            exported = await client.call_tool("diagnostics_export", {})
            artifact = exported.structuredContent["data"]
            metadata = await client.read_resource(artifact["uri"])
            assert artifact["id"] in metadata.contents[0].text
            content = await client.call_tool("artifact_read", {"artifact_id": artifact["id"]})
            assert content.structuredContent["data"]["eof"]
            task = await client.call_tool(
                "adb_command", {"device_id": "fake", "arguments": ["get-state"], "background": True}
            )
            assert task.structuredContent["data"]["id"]

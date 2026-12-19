from types import SimpleNamespace

import pytest

from arida.cli import Console


class FakeADB:
    def __init__(self):
        self.calls = []

    async def wireless(self, action, address="", code=""):
        self.calls.append((action, address, code))
        return {"stdout": "Successfully paired"}

    async def devices(self):
        return []


@pytest.mark.asyncio
async def test_cli_pair_accepts_code_and_returns_to_console(capsys):
    adb = FakeADB()
    console = Console(SimpleNamespace(adb=adb))
    assert await console.execute("pair 192.168.1.5:37001 246810")
    assert adb.calls == [("pair", "192.168.1.5:37001", "246810")]
    output = capsys.readouterr().out
    assert "connect DEVICE_IP:ADB_PORT" in output
    assert await console.execute("quit") is False

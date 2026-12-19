from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from arida.errors import AridaError
from arida.frida import Frida, Worker
from arida.state import Events
from arida.worker import FridaRuntime


class FakeScript:
    def __init__(self):
        self.exports_sync = {"mixedCase": lambda x: x * 2}
        self.loaded = False

    def on(self, event, callback):
        pass

    def load(self):
        self.loaded = True

    def unload(self):
        self.loaded = False

    def _rpc_request(self, request, data):
        return self.exports_sync[request[1]](*request[2])


class FakeSession:
    is_detached = False

    def on(self, event, callback):
        pass

    def create_script(self, *args, **kwargs):
        return FakeScript()

    def detach(self):
        self.is_detached = True


class FakeDevice:
    id = "socket@fake"

    def __init__(self):
        self.resumed = []
        self.gated = False

    def on(self, event, callback):
        pass

    def attach(self, pid):
        return FakeSession()

    def spawn(self, program, **kwargs):
        return 123

    def resume(self, pid):
        self.resumed.append(pid)

    def enable_spawn_gating(self):
        self.gated = True

    def disable_spawn_gating(self):
        self.gated = False


def test_runtime_sessions_scripts_rpc_and_cleanup():
    device = FakeDevice()
    removed = []
    manager = SimpleNamespace(
        add_remote_device=lambda address: device, remove_remote_device=removed.append
    )
    backend = SimpleNamespace(get_device_manager=lambda: manager, __version__="test")
    runtime = FridaRuntime("127.0.0.1:1234", lambda *args: None, backend)
    session = runtime.dispatch("attach", {"pid": 123})
    script = runtime.dispatch("load", {**session, "source": "", "java_bridge": False})
    assert runtime.dispatch("rpc", {**script, "method": "mixedCase", "args": [21]}) == 42
    runtime.dispatch("unload", script)
    with pytest.raises(ValueError, match="unknown"):
        runtime.dispatch("rpc", {**script, "method": "mixedCase", "args": [1]})
    runtime.dispatch("spawn", {"program": "example", "resume_after": 30})
    runtime.dispatch("gating", {"enabled": True})
    runtime.close()
    assert device.resumed == [123]
    assert not device.gated
    assert not runtime.sessions
    assert removed == ["127.0.0.1:1234"]


async def test_real_worker_reports_connection_error_and_exits():
    worker = Worker("127.0.0.1:1", "test", Events())
    try:
        with pytest.raises(AridaError) as result:
            await worker.call("ping", timeout=10)
        assert result.value.code == "FRIDA_ERROR"
        await worker.call("close")
        import asyncio

        await asyncio.wait_for(worker.process.wait(), 5)
    finally:
        await worker.stop()
    assert worker.process.returncode is not None


async def test_frida_retries_startup_using_one_forward_and_worker(monkeypatch):
    lease = {"id": "forward", "local": "tcp:25123", "remote": "tcp:27042"}
    adb = SimpleNamespace(forward=AsyncMock(return_value=lease), remove_forward=AsyncMock())
    frida = Frida(adb, Events())
    worker = SimpleNamespace(
        call=AsyncMock(side_effect=[AridaError("FRIDA_ERROR", "server starting"), {}, {}, {}]),
        stop=AsyncMock(),
    )
    factory = Mock(return_value=worker)
    monkeypatch.setattr("arida.frida.Worker", factory)
    try:
        connected = await frida.connect("usb", wait_for_server=1)
        assert await frida.connect("usb") == connected
        with pytest.raises(AridaError, match="Disconnect"):
            await frida.connect("usb", 27043)
        assert connected == {"endpoint": "usb", "forward": lease}
        adb.forward.assert_awaited_once_with("usb", "tcp:27042")
        factory.assert_called_once()
    finally:
        await frida.close()
    adb.remove_forward.assert_awaited_once_with("forward")

import subprocess
import sys
from importlib.resources import files

import frida

from arida.worker import call_rpc


def test_agent_on_owned_windows_process():
    """Exercise real Frida/JS on a disposable local process; no phone is accessed."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    session = None
    try:
        session = frida.get_local_device().attach(process.pid)
        bridge = files("arida").joinpath("agents", "bridge.js").read_text("utf-8")
        source = files("arida").joinpath("agents", "core.js").read_text("utf-8")
        script = session.create_script(bridge + "\n" + source)
        script.load()
        api = script.exports_sync
        assert call_rpc(script, "capabilities", [])["pid"] == process.pid
        assert api.evaluate("Promise.resolve(42)") == 42
        assert api.evaluate("globalThis.aridaTest = 17") == 17
        assert api.evaluate("globalThis.aridaTest") == 17
        address = api.evaluate("globalThis.aridaBuffer = Memory.alloc(16); aridaBuffer.toString()")
        api.write(address, "00ff1234")
        assert api.read(address, 4) == b"\x00\xff\x12\x34"
        assert api.scan(address, 4, "00 ff", 10)[0]["size"] == 2
        assert len(api.modules()) > 0
        assert "hookJava" in script.list_exports_sync()
        script.unload()
    finally:
        if session:
            session.detach()
        process.terminate()
        process.wait(timeout=5)

import asyncio
import sys

import pytest

from arida.adb import ADB
from arida.config import Config, bundled_frida_server
from arida.errors import AridaError
from arida.process import CommandResult, Runner
from arida.service import Service
from arida.state import Events, Store, Tasks


async def test_process_output_is_bounded_but_pipes_are_drained():
    runner = Runner(limit=64)
    result = await runner.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('x'*1000000); sys.stderr.write('y'*1000000)",
        ]
    )
    assert result.exit_code == 0
    assert result.stdout == "x" * 64
    assert result.stderr == "y" * 64
    assert result.truncated


async def test_binary_output_is_not_decoded(tmp_path):
    target = tmp_path / "binary.dat"
    result = await Runner().run(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes(range(256))*1000)"],
        output=target,
    )
    assert target.read_bytes() == bytes(range(256)) * 1000
    assert result.bytes_written == 256000


async def test_process_timeout_and_nonzero_error():
    with pytest.raises(AridaError, match="timed out"):
        await Runner().run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.2)
    with pytest.raises(AridaError) as error:
        await Runner().run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('device unauthorized'); sys.exit(1)",
            ]
        )
    assert error.value.code == "DEVICE_UNAUTHORIZED"


async def test_cancel_running_process():
    task = asyncio.create_task(Runner().run([sys.executable, "-c", "import time; time.sleep(60)"]))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)


def test_event_cursors_are_independent_and_report_loss():
    events = Events(capacity=3, byte_limit=4096)
    for i in range(5):
        events.put("sample", {"number": i}, "phone")
    first = events.read(0, 2)
    assert first["dropped"] == 2
    assert [e["data"]["number"] for e in first["events"]] == [2, 3]
    assert events.read(0, 2) == first
    assert events.read(first["next_cursor"], 2)["events"][0]["data"]["number"] == 4


def test_event_binary_serialization_and_large_message():
    events = Events(byte_limit=1024)
    events.put("binary", b"\x00\xff")
    events.put("large", "x" * 3000)
    data = events.read()["events"]
    assert data[0]["data"] == {"encoding": "base64", "data": "AP8="}
    assert data[1]["data"]["truncated"]
    assert events.size <= 1024


async def test_task_cancel_persistence_and_restart(tmp_path):
    store = Store(tmp_path)
    tasks = Tasks(store, Events())
    record = tasks.start("wait", lambda: asyncio.sleep(60), "phone")
    result = await tasks.cancel(record["id"])
    assert result["status"] == "cancelled"
    store.put("task", "old", {"id": "old", "status": "running"})
    store.close()
    store = Store(tmp_path)
    assert store.get("task", "old")["status"] == "interrupted"
    assert store.get("task", record["id"])["status"] == "cancelled"
    store.close()


async def test_task_error_is_structured(tmp_path):
    store = Store(tmp_path)
    tasks = Tasks(store, Events())

    async def fail():
        raise AridaError("EXPECTED", "example")

    record = tasks.start("failure", fail)
    await asyncio.sleep(0)
    assert store.get("task", record["id"])["error"]["code"] == "EXPECTED"
    await tasks.close()
    store.close()


class RecordingRunner:
    def __init__(self, output=""):
        self.calls = []
        self.output = output

    async def run(self, args, **kwargs):
        self.calls.append((args, kwargs))
        return CommandResult(0, self.output, "", 0)


async def test_device_alias_routes_to_online_endpoint(tmp_path):
    store = Store(tmp_path)
    store.put("device", "phone", {"id": "phone", "endpoints": ["usb", "host:1234"]})
    runner = RecordingRunner(
        "List of devices attached\nusb\toffline\nhost:1234\tdevice model:Test\n"
    )
    adb = ADB(Config(data_dir=tmp_path), runner, store)
    assert await adb.resolve("phone") == "host:1234"
    assert (await adb.devices())[1]["id"] == "phone"
    store.close()


async def test_mdns_device_list_merges_connected_and_discovered(tmp_path):
    class MdnsRunner(RecordingRunner):
        async def run(self, args, **kwargs):
            await super().run(args, **kwargs)
            if args[1:] == ["mdns", "services"]:
                return CommandResult(
                    0,
                    "List of discovered mdns services\n"
                    "online\t_adb-tls-connect._tcp.\t192.168.1.4:44001\n"
                    "online\t_adb-tls-connect._tcp\t[fe80::3%3]:44001\n"
                    "new\t_adb-tls-connect._tcp\t[fe80::4%3]:44002\n"
                    "pairing\t_adb-tls-pairing._tcp\t192.168.1.5:44003\n"
                    "invalid\t_adb._tcp\t192.168.1.5:99999\n",
                    "",
                    0,
                )
            return CommandResult(
                0,
                "List of devices attached\nUSB\tdevice\nonline._adb-tls-connect._tcp\tdevice\n",
                "",
                0,
            )

    store = Store(tmp_path)
    try:
        runner = MdnsRunner()
        adb = ADB(Config(data_dir=tmp_path), runner, store)
        first, second = await asyncio.gather(adb.devices(discover=True), adb.devices(discover=True))
        assert first == second
        assert [(d["endpoint"], d["state"]) for d in first] == [
            ("USB", "device"),
            ("online._adb-tls-connect._tcp", "device"),
            ("[fe80::4%3]:44002", "discovered"),
        ]
        assert len((await adb.wireless("discover"))["services"]) == 4
        assert sum(args[1:] == ["mdns", "services"] for args, _ in runner.calls) == 1
    finally:
        store.close()


async def test_remote_arguments_are_quoted_and_pair_code_is_on_stdin(tmp_path):
    store = Store(tmp_path)
    runner = RecordingRunner()
    adb = ADB(Config(adb="C:/Android SDK/adb.exe", data_dir=tmp_path), runner, store)
    await adb.shell("serial", ["echo", "a'; touch /sdcard/unwanted; '"], root=True)
    args = runner.calls[-1][0]
    assert args[:4] == ["C:/Android SDK/adb.exe", "-s", "serial", "shell"]
    import shlex

    su = shlex.split(args[4])
    assert su[:2] == ["su", "-c"]
    assert shlex.split(su[2]) == ["echo", "a'; touch /sdcard/unwanted; '"]
    await adb.wireless("pair", "host:1234", "123456")
    args, options = runner.calls[-1]
    assert args[-3:] == ["pair", "host:1234", "123456"]
    assert "stdin" not in options
    store.close()


async def test_pull_publishes_only_complete_file(tmp_path):
    store = Store(tmp_path / "state")
    target = tmp_path / "received.bin"

    class PullRunner:
        fail = True

        async def run(self, args, **kwargs):
            from pathlib import Path

            destination = Path(args[-1])
            destination.write_bytes(b"partial" if self.fail else b"complete")
            if self.fail:
                raise AridaError("DEVICE_OFFLINE", "disconnected")
            return CommandResult(0, "", "", 0)

    runner = PullRunner()
    adb = ADB(Config(data_dir=tmp_path), runner, store)
    with pytest.raises(AridaError):
        await adb.transfer("phone", "pull", str(target), "/sdcard/file")
    assert not target.exists()
    assert not list(tmp_path.glob("*.part"))
    runner.fail = False
    await adb.transfer("phone", "pull", str(target), "/sdcard/file")
    assert target.read_bytes() == b"complete"
    store.close()


def test_duplicate_service_uses_isolated_state_dir(tmp_path):
    first = Service(Config(data_dir=tmp_path))
    second = Service(Config(data_dir=tmp_path))
    try:
        assert first.config.data_dir == tmp_path
        assert second.config.data_dir != first.config.data_dir
        assert second.config.data_dir.parent.name == "instances"
    finally:
        first.store.close()
        first.lease.close()
        second.store.close()
        second.lease.close()


def test_bundled_frida_server_is_present_and_default(tmp_path):
    server = bundled_frida_server()
    assert server.name == "frida-server-17.26.1-android-arm64"
    assert server.is_file()
    assert Config(data_dir=tmp_path).frida_server == server

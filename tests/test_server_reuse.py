import hashlib
from importlib.metadata import version
from unittest.mock import AsyncMock

import pytest

from arida.config import Config
from arida.errors import AridaError
from arida.process import CommandResult
from arida.service import SERVER_PREFIX, Service


@pytest.fixture
async def service(tmp_path):
    source = tmp_path / "frida-server"
    source.write_bytes(b"server contents")
    app = Service(Config(data_dir=tmp_path / "state", frida_server=source))
    try:
        yield app
    finally:
        await app.close()


async def test_start_reuses_deployment_after_local_state_loss(service, monkeypatch):
    digest = hashlib.sha256(service.config.frida_server.read_bytes()).hexdigest()
    remote = SERVER_PREFIX + digest[:16]
    running = False
    launches = 0

    async def shell(endpoint, argv=None, *, script="", **kwargs):
        nonlocal launches, running
        output = ""
        if "sha256sum" in script:
            assert remote in script
            output = f"{digest}  {remote}"
        elif argv == [remote, "--version"]:
            output = version("frida")
        elif "ps -A" in script:
            output = "87 27042" if running else ""
        elif script.startswith("nohup " + remote):
            launches += 1
            running = True
            output = "87"
        else:
            pytest.fail(f"Unexpected shell call: {argv!r} {script!r}")
        return CommandResult(0, output, "", 0)

    push = AsyncMock(side_effect=AssertionError("Existing binary must not be uploaded"))
    monkeypatch.setattr(service.adb, "run", push)
    monkeypatch.setattr(service.adb, "shell", shell)
    monkeypatch.setattr(service.frida, "connect", AsyncMock(return_value={}))
    first = await service.server_start("usb")
    second = await service.server_start("192.168.1.2:39577")
    assert first["pid"] == second["pid"] == 87
    assert launches == 1
    push.assert_not_awaited()


async def test_deploy_recovers_incomplete_upload_without_publishing_it(service, monkeypatch):
    digest = hashlib.sha256(service.config.frida_server.read_bytes()).hexdigest()
    remote = SERVER_PREFIX + digest[:16]
    uploaded = []
    device_files = {}
    running = False

    async def push(endpoint, args, **kwargs):
        assert args[0] == "push"
        uploaded.append(args[-1])
        device_files[args[-1]] = "bad checksum" if len(uploaded) == 1 else digest
        return CommandResult(0, "", "", 0)

    async def shell(endpoint, argv=None, *, script="", **kwargs):
        nonlocal running
        output = ""
        if "sha256sum" in script:
            output = device_files.get(remote, "")
        elif "ps -A" in script:
            output = "87 27042" if running else ""
        elif script.startswith("nohup " + remote):
            running = True
            output = "87"
        elif argv[0] == "sha256sum":
            output = device_files[argv[1]]
        elif argv[0] == "rm":
            device_files.pop(argv[-1])
        elif argv[0] == "mv":
            device_files[argv[-1]] = device_files.pop(argv[-2])
        elif argv[-1] == "--version":
            output = version("frida")
        return CommandResult(0, output, "", 0)

    monkeypatch.setattr(service.adb, "run", push)
    monkeypatch.setattr(service.adb, "shell", shell)
    monkeypatch.setattr(service.frida, "connect", AsyncMock(return_value={}))
    with pytest.raises(AridaError) as error:
        await service.server_start("usb")
    assert error.value.code == "FRIDA_CHECKSUM_MISMATCH"
    assert not device_files
    assert not service.store.list("server")
    assert (await service.server_deploy("usb", ""))["path"] == remote
    assert (await service.server_start("usb"))["path"] == remote
    assert len(uploaded) == 2
    assert device_files == {remote: digest}

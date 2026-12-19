"""Add documentation and upstream dependency materials to a portable build."""

import importlib.metadata
import json
import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
destination = root / "dist" / "arida"
destination.mkdir(parents=True, exist_ok=True)
for name in ("README.md", "THIRD_PARTY.md", "uv.lock", "package-lock.json"):
    shutil.copy2(root / name, destination / name)
server = root / "frida-server-17.26.1-android-arm64"
if server.is_file():
    shutil.copy2(server, destination / server.name)

third_party = destination / "third-party"
third_party.mkdir(exist_ok=True)
inventory = []
for dist in importlib.metadata.distributions():
    name = dist.metadata["Name"]
    inventory.append({"name": name, "version": dist.version})
    for entry in dist.files or []:
        if any(word in entry.name.lower() for word in ("license", "copying", "notice")):
            source = Path(dist.locate_file(entry))
            if source.is_file() and source.stat().st_size < 2_000_000:
                target = third_party / "python" / name / entry.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
(third_party / "inventory.json").write_text(json.dumps(inventory, indent=2), encoding="utf-8")
for package in ("frida-java-bridge", "buffer", "base64-js", "ieee754"):
    shutil.copytree(
        root / "node_modules" / package, third_party / "agent-source" / package, dirs_exist_ok=True
    )
print(destination)

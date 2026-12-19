from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


def bundled_frida_server() -> Path:
    name = "frida-server-17.26.1-android-arm64"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / name
    return Path(__file__).resolve().parents[2] / name


@dataclass
class Config:
    adb: str = field(default_factory=lambda: os.getenv("ARIDA_ADB", "adb"))
    data_dir: Path = field(
        default_factory=lambda: Path(
            os.getenv(
                "ARIDA_DATA_DIR", str(Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "Arida")
            )
        )
    )
    frida_server: Path = field(
        default_factory=lambda: Path(os.getenv("ARIDA_FRIDA_SERVER", str(bundled_frida_server())))
    )
    timeout: float = 30
    output_limit: int = 2 * 1024 * 1024
    artifact_limit: int = 2 * 1024 * 1024 * 1024
    event_capacity: int = 4000
    event_bytes: int = 8 * 1024 * 1024
    max_tasks: int = 32
    concurrency: int = 8

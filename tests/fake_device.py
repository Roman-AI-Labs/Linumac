"""Fake device provider for tests."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from linumac.devices.base import Device, DeviceCapabilities, DeviceProvider


class FakeDeviceProvider(DeviceProvider):
    id = "fake-device"

    def __init__(self, devices: list[Device] | None = None):
        super().__init__()
        self.devices = devices or [
            Device(
                udid="fake-udid-0001",
                name="Test iPhone",
                provider=self.id,
                model="iPhone15,2",
                ios_version="17.4",
                connection="USB",
                capabilities=["pair", "install", "launch", "logs", "crashes"],
            )
        ]
        self.installed: list[tuple[str, str]] = []
        self.launched: list[tuple[str, str]] = []
        self.paired: list[str] = []

    def probe(self) -> DeviceCapabilities:
        return DeviceCapabilities(
            available=True,
            supports_list=True,
            supports_pair=True,
            supports_install=True,
            supports_launch=True,
            supports_logs=True,
            supports_crashes=True,
            notes="fake device provider",
        )

    def list_devices(self) -> list[Device]:
        return list(self.devices)

    def pair(self, device: Device) -> None:
        self.paired.append(device.udid)

    def install(self, artifact: Path, device: Device, on_log: Callable[[str], None]) -> None:
        on_log(f"[fake-device] installing {artifact.name}")
        if not Path(artifact).is_file():
            raise RuntimeError("artifact missing")
        self.installed.append((device.udid, str(artifact)))

    def launch(self, bundle_id: str, device: Device, on_log: Callable[[str], None]) -> None:
        on_log(f"[fake-device] launching {bundle_id}")
        self.launched.append((device.udid, bundle_id))

    def stream_logs(self, device: Device, on_line: Callable[[str], None], cancel: threading.Event) -> None:
        i = 0
        while not cancel.is_set():
            on_line(f"[fake-syslog] line {i}")
            i += 1
            if cancel.wait(0.05):
                break

    def crash_reports(self, device: Device) -> list[str]:
        return ["/tmp/crash-1.ips", "/tmp/crash-2.ips"]

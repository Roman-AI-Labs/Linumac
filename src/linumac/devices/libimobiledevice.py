"""USB device provider backed by libimobiledevice CLI tools."""

from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from linumac.core.proc import run_command, stream_command
from linumac.devices.base import Device, DeviceCapabilities, DeviceProvider

TOOLS = [
    "idevice_id",
    "ideviceinfo",
    "idevicepair",
    "ideviceinstaller",
    "idevicedebug",
    "idevicesyslog",
    "idevicecrashreport",
]


class LibimobiledeviceProvider(DeviceProvider):
    id = "libimobiledevice"

    def probe(self) -> DeviceCapabilities:
        caps = DeviceCapabilities()
        caps.tools = [t for t in TOOLS if shutil.which(t)]
        if "idevice_id" in caps.tools:
            caps.available = True
            caps.supports_list = True
            caps.supports_pair = "idevicepair" in caps.tools
            caps.supports_install = "ideviceinstaller" in caps.tools
            caps.supports_launch = "idevicedebug" in caps.tools
            caps.supports_logs = "idevicesyslog" in caps.tools
            caps.supports_crashes = "idevicecrashreport" in caps.tools
            caps.notes = "requires usbmuxd + udev rules on Linux host; unavailable inside Android proot"
        else:
            caps.notes = "libimobiledevice tools not installed"
        return caps

    def list_devices(self) -> list[Device]:
        if not shutil.which("idevice_id"):
            return []
        res = run_command(["idevice_id", "-l"], timeout=10)
        if res.returncode != 0:
            return []
        devices: list[Device] = []
        for udid in [line.strip() for line in res.output.splitlines() if line.strip()]:
            info = self._info(udid)
            devices.append(
                Device(
                    udid=udid,
                    name=info.get("DeviceName", "iPhone"),
                    provider=self.id,
                    model=info.get("ProductType", "iPhone"),
                    ios_version=info.get("ProductVersion", ""),
                    connection="USB",
                    capabilities=["pair", "install", "launch", "logs", "crashes"],
                )
            )
        return devices

    def _info(self, udid: str) -> dict[str, str]:
        if not shutil.which("ideviceinfo"):
            return {}
        res = run_command(["ideviceinfo", "-u", udid], timeout=10)
        info: dict[str, str] = {}
        if res.returncode != 0:
            return info
        for line in res.output.splitlines():
            if ": " in line:
                key, value = line.split(": ", 1)
                info[key.strip()] = value.strip()
        return info

    def pair(self, device: Device) -> None:
        if not shutil.which("idevicepair"):
            raise RuntimeError("idevicepair not installed")
        res = run_command(["idevicepair", "-u", device.udid, "pair"], timeout=30)
        if res.returncode != 0:
            raise RuntimeError(res.output.strip() or "pairing failed")

    def install(self, artifact: Path, device: Device, on_log: Callable[[str], None]) -> None:
        if not shutil.which("ideviceinstaller"):
            raise RuntimeError("ideviceinstaller not installed")
        res = stream_command(
            ["ideviceinstaller", "-u", device.udid, "-i", str(artifact)],
            on_line=on_log,
        )
        if res.returncode != 0:
            raise RuntimeError("ideviceinstaller failed")

    def launch(self, bundle_id: str, device: Device, on_log: Callable[[str], None]) -> None:
        if not shutil.which("idevicedebug"):
            raise RuntimeError("idevicedebug not installed")
        res = stream_command(
            ["idevicedebug", "-u", device.udid, "run", bundle_id],
            on_line=on_log,
        )
        if res.returncode != 0:
            raise RuntimeError("idevicedebug failed")

    def stream_logs(self, device: Device, on_line: Callable[[str], None], cancel: threading.Event) -> None:
        if not shutil.which("idevicesyslog"):
            raise RuntimeError("idevicesyslog not installed")
        stream_command(
            ["idevicesyslog", "-u", device.udid],
            on_line=on_line,
            cancel=cancel,
        )

    def crash_reports(self, device: Device) -> list[str]:
        if not shutil.which("idevicecrashreport"):
            raise RuntimeError("idevicecrashreport not installed")
        dest = Path(tempfile.mkdtemp(prefix="linumac-crashes-"))
        res = run_command(["idevicecrashreport", "-u", device.udid, str(dest)], timeout=60)
        if res.returncode != 0:
            raise RuntimeError(res.output.strip() or "idevicecrashreport failed")
        return sorted(str(p) for p in dest.rglob("*") if p.is_file())

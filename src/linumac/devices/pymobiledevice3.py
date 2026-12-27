"""Experimental wireless device provider via pymobiledevice3 (best effort)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

from linumac.core.proc import run_command, stream_command
from linumac.devices.base import Device, DeviceCapabilities, DeviceProvider


class Pymobiledevice3Provider(DeviceProvider):
    id = "pymobiledevice3"

    def _tool(self) -> str | None:
        return shutil.which("pymobiledevice3")

    def probe(self) -> DeviceCapabilities:
        caps = DeviceCapabilities(experimental=True)
        tool = self._tool()
        module = importlib.util.find_spec("pymobiledevice3") is not None
        if not tool and not module:
            caps.notes = "pymobiledevice3 not installed (optional experimental provider)"
            return caps
        caps.available = True
        caps.tools.append(tool or "python-module")
        caps.supports_list = bool(tool)
        caps.supports_install = bool(tool)
        caps.supports_logs = bool(tool)
        caps.notes = "experimental: iOS 17+ tunnels are version-dependent and may need root/utun"
        return caps

    def list_devices(self) -> list[Device]:
        tool = self._tool()
        if not tool:
            return []
        res = run_command([tool, "usbmux", "list"], timeout=15)
        if res.returncode != 0:
            return []
        try:
            raw = json.loads(res.output)
        except ValueError:
            return []
        devices: list[Device] = []
        for item in raw if isinstance(raw, list) else raw.get("devices", []):
            if not isinstance(item, dict):
                continue
            udid = item.get("UniqueDeviceID") or item.get("udid") or item.get("identifier")
            if not udid:
                continue
            devices.append(
                Device(
                    udid=str(udid),
                    name=str(item.get("DeviceName") or item.get("name") or "iPhone"),
                    provider=self.id,
                    model=str(item.get("ProductType") or "iPhone"),
                    ios_version=str(item.get("ProductVersion") or ""),
                    connection="USB/LAN (pymobiledevice3)",
                    capabilities=["install", "logs"],
                )
            )
        return devices

    def install(self, artifact: Path, device: Device, on_log: Callable[[str], None]) -> None:
        tool = self._tool()
        if not tool:
            raise RuntimeError("pymobiledevice3 not installed")
        res = stream_command(
            [tool, "apps", "install", str(artifact), "--udid", device.udid],
            on_line=on_log,
        )
        if res.returncode != 0:
            raise RuntimeError("pymobiledevice3 install failed")

    def stream_logs(self, device: Device, on_line: Callable[[str], None], cancel: threading.Event) -> None:
        tool = self._tool()
        if not tool:
            raise RuntimeError("pymobiledevice3 not installed")
        stream_command(
            [tool, "syslog", "live", "--udid", device.udid],
            on_line=on_line,
            cancel=cancel,
        )

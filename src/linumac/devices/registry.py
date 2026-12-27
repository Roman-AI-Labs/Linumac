"""Device provider registry and aggregated device manager."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from linumac.backends.registry import create_backend
from linumac.backends.ssh_mac import SSHMacBackend
from linumac.config import LinumacConfig, load_config
from linumac.devices.base import Device, DeviceProvider
from linumac.devices.lan_sideload import LanSideloadProvider
from linumac.devices.libimobiledevice import LibimobiledeviceProvider
from linumac.devices.pymobiledevice3 import Pymobiledevice3Provider
from linumac.devices.remote_mac import RemoteMacProvider


def build_providers(project_root: Path, config: LinumacConfig | None = None) -> list[DeviceProvider]:
    if config is None:
        config = load_config(project_root)
    providers: list[DeviceProvider] = [
        LibimobiledeviceProvider(project_root=project_root),
        LanSideloadProvider(project_root=project_root),
        Pymobiledevice3Provider(project_root=project_root),
    ]
    for bid, backend_cfg in config.backends.items():
        if backend_cfg.type == "ssh-mac":
            backend = create_backend(bid, backend_cfg, project_root, config)
            if isinstance(backend, SSHMacBackend):
                providers.append(RemoteMacProvider(backend))
    return providers


class DeviceManager:
    def __init__(self, project_root: Path, config: LinumacConfig | None = None):
        self.project_root = Path(project_root).expanduser().resolve()
        self.config = config or load_config(self.project_root)
        self.providers: dict[str, DeviceProvider] = {
            p.id: p for p in build_providers(self.project_root, self.config)
        }

    def capabilities(self) -> dict[str, dict[str, Any]]:
        return {pid: provider.probe().to_dict() for pid, provider in self.providers.items()}

    def list_devices(self) -> list[Device]:
        devices: list[Device] = []
        for provider in self.providers.values():
            try:
                devices.extend(provider.list_devices())
            except Exception:  # noqa: BLE001
                continue
        return devices

    def find_device(self, udid: str) -> tuple[Device, DeviceProvider]:
        for device in self.list_devices():
            if device.udid == udid:
                return device, self.providers[device.provider]
        # Allow explicit provider:udid fallback for providers whose listing fails
        for pid, provider in self.providers.items():
            if pid == udid or udid.startswith(pid + ":"):
                clean = udid.split(":", 1)[1] if udid.startswith(pid + ":") else udid
                return Device(udid=clean, name="Device", provider=pid), provider
        raise KeyError(f"Unknown device '{udid}'")

    def install(self, artifact: Path, udid: str, on_log: Callable[[str], None] | None = None) -> dict[str, Any]:
        log = on_log or (lambda _line: None)
        device, provider = self.find_device(udid)
        provider.install(Path(artifact), device, log)
        return {"device": device.to_dict(), "installed": str(artifact)}

    def launch(self, bundle_id: str, udid: str, on_log: Callable[[str], None] | None = None) -> dict[str, Any]:
        log = on_log or (lambda _line: None)
        device, provider = self.find_device(udid)
        provider.launch(bundle_id, device, log)
        return {"device": device.to_dict(), "bundle_id": bundle_id}

    def pair(self, udid: str) -> dict[str, Any]:
        device, provider = self.find_device(udid)
        provider.pair(device)
        return {"device": device.to_dict(), "paired": True}

    def stream_logs(self, udid: str, on_line: Callable[[str], None], cancel: threading.Event) -> None:
        device, provider = self.find_device(udid)
        provider.stream_logs(device, on_line, cancel)

    def crash_reports(self, udid: str) -> list[str]:
        device, provider = self.find_device(udid)
        return provider.crash_reports(device)

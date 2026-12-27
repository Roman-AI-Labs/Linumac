"""Device provider delegating to devicectl on a configured SSH Mac backend."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from linumac.backends.ssh_mac import SSHMacBackend
from linumac.devices.base import Device, DeviceCapabilities, DeviceProvider


class RemoteMacProvider(DeviceProvider):
    def __init__(self, backend: SSHMacBackend):
        super().__init__(None, project_root=backend.project_root)
        self.backend = backend
        self.id = f"remote-mac:{backend.id}"

    def probe(self) -> DeviceCapabilities:
        caps = DeviceCapabilities()
        backend_caps = self.backend.probe()
        if backend_caps.reachable:
            caps.available = True
            caps.supports_list = True
            caps.supports_install = True
            caps.supports_launch = True
            caps.supports_logs = False
            caps.notes = "devicectl via SSH Mac (USB or network-paired devices); logs limited"
        else:
            caps.notes = f"SSH Mac backend '{self.backend.id}' unreachable"
        return caps

    def list_devices(self) -> list[Device]:
        out: list[Device] = []
        for raw in self.backend.list_remote_devices():
            out.append(
                Device(
                    udid=raw.get("udid", ""),
                    name=raw.get("name", "iPhone"),
                    provider=self.id,
                    model=raw.get("model", "iPhone"),
                    ios_version=raw.get("ios_version", ""),
                    connection=raw.get("connection", "remote"),
                    capabilities=["install", "launch"],
                )
            )
        return [d for d in out if d.udid]

    def install(self, artifact: Path, device: Device, on_log: Callable[[str], None]) -> None:
        self.backend.install(artifact, device, on_log)

    def launch(self, bundle_id: str, device: Device, on_log: Callable[[str], None]) -> None:
        self.backend.launch(bundle_id, device, on_log)

    def stream_logs(self, device: Device, on_line: Callable[[str], None], cancel: threading.Event) -> None:
        raise NotImplementedError("Remote Mac syslog streaming is limited; use USB syslog or Xcode console")

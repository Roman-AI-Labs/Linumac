"""Device provider interface and shared device types."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class Device:
    udid: str
    name: str
    provider: str
    model: str = "iPhone"
    ios_version: str = ""
    connection: str = ""
    capabilities: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Device":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class DeviceCapabilities:
    available: bool = False
    supports_list: bool = False
    supports_pair: bool = False
    supports_install: bool = False
    supports_launch: bool = False
    supports_logs: bool = False
    supports_crashes: bool = False
    supports_export: bool = False
    experimental: bool = False
    tools: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeviceProvider:
    id = "base"

    def __init__(self, config: Any = None, *, project_root: Path | None = None):
        self.config = config
        self.project_root = project_root

    def probe(self) -> DeviceCapabilities:
        raise NotImplementedError

    def list_devices(self) -> list[Device]:
        return []

    def pair(self, device: Device) -> None:
        raise NotImplementedError(f"Provider '{self.id}' does not support pairing")

    def install(self, artifact: Path, device: Device, on_log: Callable[[str], None]) -> None:
        raise NotImplementedError(f"Provider '{self.id}' does not support install")

    def launch(self, bundle_id: str, device: Device, on_log: Callable[[str], None]) -> None:
        raise NotImplementedError(f"Provider '{self.id}' does not support launch")

    def stream_logs(self, device: Device, on_line: Callable[[str], None], cancel: threading.Event) -> None:
        raise NotImplementedError(f"Provider '{self.id}' does not support syslog")

    def crash_reports(self, device: Device) -> list[str]:
        raise NotImplementedError(f"Provider '{self.id}' does not support crash reports")

    def export(self, artifact: Path) -> dict[str, Any]:
        raise NotImplementedError(f"Provider '{self.id}' does not support export")

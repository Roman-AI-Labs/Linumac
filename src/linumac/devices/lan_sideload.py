"""LAN sideload export provider (tokenized download URL + QR)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from linumac.core.qr import qr_ascii, qr_svg
from linumac.devices.base import Device, DeviceCapabilities, DeviceProvider


class LanSideloadProvider(DeviceProvider):
    id = "lan-sideload"

    def probe(self) -> DeviceCapabilities:
        return DeviceCapabilities(
            available=True,
            supports_export=True,
            notes="exports .ipa via tokenized LAN URL + QR for a user-installed sideloader",
        )

    def list_devices(self) -> list[Device]:
        return []

    def export(self, artifact: Path) -> dict[str, Any]:
        return {"artifact": str(artifact), "kind": Path(artifact).suffix.lstrip(".") or "file"}


def build_export_payload(download_url: str) -> dict[str, Any]:
    """Build URL + QR payloads for a LAN artifact download."""
    return {
        "url": download_url,
        "qr_text": download_url,
        "qr_svg": qr_svg(download_url),
        "qr_ascii": qr_ascii(download_url, border=1),
    }

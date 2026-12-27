"""Detect Termux, proot, architecture, filesystem, and runtime resources."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class EnvironmentInfo:
    platform: str = ""
    arch: str = ""
    python_version: str = ""
    is_termux: bool = False
    is_proot: bool = False
    is_android: bool = False
    termux_prefix: str = ""
    distro: str = ""
    project_fs: str = ""
    inotify_expected: bool = False
    cpu_count: int = 0
    mem_total_mb: int = 0
    mem_available_mb: int = 0
    disk_free_mb: int = 0
    disk_total_mb: int = 0
    signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_os_release() -> str:
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


def _mount_fs_type(path: Path) -> str:
    try:
        target = str(path.resolve())
        best = ""
        best_type = ""
        for line in Path("/proc/mounts").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            mount_point, fstype = parts[1], parts[2]
            if target == mount_point or target.startswith(mount_point.rstrip("/") + "/"):
                if len(mount_point) >= len(best):
                    best = mount_point
                    best_type = fstype
        return best_type
    except OSError:
        return ""


def _meminfo() -> tuple[int, int]:
    total_kb = available_kb = 0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                available_kb = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return total_kb // 1024, available_kb // 1024


def detect_environment(project_root: Path | None = None) -> EnvironmentInfo:
    info = EnvironmentInfo()
    info.platform = platform.platform()
    info.arch = platform.machine()
    info.python_version = platform.python_version()
    prefix = os.environ.get("PREFIX", "")
    info.termux_prefix = prefix
    signals: list[str] = []
    if "com.termux" in prefix or Path("/data/data/com.termux").exists():
        info.is_termux = True
        signals.append("termux:PREFIX")
    if os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_DATA") or info.is_termux:
        info.is_android = True
        signals.append("android:env")
    proot_env = [k for k in os.environ if k.startswith("PROOT_")]
    if proot_env:
        info.is_proot = True
        signals.append("proot:env(" + ",".join(sorted(proot_env)[:3]) + ")")
    if shutil.which("proot") and (info.is_termux or "proot-distro" in os.environ.get("PATH", "")):
        signals.append("proot:binary")
    # Termux/proot often run as uid 0 without real root capabilities.
    if info.is_termux and hasattr(os, "geteuid") and os.geteuid() == 0:
        signals.append("termux:uid0")
    info.distro = _read_os_release()
    root = Path(project_root) if project_root else Path.cwd()
    info.project_fs = _mount_fs_type(root)
    info.inotify_expected = (
        sys.platform.startswith("linux")
        and not info.is_android
        and info.project_fs not in ("fuse", "sdcardfs", "fuse.sshfs", "9p")
    )
    info.cpu_count = os.cpu_count() or 0
    info.mem_total_mb, info.mem_available_mb = _meminfo()
    try:
        usage = shutil.disk_usage(root if root.exists() else Path.home())
        info.disk_free_mb = usage.free // (1024 * 1024)
        info.disk_total_mb = usage.total // (1024 * 1024)
    except OSError:
        pass
    info.signals = signals
    return info

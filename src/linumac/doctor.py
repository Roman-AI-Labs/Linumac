"""Environment diagnostics: tools, backends, device providers, resources."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from linumac.backends.registry import create_backend
from linumac.config import LinumacConfig, load_config, validate_config
from linumac.devices.registry import DeviceManager
from linumac.proot.detect import detect_environment

TOOL_NAMES = [
    "ssh", "rsync", "git", "gh", "curl", "tar", "qrencode",
    "idevice_id", "ideviceinfo", "idevicepair", "ideviceinstaller",
    "idevicedebug", "idevicesyslog", "idevicecrashreport",
    "pymobiledevice3", "zsign", "ldid", "sourcekit-lsp", "swift",
    "swiftc", "clang", "xcodegen",
]


def collect_doctor(project_root: Path | None = None, *, probe_backends: bool = True) -> dict[str, Any]:
    root = Path(project_root).expanduser().resolve() if project_root else Path.cwd()
    env = detect_environment(root)
    tools = {name: shutil.which(name) for name in TOOL_NAMES}
    report: dict[str, Any] = {
        "environment": env.to_dict(),
        "tools": {k: v for k, v in tools.items() if v},
        "missing_tools": [k for k, v in tools.items() if not v],
        "config": None,
        "config_errors": [],
        "backends": {},
        "devices": {},
    }
    cfg: LinumacConfig | None = None
    try:
        cfg = load_config(root)
        report["config"] = cfg.to_dict()
        report["config_errors"] = validate_config(cfg)
    except Exception as exc:  # noqa: BLE001
        report["config_errors"] = [str(exc)]
    if cfg is not None:
        if probe_backends:
            for bid, backend_cfg in cfg.backends.items():
                try:
                    backend = create_backend(bid, backend_cfg, root, cfg)
                    report["backends"][bid] = backend.probe(use_cache=False).to_dict()
                except Exception as exc:  # noqa: BLE001
                    report["backends"][bid] = {"reachable": False, "notes": str(exc)}
        try:
            manager = DeviceManager(root, cfg)
            report["devices"] = manager.capabilities()
        except Exception as exc:  # noqa: BLE001
            report["devices"] = {"error": {"notes": str(exc)}}
    return report


def format_report(report: dict[str, Any]) -> str:
    env = report.get("environment", {})
    lines: list[str] = ["Linumac doctor", "=============="]
    lines.append(f"Platform: {env.get('platform', '?')} ({env.get('arch', '?')})")
    lines.append(f"Python: {env.get('python_version', '?')}")
    flags = []
    if env.get("is_termux"):
        flags.append("Termux")
    if env.get("is_proot"):
        flags.append("proot")
    if env.get("is_android"):
        flags.append("Android")
    lines.append(f"Runtime: {', '.join(flags) if flags else 'standard Linux/Unix'}")
    if env.get("distro"):
        lines.append(f"Distro: {env['distro']}")
    lines.append(f"Project filesystem: {env.get('project_fs') or 'unknown'} (watcher: {'inotify' if env.get('inotify_expected') else 'polling'})")
    lines.append(
        f"Resources: {env.get('cpu_count')} CPUs, {env.get('mem_available_mb')}/{env.get('mem_total_mb')} MB RAM free, "
        f"{env.get('disk_free_mb')}/{env.get('disk_total_mb')} MB disk free"
    )
    lines.append("")
    tools = report.get("tools", {})
    lines.append("Tools:")
    if tools:
        for name, path in tools.items():
            lines.append(f"  ✅ {name}: {path}")
    missing_key = [t for t in ("ssh", "rsync", "git") if t in report.get("missing_tools", [])]
    if missing_key:
        lines.append(f"  ⚠️  missing core tools: {', '.join(missing_key)}")
    lines.append("")
    lines.append("Config:")
    if report.get("config_errors"):
        for err in report["config_errors"]:
            lines.append(f"  ❌ {err}")
    else:
        lines.append("  ✅ valid" if report.get("config") else "  (no Linumac.toml found)")
    lines.append("")
    backends = report.get("backends", {})
    lines.append("Backends:")
    if not backends:
        lines.append("  (none configured)")
    for bid, caps in backends.items():
        if caps.get("reachable"):
            status = "✅ reachable"
        elif caps.get("experimental"):
            status = "⚠️  experimental/unavailable"
        else:
            status = "❌ unreachable"
        exp = " [experimental]" if caps.get("experimental") else ""
        lines.append(f"  {bid}: {status}{exp} — {caps.get('notes', '')}")
    lines.append("")
    lines.append("Device providers:")
    devices = report.get("devices", {})
    if not devices:
        lines.append("  (none)")
    for pid, caps in devices.items():
        if caps.get("available"):
            status = "✅ available"
        else:
            status = "❌ unavailable"
        exp = " [experimental]" if caps.get("experimental") else ""
        lines.append(f"  {pid}: {status}{exp} — {caps.get('notes', '')}")
    return "\n".join(lines)

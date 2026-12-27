"""Linumac configuration: Linumac.toml parsing, serialization, and precedence."""

from __future__ import annotations

import copy
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from linumac.util import user_config_dir


DEFAULT_PORT = 4310
DEFAULT_HOST = "127.0.0.1"

_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(key: str) -> str:
    return key if _KEY_RE.match(key) else _toml_str(key)


def _toml_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + inner + " }"
    raise TypeError(f"Unsupported TOML value: {value!r}")


@dataclass
class ProjectSettings:
    name: str = "MyApp"
    bundle_id: str = "com.example.myapp"
    template: str = "swiftui-app"
    deployment_target: str = "16.0"
    scheme: str = "MyApp"
    team_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "bundle_id": self.bundle_id,
            "template": self.template,
            "deployment_target": self.deployment_target,
            "scheme": self.scheme,
            **({"team_id": self.team_id} if self.team_id else {}),
        }


@dataclass
class BuildSettings:
    backend: str = ""
    configuration: str = "Debug"
    prune_keep: int = 10

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "configuration": self.configuration,
            "prune_keep": self.prune_keep,
        }


@dataclass
class BackendConfig:
    id: str
    type: str
    options: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.options.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, **self.options}


@dataclass
class DeviceSettings:
    installer: str = "auto"

    def to_dict(self) -> dict[str, Any]:
        return {"installer": self.installer}


@dataclass
class UiSettings:
    theme: str = "dark"

    def to_dict(self) -> dict[str, Any]:
        return {"theme": self.theme}


@dataclass
class LinumacConfig:
    project: ProjectSettings = field(default_factory=ProjectSettings)
    build: BuildSettings = field(default_factory=BuildSettings)
    backends: dict[str, BackendConfig] = field(default_factory=dict)
    devices: DeviceSettings = field(default_factory=DeviceSettings)
    ui: UiSettings = field(default_factory=UiSettings)
    path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "project": self.project.to_dict(),
            "build": self.build.to_dict(),
            "devices": self.devices.to_dict(),
            "ui": self.ui.to_dict(),
        }
        if self.backends:
            data["backends"] = {bid: b.to_dict() for bid, b in self.backends.items()}
        return data

    def to_toml(self) -> str:
        lines: list[str] = []
        lines.append("[project]")
        for key, value in self.project.to_dict().items():
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        lines.append("")
        lines.append("[build]")
        for key, value in self.build.to_dict().items():
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        for bid, backend in self.backends.items():
            lines.append("")
            lines.append(f"[backends.{_toml_key(bid)}]")
            for key, value in backend.to_dict().items():
                lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        lines.append("")
        lines.append("[devices]")
        for key, value in self.devices.to_dict().items():
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        lines.append("")
        lines.append("[ui]")
        for key, value in self.ui.to_dict().items():
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        lines.append("")
        return "\n".join(lines)

    def save(self, path: Path | None = None) -> Path:
        target = path or self.path
        if target is None:
            raise ValueError("No config path set")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_toml(), encoding="utf-8")
        self.path = target
        return target

    @classmethod
    def from_dict(cls, data: dict[str, Any], path: Path | None = None) -> "LinumacConfig":
        proj_raw = data.get("project") or {}
        build_raw = data.get("build") or {}
        devices_raw = data.get("devices") or {}
        ui_raw = data.get("ui") or {}
        cfg = cls(
            project=ProjectSettings(
                name=str(proj_raw.get("name", "MyApp")),
                bundle_id=str(proj_raw.get("bundle_id", "com.example.myapp")),
                template=str(proj_raw.get("template", "swiftui-app")),
                deployment_target=str(proj_raw.get("deployment_target", "16.0")),
                scheme=str(proj_raw.get("scheme", proj_raw.get("name", "MyApp"))),
                team_id=str(proj_raw.get("team_id", "")),
            ),
            build=BuildSettings(
                backend=str(build_raw.get("backend", "")),
                configuration=str(build_raw.get("configuration", "Debug")),
                prune_keep=int(build_raw.get("prune_keep", 10)),
            ),
            devices=DeviceSettings(installer=str(devices_raw.get("installer", "auto"))),
            ui=UiSettings(theme=str(ui_raw.get("theme", "dark"))),
            path=path,
        )
        for bid, raw in (data.get("backends") or {}).items():
            if not isinstance(raw, dict):
                continue
            opts = {k: v for k, v in raw.items() if k != "type"}
            cfg.backends[str(bid)] = BackendConfig(
                id=str(bid), type=str(raw.get("type", "")), options=opts
            )
        return cfg

    @classmethod
    def from_file(cls, path: Path) -> "LinumacConfig":
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
        return cls.from_dict(data, path=path)


def project_config_path(project_root: Path) -> Path:
    return Path(project_root) / "Linumac.toml"


def load_config(project_root: Path | None = None, *, merge_user: bool = True) -> LinumacConfig:
    """Load project Linumac.toml merged over user config defaults."""
    user_cfg: LinumacConfig | None = None
    if merge_user:
        user_path = user_config_dir() / "config.toml"
        if user_path.is_file():
            try:
                user_cfg = LinumacConfig.from_file(user_path)
            except (OSError, tomllib.TOMLDecodeError):
                user_cfg = None

    project_path = project_config_path(project_root) if project_root else None
    if project_path and project_path.is_file():
        try:
            cfg = LinumacConfig.from_file(project_path)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"Invalid {project_path}: {exc}") from exc
    else:
        cfg = LinumacConfig(path=project_path)

    if user_cfg:
        # User-level defaults fill gaps, project values win.
        merged_backends = copy.deepcopy(user_cfg.backends)
        merged_backends.update(cfg.backends)
        cfg.backends = merged_backends
        if not cfg.build.backend and user_cfg.build.backend:
            cfg.build.backend = user_cfg.build.backend
        if not cfg.project.team_id and user_cfg.project.team_id:
            cfg.project.team_id = user_cfg.project.team_id
        if cfg.ui.theme == "dark" and user_cfg.ui.theme:
            cfg.ui.theme = user_cfg.ui.theme
    return cfg


def save_config(cfg: LinumacConfig, project_root: Path) -> Path:
    path = project_config_path(project_root)
    return cfg.save(path)


def default_project_config(
    name: str,
    bundle_id: str,
    template: str = "swiftui-app",
    deployment_target: str = "16.0",
    team_id: str = "",
) -> LinumacConfig:
    scheme = re.sub(r"[^A-Za-z0-9_]", "", name) or "MyApp"
    return LinumacConfig(
        project=ProjectSettings(
            name=name,
            bundle_id=bundle_id,
            template=template,
            deployment_target=deployment_target,
            scheme=scheme,
            team_id=team_id,
        ),
        build=BuildSettings(),
    )


def validate_config(cfg: LinumacConfig) -> list[str]:
    """Return human-readable validation warnings/errors."""
    errors: list[str] = []
    if not cfg.project.name:
        errors.append("project.name is empty")
    if not re.match(r"^[A-Za-z0-9_.-]+$", cfg.project.bundle_id or ""):
        errors.append("project.bundle_id must look like com.example.app")
    if cfg.build.configuration not in ("Debug", "Release"):
        errors.append("build.configuration must be Debug or Release")
    if cfg.build.prune_keep < 1:
        errors.append("build.prune_keep must be >= 1")
    if cfg.build.backend and cfg.build.backend not in cfg.backends:
        errors.append(f"build.backend '{cfg.build.backend}' is not defined under [backends]")
    known_types = {"ssh-mac", "github-actions", "local-cross", "mac-vm"}
    try:
        from linumac.backends.registry import available_types

        known_types |= set(available_types())
    except Exception:  # noqa: BLE001
        pass
    for bid, backend in cfg.backends.items():
        if backend.type not in known_types:
            errors.append(f"backend '{bid}' has unknown type '{backend.type}'")
    return errors

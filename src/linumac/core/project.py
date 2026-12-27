"""Project scaffolding, templates, import, and workspace path jail."""

from __future__ import annotations

import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

from linumac.config import (
    LinumacConfig,
    default_project_config,
    project_config_path,
    save_config,
)
from linumac.util import templates_root


class ProjectError(Exception):
    pass


class PathJailError(ProjectError):
    pass


TEXT_SUFFIXES = {
    ".swift", ".yml", ".yaml", ".toml", ".json", ".md", ".txt", ".plist",
    ".sh", ".py", ".c", ".h", ".m", ".mm", ".pbxproj", ".xcconfig", ".resolved",
    ".gitignore", ".xml", ".html", ".css", ".js", ".ts", ".kt", ".rs", ".tetra",
}


def list_templates() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    root = templates_root()
    if not root.is_dir():
        return result
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        meta: dict[str, Any] = {"name": entry.name, "description": ""}
        meta_file = entry / "template.toml"
        if meta_file.is_file():
            try:
                with open(meta_file, "rb") as fh:
                    loaded = tomllib.load(fh)
                if isinstance(loaded.get("template"), dict):
                    loaded = loaded["template"]
                meta.update({k: v for k, v in loaded.items() if isinstance(v, (str, int, bool))})
            except (OSError, tomllib.TOMLDecodeError):
                pass
        result[entry.name] = meta
    return result


def _substitute(text: str, placeholders: dict[str, str]) -> str:
    for key, value in placeholders.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def _is_text_file(path: Path) -> bool:
    if path.name.startswith(".") and path.name not in (".gitignore",):
        return False
    if path.suffix in TEXT_SUFFIXES:
        return True
    try:
        chunk = path.read_bytes()[:1024]
    except OSError:
        return False
    if b"\x00" in chunk:
        return False
    return True


def _resolve_template(template: str) -> Path:
    candidate = Path(template).expanduser()
    if candidate.is_dir():
        return candidate.resolve()
    root = templates_root() / template
    if root.is_dir():
        return root.resolve()
    available = ", ".join(sorted(list_templates().keys())) or "(none)"
    raise ProjectError(f"Unknown template '{template}'. Available: {available}")


def scaffold_project(
    directory: Path,
    template: str = "swiftui-app",
    name: str | None = None,
    bundle_id: str | None = None,
    deployment_target: str = "16.0",
    team_id: str = "",
    force: bool = False,
) -> LinumacConfig:
    """Create a new Linumac project from a template."""
    directory = Path(directory).expanduser().resolve()
    if directory.exists() and any(directory.iterdir()) and not force:
        raise ProjectError(f"Directory is not empty: {directory} (use --force to overwrite)")
    template_dir = _resolve_template(template)
    app_name = name or _sanitize_name(directory.name)
    scheme = re.sub(r"[^A-Za-z0-9_]", "", app_name) or "MyApp"
    bundle = bundle_id or f"com.example.{scheme.lower()}"

    placeholders = {
        "APP_NAME": app_name,
        "SAFE_NAME": scheme,
        "SCHEME": scheme,
        "BUNDLE_ID": bundle,
        "TEAM_ID": team_id,
        "DEPLOYMENT_TARGET": deployment_target,
        "DEPLOYMENT_TARGET_MAJOR": deployment_target.split(".")[0] or "16",
        "TEMPLATE": template,
    }

    directory.mkdir(parents=True, exist_ok=True)
    for src in sorted(template_dir.rglob("*")):
        rel = src.relative_to(template_dir)
        if rel.as_posix() == "template.toml":
            continue
        rel_text = _substitute(rel.as_posix(), placeholders)
        dst = directory / rel_text
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if _is_text_file(src):
            content = src.read_text(encoding="utf-8")
            dst.write_text(_substitute(content, placeholders), encoding="utf-8")
        else:
            shutil.copy2(src, dst)
        try:
            mode = src.stat().st_mode
            os.chmod(dst, mode)
        except OSError:
            pass

    cfg = default_project_config(
        name=app_name,
        bundle_id=bundle,
        template=template,
        deployment_target=deployment_target,
        team_id=team_id,
    )
    save_config(cfg, directory)

    gitignore = directory / ".gitignore"
    lines = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.is_file() else []
    for entry in (".linumac/", "DerivedData/", ".build/"):
        if entry not in lines:
            lines.append(entry)
    gitignore.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return cfg


def _sanitize_name(raw: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", raw)
    joined = "".join(p[:1].upper() + p[1:] for p in parts if p)
    if not joined:
        return "MyApp"
    if joined[0].isdigit():
        joined = "App" + joined
    return joined


def detect_project_kind(path: Path) -> tuple[str, str]:
    """Return (kind, name) where kind is xcodeproj|project.yml|package|unknown."""
    if path.is_dir():
        xcodeprojs = sorted(path.glob("*.xcodeproj"))
        if xcodeprojs:
            return "xcodeproj", xcodeprojs[0].stem
        if (path / "project.yml").is_file():
            name = path.name
            try:
                for line in (path / "project.yml").read_text(encoding="utf-8").splitlines():
                    m = re.match(r"^\s*name:\s*(\S+)", line)
                    if m:
                        name = m.group(1).strip("'\"")
                        break
            except OSError:
                pass
            return "project.yml", name
        if (path / "Package.swift").is_file():
            return "package", path.name
    return "unknown", path.name


def import_project(directory: Path, force: bool = False) -> LinumacConfig:
    """Write a minimal Linumac.toml for an existing Xcode/SwiftPM project."""
    directory = Path(directory).expanduser().resolve()
    if not directory.is_dir():
        raise ProjectError(f"Not a directory: {directory}")
    cfg_path = project_config_path(directory)
    if cfg_path.exists() and not force:
        raise ProjectError(f"{cfg_path} already exists (use --force to overwrite)")
    kind, name = detect_project_kind(directory)
    if kind == "unknown":
        raise ProjectError(
            "No .xcodeproj, project.yml, or Package.swift found in " + str(directory)
        )
    app_name = _sanitize_name(name)
    bundle = f"com.example.{app_name.lower()}"
    cfg = default_project_config(
        name=app_name,
        bundle_id=bundle,
        template="existing",
    )
    save_config(cfg, directory)
    return cfg


class PathJail:
    """Confine filesystem operations to a project root."""

    def __init__(self, root: Path):
        self.root = Path(root).expanduser().resolve()

    def resolve(self, rel: str | os.PathLike[str], *, allow_root: bool = False) -> Path:
        raw = str(rel).replace("\\", "/")
        if "\x00" in raw:
            raise PathJailError("Invalid path")
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve(strict=False)
        if resolved == self.root:
            if allow_root:
                return resolved
            raise PathJailError("Path refers to project root")
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise PathJailError(f"Path escapes project root: {raw}") from exc
        return resolved

    def relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def resolve_for_delete(self, rel: str | os.PathLike[str]) -> Path:
        """Resolve a path for deletion/rename without following a final symlink."""
        raw = str(rel).replace("\\", "/")
        if "\x00" in raw:
            raise PathJailError("Invalid path")
        candidate = Path(raw)
        if candidate.is_absolute():
            try:
                candidate.relative_to(self.root)
            except ValueError as exc:
                raise PathJailError(f"Path escapes project root: {raw}") from exc
            rel_parts = candidate.parts[len(self.root.parts):]
        else:
            rel_parts = candidate.parts
        if any(part == ".." for part in rel_parts):
            raise PathJailError(f"Path traversal rejected: {raw}")
        current = self.root
        for part in rel_parts[:-1] if rel_parts else []:
            if part in ("", "."):
                continue
            current = (current / part).resolve(strict=False)
            try:
                current.relative_to(self.root)
            except ValueError as exc:
                raise PathJailError(f"Path escapes project root: {raw}") from exc
        target = current / rel_parts[-1] if rel_parts else self.root
        if target == self.root:
            raise PathJailError("Refusing to modify project root")
        return target

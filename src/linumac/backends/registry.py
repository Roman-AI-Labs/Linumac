"""Backend registry, factory, and trusted plugin loader."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any, Callable

from linumac.backends.base import BuildBackend
from linumac.backends.github_actions import GitHubActionsBackend
from linumac.backends.local_cross import LocalCrossBackend
from linumac.backends.ssh_mac import SSHMacBackend
from linumac.config import BackendConfig, LinumacConfig
from linumac.util import user_config_dir


_BACKEND_TYPES: dict[str, type[BuildBackend]] = {
    "ssh-mac": SSHMacBackend,
    "github-actions": GitHubActionsBackend,
    "local-cross": LocalCrossBackend,
}


def register_backend_type(type_name: str, cls: type[BuildBackend]) -> None:
    _BACKEND_TYPES[type_name] = cls


def available_types() -> list[str]:
    return sorted(_BACKEND_TYPES.keys())


def create_backend(
    backend_id: str,
    config: BackendConfig,
    project_root: Path,
    project_config: LinumacConfig | None = None,
) -> BuildBackend:
    cls = _BACKEND_TYPES.get(config.type)
    if cls is None:
        raise ValueError(f"Unknown backend type '{config.type}' for backend '{backend_id}'")
    return cls(backend_id, config, project_root, project_config)


def create_backend_from_config(
    backend_id: str,
    project_root: Path,
    project_config: LinumacConfig | None = None,
) -> BuildBackend:
    if project_config is None:
        from linumac.config import load_config

        project_config = load_config(project_root)
    if backend_id not in project_config.backends:
        known = ", ".join(project_config.backends.keys()) or "(none)"
        raise KeyError(f"Backend '{backend_id}' not found. Configured: {known}")
    return create_backend(backend_id, project_config.backends[backend_id], project_root, project_config)


def load_plugins(on_register: Callable[[Path], None] | None = None) -> list[str]:
    """Load trusted plugin modules from ~/.config/linumac/plugins/*.py."""
    loaded: list[str] = []
    plugin_dir = user_config_dir() / "plugins"
    if not plugin_dir.is_dir():
        return loaded
    for path in sorted(plugin_dir.glob("*.py")):
        try:
            mod_name = f"linumac_plugin_{path.stem}"
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            spec.loader.exec_module(module)
            if hasattr(module, "register"):
                module.register(sys.modules[__name__])
            loaded.append(path.name)
            if on_register:
                on_register(path)
        except Exception as exc:  # noqa: BLE001
            print(f"linumac: failed to load plugin {path.name}: {exc}", file=sys.stderr)
    return loaded

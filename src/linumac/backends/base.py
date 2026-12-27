"""Build backend protocol and shared data types."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class Capabilities:
    reachable: bool = False
    tools: list[str] = field(default_factory=list)
    supports_build: bool = False
    supports_signing: bool = False
    supports_lsp: bool = False
    supports_simulator: bool = False
    supports_device_install: bool = False
    experimental: bool = False
    notes: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Diagnostic:
    path: str
    line: int
    column: int
    severity: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BuildRequest:
    project_root: Path
    scheme: str
    configuration: str = "Debug"
    bundle_id: str = ""
    deployment_target: str = "16.0"
    team_id: str = ""
    export_method: str = "development"
    extra_flags: list[str] = field(default_factory=list)
    work_dir: Path | None = None


@dataclass
class BuildResult:
    status: str  # success | failed | cancelled
    artifact_path: str | None = None
    bundle_id: str | None = None
    logs_path: str | None = None
    duration_ms: int = 0
    diagnostics: list[Diagnostic] = field(default_factory=list)
    backend_metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data


class LspEndpoint:
    def __init__(self, argv: list[str], env: dict[str, str] | None = None, cwd: str | None = None):
        self.argv = argv
        self.env = env
        self.cwd = cwd


class SimulatorControl:
    def list_devices(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def screenshot(self, device: str | None = None) -> bytes:
        raise NotImplementedError

    def install(self, app_path: str, device: str | None = None) -> None:
        raise NotImplementedError

    def launch(self, bundle_id: str, device: str | None = None) -> None:
        raise NotImplementedError


class BuildBackend:
    """Base class for build backends. Subclasses override what they support."""

    type = "base"

    def __init__(self, backend_id: str, config: Any, project_root: Path, project_config: Any = None):
        self.id = backend_id
        self.config = config
        self.project_root = Path(project_root).expanduser().resolve()
        self.project_config = project_config
        self._capabilities: Capabilities | None = None
        self._capabilities_at = 0.0

    def probe(self, *, use_cache: bool = False) -> Capabilities:
        raise NotImplementedError

    def build(
        self,
        req: BuildRequest,
        on_log: Callable[[str], None],
        cancel: threading.Event,
    ) -> BuildResult:
        raise NotImplementedError

    def install(self, artifact: Path, device: Any, on_log: Callable[[str], None]) -> None:
        raise NotImplementedError(f"Backend '{self.id}' does not support device install")

    def lsp(self) -> LspEndpoint | None:
        return None

    def simulator(self) -> SimulatorControl | None:
        return None

    def cancel_remote(self, req: BuildRequest) -> None:
        """Optional hook to clean up remote work after local cancellation."""
        return None

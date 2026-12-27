"""Build manager: queue, run backends, stream logs, store artifacts."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from linumac.backends.base import BuildRequest, BuildResult
from linumac.backends.registry import create_backend
from linumac.config import LinumacConfig, load_config
from linumac.core.artifacts import ArtifactStore, BuildRecord
from linumac.daemon.hub import Hub
from linumac.util import now_iso, redact


class BuildError(Exception):
    pass


class BuildManager:
    def __init__(
        self,
        project_root: Path,
        config: LinumacConfig | None = None,
        hub: Hub | None = None,
        *,
        store: ArtifactStore | None = None,
        backend_factory: Callable[..., Any] | None = None,
    ):
        self.project_root = Path(project_root).expanduser().resolve()
        self.config = config or load_config(self.project_root)
        self.hub = hub or Hub()
        self.store = store or ArtifactStore(self.project_root, keep=self.config.build.prune_keep)
        self.backend_factory = backend_factory or create_backend
        self._lock = threading.RLock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._backends: dict[str, Any] = {}
        self.store.mark_interrupted()

    def set_config(self, config: LinumacConfig) -> None:
        with self._lock:
            self.config = config
            self.store.keep = max(1, config.build.prune_keep)

    def _resolve_backend_id(self, backend_id: str | None) -> str:
        bid = backend_id or self.config.build.backend
        if not bid:
            if len(self.config.backends) == 1:
                bid = next(iter(self.config.backends))
            else:
                raise BuildError("No backend specified and build.backend is not configured")
        if bid not in self.config.backends:
            raise BuildError(f"Backend '{bid}' is not configured")
        return bid

    def _get_backend(self, backend_id: str) -> Any:
        with self._lock:
            if backend_id not in self._backends:
                bcfg = self.config.backends[backend_id]
                self._backends[backend_id] = self.backend_factory(
                    backend_id, bcfg, self.project_root, self.config
                )
            return self._backends[backend_id]

    def invalidate_backend(self, backend_id: str | None = None) -> None:
        with self._lock:
            if backend_id is None:
                self._backends.clear()
            else:
                self._backends.pop(backend_id, None)

    def start_build(
        self,
        *,
        backend: str | None = None,
        configuration: str | None = None,
        scheme: str | None = None,
        extra_flags: list[str] | None = None,
        team_id: str | None = None,
        export_method: str | None = None,
    ) -> BuildRecord:
        backend_id = self._resolve_backend_id(backend)
        cfg = self.config
        rec = self.store.new_build(
            backend=backend_id,
            scheme=scheme or cfg.project.scheme or cfg.project.name,
            configuration=configuration or cfg.build.configuration,
        )
        rec.bundle_id = cfg.project.bundle_id
        self.store.update(rec)
        cancel = threading.Event()
        with self._lock:
            self._cancel_events[rec.id] = cancel
        thread = threading.Thread(
            target=self._run_build,
            args=(rec, backend_id, extra_flags or [], team_id, export_method, cancel),
            name=f"linumac-build-{rec.id}",
            daemon=True,
        )
        with self._lock:
            self._threads[rec.id] = thread
        self._publish_status(rec)
        thread.start()
        return rec

    def _publish_status(self, rec: BuildRecord) -> None:
        self.hub.publish(f"build.status.{rec.id}", {"type": "status", "build": rec.to_dict()})
        self.hub.publish("builds", {"type": "update", "build": rec.to_dict()})

    def _run_build(
        self,
        rec: BuildRecord,
        backend_id: str,
        extra_flags: list[str],
        team_id: str | None,
        export_method: str | None,
        cancel: threading.Event,
    ) -> None:
        started_monotonic = time.monotonic()
        rec.status = "running"
        rec.started_at = now_iso()
        self.store.update(rec)
        self._publish_status(rec)
        log_path = self.store.log_file(rec)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_lock = threading.Lock()
        log_fh = open(log_path, "a", encoding="utf-8", buffering=1)

        def on_log(line: str) -> None:
            clean = redact(str(line).rstrip("\r\n"))
            with log_lock:
                try:
                    log_fh.write(clean + "\n")
                except ValueError:
                    pass
            self.hub.publish(f"build.log.{rec.id}", {"type": "log", "line": clean})

        try:
            backend = self._get_backend(backend_id)
            bcfg = self.config.backends[backend_id]
            req = BuildRequest(
                project_root=self.project_root,
                scheme=rec.scheme,
                configuration=rec.configuration,
                bundle_id=self.config.project.bundle_id,
                deployment_target=self.config.project.deployment_target,
                team_id=team_id if team_id is not None else str(bcfg.get("team_id", self.config.project.team_id) or ""),
                export_method=export_method or str(bcfg.get("export_method", "development")),
                extra_flags=extra_flags,
                work_dir=self.store.build_dir(rec.id) / "work",
            )
            on_log(f"[linumac] build {rec.id} on backend {backend_id} ({rec.scheme}, {rec.configuration})")
            result: BuildResult = backend.build(req, on_log, cancel)
            if cancel.is_set() and result.status not in ("success",):
                result.status = "cancelled"
            rec.error = result.error
            rec.bundle_id = result.bundle_id or rec.bundle_id
            rec.duration_ms = result.duration_ms or int((time.monotonic() - started_monotonic) * 1000)
            rec.diagnostics = [d.to_dict() if hasattr(d, "to_dict") else dict(d) for d in result.diagnostics]
            rec.backend_metadata = result.backend_metadata or {}
            final_status = result.status
            if result.artifact_path and Path(result.artifact_path).exists():
                try:
                    artifact = self.store.add_artifact(rec, Path(result.artifact_path))
                    on_log(f"[linumac] artifact stored: {artifact.name}")
                    work = self.store.build_dir(rec.id) / "work"
                    if work.is_dir() and artifact.resolve() != work.resolve():
                        shutil.rmtree(work, ignore_errors=True)
                except Exception as exc:  # noqa: BLE001
                    on_log(f"[linumac] failed to store artifact: {exc}")
                    final_status = "failed"
                    rec.error = rec.error or f"artifact storage failed: {exc}"
            # Publish success/failure only after the artifact is stored, so pollers
            # never observe a terminal status without its artifact metadata.
            rec.status = final_status
        except Exception as exc:  # noqa: BLE001
            rec.status = "cancelled" if cancel.is_set() else "failed"
            rec.error = str(exc) if not cancel.is_set() else "cancelled"
            rec.duration_ms = int((time.monotonic() - started_monotonic) * 1000)
            try:
                on_log(f"[linumac] build error: {exc}")
            except Exception:  # noqa: BLE001
                pass
        finally:
            rec.finished_at = now_iso()
            if rec.duration_ms is None:
                rec.duration_ms = int((time.monotonic() - started_monotonic) * 1000)
            try:
                log_fh.close()
            except OSError:
                pass
            self.store.update(rec)
            self._publish_status(rec)
            self.hub.publish(f"build.diagnostics.{rec.id}", {"type": "diagnostics", "diagnostics": rec.diagnostics})
            try:
                self.store.prune(self.config.build.prune_keep)
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._cancel_events.pop(rec.id, None)

    def cancel(self, build_id: str) -> BuildRecord:
        rec = self.store.get(build_id)
        if not rec:
            raise KeyError(build_id)
        with self._lock:
            event = self._cancel_events.get(build_id)
        if event is not None:
            event.set()
        elif rec.status == "queued":
            rec.status = "cancelled"
            rec.finished_at = now_iso()
            self.store.update(rec)
            self._publish_status(rec)
        return rec

    def get(self, build_id: str) -> BuildRecord | None:
        return self.store.get(build_id)

    def list(self) -> list[BuildRecord]:
        return self.store.list()

    def wait(self, build_id: str, timeout: float = 60.0) -> BuildRecord:
        with self._lock:
            thread = self._threads.get(build_id)
        if thread:
            thread.join(timeout=timeout)
        rec = self.store.get(build_id)
        if not rec:
            raise KeyError(build_id)
        return rec

    def is_running(self, build_id: str) -> bool:
        with self._lock:
            thread = self._threads.get(build_id)
        return bool(thread and thread.is_alive())

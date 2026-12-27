"""REST API handlers for the Linumac daemon."""

from __future__ import annotations

import json
import mimetypes
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote

from linumac import __version__
from linumac.backends.registry import available_types, create_backend
from linumac.backends.github_actions import GitHubActionsBackend
from linumac.config import (
    BackendConfig,
    BuildSettings,
    DeviceSettings,
    LinumacConfig,
    ProjectSettings,
    UiSettings,
    save_config,
    validate_config,
)
from linumac.core.artifacts import ArtifactStore
from linumac.core.fs import FileService
from linumac.core.project import (
    PathJailError,
    ProjectError,
    list_templates,
)
from linumac.core.proc import run_command
from linumac.daemon.builds import BuildError, BuildManager
from linumac.daemon.hub import Hub
from linumac.daemon.lsp_sessions import LspError, LspSessionManager
from linumac.daemon.terminal import TerminalManager
from linumac.devices.lan_sideload import build_export_payload
from linumac.devices.registry import DeviceManager
from linumac.proot.detect import detect_environment


@dataclass
class Response:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    file_path: Path | None = None

    @classmethod
    def json(cls, data: Any, status: int = 200, headers: dict[str, str] | None = None) -> "Response":
        payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
        merged = {"Content-Type": "application/json; charset=utf-8"}
        if headers:
            merged.update(headers)
        return cls(status=status, headers=merged, body=payload)

    @classmethod
    def text(cls, text: str, status: int = 200) -> "Response":
        return cls(status=status, headers={"Content-Type": "text/plain; charset=utf-8"}, body=text.encode("utf-8"))


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class API:
    def __init__(self, daemon: Any):
        self.daemon = daemon
        self.project_root: Path = daemon.project_root
        self.config: LinumacConfig = daemon.config
        self.hub: Hub = daemon.hub
        self.auth = daemon.auth
        self.fs = FileService(self.project_root)
        self.store: ArtifactStore = daemon.store
        self.builds: BuildManager = daemon.builds
        self.devices: DeviceManager = daemon.devices
        self.terminals: TerminalManager = daemon.terminals
        self.lsp: LspSessionManager = daemon.lsp
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._device_log_cancels: dict[str, threading.Event] = {}
        self._device_log_lock = threading.Lock()

    # ---- helpers ------------------------------------------------------

    def _cached(self, key: str, ttl: float, fn):
        now = time.monotonic()
        entry = self._cache.get(key)
        if entry and (now - entry[0]) < ttl:
            return entry[1]
        value = fn()
        self._cache[key] = (now, value)
        return value

    def _invalidate_cache(self) -> None:
        self._cache.clear()

    def _save_config(self) -> None:
        save_config(self.config, self.project_root)
        self.daemon.apply_config(self.config)

    def _json_body(self, body: bytes) -> dict[str, Any]:
        if not body:
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ApiError(400, f"Invalid JSON body: {exc}") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "JSON body must be an object")
        return data

    def _q(self, query: str, key: str, default: str | None = None) -> str | None:
        params = parse_qs(query, keep_blank_values=True)
        values = params.get(key)
        return values[0] if values else default

    # ---- entry --------------------------------------------------------

    def handle(self, method: str, path: str, query: str, body: bytes, headers: dict[str, str]) -> Response:
        try:
            return self._dispatch(method.upper(), path, query, body, headers)
        except ApiError as exc:
            return Response.json({"error": exc.message}, status=exc.status)
        except PathJailError as exc:
            return Response.json({"error": str(exc)}, status=403)
        except FileNotFoundError as exc:
            return Response.json({"error": f"Not found: {exc}"}, status=404)
        except FileExistsError as exc:
            return Response.json({"error": f"Already exists: {exc}"}, status=409)
        except KeyError as exc:
            msg = exc.args[0] if exc.args else "not found"
            return Response.json({"error": f"Not found: {msg}"}, status=404)
        except (ValueError, ProjectError, BuildError, LspError) as exc:
            return Response.json({"error": str(exc)}, status=400)
        except PermissionError as exc:
            return Response.json({"error": str(exc)}, status=403)
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            return Response.json({"error": f"Internal error: {exc}"}, status=500)

    def _dispatch(self, method: str, path: str, query: str, body: bytes, headers: dict[str, str]) -> Response:
        if not path.startswith("/api/"):
            raise ApiError(404, "Not an API endpoint")
        parts = [unquote(p) for p in path[len("/api/"):].split("/") if p != ""]
        if not parts:
            raise ApiError(404, "Unknown API endpoint")
        root = parts[0]

        if root == "state" and method == "GET" and len(parts) == 1:
            return Response.json(self.get_state())
        if root == "config":
            return self._config_routes(method, parts[1:], body)
        if root == "templates" and method == "GET":
            return Response.json({"templates": list_templates()})
        if root == "files":
            return self._files_routes(method, parts[1:], query, body)
        if root == "builds":
            return self._builds_routes(method, parts[1:], body)
        if root == "backends":
            return self._backends_routes(method, parts[1:], body)
        if root == "devices":
            return self._devices_routes(method, parts[1:], query, body)
        if root == "export" and method == "GET" and len(parts) == 2:
            return self._export_route(parts[1], query)
        if root == "terminal":
            return self._terminal_routes(method, parts[1:], body)
        if root == "lsp":
            return self._lsp_routes(method, parts[1:], body)
        if root == "git":
            return self._git_routes(method, parts[1:], query, body)
        raise ApiError(404, f"Unknown API endpoint: {method} {path}")

    # ---- state --------------------------------------------------------

    def get_state(self) -> dict[str, Any]:
        cfg = self.config

        def backend_caps() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for bid, bcfg in cfg.backends.items():
                try:
                    backend = create_backend(bid, bcfg, self.project_root, cfg)
                    caps = backend.probe(use_cache=True).to_dict()
                except Exception as exc:  # noqa: BLE001
                    caps = {"reachable": False, "notes": str(exc)}
                out.append(
                    {
                        "id": bid,
                        "type": bcfg.type,
                        "is_default": bid == cfg.build.backend,
                        "capabilities": caps,
                    }
                )
            return out

        def device_list() -> list[dict[str, Any]]:
            try:
                return [d.to_dict() for d in self.devices.list_devices()]
            except Exception:  # noqa: BLE001
                return []

        def provider_caps() -> dict[str, Any]:
            try:
                return self.devices.capabilities()
            except Exception as exc:  # noqa: BLE001
                return {"error": {"notes": str(exc)}}

        return {
            "version": __version__,
            "project_root": str(self.project_root),
            "project": cfg.project.to_dict(),
            "build": cfg.build.to_dict(),
            "devices_config": cfg.devices.to_dict(),
            "ui": cfg.ui.to_dict(),
            "config_errors": validate_config(cfg),
            "backends": self._cached("backends", 10.0, backend_caps),
            "devices": self._cached("devices", 3.0, device_list),
            "device_providers": self._cached("device_providers", 10.0, provider_caps),
            "builds": [r.to_dict() for r in self.builds.list()],
            "lsp": {
                "local_available": self.lsp.local_available(),
                "sessions": self.lsp.list(),
            },
            "templates": list_templates(),
            "environment": detect_environment(self.project_root).to_dict(),
            "watcher": {"mode": self.daemon.watcher_mode},
            "daemon": {
                "host": self.daemon.host,
                "port": self.daemon.port,
                "lan_urls": self.daemon.lan_urls(),
                "auth_required": True,
            },
        }

    # ---- config -------------------------------------------------------

    def _config_routes(self, method: str, rest: list[str], body: bytes) -> Response:
        if method == "GET" and not rest:
            return Response.json({"config": self.config.to_dict(), "errors": validate_config(self.config)})
        if method == "PUT" and not rest:
            data = self._json_body(body)
            cfg = self.config
            if isinstance(data.get("project"), dict):
                p = data["project"]
                proj = cfg.project
                for attr in ("name", "bundle_id", "template", "deployment_target", "scheme", "team_id"):
                    if attr in p:
                        setattr(proj, attr, str(p[attr]))
            if isinstance(data.get("build"), dict):
                b = data["build"]
                if "backend" in b:
                    cfg.build.backend = str(b["backend"] or "")
                if "configuration" in b:
                    cfg.build.configuration = str(b["configuration"])
                if "prune_keep" in b:
                    cfg.build.prune_keep = max(1, int(b["prune_keep"]))
            if isinstance(data.get("devices"), dict) and "installer" in data["devices"]:
                cfg.devices.installer = str(data["devices"]["installer"])
            if isinstance(data.get("ui"), dict) and "theme" in data["ui"]:
                cfg.ui.theme = str(data["ui"]["theme"])
            errors = validate_config(cfg)
            if errors:
                return Response.json({"error": "; ".join(errors), "errors": errors}, status=400)
            self._save_config()
            return Response.json({"config": cfg.to_dict(), "errors": []})
        raise ApiError(404, "Unknown config endpoint")

    # ---- files --------------------------------------------------------

    def _files_routes(self, method: str, rest: list[str], query: str, body: bytes) -> Response:
        action = rest[0] if rest else ""
        if action == "tree" and method == "GET":
            subpath = self._q(query, "path", "") or ""
            return Response.json({"entries": self.fs.tree(subpath)})
        if action == "read" and method == "GET":
            rel = self._q(query, "path")
            if not rel:
                raise ApiError(400, "path query parameter required")
            return Response.json(self.fs.read(rel))
        if action == "write" and method == "PUT":
            data = self._json_body(body) if body.lstrip().startswith(b"{") else {}
            if data:
                rel = data.get("path") or self._q(query, "path")
                content = data.get("content", "")
            else:
                rel = self._q(query, "path")
                content = body.decode("utf-8")
            if not rel:
                raise ApiError(400, "path required")
            return Response.json(self.fs.write(rel, content))
        if action == "create" and method == "POST":
            data = self._json_body(body)
            rel = data.get("path")
            if not rel:
                raise ApiError(400, "path required")
            return Response.json(
                self.fs.create(rel, kind=str(data.get("kind", "file")), content=str(data.get("content", ""))),
                status=201,
            )
        if action == "rename" and method == "POST":
            data = self._json_body(body)
            src = data.get("src") or data.get("from")
            dst = data.get("dst") or data.get("to")
            if not src or not dst:
                raise ApiError(400, "src and dst required")
            return Response.json(self.fs.rename(src, dst))
        if action == "delete" and method == "POST":
            data = self._json_body(body)
            rel = data.get("path")
            if not rel:
                raise ApiError(400, "path required")
            return Response.json(self.fs.delete(rel))
        if action == "search" and method == "POST":
            data = self._json_body(body)
            q = data.get("query", "")
            results = self.fs.search(
                str(q),
                regex=bool(data.get("regex", False)),
                case_sensitive=bool(data.get("case_sensitive", False)),
                max_results=int(data.get("max_results", 200)),
            )
            return Response.json({"results": results})
        raise ApiError(404, f"Unknown files endpoint: {method} {'/'.join(rest)}")

    # ---- builds -------------------------------------------------------

    def _builds_routes(self, method: str, rest: list[str], body: bytes) -> Response:
        if not rest and method == "GET":
            return Response.json({"builds": [r.to_dict() for r in self.builds.list()]})
        if not rest and method == "POST":
            data = self._json_body(body)
            rec = self.builds.start_build(
                backend=data.get("backend") or None,
                configuration=data.get("configuration") or None,
                scheme=data.get("scheme") or None,
                extra_flags=data.get("extra_flags") or None,
                team_id=data.get("team_id"),
                export_method=data.get("export_method"),
            )
            return Response.json({"build_id": rec.id, "build": rec.to_dict()}, status=201)
        if len(rest) >= 1:
            bid = rest[0]
            if len(rest) == 1 and method == "GET":
                rec = self.builds.get(bid)
                if not rec:
                    raise ApiError(404, f"Unknown build '{bid}'")
                return Response.json({"build": rec.to_dict()})
            if len(rest) == 2 and rest[1] == "cancel" and method == "POST":
                rec = self.builds.cancel(bid)
                return Response.json({"build": rec.to_dict()})
            if len(rest) == 2 and rest[1] == "log" and method == "GET":
                text = self.store.read_log(bid)
                return Response.text(text)
            if len(rest) == 2 and rest[1] == "artifact" and method == "GET":
                path = self.store.artifact_file(bid)
                if not path:
                    raise ApiError(404, "Artifact not available")
                ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                headers = {
                    "Content-Type": ctype,
                    "Content-Disposition": f'attachment; filename="{quote(path.name)}"',
                }
                return Response(status=200, headers=headers, file_path=path)
        raise ApiError(404, f"Unknown builds endpoint: {method} {'/'.join(rest)}")

    # ---- backends -----------------------------------------------------

    def _backends_routes(self, method: str, rest: list[str], body: bytes) -> Response:
        cfg = self.config
        if not rest and method == "GET":
            return Response.json(
                {
                    "backends": [
                        {"id": bid, "type": b.type, "options": b.options}
                        for bid, b in cfg.backends.items()
                    ],
                    "default": cfg.build.backend,
                    "types": available_types(),
                }
            )
        if not rest and method == "POST":
            data = self._json_body(body)
            bid = str(data.get("id") or "").strip()
            if not bid:
                raise ApiError(400, "backend id required")
            if "config" in data and isinstance(data["config"], dict):
                raw = dict(data["config"])
            else:
                raw = {k: v for k, v in data.items() if k != "id"}
            btype = str(raw.pop("type", ""))
            if not btype:
                raise ApiError(400, "backend type required")
            if btype not in available_types():
                raise ApiError(400, f"Unknown backend type '{btype}'. Available: {', '.join(available_types())}")
            cfg.backends[bid] = BackendConfig(id=bid, type=btype, options=raw)
            if not cfg.build.backend:
                cfg.build.backend = bid
            errors = validate_config(cfg)
            if errors:
                cfg.backends.pop(bid, None)
                raise ApiError(400, "; ".join(errors))
            self._save_config()
            self.builds.invalidate_backend(bid)
            self._invalidate_cache()
            return Response.json({"backend": {"id": bid, "type": btype, "options": raw}}, status=201)
        if rest:
            bid = rest[0]
            if len(rest) == 1 and method == "PUT":
                if bid not in cfg.backends:
                    raise ApiError(404, f"Unknown backend '{bid}'")
                data = self._json_body(body)
                existing = cfg.backends[bid]
                if "config" in data and isinstance(data["config"], dict):
                    raw = dict(data["config"])
                else:
                    raw = {k: v for k, v in data.items() if k != "id"}
                if "type" in raw:
                    btype = str(raw.pop("type"))
                    if btype not in available_types():
                        raise ApiError(400, f"Unknown backend type '{btype}'")
                    existing.type = btype
                existing.options.update(raw)
                self._save_config()
                self.builds.invalidate_backend(bid)
                self._invalidate_cache()
                return Response.json({"backend": {"id": bid, "type": existing.type, "options": existing.options}})
            if len(rest) == 1 and method == "DELETE":
                if bid not in cfg.backends:
                    raise ApiError(404, f"Unknown backend '{bid}'")
                cfg.backends.pop(bid)
                if cfg.build.backend == bid:
                    cfg.build.backend = ""
                self._save_config()
                self.builds.invalidate_backend(bid)
                self._invalidate_cache()
                return Response.json({"deleted": bid})
            if len(rest) == 2 and rest[1] == "test" and method == "POST":
                if bid not in cfg.backends:
                    raise ApiError(404, f"Unknown backend '{bid}'")
                backend = create_backend(bid, cfg.backends[bid], self.project_root, cfg)
                caps = backend.probe(use_cache=False).to_dict()
                return Response.json({"backend": bid, "capabilities": caps})
            if len(rest) == 2 and rest[1] == "workflow" and method == "POST":
                if bid not in cfg.backends:
                    raise ApiError(404, f"Unknown backend '{bid}'")
                backend = create_backend(bid, cfg.backends[bid], self.project_root, cfg)
                if not isinstance(backend, GitHubActionsBackend):
                    raise ApiError(400, "Workflow generation is only supported for github-actions backends")
                path = backend.generate_workflow()
                return Response.json({"path": str(path.relative_to(self.project_root))})
        raise ApiError(404, f"Unknown backends endpoint: {method} {'/'.join(rest)}")

    # ---- devices ------------------------------------------------------

    def _devices_routes(self, method: str, rest: list[str], query: str, body: bytes) -> Response:
        if not rest and method == "GET":
            refresh = self._q(query, "refresh")
            if refresh:
                self._cache.pop("devices", None)
            devices = self._cached("devices", 3.0, lambda: [d.to_dict() for d in self.devices.list_devices()])
            return Response.json(
                {
                    "devices": devices,
                    "providers": self._cached("device_providers", 10.0, self.devices.capabilities),
                }
            )
        if not rest:
            raise ApiError(404, "Unknown devices endpoint")
        udid = rest[0]
        if len(rest) == 2 and rest[1] == "install" and method == "POST":
            data = self._json_body(body)
            artifact_id = data.get("artifact_id") or data.get("build_id")
            if not artifact_id:
                raise ApiError(400, "artifact_id required")
            artifact = self.store.artifact_file(str(artifact_id))
            if not artifact:
                raise ApiError(404, f"No artifact for build '{artifact_id}'")
            channel = f"device.logs.{udid}"

            def on_log(line: str) -> None:
                self.hub.publish(channel, {"type": "log", "line": line})

            result = self.devices.install(artifact, udid, on_log)
            self._cache.pop("devices", None)
            return Response.json({"installed": True, **result})
        if len(rest) == 2 and rest[1] == "launch" and method == "POST":
            data = self._json_body(body)
            bundle_id = data.get("bundle_id") or self.config.project.bundle_id
            channel = f"device.logs.{udid}"

            def on_log(line: str) -> None:
                self.hub.publish(channel, {"type": "log", "line": line})

            result = self.devices.launch(str(bundle_id), udid, on_log)
            return Response.json({"launched": True, **result})
        if len(rest) == 2 and rest[1] == "pair" and method == "POST":
            result = self.devices.pair(udid)
            return Response.json(result)
        if len(rest) == 2 and rest[1] == "crashes" and method == "GET":
            reports = self.devices.crash_reports(udid)
            return Response.json({"crashes": reports})
        if len(rest) == 3 and rest[1] == "logs" and rest[2] == "start" and method == "POST":
            self.ensure_device_logs(udid)
            return Response.json({"streaming": True, "channel": f"device.logs.{udid}"})
        if len(rest) == 3 and rest[1] == "logs" and rest[2] == "stop" and method == "POST":
            self.stop_device_logs(udid)
            return Response.json({"streaming": False})
        raise ApiError(404, f"Unknown devices endpoint: {method} {'/'.join(rest)}")

    def ensure_device_logs(self, udid: str) -> None:
        with self._device_log_lock:
            existing = self._device_log_cancels.get(udid)
            if existing is not None and not existing.is_set():
                return
            cancel = threading.Event()
            self._device_log_cancels[udid] = cancel
        channel = f"device.logs.{udid}"

        def run() -> None:
            try:
                self.devices.stream_logs(
                    udid,
                    lambda line: self.hub.publish(channel, {"type": "log", "line": line}),
                    cancel,
                )
                self.hub.publish(channel, {"type": "exit"})
            except Exception as exc:  # noqa: BLE001
                self.hub.publish(channel, {"type": "error", "error": str(exc)})
            finally:
                with self._device_log_lock:
                    if self._device_log_cancels.get(udid) is cancel:
                        self._device_log_cancels.pop(udid, None)

        threading.Thread(target=run, name=f"linumac-devlogs-{udid}", daemon=True).start()

    def stop_device_logs(self, udid: str) -> None:
        with self._device_log_lock:
            cancel = self._device_log_cancels.pop(udid, None)
        if cancel:
            cancel.set()

    # ---- export -------------------------------------------------------

    def _export_route(self, artifact_id: str, query: str) -> Response:
        path = self.store.artifact_file(artifact_id)
        if not path:
            raise ApiError(404, f"No artifact for build '{artifact_id}'")
        rec = self.store.get(artifact_id)
        base = self._q(query, "base")
        if not base:
            lan = self.daemon.lan_urls()
            if lan:
                base = lan[0]
            else:
                scheme = "https" if self.daemon.tls_cert else "http"
                base = f"{scheme}://{self.daemon.host}:{self.daemon.port}"
        base = base.rstrip("/")
        token = self.auth.export_token(artifact_id)
        download_url = f"{base}/export/{quote(artifact_id)}?token={token}"
        payload = build_export_payload(download_url)
        payload["artifact"] = {
            "build_id": artifact_id,
            "name": path.name,
            "size": path.stat().st_size,
            "sha256": rec.sha256 if rec else None,
        }
        return Response.json(payload)

    # ---- terminal -----------------------------------------------------

    def _terminal_routes(self, method: str, rest: list[str], body: bytes) -> Response:
        if rest == ["sessions"] and method == "POST":
            data = self._json_body(body)
            info = self.terminals.create(
                cwd=data.get("cwd") if isinstance(data.get("cwd"), str) else None,
                rows=int(data.get("rows", 24)),
                cols=int(data.get("cols", 80)),
            )
            return Response.json(info, status=201)
        if len(rest) == 2 and rest[0] == "sessions" and method == "DELETE":
            closed = self.terminals.close(rest[1])
            return Response.json({"closed": closed})
        raise ApiError(404, f"Unknown terminal endpoint: {method} {'/'.join(rest)}")

    # ---- lsp ----------------------------------------------------------

    def _lsp_routes(self, method: str, rest: list[str], body: bytes) -> Response:
        if rest == ["sessions"] and method == "POST":
            data = self._json_body(body)
            info = self.lsp.create(
                prefer=str(data.get("prefer", "auto")),
                backend_id=data.get("backend") or None,
            )
            return Response.json(info, status=201)
        if len(rest) == 2 and rest[0] == "sessions" and method == "DELETE":
            closed = self.lsp.close(rest[1])
            return Response.json({"closed": closed})
        raise ApiError(404, f"Unknown lsp endpoint: {method} {'/'.join(rest)}")

    # ---- git ----------------------------------------------------------

    def _git(self, args: list[str], timeout: float = 30) -> Any:
        return run_command(["git", *args], cwd=self.project_root, timeout=timeout)

    def _git_routes(self, method: str, rest: list[str], query: str, body: bytes) -> Response:
        action = rest[0] if rest else ""
        if action == "status" and method == "GET":
            if not (self.project_root / ".git").exists():
                return Response.json({"is_repo": False, "branch": None, "changes": []})
            res = self._git(["status", "--porcelain=v1", "-b"])
            if res.returncode != 0:
                return Response.json({"is_repo": False, "branch": None, "changes": [], "error": res.output.strip()})
            branch = ""
            changes: list[dict[str, str]] = []
            for line in res.output.splitlines():
                if line.startswith("## "):
                    branch = line[3:].split("...")[0].strip()
                elif len(line) >= 4:
                    changes.append({"status": line[:2], "path": line[3:].strip()})
            return Response.json({"is_repo": True, "branch": branch, "changes": changes})
        if action == "diff" and method == "GET":
            rel = self._q(query, "path")
            args = ["diff"]
            if rel:
                args += ["--", rel]
            res = self._git(args)
            res2 = self._git(["diff", "--cached"] + (["--", rel] if rel else []))
            return Response.json({"diff": (res.output + res2.output)})
        if action == "commit" and method == "POST":
            data = self._json_body(body)
            message = str(data.get("message") or "").strip()
            if not message:
                raise ApiError(400, "commit message required")
            files = data.get("files")
            if files:
                add = self._git(["add", "--", *[str(f) for f in files]])
            else:
                add = self._git(["add", "-A"])
            if add.returncode != 0:
                raise ApiError(400, add.output.strip() or "git add failed")
            res = self._git(["commit", "-m", message])
            if res.returncode != 0:
                raise ApiError(400, res.output.strip() or "git commit failed")
            return Response.json({"committed": True, "output": res.output})
        if action == "branch" and method == "POST":
            data = self._json_body(body)
            name = str(data.get("name") or "").strip()
            if not name:
                raise ApiError(400, "branch name required")
            args = ["checkout", "-b", name] if data.get("create") else ["checkout", name]
            res = self._git(args)
            if res.returncode != 0:
                raise ApiError(400, res.output.strip() or "git checkout failed")
            return Response.json({"branch": name, "output": res.output})
        if action in ("push", "pull") and method == "POST":
            res = self._git([action], timeout=120)
            if res.returncode != 0:
                raise ApiError(400, res.output.strip() or f"git {action} failed")
            return Response.json({"ok": True, "output": res.output})
        raise ApiError(404, f"Unknown git endpoint: {method} {'/'.join(rest)}")

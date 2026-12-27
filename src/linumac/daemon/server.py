"""HTTP/WebSocket daemon server (stdlib only)."""

from __future__ import annotations

import json
import mimetypes
import os
import socket
import ssl
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from linumac import __version__
from linumac.config import LinumacConfig, load_config
from linumac.core.artifacts import ArtifactStore
from linumac.core.fs import FileWatcher
from linumac.daemon.api import API, ApiError, Response
from linumac.daemon.auth import AuthManager
from linumac.daemon.builds import BuildManager
from linumac.daemon.hub import Hub
from linumac.daemon.lsp_sessions import LspSessionManager
from linumac.daemon.terminal import TerminalManager
from linumac.daemon.ws import WSConnection
from linumac.devices.registry import DeviceManager
from linumac.util import ensure_dir, now_iso, read_json, web_root, write_json


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json",
}


class LinumacHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, daemon: "LinumacDaemon"):
        self.linumac_daemon = daemon
        super().__init__(server_address, handler_cls)

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class LinumacHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"Linumac/{__version__}"
    sys_version = ""

    @property
    def daemon(self) -> "LinumacDaemon":
        return self.server.linumac_daemon  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        if self.daemon.quiet:
            return
        # Avoid logging tokens from query strings.
        msg = fmt % args
        if "token=" in msg:
            msg = msg.split("token=", 1)[0] + "token=[REDACTED]"
        sys.stderr.write(f"[linumacd] {self.address_string()} {msg}\n")

    # ---- request dispatch --------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(Response(status=204, headers={"Allow": "GET, HEAD, POST, PUT, DELETE, OPTIONS"}))

    def _headers_dict(self) -> dict[str, str]:
        return {k: v for k, v in self.headers.items()}

    def _handle(self, method: str) -> None:
        try:
            split = urlsplit(self.path)
            raw_path = split.path
            path = unquote(raw_path)
            query = split.query
            headers = self._headers_dict()
            params = parse_qs(query, keep_blank_values=True)

            # Token bootstrap: /?token=... sets HttpOnly cookie and strips token.
            if method in ("GET", "HEAD") and path == "/" and "token" in params:
                token = params["token"][0]
                if self.daemon.auth.check_token(token):
                    self._send(
                        Response(
                            status=302,
                            headers={
                                "Location": "/",
                                "Set-Cookie": self.daemon.auth.cookie_header(),
                                "Cache-Control": "no-store",
                            },
                        )
                    )
                else:
                    self._send(Response.text("Invalid token", status=403))
                return

            if path == "/ws":
                self._handle_ws(method, query, headers)
                return

            if path.startswith("/export/"):
                self._handle_export(method, path, query, headers)
                return

            if path.startswith("/api/"):
                self._handle_api(method, path, query, headers)
                return

            if path.startswith("/static/"):
                path = path[len("/static"):]

            if method not in ("GET", "HEAD"):
                self._send(Response.json({"error": "Method not allowed"}, status=405))
                return
            self._serve_static(method, path)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._send(Response.json({"error": "Internal server error"}, status=500))
            except Exception:  # noqa: BLE001
                pass

    def _read_body(self) -> bytes:
        length_header = self.headers.get("Content-Length")
        if not length_header:
            return b""
        try:
            length = int(length_header)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if length < 0 or length > 64 * 1024 * 1024:
            raise ApiError(413, "Request body too large")
        return self.rfile.read(length) if length else b""

    # ---- API ----------------------------------------------------------

    def _handle_api(self, method: str, path: str, query: str, headers: dict[str, str]) -> None:
        auth = self.daemon.auth
        query_token = parse_qs(query).get("token", [None])[0]
        if not auth.is_authenticated(headers, query_token if path == "/api/state" else None):
            self._send(Response.json({"error": "Unauthorized"}, status=401, headers={"WWW-Authenticate": "Bearer"}))
            return
        if method not in ("GET", "HEAD"):
            origin = headers.get("Origin") or headers.get("origin")
            host = headers.get("Host") or headers.get("host")
            if not auth.origin_allowed(origin, host):
                self._send(Response.json({"error": "Origin not allowed"}, status=403))
                return
        try:
            body = self._read_body() if method not in ("GET", "HEAD") else b""
        except ApiError as exc:
            self._send(Response.json({"error": exc.message}, status=exc.status))
            return
        resp = self.daemon.api.handle(method if method != "HEAD" else "GET", path, query, body, headers)
        if method == "HEAD":
            resp = Response(status=resp.status, headers=resp.headers, body=b"")
        self._send(resp)

    # ---- export download ----------------------------------------------

    def _handle_export(self, method: str, path: str, query: str, headers: dict[str, str]) -> None:
        if method not in ("GET", "HEAD"):
            self._send(Response.json({"error": "Method not allowed"}, status=405))
            return
        artifact_id = unquote(path[len("/export/"):].strip("/"))
        params = parse_qs(query)
        token = params.get("token", [None])[0]
        auth = self.daemon.auth
        allowed = auth.verify_export_token(artifact_id, token) or auth.is_authenticated(headers)
        if not allowed:
            self._send(Response.json({"error": "Unauthorized"}, status=401))
            return
        artifact = self.daemon.store.artifact_file(artifact_id)
        if not artifact:
            self._send(Response.json({"error": "Artifact not found"}, status=404))
            return
        self._send(
            Response(
                status=200,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": f'attachment; filename="{artifact.name}"',
                },
                file_path=artifact,
            ),
            head_only=(method == "HEAD"),
        )

    # ---- static files -------------------------------------------------

    def _serve_static(self, method: str, path: str) -> None:
        root = self.daemon.web_root
        if not root.is_dir():
            self._send(Response.text("Web assets not found", status=503))
            return
        rel = path.lstrip("/")
        if not rel or rel.endswith("/"):
            rel = rel + "index.html"
        candidate = (root / rel).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            self._send(Response.text("Forbidden", status=403))
            return
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            # SPA fallback for extension-less routes; 404 for missing assets.
            if "." not in Path(rel).name:
                candidate = root / "index.html"
            else:
                self._send(Response.text("Not found", status=404))
                return
        if not candidate.is_file():
            self._send(Response.text("Not found", status=404))
            return
        ctype = CONTENT_TYPES.get(candidate.suffix.lower()) or mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        cache = "no-cache" if candidate.name in ("index.html", "sw.js") else "public, max-age=3600"
        headers = {"Content-Type": ctype, "Cache-Control": cache}
        self._send(Response(status=200, headers=headers, file_path=candidate), head_only=(method == "HEAD"))

    # ---- WebSocket ----------------------------------------------------

    def _handle_ws(self, method: str, query: str, headers: dict[str, str]) -> None:
        if method != "GET":
            self._send(Response.json({"error": "Method not allowed"}, status=405))
            return
        auth = self.daemon.auth
        token = parse_qs(query).get("token", [None])[0]
        if not auth.is_authenticated(headers, token):
            self._send(Response.json({"error": "Unauthorized"}, status=401))
            return
        origin = headers.get("Origin") or headers.get("origin")
        host = headers.get("Host") or headers.get("host")
        if not auth.origin_allowed(origin, host):
            self._send(Response.json({"error": "Origin not allowed"}, status=403))
            return
        upgrade = (headers.get("Upgrade") or headers.get("upgrade") or "").lower()
        if upgrade != "websocket":
            self._send(Response.json({"error": "Expected WebSocket upgrade"}, status=400))
            return
        try:
            ws = WSConnection.accept(self)
        except Exception as exc:  # noqa: BLE001
            self._send(Response.json({"error": f"WebSocket handshake failed: {exc}"}, status=400))
            return
        self.daemon.ws_connections.add(ws)
        hub = self.daemon.hub
        ws.send_json({"type": "welcome", "version": __version__, "channels": []})
        try:
            while True:
                msg = ws.recv_json()
                if msg is None:
                    # Distinguish close/EOF from malformed frame by checking socket closure.
                    break
                self._handle_ws_message(ws, msg)
        except (ConnectionError, OSError):
            pass
        finally:
            removed = hub.remove(ws)
            self.daemon.ws_connections.discard(ws)
            for channel in removed:
                if channel.startswith("device.logs.") and hub.subscriber_count(channel) == 0:
                    self.daemon.api.stop_device_logs(channel[len("device.logs."):])
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def _handle_ws_message(self, ws: WSConnection, msg: dict[str, Any]) -> None:
        hub = self.daemon.hub
        api = self.daemon.api
        op = msg.get("op")
        channel = msg.get("channel")
        if op == "subscribe" and isinstance(channel, str):
            hub.subscribe(ws, channel)
            if channel.startswith("device.logs."):
                api.ensure_device_logs(channel[len("device.logs."):])
            ws.send_json({"type": "subscribed", "channel": channel})
            return
        if op == "unsubscribe" and isinstance(channel, str):
            hub.unsubscribe(ws, channel)
            if channel.startswith("device.logs.") and hub.subscriber_count(channel) == 0:
                api.stop_device_logs(channel[len("device.logs."):])
            ws.send_json({"type": "unsubscribed", "channel": channel})
            return
        if op == "input" and isinstance(channel, str) and channel.startswith("terminal."):
            sid = channel.split(".", 1)[1]
            data = msg.get("data", "")
            if isinstance(data, str):
                api.terminals.write(sid, data)
            return
        if op == "resize" and isinstance(channel, str) and channel.startswith("terminal."):
            sid = channel.split(".", 1)[1]
            try:
                api.terminals.resize(sid, int(msg.get("rows", 24)), int(msg.get("cols", 80)))
            except (TypeError, ValueError):
                pass
            return
        if op == "lsp" and isinstance(channel, str) and channel.startswith("lsp."):
            sid = channel.split(".", 1)[1]
            message = msg.get("message")
            if isinstance(message, dict):
                api.lsp.send(sid, message)
            return
        if op == "ping":
            ws.send_json({"type": "pong", "ts": time.time()})
            return
        ws.send_json({"type": "error", "error": f"Unknown operation: {op}"})

    # ---- response writing ---------------------------------------------

    def _send(self, resp: Response, *, head_only: bool = False) -> None:
        headers = dict(resp.headers)
        if resp.file_path is not None:
            try:
                size = resp.file_path.stat().st_size
            except OSError:
                self._send(Response.json({"error": "File not found"}, status=404))
                return
            headers.setdefault("Content-Length", str(size))
            self.send_response(resp.status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if head_only:
                return
            try:
                with open(resp.file_path, "rb") as fh:
                    while True:
                        chunk = fh.read(64 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        body = resp.body
        headers.setdefault("Content-Length", str(len(body)))
        self.send_response(resp.status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if not head_only and body:
            try:
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass


class LinumacDaemon:
    def __init__(
        self,
        project_root: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 4310,
        token: str | None = None,
        tls_cert: str | None = None,
        tls_key: str | None = None,
        quiet: bool = False,
        watcher: bool = True,
        watcher_mode: str = "auto",
        watcher_interval: float = 2.0,
        backend_factory=None,
    ):
        self.project_root = Path(project_root).expanduser().resolve()
        self.host = host
        self.port = port
        self.tls_cert = tls_cert
        self.tls_key = tls_key
        self.quiet = quiet
        self.config: LinumacConfig = load_config(self.project_root)
        self.hub = Hub()
        self.auth = AuthManager(token, secure_cookie=bool(tls_cert))
        self.store = ArtifactStore(self.project_root, keep=self.config.build.prune_keep)
        self.builds = BuildManager(
            self.project_root,
            self.config,
            self.hub,
            store=self.store,
            backend_factory=backend_factory,
        )
        self.devices = DeviceManager(self.project_root, self.config)
        self.terminals = TerminalManager(self.project_root, self.hub)
        self.lsp = LspSessionManager(self.project_root, self.config, self.hub)
        self.web_root = web_root()
        self.api = API(self)
        self.server: LinumacHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._watcher_enabled = watcher
        self._watcher_mode_requested = watcher_mode
        self._watcher_interval = watcher_interval
        self.watcher: FileWatcher | None = None
        self.watcher_mode = "off"
        self.ws_connections: set[WSConnection] = set()
        self.started_at = now_iso()
        self._state_file = self.project_root / ".linumac" / "daemon.json"

    # ---- config updates ------------------------------------------------

    def apply_config(self, cfg: LinumacConfig) -> None:
        self.config = cfg
        self.builds.set_config(cfg)
        self.devices = DeviceManager(self.project_root, cfg)
        self.api.config = cfg
        self.api.devices = self.devices
        self.lsp.set_config(cfg)
        self.api.builds.invalidate_backend()
        self.api._invalidate_cache()

    # ---- lifecycle -----------------------------------------------------

    @property
    def scheme(self) -> str:
        return "https" if self.tls_cert else "http"

    def lan_urls(self) -> list[str]:
        if self.host in ("127.0.0.1", "localhost", "::1"):
            return []
        addresses: list[str] = []
        if self.host not in ("0.0.0.0", "::", ""):
            addresses.append(self.host)
        else:
            try:
                hostname = socket.gethostname()
                for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                    ip = info[4][0]
                    if ip not in addresses and not ip.startswith("127."):
                        addresses.append(ip)
            except OSError:
                pass
            try:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probe.connect(("8.8.8.8", 80))
                ip = probe.getsockname()[0]
                probe.close()
                if ip not in addresses:
                    addresses.append(ip)
            except OSError:
                pass
        return [f"{self.scheme}://{ip}:{self.port}" for ip in addresses]

    @property
    def url(self) -> str:
        host = self.host
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"{self.scheme}://{host}:{self.port}"

    @property
    def tokenized_url(self) -> str:
        return f"{self.url}/?token={self.auth.token}"

    def _write_state_file(self) -> None:
        try:
            ensure_dir(self._state_file.parent)
            write_json(
                self._state_file,
                {
                    "pid": os.getpid(),
                    "host": self.host,
                    "port": self.port,
                    "token": self.auth.token,
                    "url": self.url,
                    "started_at": self.started_at,
                    "version": __version__,
                },
                mode=0o600,
            )
        except OSError:
            pass

    def _remove_state_file(self) -> None:
        try:
            data = read_json(self._state_file, default={}) or {}
            if data.get("token") == self.auth.token:
                self._state_file.unlink(missing_ok=True)
        except OSError:
            pass

    def _start_watcher(self) -> None:
        if not self._watcher_enabled or not self.project_root.is_dir():
            self.watcher_mode = "off"
            return

        def on_change(event: dict[str, Any]) -> None:
            self.hub.publish("fs.events", {"type": "changed", "paths": event.get("paths", [])})

        self.watcher = FileWatcher(
            self.project_root,
            on_change,
            mode=self._watcher_mode_requested,
            interval=self._watcher_interval,
        )
        self.watcher.start()
        self.watcher_mode = self.watcher.active_mode

    def start(self) -> "LinumacDaemon":
        if self.server is not None:
            return self
        self.server = LinumacHTTPServer((self.host, self.port), LinumacHandler, self)
        self.port = self.server.server_address[1]
        if self.tls_cert:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(self.tls_cert, self.tls_key or self.tls_cert)
            self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self._start_watcher()
        self._write_state_file()
        self._thread = threading.Thread(target=self.server.serve_forever, name="linumacd", daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        self.start()
        assert self.server is not None
        try:
            while self._thread and self._thread.is_alive():
                self._thread.join(timeout=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        if self.watcher:
            self.watcher.stop()
            self.watcher = None
        self.hub.close_all()
        self.terminals.close_all()
        self.lsp.close_all()
        for ws in list(self.ws_connections):
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        self.ws_connections.clear()
        if self.server is not None:
            try:
                self.server.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.server.server_close()
            except Exception:  # noqa: BLE001
                pass
            self.server = None
        self._remove_state_file()

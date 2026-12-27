"""Linumac command line interface."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

from linumac import __version__
from linumac.backends.registry import (
    available_types,
    create_backend,
    create_backend_from_config,
    load_plugins,
)
from linumac.config import (
    BackendConfig,
    LinumacConfig,
    default_project_config,
    load_config,
    save_config,
    validate_config,
)
from linumac.core.artifacts import ArtifactStore, BuildRecord
from linumac.core.project import (
    ProjectError,
    _sanitize_name,
    import_project,
    list_templates,
    scaffold_project,
)
from linumac.core.qr import QRError, qr_ascii
from linumac.daemon.builds import BuildError, BuildManager
from linumac.daemon.hub import Hub
from linumac.daemon.server import LinumacDaemon
from linumac.devices.registry import DeviceManager
from linumac.doctor import collect_doctor, format_report
from linumac.lsp.local_sourcekit import find_sourcekit_lsp, local_endpoint
from linumac.lsp.remote_proxy import remote_endpoint
from linumac.proot.bootstrap import proot_init, write_termux_launcher
from linumac.util import read_json, user_config_dir

TERMINAL_STATUSES = {"success", "failed", "cancelled", "interrupted"}


def _project_root(args: argparse.Namespace) -> Path:
    return Path(getattr(args, "project", None) or ".").expanduser().resolve()


def _load_or_default_config(root: Path) -> LinumacConfig:
    if (root / "Linumac.toml").is_file():
        return load_config(root)
    name = _sanitize_name(root.name or "MyApp")
    return default_project_config(name=name, bundle_id=f"com.example.{name.lower()}")


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


# ---- daemon client helpers ------------------------------------------------

def _daemon_info(root: Path) -> dict[str, Any] | None:
    state = read_json(root / ".linumac" / "daemon.json", default=None)
    if not isinstance(state, dict):
        return None
    pid = state.get("pid")
    if isinstance(pid, int):
        try:
            os.kill(pid, 0)
        except OSError:
            return None
    return state


def _daemon_request(
    info: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    text: bool = False,
) -> Any:
    url = info["url"].rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {info['token']}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    ctx = ssl._create_unverified_context() if url.startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=120, context=ctx) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            msg = json.loads(raw).get("error", raw.decode("utf-8", errors="replace"))
        except ValueError:
            msg = raw.decode("utf-8", errors="replace")
        raise RuntimeError(f"Daemon error ({exc.code}): {msg}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot reach daemon: {exc.reason}") from exc
    if text:
        return raw.decode("utf-8", errors="replace")
    return json.loads(raw)


# ---- commands -------------------------------------------------------------

def cmd_init(args: argparse.Namespace) -> int:
    try:
        cfg = scaffold_project(
            Path(args.directory),
            template=args.template,
            name=args.name,
            bundle_id=args.bundle_id,
            deployment_target=args.deployment_target,
            team_id=args.team_id,
            force=args.force,
        )
    except ProjectError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    root = Path(args.directory).expanduser().resolve()
    print(f"Created {cfg.project.name} in {root}")
    print(f"  template: {cfg.project.template}")
    print(f"  bundle id: {cfg.project.bundle_id}")
    print(f"  scheme: {cfg.project.scheme}")
    print(f"  config: {root / 'Linumac.toml'}")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    try:
        cfg = import_project(Path(args.directory), force=args.force)
    except ProjectError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Imported project as {cfg.project.name} ({cfg.project.bundle_id})")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    root = _project_root(args)
    if not root.is_dir():
        print(f"error: project directory not found: {root}", file=sys.stderr)
        return 1
    if not (root / "Linumac.toml").is_file():
        print(f"warning: no Linumac.toml in {root}; using defaults", file=sys.stderr)
    load_plugins()
    daemon = LinumacDaemon(
        root,
        host=args.host,
        port=args.port,
        token=args.token,
        tls_cert=args.cert,
        tls_key=args.key,
        watcher=not args.no_watcher,
        watcher_mode=args.watcher_mode,
        watcher_interval=args.watcher_interval,
    )
    try:
        daemon.start()
    except OSError as exc:
        print(f"error: cannot bind {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    print(f"Linumac daemon {__version__} — project {root}", flush=True)
    print(f"IDE: {daemon.tokenized_url}", flush=True)
    if daemon.lan_urls():
        print("LAN URLs: " + ", ".join(daemon.lan_urls()), flush=True)
        if not daemon.tls_cert:
            print("warning: LAN mode without TLS — traffic is not encrypted", file=sys.stderr, flush=True)
    print(f"Watcher: {daemon.watcher_mode}", flush=True)
    if not args.no_qr:
        try:
            print(flush=True)
            print(qr_ascii(daemon.tokenized_url, border=1), flush=True)
        except QRError:
            pass
    print("Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        daemon.stop()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    root = _project_root(args)
    report = collect_doctor(root, probe_backends=not args.no_probe)
    if args.json:
        _print_json(report)
    else:
        print(format_report(report))
    return 0


def _backend_options_from_args(args: argparse.Namespace) -> dict[str, Any]:
    options: dict[str, Any] = {}
    mapping = {
        "host": args.host,
        "user": args.user,
        "port": args.ssh_port,
        "identity": args.identity,
        "remote_dir": args.remote_dir,
        "team_id": args.team_id,
        "export_method": args.export_method,
        "xcodeproj": args.xcodeproj,
        "repo": args.repo,
        "workflow": args.workflow,
        "artifact_name": args.artifact_name,
        "ref": args.ref,
        "sdk_path": args.sdk_path,
        "signer": args.signer,
        "cert": args.cert,
        "profile": args.profile,
        "target": args.target,
    }
    for key, value in mapping.items():
        if value is not None:
            options[key] = value
    if args.no_xcodegen:
        options["use_xcodegen"] = False
    if args.no_strict_host_key:
        options["strict_host_key"] = False
    for raw in args.option or []:
        if "=" not in raw:
            print(f"error: --option expects key=value, got '{raw}'", file=sys.stderr)
            raise SystemExit(2)
        key, value = raw.split("=", 1)
        options[key.strip()] = value.strip()
    return options


def cmd_backend(args: argparse.Namespace) -> int:
    root = _project_root(args)
    action = args.backend_action
    cfg = _load_or_default_config(root)
    if action == "list":
        if not cfg.backends:
            print("No backends configured. Add one with: linumac backend add <id> --type ssh-mac --host ...")
            return 0
        for bid, b in cfg.backends.items():
            default = " (default)" if bid == cfg.build.backend else ""
            opts = ", ".join(f"{k}={v}" for k, v in b.options.items())
            print(f"{bid}{default}: type={b.type} {opts}")
        return 0
    if action == "add":
        if args.type not in available_types():
            print(f"error: unknown type '{args.type}'. Available: {', '.join(available_types())}", file=sys.stderr)
            return 1
        options = _backend_options_from_args(args)
        cfg.backends[args.id] = BackendConfig(id=args.id, type=args.type, options=options)
        if not cfg.build.backend:
            cfg.build.backend = args.id
        errors = validate_config(cfg)
        if errors:
            print("error: " + "; ".join(errors), file=sys.stderr)
            return 1
        save_config(cfg, root)
        print(f"Backend '{args.id}' saved ({args.type}) in {root / 'Linumac.toml'}")
        return 0
    if action == "remove":
        if args.id not in cfg.backends:
            print(f"error: backend '{args.id}' not found", file=sys.stderr)
            return 1
        cfg.backends.pop(args.id)
        if cfg.build.backend == args.id:
            cfg.build.backend = ""
        save_config(cfg, root)
        print(f"Removed backend '{args.id}'")
        return 0
    if action == "test":
        if args.id not in cfg.backends:
            print(f"error: backend '{args.id}' not found", file=sys.stderr)
            return 1
        backend = create_backend(args.id, cfg.backends[args.id], root, cfg)
        caps = backend.probe(use_cache=False)
        if args.json:
            _print_json(caps.to_dict())
        else:
            status = "reachable" if caps.reachable else "unreachable"
            if caps.experimental:
                status += " (experimental)"
            print(f"{args.id}: {status} — {caps.notes}")
            if caps.tools:
                print("  tools: " + ", ".join(caps.tools))
        return 0 if caps.reachable else 1
    return 2


def _run_build_local(
    root: Path,
    cfg: LinumacConfig,
    *,
    backend: str | None,
    configuration: str | None,
    scheme: str | None,
    extra_flags: list[str] | None,
    timeout: float | None,
    quiet: bool = False,
) -> BuildRecord:
    hub = Hub()
    if not quiet:
        def listener(channel: str, msg: dict[str, Any]) -> None:
            if channel.startswith("build.log.") and msg.get("type") == "log":
                print(msg.get("line", ""), flush=True)
        hub.add_listener(listener)
    manager = BuildManager(root, cfg, hub)
    rec = manager.start_build(
        backend=backend,
        configuration=configuration,
        scheme=scheme,
        extra_flags=extra_flags,
    )
    deadline = time.monotonic() + timeout if timeout else None
    while True:
        current = manager.get(rec.id)
        if current and current.status in TERMINAL_STATUSES and not manager.is_running(rec.id):
            return current
        if deadline and time.monotonic() > deadline:
            manager.cancel(rec.id)
            raise TimeoutError("build timed out")
        time.sleep(0.1)


def _build_via_daemon(
    info: dict[str, Any],
    *,
    backend: str | None,
    configuration: str | None,
    scheme: str | None,
    extra_flags: list[str] | None,
    timeout: float | None,
    quiet: bool,
) -> BuildRecord:
    payload: dict[str, Any] = {}
    if backend:
        payload["backend"] = backend
    if configuration:
        payload["configuration"] = configuration
    if scheme:
        payload["scheme"] = scheme
    if extra_flags:
        payload["extra_flags"] = extra_flags
    started = _daemon_request(info, "POST", "/api/builds", payload)
    bid = started["build_id"]
    printed = 0
    deadline = time.monotonic() + timeout if timeout else None
    while True:
        log = _daemon_request(info, "GET", f"/api/builds/{bid}/log", text=True)
        if not quiet and len(log) > printed:
            print(log[printed:], end="", flush=True)
            printed = len(log)
        rec = _daemon_request(info, "GET", f"/api/builds/{bid}")["build"]
        if rec["status"] in TERMINAL_STATUSES:
            if len(log) > printed and not quiet:
                print(log[printed:], end="", flush=True)
            return BuildRecord.from_dict(rec)
        if deadline and time.monotonic() > deadline:
            _daemon_request(info, "POST", f"/api/builds/{bid}/cancel", {})
            raise TimeoutError("build timed out")
        time.sleep(0.4)


def _do_build(args: argparse.Namespace, *, quiet: bool = False) -> BuildRecord:
    root = _project_root(args)
    if not root.is_dir():
        raise ProjectError(f"Project directory not found: {root}")
    info = _daemon_info(root)
    if info is None and getattr(args, "daemon_url", None):
        token = getattr(args, "token", None) or os.environ.get("LINUMAC_TOKEN")
        if token:
            info = {"url": args.daemon_url, "token": token}
    if info is not None:
        return _build_via_daemon(
            info,
            backend=getattr(args, "backend", None),
            configuration=getattr(args, "config", None),
            scheme=getattr(args, "scheme", None),
            extra_flags=getattr(args, "extra", None),
            timeout=getattr(args, "timeout", None),
            quiet=quiet,
        )
    cfg = load_config(root)
    return _run_build_local(
        root,
        cfg,
        backend=getattr(args, "backend", None),
        configuration=getattr(args, "config", None),
        scheme=getattr(args, "scheme", None),
        extra_flags=getattr(args, "extra", None),
        timeout=getattr(args, "timeout", None),
        quiet=quiet,
    )


def _report_build(rec: BuildRecord, root: Path) -> int:
    print()
    if rec.status == "success":
        artifact = root / ".linumac" / (rec.logs_path or f"builds/{rec.id}/build.log")
        artifact_path = ArtifactStore(root).artifact_file(rec.id)
        print(f"Build {rec.id}: success ({rec.duration_ms} ms)")
        if artifact_path:
            print(f"Artifact: {artifact_path}")
        return 0
    print(f"Build {rec.id}: {rec.status} ({rec.duration_ms} ms)")
    if rec.error:
        print(f"Error: {rec.error}", file=sys.stderr)
    for diag in rec.diagnostics[:20]:
        print(
            f"  {diag.get('path')}:{diag.get('line')}:{diag.get('column')}: "
            f"{diag.get('severity')}: {diag.get('message')}",
            file=sys.stderr,
        )
    return 1


def cmd_build(args: argparse.Namespace) -> int:
    try:
        rec = _do_build(args)
    except (ProjectError, BuildError, RuntimeError, TimeoutError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return _report_build(rec, _project_root(args))


def cmd_run(args: argparse.Namespace) -> int:
    root = _project_root(args)
    try:
        rec = _do_build(args)
    except (ProjectError, BuildError, RuntimeError, TimeoutError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    code = _report_build(rec, root)
    if rec.status != "success" or code != 0:
        return code
    cfg = load_config(root)
    manager = DeviceManager(root, cfg)
    udid = args.device
    if not udid:
        devices = manager.list_devices()
        if len(devices) == 1:
            udid = devices[0].udid
        elif not devices:
            print("error: no devices found; pass --device UDID", file=sys.stderr)
            return 1
        else:
            print("error: multiple devices found; pass --device UDID:", file=sys.stderr)
            for d in devices:
                print(f"  {d.udid}  {d.name} ({d.provider})", file=sys.stderr)
            return 1
    artifact = ArtifactStore(root).artifact_file(rec.id)
    if not artifact:
        print("error: build produced no artifact", file=sys.stderr)
        return 1
    try:
        print(f"Installing on {udid}…")
        manager.install(artifact, udid, on_log=print)
        bundle_id = args.bundle_id or rec.bundle_id or cfg.project.bundle_id
        print(f"Launching {bundle_id}…")
        manager.launch(bundle_id, udid, on_log=print)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("Done.")
    return 0


def cmd_devices(args: argparse.Namespace) -> int:
    root = _project_root(args)
    cfg = _load_or_default_config(root)
    manager = DeviceManager(root, cfg)
    if args.watch:
        try:
            while True:
                _print_devices(manager, args.json)
                time.sleep(2)
        except KeyboardInterrupt:
            return 0
    _print_devices(manager, args.json)
    return 0


def _print_devices(manager: DeviceManager, as_json: bool) -> None:
    devices = manager.list_devices()
    if as_json:
        _print_json({"devices": [d.to_dict() for d in devices], "providers": manager.capabilities()})
        return
    if not devices:
        print("No devices found.")
        print("Providers:")
        for pid, caps in manager.capabilities().items():
            status = "available" if caps.get("available") else "unavailable"
            print(f"  {pid}: {status} — {caps.get('notes', '')}")
        return
    for d in devices:
        print(f"{d.udid}  {d.name}  [{d.model}, iOS {d.ios_version or '?'}]  provider={d.provider}  ({d.connection})")


def cmd_logs(args: argparse.Namespace) -> int:
    root = _project_root(args)
    cfg = _load_or_default_config(root)
    manager = DeviceManager(root, cfg)
    udid = args.device
    if not udid:
        devices = manager.list_devices()
        if not devices:
            print("error: no devices found", file=sys.stderr)
            return 1
        udid = devices[0].udid
    cancel = threading.Event()
    try:
        manager.stream_logs(udid, lambda line: print(line, flush=True), cancel)
    except KeyboardInterrupt:
        cancel.set()
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _lan_ip() -> str:
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        ip = probe.getsockname()[0]
        probe.close()
        return ip
    except OSError:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def cmd_export_ipa(args: argparse.Namespace) -> int:
    root = _project_root(args)
    artifact_arg = args.artifact
    artifact_path: Path | None = None
    build_id: str | None = None
    store = ArtifactStore(root)
    rec = store.get(artifact_arg)
    if rec is not None:
        build_id = artifact_arg
        artifact_path = store.artifact_file(artifact_arg)
    else:
        p = Path(artifact_arg).expanduser()
        if p.is_file():
            artifact_path = p.resolve()
        else:
            print(f"error: artifact or build id not found: {artifact_arg}", file=sys.stderr)
            return 1
    if artifact_path is None:
        print(f"error: build '{build_id}' has no artifact", file=sys.stderr)
        return 1
    # Prefer running daemon export endpoint when available.
    info = _daemon_info(root)
    if info is not None and build_id is not None:
        query = f"?base={quote(args.base_url)}" if args.base_url else ""
        try:
            payload = _daemon_request(info, "GET", f"/api/export/{build_id}{query}")
            if args.json:
                _print_json(payload)
            else:
                print(f"Download URL: {payload['url']}")
                print()
                print(qr_ascii(payload["url"], border=1))
                print("Open the URL or scan the QR on the iPhone, then install with your sideloading app.")
            return 0
        except RuntimeError:
            pass
    # Serve the artifact from a temporary tokenized HTTP server.
    import secrets

    token = secrets.token_urlsafe(16)
    filename = artifact_path.name
    served_path = artifact_path

    class ExportHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *a: Any) -> None:  # noqa: A003
            return

        def do_GET(self) -> None:  # noqa: N802
            expected = f"/{token}/{quote(filename)}"
            if self.path != expected:
                self.send_response(404)
                self.end_headers()
                return
            size = served_path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with open(served_path, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile)

    host = args.host or "0.0.0.0"
    server = ThreadingHTTPServer((host, args.port), ExportHandler)
    port = server.server_address[1]
    display_host = args.base_host or _lan_ip()
    url = f"http://{display_host}:{port}/{token}/{quote(filename)}"
    payload = {"url": url, "artifact": str(artifact_path), "size": artifact_path.stat().st_size}
    if args.json:
        _print_json(payload)
    else:
        print(f"Serving {filename} ({artifact_path.stat().st_size} bytes)")
        print(f"Download URL: {url}")
        print()
        print(qr_ascii(url, border=1))
        print("Open the URL or scan the QR on the iPhone, then install with your sideloading app.")
    if args.no_wait:
        server.server_close()
        return 0
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_proot_init(args: argparse.Namespace) -> int:
    if args.write_launcher:
        path = write_termux_launcher(args.distro)
        print(f"Wrote Termux launcher: {path}")
    result = proot_init(execute=args.execute, distro=args.distro)
    if args.json:
        _print_json(result)
    else:
        print(result["message"])
        print()
        print(result["instructions"])
        if result.get("output"):
            print("\n--- output ---")
            print(result["output"])
    return 0 if result.get("returncode", 0) == 0 else 1


def cmd_lsp(args: argparse.Namespace) -> int:
    root = _project_root(args)
    cfg = _load_or_default_config(root)
    endpoint = None
    if args.backend:
        if args.backend not in cfg.backends:
            print(f"error: backend '{args.backend}' not found", file=sys.stderr)
            return 1
        backend = create_backend(args.backend, cfg.backends[args.backend], root, cfg)
        endpoint = backend.lsp()
    elif args.remote:
        for bid, bcfg in cfg.backends.items():
            if bcfg.type == "ssh-mac":
                backend = create_backend(bid, bcfg, root, cfg)
                endpoint = backend.lsp()
                if endpoint:
                    break
    else:
        endpoint = local_endpoint(root)
        if endpoint is None:
            # Fall back to remote if a Mac backend is configured.
            for bid, bcfg in cfg.backends.items():
                if bcfg.type == "ssh-mac":
                    backend = create_backend(bid, bcfg, root, cfg)
                    endpoint = remote_endpoint(backend)
                    if endpoint:
                        break
    if endpoint is None:
        print("error: no LSP endpoint available (install sourcekit-lsp or configure an ssh-mac backend)", file=sys.stderr)
        return 1
    env = os.environ.copy()
    if endpoint.env:
        env.update(endpoint.env)
    try:
        proc = subprocess.Popen(endpoint.argv, cwd=endpoint.cwd or str(root), env=env)
    except FileNotFoundError as exc:
        print(f"error: cannot start LSP server: {exc}", file=sys.stderr)
        return 1
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="linumac", description="Portable iOS development workbench for Linux and Termux/proot")
    parser.add_argument("--version", action="version", version=f"linumac {__version__}")
    parser.add_argument("-C", "--project", default=".", help="Project directory (default: current directory)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Scaffold a new project from a template")
    p_init.add_argument("directory")
    p_init.add_argument("--template", default="swiftui-app")
    p_init.add_argument("--name")
    p_init.add_argument("--bundle-id")
    p_init.add_argument("--deployment-target", default="16.0")
    p_init.add_argument("--team-id", default="")
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_import = sub.add_parser("import", help="Import an existing Xcode/SwiftPM project")
    p_import.add_argument("directory")
    p_import.add_argument("--force", action="store_true")
    p_import.set_defaults(func=cmd_import)

    p_serve = sub.add_parser("serve", help="Start the Linumac daemon and web IDE")
    p_serve.add_argument("--port", type=int, default=4310)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--token")
    p_serve.add_argument("--cert")
    p_serve.add_argument("--key")
    p_serve.add_argument("--no-watcher", action="store_true")
    p_serve.add_argument("--watcher-mode", choices=["auto", "poll", "inotify"], default="auto")
    p_serve.add_argument("--watcher-interval", type=float, default=2.0)
    p_serve.add_argument("--no-qr", action="store_true")
    p_serve.set_defaults(func=cmd_serve)

    p_doctor = sub.add_parser("doctor", help="Report environment, tools, backends, devices")
    p_doctor.add_argument("--json", action="store_true")
    p_doctor.add_argument("--no-probe", action="store_true")
    p_doctor.set_defaults(func=cmd_doctor)

    p_backend = sub.add_parser("backend", help="Manage build backends")
    bsub = p_backend.add_subparsers(dest="backend_action", required=True)
    p_blist = bsub.add_parser("list")
    p_blist.set_defaults(func=cmd_backend)
    p_badd = bsub.add_parser("add")
    p_badd.add_argument("id")
    p_badd.add_argument("--type", required=True)
    p_badd.add_argument("--host")
    p_badd.add_argument("--user")
    p_badd.add_argument("--ssh-port", type=int, dest="ssh_port")
    p_badd.add_argument("--identity")
    p_badd.add_argument("--remote-dir", dest="remote_dir")
    p_badd.add_argument("--team-id", dest="team_id")
    p_badd.add_argument("--export-method", dest="export_method", choices=["development", "ad-hoc", "app-store-connect"])
    p_badd.add_argument("--xcodeproj")
    p_badd.add_argument("--no-xcodegen", action="store_true")
    p_badd.add_argument("--no-strict-host-key", action="store_true")
    p_badd.add_argument("--repo")
    p_badd.add_argument("--workflow")
    p_badd.add_argument("--artifact-name", dest="artifact_name")
    p_badd.add_argument("--ref")
    p_badd.add_argument("--sdk-path", dest="sdk_path")
    p_badd.add_argument("--signer")
    p_badd.add_argument("--cert")
    p_badd.add_argument("--profile")
    p_badd.add_argument("--target")
    p_badd.add_argument("--option", action="append", help="Extra key=value option")
    p_badd.set_defaults(func=cmd_backend)
    p_bremove = bsub.add_parser("remove")
    p_bremove.add_argument("id")
    p_bremove.set_defaults(func=cmd_backend)
    p_btest = bsub.add_parser("test")
    p_btest.add_argument("id")
    p_btest.add_argument("--json", action="store_true")
    p_btest.set_defaults(func=cmd_backend)

    p_build = sub.add_parser("build", help="Run a build (daemon if running, else locally)")
    p_build.add_argument("--backend")
    p_build.add_argument("--config", choices=["Debug", "Release"])
    p_build.add_argument("--scheme")
    p_build.add_argument("--extra", action="append")
    p_build.add_argument("--timeout", type=float)
    p_build.add_argument("--daemon-url")
    p_build.add_argument("--token")
    p_build.set_defaults(func=cmd_build)

    p_run = sub.add_parser("run", help="Build, install, and launch on a device")
    p_run.add_argument("--backend")
    p_run.add_argument("--config", choices=["Debug", "Release"])
    p_run.add_argument("--scheme")
    p_run.add_argument("--extra", action="append")
    p_run.add_argument("--timeout", type=float)
    p_run.add_argument("--daemon-url")
    p_run.add_argument("--token")
    p_run.add_argument("--device")
    p_run.add_argument("--bundle-id")
    p_run.set_defaults(func=cmd_run)

    p_devices = sub.add_parser("devices", help="List connected devices")
    p_devices.add_argument("--watch", action="store_true")
    p_devices.add_argument("--json", action="store_true")
    p_devices.set_defaults(func=cmd_devices)

    p_logs = sub.add_parser("logs", help="Stream device syslog")
    p_logs.add_argument("--device")
    p_logs.set_defaults(func=cmd_logs)

    p_export = sub.add_parser("export-ipa", help="Export IPA and print LAN download URL/QR")
    p_export.add_argument("artifact", help="Build ID or path to .ipa")
    p_export.add_argument("--host", help="Bind address for temporary server (default 0.0.0.0)")
    p_export.add_argument("--base-host", help="Host/IP to advertise in URL")
    p_export.add_argument("--port", type=int, default=4311)
    p_export.add_argument("--base-url")
    p_export.add_argument("--json", action="store_true")
    p_export.add_argument("--no-wait", action="store_true")
    p_export.set_defaults(func=cmd_export_ipa)

    p_proot = sub.add_parser("proot", help="Termux/proot bootstrap helpers")
    psub = p_proot.add_subparsers(dest="proot_action", required=True)
    p_pinit = psub.add_parser("init")
    p_pinit.add_argument("--execute", action="store_true")
    p_pinit.add_argument("--distro", default="ubuntu")
    p_pinit.add_argument("--write-launcher", action="store_true")
    p_pinit.add_argument("--json", action="store_true")
    p_pinit.set_defaults(func=cmd_proot_init)

    p_lsp = sub.add_parser("lsp", help="Run a stdio LSP session for external editors")
    p_lsp.add_argument("--remote", action="store_true")
    p_lsp.add_argument("--backend")
    p_lsp.set_defaults(func=cmd_lsp)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        return int(args.func(args) or 0)
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

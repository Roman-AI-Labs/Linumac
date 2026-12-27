"""SSH Mac backend: sync, xcodegen, xcodebuild archive/export, artifact fetch."""

from __future__ import annotations

import base64
import os
import plistlib
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from linumac.backends.base import (
    BuildBackend,
    BuildRequest,
    BuildResult,
    Capabilities,
    LspEndpoint,
    SimulatorControl,
)
from linumac.backends.parsers import parse_diagnostics
from linumac.core.proc import CommandResult, run_command, stream_command
from linumac.util import human_size


class SSHMacBackend(BuildBackend):
    type = "ssh-mac"

    def __init__(self, backend_id: str, config: Any, project_root: Path, project_config: Any = None):
        super().__init__(backend_id, config, project_root, project_config)
        self.host = str(config.get("host", ""))
        self.user = str(config.get("user", ""))
        self.port = int(config.get("port", 22))
        identity = str(config.get("identity", ""))
        self.identity = os.path.expanduser(identity) if identity else ""
        self.remote_dir = str(config.get("remote_dir", "") or "~/linumac/project")
        self.team_id = str(config.get("team_id", ""))
        self.export_method = str(config.get("export_method", "development"))
        self.use_xcodegen = bool(config.get("use_xcodegen", True))
        self.xcodeproj = str(config.get("xcodeproj", ""))
        self.strict_host_key = bool(config.get("strict_host_key", True))
        self.ssh_timeout = int(config.get("ssh_timeout", 10))
        self.keep_remote_build = bool(config.get("keep_remote_build", True))

    # ---- ssh plumbing -------------------------------------------------

    @property
    def target(self) -> str:
        if not self.host:
            return ""
        return f"{self.user}@{self.host}" if self.user else self.host

    def ssh_argv(self) -> list[str]:
        argv = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={self.ssh_timeout}"]
        if self.strict_host_key:
            argv += ["-o", "StrictHostKeyChecking=yes"]
        else:
            argv += ["-o", "StrictHostKeyChecking=accept-new"]
        known_hosts = self.config.get("known_hosts")
        if known_hosts:
            argv += ["-o", f"UserKnownHostsFile={os.path.expanduser(str(known_hosts))}"]
        if self.port and self.port != 22:
            argv += ["-p", str(self.port)]
        if self.identity:
            argv += ["-i", self.identity]
        return argv

    def _ssh(self, remote_cmd: str, *, timeout: float | None = None, stdin_path: Path | None = None) -> CommandResult:
        if not self.host:
            return CommandResult(returncode=2, output="ssh-mac backend has no host configured", duration_ms=0)
        argv = self.ssh_argv() + [self.target, remote_cmd]
        started = time.monotonic()
        stdin_fh = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
        try:
            proc = subprocess.run(
                argv,
                stdin=stdin_fh,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
            return CommandResult(
                returncode=proc.returncode,
                output=proc.stdout.decode("utf-8", errors="replace"),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode("utf-8", errors="replace") if exc.stdout else ""
            return CommandResult(returncode=-1, output=out + "\n[timed out]", duration_ms=int((time.monotonic() - started) * 1000), timed_out=True)
        except FileNotFoundError:
            return CommandResult(returncode=127, output="ssh executable not found", duration_ms=0)
        finally:
            if stdin_path and stdin_fh is not subprocess.DEVNULL:
                stdin_fh.close()

    def probe(self, *, use_cache: bool = False) -> Capabilities:
        if use_cache and self._capabilities is not None and (time.time() - self._capabilities_at) < 30:
            return self._capabilities
        caps = Capabilities()
        if not self.host:
            caps.notes = "missing 'host' in backend config"
            self._capabilities, self._capabilities_at = caps, time.time()
            return caps
        res = self._ssh(
            "xcodebuild -version && xcode-select -p && (command -v xcodegen >/dev/null 2>&1 && echo xcodegen=yes || echo xcodegen=no) && uname -m",
            timeout=20,
        )
        caps.detail["probe_output"] = res.output.strip()
        if res.returncode != 0:
            caps.reachable = False
            caps.notes = f"SSH/Xcode probe failed: {res.output.strip().splitlines()[-1] if res.output.strip() else 'unreachable'}"
        else:
            caps.reachable = True
            caps.supports_build = True
            caps.supports_signing = True
            caps.supports_lsp = True
            caps.supports_simulator = True
            caps.supports_device_install = True
            caps.tools = ["ssh", "xcodebuild"]
            for line in res.output.splitlines():
                if line.startswith("Xcode "):
                    caps.tools.append(line.strip())
                if line.strip() == "xcodegen=yes":
                    caps.tools.append("xcodegen")
            caps.notes = "Xcode build/sign on Mac; optional remote LSP/simulator/device install"
        self._capabilities, self._capabilities_at = caps, time.time()
        return caps

    # ---- sync ---------------------------------------------------------

    def _sync(self, on_log: Callable[[str], None], cancel: threading.Event) -> bool:
        if cancel.is_set():
            return False
        rdir = shlex.quote(self.remote_dir)
        mk = self._ssh(f"mkdir -p {rdir}", timeout=20)
        if mk.returncode != 0:
            on_log(f"[sync] failed to create remote dir: {mk.output.strip()}")
            return False
        rsync = shutil.which("rsync")
        if rsync:
            on_log(f"[sync] rsync → {self.target}:{self.remote_dir}")
            ssh_cmd = " ".join(shlex.quote(a) for a in self.ssh_argv())
            argv = [
                rsync, "-az", "--delete",
                "--exclude", ".git",
                "--exclude", ".linumac",
                "--exclude", "DerivedData",
                "--exclude", ".build",
                "--exclude", "build",
                "--exclude", "*.xcarchive",
                "-e", ssh_cmd,
                str(self.project_root) + "/",
                f"{self.target}:{self.remote_dir}/",
            ]
            res = stream_command(argv, on_line=on_log, cancel=cancel)
            if res.returncode == 0:
                return True
            on_log("[sync] rsync failed; falling back to tar over ssh")
            if cancel.is_set():
                return False
        # Tar fallback (works in proot where rsync may be missing)
        on_log(f"[sync] tar over ssh → {self.target}:{self.remote_dir}")
        fd, tmp_name = tempfile.mkstemp(prefix="linumac-sync-", suffix=".tar.gz")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with tarfile.open(tmp_path, "w:gz") as tf:
                def _filter(info: tarfile.TarInfo):
                    parts = Path(info.name).parts
                    if any(p in (".git", ".linumac", "DerivedData", ".build", "build") for p in parts):
                        return None
                    return info
                tf.add(self.project_root, arcname=".", filter=_filter)
            argv = self.ssh_argv() + [
                self.target,
                f"tar -xzf - -C {rdir}",
            ]
            with open(tmp_path, "rb") as fh:
                proc = subprocess.Popen(argv, stdin=fh, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
                out, _ = proc.communicate()
            if out:
                for line in out.decode("utf-8", errors="replace").splitlines():
                    on_log(f"[sync] {line}")
            return proc.returncode == 0
        except Exception as exc:  # noqa: BLE001
            on_log(f"[sync] tar fallback failed: {exc}")
            return False
        finally:
            try:
                tmp_path.unlink()
            except OSError:
                pass

    # ---- build --------------------------------------------------------

    def _remote_shell(self, script: str, on_log: Callable[[str], None], cancel: threading.Event, captured: list[str]) -> int:
        """Run a shell script on the remote host, streaming output lines."""

        def emit(line: str) -> None:
            captured.append(line)
            on_log(line)

        argv = self.ssh_argv() + [self.target, script]
        res = stream_command(argv, on_line=emit, cancel=cancel)
        return res.returncode

    def build(
        self,
        req: BuildRequest,
        on_log: Callable[[str], None],
        cancel: threading.Event,
    ) -> BuildResult:
        started = time.monotonic()
        if not self.host:
            return BuildResult(status="failed", error="ssh-mac backend has no host configured", duration_ms=0)
        caps = self.probe()
        if not caps.reachable:
            return BuildResult(status="failed", error=f"Mac backend unreachable: {caps.notes}", duration_ms=0)

        work_dir = Path(req.work_dir) if req.work_dir else Path(tempfile.mkdtemp(prefix="linumac-build-"))
        work_dir.mkdir(parents=True, exist_ok=True)
        rdir = self.remote_dir.rstrip("/")
        rdir_q = shlex.quote(rdir)
        scheme_q = shlex.quote(req.scheme)
        config_q = shlex.quote(req.configuration)
        team_id = req.team_id or self.team_id
        export_method = req.export_method or self.export_method
        captured: list[str] = []

        if not self._sync(on_log, cancel):
            return BuildResult(status="cancelled" if cancel.is_set() else "failed", error="project sync failed", duration_ms=int((time.monotonic() - started) * 1000))
        if cancel.is_set():
            return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))

        # Optional XcodeGen generation
        has_project_yml = (self.project_root / "project.yml").is_file()
        if self.use_xcodegen and has_project_yml:
            on_log("[xcodegen] generating Xcode project on Mac")
            script = (
                f"cd {rdir_q} && "
                "if ! command -v xcodegen >/dev/null 2>&1; then "
                "  mkdir -p .linumac-tools && cd .linumac-tools && "
                "  curl -fsSL -o xcodegen.zip https://github.com/yonaskolb/XcodeGen/releases/download/2.43.0/xcodegen.zip && "
                "  unzip -oq xcodegen.zip && "
                "  XCODEGEN=$(find . -type f -name xcodegen -perm -u+x | head -n1) && "
                "  cd .. && PATH=\"$(dirname \"$PWD/.linumac-tools/$XCODEGEN\"):$PATH\" xcodegen generate; "
                "else xcodegen generate; fi"
            )
            rc = self._remote_shell(script, on_log, cancel, captured)
            if rc != 0:
                if cancel.is_set():
                    return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
                return self._result("failed", work_dir, captured, started, f"xcodegen failed (exit {rc})")

        xcodeproj = self.xcodeproj or f"{req.scheme}.xcodeproj"
        archive_path = f"{rdir}/build/{req.scheme}.xcarchive"
        derived = f"{rdir}/build/DerivedData"
        build_dir = f"{rdir}/build"
        project_arg = f"-project {shlex.quote(xcodeproj)}"
        team_arg = f"DEVELOPMENT_TEAM={shlex.quote(team_id)}" if team_id else ""
        extra = " ".join(shlex.quote(f) for f in req.extra_flags)
        on_log(f"[archive] xcodebuild archive ({req.scheme}, {req.configuration})")
        archive_script = (
            f"cd {rdir_q} && mkdir -p {shlex.quote(build_dir)} && "
            f"xcodebuild archive {project_arg} -scheme {scheme_q} -configuration {config_q} "
            f"-destination 'generic/platform=iOS' -archivePath {shlex.quote(archive_path)} "
            f"-derivedDataPath {shlex.quote(derived)} {team_arg} {extra} -allowProvisioningUpdates"
        )
        rc = self._remote_shell(archive_script, on_log, cancel, captured)
        if rc != 0 or cancel.is_set():
            if cancel.is_set():
                self.cancel_remote(req)
                return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
            return self._result("failed", work_dir, captured, started, f"xcodebuild archive failed (exit {rc})")

        # Export options plist
        export_dir = f"{rdir}/build/export"
        export_plist = f"{rdir}/build/ExportOptions.plist"
        plist_obj: dict[str, Any] = {
            "method": export_method,
            "compileBitcode": False,
            "stripSwiftSymbols": True,
            "signingStyle": "automatic",
        }
        if team_id:
            plist_obj["teamID"] = team_id
        if export_method == "app-store-connect":
            plist_obj["destination"] = "export"
        plist_data = plistlib.dumps(plist_obj)
        b64 = base64.b64encode(plist_data).decode("ascii")
        up = self._ssh(
            f"mkdir -p {shlex.quote(build_dir)} && echo {shlex.quote(b64)} | base64 -d > {shlex.quote(export_plist)}",
            timeout=20,
        )
        if up.returncode != 0:
            on_log(f"[export] failed to upload ExportOptions.plist: {up.output.strip()}")
            return self._result("failed", work_dir, captured, started, "failed to upload ExportOptions.plist")

        on_log("[export] xcodebuild -exportArchive")
        export_script = (
            f"rm -rf {shlex.quote(export_dir)} && mkdir -p {shlex.quote(export_dir)} && "
            f"xcodebuild -exportArchive -archivePath {shlex.quote(archive_path)} "
            f"-exportPath {shlex.quote(export_dir)} -exportOptionsPlist {shlex.quote(export_plist)} "
            "-allowProvisioningUpdates"
        )
        rc = self._remote_shell(export_script, on_log, cancel, captured)
        if rc != 0 or cancel.is_set():
            if cancel.is_set():
                self.cancel_remote(req)
                return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
            return self._result("failed", work_dir, captured, started, f"xcodebuild export failed (exit {rc})")

        # Locate and fetch the IPA
        find = self._ssh(
            f"ls -1 {shlex.quote(export_dir)}/*.ipa 2>/dev/null | head -n1",
            timeout=20,
        )
        remote_ipa = find.output.strip().splitlines()[0] if find.output.strip() else ""
        if not remote_ipa:
            return self._result("failed", work_dir, captured, started, "export produced no .ipa artifact")
        local_ipa = work_dir / Path(remote_ipa).name
        on_log(f"[fetch] {Path(remote_ipa).name} ← Mac")
        fetch_bin = self._fetch_binary(remote_ipa, local_ipa)
        if not fetch_bin:
            return self._result("failed", work_dir, captured, started, "failed to fetch binary .ipa from Mac")
        on_log(f"[fetch] saved {local_ipa.name} ({human_size(local_ipa.stat().st_size)})")
        diags = parse_diagnostics(captured)
        return BuildResult(
            status="success",
            artifact_path=str(local_ipa),
            bundle_id=req.bundle_id or (self.project_config.project.bundle_id if self.project_config else None),
            duration_ms=int((time.monotonic() - started) * 1000),
            diagnostics=diags,
            backend_metadata={"host": self.host, "remote_archive": archive_path, "export_method": export_method},
        )

    def _fetch_binary(self, remote_path: str, local_path: Path) -> bool:
        argv = self.ssh_argv() + [self.target, f"cat {shlex.quote(remote_path)}"]
        try:
            with open(local_path, "wb") as out:
                proc = subprocess.run(argv, stdout=out, stderr=subprocess.PIPE, timeout=600)
            return proc.returncode == 0 and local_path.stat().st_size > 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _result(self, status: str, work_dir: Path, captured: list[str], started: float, error: str) -> BuildResult:
        diags = parse_diagnostics(captured)
        return BuildResult(
            status=status,
            error=error,
            duration_ms=int((time.monotonic() - started) * 1000),
            diagnostics=diags,
            backend_metadata={"host": self.host},
        )

    def cancel_remote(self, req: BuildRequest) -> None:
        if not self.host:
            return
        rdir_q = shlex.quote(self.remote_dir.rstrip("/"))
        try:
            self._ssh(
                f"pkill -f {shlex.quote(rdir_q + '/build/')} 2>/dev/null || true",
                timeout=10,
            )
        except Exception:  # noqa: BLE001
            pass

    # ---- device install / LSP / simulator ------------------------------

    def install(self, artifact: Path, device: Any, on_log: Callable[[str], None]) -> None:
        if not self.host:
            raise RuntimeError("ssh-mac backend has no host configured")
        udid = getattr(device, "udid", None) or (device.get("udid") if isinstance(device, dict) else str(device))
        remote_ipa = f"{self.remote_dir.rstrip('/')}/build/install-{Path(artifact).name}"
        on_log(f"[install] uploading {Path(artifact).name} to Mac")
        self._ssh(f"mkdir -p {shlex.quote(self.remote_dir.rstrip('/') + '/build')}", timeout=20)
        # Upload via base64 in chunks is heavy; use scp when available.
        scp = shutil.which("scp")
        if scp:
            scp_argv = ["scp", "-q", "-o", "BatchMode=yes"]
            if self.port and self.port != 22:
                scp_argv += ["-P", str(self.port)]
            if self.identity:
                scp_argv += ["-i", self.identity]
            scp_argv += [str(artifact), f"{self.target}:{remote_ipa}"]
            res = run_command(scp_argv, timeout=300)
            if res.returncode != 0:
                raise RuntimeError(f"scp failed: {res.output.strip()}")
        else:
            raise RuntimeError("scp not available to upload artifact to Mac")
        captured: list[str] = []

        def emit(line: str) -> None:
            captured.append(line)
            on_log(line)

        script = (
            f"xcrun devicectl device install app --device {shlex.quote(str(udid))} "
            f"{shlex.quote(remote_ipa)}"
        )
        res = stream_command(self.ssh_argv() + [self.target, script], on_line=emit)
        if res.returncode != 0:
            raise RuntimeError("devicectl install failed: " + " | ".join(captured[-3:]))

    def launch(self, bundle_id: str, device: Any, on_log: Callable[[str], None]) -> None:
        udid = getattr(device, "udid", None) or (device.get("udid") if isinstance(device, dict) else str(device))
        script = (
            f"xcrun devicectl device process launch --device {shlex.quote(str(udid))} "
            f"{shlex.quote(bundle_id)}"
        )
        res = stream_command(self.ssh_argv() + [self.target, script], on_line=on_log)
        if res.returncode != 0:
            raise RuntimeError("devicectl launch failed")

    def list_remote_devices(self) -> list[dict[str, Any]]:
        if not self.host:
            return []
        res = self._ssh("xcrun devicectl list devices --json-output - 2>/dev/null", timeout=30)
        devices: list[dict[str, Any]] = []
        if res.returncode == 0 and res.output.strip():
            import json

            try:
                data = json.loads(res.output)
                for item in data.get("result", {}).get("devices", []):
                    props = item.get("deviceProperties", item)
                    devices.append(
                        {
                            "udid": props.get("identifier") or item.get("identifier") or "",
                            "name": props.get("name") or item.get("name") or "iPhone",
                            "model": props.get("modelName") or props.get("deviceType") or "iPhone",
                            "ios_version": props.get("osVersionNumber") or "",
                            "connection": "network/usb (Mac)",
                        }
                    )
            except (ValueError, KeyError, TypeError):
                pass
        return [d for d in devices if d.get("udid")]

    def lsp(self) -> LspEndpoint | None:
        if not self.host:
            return None
        return LspEndpoint(self.ssh_argv() + [self.target, "sourcekit-lsp"])

    def simulator(self) -> SimulatorControl | None:
        if not self.host:
            return None
        return SSHSImulatorControl(self)


class SSHSImulatorControl(SimulatorControl):
    def __init__(self, backend: SSHMacBackend):
        self.backend = backend

    def list_devices(self) -> list[dict[str, Any]]:
        res = self.backend._ssh("xcrun simctl list devices available --json", timeout=30)
        if res.returncode != 0:
            return []
        import json

        try:
            data = json.loads(res.output)
        except ValueError:
            return []
        out: list[dict[str, Any]] = []
        for runtime, devs in data.get("devices", {}).items():
            for dev in devs:
                if dev.get("isAvailable", True):
                    out.append({"name": dev.get("name"), "udid": dev.get("udid"), "runtime": runtime, "state": dev.get("state")})
        return out

    def screenshot(self, device: str | None = None) -> bytes:
        target = device or "booted"
        argv = self.backend.ssh_argv() + [
            self.backend.target,
            f"xcrun simctl io {shlex.quote(target)} screenshot --type=jpeg -",
        ]
        proc = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", errors="replace"))
        return proc.stdout

    def install(self, app_path: str, device: str | None = None) -> None:
        target = device or "booted"
        res = self.backend._ssh(f"xcrun simctl install {shlex.quote(target)} {shlex.quote(app_path)}", timeout=120)
        if res.returncode != 0:
            raise RuntimeError(res.output)

    def launch(self, bundle_id: str, device: str | None = None) -> None:
        target = device or "booted"
        res = self.backend._ssh(f"xcrun simctl launch {shlex.quote(target)} {shlex.quote(bundle_id)}", timeout=60)
        if res.returncode != 0:
            raise RuntimeError(res.output)

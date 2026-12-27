"""GitHub Actions backend: workflow_dispatch, polling, artifact download."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

from linumac.backends.base import BuildBackend, BuildRequest, BuildResult, Capabilities
from linumac.backends.parsers import parse_diagnostics
from linumac.core.proc import run_command, stream_command
from linumac.util import read_json, user_config_dir

API = "https://api.github.com"

WORKFLOW_TEMPLATE = """name: iOS Build

on:
  workflow_dispatch:
    inputs:
      configuration:
        description: Build configuration
        required: false
        default: Release
      scheme:
        description: Xcode scheme
        required: false
        default: {scheme}

jobs:
  build-ios:
    runs-on: macos-15
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v4

      - name: Install XcodeGen
        run: |
          if ! command -v xcodegen >/dev/null 2>&1; then
            brew install xcodegen
          fi

      - name: Generate Xcode project
        run: |
          if [ -f project.yml ]; then xcodegen generate; fi

      - name: Import signing certificate
        env:
          BUILD_CERTIFICATE_BASE64: ${{{{ secrets.BUILD_CERTIFICATE_BASE64 }}}}
          P12_PASSWORD: ${{{{ secrets.P12_PASSWORD }}}}
          KEYCHAIN_PASSWORD: ${{{{ secrets.KEYCHAIN_PASSWORD }}}}
        run: |
          CERT_PATH=$RUNNER_TEMP/build_certificate.p12
          KEYCHAIN_PATH=$RUNNER_TEMP/app-signing.keychain-db
          echo -n "$BUILD_CERTIFICATE_BASE64" | base64 --decode -o "$CERT_PATH"
          security create-keychain -p "$KEYCHAIN_PASSWORD" "$KEYCHAIN_PATH"
          security set-keychain-settings -lut 21600 "$KEYCHAIN_PATH"
          security unlock-keychain -p "$KEYCHAIN_PASSWORD" "$KEYCHAIN_PATH"
          security import "$CERT_PATH" -P "$P12_PASSWORD" -A -t cert -f pkcs12 -k "$KEYCHAIN_PATH"
          security set-key-partition-list -S apple-tool:,apple: -k "$KEYCHAIN_PASSWORD" "$KEYCHAIN_PATH"
          security list-keychain -d user -s "$KEYCHAIN_PATH"

      - name: Install provisioning profile
        env:
          PROVISIONING_PROFILE_BASE64: ${{{{ secrets.PROVISIONING_PROFILE_BASE64 }}}}
          PROVISIONING_PROFILE_UUID: ${{{{ secrets.PROVISIONING_PROFILE_UUID }}}}
        run: |
          PP_PATH=$RUNNER_TEMP/build_pp.mobileprovision
          mkdir -p ~/Library/MobileDevice/Provisioning\\ Profiles
          echo -n "$PROVISIONING_PROFILE_BASE64" | base64 --decode -o "$PP_PATH"
          cp "$PP_PATH" ~/Library/MobileDevice/Provisioning\\ Profiles/"$PROVISIONING_PROFILE_UUID".mobileprovision

      - name: Archive and export
        env:
          TEAM_ID: ${{{{ secrets.TEAM_ID }}}}
          CONFIGURATION: ${{{{ github.event.inputs.configuration }}}}
          SCHEME: ${{{{ github.event.inputs.scheme }}}}
        run: |
          cat > ExportOptions.plist <<EOF
          <?xml version="1.0" encoding="UTF-8"?>
          <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
          <plist version="1.0"><dict>
            <key>method</key><string>development</string>
            <key>teamID</key><string>$TEAM_ID</string>
            <key>signingStyle</key><string>automatic</string>
            <key>compileBitcode</key><false/>
          </dict></plist>
          EOF
          xcodebuild archive \\
            -project "$SCHEME.xcodeproj" -scheme "$SCHEME" -configuration "$CONFIGURATION" \\
            -destination 'generic/platform=iOS' \\
            -archivePath "$RUNNER_TEMP/$SCHEME.xcarchive" \\
            -derivedDataPath "$RUNNER_TEMP/DerivedData" \\
            DEVELOPMENT_TEAM="$TEAM_ID" -allowProvisioningUpdates
          xcodebuild -exportArchive \\
            -archivePath "$RUNNER_TEMP/$SCHEME.xcarchive" \\
            -exportPath "$RUNNER_TEMP/export" \\
            -exportOptionsPlist ExportOptions.plist -allowProvisioningUpdates

      - name: Upload IPA
        uses: actions/upload-artifact@v4
        with:
          name: ios-ipa
          path: ${{{{ runner.temp }}}}/export/*.ipa
          if-no-files-found: error
"""


class GitHubActionsBackend(BuildBackend):
    type = "github-actions"

    def __init__(self, backend_id: str, config: Any, project_root: Path, project_config: Any = None):
        super().__init__(backend_id, config, project_root, project_config)
        self.repo = str(config.get("repo", ""))
        self.workflow = str(config.get("workflow", "ios.yml"))
        self.artifact_name = str(config.get("artifact_name", "ios-ipa"))
        self.ref = str(config.get("ref", ""))
        self.team_id = str(config.get("team_id", ""))
        self.poll_interval = float(config.get("poll_interval", 5.0))
        self.gh = shutil.which("gh")

    def _token(self) -> str:
        for key in ("GITHUB_TOKEN", "GH_TOKEN"):
            if os.environ.get(key):
                return os.environ[key]
        secrets = read_json(user_config_dir() / "secrets.json", default={}) or {}
        return str(secrets.get("github_token") or secrets.get("GITHUB_TOKEN") or "")

    def _api(self, method: str, path: str, body: dict[str, Any] | None = None, *, accept: str = "application/vnd.github+json") -> tuple[int, bytes]:
        token = self._token()
        if not token:
            raise RuntimeError("No GitHub token configured (set GITHUB_TOKEN or ~/.config/linumac/secrets.json)")
        url = path if path.startswith("http") else API + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", accept)
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "linumac")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def probe(self, *, use_cache: bool = False) -> Capabilities:
        if use_cache and self._capabilities is not None and (time.time() - self._capabilities_at) < 30:
            return self._capabilities
        caps = Capabilities()
        if not self.repo:
            caps.notes = "missing 'repo' (owner/name) in backend config"
            self._capabilities, self._capabilities_at = caps, time.time()
            return caps
        if self.gh:
            res = run_command([self.gh, "auth", "status"], timeout=15)
            if res.returncode == 0:
                caps.reachable = True
                caps.tools.append("gh")
        if not caps.reachable and self._token():
            try:
                status, _ = self._api("GET", f"/repos/{self.repo}")
                caps.reachable = status == 200
                caps.tools.append("rest-api")
            except Exception as exc:  # noqa: BLE001
                caps.notes = str(exc)
        if caps.reachable:
            caps.supports_build = True
            caps.supports_signing = True
            caps.notes = "macOS runner via workflow_dispatch; queue/build latency typically 2-8 min"
        elif not caps.notes:
            caps.notes = "gh not authenticated and no GITHUB_TOKEN available"
        self._capabilities, self._capabilities_at = caps, time.time()
        return caps

    def generate_workflow(self, name: str | None = None) -> Path:
        wf_name = name or self.workflow
        scheme = self.project_config.project.scheme if self.project_config else "MyApp"
        dest = self.project_root / ".github" / "workflows" / wf_name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(WORKFLOW_TEMPLATE.format(scheme=scheme), encoding="utf-8")
        return dest

    def build(self, req: BuildRequest, on_log: Callable[[str], None], cancel: threading.Event) -> BuildResult:
        started = time.monotonic()
        caps = self.probe()
        if not caps.reachable:
            return BuildResult(status="failed", error=f"GitHub Actions unreachable: {caps.notes}", duration_ms=0)
        work_dir = Path(req.work_dir) if req.work_dir else self.project_root / ".linumac" / "tmp"
        work_dir.mkdir(parents=True, exist_ok=True)
        ref = self.ref or self._default_branch()
        on_log(f"[ci] dispatching {self.workflow} on {self.repo}@{ref}")
        run_id: int | None = None
        if self.gh:
            args = [
                self.gh, "workflow", "run", self.workflow,
                "--repo", self.repo,
                "-f", f"configuration={req.configuration}",
                "-f", f"scheme={req.scheme}",
            ]
            if ref:
                args += ["--ref", ref]
            res = run_command(args, timeout=60)
            if res.returncode != 0:
                return BuildResult(status="failed", error=f"gh workflow run failed: {res.output.strip()}", duration_ms=int((time.monotonic() - started) * 1000))
            run_id = self._find_run_gh(cancel)
        else:
            status, body = self._api(
                "POST",
                f"/repos/{self.repo}/actions/workflows/{self.workflow}/dispatches",
                {"ref": ref or "main", "inputs": {"configuration": req.configuration, "scheme": req.scheme}},
            )
            if status not in (200, 201, 204):
                return BuildResult(status="failed", error=f"GitHub dispatch failed ({status}): {body[:200]!r}", duration_ms=0)
            run_id = self._find_run_rest(cancel)
        if run_id is None:
            return BuildResult(status="cancelled" if cancel.is_set() else "failed", error="could not locate workflow run", duration_ms=int((time.monotonic() - started) * 1000))
        on_log(f"[ci] run id {run_id}")
        conclusion = self._poll_run(run_id, on_log, cancel)
        if cancel.is_set():
            return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
        logs = self._fetch_logs(run_id)
        for line in logs.splitlines()[-200:]:
            on_log(line)
        diags = parse_diagnostics(logs.splitlines())
        if conclusion != "success":
            return BuildResult(status="failed", error=f"GitHub Actions run concluded: {conclusion}", duration_ms=int((time.monotonic() - started) * 1000), diagnostics=diags)
        ipa = self._download_artifact(run_id, work_dir, on_log)
        if not ipa:
            return BuildResult(status="failed", error="workflow succeeded but no .ipa artifact was downloaded", duration_ms=int((time.monotonic() - started) * 1000), diagnostics=diags)
        return BuildResult(
            status="success",
            artifact_path=str(ipa),
            bundle_id=req.bundle_id or None,
            duration_ms=int((time.monotonic() - started) * 1000),
            diagnostics=diags,
            backend_metadata={"repo": self.repo, "run_id": run_id, "workflow": self.workflow},
        )

    def _default_branch(self) -> str:
        if self.ref:
            return self.ref
        if self.gh:
            res = run_command([self.gh, "repo", "view", self.repo, "--json", "defaultBranchRef", "-q", ".defaultBranchRef.name"], timeout=20)
            if res.returncode == 0 and res.output.strip():
                return res.output.strip()
        return "main"

    def _find_run_gh(self, cancel: threading.Event) -> int | None:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not cancel.is_set():
            res = run_command(
                [self.gh, "run", "list", "--repo", self.repo, "--workflow", self.workflow,
                 "--limit", "1", "--json", "databaseId,createdAt"],
                timeout=30,
            )
            if res.returncode == 0 and res.output.strip():
                try:
                    items = json.loads(res.output)
                    if items:
                        return int(items[0]["databaseId"])
                except (ValueError, KeyError, TypeError):
                    pass
            time.sleep(min(self.poll_interval, 3))
        return None

    def _find_run_rest(self, cancel: threading.Event) -> int | None:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not cancel.is_set():
            status, body = self._api("GET", f"/repos/{self.repo}/actions/workflows/{self.workflow}/runs?per_page=1")
            if status == 200:
                try:
                    runs = json.loads(body).get("workflow_runs", [])
                    if runs:
                        return int(runs[0]["id"])
                except (ValueError, KeyError, TypeError):
                    pass
            time.sleep(self.poll_interval)
        return None

    def _poll_run(self, run_id: int, on_log: Callable[[str], None], cancel: threading.Event) -> str:
        last_status = ""
        while not cancel.is_set():
            if self.gh:
                res = run_command(
                    [self.gh, "run", "view", str(run_id), "--repo", self.repo, "--json", "status,conclusion"],
                    timeout=30,
                )
                if res.returncode == 0:
                    try:
                        data = json.loads(res.output)
                        status = data.get("status", "")
                        conclusion = data.get("conclusion") or ""
                    except ValueError:
                        status, conclusion = "", ""
                else:
                    status, conclusion = "", ""
            else:
                status_code, body = self._api("GET", f"/repos/{self.repo}/actions/runs/{run_id}")
                if status_code == 200:
                    data = json.loads(body)
                    status = data.get("status", "")
                    conclusion = data.get("conclusion") or ""
                else:
                    status, conclusion = "", ""
            if status and status != last_status:
                on_log(f"[ci] status: {status}")
                last_status = status
            if status == "completed":
                return conclusion or "unknown"
            time.sleep(self.poll_interval)
        return "cancelled"

    def _fetch_logs(self, run_id: int) -> str:
        if self.gh:
            res = run_command([self.gh, "run", "view", str(run_id), "--repo", self.repo, "--log"], timeout=120)
            if res.returncode == 0:
                return res.output
        status, body = self._api("GET", f"/repos/{self.repo}/actions/runs/{run_id}/logs", accept="application/vnd.github+json")
        if status in (200, 302) and body:
            return body.decode("utf-8", errors="replace")
        return ""

    def _download_artifact(self, run_id: int, work_dir: Path, on_log: Callable[[str], None]) -> Path | None:
        dest = work_dir / f"gh-artifact-{run_id}"
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        if self.gh:
            res = run_command(
                [self.gh, "run", "download", str(run_id), "--repo", self.repo,
                 "-n", self.artifact_name, "-D", str(dest)],
                timeout=300,
            )
            if res.returncode != 0:
                on_log(f"[ci] gh run download failed: {res.output.strip()}")
                return None
        else:
            status, body = self._api("GET", f"/repos/{self.repo}/actions/runs/{run_id}/artifacts")
            if status != 200:
                on_log(f"[ci] artifact listing failed ({status})")
                return None
            try:
                arts = json.loads(body).get("artifacts", [])
            except ValueError:
                arts = []
            art = next((a for a in arts if a.get("name") == self.artifact_name), None)
            if not art:
                on_log("[ci] artifact not found")
                return None
            status, zbytes = self._api("GET", art["archive_download_url"], accept="application/vnd.github+json")
            if status != 200:
                on_log(f"[ci] artifact download failed ({status})")
                return None
            zpath = dest / "artifact.zip"
            zpath.write_bytes(zbytes)
            with zipfile.ZipFile(zpath) as zf:
                zf.extractall(dest)
        ipas = sorted(dest.rglob("*.ipa"))
        return ipas[0] if ipas else None

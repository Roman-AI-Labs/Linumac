"""Experimental local cross-compile backend (user-supplied iOS SDK)."""

from __future__ import annotations

import os
import plistlib
import shlex
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from linumac.backends.base import BuildBackend, BuildRequest, BuildResult, Capabilities
from linumac.backends.parsers import parse_diagnostics
from linumac.core.proc import run_command, stream_command


class LocalCrossBackend(BuildBackend):
    type = "local-cross"

    def __init__(self, backend_id: str, config: Any, project_root: Path, project_config: Any = None):
        super().__init__(backend_id, config, project_root, project_config)
        sdk = str(config.get("sdk_path", ""))
        self.sdk_path = Path(os.path.expanduser(sdk)) if sdk else None
        self.signer = str(config.get("signer", "zsign"))
        cert = str(config.get("cert", ""))
        profile = str(config.get("profile", ""))
        self.cert = Path(os.path.expanduser(cert)) if cert else None
        self.profile = Path(os.path.expanduser(profile)) if profile else None
        self.target = str(config.get("target", ""))
        self.swiftc = str(config.get("swiftc", "swiftc"))
        self.clang = str(config.get("clang", "clang"))

    def _tool(self, name: str) -> str | None:
        if os.path.sep in name:
            return name if os.access(os.path.expanduser(name), os.X_OK) else None
        return shutil.which(name)

    def probe(self, *, use_cache: bool = False) -> Capabilities:
        if use_cache and self._capabilities is not None and (time.time() - self._capabilities_at) < 30:
            return self._capabilities
        caps = Capabilities(experimental=True)
        notes: list[str] = []
        if not self.sdk_path:
            notes.append("sdk_path not configured (user-supplied iOS SDK required)")
        elif not self.sdk_path.is_dir():
            notes.append(f"SDK path not found: {self.sdk_path}")
        else:
            caps.tools.append("ios-sdk")
        swiftc = self._tool(self.swiftc)
        clang = self._tool(self.clang)
        if swiftc:
            caps.tools.append("swiftc")
        if clang:
            caps.tools.append("clang")
        if not swiftc and not clang:
            notes.append("no swiftc/clang found")
        signer = self._tool(self.signer)
        if signer:
            caps.tools.append(self.signer)
        else:
            notes.append(f"signer '{self.signer}' not found")
        if self.sdk_path and self.sdk_path.is_dir() and (swiftc or clang):
            caps.reachable = True
            caps.supports_build = True
            caps.supports_signing = bool(signer and self.cert and self.profile)
            if not caps.supports_signing:
                notes.append("signing requires cert + profile + signer")
            notes.append("experimental: no actool/ibtool; asset catalogs/storyboards unsupported")
        caps.notes = "; ".join(notes)
        self._capabilities, self._capabilities_at = caps, time.time()
        return caps

    def build(self, req: BuildRequest, on_log: Callable[[str], None], cancel: threading.Event) -> BuildResult:
        started = time.monotonic()
        caps = self.probe()
        if not caps.reachable:
            return BuildResult(status="failed", error=f"local-cross not ready: {caps.notes}", duration_ms=0)
        work_dir = Path(req.work_dir) if req.work_dir else self.project_root / ".linumac" / "tmp" / req.scheme
        work_dir.mkdir(parents=True, exist_ok=True)
        app_name = req.scheme
        app_dir = work_dir / f"{app_name}.app"
        if app_dir.exists():
            shutil.rmtree(app_dir)
        app_dir.mkdir(parents=True)
        deployment = req.deployment_target or "16.0"
        target = self.target or f"arm64-apple-ios{deployment}"
        sources = self.project_root / "Sources"
        swift_files = sorted(sources.rglob("*.swift")) if sources.is_dir() else []
        objc_files = sorted(list(sources.rglob("*.m")) + list(sources.rglob("*.mm"))) if sources.is_dir() else []
        captured: list[str] = []

        def emit(line: str) -> None:
            captured.append(line)
            on_log(line)

        sdk = str(self.sdk_path)
        binary = app_dir / app_name
        swiftc = self._tool(self.swiftc)
        clang = self._tool(self.clang)
        if swift_files and not swiftc:
            return BuildResult(status="failed", error="swiftc not found", duration_ms=int((time.monotonic() - started) * 1000))
        if swift_files:
            on_log(f"[local-cross] swiftc ({len(swift_files)} files) → {target}")
            argv = [
                swiftc, "-target", target, "-sdk", sdk, "-emit-executable",
                "-o", str(binary),
            ] + [str(f) for f in swift_files]
            res = stream_command(argv, on_line=emit, cancel=cancel)
            if res.returncode != 0:
                return self._fail(captured, started, cancel, "swiftc failed")
        elif objc_files:
            if not clang:
                return BuildResult(status="failed", error="clang not found", duration_ms=0)
            on_log(f"[local-cross] clang ({len(objc_files)} files) → {target}")
            argv = [
                clang, "-target", target, "-isysroot", sdk, "-fobjc-arc",
                "-framework", "UIKit", "-framework", "Foundation",
                "-o", str(binary),
            ] + [str(f) for f in objc_files]
            res = stream_command(argv, on_line=emit, cancel=cancel)
            if res.returncode != 0:
                return self._fail(captured, started, cancel, "clang failed")
        else:
            return BuildResult(status="failed", error="no Swift/ObjC sources found under Sources/", duration_ms=0)

        # Info.plist
        plist_path = self.project_root / "Info.plist"
        if plist_path.is_file():
            shutil.copy2(plist_path, app_dir / "Info.plist")
        else:
            bundle_id = req.bundle_id or "com.example.app"
            info = {
                "CFBundleName": app_name,
                "CFBundleIdentifier": bundle_id,
                "CFBundleExecutable": app_name,
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": "1.0",
                "CFBundleVersion": "1",
                "MinimumOSVersion": deployment,
                "UIDeviceFamily": [1, 2],
                "UILaunchScreen": {},
            }
            with open(app_dir / "Info.plist", "wb") as fh:
                plistlib.dump(info, fh)
        # Copy loose resources (asset catalogs are not compiled without actool)
        assets = self.project_root / "Sources" / "Assets.xcassets"
        if assets.is_dir():
            on_log("[local-cross] warning: Assets.xcassets cannot be compiled without actool; skipped")
        for res_dir in (self.project_root / "Resources",):
            if res_dir.is_dir():
                for item in res_dir.iterdir():
                    dest = app_dir / item.name
                    if item.is_dir():
                        shutil.copytree(item, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, dest)

        # Sign
        if caps.supports_signing:
            signer = self._tool(self.signer)
            assert signer is not None and self.cert and self.profile
            on_log(f"[local-cross] signing with {self.signer}")
            if self.signer == "zsign":
                argv = [
                    signer, "-k", str(self.cert), "-m", str(self.profile),
                    "-o", str(work_dir / f"{app_name}.ipa"), str(app_dir),
                ]
            else:
                argv = [signer, "-S", str(self.profile), str(binary)]
            res = stream_command(argv, on_line=emit, cancel=cancel)
            if res.returncode != 0:
                return self._fail(captured, started, cancel, "signing failed")
        else:
            on_log("[local-cross] warning: unsigned build (configure signer/cert/profile to sign)")

        # Package IPA
        ipa_path = work_dir / f"{app_name}.ipa"
        if not ipa_path.is_file():
            with zipfile.ZipFile(ipa_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in app_dir.rglob("*"):
                    if path.is_file():
                        zf.write(path, Path("Payload") / app_dir.name / path.relative_to(app_dir))
        return BuildResult(
            status="success",
            artifact_path=str(ipa_path),
            bundle_id=req.bundle_id or None,
            duration_ms=int((time.monotonic() - started) * 1000),
            diagnostics=parse_diagnostics(captured),
            backend_metadata={"experimental": True, "signed": caps.supports_signing, "target": target},
        )

    def _fail(self, captured: list[str], started: float, cancel: threading.Event, msg: str) -> BuildResult:
        return BuildResult(
            status="cancelled" if cancel.is_set() else "failed",
            error=msg,
            duration_ms=int((time.monotonic() - started) * 1000),
            diagnostics=parse_diagnostics(captured),
        )

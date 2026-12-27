"""Fake build backend for tests and end-to-end flows without Mac/CI."""

from __future__ import annotations

import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from linumac.backends.base import (
    BuildBackend,
    BuildRequest,
    BuildResult,
    Capabilities,
    Diagnostic,
)


class FakeBackend(BuildBackend):
    type = "fake"

    def probe(self, *, use_cache: bool = False) -> Capabilities:
        caps = Capabilities(
            reachable=True,
            tools=["fake-xcodebuild"],
            supports_build=True,
            supports_signing=True,
            supports_lsp=False,
            supports_simulator=False,
            supports_device_install=False,
            notes="fake backend for tests",
        )
        self._capabilities = caps
        return caps

    def build(self, req: BuildRequest, on_log: Callable[[str], None], cancel: threading.Event) -> BuildResult:
        started = time.monotonic()
        behavior = str(self.config.get("behavior", "success"))
        on_log("[fake] starting build")
        on_log(f"[fake] scheme={req.scheme} config={req.configuration}")
        lines = int(self.config.get("lines", 3))
        delay = float(self.config.get("delay", 0.0))
        for i in range(lines):
            if cancel.is_set():
                return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
            on_log(f"[fake] step {i + 1}/{lines}")
            if delay:
                if cancel.wait(delay):
                    return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
        if behavior == "fail":
            on_log("/tmp/Fake.swift:10:5: error: cannot find 'Widget' in scope")
            on_log("/tmp/Fake.swift:12: warning: unused variable 'x'")
            return BuildResult(
                status="failed",
                error="fake build failure",
                duration_ms=int((time.monotonic() - started) * 1000),
                diagnostics=[
                    Diagnostic("/tmp/Fake.swift", 10, 5, "error", "cannot find 'Widget' in scope"),
                    Diagnostic("/tmp/Fake.swift", 12, 0, "warning", "unused variable 'x'"),
                ],
            )
        if behavior == "cancel":
            while not cancel.is_set():
                time.sleep(0.02)
            return BuildResult(status="cancelled", error="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
        if behavior == "error":
            raise RuntimeError("fake backend exploded")

        work_dir = Path(req.work_dir) if req.work_dir else Path(req.project_root) / ".linumac" / "tmp"
        work_dir.mkdir(parents=True, exist_ok=True)
        ipa = work_dir / f"{req.scheme}.ipa"
        with zipfile.ZipFile(ipa, "w") as zf:
            zf.writestr("Payload/Fake.app/Info.plist", "<plist>fake</plist>")
            zf.writestr("Payload/Fake.app/Fake", "fake-binary")
        on_log(f"[fake] built {ipa.name}")
        return BuildResult(
            status="success",
            artifact_path=str(ipa),
            bundle_id=req.bundle_id or "com.example.fake",
            duration_ms=int((time.monotonic() - started) * 1000),
            diagnostics=[],
            backend_metadata={"fake": True, "scheme": req.scheme},
        )

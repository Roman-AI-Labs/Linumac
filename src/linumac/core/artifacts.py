"""Build history, artifact storage, sha256, and pruning."""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from linumac.util import new_id, now_iso, read_json, write_json


@dataclass
class BuildRecord:
    id: str
    backend: str
    status: str = "queued"  # queued | running | success | failed | cancelled | interrupted
    created_at: str = field(default_factory=now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    scheme: str = ""
    configuration: str = "Debug"
    artifact_name: str | None = None
    artifact_size: int | None = None
    sha256: str | None = None
    bundle_id: str | None = None
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    logs_path: str | None = None
    backend_metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BuildRecord":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


class ArtifactStore:
    def __init__(self, project_root: Path, keep: int = 10):
        self.project_root = Path(project_root).expanduser().resolve()
        self.linumac_dir = self.project_root / ".linumac"
        self.builds_dir = self.linumac_dir / "builds"
        self.index_path = self.builds_dir / "index.json"
        self.keep = max(1, int(keep))
        self._lock = threading.RLock()
        self._records: dict[str, BuildRecord] = {}
        self._order: list[str] = []
        self._load()

    def _load(self) -> None:
        self.builds_dir.mkdir(parents=True, exist_ok=True)
        data = read_json(self.index_path, default=None)
        if isinstance(data, dict):
            raw_records = data.get("builds", [])
        elif isinstance(data, list):
            raw_records = data
        else:
            raw_records = []
        for raw in raw_records:
            try:
                rec = BuildRecord.from_dict(raw)
            except (TypeError, ValueError):
                continue
            self._records[rec.id] = rec
            self._order.append(rec.id)

    def _save(self) -> None:
        self.builds_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "builds": [self._records[bid].to_dict() for bid in self._order if bid in self._records],
        }
        write_json(self.index_path, payload)

    def mark_interrupted(self) -> list[str]:
        """On daemon startup, mark orphaned queued/running builds as interrupted."""
        changed: list[str] = []
        with self._lock:
            for bid in self._order:
                rec = self._records.get(bid)
                if rec and rec.status in ("queued", "running"):
                    rec.status = "interrupted"
                    rec.finished_at = now_iso()
                    rec.error = rec.error or "daemon restarted before build finished"
                    changed.append(bid)
            if changed:
                self._save()
        return changed

    def new_build(self, backend: str, scheme: str, configuration: str) -> BuildRecord:
        with self._lock:
            bid = new_id("b")
            rec = BuildRecord(id=bid, backend=backend, scheme=scheme, configuration=configuration)
            rec.logs_path = f"builds/{bid}/build.log"
            self._records[bid] = rec
            self._order.append(bid)
            (self.builds_dir / bid).mkdir(parents=True, exist_ok=True)
            self._save()
            return rec

    def update(self, record: BuildRecord) -> None:
        with self._lock:
            self._records[record.id] = record
            if record.id not in self._order:
                self._order.append(record.id)
            self._save()

    def get(self, build_id: str) -> BuildRecord | None:
        with self._lock:
            return self._records.get(build_id)

    def list(self) -> list[BuildRecord]:
        with self._lock:
            return [self._records[bid] for bid in reversed(self._order) if bid in self._records]

    def build_dir(self, build_id: str) -> Path:
        return self.builds_dir / build_id

    def log_file(self, record: BuildRecord) -> Path:
        return self.project_root / ".linumac" / (record.logs_path or f"builds/{record.id}/build.log")

    def read_log(self, build_id: str, max_bytes: int = 2 * 1024 * 1024) -> str:
        rec = self.get(build_id)
        if not rec:
            raise KeyError(build_id)
        path = self.log_file(rec)
        if not path.is_file():
            return ""
        data = path.read_bytes()[-max_bytes:]
        return data.decode("utf-8", errors="replace")

    def add_artifact(self, record: BuildRecord, source: Path, name: str | None = None) -> Path:
        """Copy an artifact into the build directory, record sha256/size."""
        source = Path(source)
        if not source.exists():
            raise FileNotFoundError(source)
        build_dir = self.build_dir(record.id)
        build_dir.mkdir(parents=True, exist_ok=True)
        artifact_name = name or source.name
        dest = build_dir / artifact_name
        if source.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(source, dest)
            # Zip .app directories for download/install consistency.
            zip_base = build_dir / (artifact_name.rstrip("/").replace(".app", "") + ".zip")
            shutil.make_archive(str(zip_base.with_suffix("")), "zip", root_dir=source.parent, base_dir=source.name)
            record.artifact_name = zip_base.name
            record.artifact_size = zip_base.stat().st_size
            record.sha256 = _sha256(zip_base)
            self.update(record)
            return zip_base
        if source.resolve() != dest.resolve():
            shutil.copy2(source, dest)
        record.artifact_name = artifact_name
        record.artifact_size = dest.stat().st_size
        record.sha256 = _sha256(dest)
        self.update(record)
        return dest

    def artifact_file(self, build_id: str) -> Path | None:
        rec = self.get(build_id)
        if not rec or not rec.artifact_name:
            return None
        path = (self.build_dir(build_id) / rec.artifact_name).resolve()
        try:
            path.relative_to(self.build_dir(build_id).resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    def prune(self, keep: int | None = None) -> list[str]:
        keep_n = max(1, int(keep if keep is not None else self.keep))
        removed: list[str] = []
        with self._lock:
            finished = [
                bid for bid in self._order
                if (rec := self._records.get(bid)) and rec.status not in ("queued", "running")
            ]
            while len(finished) > keep_n:
                bid = finished.pop(0)
                rec = self._records.pop(bid, None)
                self._order.remove(bid)
                if rec:
                    bdir = self.builds_dir / bid
                    if bdir.is_dir():
                        shutil.rmtree(bdir, ignore_errors=True)
                    removed.append(bid)
            if removed:
                self._save()
        return removed


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_builds_index(project_root: Path) -> list[dict[str, Any]]:
    store = ArtifactStore(project_root)
    return [r.to_dict() for r in store.list()]

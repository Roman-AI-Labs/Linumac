"""Workspace file operations, search, and file watching (inotify/polling)."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import select
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable

from linumac.core.project import PathJail, PathJailError
from linumac.util import atomic_write_bytes, atomic_write_text


DEFAULT_IGNORES = {
    ".git",
    ".linumac",
    "DerivedData",
    ".build",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".swiftpm",
}

MAX_READ_BYTES = 8 * 1024 * 1024
MAX_SEARCH_FILE_BYTES = 1 * 1024 * 1024


class FileService:
    def __init__(self, root: Path, ignores: set[str] | None = None):
        self.root = Path(root).expanduser().resolve()
        self.jail = PathJail(self.root)
        self.ignores = set(DEFAULT_IGNORES)
        if ignores:
            self.ignores |= set(ignores)

    def _ignored(self, name: str) -> bool:
        return name in self.ignores

    def tree(self, subpath: str = "", depth: int = 12) -> list[dict[str, Any]]:
        base = self.jail.resolve(subpath, allow_root=True) if subpath else self.root
        if not base.exists():
            raise FileNotFoundError(subpath)
        if base.is_file():
            return [self._entry(base)]
        result: list[dict[str, Any]] = []
        self._walk_tree(base, depth, result)
        result.sort(key=lambda e: (e["path"].count("/"), e["path"]))
        return result

    def _walk_tree(self, base: Path, depth: int, out: list[dict[str, Any]]) -> None:
        if depth < 0:
            return
        try:
            entries = sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for entry in entries:
            if self._ignored(entry.name):
                continue
            rel = entry.relative_to(self.root).as_posix()
            item = self._entry(entry)
            out.append(item)
            if entry.is_dir() and not entry.is_symlink():
                self._walk_tree(entry, depth - 1, out)

    def _entry(self, path: Path) -> dict[str, Any]:
        try:
            st = path.stat()
            size = st.st_size
            mtime = st.st_mtime
        except OSError:
            size = 0
            mtime = 0.0
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            rel = path.name
        kind = "dir" if path.is_dir() else "file"
        if path.is_symlink():
            kind = "symlink"
        return {"path": rel, "name": path.name, "type": kind, "size": size, "mtime": mtime}

    def read(self, rel: str) -> dict[str, Any]:
        path = self.jail.resolve(rel)
        if not path.is_file():
            raise FileNotFoundError(rel)
        size = path.stat().st_size
        if size > MAX_READ_BYTES:
            raise ValueError(f"File too large ({size} bytes)")
        data = path.read_bytes()
        binary = b"\x00" in data[:4096]
        if binary:
            return {"path": self.jail.relative(path), "binary": True, "content": "", "size": size}
        return {
            "path": self.jail.relative(path),
            "binary": False,
            "content": data.decode("utf-8", errors="replace"),
            "size": size,
        }

    def write(self, rel: str, content: str | bytes) -> dict[str, Any]:
        path = self.jail.resolve(rel)
        if path == self.root:
            raise PathJailError("Cannot write project root")
        if isinstance(content, str):
            atomic_write_text(path, content)
            size = len(content.encode("utf-8"))
        else:
            atomic_write_bytes(path, content)
            size = len(content)
        return {"path": self.jail.relative(path), "size": size}

    def create(self, rel: str, kind: str = "file", content: str = "") -> dict[str, Any]:
        path = self.jail.resolve(rel)
        if path.exists():
            raise FileExistsError(rel)
        if kind == "dir":
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return self._entry(path)

    def rename(self, src: str, dst: str) -> dict[str, Any]:
        src_path = self.jail.resolve_for_delete(src)
        dst_path = self.jail.resolve_for_delete(dst)
        if not src_path.exists() and not src_path.is_symlink():
            raise FileNotFoundError(src)
        if dst_path.exists():
            raise FileExistsError(dst)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        src_path.rename(dst_path)
        return self._entry(dst_path)

    def delete(self, rel: str) -> dict[str, Any]:
        path = self.jail.resolve_for_delete(rel)
        if not path.exists() and not path.is_symlink():
            raise FileNotFoundError(rel)
        if path.is_dir() and not path.is_symlink():
            import shutil

            shutil.rmtree(path)
        else:
            path.unlink()
        return {"path": rel, "deleted": True}

    def search(
        self,
        query: str,
        *,
        regex: bool = False,
        case_sensitive: bool = False,
        max_results: int = 200,
    ) -> list[dict[str, Any]]:
        if not query:
            return []
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            pattern = re.compile(query if regex else re.escape(query), flags)
        except re.error as exc:
            raise ValueError(f"Invalid regex: {exc}") from exc
        results: list[dict[str, Any]] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not self._ignored(d))
            for fname in sorted(filenames):
                if self._ignored(fname):
                    continue
                path = Path(dirpath) / fname
                try:
                    if path.is_symlink() or path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in data[:1024]:
                    continue
                text = data.decode("utf-8", errors="replace")
                rel = path.relative_to(self.root).as_posix()
                for lineno, line in enumerate(text.splitlines(), 1):
                    m = pattern.search(line)
                    if m:
                        results.append(
                            {
                                "path": rel,
                                "line": lineno,
                                "column": m.start() + 1,
                                "text": line[:400],
                            }
                        )
                        if len(results) >= max_results:
                            return results
        return results

    def snapshot(self) -> dict[str, tuple[int, int]]:
        snap: dict[str, tuple[int, int]] = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not self._ignored(d)]
            for fname in filenames:
                if self._ignored(fname):
                    continue
                path = Path(dirpath) / fname
                try:
                    st = path.stat()
                except OSError:
                    continue
                snap[path.relative_to(self.root).as_posix()] = (st.st_mtime_ns, st.st_size)
        return snap


class FileWatcher:
    """Watch a project tree; uses Linux inotify when possible, else polling."""

    def __init__(
        self,
        root: Path,
        callback: Callable[[dict[str, Any]], None],
        *,
        mode: str = "auto",
        interval: float = 2.0,
        debounce: float = 0.2,
        ignores: set[str] | None = None,
    ):
        self.root = Path(root).expanduser().resolve()
        self.callback = callback
        self.mode = mode
        self.interval = interval
        self.debounce = debounce
        self.fs = FileService(self.root, ignores=ignores)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.active_mode = "poll"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        use_inotify = self.mode in ("auto", "inotify") and self._try_inotify()
        self.active_mode = "inotify" if use_inotify else "poll"
        if not use_inotify:
            initial = self.fs.snapshot()
            self._thread = threading.Thread(
                target=self._poll_loop, args=(initial,), name="linumac-watcher", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None

    def _emit(self, paths: list[str]) -> None:
        if not paths:
            return
        try:
            self.callback({"type": "changed", "paths": sorted(set(paths))})
        except Exception:
            pass

    def _poll_loop(self, prev: dict[str, tuple[int, int]]) -> None:
        while not self._stop.wait(self.interval):
            current = self.fs.snapshot()
            changed: list[str] = []
            for path, sig in current.items():
                if prev.get(path) != sig:
                    changed.append(path)
            for path in prev:
                if path not in current:
                    changed.append(path)
            prev = current
            if changed:
                self._emit(changed)

    def _try_inotify(self) -> bool:
        if not hasattr(os, "uname") or not os.uname().sysname == "Linux":
            return False
        try:
            libc_name = ctypes.util.find_library("c") or "libc.so.6"
            libc = ctypes.CDLL(libc_name, use_errno=True)
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd < 0:
                return False
            # inotify_add_watch(fd, path, mask)
            IN_MODIFY = 0x00000002
            IN_ATTRIB = 0x00000004
            IN_CLOSE_WRITE = 0x00000008
            IN_MOVED_FROM = 0x00000040
            IN_MOVED_TO = 0x00000080
            IN_CREATE = 0x00000100
            IN_DELETE = 0x00000200
            IN_DELETE_SELF = 0x00000400
            IN_MOVE_SELF = 0x00000800
            IN_ISDIR = 0x40000000
            mask = (
                IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO
                | IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF
            )
            wd_to_path: dict[int, str] = {}

            def add_watch(path: Path) -> int:
                raw = os.fsencode(str(path))
                wd = libc.inotify_add_watch(fd, raw, mask)
                if wd >= 0:
                    wd_to_path[wd] = path.relative_to(self.root).as_posix() if path != self.root else ""
                return wd

            add_watch(self.root)
            for dirpath, dirnames, _ in os.walk(self.root):
                dirnames[:] = [d for d in dirnames if not self.fs._ignored(d)]
                for d in dirnames:
                    add_watch(Path(dirpath) / d)
            if not wd_to_path:
                os.close(fd)
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._inotify_loop, args=(fd, wd_to_path, IN_ISDIR, add_watch, IN_CREATE, IN_MOVED_TO),
                name="linumac-inotify", daemon=True,
            )
            self._thread.start()
            return True
        except Exception:
            try:
                if "fd" in locals() and fd >= 0:
                    os.close(fd)
            except Exception:
                pass
            return False

    def _inotify_loop(self, fd: int, wd_to_path: dict[int, str], IN_ISDIR: int, add_watch, IN_CREATE: int, IN_MOVED_TO: int) -> None:
        header_fmt = "iIII"
        header_size = struct.calcsize(header_fmt)
        pending: set[str] = set()
        last_event = 0.0
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if ready:
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    data = b""
                except OSError:
                    break
                offset = 0
                while offset + header_size <= len(data):
                    wd, mask, cookie, length = struct.unpack_from(header_fmt, data, offset)
                    offset += header_size
                    name_bytes = data[offset:offset + length].split(b"\x00", 1)[0]
                    offset += length
                    name = name_bytes.decode("utf-8", errors="replace")
                    base = wd_to_path.get(wd, "")
                    rel = f"{base}/{name}".strip("/") if name else base
                    if rel and not any(part in self.fs.ignores for part in Path(rel).parts):
                        pending.add(rel)
                    if mask & (IN_CREATE | IN_MOVED_TO) and (mask & IN_ISDIR) and rel:
                        child = self.root / rel
                        if child.is_dir() and not child.is_symlink():
                            add_watch(child)
                last_event = time.monotonic()
            if pending and (time.monotonic() - last_event) >= self.debounce:
                batch = list(pending)
                pending.clear()
                self._emit(batch)
        try:
            os.close(fd)
        except OSError:
            pass

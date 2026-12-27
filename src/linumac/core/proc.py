"""Subprocess and PTY helpers with cancellation and shell-free execution."""

from __future__ import annotations

import errno
import fcntl
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence


@dataclass
class CommandResult:
    returncode: int
    output: str
    duration_ms: int
    timed_out: bool = False


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)


def run_command(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    input_text: str | None = None,
) -> CommandResult:
    """Run argv without a shell; capture merged stdout/stderr."""
    started = time.monotonic()
    proc = subprocess.Popen(
        list(argv),
        cwd=str(cwd) if cwd else None,
        env=env,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    timed_out = False
    try:
        out, _ = proc.communicate(
            input=input_text.encode("utf-8") if input_text is not None else None,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_process_group(proc)
        out, _ = proc.communicate()
    return CommandResult(
        returncode=proc.returncode if proc.returncode is not None else -1,
        output=_decode(out or b""),
        duration_ms=int((time.monotonic() - started) * 1000),
        timed_out=timed_out,
    )


def kill_process_group(proc: subprocess.Popen[Any], grace: float = 2.0) -> None:
    """Terminate a process group started with start_new_session=True."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def stream_command(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
    on_line: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
) -> CommandResult:
    """Run argv and stream merged output line-by-line."""
    started = time.monotonic()
    proc = subprocess.Popen(
        list(argv),
        cwd=str(cwd) if cwd else None,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        bufsize=0,
    )
    cancelled = False
    assert proc.stdout is not None
    try:
        while True:
            if cancel is not None and cancel.is_set():
                cancelled = True
                kill_process_group(proc)
                break
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            text = _decode(line).rstrip("\r\n")
            if on_line:
                on_line(text)
        proc.wait()
    finally:
        if proc.poll() is None:
            kill_process_group(proc)
    if cancel is not None and cancel.is_set():
        cancelled = True
    return CommandResult(
        returncode=-1 if cancelled else (proc.returncode if proc.returncode is not None else -1),
        output="",
        duration_ms=int((time.monotonic() - started) * 1000),
    )


class TerminalSession:
    """PTY-backed shell session with pipe fallback."""

    def __init__(
        self,
        argv: Sequence[str] | None = None,
        *,
        cwd: str | os.PathLike[str] | None = None,
        env: dict[str, str] | None = None,
        on_output: Callable[[bytes], None] | None = None,
        rows: int = 24,
        cols: int = 80,
    ):
        self.on_output = on_output
        self._closed = threading.Event()
        self._proc: subprocess.Popen[Any] | None = None
        self._master_fd: int | None = None
        self.mode = "pty"
        if argv is None:
            shell = os.environ.get("SHELL") or shutil.which("bash") or shutil.which("sh") or "/bin/sh"
            argv = [shell]
        self.argv = list(argv)
        self.cwd = str(cwd) if cwd else None
        self.env = env or os.environ.copy()
        self.rows = rows
        self.cols = cols
        self._start()
        self._reader = threading.Thread(target=self._read_loop, name="linumac-term", daemon=True)
        self._reader.start()

    def _start(self) -> None:
        try:
            master, slave = pty.openpty()
            self._set_winsize(master)
            self._proc = subprocess.Popen(
                self.argv,
                cwd=self.cwd,
                env=self.env,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
                close_fds=True,
            )
            os.close(slave)
            self._master_fd = master
            self.mode = "pty"
        except Exception:
            self._proc = subprocess.Popen(
                self.argv,
                cwd=self.cwd,
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                bufsize=0,
            )
            self.mode = "pipe"

    def _set_winsize(self, fd: int) -> None:
        try:
            winsize = struct.pack("HHHH", self.rows, self.cols, 0, 0)
            fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
        except OSError:
            pass

    def _read_loop(self) -> None:
        assert self._proc is not None
        try:
            if self.mode == "pty" and self._master_fd is not None:
                fd = self._master_fd
                while not self._closed.is_set():
                    try:
                        ready, _, _ = select.select([fd], [], [], 0.2)
                    except (OSError, ValueError):
                        break
                    if not ready:
                        if self._proc.poll() is not None:
                            break
                        continue
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    if self.on_output:
                        self.on_output(chunk)
            else:
                stream = self._proc.stdout
                if stream is not None:
                    while not self._closed.is_set():
                        chunk = stream.read(1024)
                        if not chunk:
                            break
                        if self.on_output:
                            self.on_output(chunk)
        except Exception:
            pass
        finally:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.wait(timeout=1)
                except Exception:
                    pass

    def write(self, data: str | bytes) -> None:
        if self._closed.is_set():
            return
        raw = data.encode("utf-8") if isinstance(data, str) else data
        try:
            if self.mode == "pty" and self._master_fd is not None:
                os.write(self._master_fd, raw)
            elif self._proc and self._proc.stdin:
                self._proc.stdin.write(raw)
                self._proc.stdin.flush()
        except OSError:
            pass

    def resize(self, rows: int, cols: int) -> None:
        self.rows = max(1, int(rows))
        self.cols = max(1, int(cols))
        if self.mode == "pty" and self._master_fd is not None:
            self._set_winsize(self._master_fd)
            if self._proc is not None:
                try:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGWINCH)
                except OSError:
                    pass

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        if self._proc is not None and self._proc.poll() is None:
            kill_process_group(self._proc)
            try:
                self._proc.wait(timeout=1)
            except Exception:  # noqa: BLE001
                pass
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None

"""Pub/sub hub for WebSocket channels and in-process listeners."""

from __future__ import annotations

import threading
from typing import Any, Callable

from linumac.daemon.ws import WSConnection


class Hub:
    def __init__(self):
        self._lock = threading.RLock()
        self._channels: dict[str, set[WSConnection]] = {}
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []

    def add_listener(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    def subscribe(self, ws: WSConnection, channel: str) -> None:
        with self._lock:
            self._channels.setdefault(channel, set()).add(ws)
            ws.channels.add(channel)

    def unsubscribe(self, ws: WSConnection, channel: str | None = None) -> None:
        with self._lock:
            if channel is None:
                for ch in list(ws.channels):
                    subs = self._channels.get(ch)
                    if subs:
                        subs.discard(ws)
                        if not subs:
                            self._channels.pop(ch, None)
                ws.channels.clear()
                return
            subs = self._channels.get(channel)
            if subs:
                subs.discard(ws)
                if not subs:
                    self._channels.pop(channel, None)
            ws.channels.discard(channel)

    def remove(self, ws: WSConnection) -> set[str]:
        with self._lock:
            channels = set(ws.channels)
            self.unsubscribe(ws)
            return channels

    def subscriber_count(self, channel: str) -> int:
        with self._lock:
            return len(self._channels.get(channel, ()))

    def publish(self, channel: str, payload: dict[str, Any]) -> None:
        frame = {"channel": channel, **payload}
        with self._lock:
            subscribers = list(self._channels.get(channel, ()))
            listeners = list(self._listeners)
        for ws in subscribers:
            try:
                ws.send_json(frame)
            except Exception:  # noqa: BLE001
                pass
        for listener in listeners:
            try:
                listener(channel, frame)
            except Exception:  # noqa: BLE001
                pass

    def close_all(self) -> None:
        with self._lock:
            conns = {ws for subs in self._channels.values() for ws in subs}
            self._channels.clear()
        for ws in conns:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

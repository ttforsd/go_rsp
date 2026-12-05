"""Websocket transport running on its own QThread.

The worker owns the socket for both reading and writing; the GUI thread only
enqueues outbound frames, so a slow network never blocks the UI.
"""

from __future__ import annotations

import queue
import threading

import websocket
from PySide6.QtCore import QThread, Signal

from . import protocol


class WebSocketWorker(QThread):
    connected = Signal()
    message = Signal(str)
    failed = Signal(str)   # could not establish the connection (terminal)
    closed = Signal(str)   # connection ended after being established

    def __init__(self, url: str, auth_header: str, parent=None) -> None:
        super().__init__(parent)
        self._url = url
        self._auth_header = auth_header
        self._outbox: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._ws: websocket.WebSocket | None = None

    def send(self, kind: str, value) -> None:
        self._outbox.put(protocol.encode(kind, value))

    def stop(self) -> None:
        self._stop.set()
        self._outbox.put(None)

    def run(self) -> None:
        try:
            self._ws = websocket.create_connection(
                self._url,
                header=[f"Authorization: {self._auth_header}"],
                timeout=10,
                suppress_origin=True,
            )
        except websocket.WebSocketBadStatusException as exc:
            if getattr(exc, "status_code", None) == 401:
                self.failed.emit("Authentication failed — check user and password.")
            else:
                self.failed.emit(f"Server rejected the connection: {exc}")
            return
        except Exception as exc:  # DNS, refused, TLS, timeout
            self.failed.emit(f"Cannot reach server: {exc}")
            return

        self.connected.emit()
        reason = "Disconnected"

        try:
            self._ws.settimeout(0.1)
            while not self._stop.is_set():
                try:
                    raw = self._ws.recv()
                except websocket.WebSocketTimeoutException:
                    raw = ""
                except websocket.WebSocketConnectionClosedException:
                    reason = "Server closed the connection."
                    break
                except Exception as exc:
                    reason = f"Connection error: {exc}"
                    break

                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", "replace")
                if raw:
                    self.message.emit(raw)

                if not self._drain_outbox():
                    reason = "Connection error while sending."
                    break
        finally:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
            self.closed.emit(reason)

    def _drain_outbox(self) -> bool:
        """Send queued frames. Returns False when the socket is unusable."""
        while True:
            try:
                item = self._outbox.get_nowait()
            except queue.Empty:
                return True
            if item is None:
                return True
            try:
                self._ws.send(item)
            except Exception:
                return False

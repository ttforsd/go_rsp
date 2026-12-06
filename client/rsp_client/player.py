"""Video playback in IINA (preferred) or mpv, controlled over mpv's JSON IPC.

Both IINA and mpv embed libmpv and accept ``input-ipc-server``; we launch one
with a private Unix socket and drive it with newline-delimited JSON commands.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import socket
import subprocess
import tempfile
import threading
import time

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .settings import IINA_DEFAULT

log = logging.getLogger(__name__)

IPC_CONNECT_TIMEOUT = 6.0
FILE_LOAD_TIMEOUT_MS = 15_000
POLL_INTERVAL_MS = 500

# A polled position jump larger than this means the user seeked inside the
# player UI (we did not command it). Expected progress between two 500 ms polls
# is about 0.5 s, so these thresholds have plenty of headroom.
SEEK_JUMP_PLAYING = 2.0
SEEK_JUMP_PAUSED = 0.5
# Ignore jumps shortly after we send a seek ourselves: mpv can report the old
# position for a moment while an exact seek is still being applied.
SEEK_SETTLE_TIME = 3.0


class PlayerIpcWorker(QThread):
    """Owns the player's Unix socket (reads and writes)."""

    line = Signal(str)
    closed = Signal(str)

    def __init__(self, sock_path: str, parent=None) -> None:
        super().__init__(parent)
        self._sock_path = sock_path
        self._outbox: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()

    def send(self, payload: str) -> None:
        self._outbox.put(payload)

    def stop(self) -> None:
        self._stop.set()
        self._outbox.put(None)

    def run(self) -> None:
        sock = self._connect()
        if sock is None:
            self.closed.emit("Could not connect to the player (IPC socket unavailable).")
            return

        reason = "Player closed."
        buffer = b""
        try:
            sock.settimeout(0.05)
            while not self._stop.is_set():
                while True:
                    try:
                        item = self._outbox.get_nowait()
                    except queue.Empty:
                        break
                    if item is None:
                        return
                    try:
                        sock.sendall(item.encode("utf-8"))
                    except OSError:
                        reason = "Lost the connection to the player."
                        return

                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    reason = "Lost the connection to the player."
                    return
                if not chunk:
                    return

                buffer += chunk
                while b"\n" in buffer:
                    raw, buffer = buffer.split(b"\n", 1)
                    if raw.strip():
                        self.line.emit(raw.decode("utf-8", "replace"))
        finally:
            try:
                sock.close()
            except OSError:
                pass
            self.closed.emit(reason)

    def _connect(self) -> socket.socket | None:
        deadline = time.monotonic() + IPC_CONNECT_TIMEOUT
        while time.monotonic() < deadline and not self._stop.is_set():
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.settimeout(1.0)
                sock.connect(self._sock_path)
                return sock
            except OSError:
                sock.close()
                time.sleep(0.1)
        return None


class PlayerController(QObject):
    """High-level playback control with IINA/mpv fallback."""

    loaded = Signal(str)           # backend name; the video is ready
    time_changed = Signal(float)
    sought = Signal(float)         # the position jumped from outside our control
    duration_changed = Signal(float)
    pause_changed = Signal(bool)   # observed change (including from the player UI)
    ended = Signal()
    failed = Signal(str)
    lost = Signal(str)
    info = Signal(str)             # non-error status note (e.g. backend switch)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._worker: PlayerIpcWorker | None = None
        self._proc: subprocess.Popen | None = None
        self._sockdir: str | None = None
        self._pending: dict[int, object] = {}
        self._next_id = 1
        self._attempt = 0
        self._ready = False
        self._url = ""
        self._backend = ""
        self._time = 0.0
        self._duration: float | None = None
        self._paused = True
        self._time_gen = 0
        self._pause_gen = 0
        self._jump_ignore_until = 0.0
        self._poll_count = 0
        self._candidates: list[tuple[str, str]] = []
        self._candidate_index = 0

        self._poll = QTimer(self)
        self._poll.setInterval(POLL_INTERVAL_MS)
        self._poll.timeout.connect(self._poll_state)

        # mpv can finish loading the file before our IPC client connects, in
        # which case the one-shot file-loaded event is missed. Probe the path
        # property until it succeeds.
        self._load_probe = QTimer(self)
        self._load_probe.setInterval(250)
        self._load_probe.timeout.connect(self._probe_loaded)

    # -- public API ---------------------------------------------------------

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def url(self) -> str:
        return self._url

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def current_time(self) -> float:
        return self._time

    @property
    def duration(self) -> float | None:
        return self._duration

    @property
    def paused(self) -> bool:
        return self._paused

    def start(self, url: str, backend: str = "auto", iina_path: str = "", mpv_path: str = "") -> None:
        self.stop()
        self._url = url
        self._ready = False
        self._backend = ""
        self._time = 0.0
        self._duration = None
        self._paused = True
        self._candidates = self._build_candidates(backend, iina_path, mpv_path)
        if not self._candidates:
            self.failed.emit("No video player found — install IINA or mpv.")
            return
        self._try_candidate(0)

    def stop(self) -> None:
        self._attempt += 1
        self._poll.stop()
        self._load_probe.stop()
        self._ready = False
        self._pending.clear()

        worker = self._worker
        self._worker = None
        if worker is not None:
            for signal, slot in ((worker.line, self._on_ipc_line), (worker.closed, self._on_ipc_closed)):
                try:
                    signal.disconnect(slot)
                except Exception:
                    pass
            try:
                worker.send(json.dumps({"command": ["quit"]}) + "\n")
            except Exception:
                pass
            worker.stop()
            worker.wait(2000)
            worker.deleteLater()

        self._cleanup_process()

    def seek(self, seconds: float) -> None:
        if not self._ready:
            return
        target = max(0.0, float(seconds))
        if self._duration:
            target = min(target, self._duration)
        self._time = target
        self._time_gen += 1
        self._jump_ignore_until = time.monotonic() + SEEK_SETTLE_TIME
        self._request(["seek", target, "absolute+exact"])
        self.time_changed.emit(target)

    def set_paused(self, paused: bool) -> None:
        if not self._ready:
            return
        self._paused = bool(paused)
        self._pause_gen += 1
        self._request(["set_property", "pause", bool(paused)])

    # -- backend selection / launch ----------------------------------------

    def _build_candidates(self, backend: str, iina_path: str, mpv_path: str) -> list[tuple[str, str]]:
        if backend == "mpv":
            order = ["mpv", "iina"]
        elif backend == "iina":
            order = ["iina", "mpv"]
        elif self._iina_running() and self._find_mpv(mpv_path):
            # A running IINA takes the open request and never exposes our IPC
            # socket, so its playback would not be controllable. Prefer mpv.
            order = ["mpv", "iina"]
            self.info.emit(
                "IINA is already running — using mpv. Quit IINA, then reconnect to play in IINA."
            )
        else:
            order = ["iina", "mpv"]

        candidates: list[tuple[str, str]] = []
        for name in order:
            exe = self._find_iina(iina_path) if name == "iina" else self._find_mpv(mpv_path)
            if exe:
                candidates.append(("IINA" if name == "iina" else "mpv", exe))
        return candidates

    @staticmethod
    def _iina_running() -> bool:
        try:
            result = subprocess.run(
                ["pgrep", "-x", "IINA"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            return result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _find_iina(override: str) -> str | None:
        for path in (override, os.environ.get("IINA_PATH", ""), IINA_DEFAULT):
            if path and os.access(path, os.X_OK):
                return path
        return None

    @staticmethod
    def _find_mpv(override: str) -> str | None:
        for path in (override, shutil.which("mpv"), "/opt/homebrew/bin/mpv", "/usr/local/bin/mpv", "/usr/bin/mpv"):
            if path and os.access(path, os.X_OK):
                return path
        return None

    def _try_candidate(self, index: int) -> None:
        if index >= len(self._candidates):
            self.failed.emit("Could not start a video player.")
            return

        self._candidate_index = index
        name, exe = self._candidates[index]
        self._backend = name
        self._attempt += 1
        attempt = self._attempt

        try:
            sock_path = self._launch(exe, name, self._url)
        except Exception as exc:
            log.warning("could not launch %s: %s", name, exc)
            self.failed.emit(f"Could not launch {name}: {exc}")
            self._cleanup_process()
            self._try_candidate(index + 1)
            return

        worker = PlayerIpcWorker(sock_path, self)
        self._worker = worker
        worker.line.connect(self._on_ipc_line)
        worker.closed.connect(self._on_ipc_closed)
        worker.start()
        self._load_probe.start()
        QTimer.singleShot(FILE_LOAD_TIMEOUT_MS, lambda: self._ready_timeout(attempt))

    def _launch(self, exe: str, name: str, url: str) -> str:
        self._cleanup_process()
        self._sockdir = tempfile.mkdtemp(prefix="go_rsp_")
        sock_path = os.path.join(self._sockdir, "s.sock")

        if name == "IINA":
            cmd = [
                exe,
                "--no-stdin",
                "--mpv-pause=yes",
                f"--mpv-input-ipc-server={sock_path}",
                url,
            ]
        else:
            cmd = [
                exe,
                f"--input-ipc-server={sock_path}",
                "--pause=yes",
                "--no-terminal",
                "--force-window=yes",
                url,
            ]
        log.info("launching %s: %s", name, " ".join(cmd))
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return sock_path

    def _cleanup_process(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(1)
                except subprocess.TimeoutExpired:
                    pass
        if self._sockdir is not None:
            shutil.rmtree(self._sockdir, ignore_errors=True)
            self._sockdir = None

    # -- IPC plumbing -------------------------------------------------------

    def _request(self, command: list, callback=None) -> None:
        if self._worker is None:
            return
        request_id = self._next_id
        self._next_id += 1
        if callback is not None:
            self._pending[request_id] = callback
        self._worker.send(json.dumps({"command": command, "request_id": request_id}) + "\n")

    def _on_ipc_line(self, raw: str) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return

        if "event" in message:
            self._handle_event(message)
            return

        request_id = message.get("request_id")
        callback = self._pending.pop(request_id, None)
        if callback is not None:
            callback(message)

    def _handle_event(self, message: dict) -> None:
        event = message.get("event")
        if event == "file-loaded":
            self._on_file_loaded()
        elif event == "end-file":
            reason = message.get("reason", "")
            if reason == "eof":
                self.ended.emit()
            elif reason == "error":
                detail = message.get("error") or message.get("file_error") or "unknown error"
                self.failed.emit(f"Could not play the video: {detail}")

    def _on_file_loaded(self) -> None:
        if self._ready:
            return
        self._load_probe.stop()
        self._ready = True
        self._poll_count = 0
        # Read the initial pause state without treating it as a user change.
        self._request(["get_property", "pause"], lambda r: self._on_initial_pause(r, self._pause_gen))
        self._request(["get_property", "duration"], self._on_duration_prop)
        self._poll.start()
        self.loaded.emit(self._backend)

    def _probe_loaded(self) -> None:
        if self._ready or self._worker is None:
            return
        self._request(["get_property", "path"], self._on_path_prop)

    def _on_path_prop(self, response: dict) -> None:
        if self._ready:
            return
        data = response.get("data")
        if response.get("error") == "success" and isinstance(data, str) and data:
            self._on_file_loaded()

    def _ready_timeout(self, attempt: int) -> None:
        if attempt != self._attempt or self._ready:
            return
        self.failed.emit("The player did not load the video in time.")
        self.stop()

    def _on_ipc_closed(self, reason: str) -> None:
        self._worker = None
        log.info("player IPC closed (%s): %s", self._backend, reason)
        if self._ready:
            self._poll.stop()
            self._ready = False
            self._cleanup_process()
            self.lost.emit(reason)
            return

        # IPC never became usable: try the fallback backend, if any.
        if self._candidate_index + 1 < len(self._candidates):
            self._cleanup_process()
            self._try_candidate(self._candidate_index + 1)
        else:
            self.failed.emit(reason)

    # -- polling ------------------------------------------------------------

    def _poll_state(self) -> None:
        if not self._ready:
            return
        time_gen = self._time_gen
        pause_gen = self._pause_gen
        self._request(["get_property", "time-pos"], lambda r: self._on_time_prop(r, time_gen))
        self._request(["get_property", "pause"], lambda r: self._on_pause_prop(r, pause_gen))
        self._poll_count += 1
        if self._duration is None or self._poll_count % 4 == 0:
            self._request(["get_property", "duration"], self._on_duration_prop)

    def _on_time_prop(self, response: dict, generation: int) -> None:
        if generation != self._time_gen or response.get("error") != "success":
            return
        data = response.get("data")
        if isinstance(data, (int, float)):
            new_time = float(data)
            threshold = SEEK_JUMP_PAUSED if self._paused else SEEK_JUMP_PLAYING
            jumped = (
                abs(new_time - self._time) > threshold
                and time.monotonic() >= self._jump_ignore_until
            )
            self._time = new_time
            self.time_changed.emit(new_time)
            if jumped:
                self.sought.emit(new_time)

    def _on_initial_pause(self, response: dict, generation: int) -> None:
        if generation != self._pause_gen:
            return
        data = response.get("data")
        if isinstance(data, bool):
            self._paused = data

    def _on_pause_prop(self, response: dict, generation: int) -> None:
        if generation != self._pause_gen:
            return
        data = response.get("data")
        if isinstance(data, bool) and data != self._paused:
            self._paused = data
            self.pause_changed.emit(data)

    def _on_duration_prop(self, response: dict) -> None:
        if response.get("error") != "success":
            return
        data = response.get("data")
        if isinstance(data, (int, float)) and data > 0:
            value = float(data)
            if self._duration != value:
                self._duration = value
                self.duration_changed.emit(value)

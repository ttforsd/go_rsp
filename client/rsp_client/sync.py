"""Synchronization engine: joins a group, applies remote state, broadcasts local
actions, and keeps the player roughly aligned with the group.

The server echoes nothing back to the sender, so local actions are broadcast
directly. Changes that originate inside the player UI (e.g. pausing in IINA) are
detected by polling and relayed too; an expectation window suppresses echo
loops for changes we applied ourselves.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer, Signal

from . import protocol
from .net import WebSocketWorker
from .player import PlayerController
from .settings import Settings


class SyncEngine(QObject):
    status_changed = Signal(str)
    phase_changed = Signal(str)        # "disconnected" | "connecting" | "connected"
    player_ready = Signal(str)         # backend name
    player_lost = Signal(str)
    time_changed = Signal(float)
    duration_changed = Signal(float)
    paused_changed = Signal(bool)
    error = Signal(str)

    def __init__(self, player: PlayerController, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self._player = player
        self._settings = settings

        self._worker: WebSocketWorker | None = None
        self._group = ""
        self._video_source = ""
        self._joined = False
        self._player_is_ready = False
        self._ready_at = 0.0

        self._desired_time = 0.0
        self._desired_paused = True
        self._have_desired = False
        self._dragging = False
        self._expect_pause: tuple[bool, float] | None = None

        self._ping = QTimer(self)
        self._ping.setInterval(int(self._settings.value("sync/ping_interval_ms")))
        self._ping.timeout.connect(self._ping_tick)

        self._player.loaded.connect(self._on_player_ready)
        self._player.info.connect(self.status_changed)
        self._player.time_changed.connect(self.time_changed)
        self._player.sought.connect(self._on_player_sought)
        self._player.duration_changed.connect(self.duration_changed)
        self._player.pause_changed.connect(self._on_player_pause)
        self._player.ended.connect(self._on_player_ended)
        self._player.failed.connect(self._on_player_failed)
        self._player.lost.connect(self._on_player_lost)

    # -- session lifecycle --------------------------------------------------

    def start_session(self, server: str, user: str, password: str, group: str, video: str) -> None:
        self.stop_session()

        try:
            url = protocol.normalize_server_url(server)
        except ValueError as exc:
            self.error.emit(str(exc))
            return

        user = user.strip()
        group = group.strip()
        if not user:
            self.error.emit("User is required.")
            return
        if not group:
            self.error.emit("Group is required.")
            return

        video = protocol.normalize_video_source(video)
        self._group = group
        self._video_source = video
        self._desired_time = 0.0
        self._desired_paused = True
        self._have_desired = False
        self._expect_pause = None
        self._dragging = False

        if video:
            if not (self._player_is_ready and self._player.url == video):
                self._start_player(video)
        else:
            self.status_changed.emit("No video selected — joining the group only.")

        worker = WebSocketWorker(url, protocol.basic_auth_header(user, password), self)
        self._worker = worker
        worker.connected.connect(self._on_ws_connected)
        worker.message.connect(self._on_ws_message)
        worker.failed.connect(self._on_ws_failed)
        worker.closed.connect(self._on_ws_closed)

        self.phase_changed.emit("connecting")
        self.status_changed.emit("Connecting…")
        worker.start()

    def stop_session(self) -> None:
        self._joined = False
        self._update_timers()

        worker = self._worker
        self._worker = None
        if worker is not None:
            for signal, slot in (
                (worker.connected, self._on_ws_connected),
                (worker.message, self._on_ws_message),
                (worker.failed, self._on_ws_failed),
                (worker.closed, self._on_ws_closed),
            ):
                try:
                    signal.disconnect(slot)
                except Exception:
                    pass
            worker.stop()
            worker.wait(3000)
            worker.deleteLater()

        self.phase_changed.emit("disconnected")

    def shutdown(self) -> None:
        self.stop_session()
        self._player.stop()

    def set_video(self, video: str) -> None:
        """Start or switch the video while a session is already joined."""
        if not self._joined:
            return
        video = protocol.normalize_video_source(video)
        self._video_source = video
        if not video:
            if self._player_is_ready:
                self._player.stop()
                self._player_is_ready = False
                self._update_timers()
            return
        if self._player_is_ready and self._player.url == video:
            return
        self._start_player(video)

    def _start_player(self, video: str) -> None:
        self._player_is_ready = False
        self._player.start(
            video,
            backend=self._settings.value("player/backend"),
            iina_path=self._settings.value("player/iina_path"),
            mpv_path=self._settings.value("player/mpv_path"),
        )

    # -- user actions -------------------------------------------------------

    def toggle_play(self) -> None:
        if not self._player_is_ready:
            return
        paused = not self._player.paused
        self._expect_pause = (paused, time.monotonic() + 2.0)
        self._desired_paused = paused
        self._player.set_paused(paused)
        self.paused_changed.emit(paused)
        if self._joined:
            self._send("time_pos", self._player.current_time)
            self._send("pause", paused)

    def seek(self, seconds: float) -> None:
        if not self._player_is_ready:
            return
        self._player.seek(seconds)
        self._desired_time = self._player.current_time
        if self._joined:
            self._send("time_pos", self._desired_time)

    def skip(self, delta: float) -> None:
        if not self._player_is_ready:
            return
        self.seek(self._player.current_time + delta)

    def begin_slider(self) -> None:
        self._dragging = True

    def end_slider(self, seconds: float) -> None:
        self._dragging = False
        if abs(seconds - self._player.current_time) > 0.5:
            self.seek(seconds)

    # -- player events ------------------------------------------------------

    def _on_player_ready(self, backend: str) -> None:
        self._player_is_ready = True
        self._ready_at = time.monotonic()
        self.player_ready.emit(backend)

        if self._have_desired:
            self._player.seek(self._desired_time)
            if self._player.paused != self._desired_paused:
                self._expect_pause = (self._desired_paused, time.monotonic() + 2.0)
                self._player.set_paused(self._desired_paused)

        self.paused_changed.emit(self._player.paused)
        self.status_changed.emit(f"Player ready ({backend})")
        self._update_timers()

    def _on_player_sought(self, seconds: float) -> None:
        """The position jumped inside the player itself (e.g. a skip in IINA)."""
        if not self._joined or not self._player_is_ready or self._dragging:
            return
        self._desired_time = seconds
        self._have_desired = True
        self._send("time_pos", seconds)

    def _on_player_pause(self, paused: bool) -> None:
        self.paused_changed.emit(paused)

        expected = self._expect_pause
        if expected is not None and expected[0] == paused and time.monotonic() <= expected[1]:
            self._expect_pause = None
            return

        if not self._joined or not self._player_is_ready:
            return
        # Ignore the initial state observed right after loading.
        if time.monotonic() - self._ready_at < 1.0:
            return

        # Change came from the player's own UI — relay it.
        self._desired_paused = paused
        self._send("time_pos", self._player.current_time)
        self._send("pause", paused)

    def _on_player_ended(self) -> None:
        self.status_changed.emit("Playback ended.")
        if self._joined:
            self._send("time_pos", self._player.current_time)
            self._send("pause", True)

    def _on_player_failed(self, message: str) -> None:
        self._player_is_ready = False
        self._update_timers()
        self.status_changed.emit(message)
        self.error.emit(message)

    def _on_player_lost(self, message: str) -> None:
        self._player_is_ready = False
        self._update_timers()
        self.player_lost.emit(message)
        self.status_changed.emit(message)

    # -- websocket events ---------------------------------------------------

    def _on_ws_connected(self) -> None:
        self.status_changed.emit("Connected — authenticating…")

    def _on_ws_message(self, raw: str) -> None:
        decoded = protocol.decode(raw)
        if decoded is None:
            return
        kind, value = decoded

        if kind == "cred_ok":
            if value is True and self._worker is not None:
                self._worker.send("group_name", self._group)
                self._joined = True
                self.phase_changed.emit("connected")
                if self._video_source:
                    self.status_changed.emit(f'Joined group "{self._group}"')
                else:
                    self.status_changed.emit(
                        f'Joined "{self._group}" — choose a video to start playback.'
                    )
                self._update_timers()
            elif value is not True:
                self.error.emit("Server rejected the credentials.")
            return

        if not self._joined:
            return

        if kind == "time_pos" and isinstance(value, (int, float)):
            self._on_remote_time(float(value))
        elif kind == "pause" and isinstance(value, bool):
            self._on_remote_pause(value)

    def _on_ws_failed(self, message: str) -> None:
        self._joined = False
        self._worker = None
        self._update_timers()
        self.phase_changed.emit("disconnected")
        self.status_changed.emit(message)
        self.error.emit(message)

    def _on_ws_closed(self, message: str) -> None:
        self._joined = False
        self._worker = None
        self._update_timers()
        self.phase_changed.emit("disconnected")
        self.status_changed.emit(message)

    # -- remote state -------------------------------------------------------

    def _on_remote_time(self, remote: float) -> None:
        self._desired_time = remote
        self._have_desired = True
        self._update_timers()

        if not self._player_is_ready or self._dragging:
            return
        drift = abs(self._player.current_time - remote)
        # While paused nothing moves, so align tightly (this covers joins and
        # seeks made while paused); while playing tolerate transit and polling
        # jitter so corrections don't turn into seek/stutter loops.
        threshold = 0.1 if self._player.paused else self._settings.value("sync/drift_threshold")
        if drift > threshold:
            self._player.seek(remote)

    def _on_remote_pause(self, paused: bool) -> None:
        self._desired_paused = paused
        self._have_desired = True
        self._update_timers()

        if not self._player_is_ready:
            return
        if paused and not self._player.paused:
            # Pausing is a sync point: the sender's pause position is
            # authoritative, so land exactly on it instead of waiting for
            # the drift threshold to notice.
            self._expect_pause = (paused, time.monotonic() + 2.0)
            self._player.set_paused(True)
            if self._have_desired and not self._dragging:
                self._player.seek(self._desired_time)
        elif self._player.paused != paused:
            self._expect_pause = (paused, time.monotonic() + 2.0)
            self._player.set_paused(paused)
        self.paused_changed.emit(paused)

    # -- periodic updates ---------------------------------------------------

    def _ping_tick(self) -> None:
        # Periodic position report. The server stores it and pushes it to every
        # other member, so peers correct drift and changes made inside the
        # player UI propagate even if the jump detector missed them.
        if self._player_is_ready:
            self._send("time_pos", self._player.current_time)

    def _update_timers(self) -> None:
        active = self._joined and self._player_is_ready and self._have_desired
        if active and not self._ping.isActive():
            self._ping.start()
        elif not active:
            self._ping.stop()

    def _send(self, kind: str, value) -> None:
        if self._worker is not None and self._joined:
            self._worker.send(kind, value)

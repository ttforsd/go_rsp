"""PySide6 main window."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import protocol
from .settings import Settings
from .sync import SyncEngine

STATUS_COLORS = {
    "connecting": "#D19A00",
    "connected": "#2E9E4F",
    "disconnected": "#8A8A8E",
}


class MainWindow(QMainWindow):
    def __init__(self, engine: SyncEngine, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._settings = settings
        self._phase = "disconnected"
        self._player_ready = False
        self._current = 0.0
        self._duration: float | None = None

        self.setWindowTitle("go_rsp — Watch Together")
        self.setMinimumWidth(480)
        self.resize(520, 440)
        self._build_ui()
        self._load_settings()
        self._wire()
        self._on_phase("disconnected")
        self._set_transport_enabled(False)
        self._update_hint()

    # -- construction -------------------------------------------------------

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QGroupBox { font-weight: 600; border: 1px solid rgba(127,127,127,0.35);
                        border-radius: 8px; margin-top: 10px; padding: 12px 10px 10px 10px; }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
            QLineEdit { padding: 5px 7px; border-radius: 5px;
                        border: 1px solid rgba(127,127,127,0.45); }
            QLineEdit:focus { border: 1px solid #3B82F6; }
            QPushButton { padding: 5px 12px; border-radius: 6px; }
            QPushButton:disabled { color: rgba(127,127,127,0.7); }
            QPushButton#connect {
                background: #2563EB; color: white; border: none;
                font-weight: 600; font-size: 14px; padding: 9px 16px;
            }
            QPushButton#connect:hover { background: #1D4ED8; }
            QPushButton#connect:pressed { background: #1E40AF; }
            QPushButton#connect:disabled { background: rgba(127,127,127,0.3); color: rgba(255,255,255,0.8); }
            """
        )

        central = QWidget(self)
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(18, 16, 18, 18)
        outer.setSpacing(12)

        # Connection
        connection = QGroupBox("Connection")
        form = QFormLayout(connection)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)

        self.server_edit = QLineEdit()
        self.server_edit.setPlaceholderText("ws://host:8080/server")
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("username")
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.Password)
        self.pass_edit.setPlaceholderText("password")
        self.pass_toggle = QToolButton()
        self.pass_toggle.setText("Show")
        self.pass_toggle.setCheckable(True)
        self.pass_toggle.setToolTip("Show password")
        password_row = QHBoxLayout()
        password_row.setContentsMargins(0, 0, 0, 0)
        password_row.setSpacing(4)
        password_row.addWidget(self.pass_edit, 1)
        password_row.addWidget(self.pass_toggle)
        password_widget = QWidget()
        password_widget.setLayout(password_row)

        self.group_edit = QLineEdit()
        self.group_edit.setPlaceholderText("group name")

        self.connect_btn = QPushButton("Connect to server")
        self.connect_btn.setObjectName("connect")
        self.connect_btn.setMinimumHeight(38)
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("font-size: 13px;")
        self.status_label = QLabel("Disconnected")
        self.status_label.setWordWrap(True)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(6)
        status_row.addWidget(self.status_dot)
        status_row.addWidget(self.status_label, 1)
        status_widget = QWidget()
        status_widget.setLayout(status_row)

        form.addRow("Server", self.server_edit)
        form.addRow("User", self.user_edit)
        form.addRow("Password", password_widget)
        form.addRow("Group", self.group_edit)
        form.addRow(self.connect_btn)
        form.addRow(status_widget)
        outer.addWidget(connection)

        # Video
        video_group = QGroupBox("Video")
        video_row = QHBoxLayout(video_group)
        video_row.setSpacing(8)
        self.video_edit = QLineEdit()
        self.video_edit.setPlaceholderText("local file path or http(s) URL")
        self.browse_btn = QPushButton("Browse…")
        video_row.addWidget(self.video_edit, 1)
        video_row.addWidget(self.browse_btn)
        outer.addWidget(video_group)

        # Playback
        playback = QGroupBox("Playback")
        playback_layout = QVBoxLayout(playback)
        playback_layout.setSpacing(10)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.play_btn = QPushButton("▶")
        self.play_btn.setFixedSize(64, 36)
        play_font = self.play_btn.font()
        play_font.setPointSize(16)
        self.play_btn.setFont(play_font)
        self.back_btn = QPushButton("−10s")
        self.fwd_btn = QPushButton("+10s")
        self.backend_label = QLabel("")
        self.backend_label.setStyleSheet("color: rgba(127,127,127,0.9);")
        controls.addWidget(self.play_btn)
        controls.addWidget(self.back_btn)
        controls.addWidget(self.fwd_btn)
        controls.addStretch(1)
        controls.addWidget(self.backend_label)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setSingleStep(1000)
        self.slider.setPageStep(10000)

        self.time_label = QLabel("00:00 / --:--")
        time_font = self.time_label.font()
        time_font.setFamily("Menlo")
        self.time_label.setFont(time_font)

        self.hint_label = QLabel("")
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: rgba(127,127,127,0.95);")

        playback_layout.addLayout(controls)
        playback_layout.addWidget(self.slider)
        playback_layout.addWidget(self.time_label)
        playback_layout.addWidget(self.hint_label)
        outer.addWidget(playback)

        # Space toggles play when focus is inside the playback area.
        playback.setFocusPolicy(Qt.StrongFocus)
        self._space = QShortcut(QKeySequence(Qt.Key_Space), playback)
        self._space.setContext(Qt.WidgetWithChildrenShortcut)
        self._space.activated.connect(self._engine.toggle_play)

    def _wire(self) -> None:
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        self.pass_toggle.toggled.connect(self._on_reveal_password)
        self.browse_btn.clicked.connect(self._on_browse)
        self.play_btn.clicked.connect(self._engine.toggle_play)
        self.back_btn.clicked.connect(lambda: self._engine.skip(-10))
        self.fwd_btn.clicked.connect(lambda: self._engine.skip(10))
        self.slider.sliderPressed.connect(self._engine.begin_slider)
        self.slider.sliderReleased.connect(self._on_slider_released)
        self.slider.sliderMoved.connect(lambda _value: self._update_time_label())
        self.video_edit.editingFinished.connect(self._on_video_committed)
        self.video_edit.textChanged.connect(self._update_hint)

        engine = self._engine
        engine.status_changed.connect(self._on_status)
        engine.phase_changed.connect(self._on_phase)
        engine.player_ready.connect(self._on_player_ready)
        engine.player_lost.connect(self._on_player_lost)
        engine.time_changed.connect(self._on_time)
        engine.duration_changed.connect(self._on_duration)
        engine.paused_changed.connect(self._on_paused)
        engine.error.connect(self._on_error)

        for edit in (self.server_edit, self.user_edit, self.pass_edit, self.group_edit, self.video_edit):
            edit.textChanged.connect(self._save_settings)

    # -- settings persistence ----------------------------------------------

    def _load_settings(self) -> None:
        edits = (self.server_edit, self.user_edit, self.pass_edit, self.group_edit, self.video_edit)
        for edit in edits:
            edit.blockSignals(True)
        self.server_edit.setText(self._settings.value("connection/server"))
        self.user_edit.setText(self._settings.value("connection/user"))
        self.pass_edit.setText(self._settings.value("connection/pass"))
        self.group_edit.setText(self._settings.value("connection/group"))
        self.video_edit.setText(self._settings.value("video/url"))
        for edit in edits:
            edit.blockSignals(False)

        geometry = self._settings.geometry()
        if geometry is not None:
            self.restoreGeometry(geometry)

    def _save_settings(self) -> None:
        self._settings.set("connection/server", self.server_edit.text())
        self._settings.set("connection/user", self.user_edit.text())
        self._settings.set("connection/pass", self.pass_edit.text())
        self._settings.set("connection/group", self.group_edit.text())
        self._settings.set("video/url", self.video_edit.text())
        self._settings.sync()

    # -- actions ------------------------------------------------------------

    def _on_connect_clicked(self) -> None:
        if self._phase in ("connecting", "connected"):
            self._engine.stop_session()
            return
        self._engine.start_session(
            self.server_edit.text(),
            self.user_edit.text(),
            self.pass_edit.text(),
            self.group_edit.text(),
            self.video_edit.text(),
        )

    def _on_reveal_password(self, revealed: bool) -> None:
        self.pass_edit.setEchoMode(QLineEdit.Normal if revealed else QLineEdit.Password)
        self.pass_toggle.setText("Hide" if revealed else "Show")

    def _on_browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a video",
            "",
            "Videos (*.mp4 *.mkv *.mov *.m4v *.webm *.avi *.ts *.m3u8);;All files (*)",
        )
        if path:
            self.video_edit.setText(path)
            self._on_video_committed()

    def _on_video_committed(self) -> None:
        # Start (or switch) playback without needing to reconnect.
        if self._phase == "connected":
            self._engine.set_video(self.video_edit.text())

    def _on_slider_released(self) -> None:
        self._engine.end_slider(self.slider.value() / 1000.0)
        self._update_time_label()

    # -- engine signals -----------------------------------------------------

    def _on_phase(self, phase: str) -> None:
        self._phase = phase
        busy = phase in ("connecting", "connected")
        self.connect_btn.setText("Disconnect" if busy else "Connect to server")
        for widget in (
            self.server_edit,
            self.user_edit,
            self.pass_edit,
            self.pass_toggle,
            self.group_edit,
        ):
            widget.setEnabled(not busy)
        # The video can be chosen/changed while connected; committing it starts playback.
        self.video_edit.setEnabled(True)
        self.browse_btn.setEnabled(True)
        self.status_dot.setStyleSheet(
            f"color: {STATUS_COLORS.get(phase, STATUS_COLORS['disconnected'])}; font-size: 13px;"
        )
        self._update_hint()

    def _on_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _on_player_ready(self, backend: str) -> None:
        self._player_ready = True
        self.backend_label.setText(backend)
        self._set_transport_enabled(True)
        self.slider.setEnabled(self._duration is not None and self._duration > 0)
        self._update_hint()

    def _on_player_lost(self, _message: str) -> None:
        self._player_ready = False
        self._duration = None
        self.backend_label.setText("")
        self._set_transport_enabled(False)
        self.slider.setRange(0, 0)
        self.slider.setEnabled(False)
        self._update_hint()

    def _update_hint(self) -> None:
        if self._phase == "disconnected":
            text = "Fill in the server, user and password, then click Connect."
        elif self._phase == "connecting":
            text = "Connecting to the server…"
        elif self._player_ready:
            text = ""
        elif self.video_edit.text().strip():
            text = "Starting the player…"
        else:
            text = "Choose a video file or URL, then playback will begin."
        self.hint_label.setText(text)

    def _on_time(self, seconds: float) -> None:
        self._current = seconds
        if not self.slider.isSliderDown():
            self.slider.blockSignals(True)
            self.slider.setValue(int(seconds * 1000))
            self.slider.blockSignals(False)
        self._update_time_label()

    def _on_duration(self, seconds: float) -> None:
        self._duration = seconds
        self.slider.setRange(0, int(seconds * 1000))
        self.slider.setEnabled(self._player_ready and seconds > 0)
        self._update_time_label()

    def _on_paused(self, paused: bool) -> None:
        self.play_btn.setText("▶" if paused else "⏸")
        self.play_btn.setToolTip("Play" if paused else "Pause")

    def _on_error(self, message: str) -> None:
        self.status_label.setText(message)
        if self.isVisible():
            QMessageBox.warning(self, "go_rsp", message)

    def _set_transport_enabled(self, enabled: bool) -> None:
        for widget in (self.play_btn, self.back_btn, self.fwd_btn):
            widget.setEnabled(enabled)
        if not enabled:
            self.slider.setEnabled(False)

    def _update_time_label(self) -> None:
        if self.slider.isSliderDown():
            current = self.slider.value() / 1000.0
        else:
            current = self._current
        self.time_label.setText(
            f"{protocol.format_time(current)} / {protocol.format_time(self._duration)}"
        )

    # -- lifecycle ----------------------------------------------------------

    def closeEvent(self, event) -> None:
        self._settings.set_geometry(self.saveGeometry())
        self._settings.sync()
        self._engine.shutdown()
        super().closeEvent(event)

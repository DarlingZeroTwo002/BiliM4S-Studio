from typing import Optional

from PySide6.QtCore import QEvent, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QCursor, QKeyEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.utils import format_duration, format_time_ms

_PLAYER_QSS = """
QDialog#PlayerDialog {
    background-color: #0F172A;
    color: #F8FAFC;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
}

QFrame#ControlBar {
    background-color: rgba(30, 41, 59, 0.88);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 12px;
}

QPushButton#PlayPauseBtn {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FB7299, stop:1 #38BDF8);
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 700;
    min-width: 68px;
}

QPushButton#PlayPauseBtn:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FF85A8, stop:1 #56CCF2);
}

QPushButton#IconBtn {
    background-color: rgba(15, 23, 42, 0.65);
    color: #E2E8F0;
    border: 1px solid rgba(148, 163, 184, 0.2);
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
}

QPushButton#IconBtn:hover, QPushButton#FullscreenBtn:hover {
    border-color: #38BDF8;
    color: #FFFFFF;
}

QPushButton#FullscreenBtn {
    background-color: rgba(15, 23, 42, 0.65);
    color: #E2E8F0;
    border: 1px solid rgba(148, 163, 184, 0.2);
    border-radius: 8px;
    padding: 6px 14px;
    min-width: 96px;
    font-size: 12px;
}

QLabel#TimeLabel {
    color: #CBD5E1;
    font-size: 12px;
}

QLabel#RangeLabel {
    color: #38BDF8;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#ApplyRangeBtn {
    background-color: rgba(56, 189, 248, 0.18);
    color: #38BDF8;
    border: 1px solid rgba(56, 189, 248, 0.45);
    border-radius: 8px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#ApplyRangeBtn:hover {
    background-color: rgba(56, 189, 248, 0.32);
    color: #FFFFFF;
}

QPushButton#ApplyRangeBtn:disabled {
    background-color: rgba(30, 41, 59, 0.5);
    color: #64748B;
    border-color: rgba(148, 163, 184, 0.15);
}

QSlider::groove:horizontal {
    height: 6px;
    background: rgba(15, 23, 42, 0.9);
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FB7299, stop:1 #38BDF8);
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background: #F8FAFC;
    border: 2px solid #FB7299;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

QSlider::handle:horizontal:hover {
    background: #FB7299;
    border-color: #FFFFFF;
}

QComboBox#SpeedCombo {
    background-color: rgba(15, 23, 42, 0.75);
    color: #E2E8F0;
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 8px;
    padding: 4px 10px;
    font-size: 12px;
    min-width: 64px;
}

QComboBox#SpeedCombo:hover {
    border-color: #38BDF8;
}

QComboBox#SpeedCombo::drop-down {
    border: none;
    width: 18px;
}

QComboBox#SpeedCombo QAbstractItemView {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid rgba(148, 163, 184, 0.25);
    selection-background-color: #FB7299;
}
"""


class PlayerDialog(QDialog):
    """Built-in dark glassmorphic video player popup powered by QMediaPlayer."""

    range_selected = Signal(str, float, float)  # task_id, start_sec, end_sec

    def __init__(
        self,
        title: str,
        media_path: str,
        parent: Optional[QWidget] = None,
        task_id: str = "",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("PlayerDialog")
        self.setWindowTitle(f"预览播放 - {title}")
        self.resize(960, 620)
        self.setMinimumSize(640, 440)
        self.setAttribute(Qt.WA_DeleteOnClose, True)

        self._task_id = task_id
        self._media_path = media_path
        self._duration_ms = 0
        self._is_seeking = False
        self._error_shown = False
        self._closing = False
        self._mark_in_sec: Optional[float] = None
        self._mark_out_sec: Optional[float] = None

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(2500)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.8)

        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)

        self._init_ui()
        self.setStyleSheet(_PLAYER_QSS)

        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover, True)
        self.installEventFilter(self)

        self.player.setVideoOutput(self.video_widget)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_state_changed)
        self.player.errorOccurred.connect(self._on_media_error)

        self.player.setSource(QUrl.fromLocalFile(media_path))
        self.player.play()
        self._on_state_changed(self.player.playbackState())

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        self.video_widget = QVideoWidget(self)
        self.video_widget.setStyleSheet("background-color: #020617; border-radius: 10px;")
        self.video_widget.setMouseTracking(True)
        self.video_widget.setAttribute(Qt.WA_Hover, True)
        self.video_widget.installEventFilter(self)
        root.addWidget(self.video_widget, stretch=1)

        self.control_bar = QFrame(self)
        self.control_bar.setObjectName("ControlBar")
        self.control_bar.setMouseTracking(True)
        self.control_bar.installEventFilter(self)
        bar_layout = QVBoxLayout(self.control_bar)
        bar_layout.setContentsMargins(14, 10, 14, 10)
        bar_layout.setSpacing(8)

        # Progress slider row
        progress_row = QHBoxLayout()
        progress_row.setSpacing(10)

        self.seek_slider = QSlider(Qt.Horizontal, self)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.setCursor(Qt.PointingHandCursor)
        self.seek_slider.sliderPressed.connect(self._on_seek_start)
        self.seek_slider.sliderMoved.connect(self._on_seek_moved)
        self.seek_slider.sliderReleased.connect(self._on_seek_end)

        self.time_label = QLabel("00:00 / 00:00", self)
        self.time_label.setObjectName("TimeLabel")
        self.time_label.setMinimumWidth(105)
        self.time_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        progress_row.addWidget(self.seek_slider, stretch=1)
        progress_row.addWidget(self.time_label)

        self.mark_in_btn = QPushButton("[ 设起点 (I)", self)
        self.mark_in_btn.setObjectName("IconBtn")
        self.mark_in_btn.setCursor(Qt.PointingHandCursor)
        self.mark_in_btn.setToolTip("将当前播放位置设为片段起点（快捷键 I）")
        self.mark_in_btn.clicked.connect(self._mark_in)
        progress_row.addWidget(self.mark_in_btn)

        self.mark_out_btn = QPushButton("] 设终点 (O)", self)
        self.mark_out_btn.setObjectName("IconBtn")
        self.mark_out_btn.setCursor(Qt.PointingHandCursor)
        self.mark_out_btn.setToolTip("将当前播放位置设为片段终点（快捷键 O）")
        self.mark_out_btn.clicked.connect(self._mark_out)
        progress_row.addWidget(self.mark_out_btn)

        bar_layout.addLayout(progress_row)

        # Selection status + apply row
        range_row = QHBoxLayout()
        range_row.setSpacing(10)
        self.range_label = QLabel("选区: 未设定（按 I 设起点，O 设终点）", self)
        self.range_label.setObjectName("RangeLabel")
        range_row.addWidget(self.range_label, stretch=1)

        self.apply_range_btn = QPushButton("回填至提取面板", self)
        self.apply_range_btn.setObjectName("ApplyRangeBtn")
        self.apply_range_btn.setCursor(Qt.PointingHandCursor)
        self.apply_range_btn.setEnabled(False)
        self.apply_range_btn.clicked.connect(self._apply_range_to_panel)
        range_row.addWidget(self.apply_range_btn)
        bar_layout.addLayout(range_row)

        # Buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.play_btn = QPushButton("⏸ 暂停", self)
        self.play_btn.setObjectName("PlayPauseBtn")
        self.play_btn.setCursor(Qt.PointingHandCursor)
        self.play_btn.clicked.connect(self._toggle_play_pause)
        btn_row.addWidget(self.play_btn)

        btn_row.addStretch()

        self.mute_btn = QPushButton("🔊", self)
        self.mute_btn.setObjectName("IconBtn")
        self.mute_btn.setCursor(Qt.PointingHandCursor)
        self.mute_btn.setToolTip("静音 / 取消静音")
        self.mute_btn.clicked.connect(self._toggle_mute)
        btn_row.addWidget(self.mute_btn)

        self.volume_slider = QSlider(Qt.Horizontal, self)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(96)
        self.volume_slider.setCursor(Qt.PointingHandCursor)
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        btn_row.addWidget(self.volume_slider)

        self.speed_combo = QComboBox(self)
        self.speed_combo.setObjectName("SpeedCombo")
        self.speed_combo.setCursor(Qt.PointingHandCursor)
        for rate in ("1.0x", "1.25x", "1.5x", "2.0x"):
            self.speed_combo.addItem(rate)
        self.speed_combo.currentTextChanged.connect(self._on_speed_changed)
        btn_row.addWidget(self.speed_combo)

        self.fullscreen_btn = QPushButton("⛶ 全屏", self)
        self.fullscreen_btn.setObjectName("FullscreenBtn")
        self.fullscreen_btn.setCursor(Qt.PointingHandCursor)
        self.fullscreen_btn.clicked.connect(self._toggle_fullscreen)
        btn_row.addWidget(self.fullscreen_btn)

        bar_layout.addLayout(btn_row)
        root.addWidget(self.control_bar)

    def _toggle_play_pause(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.play_btn.setText("⏸ 暂停")
        else:
            self.play_btn.setText("▶ 播放")
        self._show_controls_and_reset_timer()

    def _on_media_error(self, error, error_string: str = "") -> None:
        if error == QMediaPlayer.Error.NoError or self._error_shown or self._closing:
            return
        self._error_shown = True
        self._show_controls_and_reset_timer()
        QMessageBox.warning(
            self,
            "播放失败",
            f"无法播放该文件：{error_string or '未知错误'}",
        )

    def _on_duration_changed(self, duration_ms: int) -> None:
        self._duration_ms = max(0, duration_ms)
        self.seek_slider.setRange(0, self._duration_ms)
        self._update_time_label(self.player.position(), self._duration_ms)

    def _on_position_changed(self, position_ms: int) -> None:
        if not self._is_seeking:
            self.seek_slider.setValue(position_ms)
            self._update_time_label(position_ms, self._duration_ms)

    def _on_seek_start(self) -> None:
        self._is_seeking = True

    def _on_seek_moved(self, position_ms: int) -> None:
        self._update_time_label(position_ms, self._duration_ms)

    def _on_seek_end(self) -> None:
        self.player.setPosition(self.seek_slider.value())
        self._is_seeking = False

    def _update_time_label(self, pos_ms: int, dur_ms: int) -> None:
        cur = format_duration(pos_ms / 1000.0)
        total = format_duration(dur_ms / 1000.0)
        self.time_label.setText(f"{cur} / {total}")

    def _toggle_mute(self) -> None:
        muted = not self.audio_output.isMuted()
        self.audio_output.setMuted(muted)
        self.mute_btn.setText("🔇" if muted else "🔊")

    def _on_volume_changed(self, value: int) -> None:
        self.audio_output.setVolume(value / 100.0)
        if value > 0 and self.audio_output.isMuted():
            self.audio_output.setMuted(False)
            self.mute_btn.setText("🔊")
        elif value == 0:
            self.mute_btn.setText("🔇")

    def _on_speed_changed(self, text: str) -> None:
        try:
            rate = float(text.rstrip("x"))
            self.player.setPlaybackRate(rate)
        except ValueError:
            pass

    def _on_idle_timeout(self) -> None:
        # Keep controls visible while the pointer is over any child control
        # (buttons, sliders, combo box), which the idle timer does not observe.
        if self._mouse_over_controls():
            self._idle_timer.start()
            return
        if (
            self.isFullScreen()
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        ):
            self.control_bar.hide()
            self.setCursor(Qt.BlankCursor)
            self.video_widget.setCursor(Qt.BlankCursor)

    def _mouse_over_controls(self) -> bool:
        widget = QApplication.widgetAt(QCursor.pos())
        while widget is not None:
            if widget is self.control_bar:
                return True
            widget = widget.parentWidget()
        return False

    def _show_controls_and_reset_timer(self) -> None:
        self.control_bar.show()
        self.unsetCursor()
        self.video_widget.unsetCursor()
        if (
            self.isFullScreen()
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        ):
            self._idle_timer.start()
        else:
            self._idle_timer.stop()

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.fullscreen_btn.setText("⛶ 全屏")
        else:
            self.showFullScreen()
            self.fullscreen_btn.setText("🗗 退出全屏")
        self._show_controls_and_reset_timer()

    def eventFilter(self, watched, event: QEvent) -> bool:
        if event.type() in (QEvent.MouseMove, QEvent.HoverMove):
            self._show_controls_and_reset_timer()
        if watched is self.video_widget and event.type() == QEvent.MouseButtonDblClick:
            self._toggle_fullscreen()
            return True
        return super().eventFilter(watched, event)

    def _mark_in(self) -> None:
        self._mark_in_sec = max(0.0, self.player.position() / 1000.0)
        self._refresh_range_display()

    def _mark_out(self) -> None:
        pos_sec = max(0.0, self.player.position() / 1000.0)
        if self._duration_ms > 0:
            pos_sec = min(pos_sec, self._duration_ms / 1000.0)
        self._mark_out_sec = pos_sec
        self._refresh_range_display()

    def _refresh_range_display(self) -> None:
        in_str = format_time_ms(self._mark_in_sec) if self._mark_in_sec is not None else "--:--:--.---"
        out_str = format_time_ms(self._mark_out_sec) if self._mark_out_sec is not None else "--:--:--.---"
        valid = (
            self._mark_in_sec is not None
            and self._mark_out_sec is not None
            and self._mark_out_sec > self._mark_in_sec
        )
        if self._mark_in_sec is not None and self._mark_out_sec is not None and not valid:
            self.range_label.setText(f"选区: {in_str} ~ {out_str}（终点需大于起点）")
        else:
            self.range_label.setText(f"选区: {in_str} ~ {out_str}")
        self.apply_range_btn.setEnabled(valid)

    def _apply_range_to_panel(self) -> None:
        if (
            self._mark_in_sec is not None
            and self._mark_out_sec is not None
            and self._mark_out_sec > self._mark_in_sec
        ):
            self.range_selected.emit(self._task_id, self._mark_in_sec, self._mark_out_sec)
            self.apply_range_btn.setText("已回填 ✓")
            QTimer.singleShot(1200, lambda: self.apply_range_btn.setText("回填至提取面板") if not self._closing else None)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Space:
            self._toggle_play_pause()
            return
        if event.key() == Qt.Key_I:
            self._mark_in()
            return
        if event.key() == Qt.Key_O:
            self._mark_out()
            return
        if event.key() == Qt.Key_Escape and self.isFullScreen():
            self._toggle_fullscreen()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Stop playback and clear source so Windows releases the media file handle immediately."""
        self._closing = True
        self._idle_timer.stop()
        self.unsetCursor()
        self.player.stop()
        self.player.setVideoOutput(None)
        self.player.setSource(QUrl())
        event.accept()

import os
from typing import List, Optional

from PySide6.QtCore import QByteArray, QRectF, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.parser import MergeTask, TaskStatus
from core.utils import format_duration, format_size

_PLACEHOLDER_SVG = b"""
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 112 68">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#1E293B"/>
      <stop offset="100%" stop-color="#0F172A"/>
    </linearGradient>
    <linearGradient id="acc" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#FB7299"/>
      <stop offset="100%" stop-color="#38BDF8"/>
    </linearGradient>
  </defs>
  <rect width="112" height="68" rx="8" fill="url(#bg)"/>
  <rect x="34" y="16" width="44" height="36" rx="8" fill="none" stroke="url(#acc)" stroke-width="2" opacity="0.85"/>
  <polygon points="51,26 51,42 65,34" fill="url(#acc)" opacity="0.9"/>
</svg>
"""


def _render_rounded_pixmap(image_path: Optional[str], width: int = 112, height: int = 68, radius: int = 8) -> QPixmap:
    target = QPixmap(width, height)
    target.fill(Qt.transparent)

    src_pix = QPixmap()
    if image_path and os.path.isfile(image_path):
        src_pix.load(image_path)

    painter = QPainter(target)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

    clip_path = QPainterPath()
    clip_path.addRoundedRect(QRectF(0, 0, width, height), radius, radius)
    painter.setClipPath(clip_path)

    if not src_pix.isNull():
        scaled = src_pix.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        x = (width - scaled.width()) // 2
        y = (height - scaled.height()) // 2
        painter.drawPixmap(x, y, scaled)
    else:
        svg_renderer = QSvgRenderer(QByteArray(_PLACEHOLDER_SVG))
        svg_renderer.render(painter, QRectF(0, 0, width, height))

    painter.end()
    return target


class DropZoneWidget(QFrame):
    """Top rounded dashed drag-and-drop area that also opens file picker on click."""

    files_dropped = Signal(list)
    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("DropZone")
        self.setProperty("dragActive", False)
        self.setMinimumHeight(132)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(6)

        self.icon_label = QLabel("✦")
        self.icon_label.setAlignment(Qt.AlignCenter)
        self.icon_label.setObjectName("DropZoneIcon")

        self.title_label = QLabel("将 B站缓存 .m4s 文件或缓存目录拖放到此处")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setObjectName("DropZoneTitle")

        self.sub_label = QLabel("支持批量拖入多个 .m4s 文件、子目录或总缓存文件夹 · 点击此处选择文件")
        self.sub_label.setAlignment(Qt.AlignCenter)
        self.sub_label.setObjectName("DropZoneSub")

        layout.addWidget(self.icon_label)
        layout.addWidget(self.title_label)
        layout.addWidget(self.sub_label)

    def set_drag_active(self, active: bool) -> None:
        self.setProperty("dragActive", active)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_busy_text(self, busy: bool) -> None:
        if busy:
            self.title_label.setText("正在扫描并探测音视频流信息，请稍候...")
        else:
            self.title_label.setText("将 B站缓存 .m4s 文件或缓存目录拖放到此处")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.set_drag_active(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.set_drag_active(False)
        if not event.mimeData().hasUrls():
            event.ignore()
            return
        paths: List[str] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local:
                paths.append(local)
        if paths:
            event.acceptProposedAction()
            self.files_dropped.emit(paths)
        else:
            event.ignore()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class TaskCardWidget(QFrame):
    """Horizontal translucent card representing one Bilibili cache merge task."""

    play_requested = Signal(str)
    cancel_requested = Signal(str)
    remove_requested = Signal(str)
    card_clicked = Signal(str)

    def __init__(self, task: MergeTask, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.task = task
        self._buffering = False
        self.setObjectName("TaskCard")
        self.setFixedHeight(98)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(14)

        # Cover thumbnail
        self.thumb_label = QLabel()
        self.thumb_label.setFixedSize(112, 68)
        self.thumb_label.setPixmap(_render_rounded_pixmap(task.cover_path))
        root.addWidget(self.thumb_label)

        # Middle info + progress
        mid = QVBoxLayout()
        mid.setSpacing(5)
        mid.setContentsMargins(0, 0, 0, 0)

        self.title_label = QLabel(f"{task.title}.mp4")
        self.title_label.setObjectName("CardTitle")
        self.title_label.setToolTip(f"{task.title}.mp4\n目录: {task.directory}")
        mid.addWidget(self.title_label)

        self.meta_label = QLabel(self._build_meta_text())
        self.meta_label.setObjectName("CardMeta")
        mid.addWidget(self.meta_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("CardProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(int(task.progress))
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setFixedHeight(14)
        mid.addWidget(self.progress_bar)

        root.addLayout(mid, stretch=1)

        # Right status badge + play/action buttons
        right = QVBoxLayout()
        right.setSpacing(8)
        right.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.badge_label = QLabel()
        self.badge_label.setObjectName("StatusBadge")
        self.badge_label.setAlignment(Qt.AlignCenter)
        self.badge_label.setMinimumWidth(160)
        right.addWidget(self.badge_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btn_row.setContentsMargins(0, 0, 0, 0)

        self.play_btn = QPushButton("▶ 播放")
        self.play_btn.setObjectName("CardPlayBtn")
        self.play_btn.setCursor(Qt.PointingHandCursor)
        self.play_btn.setFixedWidth(78)
        self.play_btn.clicked.connect(self._on_play_clicked)
        btn_row.addWidget(self.play_btn)

        self.action_btn = QPushButton("移除")
        self.action_btn.setObjectName("CardActionBtn")
        self.action_btn.setCursor(Qt.PointingHandCursor)
        self.action_btn.setFixedWidth(76)
        self.action_btn.clicked.connect(self._on_action_clicked)
        btn_row.addWidget(self.action_btn)

        right.addLayout(btn_row)
        root.addLayout(right)
        self.refresh_state()

    def _build_meta_text(self) -> str:
        if self.task.status in (TaskStatus.WARNING, TaskStatus.FAILED) and not self.task.video_file:
            return self.task.status_message

        parts: List[str] = []
        if self.task.video_codec_info:
            parts.append(f"视频: {self.task.video_codec_info}")
        if self.task.audio_codec_info:
            parts.append(f"音频: {self.task.audio_codec_info}")
        if self.task.duration_sec:
            parts.append(f"时长: {format_duration(self.task.duration_sec)}")
        total_size = 0
        if self.task.video_file:
            total_size += self.task.video_file.size
        if self.task.audio_file:
            total_size += self.task.audio_file.size
        if total_size > 0:
            parts.append(format_size(total_size))
        return "  ·  ".join(parts) if parts else self.task.status_message

    def _can_play(self) -> bool:
        return bool(self.task.video_file and self.task.audio_file)

    def _on_play_clicked(self) -> None:
        if self._can_play() and not self._buffering:
            self.play_requested.emit(self.task.task_id)

    def set_buffering(self, buffering: bool) -> None:
        self._buffering = buffering
        if buffering:
            self.play_btn.setText("缓冲中...")
            self.play_btn.setEnabled(False)
        else:
            self.play_btn.setText("▶ 播放")
            self.play_btn.setEnabled(self._can_play())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.card_clicked.emit(self.task.task_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._can_play():
            self._on_play_clicked()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _on_action_clicked(self) -> None:
        if self.task.status in (TaskStatus.RUNNING, TaskStatus.QUEUED):
            self.cancel_requested.emit(self.task.task_id)
        else:
            self.remove_requested.emit(self.task.task_id)

    def refresh_state(self) -> None:
        status = self.task.status
        self.progress_bar.setValue(int(round(self.task.progress)))
        can_play = self._can_play()
        self.play_btn.setVisible(can_play)
        if not self._buffering:
            self.play_btn.setEnabled(can_play)

        badge_text = self.task.status_message
        if status == TaskStatus.READY:
            badge_text = "待导出"
            self.action_btn.setText("移除")
            self.progress_bar.setVisible(True)
        elif status == TaskStatus.QUEUED:
            badge_text = "排队中"
            self.action_btn.setText("取消")
            self.progress_bar.setVisible(True)
        elif status == TaskStatus.RUNNING:
            badge_text = f"{int(round(self.task.progress))}%"
            self.action_btn.setText("取消")
            self.progress_bar.setVisible(True)
        elif status == TaskStatus.DONE:
            badge_text = "已完成"
            self.action_btn.setText("移除")
            self.progress_bar.setValue(100)
            self.progress_bar.setVisible(True)
        elif status == TaskStatus.WARNING:
            badge_text = "异常拦截"
            self.action_btn.setText("移除")
            self.progress_bar.setVisible(False)
            self.meta_label.setText(self.task.status_message)
        elif status == TaskStatus.FAILED:
            badge_text = "失败"
            self.action_btn.setText("移除")
            self.progress_bar.setVisible(False)
            self.meta_label.setText(self.task.status_message)
        elif status == TaskStatus.CANCELED:
            badge_text = "已取消"
            self.action_btn.setText("移除")
            self.progress_bar.setVisible(True)

        self.badge_label.setText(badge_text)
        self.badge_label.setProperty("status", status.value)
        self.badge_label.style().unpolish(self.badge_label)
        self.badge_label.style().polish(self.badge_label)
        self.badge_label.setToolTip(self.task.status_message)

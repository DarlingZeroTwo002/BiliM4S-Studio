import os
from typing import Dict, List, Optional

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.converter import ConversionManager
from core.parser import (
    MergeTask,
    ScanCanceled,
    ScanContext,
    TaskStatus,
    parse_input_paths,
)
from core.utils import get_default_output_dir
from ui.player_dialog import PlayerDialog
from ui.widgets import DropZoneWidget, TaskCardWidget

_APP_QSS = """
QMainWindow, QWidget#CentralWidget {
    background-color: #0F172A;
    color: #F8FAFC;
    font-family: "Segoe UI", "Microsoft YaHei UI", sans-serif;
}

QLabel#HeaderTitle {
    font-size: 20px;
    font-weight: 700;
    color: #F8FAFC;
}

QLabel#HeaderSubtitle {
    font-size: 12px;
    color: #94A3B8;
}

QFrame#DropZone {
    background-color: rgba(30, 41, 59, 0.72);
    border: 2px dashed rgba(148, 163, 184, 0.35);
    border-radius: 12px;
}

QFrame#DropZone[dragActive="true"] {
    background-color: rgba(251, 114, 153, 0.12);
    border: 2px dashed #FB7299;
}

QFrame#DropZone:hover {
    border-color: rgba(251, 114, 153, 0.7);
    background-color: rgba(30, 41, 59, 0.9);
}

QLabel#DropZoneIcon {
    font-size: 24px;
    color: #FB7299;
}

QLabel#DropZoneTitle {
    font-size: 15px;
    font-weight: 600;
    color: #F1F5F9;
}

QLabel#DropZoneSub {
    font-size: 12px;
    color: #94A3B8;
}

QPushButton#SecondaryBtn {
    background-color: rgba(30, 41, 59, 0.85);
    color: #E2E8F0;
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 10px;
    padding: 8px 16px;
    font-size: 13px;
    font-weight: 500;
}

QPushButton#SecondaryBtn:hover {
    background-color: rgba(51, 65, 85, 0.95);
    border-color: #38BDF8;
    color: #FFFFFF;
}

QPushButton#PrimaryGradientBtn {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FB7299, stop:1 #38BDF8);
    color: #FFFFFF;
    border: none;
    border-radius: 10px;
    padding: 10px 22px;
    font-size: 13px;
    font-weight: 700;
}

QPushButton#PrimaryGradientBtn:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FF85A8, stop:1 #56CCF2);
}

QPushButton#PrimaryGradientBtn:disabled {
    background: rgba(51, 65, 85, 0.7);
    color: #64748B;
}

QScrollArea#TaskScrollArea {
    background-color: transparent;
    border: none;
}

QWidget#TaskScrollContent {
    background-color: transparent;
}

QScrollBar:vertical {
    background: rgba(15, 23, 42, 0.4);
    width: 8px;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background: rgba(148, 163, 184, 0.35);
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: rgba(148, 163, 184, 0.6);
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QFrame#TaskCard {
    background-color: rgba(30, 41, 59, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.15);
    border-radius: 12px;
}

QLabel#CardTitle {
    font-size: 14px;
    font-weight: 600;
    color: #F8FAFC;
}

QLabel#CardMeta {
    font-size: 12px;
    color: #94A3B8;
}

QProgressBar#CardProgress {
    background-color: rgba(15, 23, 42, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.12);
    border-radius: 7px;
    text-align: center;
    font-size: 10px;
    color: #F8FAFC;
}

QProgressBar#CardProgress::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FB7299, stop:1 #38BDF8);
    border-radius: 6px;
}

QLabel#StatusBadge {
    border-radius: 8px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}

QLabel#StatusBadge[status="ready"] {
    background-color: rgba(56, 189, 248, 0.15);
    color: #38BDF8;
    border: 1px solid rgba(56, 189, 248, 0.35);
}

QLabel#StatusBadge[status="queued"] {
    background-color: rgba(148, 163, 184, 0.18);
    color: #CBD5E1;
    border: 1px solid rgba(148, 163, 184, 0.3);
}

QLabel#StatusBadge[status="running"] {
    background-color: rgba(251, 114, 153, 0.18);
    color: #FB7299;
    border: 1px solid rgba(251, 114, 153, 0.4);
}

QLabel#StatusBadge[status="done"] {
    background-color: rgba(34, 197, 94, 0.18);
    color: #4ADE80;
    border: 1px solid rgba(34, 197, 94, 0.4);
}

QLabel#StatusBadge[status="warning"] {
    background-color: rgba(245, 158, 11, 0.18);
    color: #FBBF24;
    border: 1px solid rgba(245, 158, 11, 0.4);
}

QLabel#StatusBadge[status="failed"], QLabel#StatusBadge[status="canceled"] {
    background-color: rgba(239, 68, 68, 0.18);
    color: #F87171;
    border: 1px solid rgba(239, 68, 68, 0.4);
}

QPushButton#CardPlayBtn {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FB7299, stop:1 #38BDF8);
    color: #FFFFFF;
    border: none;
    border-radius: 8px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#CardPlayBtn:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #FF85A8, stop:1 #56CCF2);
}

QPushButton#CardPlayBtn:disabled {
    background: rgba(51, 65, 85, 0.75);
    color: #94A3B8;
}

QPushButton#CardActionBtn {
    background-color: rgba(15, 23, 42, 0.65);
    color: #CBD5E1;
    border: 1px solid rgba(148, 163, 184, 0.2);
    border-radius: 8px;
    padding: 4px 10px;
    font-size: 12px;
}

QPushButton#CardActionBtn:hover {
    background-color: rgba(239, 68, 68, 0.22);
    border-color: rgba(239, 68, 68, 0.5);
    color: #FCA5A5;
}

QFrame#BottomBar {
    background-color: rgba(30, 41, 59, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.15);
    border-radius: 12px;
}

QLabel#OutputPathLabel {
    color: #CBD5E1;
    font-size: 12px;
}

QLabel#EmptyStateLabel {
    color: #64748B;
    font-size: 13px;
}
"""


class ScanThread(QThread):
    """Background thread for scanning and probing dropped/selected .m4s inputs."""

    parsed = Signal(list)
    failed = Signal(str)

    def __init__(self, paths: List[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.paths = list(paths)
        self.context = ScanContext()

    def cancel(self) -> None:
        """Request cancellation and terminate any in-flight ffmpeg probe."""
        self.context.cancel()

    def run(self) -> None:
        try:
            tasks = parse_input_paths(self.paths, self.context)
            if not self.context.is_canceled():
                self.parsed.emit(tasks)
        except ScanCanceled:
            pass
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI as a message
            if not self.context.is_canceled():
                self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("BiliM4S Studio — B站缓存视频无损合并器")
        self.resize(940, 680)
        self.setMinimumSize(780, 560)

        self.output_dir = get_default_output_dir()
        self.tasks: Dict[str, MergeTask] = {}
        self.cards: Dict[str, TaskCardWidget] = {}
        self._scan_thread: Optional[ScanThread] = None
        self._active_players: List[PlayerDialog] = []
        self._closing = False

        self.conversion_manager = ConversionManager(self)
        self.conversion_manager.task_started.connect(self._on_task_started)
        self.conversion_manager.task_progress.connect(self._on_task_progress)
        self.conversion_manager.task_finished.connect(self._on_task_finished)
        self.conversion_manager.task_canceled.connect(self._on_task_canceled)
        self.conversion_manager.preview_ready.connect(self._on_preview_ready)

        self._init_ui()
        self.setStyleSheet(_APP_QSS)

    def _init_ui(self) -> None:
        central = QWidget()
        central.setObjectName("CentralWidget")
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(22, 18, 22, 18)
        main_layout.setSpacing(14)

        # Header
        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("BiliM4S Studio")
        title_lbl.setObjectName("HeaderTitle")
        sub_lbl = QLabel("B站缓存视频无损合并器 · 零重编码极速混流 · 自动去混淆与安全命名")
        sub_lbl.setObjectName("HeaderSubtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        header_row.addLayout(title_col)
        header_row.addStretch()

        self.stats_label = QLabel("共 0 个任务")
        self.stats_label.setObjectName("HeaderSubtitle")
        header_row.addWidget(self.stats_label, alignment=Qt.AlignBottom)
        main_layout.addLayout(header_row)

        # Top DropZone
        self.drop_zone = DropZoneWidget()
        self.drop_zone.files_dropped.connect(self._handle_input_paths)
        self.drop_zone.clicked.connect(self._select_files)
        main_layout.addWidget(self.drop_zone)

        # Picker buttons row
        picker_row = QHBoxLayout()
        picker_row.setSpacing(10)
        self.btn_pick_files = QPushButton("选择多个文件")
        self.btn_pick_files.setObjectName("SecondaryBtn")
        self.btn_pick_files.setCursor(Qt.PointingHandCursor)
        self.btn_pick_files.clicked.connect(self._select_files)

        self.btn_pick_folder = QPushButton("选择缓存文件夹")
        self.btn_pick_folder.setObjectName("SecondaryBtn")
        self.btn_pick_folder.setCursor(Qt.PointingHandCursor)
        self.btn_pick_folder.clicked.connect(self._select_folder)

        picker_row.addWidget(self.btn_pick_files)
        picker_row.addWidget(self.btn_pick_folder)
        picker_row.addStretch()
        main_layout.addLayout(picker_row)

        # Middle task list
        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("TaskScrollArea")
        self.scroll_area.setWidgetResizable(True)

        self.scroll_content = QWidget()
        self.scroll_content.setObjectName("TaskScrollContent")
        self.task_list_layout = QVBoxLayout(self.scroll_content)
        self.task_list_layout.setContentsMargins(0, 2, 4, 2)
        self.task_list_layout.setSpacing(10)
        self.task_list_layout.setAlignment(Qt.AlignTop)

        self.empty_label = QLabel("暂无任务，请拖拽或选择 B站缓存的 .m4s 文件 / 文件夹")
        self.empty_label.setObjectName("EmptyStateLabel")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setMinimumHeight(180)
        self.task_list_layout.addWidget(self.empty_label)

        self.scroll_area.setWidget(self.scroll_content)
        main_layout.addWidget(self.scroll_area, stretch=1)

        # Bottom action bar
        bottom_bar = QFrame()
        bottom_bar.setObjectName("BottomBar")
        bottom_layout = QHBoxLayout(bottom_bar)
        bottom_layout.setContentsMargins(14, 10, 14, 10)
        bottom_layout.setSpacing(10)

        self.output_label = QLabel(f"输出目录: {self.output_dir}")
        self.output_label.setObjectName("OutputPathLabel")
        self.output_label.setToolTip(self.output_dir)
        bottom_layout.addWidget(self.output_label, stretch=1)

        self.btn_change_dir = QPushButton("更改目录")
        self.btn_change_dir.setObjectName("SecondaryBtn")
        self.btn_change_dir.setCursor(Qt.PointingHandCursor)
        self.btn_change_dir.clicked.connect(self._change_output_dir)
        bottom_layout.addWidget(self.btn_change_dir)

        self.btn_open_dir = QPushButton("打开输出目录")
        self.btn_open_dir.setObjectName("SecondaryBtn")
        self.btn_open_dir.setCursor(Qt.PointingHandCursor)
        self.btn_open_dir.clicked.connect(self._open_output_dir)
        bottom_layout.addWidget(self.btn_open_dir)

        self.btn_clear = QPushButton("清空列表")
        self.btn_clear.setObjectName("SecondaryBtn")
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.clicked.connect(self._clear_tasks)
        bottom_layout.addWidget(self.btn_clear)

        self.btn_export_all = QPushButton("一键全部无损导出")
        self.btn_export_all.setObjectName("PrimaryGradientBtn")
        self.btn_export_all.setCursor(Qt.PointingHandCursor)
        self.btn_export_all.clicked.connect(self._export_all)
        bottom_layout.addWidget(self.btn_export_all)

        main_layout.addWidget(bottom_bar)
        self._update_stats()

    def _select_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择 B站缓存 .m4s 文件",
            "",
            "M4S 音视频流 (*.m4s);;所有文件 (*.*)",
        )
        if files:
            self._handle_input_paths(files)

    def _select_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 B站缓存文件夹")
        if folder:
            self._handle_input_paths([folder])

    def _change_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择输出目录", self.output_dir)
        if folder:
            self.output_dir = folder
            self.output_label.setText(f"输出目录: {self.output_dir}")
            self.output_label.setToolTip(self.output_dir)

    def _open_output_dir(self) -> None:
        try:
            os.makedirs(self.output_dir, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "无法打开输出目录", f"创建输出目录失败：{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.output_dir))

    def _handle_input_paths(self, paths: List[str]) -> None:
        if self._scan_thread and self._scan_thread.isRunning():
            QMessageBox.information(self, "提示", "正在解析上一批文件，请稍候。")
            return

        self.drop_zone.set_busy_text(True)
        thread = ScanThread(paths, self)
        self._scan_thread = thread
        thread.parsed.connect(self._on_paths_parsed)
        thread.failed.connect(self._on_scan_failed)
        thread.finished.connect(lambda t=thread: self._on_scan_finished(t))
        thread.start()

    def _on_scan_finished(self, thread: ScanThread) -> None:
        if self._scan_thread is thread:
            self._scan_thread = None
            self.drop_zone.set_busy_text(False)
        thread.deleteLater()

    def _on_scan_failed(self, message: str) -> None:
        if self._closing:
            return
        QMessageBox.warning(self, "扫描失败", f"解析输入文件时发生错误：{message}")

    def _on_paths_parsed(self, new_tasks: List[MergeTask]) -> None:
        if self._closing:
            return
        if not new_tasks:
            QMessageBox.information(self, "未检测到有效文件", "所选路径中未找到任何 .m4s 缓存文件。")
            return

        existing_keys = {t.group_key for t in self.tasks.values()}
        added = 0
        for task in new_tasks:
            if task.group_key in existing_keys:
                continue
            existing_keys.add(task.group_key)
            self.tasks[task.task_id] = task
            card = TaskCardWidget(task)
            card.play_requested.connect(self._play_task)
            card.cancel_requested.connect(self._cancel_task)
            card.remove_requested.connect(self._remove_task)
            self.cards[task.task_id] = card
            self.task_list_layout.addWidget(card)
            added += 1

        if added > 0:
            self.empty_label.hide()
        self._update_stats()

    def _play_task(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        card = self.cards.get(task_id)
        if not task or not task.video_file or not task.audio_file:
            return

        cached_path = self.conversion_manager.prepare_preview(task)
        if cached_path:
            self._open_player(task.title, cached_path)
        elif card:
            card.set_buffering(True)

    def _on_preview_ready(self, task_id: str, success: bool, payload: str) -> None:
        if self._closing:
            return
        card = self.cards.get(task_id)
        if card:
            card.set_buffering(False)
        task = self.tasks.get(task_id)
        if not task:
            return
        if success:
            self._open_player(task.title, payload)
        else:
            QMessageBox.warning(self, "预览失败", payload)

    def _open_player(self, title: str, media_path: str) -> None:
        dialog = PlayerDialog(title, media_path, self)
        self._active_players.append(dialog)
        dialog.destroyed.connect(
            lambda _obj=None, d=dialog: self._active_players.remove(d)
            if d in self._active_players else None
        )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _cancel_task(self, task_id: str) -> None:
        self.conversion_manager.cancel_task(task_id)

    def _remove_task(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        if not task or task.status in (TaskStatus.RUNNING, TaskStatus.QUEUED):
            return
        self.conversion_manager.cancel_preview(task)
        self.tasks.pop(task_id, None)
        card = self.cards.pop(task_id, None)
        if card:
            self.task_list_layout.removeWidget(card)
            card.deleteLater()
        if not self.tasks:
            self.empty_label.show()
        self._update_stats()

    def _clear_tasks(self) -> None:
        removable = [
            tid for tid, t in self.tasks.items()
            if t.status not in (TaskStatus.RUNNING, TaskStatus.QUEUED)
        ]
        for tid in removable:
            self._remove_task(tid)

    def _export_all(self) -> None:
        ready_tasks = [
            t for t in self.tasks.values()
            if t.status in (TaskStatus.READY, TaskStatus.CANCELED)
        ]
        if not ready_tasks:
            QMessageBox.information(self, "提示", "当前没有可导出的就绪任务。")
            return

        for task in ready_tasks:
            task.status = TaskStatus.QUEUED
            task.status_message = "排队中"
            task.progress = 0.0
            card = self.cards.get(task.task_id)
            if card:
                card.refresh_state()
            if not self.conversion_manager.start_task(task, self.output_dir):
                # The task is already active (or the app is shutting down).
                task.status = TaskStatus.READY
                task.status_message = "就绪"
                if card:
                    card.refresh_state()

        self._update_stats()

    def _on_task_started(self, task_id: str) -> None:
        if self._closing:
            return
        task = self.tasks.get(task_id)
        if not task:
            return
        task.status = TaskStatus.RUNNING
        task.status_message = "正在混流..."
        card = self.cards.get(task_id)
        if card:
            card.refresh_state()
        self._update_stats()

    def _on_task_progress(self, task_id: str, percent: float, message: str) -> None:
        if self._closing:
            return
        task = self.tasks.get(task_id)
        if not task or task.status != TaskStatus.RUNNING:
            return
        task.progress = percent
        task.status_message = message
        card = self.cards.get(task_id)
        if card:
            card.refresh_state()

    def _on_task_finished(self, task_id: str, success: bool, message: str, output_path: str) -> None:
        if self._closing:
            return
        task = self.tasks.get(task_id)
        if not task:
            return
        task.status = TaskStatus.DONE if success else TaskStatus.FAILED
        task.status_message = message
        task.output_path = output_path or None
        if success:
            task.progress = 100.0
        card = self.cards.get(task_id)
        if card:
            card.refresh_state()
        self._update_stats()

    def _on_task_canceled(self, task_id: str) -> None:
        if self._closing:
            return
        task = self.tasks.get(task_id)
        if not task:
            return
        task.status = TaskStatus.CANCELED
        task.status_message = "已取消"
        card = self.cards.get(task_id)
        if card:
            card.refresh_state()
        self._update_stats()

    def _update_stats(self) -> None:
        total = len(self.tasks)
        ready = sum(1 for t in self.tasks.values() if t.status in (TaskStatus.READY, TaskStatus.CANCELED))
        running = sum(1 for t in self.tasks.values() if t.status in (TaskStatus.RUNNING, TaskStatus.QUEUED))
        done = sum(1 for t in self.tasks.values() if t.status == TaskStatus.DONE)
        self.stats_label.setText(f"共 {total} 个任务 · 就绪 {ready} · 进行中 {running} · 已完成 {done}")
        self.btn_export_all.setEnabled(ready > 0)

    def closeEvent(self, event: QCloseEvent) -> None:
        # Ignore late-arriving scan/preview/task signals once closing begins.
        self._closing = True
        for player in list(self._active_players):
            player.close()
        self._active_players.clear()

        thread = self._scan_thread
        if thread is not None and thread.isRunning():
            # Cancel the scan and wait for it to exit before the window (and its
            # child QThread) is destroyed; otherwise Qt aborts the process with
            # "QThread: Destroyed while thread is still running".
            thread.cancel()
            if not thread.wait(5000):
                self._closing = False
                event.ignore()
                QMessageBox.warning(
                    self,
                    "正在结束扫描",
                    "扫描任务仍在结束中，请稍后再次尝试关闭窗口。",
                )
                return
            self._scan_thread = None
        self.conversion_manager.shutdown()
        event.accept()

import os
from typing import Dict, List, Optional

from PySide6.QtCore import QSettings, QThread, QUrl, Qt, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.converter import (
    AudioExportFormat,
    ClipMode,
    ClipPrecision,
    ClipSpec,
    ConversionManager,
)
from core.parser import (
    MergeTask,
    ScanCanceled,
    ScanContext,
    TaskStatus,
    parse_input_paths,
)
from core.utils import (
    format_time_ms,
    get_default_audio_output_dir,
    get_default_output_dir,
    get_default_video_output_dir,
    parse_time_str,
    validate_time_range,
)
from ui.player_dialog import PlayerDialog
from ui.widgets import DropZoneWidget, TaskCardWidget

_COMPLIANCE_NOTICE = (
    "合规声明：本工具仅处理用户本地合法缓存，仅供个人学习、备份或合法授权/合理使用，"
    "严禁侵权传播或未经授权搬运，版权归原作者所有。"
)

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

QTabWidget#MainTabs::pane {
    border: none;
    background-color: transparent;
}

QTabBar::tab {
    background-color: rgba(30, 41, 59, 0.7);
    color: #94A3B8;
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 9px;
    padding: 7px 18px;
    margin-right: 8px;
    font-size: 13px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(251, 114, 153, 0.25), stop:1 rgba(56, 189, 248, 0.25));
    color: #F8FAFC;
    border-color: #38BDF8;
}

QFrame#ClipSectionCard {
    background-color: rgba(30, 41, 59, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.15);
    border-radius: 12px;
}

QLabel#SectionHeading {
    font-size: 13px;
    font-weight: 600;
    color: #E2E8F0;
}

QLabel#HintLabel {
    font-size: 12px;
    color: #FBBF24;
}

QLabel#ComplianceLabel {
    font-size: 11px;
    color: #64748B;
}

QLineEdit#ClipInput, QComboBox#ClipCombo, QDoubleSpinBox#ClipSpin {
    background-color: rgba(15, 23, 42, 0.82);
    color: #F8FAFC;
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
}

QLineEdit#ClipInput:disabled, QComboBox#ClipCombo:disabled, QDoubleSpinBox#ClipSpin:disabled {
    color: #64748B;
    background-color: rgba(15, 23, 42, 0.4);
    border-color: rgba(148, 163, 184, 0.1);
}

QComboBox#ClipCombo QAbstractItemView {
    background-color: #1E293B;
    color: #F8FAFC;
    border: 1px solid rgba(148, 163, 184, 0.25);
    selection-background-color: #FB7299;
}

QRadioButton, QCheckBox {
    color: #E2E8F0;
    font-size: 12px;
    spacing: 6px;
}

QRadioButton:disabled, QCheckBox:disabled {
    color: #64748B;
}

QPushButton#SecondaryBtn:disabled {
    background-color: rgba(30, 41, 59, 0.4);
    color: #64748B;
    border-color: rgba(148, 163, 184, 0.1);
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
        self.resize(980, 740)
        self.setMinimumSize(820, 620)

        self.settings = QSettings("BiliM4S", "BiliM4SStudio")
        self.output_dir = get_default_output_dir()
        self.video_output_dir = str(
            self.settings.value("clip/video_output_dir", get_default_video_output_dir())
            or get_default_video_output_dir()
        )
        self.audio_output_dir = str(
            self.settings.value("clip/audio_output_dir", get_default_audio_output_dir())
            or get_default_audio_output_dir()
        )

        self.tasks: Dict[str, MergeTask] = {}
        self.cards: Dict[str, TaskCardWidget] = {}
        self._scan_thread: Optional[ScanThread] = None
        self._active_players: List[PlayerDialog] = []
        self._active_clip_job_id: Optional[str] = None
        self._closing = False

        self.conversion_manager = ConversionManager(self)
        self.conversion_manager.task_started.connect(self._on_task_started)
        self.conversion_manager.task_progress.connect(self._on_task_progress)
        self.conversion_manager.task_finished.connect(self._on_task_finished)
        self.conversion_manager.task_canceled.connect(self._on_task_canceled)
        self.conversion_manager.preview_ready.connect(self._on_preview_ready)
        self.conversion_manager.clip_started.connect(self._on_clip_started)
        self.conversion_manager.clip_progress.connect(self._on_clip_progress)
        self.conversion_manager.clip_finished.connect(self._on_clip_finished)
        self.conversion_manager.clip_canceled.connect(self._on_clip_canceled)

        self._init_ui()
        self.setStyleSheet(_APP_QSS)
        self._update_clip_mode_ui()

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

        self.btn_about = QPushButton("关于")
        self.btn_about.setObjectName("SecondaryBtn")
        self.btn_about.setCursor(Qt.PointingHandCursor)
        self.btn_about.clicked.connect(self._show_about_dialog)
        header_row.addWidget(self.btn_about)
        main_layout.addLayout(header_row)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("MainTabs")
        main_layout.addWidget(self.tabs, stretch=1)

        # Tab 1: Batch lossless muxing (original full-MP4 workflow)
        export_tab = QWidget()
        export_layout = QVBoxLayout(export_tab)
        export_layout.setContentsMargins(0, 8, 0, 0)
        export_layout.setSpacing(12)

        # Top DropZone
        self.drop_zone = DropZoneWidget()
        self.drop_zone.files_dropped.connect(self._handle_input_paths)
        self.drop_zone.clicked.connect(self._select_files)
        export_layout.addWidget(self.drop_zone)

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
        export_layout.addLayout(picker_row)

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
        self.empty_label.setMinimumHeight(160)
        self.task_list_layout.addWidget(self.empty_label)

        self.scroll_area.setWidget(self.scroll_content)
        export_layout.addWidget(self.scroll_area, stretch=1)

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

        export_layout.addWidget(bottom_bar)
        self.tabs.addTab(export_tab, "批量任务 & 完整导出")

        # Tab 2: Time-range clip extraction (v1.2.0)
        clip_tab = self._build_clip_tab()
        self.tabs.addTab(clip_tab, "时间区间片段提取")

        self._update_stats()

    def _build_clip_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(12)

        # Target video + time range card
        source_card = QFrame()
        source_card.setObjectName("ClipSectionCard")
        source_layout = QVBoxLayout(source_card)
        source_layout.setContentsMargins(16, 14, 16, 14)
        source_layout.setSpacing(10)

        target_row = QHBoxLayout()
        target_row.setSpacing(10)
        lbl_target = QLabel("目标缓存视频：")
        lbl_target.setObjectName("SectionHeading")
        self.clip_task_combo = QComboBox()
        self.clip_task_combo.setObjectName("ClipCombo")
        self.clip_task_combo.currentIndexChanged.connect(self._on_clip_task_changed)

        self.btn_clip_preview = QPushButton("▶ 播放打点")
        self.btn_clip_preview.setObjectName("SecondaryBtn")
        self.btn_clip_preview.setCursor(Qt.PointingHandCursor)
        self.btn_clip_preview.clicked.connect(self._play_selected_clip_task)

        target_row.addWidget(lbl_target)
        target_row.addWidget(self.clip_task_combo, stretch=1)
        target_row.addWidget(self.btn_clip_preview)
        source_layout.addLayout(target_row)

        time_row = QHBoxLayout()
        time_row.setSpacing(10)
        lbl_start = QLabel("起点 (HH:MM:SS.mmm)：")
        lbl_start.setObjectName("SectionHeading")
        self.clip_start_edit = QLineEdit("00:00:00.000")
        self.clip_start_edit.setObjectName("ClipInput")
        self.clip_start_edit.setFixedWidth(130)

        lbl_end = QLabel("终点 (HH:MM:SS.mmm)：")
        lbl_end.setObjectName("SectionHeading")
        self.clip_end_edit = QLineEdit("00:00:00.000")
        self.clip_end_edit.setObjectName("ClipInput")
        self.clip_end_edit.setFixedWidth(130)

        self.clip_duration_label = QLabel("总时长：--:--:--.---")
        self.clip_duration_label.setObjectName("HeaderSubtitle")

        time_row.addWidget(lbl_start)
        time_row.addWidget(self.clip_start_edit)
        time_row.addWidget(lbl_end)
        time_row.addWidget(self.clip_end_edit)
        time_row.addStretch()
        time_row.addWidget(self.clip_duration_label)
        source_layout.addLayout(time_row)
        layout.addWidget(source_card)

        # Mode & encoding options card
        options_card = QFrame()
        options_card.setObjectName("ClipSectionCard")
        options_layout = QVBoxLayout(options_card)
        options_layout.setContentsMargins(16, 14, 16, 14)
        options_layout.setSpacing(10)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(16)
        lbl_mode = QLabel("提取模式（三选一）：")
        lbl_mode.setObjectName("SectionHeading")
        mode_row.addWidget(lbl_mode)

        self.clip_mode_group = QButtonGroup(self)
        self.radio_video_only = QRadioButton("视频无声（仅纯画面）")
        self.radio_audio_only = QRadioButton("音频无视频（仅纯音频）")
        self.radio_both = QRadioButton("音视频合并（MP4 片段）")
        self.radio_both.setChecked(True)
        for rb in (self.radio_video_only, self.radio_audio_only, self.radio_both):
            self.clip_mode_group.addButton(rb)
            rb.toggled.connect(self._update_clip_mode_ui)
            mode_row.addWidget(rb)
        mode_row.addStretch()
        options_layout.addLayout(mode_row)

        precision_row = QHBoxLayout()
        precision_row.setSpacing(14)
        self.lbl_precision = QLabel("切分精度：")
        self.lbl_precision.setObjectName("SectionHeading")
        precision_row.addWidget(self.lbl_precision)

        self.precision_group = QButtonGroup(self)
        self.radio_lossless = QRadioButton("极速无损（-c copy）")
        self.radio_accurate = QRadioButton("帧精确（重编码 libx264 / aac）")
        self.radio_lossless.setChecked(True)
        for rb in (self.radio_lossless, self.radio_accurate):
            self.precision_group.addButton(rb)
            rb.toggled.connect(self._update_clip_mode_ui)
            precision_row.addWidget(rb)

        self.lbl_audio_fmt = QLabel("音频格式：")
        self.lbl_audio_fmt.setObjectName("SectionHeading")
        self.audio_format_combo = QComboBox()
        self.audio_format_combo.setObjectName("ClipCombo")
        self.audio_format_combo.addItem("原编码无损 copy", AudioExportFormat.COPY)
        self.audio_format_combo.addItem("MP3 (libmp3lame -q:a 2)", AudioExportFormat.MP3)
        self.audio_format_combo.addItem("WAV (pcm_s16le)", AudioExportFormat.WAV)
        self.audio_format_combo.currentIndexChanged.connect(self._update_clip_mode_ui)

        precision_row.addStretch()
        precision_row.addWidget(self.lbl_audio_fmt)
        precision_row.addWidget(self.audio_format_combo)
        options_layout.addLayout(precision_row)

        fade_row = QHBoxLayout()
        fade_row.setSpacing(10)
        self.chk_afade = QCheckBox("启用首尾音频淡入淡出（afade，仅音频重编码时生效）")
        self.chk_afade.setChecked(False)
        self.spin_fade_sec = QDoubleSpinBox()
        self.spin_fade_sec.setObjectName("ClipSpin")
        self.spin_fade_sec.setRange(0.05, 10.0)
        self.spin_fade_sec.setSingleStep(0.1)
        self.spin_fade_sec.setValue(0.5)
        self.spin_fade_sec.setSuffix(" s")
        fade_row.addWidget(self.chk_afade)
        fade_row.addWidget(self.spin_fade_sec)
        fade_row.addStretch()
        options_layout.addLayout(fade_row)

        self.clip_hint_label = QLabel(
            "提示：「音视频合并」在 -c copy 下视频按关键帧起切，开头可能与音频存在轻微偏移或卡帧，需精准对齐请切至「帧精确」模式。"
        )
        self.clip_hint_label.setObjectName("HintLabel")
        self.clip_hint_label.setWordWrap(True)
        options_layout.addWidget(self.clip_hint_label)
        layout.addWidget(options_card)

        # Dual output paths + metadata card
        paths_card = QFrame()
        paths_card.setObjectName("ClipSectionCard")
        paths_layout = QVBoxLayout(paths_card)
        paths_layout.setContentsMargins(16, 14, 16, 14)
        paths_layout.setSpacing(10)

        vdir_row = QHBoxLayout()
        vdir_row.setSpacing(8)
        self.lbl_video_dir = QLabel("视频输出目录：")
        self.lbl_video_dir.setObjectName("SectionHeading")
        self.video_dir_edit = QLineEdit(self.video_output_dir)
        self.video_dir_edit.setObjectName("ClipInput")
        self.video_dir_edit.setReadOnly(True)
        self.btn_browse_video_dir = QPushButton("浏览")
        self.btn_browse_video_dir.setObjectName("SecondaryBtn")
        self.btn_browse_video_dir.setCursor(Qt.PointingHandCursor)
        self.btn_browse_video_dir.clicked.connect(self._browse_video_output_dir)
        self.btn_open_video_dir = QPushButton("打开目录")
        self.btn_open_video_dir.setObjectName("SecondaryBtn")
        self.btn_open_video_dir.setCursor(Qt.PointingHandCursor)
        self.btn_open_video_dir.clicked.connect(lambda: self._open_specific_dir(self.video_output_dir))
        vdir_row.addWidget(self.lbl_video_dir)
        vdir_row.addWidget(self.video_dir_edit, stretch=1)
        vdir_row.addWidget(self.btn_browse_video_dir)
        vdir_row.addWidget(self.btn_open_video_dir)
        paths_layout.addLayout(vdir_row)

        adir_row = QHBoxLayout()
        adir_row.setSpacing(8)
        self.lbl_audio_dir = QLabel("音频输出目录：")
        self.lbl_audio_dir.setObjectName("SectionHeading")
        self.audio_dir_edit = QLineEdit(self.audio_output_dir)
        self.audio_dir_edit.setObjectName("ClipInput")
        self.audio_dir_edit.setReadOnly(True)
        self.btn_browse_audio_dir = QPushButton("浏览")
        self.btn_browse_audio_dir.setObjectName("SecondaryBtn")
        self.btn_browse_audio_dir.setCursor(Qt.PointingHandCursor)
        self.btn_browse_audio_dir.clicked.connect(self._browse_audio_output_dir)
        self.btn_open_audio_dir = QPushButton("打开目录")
        self.btn_open_audio_dir.setObjectName("SecondaryBtn")
        self.btn_open_audio_dir.setCursor(Qt.PointingHandCursor)
        self.btn_open_audio_dir.clicked.connect(lambda: self._open_specific_dir(self.audio_output_dir))
        adir_row.addWidget(self.lbl_audio_dir)
        adir_row.addWidget(self.audio_dir_edit, stretch=1)
        adir_row.addWidget(self.btn_browse_audio_dir)
        adir_row.addWidget(self.btn_open_audio_dir)
        paths_layout.addLayout(adir_row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(16)
        self.chk_preserve_meta = QCheckBox("保留来源元数据（标题 / UP主 / BV号 / 区间）")
        self.chk_preserve_meta.setChecked(True)
        self.chk_write_credit = QCheckBox("生成 *_credit.txt 出处说明")
        self.chk_write_credit.setChecked(False)
        meta_row.addWidget(self.chk_preserve_meta)
        meta_row.addWidget(self.chk_write_credit)
        meta_row.addStretch()
        paths_layout.addLayout(meta_row)
        layout.addWidget(paths_card)

        # Action & progress bar
        action_card = QFrame()
        action_card.setObjectName("BottomBar")
        action_layout = QHBoxLayout(action_card)
        action_layout.setContentsMargins(14, 10, 14, 10)
        action_layout.setSpacing(12)

        self.clip_progress_bar = QProgressBar()
        self.clip_progress_bar.setObjectName("CardProgress")
        self.clip_progress_bar.setRange(0, 100)
        self.clip_progress_bar.setValue(0)
        self.clip_progress_bar.setFixedHeight(16)

        self.clip_status_label = QLabel("就绪")
        self.clip_status_label.setObjectName("OutputPathLabel")
        self.clip_status_label.setMinimumWidth(140)

        self.btn_cancel_clip = QPushButton("取消提取")
        self.btn_cancel_clip.setObjectName("SecondaryBtn")
        self.btn_cancel_clip.setCursor(Qt.PointingHandCursor)
        self.btn_cancel_clip.setEnabled(False)
        self.btn_cancel_clip.clicked.connect(self._cancel_clip_extraction)

        self.btn_start_clip = QPushButton("开始提取片段")
        self.btn_start_clip.setObjectName("PrimaryGradientBtn")
        self.btn_start_clip.setCursor(Qt.PointingHandCursor)
        self.btn_start_clip.clicked.connect(self._start_clip_extraction)

        action_layout.addWidget(self.clip_progress_bar, stretch=1)
        action_layout.addWidget(self.clip_status_label)
        action_layout.addWidget(self.btn_cancel_clip)
        action_layout.addWidget(self.btn_start_clip)
        layout.addWidget(action_card)

        compliance_lbl = QLabel(_COMPLIANCE_NOTICE)
        compliance_lbl.setObjectName("ComplianceLabel")
        compliance_lbl.setWordWrap(True)
        layout.addWidget(compliance_lbl)
        layout.addStretch()
        return tab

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
            card.card_clicked.connect(self._select_clip_task_by_id)
            self.cards[task.task_id] = card
            self.task_list_layout.addWidget(card)
            added += 1

        if added > 0:
            self.empty_label.hide()
            self._sync_clip_task_combo()
        self._update_stats()

    def _open_player(self, title: str, media_path: str, task_id: str = "") -> None:
        dialog = PlayerDialog(title, media_path, self, task_id=task_id)
        dialog.range_selected.connect(self._on_player_range_selected)
        self._active_players.append(dialog)
        dialog.destroyed.connect(
            lambda _obj=None, d=dialog: self._active_players.remove(d)
            if d in self._active_players else None
        )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_player_range_selected(self, task_id: str, start_sec: float, end_sec: float) -> None:
        if task_id:
            self._select_clip_task_by_id(task_id)
        self.clip_start_edit.setText(format_time_ms(start_sec))
        self.clip_end_edit.setText(format_time_ms(end_sec))
        self.tabs.setCurrentIndex(1)

    def _play_task(self, task_id: str) -> None:
        task = self.tasks.get(task_id)
        card = self.cards.get(task_id)
        if not task or not task.video_file or not task.audio_file:
            return

        cached_path = self.conversion_manager.prepare_preview(task)
        if cached_path:
            self._open_player(task.title, cached_path, task_id=task.task_id)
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
            self._open_player(task.title, payload, task_id=task.task_id)
        else:
            QMessageBox.warning(self, "预览失败", payload)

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
        self._sync_clip_task_combo()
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

    def _show_about_dialog(self) -> None:
        QMessageBox.information(
            self,
            "关于 BiliM4S Studio v1.2.0",
            "BiliM4S Studio v1.2.0\n"
            "B站缓存视频无损合并与时间区间片段提取工具\n\n"
            f"{_COMPLIANCE_NOTICE}",
        )

    def _sync_clip_task_combo(self) -> None:
        prev_id = self.clip_task_combo.currentData()
        self.clip_task_combo.blockSignals(True)
        self.clip_task_combo.clear()
        for tid, task in self.tasks.items():
            if task.video_file and task.audio_file:
                self.clip_task_combo.addItem(task.title, tid)
        if prev_id:
            idx = self.clip_task_combo.findData(prev_id)
            if idx >= 0:
                self.clip_task_combo.setCurrentIndex(idx)
        self.clip_task_combo.blockSignals(False)
        self._on_clip_task_changed()

    def _select_clip_task_by_id(self, task_id: str) -> None:
        idx = self.clip_task_combo.findData(task_id)
        if idx >= 0:
            self.clip_task_combo.setCurrentIndex(idx)

    def _current_clip_task(self) -> Optional[MergeTask]:
        tid = self.clip_task_combo.currentData()
        return self.tasks.get(tid) if tid else None

    def _on_clip_task_changed(self) -> None:
        task = self._current_clip_task()
        if task and task.duration_sec:
            self.clip_duration_label.setText(f"总时长：{format_time_ms(task.duration_sec)}")
            self.clip_start_edit.setText("00:00:00.000")
            self.clip_end_edit.setText(format_time_ms(task.duration_sec))
        else:
            self.clip_duration_label.setText("总时长：--:--:--.---")
        self.btn_clip_preview.setEnabled(task is not None)
        self._update_clip_mode_ui()

    def _play_selected_clip_task(self) -> None:
        task = self._current_clip_task()
        if task:
            self._play_task(task.task_id)

    def _current_clip_mode(self) -> ClipMode:
        if self.radio_video_only.isChecked():
            return ClipMode.VIDEO_ONLY
        if self.radio_audio_only.isChecked():
            return ClipMode.AUDIO_ONLY
        return ClipMode.BOTH

    def _update_clip_mode_ui(self) -> None:
        mode = self._current_clip_mode()
        is_video_only = mode == ClipMode.VIDEO_ONLY
        is_audio_only = mode == ClipMode.AUDIO_ONLY
        is_both = mode == ClipMode.BOTH

        use_video_dir = is_video_only or is_both
        use_audio_dir = is_audio_only

        for w in (self.lbl_video_dir, self.video_dir_edit, self.btn_browse_video_dir, self.btn_open_video_dir):
            w.setEnabled(use_video_dir)
        for w in (self.lbl_audio_dir, self.audio_dir_edit, self.btn_browse_audio_dir, self.btn_open_audio_dir):
            w.setEnabled(use_audio_dir)

        # Precision controls apply to Video-Only and Both
        for w in (self.lbl_precision, self.radio_lossless, self.radio_accurate):
            w.setEnabled(not is_audio_only)

        # Audio format controls apply to Audio-Only
        for w in (self.lbl_audio_fmt, self.audio_format_combo):
            w.setEnabled(is_audio_only)

        # afade only applies when audio is re-encoded (Audio-Only MP3/WAV or Both frame-accurate)
        audio_fmt = self.audio_format_combo.currentData()
        fade_supported = (
            (is_audio_only and audio_fmt in (AudioExportFormat.MP3, AudioExportFormat.WAV))
            or (is_both and self.radio_accurate.isChecked())
        )
        self.chk_afade.setEnabled(fade_supported)
        self.spin_fade_sec.setEnabled(fade_supported)

        self.clip_hint_label.setVisible(is_both and self.radio_lossless.isChecked())

        busy = self._active_clip_job_id is not None
        self.btn_start_clip.setEnabled((not busy) and (self._current_clip_task() is not None))
        self.btn_cancel_clip.setEnabled(busy)

    def _browse_video_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择视频输出目录", self.video_output_dir)
        if folder:
            self.video_output_dir = folder
            self.video_dir_edit.setText(folder)
            self.settings.setValue("clip/video_output_dir", folder)

    def _browse_audio_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择音频输出目录", self.audio_output_dir)
        if folder:
            self.audio_output_dir = folder
            self.audio_dir_edit.setText(folder)
            self.settings.setValue("clip/audio_output_dir", folder)

    def _open_specific_dir(self, path: str) -> None:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "无法打开目录", f"创建目录失败：{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _start_clip_extraction(self) -> None:
        if self._active_clip_job_id is not None:
            return
        task = self._current_clip_task()
        if not task:
            QMessageBox.information(self, "提示", "请先拖入并选择一个有效的缓存视频。")
            return

        try:
            start_raw = parse_time_str(self.clip_start_edit.text())
            end_raw = parse_time_str(self.clip_end_edit.text())
            start_sec, end_sec, _ = validate_time_range(start_raw, end_raw, task.duration_sec)
        except ValueError as exc:
            QMessageBox.warning(self, "时间区间无效", str(exc))
            return

        mode = self._current_clip_mode()
        precision = (
            ClipPrecision.FRAME_ACCURATE
            if self.radio_accurate.isChecked()
            else ClipPrecision.FAST_LOSSLESS
        )
        audio_fmt = self.audio_format_combo.currentData() or AudioExportFormat.COPY

        spec = ClipSpec(
            mode=mode,
            start_sec=start_sec,
            end_sec=end_sec,
            precision=precision,
            audio_format=audio_fmt,
            fade_enabled=self.chk_afade.isChecked() and self.chk_afade.isEnabled(),
            fade_sec=float(self.spin_fade_sec.value()),
            video_output_dir=self.video_output_dir,
            audio_output_dir=self.audio_output_dir,
            preserve_metadata=self.chk_preserve_meta.isChecked(),
            write_credit_file=self.chk_write_credit.isChecked(),
        )

        job_id = self.conversion_manager.start_clip_task(task, spec)
        if not job_id:
            QMessageBox.warning(self, "提示", "无法启动片段提取任务。")
            return

        self._active_clip_job_id = job_id
        self.clip_progress_bar.setValue(0)
        self.clip_status_label.setText("排队中...")
        self._update_clip_mode_ui()

    def _cancel_clip_extraction(self) -> None:
        if self._active_clip_job_id:
            self.conversion_manager.cancel_clip_task(self._active_clip_job_id)

    def _on_clip_started(self, job_id: str) -> None:
        if self._closing or job_id != self._active_clip_job_id:
            return
        self.clip_status_label.setText("正在提取片段...")

    def _on_clip_progress(self, job_id: str, percent: float, message: str) -> None:
        if self._closing or job_id != self._active_clip_job_id:
            return
        self.clip_progress_bar.setValue(int(round(percent)))
        self.clip_status_label.setText(message)

    def _on_clip_finished(self, job_id: str, success: bool, message: str, output_path: str) -> None:
        if self._closing or job_id != self._active_clip_job_id:
            return
        self._active_clip_job_id = None
        self.clip_progress_bar.setValue(100 if success else 0)
        self.clip_status_label.setText(message)
        self._update_clip_mode_ui()
        if success:
            QMessageBox.information(self, "提取完成", f"{message}\n输出路径：{output_path}")
        else:
            QMessageBox.warning(self, "提取失败", message)

    def _on_clip_canceled(self, job_id: str) -> None:
        if self._closing or job_id != self._active_clip_job_id:
            return
        self._active_clip_job_id = None
        self.clip_progress_bar.setValue(0)
        self.clip_status_label.setText("已取消")
        self._update_clip_mode_ui()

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

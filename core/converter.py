import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from core.parser import MergeTask, StreamFileInfo, probe_m4s_stream
from core.utils import (
    CREATE_NO_WINDOW,
    build_subfile_url,
    format_time_filename,
    format_time_ms,
    get_audio_copy_extension,
    get_ffmpeg_exe,
    is_mp4_compatible_audio_codec,
    remove_file,
    reserve_unique_output_path,
    terminate_process as _terminate_process,
)

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB chunked streaming de-obfuscation
PREVIEW_DIR_NAME = "BiliM4S_Preview"

# Errors that indicate the subfile protocol itself is unusable (old build,
# unsupported protocol, malformed URL), where copying stripped temp files can help.
# Note: FFmpeg echoes the input URL for *any* input-open error, so matching
# "subfile,," alone would wrongly treat corrupt/missing files as protocol errors.
_SUBFILE_FAILURE_HINTS = (
    "unknown protocol",
    "error parsing options",
    "option not found",
    "error setting option",
    "not supported",
    "unsupported",
    "not implemented",
)

# Keys emitted by `ffmpeg -progress pipe:1`; everything else is an error line.
_PROGRESS_KEYS = {
    "frame",
    "fps",
    "stream_0_0_q",
    "bitrate",
    "total_size",
    "out_time_us",
    "out_time_ms",
    "out_time",
    "dup_frames",
    "drop_frames",
    "speed",
    "progress",
}


def get_preview_dir() -> str:
    """Return the process-scoped temporary preview directory path."""
    return os.path.join(tempfile.gettempdir(), PREVIEW_DIR_NAME, str(os.getpid()))


def get_preview_cache_path(task: MergeTask) -> str:
    """Return the deterministic temporary .mp4 path for a MergeTask."""
    digest = hashlib.md5(task.group_key.encode("utf-8")).hexdigest()[:16]
    return os.path.join(get_preview_dir(), f"{digest}.mp4")


def _should_fallback_to_temp(err: str) -> bool:
    low = (err or "").lower()
    # Only protocol/option-level failures justify copying full streams to temp.
    if "protocol" not in low and "subfile" not in low and "parsing options" not in low:
        return False
    if any(hint in low for hint in _SUBFILE_FAILURE_HINTS):
        return True
    if "protocol" in low and "not found" in low:
        return True
    return False


def _is_nonempty_file(path: Optional[str]) -> bool:
    if not path:
        return False
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _short_error(err: str, rc: int) -> str:
    """Pick a useful, short error message instead of a trailing generic line."""
    lines = [ln.strip() for ln in (err or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        low = line.lower()
        if "conversion failed" in low or "at least one output" in low:
            continue
        return line[:100]
    if lines:
        return lines[-1][:100]
    return f"FFmpeg 退出码 {rc}"


class WorkerSignals(QObject):
    started = Signal(str)
    progress = Signal(str, float, str)
    finished = Signal(str, bool, str, str)
    canceled = Signal(str)


class PreviewSignals(QObject):
    ready = Signal(str, bool, str)  # task_id, success, path_or_error


class ClipMode(str, Enum):
    VIDEO_ONLY = "video_only"
    AUDIO_ONLY = "audio_only"
    BOTH = "both"


class ClipPrecision(str, Enum):
    FAST_LOSSLESS = "lossless"
    FRAME_ACCURATE = "accurate"


class AudioExportFormat(str, Enum):
    COPY = "copy"
    MP3 = "mp3"
    WAV = "wav"


@dataclass
class ClipSpec:
    mode: ClipMode
    start_sec: float
    end_sec: float
    precision: ClipPrecision = ClipPrecision.FAST_LOSSLESS
    audio_format: AudioExportFormat = AudioExportFormat.COPY
    fade_enabled: bool = False
    fade_sec: float = 0.5
    video_output_dir: str = ""
    audio_output_dir: str = ""
    preserve_metadata: bool = True
    write_credit_file: bool = False


def _execute_ffmpeg_with_fallback(
    *,
    ffmpeg_exe: str,
    streams: List[StreamFileInfo],
    build_cmd: Callable[[List[str], bool], List[str]],
    output_path: str,
    duration_sec: Optional[float],
    process_key: str,
    manager: "ConversionManager",
    is_canceled_fn: Callable[[], bool],
    register_temp_fn: Callable[[str], None],
    on_progress: Optional[Callable[[float, str], None]] = None,
    start_message: str = "正在无损混流...",
    progress_prefix: str = "混流中",
) -> tuple[int, str]:
    """
    Shared FFmpeg runner:
    1. Build subfile URLs via build_subfile_url and run FFmpeg with stderr->stdout single-stream reader.
    2. Only if _should_fallback_to_temp(err) is True, stream-deobfuscate in 4MB chunks and retry.
    """

    def stream_deobfuscate(stream_info: StreamFileInfo) -> str:
        if is_canceled_fn():
            raise InterruptedError("任务已取消")
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".m4s")
        tmp_path = tmp.name
        tmp.close()
        register_temp_fn(tmp_path)

        with open(stream_info.path, "rb") as src, open(tmp_path, "wb") as dst:
            src.seek(stream_info.offset)
            while True:
                if is_canceled_fn():
                    raise InterruptedError("任务已取消")
                chunk = src.read(CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
        return tmp_path

    def run_ffmpeg(inputs: List[str], use_subfile: bool) -> tuple[int, str]:
        if is_canceled_fn():
            return -1, "任务已取消"

        cmd = build_cmd(inputs, use_subfile)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        manager.register_process(process_key, proc)

        duration_us = int(duration_sec * 1_000_000) if duration_sec and duration_sec > 0 else 0
        last_percent = -1.0
        error_lines: List[str] = []
        cancel_requested = False

        try:
            if proc.stdout:
                for raw_line in proc.stdout:
                    if is_canceled_fn():
                        if not cancel_requested:
                            cancel_requested = True
                            manager.terminate_process(proc)
                        continue
                    line = raw_line.strip()
                    if not line:
                        continue
                    key = ""
                    val = ""
                    if "=" in line:
                        key, val = line.split("=", 1)
                    if key in _PROGRESS_KEYS:
                        if (
                            on_progress
                            and key in ("out_time_us", "out_time_ms")
                            and val.isdigit()
                            and duration_us > 0
                        ):
                            out_us = int(val)
                            pct = min(99.0, max(0.0, (out_us / duration_us) * 100.0))
                            if pct - last_percent >= 0.5:
                                last_percent = pct
                                on_progress(pct, f"{progress_prefix} {pct:.0f}%")
                        elif on_progress and key == "progress" and val == "end":
                            if not is_canceled_fn():
                                on_progress(100.0, "即将完成...")
                        continue
                    error_lines.append(line)
            returncode = proc.wait()
            return returncode, "\n".join(error_lines[-20:])
        finally:
            if proc.poll() is None:
                manager.terminate_process(proc)
            if proc.stdout:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            manager.unregister_process(process_key, proc)

    if is_canceled_fn():
        return -1, "任务已取消"

    for stream in streams:
        if not os.path.isfile(stream.path):
            return -1, f"源文件不存在：{stream.path}"

    sub_inputs = [build_subfile_url(s.path, s.offset, s.size) for s in streams]

    if on_progress:
        on_progress(0.0, start_message)
    rc, err = run_ffmpeg(sub_inputs, use_subfile=True)

    if is_canceled_fn():
        return rc, err

    if rc != 0 and _should_fallback_to_temp(err):
        if not all(os.path.isfile(s.path) for s in streams):
            return rc, err
        remove_file(output_path)
        if on_progress:
            on_progress(5.0, "回退至分块流式去头...")
        tmp_inputs = [stream_deobfuscate(s) for s in streams]
        if is_canceled_fn():
            return rc, err
        if on_progress:
            on_progress(15.0, start_message)
        rc, err = run_ffmpeg(tmp_inputs, use_subfile=False)

    return rc, err


def _mux_streams_lossless(
    ffmpeg_exe: str,
    video: StreamFileInfo,
    audio: StreamFileInfo,
    output_path: str,
    duration_sec: Optional[float],
    process_key: str,
    manager: "ConversionManager",
    is_canceled_fn: Callable[[], bool],
    register_temp_fn: Callable[[str], None],
    on_progress: Optional[Callable[[float, str], None]] = None,
) -> tuple[int, str]:
    """
    Shared lossless muxing pipeline:
    1. Try FFmpeg subfile protocol (zero temp files).
    2. Only if the subfile protocol itself fails, fall back to 4MB chunked
       streaming de-obfuscation -> temp files -> -c copy.
    """

    def build_cmd(inputs: List[str], use_subfile: bool) -> List[str]:
        cmd = [ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error"]
        for inp in inputs:
            if use_subfile:
                cmd.extend(["-f", "mp4"])
            cmd.extend(["-i", inp])
        cmd.extend([
            "-c", "copy",
            "-movflags", "+faststart",
            "-progress", "pipe:1",
            "-nostats",
            output_path,
        ])
        return cmd

    return _execute_ffmpeg_with_fallback(
        ffmpeg_exe=ffmpeg_exe,
        streams=[video, audio],
        build_cmd=build_cmd,
        output_path=output_path,
        duration_sec=duration_sec,
        process_key=process_key,
        manager=manager,
        is_canceled_fn=is_canceled_fn,
        register_temp_fn=register_temp_fn,
        on_progress=on_progress,
        start_message="正在无损混流...",
        progress_prefix="混流中",
    )


def _resolve_clip_plan(
    task: MergeTask,
    spec: ClipSpec,
    ffmpeg_exe: str,
) -> tuple[List[StreamFileInfo], str, str, bool, str]:
    """
    Resolve (streams, target_dir, output_ext, audio_reencoded, notice) for a ClipSpec.
    Ensures audio codec_name is probed if missing so extension and MP4 compatibility are accurate.
    """
    if not task.video_file or not task.audio_file:
        raise ValueError("缺少有效音视频流信息")

    audio = task.audio_file
    video = task.video_file

    if spec.mode in (ClipMode.AUDIO_ONLY, ClipMode.BOTH) and not audio.codec_name:
        if os.path.isfile(audio.path):
            probed = probe_m4s_stream(ffmpeg_exe, audio.path, audio.offset)
            if probed.codec_name:
                audio.codec_name = probed.codec_name
                audio.stream_desc = probed.stream_desc or audio.stream_desc

    codec = audio.codec_name or audio.stream_desc

    if spec.mode == ClipMode.VIDEO_ONLY:
        return [video], spec.video_output_dir, ".mp4", False, ""

    if spec.mode == ClipMode.AUDIO_ONLY:
        if spec.audio_format == AudioExportFormat.MP3:
            return [audio], spec.audio_output_dir, ".mp3", True, ""
        if spec.audio_format == AudioExportFormat.WAV:
            return [audio], spec.audio_output_dir, ".wav", True, ""
        ext = get_audio_copy_extension(codec)
        return [audio], spec.audio_output_dir, ext, False, ""

    # ClipMode.BOTH
    if spec.precision == ClipPrecision.FRAME_ACCURATE:
        return [video, audio], spec.video_output_dir, ".mp4", True, ""

    if is_mp4_compatible_audio_codec(codec):
        return [video, audio], spec.video_output_dir, ".mp4", False, ""

    return (
        [video, audio],
        spec.video_output_dir,
        ".mp4",
        True,
        f"检测到音频编码 ({codec or 'unknown'}) 在 MP4 容器中兼容性较差，音频轨已自动回退转码为 AAC 192k",
    )


def _build_metadata_args(task: MergeTask, spec: ClipSpec, output_ext: str) -> List[str]:
    """Build FFmpeg -metadata args; skip containers like WAV that reject MP4-style tags."""
    if not spec.preserve_metadata or output_ext.lower() == ".wav":
        return []

    meta = task.source_metadata
    title = (meta.raw_title if meta and meta.raw_title else task.title) or ""
    uploader = meta.uploader if meta else ""
    bvid = meta.bvid if meta else ""
    aid = meta.aid if meta else ""

    args: List[str] = []
    if title:
        args.extend(["-metadata", f"title={title}"])
    if uploader:
        args.extend(["-metadata", f"artist={uploader}"])

    comment_parts: List[str] = []
    if bvid:
        comment_parts.append(f"BV: {bvid}")
    elif aid:
        comment_parts.append(f"AV: {aid}")
    comment_parts.append(
        f"区间: {format_time_ms(spec.start_sec)} - {format_time_ms(spec.end_sec)}"
    )
    comment_parts.append("来源: B站本地缓存个人整理（仅供学习备份，版权归原作者所有）")
    args.extend(["-metadata", f"comment={' | '.join(comment_parts)}"])
    return args


def _write_credit_sidecar(final_path: str, task: MergeTask, spec: ClipSpec) -> None:
    """Write *_credit.txt alongside the extracted clip."""
    credit_path = f"{os.path.splitext(final_path)[0]}_credit.txt"
    meta = task.source_metadata
    title = (meta.raw_title if meta and meta.raw_title else task.title) or "未知标题"
    uploader = (meta.uploader if meta and meta.uploader else "未知 UP 主")
    bvid = meta.bvid if meta and meta.bvid else (f"av{meta.aid}" if meta and meta.aid else "未知")

    lines = [
        f"原标题：{title}",
        f"作者 / UP 主：{uploader}",
        f"稿件编号：{bvid}",
        f"截取区间：{format_time_ms(spec.start_sec)} - {format_time_ms(spec.end_sec)}",
        f"输出文件：{os.path.basename(final_path)}",
        "",
        "版权声明：本片段由用户本地合法缓存提取生成，仅供个人学习、备份或合法授权/合理使用，"
        "严禁侵权传播或未经授权搬运，版权归原作者所有。",
    ]
    with open(credit_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def _extract_clip(
    *,
    ffmpeg_exe: str,
    task: MergeTask,
    spec: ClipSpec,
    output_path: str,
    output_ext: str,
    streams: List[StreamFileInfo],
    audio_reencoded: bool,
    process_key: str,
    manager: "ConversionManager",
    is_canceled_fn: Callable[[], bool],
    register_temp_fn: Callable[[str], None],
    on_progress: Optional[Callable[[float, str], None]] = None,
) -> tuple[int, str]:
    """Execute FFmpeg clip extraction for Video-Only, Audio-Only, or Both modes."""
    clip_duration = max(0.001, spec.end_sec - spec.start_sec)
    ss_str = f"{spec.start_sec:.3f}"
    t_str = f"{clip_duration:.3f}"

    metadata_args = _build_metadata_args(task, spec, output_ext)

    fade_filter_args: List[str] = []
    if audio_reencoded and spec.fade_enabled and spec.fade_sec > 0:
        eff_fade = min(spec.fade_sec, clip_duration / 2.0) if clip_duration < 1.0 else min(spec.fade_sec, clip_duration / 2.0)
        if eff_fade > 0.001:
            fade_out_start = max(0.0, clip_duration - eff_fade)
            af_expr = (
                f"afade=t=in:st=0:d={eff_fade:.3f},"
                f"afade=t=out:st={fade_out_start:.3f}:d={eff_fade:.3f}"
            )
            fade_filter_args = ["-af", af_expr]

    def build_cmd(inputs: List[str], use_subfile: bool) -> List[str]:
        cmd = [ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error"]
        for inp in inputs:
            cmd.extend(["-ss", ss_str])
            if use_subfile:
                cmd.extend(["-f", "mp4"])
            cmd.extend(["-i", inp])

        cmd.extend(["-t", t_str])

        if spec.mode == ClipMode.VIDEO_ONLY:
            cmd.extend(["-map", "0:v:0", "-an"])
            if spec.precision == ClipPrecision.FRAME_ACCURATE:
                cmd.extend(["-c:v", "libx264", "-crf", "18", "-preset", "veryfast"])
            else:
                cmd.extend(["-c:v", "copy"])
        elif spec.mode == ClipMode.AUDIO_ONLY:
            cmd.extend(["-map", "0:a:0", "-vn"])
            if spec.audio_format == AudioExportFormat.MP3:
                cmd.extend(["-c:a", "libmp3lame", "-q:a", "2"])
                cmd.extend(fade_filter_args)
            elif spec.audio_format == AudioExportFormat.WAV:
                cmd.extend(["-c:a", "pcm_s16le"])
                cmd.extend(fade_filter_args)
            else:
                cmd.extend(["-c:a", "copy"])
        else:
            cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
            if spec.precision == ClipPrecision.FRAME_ACCURATE:
                cmd.extend([
                    "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
                    "-c:a", "aac", "-b:a", "192k",
                ])
                cmd.extend(fade_filter_args)
            else:
                cmd.extend(["-c:v", "copy"])
                if audio_reencoded:
                    cmd.extend(["-c:a", "aac", "-b:a", "192k"])
                    cmd.extend(fade_filter_args)
                else:
                    cmd.extend(["-c:a", "copy"])

        cmd.extend(metadata_args)
        if output_ext.lower() in (".mp4", ".m4a"):
            cmd.extend(["-movflags", "+faststart"])

        cmd.extend(["-progress", "pipe:1", "-nostats", output_path])
        return cmd

    return _execute_ffmpeg_with_fallback(
        ffmpeg_exe=ffmpeg_exe,
        streams=streams,
        build_cmd=build_cmd,
        output_path=output_path,
        duration_sec=clip_duration,
        process_key=process_key,
        manager=manager,
        is_canceled_fn=is_canceled_fn,
        register_temp_fn=register_temp_fn,
        on_progress=on_progress,
        start_message="正在提取片段...",
        progress_prefix="提取中",
    )


class MergeWorker(QRunnable):
    """QRunnable that executes lossless FFmpeg muxing for a single MergeTask."""

    def __init__(
        self,
        task: MergeTask,
        output_dir: str,
        manager: "ConversionManager",
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.task = task
        self.output_dir = output_dir
        self.manager = manager
        self.signals = WorkerSignals()
        self._cancel_event = threading.Event()
        self._local_temp_files: List[str] = []
        self._temp_output_path: Optional[str] = None

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_canceled(self) -> bool:
        return self._cancel_event.is_set() or self.manager.is_shutting_down()

    def _register_temp(self, path: str) -> None:
        self._local_temp_files.append(path)
        self.manager.register_temp_file(path)

    def _cleanup_local_temps(self) -> None:
        for path in self._local_temp_files:
            self.manager.remove_temp_file(path)
        self._local_temp_files.clear()

    def _remove_temp_output(self) -> None:
        path = self._temp_output_path
        self._temp_output_path = None
        if path:
            self.manager.remove_temp_file(path)

    def _finalize_output(self, tmp_path: str) -> str:
        """Atomically pick an unused final name and move the finished temp file there."""
        final_path = reserve_unique_output_path(
            self.output_dir, self.task.title or "bilibili_video", ".mp4"
        )
        try:
            os.replace(tmp_path, final_path)
        except Exception:
            remove_file(final_path)
            raise
        self._temp_output_path = None
        self.manager.remove_temp_file(tmp_path)
        return final_path

    def _emit_terminal(self, terminal: tuple[str, tuple]) -> None:
        kind, args = terminal
        if kind == "canceled":
            self.signals.canceled.emit(self.task.task_id)
        elif kind == "finished":
            self.signals.finished.emit(*args)

    def run(self) -> None:
        task_id = self.task.task_id
        terminal: tuple[str, tuple] = ("finished", (task_id, False, "失败：未知错误", ""))

        try:
            if self.is_canceled():
                terminal = ("canceled", ())
                return
            self.signals.started.emit(task_id)

            if not self.task.video_file or not self.task.audio_file:
                terminal = ("finished", (task_id, False, "缺少有效音视频流信息", ""))
                return

            ffmpeg_exe = get_ffmpeg_exe()
            os.makedirs(self.output_dir, exist_ok=True)

            # Always render into a unique temp file in the output directory and
            # only assign the final name after success. This avoids concurrent
            # workers picking/overwriting the same output name.
            tmp_output = os.path.join(
                self.output_dir, f".bili_{uuid.uuid4().hex}.part.mp4"
            )
            self._temp_output_path = tmp_output
            self._register_temp(tmp_output)

            rc, err = _mux_streams_lossless(
                ffmpeg_exe=ffmpeg_exe,
                video=self.task.video_file,
                audio=self.task.audio_file,
                output_path=tmp_output,
                duration_sec=self.task.duration_sec,
                process_key=task_id,
                manager=self.manager,
                is_canceled_fn=self.is_canceled,
                register_temp_fn=self._register_temp,
                on_progress=lambda pct, msg: self.signals.progress.emit(task_id, pct, msg),
            )

            if self.is_canceled():
                terminal = ("canceled", ())
                return

            if rc == 0 and _is_nonempty_file(tmp_output):
                try:
                    final_path = self._finalize_output(tmp_output)
                except Exception as exc:
                    terminal = (
                        "finished",
                        (task_id, False, f"失败：无法写入输出文件：{str(exc)[:80]}", ""),
                    )
                    return
                self.signals.progress.emit(task_id, 100.0, "导出完成")
                terminal = ("finished", (task_id, True, "已完成", final_path))
            else:
                terminal = (
                    "finished",
                    (task_id, False, f"失败：{_short_error(err, rc)}", ""),
                )

        except InterruptedError:
            terminal = ("canceled", ())
        except Exception as exc:
            terminal = ("finished", (task_id, False, f"失败：{str(exc)[:100]}", ""))
        finally:
            # Clean up and unregister before emitting the terminal signal so a
            # canceled/finished task can be safely queued again immediately.
            try:
                self._remove_temp_output()
                self._cleanup_local_temps()
            finally:
                self.manager.unregister_worker(task_id, self)
                self._emit_terminal(terminal)


class PreviewWorker(QRunnable):
    """QRunnable that prepares a temporary .mp4 in BiliM4S_Preview for instant playback."""

    def __init__(self, task: MergeTask, manager: "ConversionManager") -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.task = task
        self.manager = manager
        self.signals = PreviewSignals()
        self._cancel_event = threading.Event()
        self._local_temp_files: List[str] = []
        self._tmp_output_path: Optional[str] = None

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_canceled(self) -> bool:
        return self._cancel_event.is_set() or self.manager.is_shutting_down()

    def _register_temp(self, path: str) -> None:
        self._local_temp_files.append(path)
        self.manager.register_temp_file(path)

    def _cleanup_local_temps(self) -> None:
        for path in self._local_temp_files:
            self.manager.remove_temp_file(path)
        self._local_temp_files.clear()

    def _remove_tmp_output(self) -> None:
        path = self._tmp_output_path
        self._tmp_output_path = None
        if path:
            self.manager.remove_temp_file(path)

    def _emit_ready(self, task_id: str, success: bool, payload: str) -> None:
        # Suppress terminal notifications during application shutdown; the
        # receiving widgets may already be gone.
        if self.manager.is_shutting_down():
            return
        self.signals.ready.emit(task_id, success, payload)

    def run(self) -> None:
        task_id = self.task.task_id
        terminal: Optional[tuple[bool, str]] = None

        try:
            if self.is_canceled():
                return

            if not self.task.video_file or not self.task.audio_file:
                terminal = (False, "缺少有效音视频流信息")
                return

            target_path = get_preview_cache_path(self.task)
            if _is_nonempty_file(target_path):
                terminal = (True, target_path)
                return

            preview_dir = get_preview_dir()
            os.makedirs(preview_dir, exist_ok=True)
            tmp_out = os.path.join(preview_dir, f".{uuid.uuid4().hex}.part.mp4")
            self._tmp_output_path = tmp_out
            self._register_temp(tmp_out)

            ffmpeg_exe = get_ffmpeg_exe()
            rc, err = _mux_streams_lossless(
                ffmpeg_exe=ffmpeg_exe,
                video=self.task.video_file,
                audio=self.task.audio_file,
                output_path=tmp_out,
                duration_sec=self.task.duration_sec,
                process_key=f"preview_{task_id}",
                manager=self.manager,
                is_canceled_fn=self.is_canceled,
                register_temp_fn=self._register_temp,
                on_progress=None,
            )

            if self.is_canceled():
                return

            if rc == 0 and _is_nonempty_file(tmp_out):
                try:
                    os.replace(tmp_out, target_path)
                except Exception as exc:
                    terminal = (False, f"缓冲失败：{str(exc)[:80]}")
                    return
                self._tmp_output_path = None
                self.manager.remove_temp_file(tmp_out)
                terminal = (True, target_path)
            else:
                terminal = (False, f"缓冲失败：{_short_error(err, rc)}")
        except InterruptedError:
            terminal = None
        except Exception as exc:
            terminal = (False, f"缓冲失败：{str(exc)[:100]}")
        finally:
            try:
                self._remove_tmp_output()
                self._cleanup_local_temps()
            finally:
                self.manager.unregister_preview_worker(task_id, self)
                if terminal is not None:
                    self._emit_ready(task_id, terminal[0], terminal[1])


class ClipWorker(QRunnable):
    """QRunnable that extracts a time-range clip in Video-Only, Audio-Only, or Both mode."""

    def __init__(
        self,
        job_id: str,
        task: MergeTask,
        spec: ClipSpec,
        manager: "ConversionManager",
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.job_id = job_id
        self.task = task
        self.spec = spec
        self.manager = manager
        self.signals = WorkerSignals()
        self._cancel_event = threading.Event()
        self._local_temp_files: List[str] = []
        self._temp_output_path: Optional[str] = None

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_canceled(self) -> bool:
        return self._cancel_event.is_set() or self.manager.is_shutting_down()

    def _register_temp(self, path: str) -> None:
        self._local_temp_files.append(path)
        self.manager.register_temp_file(path)

    def _cleanup_local_temps(self) -> None:
        for path in self._local_temp_files:
            self.manager.remove_temp_file(path)
        self._local_temp_files.clear()

    def _remove_temp_output(self) -> None:
        path = self._temp_output_path
        self._temp_output_path = None
        if path:
            self.manager.remove_temp_file(path)

    def _emit_terminal(self, terminal: tuple[str, tuple]) -> None:
        kind, args = terminal
        if kind == "canceled":
            self.signals.canceled.emit(self.job_id)
        elif kind == "finished":
            self.signals.finished.emit(*args)

    def run(self) -> None:
        job_id = self.job_id
        terminal: tuple[str, tuple] = ("finished", (job_id, False, "失败：未知错误", ""))

        try:
            if self.is_canceled():
                terminal = ("canceled", ())
                return
            self.signals.started.emit(job_id)

            ffmpeg_exe = get_ffmpeg_exe()
            streams, target_dir, output_ext, audio_reencoded, notice = _resolve_clip_plan(
                self.task, self.spec, ffmpeg_exe
            )
            if not target_dir:
                terminal = ("finished", (job_id, False, "失败：未指定有效输出目录", ""))
                return

            os.makedirs(target_dir, exist_ok=True)
            tmp_output = os.path.join(
                target_dir, f".bili_{uuid.uuid4().hex}.part{output_ext}"
            )
            self._temp_output_path = tmp_output
            self._register_temp(tmp_output)

            rc, err = _extract_clip(
                ffmpeg_exe=ffmpeg_exe,
                task=self.task,
                spec=self.spec,
                output_path=tmp_output,
                output_ext=output_ext,
                streams=streams,
                audio_reencoded=audio_reencoded,
                process_key=f"clip_{job_id}",
                manager=self.manager,
                is_canceled_fn=self.is_canceled,
                register_temp_fn=self._register_temp,
                on_progress=lambda pct, msg: self.signals.progress.emit(job_id, pct, msg),
            )

            if self.is_canceled():
                terminal = ("canceled", ())
                return

            if rc == 0 and _is_nonempty_file(tmp_output):
                start_tag = format_time_filename(self.spec.start_sec)
                end_tag = format_time_filename(self.spec.end_sec)
                stem = f"{self.task.title or 'bilibili_video'}_{start_tag}-{end_tag}"
                final_path = reserve_unique_output_path(target_dir, stem, output_ext)
                try:
                    os.replace(tmp_output, final_path)
                except Exception as exc:
                    remove_file(final_path)
                    terminal = (
                        "finished",
                        (job_id, False, f"失败：无法写入输出文件：{str(exc)[:80]}", ""),
                    )
                    return

                self._temp_output_path = None
                self.manager.remove_temp_file(tmp_output)

                if self.spec.write_credit_file:
                    try:
                        _write_credit_sidecar(final_path, self.task, self.spec)
                    except OSError:
                        pass

                self.signals.progress.emit(job_id, 100.0, "提取完成")
                done_msg = f"提取完成（{notice}）" if notice else "提取完成"
                terminal = ("finished", (job_id, True, done_msg, final_path))
            else:
                terminal = (
                    "finished",
                    (job_id, False, f"失败：{_short_error(err, rc)}", ""),
                )

        except InterruptedError:
            terminal = ("canceled", ())
        except Exception as exc:
            terminal = ("finished", (job_id, False, f"失败：{str(exc)[:100]}", ""))
        finally:
            try:
                self._remove_temp_output()
                self._cleanup_local_temps()
            finally:
                if hasattr(self.manager, "unregister_clip_worker"):
                    self.manager.unregister_clip_worker(job_id, self)
                self._emit_terminal(terminal)


class ConversionManager(QObject):
    """Manages QThreadPool (max 2 concurrent tasks), active Popen handles, and temp files."""

    task_started = Signal(str)
    task_progress = Signal(str, float, str)
    task_finished = Signal(str, bool, str, str)
    task_canceled = Signal(str)
    preview_ready = Signal(str, bool, str)
    clip_started = Signal(str)
    clip_progress = Signal(str, float, str)
    clip_finished = Signal(str, bool, str, str)
    clip_canceled = Signal(str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(2)
        self.preview_pool = QThreadPool(self)
        self.preview_pool.setMaxThreadCount(2)
        self.clip_pool = QThreadPool(self)
        self.clip_pool.setMaxThreadCount(2)

        self._lock = threading.Lock()
        self._workers: Dict[str, MergeWorker] = {}
        self._pending: deque[str] = deque()
        self._running: set[str] = set()
        self._preview_workers: Dict[str, PreviewWorker] = {}
        self._clip_workers: Dict[str, ClipWorker] = {}
        self._processes: Dict[str, subprocess.Popen] = {}
        self._temp_files: set[str] = set()
        self._shutting_down = False

    def is_shutting_down(self) -> bool:
        return self._shutting_down

    def start_task(self, task: MergeTask, output_dir: str) -> bool:
        """Queue a merge; returns False if the same task is already active."""
        if self._shutting_down:
            return False
        worker = MergeWorker(task, output_dir, self)
        worker.signals.started.connect(self.task_started)
        worker.signals.progress.connect(self.task_progress)
        worker.signals.finished.connect(self.task_finished)
        worker.signals.canceled.connect(self.task_canceled)

        with self._lock:
            if self._shutting_down or task.task_id in self._workers:
                return False
            self._workers[task.task_id] = worker
            self._pending.append(task.task_id)
        self._pump_merge_queue()
        return True

    def _pump_merge_queue(self) -> None:
        """Start queued tasks up to the thread-pool concurrency limit."""
        limit = max(1, self.thread_pool.maxThreadCount())
        while True:
            failure = None
            with self._lock:
                if self._shutting_down or len(self._running) >= limit or not self._pending:
                    return
                task_id = self._pending.popleft()
                worker = self._workers.get(task_id)
                if worker is None:
                    continue
                self._running.add(task_id)
                try:
                    # Starting under the lock closes the shutdown/start race: either
                    # shutdown sees this worker in _workers or we see _shutting_down.
                    self.thread_pool.start(worker)
                except Exception as exc:
                    self._running.discard(task_id)
                    if self._workers.get(task_id) is worker:
                        self._workers.pop(task_id, None)
                    failure = (worker, task_id, exc)
            if failure is not None:
                worker, task_id, exc = failure
                worker.signals.finished.emit(
                    task_id, False, f"失败：无法启动任务：{str(exc)[:80]}", ""
                )

    def cancel_task(self, task_id: str) -> None:
        with self._lock:
            worker = self._workers.get(task_id)
            proc = self._processes.get(task_id)
            was_pending = task_id in self._pending
            if was_pending:
                try:
                    self._pending.remove(task_id)
                except ValueError:
                    pass
                if self._workers.get(task_id) is worker:
                    self._workers.pop(task_id, None)
        if worker is None:
            return
        if was_pending:
            # A queued worker that never started has no process/temp state; cancel
            # it immediately instead of waiting for a free thread-pool slot.
            self.task_canceled.emit(task_id)
            return
        if worker:
            worker.cancel()
        if proc:
            self.terminate_process(proc)

    def register_process(self, task_id: str, proc: subprocess.Popen) -> None:
        with self._lock:
            self._processes[task_id] = proc

    def unregister_process(self, task_id: str, proc: subprocess.Popen) -> None:
        with self._lock:
            if self._processes.get(task_id) is proc:
                self._processes.pop(task_id, None)

    def unregister_worker(self, task_id: str, worker: MergeWorker) -> None:
        with self._lock:
            if self._workers.get(task_id) is worker:
                self._workers.pop(task_id, None)
            self._running.discard(task_id)
        self._pump_merge_queue()

    def prepare_preview(self, task: MergeTask) -> Optional[str]:
        """
        Return cached preview/exported .mp4 path immediately if already available,
        otherwise schedule a background PreviewWorker and return None.
        """
        if self._shutting_down:
            return None

        if _is_nonempty_file(task.output_path):
            return task.output_path

        cached = get_preview_cache_path(task)
        if _is_nonempty_file(cached):
            return cached

        worker = PreviewWorker(task, self)
        worker.signals.ready.connect(self.preview_ready)
        with self._lock:
            if self._shutting_down or task.task_id in self._preview_workers:
                return None
            self._preview_workers[task.task_id] = worker
        self.preview_pool.start(worker)
        return None

    def cancel_preview(self, task: MergeTask) -> None:
        """Cancel an in-flight preview and remove its cached file when possible."""
        task_id = task.task_id
        proc_key = f"preview_{task_id}"
        with self._lock:
            worker = self._preview_workers.get(task_id)
            proc = self._processes.get(proc_key)
        if worker:
            worker.cancel()
        if proc:
            self.terminate_process(proc)
        remove_file(get_preview_cache_path(task))

    def unregister_preview_worker(self, task_id: str, worker: PreviewWorker) -> None:
        with self._lock:
            if self._preview_workers.get(task_id) is worker:
                self._preview_workers.pop(task_id, None)

    def start_clip_task(self, task: MergeTask, spec: ClipSpec, job_id: Optional[str] = None) -> Optional[str]:
        """Start a time-range clip extraction job; returns job_id or None if shutting down."""
        if self._shutting_down:
            return None
        cid = job_id or f"clip_{uuid.uuid4().hex[:12]}"
        worker = ClipWorker(cid, task, spec, self)
        worker.signals.started.connect(self.clip_started)
        worker.signals.progress.connect(self.clip_progress)
        worker.signals.finished.connect(self.clip_finished)
        worker.signals.canceled.connect(self.clip_canceled)
        with self._lock:
            if self._shutting_down or cid in self._clip_workers:
                return None
            self._clip_workers[cid] = worker
        try:
            self.clip_pool.start(worker)
        except Exception:
            with self._lock:
                self._clip_workers.pop(cid, None)
            return None
        return cid

    def cancel_clip_task(self, job_id: str) -> None:
        proc_key = f"clip_{job_id}"
        with self._lock:
            worker = self._clip_workers.get(job_id)
            proc = self._processes.get(proc_key)
        if worker:
            worker.cancel()
        if proc:
            self.terminate_process(proc)

    def unregister_clip_worker(self, job_id: str, worker: ClipWorker) -> None:
        with self._lock:
            if self._clip_workers.get(job_id) is worker:
                self._clip_workers.pop(job_id, None)

    @staticmethod
    def cleanup_preview_dir() -> None:
        """Delete this process's temporary preview directory on shutdown."""
        preview_dir = get_preview_dir()
        shutil.rmtree(preview_dir, ignore_errors=True)
        try:
            os.rmdir(os.path.dirname(preview_dir))
        except OSError:
            pass

    def register_temp_file(self, path: str) -> None:
        with self._lock:
            self._temp_files.add(path)

    def remove_temp_file(self, path: str) -> None:
        with self._lock:
            self._temp_files.discard(path)
        remove_file(path)

    @staticmethod
    def terminate_process(proc: subprocess.Popen) -> None:
        _terminate_process(proc)

    def has_active_tasks(self) -> bool:
        with self._lock:
            return bool(
                self._workers
                or self._preview_workers
                or self._clip_workers
                or self._processes
            )

    def shutdown(self) -> None:
        """Cancel all workers, kill all ffmpeg subprocesses, and delete all temp files."""
        with self._lock:
            self._shutting_down = True
            workers = list(self._workers.values())
            preview_workers = list(self._preview_workers.values())
            clip_workers = list(self._clip_workers.values())
            procs = list(self._processes.values())
            temps = list(self._temp_files)
            self._pending.clear()

        for w in workers:
            w.cancel()
        for w in preview_workers:
            w.cancel()
        for w in clip_workers:
            w.cancel()
        for p in procs:
            self.terminate_process(p)

        # Drop runnables that have not started yet; running ones observe their
        # cancel events / terminated ffmpeg processes and clean up in finally.
        self.thread_pool.clear()
        self.preview_pool.clear()
        self.clip_pool.clear()
        self.thread_pool.waitForDone(10000)
        self.preview_pool.waitForDone(10000)
        self.clip_pool.waitForDone(10000)

        # Re-snapshot so temp files registered while the pools were draining are
        # also removed.
        with self._lock:
            temps = list(self._temp_files)
        for t in temps:
            remove_file(t)
        with self._lock:
            self._temp_files.clear()
            self._processes.clear()
            self._workers.clear()
            self._running.clear()
            self._preview_workers.clear()
            self._clip_workers.clear()

        self.cleanup_preview_dir()

import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple

from core.utils import (
    CREATE_NO_WINDOW,
    build_subfile_url,
    get_ffmpeg_exe,
    normalize_codec_name,
    sanitize_filename,
    terminate_process,
)

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*?\bVideo:\s*([^\r\n]+)")
_AUDIO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*?\bAudio:\s*([^\r\n]+)")

_PROBE_TIMEOUT_SEC = 15.0
_PROBE_ERROR_HINTS = (
    "error",
    "invalid",
    "no such file",
    "permission denied",
    "moov atom",
    "not found",
    "failed",
    "timed out",
)


class TaskStatus(str, Enum):
    READY = "ready"
    WARNING = "warning"
    FAILED = "failed"
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    CANCELED = "canceled"


@dataclass
class StreamFileInfo:
    path: str
    size: int
    offset: int
    media_type: str  # "video", "audio", or "unknown"
    stream_desc: str = ""
    duration_sec: Optional[float] = None
    error: str = ""
    codec_name: str = ""


@dataclass
class SourceMetadata:
    raw_title: str = ""
    uploader: str = ""
    bvid: str = ""
    aid: str = ""
    part: str = ""


@dataclass
class MergeTask:
    task_id: str
    group_key: str
    directory: str
    title: str
    raw_files: List[str] = field(default_factory=list)
    video_file: Optional[StreamFileInfo] = None
    audio_file: Optional[StreamFileInfo] = None
    duration_sec: Optional[float] = None
    cover_path: Optional[str] = None
    status: TaskStatus = TaskStatus.READY
    status_message: str = "就绪"
    output_path: Optional[str] = None
    progress: float = 0.0
    video_codec_info: str = ""
    audio_codec_info: str = ""
    source_metadata: Optional[SourceMetadata] = None


class ScanCanceled(Exception):
    """Raised when a scan is canceled because the application is closing."""


class ScanContext:
    """Cancellation token plus the set of ffmpeg probe processes for one scan."""

    def __init__(self) -> None:
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._procs: Set[subprocess.Popen] = set()

    def is_canceled(self) -> bool:
        return self._cancel_event.is_set()

    def register_proc(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)

    def unregister_proc(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    def cancel(self) -> None:
        """Request cancellation and terminate any in-flight probe processes."""
        self._cancel_event.set()
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            terminate_process(proc)


def detect_ftyp_offset(file_path: str) -> Optional[int]:
    """
    Read the first 64 bytes of an .m4s file and locate b'ftyp'.
    Returns max(0, pos - 4) if found, or None if not found.
    """
    try:
        with open(file_path, "rb") as f:
            header = f.read(64)
        pos = header.find(b"ftyp")
        if pos == -1:
            return None
        return max(0, pos - 4)
    except OSError:
        return None


def _parse_duration_seconds(stderr_text: str) -> Optional[float]:
    match = _DURATION_RE.search(stderr_text)
    if not match:
        return None
    hours = int(match.group(1))
    minutes = int(match.group(2))
    seconds = float(match.group(3))
    return hours * 3600.0 + minutes * 60.0 + seconds


def _summarize_probe_error(stderr_text: str) -> str:
    """Pick the most useful error line from an ffmpeg -i probe output."""
    for line in stderr_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if "at least one output file" in low:
            continue
        if any(hint in low for hint in _PROBE_ERROR_HINTS):
            return stripped[:110]
    return ""


def _run_ffmpeg_probe(
    ffmpeg_exe: str,
    input_spec: str,
    is_subfile: bool = True,
    context: Optional[ScanContext] = None,
    timeout: float = _PROBE_TIMEOUT_SEC,
) -> str:
    """
    Run `ffmpeg -i <input>` and return its stderr text.

    The subprocess is registered with ScanContext so it can be terminated on
    application shutdown, and it is polled so cancellation takes effect
    promptly. stderr is redirected to an anonymous temp file, avoiding pipe
    buffer deadlocks while still letting the caller read the probe output.
    """
    cmd = [ffmpeg_exe, "-hide_banner"]
    if is_subfile:
        cmd.extend(["-f", "mp4"])
    cmd.extend(["-i", input_spec])

    err_file = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err_file,
            creationflags=CREATE_NO_WINDOW,
        )
        if context is not None:
            context.register_proc(proc)
        timed_out = False
        try:
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                if context is not None and context.is_canceled():
                    terminate_process(proc)
                    raise ScanCanceled()
                if time.monotonic() >= deadline:
                    timed_out = True
                    terminate_process(proc)
                    break
                time.sleep(0.05)
            err_file.seek(0)
            stderr_text = err_file.read().decode("utf-8", errors="replace")
            if timed_out:
                stderr_text += "\nError: ffmpeg probe timed out"
            return stderr_text
        finally:
            if context is not None:
                context.unregister_proc(proc)
            if proc.poll() is None:
                terminate_process(proc)
    finally:
        err_file.close()


def probe_m4s_stream(
    ffmpeg_exe: str,
    file_path: str,
    offset: int,
    context: Optional[ScanContext] = None,
) -> StreamFileInfo:
    """
    Locate offset first, then probe stream type (Video/Audio) and duration using ffmpeg -i.
    Tries subfile protocol first; falls back to probing a 2MB stripped header slice.
    """
    file_size = os.path.getsize(file_path)
    subfile_input = build_subfile_url(file_path, offset, file_size)

    stderr_text = ""
    probe_errors: List[str] = []
    try:
        stderr_text = _run_ffmpeg_probe(
            ffmpeg_exe, subfile_input, is_subfile=True, context=context
        )
    except ScanCanceled:
        raise
    except Exception as exc:
        probe_errors.append(str(exc))
        stderr_text = ""

    has_video = _VIDEO_STREAM_RE.search(stderr_text)
    has_audio = _AUDIO_STREAM_RE.search(stderr_text)

    # Fallback probe via temporary stripped header slice if subfile didn't yield stream info
    if not has_video and not has_audio:
        tmp_path = None
        try:
            with open(file_path, "rb") as src:
                src.seek(offset)
                sample = src.read(2 * 1024 * 1024)
            if context is not None and context.is_canceled():
                raise ScanCanceled()
            with tempfile.NamedTemporaryFile(delete=False, suffix=".m4s") as tmp:
                tmp_path = tmp.name
                tmp.write(sample)
            stderr_text = _run_ffmpeg_probe(
                ffmpeg_exe, tmp_path, is_subfile=False, context=context
            )
            has_video = _VIDEO_STREAM_RE.search(stderr_text)
            has_audio = _AUDIO_STREAM_RE.search(stderr_text)
        except ScanCanceled:
            raise
        except Exception as exc:
            probe_errors.append(str(exc))
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    duration_sec = _parse_duration_seconds(stderr_text)

    if has_video and not has_audio:
        desc = has_video.group(1).split(",")[0].strip()
        return StreamFileInfo(
            path=file_path,
            size=file_size,
            offset=offset,
            media_type="video",
            stream_desc=desc,
            duration_sec=duration_sec,
            codec_name=normalize_codec_name(desc),
        )
    if has_audio and not has_video:
        desc = has_audio.group(1).split(",")[0].strip()
        return StreamFileInfo(
            path=file_path,
            size=file_size,
            offset=offset,
            media_type="audio",
            stream_desc=desc,
            duration_sec=duration_sec,
            codec_name=normalize_codec_name(desc),
        )

    return StreamFileInfo(
        path=file_path,
        size=file_size,
        offset=offset,
        media_type="unknown",
        stream_desc="",
        duration_sec=duration_sec,
        error=_summarize_probe_error(stderr_text)
        or (probe_errors[-1][:110] if probe_errors else ""),
    )


def extract_title_from_dir(directory: str, fallback_prefix: str) -> str:
    """
    Read videoInfo.json or .videoInfo in the directory, join unique non-empty
    groupTitle / title / part, and apply strict Windows filename sanitization.
    """
    candidates = ("videoInfo.json", ".videoInfo")
    raw_title = ""

    for fname in candidates:
        info_path = os.path.join(directory, fname)
        if not os.path.isfile(info_path):
            continue
        try:
            with open(info_path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                continue

            parts: List[str] = []
            for key in ("groupTitle", "title", "part"):
                val = data.get(key)
                if isinstance(val, str):
                    val = val.strip()
                    if val and not any(val == p for p in parts):
                        parts.append(val)
            if parts:
                raw_title = " - ".join(parts)
                break
        except Exception:
            continue

    if not raw_title:
        raw_title = fallback_prefix.rstrip("-") or "bilibili_video"

    return sanitize_filename(raw_title)


def extract_source_metadata_from_dir(directory: str) -> Optional[SourceMetadata]:
    """Read raw title, uploader/author, BV id, and part from videoInfo.json / .videoInfo."""
    for fname in ("videoInfo.json", ".videoInfo"):
        info_path = os.path.join(directory, fname)
        if not os.path.isfile(info_path):
            continue
        try:
            with open(info_path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                continue

            parts: List[str] = []
            for key in ("groupTitle", "title", "part"):
                val = data.get(key)
                if isinstance(val, str):
                    val = val.strip()
                    if val and not any(val == p for p in parts):
                        parts.append(val)
            raw_title = " - ".join(parts)

            uploader = ""
            for key in ("uname", "upName", "author", "ownerName", "upperName"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    uploader = val.strip()
                    break
            if not uploader:
                for nested_key in ("owner", "up", "upper"):
                    nested = data.get(nested_key)
                    if isinstance(nested, dict):
                        val = nested.get("name") or nested.get("uname")
                        if isinstance(val, str) and val.strip():
                            uploader = val.strip()
                            break

            bvid = ""
            for key in ("bvid", "bvId", "bv_id"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    bvid = val.strip()
                    break

            aid = ""
            for key in ("aid", "avid", "avId"):
                val = data.get(key)
                if val not in (None, ""):
                    aid = str(val).strip()
                    break

            part_val = data.get("part") if isinstance(data.get("part"), str) else ""
            if raw_title or uploader or bvid or aid:
                return SourceMetadata(
                    raw_title=raw_title,
                    uploader=uploader,
                    bvid=bvid,
                    aid=aid,
                    part=part_val.strip(),
                )
        except Exception:
            continue
    return None


def find_cover_in_dir(directory: str) -> Optional[str]:
    """Find image.jpg or group.jpg in the cache directory."""
    for name in ("image.jpg", "group.jpg"):
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            return candidate
    return None


def _extract_group_prefix(filename: str) -> str:
    """
    Extract grouping prefix from filename, e.g. '43383392630-1-30080.m4s' -> '43383392630-1-'.
    If no '-' is present, use stem so it forms a standalone group.
    """
    stem = os.path.splitext(filename)[0]
    if "-" in stem:
        return stem.rsplit("-", 1)[0] + "-"
    return stem


def collect_m4s_files(paths: List[str], context: Optional[ScanContext] = None) -> List[str]:
    """Recursively collect and deduplicate .m4s files from mixed file/directory inputs."""
    found: Dict[str, str] = {}
    for p in paths:
        if context is not None and context.is_canceled():
            raise ScanCanceled()
        if not p:
            continue
        abs_p = os.path.abspath(p)
        if os.path.isfile(abs_p):
            if abs_p.lower().endswith(".m4s"):
                found[os.path.normcase(abs_p)] = abs_p
        elif os.path.isdir(abs_p):
            for root, _, files in os.walk(abs_p):
                if context is not None and context.is_canceled():
                    raise ScanCanceled()
                for fname in files:
                    if fname.lower().endswith(".m4s"):
                        full_p = os.path.join(root, fname)
                        found[os.path.normcase(full_p)] = full_p
    return sorted(found.values())


def _make_task(
    *,
    task_id: str,
    group_key: str,
    directory: str,
    title: str,
    files: List[str],
    cover_path: Optional[str],
    status: TaskStatus,
    message: str,
    video_file: Optional[StreamFileInfo] = None,
    audio_file: Optional[StreamFileInfo] = None,
    duration_sec: Optional[float] = None,
    video_codec_info: str = "",
    audio_codec_info: str = "",
    source_metadata: Optional[SourceMetadata] = None,
) -> MergeTask:
    return MergeTask(
        task_id=task_id,
        group_key=group_key,
        directory=directory,
        title=title,
        raw_files=list(files),
        video_file=video_file,
        audio_file=audio_file,
        duration_sec=duration_sec,
        cover_path=cover_path,
        status=status,
        status_message=message,
        video_codec_info=video_codec_info,
        audio_codec_info=audio_codec_info,
        source_metadata=source_metadata,
    )


def _build_task_for_group(
    *,
    task_id: str,
    prefix: str,
    files: List[str],
    directory: str,
    title: str,
    cover_path: Optional[str],
    ffmpeg_exe: Optional[str],
    ffmpeg_error: str,
    context: ScanContext,
    source_metadata: Optional[SourceMetadata] = None,
) -> MergeTask:
    group_key = f"{directory}::{prefix}"

    def make(status: TaskStatus, message: str, **kwargs) -> MergeTask:
        return _make_task(
            task_id=task_id,
            group_key=group_key,
            directory=directory,
            title=title,
            files=files,
            cover_path=cover_path,
            status=status,
            message=message,
            source_metadata=source_metadata,
            **kwargs,
        )

    # 1. Abnormal group count check (strictly require exactly 2 files)
    if len(files) < 2:
        return make(
            TaskStatus.WARNING,
            f"异常：同组仅检测到 {len(files)} 个流文件，缺少音/视频轨",
        )

    if len(files) > 2:
        return make(
            TaskStatus.WARNING,
            f"异常：同组包含 {len(files)} 个文件，无法自动配对",
        )

    # 2. Check ftyp header and compute offset for both files
    offsets: List[int] = []
    for fpath in files:
        if context.is_canceled():
            raise ScanCanceled()
        off = detect_ftyp_offset(fpath)
        if off is None:
            return make(
                TaskStatus.FAILED,
                f"失败：非有效 MP4/M4S 文件头（未找到 ftyp）：{os.path.basename(fpath)}",
            )
        offsets.append(off)

    if not ffmpeg_exe:
        return make(
            TaskStatus.FAILED,
            f"失败：未找到 FFmpeg 可执行文件{('（' + ffmpeg_error[:60] + '）') if ffmpeg_error else ''}",
        )

    # 3. Probe streams after locating offset
    infos: List[StreamFileInfo] = []
    for fpath, off in zip(files, offsets):
        if context.is_canceled():
            raise ScanCanceled()
        try:
            infos.append(probe_m4s_stream(ffmpeg_exe, fpath, off, context=context))
        except ScanCanceled:
            raise
        except Exception as exc:
            return make(
                TaskStatus.FAILED,
                f"失败：探测流信息出错：{str(exc)[:80]}",
            )

    info_a, info_b = infos

    video_info: Optional[StreamFileInfo] = None
    audio_info: Optional[StreamFileInfo] = None

    if info_a.media_type == "video" and info_b.media_type == "audio":
        video_info, audio_info = info_a, info_b
    elif info_a.media_type == "audio" and info_b.media_type == "video":
        video_info, audio_info = info_b, info_a
    elif info_a.media_type == "video" and info_b.media_type == "video":
        return make(
            TaskStatus.WARNING,
            "异常：同组两个文件均为视频流，缺少音频轨",
        )
    elif info_a.media_type == "audio" and info_b.media_type == "audio":
        return make(
            TaskStatus.WARNING,
            "异常：同组两个文件均为音频流，缺少视频轨",
        )
    else:
        # Never guess by file size: an unconfirmed pair must not be marked READY,
        # otherwise a corrupt/unsupported file is silently exported or mislabeled.
        details: List[str] = []
        for info in (info_a, info_b):
            if info.error:
                reason = info.error
            elif info.media_type == "unknown":
                reason = "流类型无法识别"
            else:
                reason = f"类型={info.media_type}"
            details.append(f"{os.path.basename(info.path)}: {reason}")
        detail = "；".join(details)[:140]
        return make(
            TaskStatus.FAILED,
            f"失败：无法可靠识别音视频流（{detail}）",
        )

    durations = [
        d for d in (video_info.duration_sec, audio_info.duration_sec)
        if d is not None and d > 0
    ]
    duration_sec = max(durations) if durations else None

    return make(
        TaskStatus.READY,
        "就绪",
        video_file=video_info,
        audio_file=audio_info,
        duration_sec=duration_sec,
        video_codec_info=video_info.stream_desc or "Video",
        audio_codec_info=audio_info.stream_desc or "Audio",
    )


def parse_input_paths(
    paths: List[str],
    context: Optional[ScanContext] = None,
) -> List[MergeTask]:
    """
    Scan dropped/selected paths, group .m4s files by (directory, prefix),
    validate group count, verify ftyp header, probe streams, and build MergeTask list.

    Raises ScanCanceled when the supplied context is canceled.
    """
    ctx = context if context is not None else ScanContext()
    m4s_files = collect_m4s_files(paths, ctx)
    if not m4s_files:
        return []

    groups: Dict[Tuple[str, str], List[str]] = {}
    for fpath in m4s_files:
        if ctx.is_canceled():
            raise ScanCanceled()
        directory = os.path.dirname(fpath)
        prefix = _extract_group_prefix(os.path.basename(fpath))
        key = (os.path.normcase(directory), prefix)
        groups.setdefault(key, []).append(fpath)

    ffmpeg_exe: Optional[str] = None
    ffmpeg_error = ""
    try:
        ffmpeg_exe = get_ffmpeg_exe()
    except Exception as exc:
        ffmpeg_exe = None
        ffmpeg_error = str(exc)

    tasks: List[MergeTask] = []
    for (_, prefix), files in groups.items():
        if ctx.is_canceled():
            raise ScanCanceled()
        directory = os.path.dirname(files[0])
        group_key = f"{directory}::{prefix}"
        task_id = f"task_{uuid.uuid4().hex}"
        try:
            title = extract_title_from_dir(directory, prefix)
            cover_path = find_cover_in_dir(directory)
            source_metadata = extract_source_metadata_from_dir(directory)
            task = _build_task_for_group(
                task_id=task_id,
                prefix=prefix,
                files=files,
                directory=directory,
                title=title,
                cover_path=cover_path,
                ffmpeg_exe=ffmpeg_exe,
                ffmpeg_error=ffmpeg_error,
                context=ctx,
                source_metadata=source_metadata,
            )
        except ScanCanceled:
            raise
        except Exception as exc:
            task = _make_task(
                task_id=task_id,
                group_key=group_key,
                directory=directory,
                title=sanitize_filename(prefix.rstrip("-") or "bilibili_video"),
                files=files,
                cover_path=None,
                status=TaskStatus.FAILED,
                message=f"失败：解析异常（{str(exc)[:80]}）",
            )
        tasks.append(task)

    return tasks

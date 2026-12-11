import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple

from core.utils import CREATE_NO_WINDOW, get_ffmpeg_exe, sanitize_filename

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*?\bVideo:\s*([^\r\n]+)")
_AUDIO_STREAM_RE = re.compile(r"Stream\s+#\d+:\d+.*?\bAudio:\s*([^\r\n]+)")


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


def _run_ffmpeg_probe(ffmpeg_exe: str, input_spec: str, is_subfile: bool = True) -> str:
    cmd = [ffmpeg_exe, "-hide_banner"]
    if is_subfile:
        cmd.extend(["-f", "mp4"])
    cmd.extend(["-i", input_spec])
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
        timeout=15,
    )
    return proc.stderr.decode("utf-8", errors="replace")


def probe_m4s_stream(ffmpeg_exe: str, file_path: str, offset: int) -> StreamFileInfo:
    """
    Locate offset first, then probe stream type (Video/Audio) and duration using ffmpeg -i.
    Tries subfile protocol first; falls back to probing a small temp header slice if subfile fails.
    """
    file_size = os.path.getsize(file_path)
    norm_path = file_path.replace("\\", "/")
    subfile_input = f"subfile,,start,{offset},end,{file_size}:{norm_path}"

    stderr_text = ""
    try:
        stderr_text = _run_ffmpeg_probe(ffmpeg_exe, subfile_input, is_subfile=True)
    except Exception:
        stderr_text = ""

    has_video = _VIDEO_STREAM_RE.search(stderr_text)
    has_audio = _AUDIO_STREAM_RE.search(stderr_text)

    # Fallback probe via temporary stripped header slice (first 2MB) if subfile didn't yield stream info
    if not has_video and not has_audio:
        tmp_path = None
        try:
            with open(file_path, "rb") as src:
                src.seek(offset)
                sample = src.read(2 * 1024 * 1024)
            with tempfile.NamedTemporaryFile(delete=False, suffix=".m4s") as tmp:
                tmp.write(sample)
                tmp_path = tmp.name
            stderr_text = _run_ffmpeg_probe(ffmpeg_exe, tmp_path, is_subfile=False)
            has_video = _VIDEO_STREAM_RE.search(stderr_text)
            has_audio = _AUDIO_STREAM_RE.search(stderr_text)
        except Exception:
            pass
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
        )

    return StreamFileInfo(
        path=file_path,
        size=file_size,
        offset=offset,
        media_type="unknown",
        stream_desc="",
        duration_sec=duration_sec,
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
            with open(info_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                continue

            parts: List[str] = []
            for key in ("groupTitle", "title", "part"):
                val = data.get(key)
                if isinstance(val, str):
                    val = val.strip()
                    if val and val not in parts:
                        # Also avoid duplicating if already identical or exact substring of previous
                        if not any(val == p for p in parts):
                            parts.append(val)
            if parts:
                raw_title = " - ".join(parts)
                break
        except Exception:
            continue

    if not raw_title:
        raw_title = fallback_prefix.rstrip("-") or "bilibili_video"

    return sanitize_filename(raw_title)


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


def collect_m4s_files(paths: List[str]) -> List[str]:
    """Recursively collect and deduplicate .m4s files from mixed file/directory inputs."""
    found: Dict[str, str] = {}
    for p in paths:
        if not p:
            continue
        abs_p = os.path.abspath(p)
        if os.path.isfile(abs_p):
            if abs_p.lower().endswith(".m4s"):
                found[os.path.normcase(abs_p)] = abs_p
        elif os.path.isdir(abs_p):
            for root, _, files in os.walk(abs_p):
                for fname in files:
                    if fname.lower().endswith(".m4s"):
                        full_p = os.path.join(root, fname)
                        found[os.path.normcase(full_p)] = full_p
    return sorted(found.values())


def parse_input_paths(paths: List[str]) -> List[MergeTask]:
    """
    Scan dropped/selected paths, group .m4s files by (directory, prefix),
    validate group count, verify ftyp header, probe streams, and build MergeTask list.
    """
    m4s_files = collect_m4s_files(paths)
    if not m4s_files:
        return []

    groups: Dict[Tuple[str, str], List[str]] = {}
    for fpath in m4s_files:
        directory = os.path.dirname(fpath)
        prefix = _extract_group_prefix(os.path.basename(fpath))
        key = (os.path.normcase(directory), prefix)
        groups.setdefault(key, []).append(fpath)

    ffmpeg_exe: Optional[str] = None
    try:
        ffmpeg_exe = get_ffmpeg_exe()
    except FileNotFoundError:
        ffmpeg_exe = None

    tasks: List[MergeTask] = []
    for idx, ((_, prefix), files) in enumerate(groups.items(), start=1):
        directory = os.path.dirname(files[0])
        title = extract_title_from_dir(directory, prefix)
        cover_path = find_cover_in_dir(directory)
        group_key = f"{directory}::{prefix}"
        task_id = f"task_{idx}_{abs(hash(group_key)) % 100000}"

        # 1. Abnormal group count check (strictly require exactly 2 files)
        if len(files) < 2:
            tasks.append(
                MergeTask(
                    task_id=task_id,
                    group_key=group_key,
                    directory=directory,
                    title=title,
                    raw_files=files,
                    cover_path=cover_path,
                    status=TaskStatus.WARNING,
                    status_message=f"异常：同组仅检测到 {len(files)} 个流文件，缺少音/视频轨",
                )
            )
            continue

        if len(files) > 2:
            tasks.append(
                MergeTask(
                    task_id=task_id,
                    group_key=group_key,
                    directory=directory,
                    title=title,
                    raw_files=files,
                    cover_path=cover_path,
                    status=TaskStatus.WARNING,
                    status_message=f"异常：同组包含 {len(files)} 个文件，无法自动配对",
                )
            )
            continue

        # 2. Check ftyp header and compute offset for both files
        offsets: List[int] = []
        ftyp_failed = False
        for fpath in files:
            off = detect_ftyp_offset(fpath)
            if off is None:
                ftyp_failed = True
                break
            offsets.append(off)

        if ftyp_failed:
            tasks.append(
                MergeTask(
                    task_id=task_id,
                    group_key=group_key,
                    directory=directory,
                    title=title,
                    raw_files=files,
                    cover_path=cover_path,
                    status=TaskStatus.FAILED,
                    status_message="失败：非有效 MP4/M4S 文件头（未找到 ftyp）",
                )
            )
            continue

        if not ffmpeg_exe:
            tasks.append(
                MergeTask(
                    task_id=task_id,
                    group_key=group_key,
                    directory=directory,
                    title=title,
                    raw_files=files,
                    cover_path=cover_path,
                    status=TaskStatus.FAILED,
                    status_message="失败：未找到 FFmpeg 可执行文件",
                )
            )
            continue

        # 3. Probe streams after locating offset
        info_a = probe_m4s_stream(ffmpeg_exe, files[0], offsets[0])
        info_b = probe_m4s_stream(ffmpeg_exe, files[1], offsets[1])

        video_info: Optional[StreamFileInfo] = None
        audio_info: Optional[StreamFileInfo] = None

        if info_a.media_type == "video" and info_b.media_type == "audio":
            video_info, audio_info = info_a, info_b
        elif info_a.media_type == "audio" and info_b.media_type == "video":
            video_info, audio_info = info_b, info_a
        elif info_a.media_type == "video" and info_b.media_type == "video":
            tasks.append(
                MergeTask(
                    task_id=task_id,
                    group_key=group_key,
                    directory=directory,
                    title=title,
                    raw_files=files,
                    cover_path=cover_path,
                    status=TaskStatus.WARNING,
                    status_message="异常：同组两个文件均为视频流，缺少音频轨",
                )
            )
            continue
        elif info_a.media_type == "audio" and info_b.media_type == "audio":
            tasks.append(
                MergeTask(
                    task_id=task_id,
                    group_key=group_key,
                    directory=directory,
                    title=title,
                    raw_files=files,
                    cover_path=cover_path,
                    status=TaskStatus.WARNING,
                    status_message="异常：同组两个文件均为音频流，缺少视频轨",
                )
            )
            continue
        else:
            # Fallback only when ffmpeg -i cannot clearly distinguish both
            if info_a.media_type == "video" or info_b.media_type == "audio":
                video_info, audio_info = info_a, info_b
            elif info_b.media_type == "video" or info_a.media_type == "audio":
                video_info, audio_info = info_b, info_a
            else:
                if info_a.size >= info_b.size:
                    video_info, audio_info = info_a, info_b
                else:
                    video_info, audio_info = info_b, info_a

        durations = [d for d in (video_info.duration_sec, audio_info.duration_sec) if d is not None and d > 0]
        duration_sec = max(durations) if durations else None

        tasks.append(
            MergeTask(
                task_id=task_id,
                group_key=group_key,
                directory=directory,
                title=title,
                raw_files=files,
                video_file=video_info,
                audio_file=audio_info,
                duration_sec=duration_sec,
                cover_path=cover_path,
                status=TaskStatus.READY,
                status_message="就绪",
                video_codec_info=video_info.stream_desc or "Video",
                audio_codec_info=audio_info.stream_desc or "Audio",
            )
        )

    return tasks

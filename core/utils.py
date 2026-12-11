import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

# Windows reserved device names (case-insensitive)
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Illegal filename characters on Windows + ASCII control chars
_ILLEGAL_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')

# Creation flag to suppress console window on Windows
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def get_ffmpeg_exe() -> str:
    """Resolve the FFmpeg executable path from imageio-ffmpeg or system PATH."""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    raise FileNotFoundError("未找到可用的 FFmpeg 可执行文件，请检查 imageio-ffmpeg 依赖。")


def get_default_output_dir() -> str:
    """Return the default output directory: <Desktop>/BiliOutput."""
    desktop = Path.home() / "Desktop"
    return str(desktop / "BiliOutput")


def sanitize_filename(name: str, max_length: int = 120, fallback: str = "bilibili_video") -> str:
    """
    Strictly sanitize a filename stem for Windows:
    1. Replace illegal characters (\\/:*?"<>|) and control chars with '_'.
    2. Strip trailing spaces and dots repeatedly.
    3. Prefix '_' if the stem matches a Windows reserved device name.
    4. Truncate to max_length (default 120) to avoid MAX_PATH issues, then re-strip trailing spaces/dots.
    """
    if not name:
        name = fallback

    cleaned = _ILLEGAL_CHARS_RE.sub("_", name).strip()
    cleaned = cleaned.rstrip(" .")

    if not cleaned:
        cleaned = fallback

    # Truncate before reserved-name check, then strip trailing spaces/dots again
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")

    if not cleaned:
        cleaned = fallback

    # Check Windows reserved names (ignoring extension if any)
    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in _WINDOWS_RESERVED_NAMES or cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
        if len(cleaned) > max_length:
            cleaned = cleaned[:max_length].rstrip(" .")

    return cleaned


def get_unique_output_path(output_dir: str, stem: str, ext: str = ".mp4") -> str:
    """
    Generate a non-conflicting output file path in output_dir.
    If <stem><ext> exists, append ' (1)', ' (2)', etc. Never overwrite silently.
    """
    safe_stem = sanitize_filename(stem)
    candidate = os.path.join(output_dir, f"{safe_stem}{ext}")
    if not os.path.exists(candidate):
        return candidate

    index = 1
    while True:
        candidate = os.path.join(output_dir, f"{safe_stem} ({index}){ext}")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def format_duration(seconds: Optional[float]) -> str:
    """Format duration in seconds as HH:MM:SS or MM:SS."""
    if seconds is None or seconds < 0:
        return "--:--"
    total_secs = int(round(seconds))
    hours, rem = divmod(total_secs, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_size(num_bytes: int) -> str:
    """Format byte size into human-readable string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    for unit in ("KB", "MB", "GB"):
        num_bytes_f = num_bytes / 1024.0
        if num_bytes_f < 1024.0 or unit == "GB":
            return f"{num_bytes_f:.1f} {unit}"
        num_bytes = num_bytes_f  # type: ignore[assignment]
    return f"{num_bytes:.1f} GB"

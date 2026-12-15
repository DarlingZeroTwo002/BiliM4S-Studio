import os
import re
import shutil
import subprocess
import threading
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

# Serializes output-name reservation inside one process; O_EXCL handles cross-process races.
_OUTPUT_PATH_LOCK = threading.Lock()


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
    """Return the default output directory: <Desktop>/BiliOutput.

    Uses the Windows known-folder / Qt desktop location so OneDrive- or
    policy-redirected desktops are respected instead of assuming ~/Desktop.
    """
    desktop = ""
    try:
        from PySide6.QtCore import QStandardPaths
        desktop = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DesktopLocation
        ) or ""
    except Exception:
        desktop = ""

    if not desktop:
        desktop = str(Path.home() / "Desktop")

    return os.path.join(desktop, "BiliOutput")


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


def _try_reserve_path(path: str) -> bool:
    """Atomically create an empty placeholder; return False if the path already exists."""
    if os.path.isdir(path):
        return False
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError:
        # Windows raises PermissionError (EACCES) when the candidate is an
        # existing directory; skip it and let the caller try the next suffix.
        if os.path.isdir(path):
            return False
        raise
    else:
        os.close(fd)
        return True


def reserve_unique_output_path(output_dir: str, stem: str, ext: str = ".mp4") -> str:
    """
    Atomically reserve a non-conflicting output path in output_dir.

    The returned path is created as an empty placeholder, so concurrent workers
    and even separate processes cannot pick the same name. Callers are expected
    to replace the placeholder with the finished file (os.replace) or delete it
    on failure. If <stem><ext> exists, appends ' (1)', ' (2)', etc.
    """
    safe_stem = sanitize_filename(stem)
    with _OUTPUT_PATH_LOCK:
        candidate = os.path.join(output_dir, f"{safe_stem}{ext}")
        if _try_reserve_path(candidate):
            return candidate

        index = 1
        while True:
            candidate = os.path.join(output_dir, f"{safe_stem} ({index}){ext}")
            if _try_reserve_path(candidate):
                return candidate
            index += 1


def remove_file(path: Optional[str]) -> None:
    """Best-effort removal of a single file."""
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def terminate_process(proc: subprocess.Popen, timeout: float = 1.5) -> None:
    """Terminate a subprocess, escalating to kill if it does not exit in time."""
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    pass
    except Exception:
        pass


def build_subfile_url(path: str, offset: int, size: int) -> str:
    """
    Build an FFmpeg subfile protocol URL that skips the first `offset` bytes.

    FFmpeg's subfile option syntax requires two commas before the filename
    separator, e.g. `subfile,,start,9,end,14432,,:C:/video.m4s`. Omitting one
    comma makes FFmpeg fail with "Error parsing options string".
    """
    normalized = os.path.abspath(path).replace("\\", "/")
    end = max(0, int(size))
    return f"subfile,,start,{int(offset)},end,{end},,:{normalized}"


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

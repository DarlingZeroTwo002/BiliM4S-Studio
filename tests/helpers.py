import os
import subprocess
import tempfile

from core.utils import CREATE_NO_WINDOW, get_ffmpeg_exe


def run_ffmpeg(args):
    """Run ffmpeg quietly and raise on failure; returns completed process."""
    cmd = [get_ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", *args]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        timeout=60,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr}")
    return proc


def probe_stream_kinds(media_path):
    """Return the raw ffmpeg -i output for a media file."""
    cmd = [
        get_ffmpeg_exe(),
        "-hide_banner",
        "-i",
        media_path,
    ]
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        timeout=30,
    )
    return proc.stderr


def make_obfuscated_pair(directory, prefix="111-1-", duration=2):
    """
    Create a Bilibili-like obfuscated video/audio .m4s pair (9-byte 0x30 prefix).
    Returns (video_path, audio_path).
    """
    with tempfile.TemporaryDirectory() as raw_dir:
        real_video = os.path.join(raw_dir, "video.mp4")
        real_audio = os.path.join(raw_dir, "audio.mp4")

        run_ffmpeg([
            "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=10:duration={duration}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "-an", real_video,
        ])
        run_ffmpeg([
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:a", "aac", "-b:a", "64k",
            "-movflags", "+faststart", "-vn", real_audio,
        ])

        video_path = os.path.join(directory, f"{prefix}30080.m4s")
        audio_path = os.path.join(directory, f"{prefix}30280.m4s")
        for src, dst in ((real_video, video_path), (real_audio, audio_path)):
            with open(src, "rb") as f:
                payload = f.read()
            with open(dst, "wb") as f:
                f.write(b"000000000")
                f.write(payload)

    return video_path, audio_path

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.converter import (
    AudioExportFormat,
    ClipMode,
    ClipPrecision,
    ClipSpec,
    ClipWorker,
    ConversionManager,
)
from core.parser import (
    MergeTask,
    SourceMetadata,
    StreamFileInfo,
    TaskStatus,
    detect_ftyp_offset,
    parse_input_paths,
    probe_m4s_stream,
)
from core.utils import (
    CREATE_NO_WINDOW,
    format_time_filename,
    get_audio_copy_extension,
    get_ffmpeg_exe,
    is_mp4_compatible_audio_codec,
    parse_time_str,
    validate_time_range,
)
from tests.helpers import make_obfuscated_pair, probe_stream_kinds
from ui.main_window import MainWindow
from ui.player_dialog import PlayerDialog


def _make_non_aac_audio_m4s(directory: str, codec: str, prefix: str = "777-1-") -> str:
    """Create an obfuscated fMP4 audio .m4s with a non-AAC codec (e.g. opus or flac)."""
    ffmpeg = get_ffmpeg_exe()
    raw = os.path.join(directory, f"raw_{codec}.mp4")
    enc_args = ["-c:a", "libopus", "-b:a", "96k"] if codec == "opus" else ["-c:a", "flac"]
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            *enc_args, "-movflags", "+frag_keyframe+empty_moov", raw,
        ],
        check=True,
        creationflags=CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    out = os.path.join(directory, f"{prefix}30280.m4s")
    with open(raw, "rb") as src, open(out, "wb") as dst:
        dst.write(b"000000000")
        dst.write(src.read())
    os.remove(raw)
    return out


def _make_longer_obfuscated_pair(directory: str, duration_sec: float = 3.0) -> tuple[str, str]:
    ffmpeg = get_ffmpeg_exe()
    v_raw = os.path.join(directory, "v_long.mp4")
    a_raw = os.path.join(directory, "a_long.mp4")
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi",
            "-i", f"testsrc=size=320x240:rate=25:duration={duration_sec}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", v_raw,
        ],
        check=True,
        creationflags=CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi",
            "-i", f"sine=frequency=523:duration={duration_sec}",
            "-c:a", "aac", a_raw,
        ],
        check=True,
        creationflags=CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    v_m4s = os.path.join(directory, "888-1-30080.m4s")
    a_m4s = os.path.join(directory, "888-1-30280.m4s")
    for src, dst in ((v_raw, v_m4s), (a_raw, a_m4s)):
        with open(src, "rb") as fs, open(dst, "wb") as fd:
            fd.write(b"000000000")
            fd.write(fs.read())
        os.remove(src)
    return v_m4s, a_m4s


class ClipExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src_dir = os.path.join(cls.tmp.name, "src")
        os.makedirs(cls.src_dir)
        cls.video_path, cls.audio_path = _make_longer_obfuscated_pair(cls.src_dir, 3.0)
        with open(os.path.join(cls.src_dir, "videoInfo.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "title": "测试片段标题",
                    "uname": "测试UP主",
                    "bvid": "BV1xx411c7mD",
                },
                f,
                ensure_ascii=False,
            )
        cls.tasks = parse_input_paths([cls.src_dir])
        cls.task = cls.tasks[0]
        cls.ffmpeg = get_ffmpeg_exe()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run_clip(self, task: MergeTask, spec: ClipSpec) -> tuple[bool, str, str]:
        mgr = ConversionManager()
        results = []
        mgr.clip_finished.connect(lambda *args: results.append(args))
        mgr.clip_canceled.connect(lambda jid: results.append((jid, False, "canceled", "")))
        try:
            jid = mgr.start_clip_task(task, spec)
            self.assertIsNotNone(jid)
            deadline = time.monotonic() + 30
            while not results and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.02)
            self.assertTrue(results, "ClipWorker did not finish in time")
            _, ok, msg, out_path = results[0]
            return ok, msg, out_path
        finally:
            mgr.shutdown()

    def test_time_parsing_and_validation(self):
        self.assertAlmostEqual(parse_time_str("00:01:23.450"), 83.45, places=3)
        self.assertAlmostEqual(parse_time_str("01:05.500"), 65.5, places=3)
        with self.assertRaises(ValueError):
            parse_time_str("-1")
        with self.assertRaises(ValueError):
            parse_time_str("00:65:00.000")
        with self.assertRaises(ValueError):
            validate_time_range(2.0, 1.0, 5.0)
        with self.assertRaises(ValueError):
            validate_time_range(0.0, 6.0, 5.0)
        s, e, d = validate_time_range(0.5, 2.0, 5.0)
        self.assertAlmostEqual(d, 1.5, places=3)

    def test_audio_codec_mapping_and_mp4_compatibility(self):
        self.assertEqual(get_audio_copy_extension("aac (LC)"), ".m4a")
        self.assertEqual(get_audio_copy_extension("flac"), ".flac")
        self.assertEqual(get_audio_copy_extension("opus"), ".opus")
        self.assertEqual(get_audio_copy_extension("mp3"), ".mp3")
        self.assertEqual(get_audio_copy_extension("eac3"), ".eac3")
        self.assertEqual(get_audio_copy_extension("unknown_xyz"), ".mka")
        self.assertTrue(is_mp4_compatible_audio_codec("aac (LC)"))
        self.assertFalse(is_mp4_compatible_audio_codec("opus"))
        self.assertFalse(is_mp4_compatible_audio_codec("flac"))

    def test_mode_video_only_lossless_and_accurate(self):
        vdir = os.path.join(self.tmp.name, "out_video_only")
        for precision in (ClipPrecision.FAST_LOSSLESS, ClipPrecision.FRAME_ACCURATE):
            spec = ClipSpec(
                mode=ClipMode.VIDEO_ONLY,
                start_sec=0.5,
                end_sec=2.0,
                precision=precision,
                video_output_dir=vdir,
                preserve_metadata=True,
            )
            ok, msg, out_path = self._run_clip(self.task, spec)
            self.assertTrue(ok, msg)
            self.assertTrue(out_path.startswith(vdir))
            self.assertTrue(out_path.endswith(".mp4"))
            kinds = probe_stream_kinds(out_path)
            self.assertIn("Video:", kinds)
            self.assertNotIn("Audio:", kinds)

    def test_mode_audio_only_copy_mp3_wav_and_short_afade(self):
        adir = os.path.join(self.tmp.name, "out_audio_only")
        # 1. Copy AAC -> .m4a
        ok, msg, out_copy = self._run_clip(
            self.task,
            ClipSpec(
                mode=ClipMode.AUDIO_ONLY,
                start_sec=0.2,
                end_sec=1.2,
                audio_format=AudioExportFormat.COPY,
                audio_output_dir=adir,
            ),
        )
        self.assertTrue(ok, msg)
        self.assertTrue(out_copy.endswith(".m4a"))
        self.assertNotIn("Video:", probe_stream_kinds(out_copy))

        # 2. MP3 with < 1s duration and afade=0.5s (clamped to duration/2)
        ok, msg, out_mp3 = self._run_clip(
            self.task,
            ClipSpec(
                mode=ClipMode.AUDIO_ONLY,
                start_sec=0.5,
                end_sec=1.1,  # 0.6s < 1.0s
                audio_format=AudioExportFormat.MP3,
                fade_enabled=True,
                fade_sec=0.5,
                audio_output_dir=adir,
            ),
        )
        self.assertTrue(ok, msg)
        self.assertTrue(out_mp3.endswith(".mp3"))
        self.assertIn("Audio:", probe_stream_kinds(out_mp3))

        # 3. WAV with preserve_metadata=True (must skip incompatible tags cleanly) and credit file
        ok, msg, out_wav = self._run_clip(
            self.task,
            ClipSpec(
                mode=ClipMode.AUDIO_ONLY,
                start_sec=0.5,
                end_sec=1.2,
                audio_format=AudioExportFormat.WAV,
                fade_enabled=True,
                fade_sec=0.5,
                audio_output_dir=adir,
                preserve_metadata=True,
                write_credit_file=True,
            ),
        )
        self.assertTrue(ok, msg)
        self.assertTrue(out_wav.endswith(".wav"))
        credit_path = os.path.splitext(out_wav)[0] + "_credit.txt"
        self.assertTrue(os.path.isfile(credit_path))
        with open(credit_path, "r", encoding="utf-8") as cf:
            credit_text = cf.read()
        self.assertIn("测试UP主", credit_text)
        self.assertIn("BV1xx411c7mD", credit_text)

    def test_mode_both_lossless_accurate_and_duplicate_avoidance(self):
        vdir = os.path.join(self.tmp.name, "out_both")
        # Lossless both + duplicate name reservation
        paths = []
        for _ in range(2):
            ok, msg, out_path = self._run_clip(
                self.task,
                ClipSpec(
                    mode=ClipMode.BOTH,
                    start_sec=0.5,
                    end_sec=2.0,
                    precision=ClipPrecision.FAST_LOSSLESS,
                    video_output_dir=vdir,
                ),
            )
            self.assertTrue(ok, msg)
            kinds = probe_stream_kinds(out_path)
            self.assertIn("Video:", kinds)
            self.assertIn("Audio:", kinds)
            paths.append(out_path)
        self.assertEqual(len(set(paths)), 2)
        self.assertIn(" (1).mp4", os.path.basename(paths[1]))

        # Frame-accurate both with short < 1s afade
        ok, msg, out_acc = self._run_clip(
            self.task,
            ClipSpec(
                mode=ClipMode.BOTH,
                start_sec=0.4,
                end_sec=1.0,  # 0.6s < 1.0s
                precision=ClipPrecision.FRAME_ACCURATE,
                fade_enabled=True,
                fade_sec=0.5,
                video_output_dir=vdir,
            ),
        )
        self.assertTrue(ok, msg)
        kinds = probe_stream_kinds(out_acc)
        self.assertIn("Video:", kinds)
        self.assertIn("Audio:", kinds)

    def test_non_aac_opus_audio_extension_and_mp4_fallback(self):
        non_aac_dir = os.path.join(self.tmp.name, "non_aac")
        os.makedirs(non_aac_dir)
        opus_m4s = _make_non_aac_audio_m4s(non_aac_dir, "opus", prefix="901-1-")
        opus_info = probe_m4s_stream(self.ffmpeg, opus_m4s, detect_ftyp_offset(opus_m4s))
        self.assertEqual(opus_info.codec_name, "opus")

        opus_task = MergeTask(
            task_id="task-opus",
            group_key=f"{non_aac_dir}::901-1-",
            directory=non_aac_dir,
            title="Opus测试",
            raw_files=[self.video_path, opus_m4s],
            video_file=self.task.video_file,
            audio_file=opus_info,
            duration_sec=2.0,
            status=TaskStatus.READY,
            source_metadata=SourceMetadata(raw_title="Opus测试"),
        )

        # Audio-only copy must choose .opus, not .m4a
        adir = os.path.join(self.tmp.name, "opus_audio_out")
        ok, msg, out_opus = self._run_clip(
            opus_task,
            ClipSpec(
                mode=ClipMode.AUDIO_ONLY,
                start_sec=0.0,
                end_sec=1.0,
                audio_format=AudioExportFormat.COPY,
                audio_output_dir=adir,
            ),
        )
        self.assertTrue(ok, msg)
        self.assertTrue(out_opus.endswith(".opus"), out_opus)

        # BOTH lossless with opus must fall back audio track to AAC 192k inside MP4
        vdir = os.path.join(self.tmp.name, "opus_both_out")
        ok, msg, out_mp4 = self._run_clip(
            opus_task,
            ClipSpec(
                mode=ClipMode.BOTH,
                start_sec=0.0,
                end_sec=1.0,
                precision=ClipPrecision.FAST_LOSSLESS,
                video_output_dir=vdir,
            ),
        )
        self.assertTrue(ok, msg)
        self.assertIn("AAC", msg)
        kinds = probe_stream_kinds(out_mp4)
        self.assertIn("Video:", kinds)
        self.assertIn("Audio:", kinds)

    def test_clip_cancel_cleans_part_and_temp_files(self):
        vdir = os.path.join(self.tmp.name, "cancel_out")
        os.makedirs(vdir, exist_ok=True)
        mgr = ConversionManager()
        started = threading.Event()
        canceled = []

        def fake_extract(**kwargs):
            with open(kwargs["output_path"], "wb") as f:
                f.write(b"partial")
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".m4s")
            tmp_path = tmp.name
            tmp.close()
            kwargs["register_temp_fn"](tmp_path)
            started.set()
            deadline = time.monotonic() + 5
            while not kwargs["is_canceled_fn"]() and time.monotonic() < deadline:
                time.sleep(0.01)
            return -1, "canceled"

        mgr.clip_canceled.connect(lambda jid: canceled.append(jid))
        try:
            with mock.patch("core.converter._extract_clip", side_effect=fake_extract):
                jid = mgr.start_clip_task(
                    self.task,
                    ClipSpec(
                        mode=ClipMode.BOTH,
                        start_sec=0.0,
                        end_sec=1.5,
                        video_output_dir=vdir,
                    ),
                )
                self.assertTrue(started.wait(3))
                mgr.cancel_clip_task(jid)
                deadline = time.monotonic() + 5
                while not canceled and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.01)
            self.assertEqual(canceled, [jid])
            self.assertEqual(os.listdir(vdir), [])
            self.assertFalse(mgr._temp_files)
        finally:
            mgr.shutdown()

    def test_ui_modes_and_player_io_linkage(self):
        win = MainWindow()
        try:
            win._on_paths_parsed([self.task])

            # Mode 1: Video-Only disables audio dir & afade
            win.radio_video_only.setChecked(True)
            self.assertTrue(win.video_dir_edit.isEnabled())
            self.assertFalse(win.audio_dir_edit.isEnabled())
            self.assertFalse(win.chk_afade.isEnabled())

            # Mode 2: Audio-Only disables video dir; MP3 enables afade
            win.radio_audio_only.setChecked(True)
            self.assertFalse(win.video_dir_edit.isEnabled())
            self.assertTrue(win.audio_dir_edit.isEnabled())
            win.audio_format_combo.setCurrentIndex(1)  # MP3
            self.assertTrue(win.chk_afade.isEnabled())
            win.audio_format_combo.setCurrentIndex(0)  # COPY
            self.assertFalse(win.chk_afade.isEnabled())

            # Mode 3: Both disables audio dir; accurate enables afade
            win.radio_both.setChecked(True)
            self.assertTrue(win.video_dir_edit.isEnabled())
            self.assertFalse(win.audio_dir_edit.isEnabled())
            win.radio_accurate.setChecked(True)
            self.assertTrue(win.chk_afade.isEnabled())

            # PlayerDialog I/O shortcuts & linkage
            preview_mp4 = os.path.join(self.tmp.name, "player_test.mp4")
            subprocess.run(
                [
                    self.ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=2",
                    "-c:v", "libx264", preview_mp4,
                ],
                check=True,
                creationflags=CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dlg = PlayerDialog(self.task.title, preview_mp4, win, task_id=self.task.task_id)
            dlg.range_selected.connect(win._on_player_range_selected)
            dlg._mark_in_sec = 0.25
            dlg._mark_out_sec = 1.75
            dlg._refresh_range_display()
            self.assertTrue(dlg.apply_range_btn.isEnabled())
            dlg._apply_range_to_panel()
            self.assertEqual(win.clip_start_edit.text(), "00:00:00.250")
            self.assertEqual(win.clip_end_edit.text(), "00:00:01.750")
            self.assertEqual(win.tabs.currentIndex(), 1)
            dlg.close()
            self.app.processEvents()
        finally:
            win.close()
            self.app.processEvents()
            time.sleep(0.1)
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()

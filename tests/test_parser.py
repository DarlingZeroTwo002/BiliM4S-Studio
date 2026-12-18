import json
import os
import shutil
import tempfile
import unittest

from core.parser import (
    ScanCanceled,
    ScanContext,
    TaskStatus,
    _extract_group_prefix,
    detect_ftyp_offset,
    parse_input_paths,
    probe_m4s_stream,
)
from core.utils import get_ffmpeg_exe
from tests.helpers import make_obfuscated_pair


class ParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cache_dir = cls.tmp.name
        cls.video_path, cls.audio_path = make_obfuscated_pair(cls.cache_dir)
        with open(os.path.join(cls.cache_dir, "videoInfo.json"), "w", encoding="utf-8") as f:
            json.dump({"groupTitle": "合集", "title": "标题", "part": "P1"}, f, ensure_ascii=False)
        cls.ffmpeg = get_ffmpeg_exe()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_detect_ftyp_offset_skips_nine_byte_prefix(self):
        self.assertEqual(detect_ftyp_offset(self.video_path), 9)
        self.assertEqual(detect_ftyp_offset(self.audio_path), 9)

    def test_probe_identifies_video_and_audio_without_size_heuristic(self):
        v = probe_m4s_stream(self.ffmpeg, self.video_path, 9)
        a = probe_m4s_stream(self.ffmpeg, self.audio_path, 9)
        self.assertEqual(v.media_type, "video")
        self.assertIn("h264", v.stream_desc.lower())
        self.assertGreater(v.duration_sec or 0, 0)
        self.assertEqual(a.media_type, "audio")
        self.assertIn("aac", a.stream_desc.lower())
        self.assertGreater(a.duration_sec or 0, 0)

    def test_parse_pairs_by_stream_type_and_reads_title(self):
        tasks = parse_input_paths([self.cache_dir])
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task.status, TaskStatus.READY)
        self.assertEqual(task.title, "合集 - 标题 - P1")
        self.assertIsNotNone(task.video_file)
        self.assertIsNotNone(task.audio_file)
        self.assertEqual(task.video_file.path, self.video_path)
        self.assertEqual(task.audio_file.path, self.audio_path)
        self.assertGreater(task.duration_sec or 0, 0)

    def test_task_ids_are_unique_across_scans(self):
        tasks1 = parse_input_paths([self.cache_dir])
        tasks2 = parse_input_paths([self.cache_dir])
        self.assertNotEqual(tasks1[0].task_id, tasks2[0].task_id)

    def test_single_file_is_warning(self):
        tasks = parse_input_paths([self.audio_path])
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].status, TaskStatus.WARNING)
        self.assertIn("缺少音/视频轨", tasks[0].status_message)

    def test_two_audio_files_are_warning(self):
        with tempfile.TemporaryDirectory() as d:
            shutil.copyfile(self.audio_path, os.path.join(d, "222-1-30280.m4s"))
            shutil.copyfile(self.audio_path, os.path.join(d, "222-1-30281.m4s"))
            tasks = parse_input_paths([d])
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0].status, TaskStatus.WARNING)
            self.assertIn("均为音频流", tasks[0].status_message)

    def test_invalid_ftyp_is_failed(self):
        with tempfile.TemporaryDirectory() as d:
            shutil.copyfile(self.video_path, os.path.join(d, "333-1-30080.m4s"))
            with open(os.path.join(d, "333-1-30280.m4s"), "wb") as f:
                f.write(b"not a valid mp4 file")
            tasks = parse_input_paths([d])
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0].status, TaskStatus.FAILED)
            self.assertIn("ftyp", tasks[0].status_message)

    def test_canceled_context_aborts_scan(self):
        ctx = ScanContext()
        ctx.cancel()
        with self.assertRaises(ScanCanceled):
            parse_input_paths([self.cache_dir], ctx)

    def test_group_prefix(self):
        self.assertEqual(_extract_group_prefix("43383392630-1-30080.m4s"), "43383392630-1-")
        self.assertEqual(_extract_group_prefix("standalone.m4s"), "standalone")


if __name__ == "__main__":
    unittest.main()

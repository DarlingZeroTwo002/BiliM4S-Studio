import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from core.utils import (
    build_subfile_url,
    format_duration,
    format_size,
    get_default_output_dir,
    reserve_unique_output_path,
    sanitize_filename,
)


class SubfileUrlTests(unittest.TestCase):
    def test_url_has_required_double_comma_before_path(self):
        url = build_subfile_url(r"C:\cache\111-1-30080.m4s", 9, 12345)
        self.assertEqual(url, "subfile,,start,9,end,12345,,:C:/cache/111-1-30080.m4s")

    def test_url_uses_absolute_path(self):
        url = build_subfile_url("relative.m4s", 0, 10)
        self.assertIn(",,:", url)
        self.assertIn(os.path.abspath("relative.m4s").replace("\\", "/"), url)


class SanitizeTests(unittest.TestCase):
    def test_illegal_chars_replaced(self):
        self.assertEqual(sanitize_filename('a\\b/c:d*e?f"g<h>i|j'), "a_b_c_d_e_f_g_h_i_j")

    def test_trailing_space_and_dots_removed(self):
        self.assertEqual(sanitize_filename("title . . "), "title")

    def test_reserved_device_names_prefixed(self):
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("aux.txt"), "_aux.txt")
        self.assertEqual(sanitize_filename("LPT1"), "_LPT1")

    def test_truncation_keeps_length_limit(self):
        result = sanitize_filename("x" * 300)
        self.assertEqual(len(result), 120)

    def test_empty_falls_back(self):
        self.assertEqual(sanitize_filename("   "), "bilibili_video")


class ReserveOutputPathTests(unittest.TestCase):
    def test_sequential_reservation(self):
        with tempfile.TemporaryDirectory() as d:
            first = reserve_unique_output_path(d, "视频")
            second = reserve_unique_output_path(d, "视频")
            third = reserve_unique_output_path(d, "视频")
            self.assertEqual(os.path.basename(first), "视频.mp4")
            self.assertEqual(os.path.basename(second), "视频 (1).mp4")
            self.assertEqual(os.path.basename(third), "视频 (2).mp4")
            for path in (first, second, third):
                self.assertTrue(os.path.isfile(path))

    def test_concurrent_reservation_never_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            with ThreadPoolExecutor(max_workers=8) as pool:
                paths = list(pool.map(lambda _: reserve_unique_output_path(d, "同名"), range(16)))
            self.assertEqual(len(set(paths)), 16)
            self.assertEqual(sorted(os.listdir(d)), sorted(os.path.basename(p) for p in paths))

    def test_directory_with_same_name_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "视频.mp4"))
            path = reserve_unique_output_path(d, "视频")
            self.assertEqual(os.path.basename(path), "视频 (1).mp4")
            self.assertTrue(os.path.isfile(path))


class DefaultOutputDirTests(unittest.TestCase):
    def test_default_dir_is_bilioutput(self):
        path = get_default_output_dir()
        self.assertTrue(os.path.isabs(path))
        self.assertEqual(os.path.basename(path), "BiliOutput")


class FormatTests(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(format_duration(None), "--:--")
        self.assertEqual(format_duration(59.6), "01:00")
        self.assertEqual(format_duration(3661), "01:01:01")

    def test_size(self):
        self.assertEqual(format_size(512), "512 B")
        self.assertEqual(format_size(1536), "1.5 KB")
        self.assertEqual(format_size(1024 * 1024), "1.0 MB")


if __name__ == "__main__":
    unittest.main()

import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication

from core.converter import (
    ConversionManager,
    MergeWorker,
    PreviewWorker,
    _mux_streams_lossless,
    _should_fallback_to_temp,
    _short_error,
    get_preview_cache_path,
    get_preview_dir,
)
from core.parser import (
    MergeTask,
    StreamFileInfo,
    TaskStatus,
    detect_ftyp_offset,
    probe_m4s_stream,
)
from core.utils import get_ffmpeg_exe, remove_file, terminate_process
from tests.helpers import make_obfuscated_pair, probe_stream_kinds


class FakeManager:
    """Manager double exposing the interface used by workers and _mux_streams_lossless."""

    def __init__(self):
        self._lock = threading.Lock()
        self.processes = {}
        self.temp_files = set()
        self.unregistered = []
        self.shutting_down = False

    def is_shutting_down(self):
        return self.shutting_down

    def register_process(self, key, proc):
        with self._lock:
            self.processes[key] = proc

    def unregister_process(self, key, proc):
        with self._lock:
            if self.processes.get(key) is proc:
                self.processes.pop(key, None)

    def terminate_process(self, proc):
        terminate_process(proc)

    def register_temp_file(self, path):
        with self._lock:
            self.temp_files.add(path)

    def remove_temp_file(self, path):
        with self._lock:
            self.temp_files.discard(path)
        remove_file(path)

    def unregister_worker(self, task_id, worker):
        with self._lock:
            self.unregistered.append(("merge", task_id))

    def unregister_preview_worker(self, task_id, worker):
        with self._lock:
            self.unregistered.append(("preview", task_id))


class ConverterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out_dir = os.path.join(cls.tmp.name, "out")
        os.makedirs(cls.out_dir)
        cls.src_dir = os.path.join(cls.tmp.name, "src")
        os.makedirs(cls.src_dir)
        cls.video_path, cls.audio_path = make_obfuscated_pair(cls.src_dir)
        cls.ffmpeg = get_ffmpeg_exe()
        cls.video_info = probe_m4s_stream(
            cls.ffmpeg, cls.video_path, detect_ftyp_offset(cls.video_path)
        )
        cls.audio_info = probe_m4s_stream(
            cls.ffmpeg, cls.audio_path, detect_ftyp_offset(cls.audio_path)
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _task(self, task_id="task-1", title="测试标题"):
        return MergeTask(
            task_id=task_id,
            group_key=f"{self.src_dir}::111-1-",
            directory=self.src_dir,
            title=title,
            raw_files=[self.video_path, self.audio_path],
            video_file=self.video_info,
            audio_file=self.audio_info,
            duration_sec=self.video_info.duration_sec,
            status=TaskStatus.READY,
        )

    # -- helper tests -----------------------------------------------------

    def test_should_fallback_only_for_subfile_protocol_errors(self):
        self.assertTrue(_should_fallback_to_temp("Unknown protocol 'subfile'"))
        self.assertTrue(_should_fallback_to_temp("Protocol 'subfile' not found"))
        self.assertTrue(_should_fallback_to_temp("Error parsing options string ..."))
        self.assertFalse(_should_fallback_to_temp("Conversion failed!"))
        self.assertFalse(_should_fallback_to_temp("Invalid data found when processing input"))
        # FFmpeg echoes the subfile URL for ordinary input-open failures; those
        # are not protocol errors and must not trigger full-stream temp copies.
        self.assertFalse(
            _should_fallback_to_temp(
                "Error opening input file subfile,,start,9,end,10,,:C:/x.m4s.\n"
                "Error opening input files: Invalid data found when processing input"
            )
        )
        self.assertFalse(
            _should_fallback_to_temp(
                "Error opening input file subfile,,start,9,end,10,,:C:/x.m4s: "
                "No such file or directory"
            )
        )
        self.assertFalse(_should_fallback_to_temp(""))

    def test_short_error_skips_generic_trailing_line(self):
        err = "Invalid data found when processing input\nConversion failed!"
        self.assertIn("Invalid data", _short_error(err, 1))

    # -- mux pipeline -----------------------------------------------------

    def test_mux_uses_subfile_without_fallback(self):
        manager = FakeManager()
        out = os.path.join(self.out_dir, "mux_subfile.mp4")
        progress = []
        rc, err = _mux_streams_lossless(
            ffmpeg_exe=self.ffmpeg,
            video=self.video_info,
            audio=self.audio_info,
            output_path=out,
            duration_sec=self.video_info.duration_sec,
            process_key="t1",
            manager=manager,
            is_canceled_fn=lambda: False,
            register_temp_fn=manager.register_temp_file,
            on_progress=lambda pct, msg: progress.append((pct, msg)),
        )
        self.assertEqual(rc, 0, err)
        self.assertTrue(os.path.isfile(out))
        self.assertFalse(any("回退" in msg for _, msg in progress), progress)
        self.assertTrue(any("混流中" in msg for _, msg in progress), progress)
        kinds = probe_stream_kinds(out)
        self.assertIn("Video:", kinds)
        self.assertIn("Audio:", kinds)
        self.assertFalse(manager.temp_files)

    def test_mux_falls_back_when_subfile_protocol_fails(self):
        manager = FakeManager()
        out = os.path.join(self.out_dir, "mux_fallback.mp4")
        progress = []
        try:
            with mock.patch("core.converter.build_subfile_url", return_value="subfile,,start,0,end,0:broken"):
                rc, err = _mux_streams_lossless(
                    ffmpeg_exe=self.ffmpeg,
                    video=self.video_info,
                    audio=self.audio_info,
                    output_path=out,
                    duration_sec=self.video_info.duration_sec,
                    process_key="t2",
                    manager=manager,
                    is_canceled_fn=lambda: False,
                    register_temp_fn=manager.register_temp_file,
                    on_progress=lambda pct, msg: progress.append((pct, msg)),
                )
            self.assertEqual(rc, 0, err)
            self.assertTrue(os.path.isfile(out))
            self.assertTrue(any("回退" in msg for _, msg in progress), progress)
            kinds = probe_stream_kinds(out)
            self.assertIn("Video:", kinds)
            self.assertIn("Audio:", kinds)
        finally:
            for path in list(manager.temp_files):
                manager.remove_temp_file(path)

    def test_mux_corrupt_input_does_not_fallback(self):
        manager = FakeManager()
        corrupt_path = os.path.join(self.tmp.name, "corrupt-input.m4s")
        with open(corrupt_path, "wb") as f:
            f.write(b"this is not a valid mp4 stream")
        corrupt = StreamFileInfo(
            path=corrupt_path,
            size=os.path.getsize(corrupt_path),
            offset=0,
            media_type="video",
        )
        out = os.path.join(self.out_dir, "mux_corrupt.mp4")
        progress = []
        rc, err = _mux_streams_lossless(
            ffmpeg_exe=self.ffmpeg,
            video=corrupt,
            audio=self.audio_info,
            output_path=out,
            duration_sec=self.video_info.duration_sec,
            process_key="t-corrupt",
            manager=manager,
            is_canceled_fn=lambda: False,
            register_temp_fn=manager.register_temp_file,
            on_progress=lambda pct, msg: progress.append((pct, msg)),
        )
        self.assertNotEqual(rc, 0)
        self.assertFalse(any("回退" in msg for _, msg in progress), progress)
        self.assertFalse(manager.temp_files)
        self.assertFalse(os.path.exists(out))

    def test_mux_missing_source_reports_friendly_error(self):
        manager = FakeManager()
        missing = StreamFileInfo(
            path=os.path.join(self.tmp.name, "missing-source.m4s"),
            size=100,
            offset=0,
            media_type="video",
        )
        out = os.path.join(self.out_dir, "mux_missing.mp4")
        progress = []
        rc, err = _mux_streams_lossless(
            ffmpeg_exe=self.ffmpeg,
            video=missing,
            audio=self.audio_info,
            output_path=out,
            duration_sec=self.video_info.duration_sec,
            process_key="t-missing",
            manager=manager,
            is_canceled_fn=lambda: False,
            register_temp_fn=manager.register_temp_file,
            on_progress=lambda pct, msg: progress.append((pct, msg)),
        )
        self.assertNotEqual(rc, 0)
        self.assertIn("源文件不存在", err)
        self.assertEqual(progress, [])
        self.assertFalse(manager.temp_files)
        self.assertFalse(os.path.exists(out))

    # -- merge worker -----------------------------------------------------

    def test_merge_worker_creates_unique_names_for_same_title(self):
        manager = FakeManager()
        task = self._task(task_id="task-shared", title="同一标题")
        paths = []
        for _ in range(2):
            results = []
            worker = MergeWorker(task, self.out_dir, manager)
            worker.signals.finished.connect(lambda *args: results.append(args))
            worker.run()
            self.assertEqual(len(results), 1)
            task_id, ok, message, output_path = results[0]
            self.assertTrue(ok, message)
            self.assertEqual(task_id, "task-shared")
            self.assertTrue(os.path.isfile(output_path))
            paths.append(output_path)
        self.assertEqual(len(set(paths)), 2)
        self.assertEqual(
            sorted(os.path.basename(p) for p in paths),
            ["同一标题 (1).mp4", "同一标题.mp4"],
        )
        self.assertEqual(manager.unregistered.count(("merge", "task-shared")), 2)
        # No temp part files should remain in the output directory.
        self.assertEqual(
            [f for f in os.listdir(self.out_dir) if f.endswith(".part.mp4")], []
        )

    def test_merge_worker_canceled_before_start_unregisters(self):
        manager = FakeManager()
        worker = MergeWorker(self._task(task_id="task-cancel"), self.out_dir, manager)
        events = []
        worker.signals.canceled.connect(lambda tid: events.append(("canceled", tid)))
        worker.signals.finished.connect(lambda *args: events.append(("finished", args)))
        worker.cancel()
        worker.run()
        self.assertEqual(events, [("canceled", "task-cancel")])
        self.assertIn(("merge", "task-cancel"), manager.unregistered)

    def test_merge_worker_failure_leaves_no_partial_files(self):
        manager = FakeManager()
        bad_video = StreamFileInfo(
            path=os.path.join(self.src_dir, "does-not-exist.m4s"),
            size=100,
            offset=0,
            media_type="video",
        )
        bad_audio = StreamFileInfo(
            path=os.path.join(self.src_dir, "does-not-exist-2.m4s"),
            size=100,
            offset=0,
            media_type="audio",
        )
        task = MergeTask(
            task_id="task-fail",
            group_key="g-fail",
            directory=self.src_dir,
            title="失败标题",
            video_file=bad_video,
            audio_file=bad_audio,
        )
        results = []
        worker = MergeWorker(task, self.out_dir, manager)
        worker.signals.finished.connect(lambda *args: results.append(args))
        worker.run()
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0][1])
        self.assertTrue(results[0][2].startswith("失败："))
        self.assertIn(("merge", "task-fail"), manager.unregistered)
        self.assertEqual(
            [f for f in os.listdir(self.out_dir) if "失败标题" in f], []
        )
        self.assertEqual(
            [f for f in os.listdir(self.out_dir) if f.endswith(".part.mp4")], []
        )

    def test_merge_worker_running_cancel_cleans_temp_outputs(self):
        manager = FakeManager()
        worker = MergeWorker(self._task(task_id="task-cancel-running"), self.out_dir, manager)
        started = threading.Event()
        results = []

        def fake_mux(**kwargs):
            # Create a partial output plus a registered temp file, then wait for cancel.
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

        worker.signals.canceled.connect(lambda tid: results.append(tid))
        with mock.patch("core.converter._mux_streams_lossless", side_effect=fake_mux):
            thread = threading.Thread(target=worker.run)
            thread.start()
            self.assertTrue(started.wait(3))
            worker.cancel()
            thread.join(5)
        self.app.processEvents()
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, ["task-cancel-running"])
        self.assertIn(("merge", "task-cancel-running"), manager.unregistered)
        self.assertFalse(manager.temp_files)
        self.assertEqual(
            [f for f in os.listdir(self.out_dir) if f.endswith(".part.mp4")], []
        )

    def test_concurrent_merge_workers_same_title_do_not_overwrite(self):
        manager = FakeManager()
        results = []
        results_lock = threading.Lock()
        workers = []
        for i in range(2):
            worker = MergeWorker(
                self._task(task_id=f"task-concurrent-{i}", title="并发同名"),
                self.out_dir,
                manager,
            )

            def collect(task_id, ok, message, output_path, results=results, lock=results_lock):
                with lock:
                    results.append((task_id, ok, message, output_path))

            worker.signals.finished.connect(collect)
            workers.append(worker)

        threads = [threading.Thread(target=w.run) for w in workers]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.app.processEvents()
        self.assertTrue(all(not t.is_alive() for t in threads))
        self.assertEqual(len(results), 2, results)
        self.assertTrue(all(ok for _, ok, _, _ in results), results)
        outputs = [path for _, _, _, path in results]
        self.assertEqual(len(set(outputs)), 2)
        self.assertTrue(all(os.path.isfile(p) for p in outputs))
        self.assertEqual(
            sorted(os.path.basename(p) for p in outputs),
            ["并发同名 (1).mp4", "并发同名.mp4"],
        )
        for path in outputs:
            kinds = probe_stream_kinds(path)
            self.assertIn("Video:", kinds)
            self.assertIn("Audio:", kinds)
        self.assertEqual(
            [f for f in os.listdir(self.out_dir) if f.endswith(".part.mp4")], []
        )

    def test_queued_task_cancel_is_immediate(self):
        manager = ConversionManager()
        manager.thread_pool.setMaxThreadCount(1)
        out_dir = os.path.join(self.tmp.name, "queue_out")
        release = threading.Event()
        started = threading.Event()
        calls = []

        def fake_mux(**kwargs):
            calls.append(kwargs["process_key"])
            started.set()
            release.wait(5)
            with open(kwargs["output_path"], "wb") as f:
                f.write(b"video")
            return 0, ""

        task_a = self._task(task_id="task-queue-a", title="队列A")
        task_b = self._task(task_id="task-queue-b", title="队列B")
        finished = []
        canceled = []
        manager.task_finished.connect(lambda *args: finished.append(args))
        manager.task_canceled.connect(lambda tid: canceled.append(tid))
        try:
            with mock.patch("core.converter._mux_streams_lossless", side_effect=fake_mux):
                self.assertTrue(manager.start_task(task_a, out_dir))
                self.assertTrue(manager.start_task(task_b, out_dir))
                self.assertTrue(started.wait(3))
                self.assertIn("task-queue-b", manager._pending)
                manager.cancel_task("task-queue-b")
                self.assertEqual(canceled, ["task-queue-b"])
                self.assertNotIn("task-queue-b", manager._workers)
                self.assertNotIn("task-queue-b", manager._pending)
                release.set()
                end = time.monotonic() + 10
                while time.monotonic() < end:
                    self.app.processEvents()
                    if any(args[0] == "task-queue-a" for args in finished):
                        break
                    time.sleep(0.02)
                self.app.processEvents()
            self.assertTrue(
                any(args[0] == "task-queue-a" and args[1] for args in finished), finished
            )
            self.assertEqual(calls, ["task-queue-a"])
            self.assertEqual(canceled, ["task-queue-b"])
        finally:
            release.set()
            manager.shutdown()

    # -- preview worker ---------------------------------------------------

    def test_preview_worker_creates_cache_and_cleans_temp(self):
        shutil.rmtree(get_preview_dir(), ignore_errors=True)
        manager = FakeManager()
        task = self._task(task_id="task-preview", title="预览标题")
        results = []
        worker = PreviewWorker(task, manager)
        worker.signals.ready.connect(lambda *args: results.append(args))
        worker.run()
        expected = get_preview_cache_path(task)
        self.assertEqual(results, [("task-preview", True, expected)])
        self.assertTrue(os.path.isfile(expected))
        kinds = probe_stream_kinds(expected)
        self.assertIn("Video:", kinds)
        self.assertIn("Audio:", kinds)
        self.assertIn(("preview", "task-preview"), manager.unregistered)
        leftovers = [
            f for f in os.listdir(get_preview_dir()) if f.endswith(".part.mp4")
        ]
        self.assertEqual(leftovers, [])

    def test_preview_worker_canceled_before_start(self):
        manager = FakeManager()
        task = self._task(task_id="task-preview-cancel", title="取消预览")
        results = []
        worker = PreviewWorker(task, manager)
        worker.signals.ready.connect(lambda *args: results.append(args))
        worker.cancel()
        worker.run()
        self.assertEqual(results, [])
        self.assertIn(("preview", "task-preview-cancel"), manager.unregistered)

    def test_preview_worker_running_cancel_cleans_temp(self):
        shutil.rmtree(get_preview_dir(), ignore_errors=True)
        manager = FakeManager()
        task = self._task(task_id="task-preview-cancel-running", title="取消中的预览")
        worker = PreviewWorker(task, manager)
        started = threading.Event()
        results = []

        def fake_mux(**kwargs):
            with open(kwargs["output_path"], "wb") as f:
                f.write(b"partial")
            started.set()
            deadline = time.monotonic() + 5
            while not kwargs["is_canceled_fn"]() and time.monotonic() < deadline:
                time.sleep(0.01)
            return -1, "canceled"

        worker.signals.ready.connect(lambda *args: results.append(args))
        with mock.patch("core.converter._mux_streams_lossless", side_effect=fake_mux):
            thread = threading.Thread(target=worker.run)
            thread.start()
            self.assertTrue(started.wait(3))
            worker.cancel()
            thread.join(5)
        self.app.processEvents()
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [])
        self.assertIn(("preview", "task-preview-cancel-running"), manager.unregistered)
        self.assertFalse(manager.temp_files)
        self.assertEqual(
            [f for f in os.listdir(get_preview_dir()) if f.endswith(".part.mp4")], []
        )

def tearDownModule():
    shutil.rmtree(get_preview_dir(), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

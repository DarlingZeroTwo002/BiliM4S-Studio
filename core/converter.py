import os
import subprocess
import tempfile
import threading
from typing import Dict, List, Optional, Set

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from core.parser import MergeTask, StreamFileInfo
from core.utils import CREATE_NO_WINDOW, get_ffmpeg_exe, get_unique_output_path

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB chunked streaming de-obfuscation


class WorkerSignals(QObject):
    started = Signal(str)
    progress = Signal(str, float, str)
    finished = Signal(str, bool, str, str)
    canceled = Signal(str)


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
        self._output_path: Optional[str] = None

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

    def _remove_partial_output(self) -> None:
        if self._output_path and os.path.exists(self._output_path):
            try:
                os.remove(self._output_path)
            except OSError:
                pass

    def _stream_deobfuscate(self, stream_info: StreamFileInfo) -> str:
        """Stream-copy file starting from offset in 4MB chunks to a temporary file."""
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".m4s")
        tmp_path = tmp.name
        tmp.close()
        self._register_temp(tmp_path)

        with open(stream_info.path, "rb") as src, open(tmp_path, "wb") as dst:
            src.seek(stream_info.offset)
            while True:
                if self.is_canceled():
                    raise InterruptedError("任务已取消")
                chunk = src.read(CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)
        return tmp_path

    def _run_ffmpeg_mux(
        self,
        ffmpeg_exe: str,
        video_input: str,
        audio_input: str,
        output_path: str,
        use_subfile: bool,
        duration_sec: Optional[float],
    ) -> tuple[int, str]:
        cmd = [ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error"]
        if use_subfile:
            cmd.extend(["-f", "mp4", "-i", video_input, "-f", "mp4", "-i", audio_input])
        else:
            cmd.extend(["-i", video_input, "-i", audio_input])

        cmd.extend([
            "-c", "copy",
            "-movflags", "+faststart",
            "-progress", "pipe:1",
            "-nostats",
            output_path,
        ])

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        self.manager.register_process(self.task.task_id, proc)

        duration_us = int(duration_sec * 1_000_000) if duration_sec and duration_sec > 0 else 0
        last_percent = -1.0

        try:
            if proc.stdout:
                for raw_line in proc.stdout:
                    if self.is_canceled():
                        self.manager.terminate_process(proc)
                        break
                    line = raw_line.strip()
                    if not line or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    if key in ("out_time_us", "out_time_ms") and val.isdigit():
                        out_us = int(val)
                        if duration_us > 0:
                            pct = min(99.5, max(0.0, (out_us / duration_us) * 100.0))
                            if pct - last_percent >= 0.5:
                                last_percent = pct
                                self.signals.progress.emit(
                                    self.task.task_id,
                                    pct,
                                    f"混流中 {pct:.0f}%",
                                )
                    elif key == "progress" and val == "end":
                        if not self.is_canceled():
                            self.signals.progress.emit(self.task.task_id, 100.0, "即将完成...")

            stderr_out = ""
            if proc.stderr:
                stderr_out = proc.stderr.read()
            returncode = proc.wait()
            return returncode, stderr_out.strip()
        finally:
            self.manager.unregister_process(self.task.task_id, proc)

    def run(self) -> None:
        task_id = self.task.task_id
        if self.is_canceled():
            self.signals.canceled.emit(task_id)
            return

        self.signals.started.emit(task_id)

        if not self.task.video_file or not self.task.audio_file:
            self.signals.finished.emit(task_id, False, "缺少有效音视频流信息", "")
            return

        try:
            ffmpeg_exe = get_ffmpeg_exe()
            os.makedirs(self.output_dir, exist_ok=True)
            self._output_path = get_unique_output_path(self.output_dir, self.task.title, ".mp4")

            video = self.task.video_file
            audio = self.task.audio_file

            # 1. Primary strategy: zero-temp-file FFmpeg subfile protocol
            norm_v = video.path.replace("\\", "/")
            norm_a = audio.path.replace("\\", "/")
            sub_v = f"subfile,,start,{video.offset},end,{video.size}:{norm_v}"
            sub_a = f"subfile,,start,{audio.offset},end,{audio.size}:{norm_a}"

            self.signals.progress.emit(task_id, 0.0, "正在无损混流...")
            rc, err = self._run_ffmpeg_mux(
                ffmpeg_exe,
                sub_v,
                sub_a,
                self._output_path,
                use_subfile=True,
                duration_sec=self.task.duration_sec,
            )

            if self.is_canceled():
                self._remove_partial_output()
                self.signals.canceled.emit(task_id)
                return

            # 2. Seamless fallback: 4MB chunked streaming de-obfuscation -> temp files -> -c copy
            if rc != 0:
                self._remove_partial_output()
                self.signals.progress.emit(task_id, 5.0, "回退至分块流式去头...")
                tmp_v = self._stream_deobfuscate(video)
                tmp_a = self._stream_deobfuscate(audio)

                if self.is_canceled():
                    self._remove_partial_output()
                    self.signals.canceled.emit(task_id)
                    return

                self.signals.progress.emit(task_id, 15.0, "正在无损混流...")
                rc, err = self._run_ffmpeg_mux(
                    ffmpeg_exe,
                    tmp_v,
                    tmp_a,
                    self._output_path,
                    use_subfile=False,
                    duration_sec=self.task.duration_sec,
                )

            if self.is_canceled():
                self._remove_partial_output()
                self.signals.canceled.emit(task_id)
                return

            if rc == 0 and os.path.isfile(self._output_path):
                self.signals.progress.emit(task_id, 100.0, "导出完成")
                self.signals.finished.emit(task_id, True, "已完成", self._output_path)
            else:
                self._remove_partial_output()
                short_err = (err.splitlines()[-1] if err else f"FFmpeg 退出码 {rc}")[:100]
                self.signals.finished.emit(task_id, False, f"失败：{short_err}", "")

        except InterruptedError:
            self._remove_partial_output()
            self.signals.canceled.emit(task_id)
        except Exception as exc:
            self._remove_partial_output()
            self.signals.finished.emit(task_id, False, f"失败：{str(exc)[:100]}", "")
        finally:
            self._cleanup_local_temps()
            self.manager.unregister_worker(task_id)


class ConversionManager(QObject):
    """Manages QThreadPool (max 2 concurrent tasks), active Popen handles, and temp files."""

    task_started = Signal(str)
    task_progress = Signal(str, float, str)
    task_finished = Signal(str, bool, str, str)
    task_canceled = Signal(str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(2)

        self._lock = threading.Lock()
        self._workers: Dict[str, MergeWorker] = {}
        self._processes: Dict[str, subprocess.Popen] = {}
        self._temp_files: Set[str] = set()
        self._shutting_down = False

    def is_shutting_down(self) -> bool:
        return self._shutting_down

    def start_task(self, task: MergeTask, output_dir: str) -> None:
        if self._shutting_down:
            return
        worker = MergeWorker(task, output_dir, self)
        worker.signals.started.connect(self.task_started)
        worker.signals.progress.connect(self.task_progress)
        worker.signals.finished.connect(self.task_finished)
        worker.signals.canceled.connect(self.task_canceled)

        with self._lock:
            self._workers[task.task_id] = worker
        self.thread_pool.start(worker)

    def cancel_task(self, task_id: str) -> None:
        with self._lock:
            worker = self._workers.get(task_id)
            proc = self._processes.get(task_id)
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

    def unregister_worker(self, task_id: str) -> None:
        with self._lock:
            self._workers.pop(task_id, None)

    def register_temp_file(self, path: str) -> None:
        with self._lock:
            self._temp_files.add(path)

    def remove_temp_file(self, path: str) -> None:
        with self._lock:
            self._temp_files.discard(path)
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass

    @staticmethod
    def terminate_process(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass

    def has_active_tasks(self) -> bool:
        with self._lock:
            return bool(self._workers or self._processes)

    def shutdown(self) -> None:
        """Immediately cancel all workers, kill all ffmpeg subprocesses, and delete all temp files."""
        self._shutting_down = True
        with self._lock:
            workers = list(self._workers.values())
            procs = list(self._processes.values())
            temps = list(self._temp_files)

        for w in workers:
            w.cancel()
        for p in procs:
            self.terminate_process(p)

        self.thread_pool.waitForDone(3000)

        for t in temps:
            if os.path.exists(t):
                try:
                    os.remove(t)
                except OSError:
                    pass
        with self._lock:
            self._temp_files.clear()
            self._processes.clear()
            self._workers.clear()

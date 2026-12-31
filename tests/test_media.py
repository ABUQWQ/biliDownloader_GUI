import subprocess
import sys
import threading
from time import monotonic
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from BiliWorker import media


class ClosingLines(list):
    def __init__(self, lines=()):
        super().__init__(lines)
        self.closed = False

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, command, lines=(), returncode=0, create_output=True):
        self.command = command
        self.stdout = list(lines)
        self.final_returncode = returncode
        self._returncode = None
        self.terminate_called = False
        self.kill_called = False
        self.wait_grace = None
        if create_output:
            Path(command[-1]).write_bytes(b"data")

    def poll(self):
        return self._returncode

    def terminate(self):
        self.terminate_called = True
        self._returncode = -15

    def kill(self):
        self.kill_called = True
        self._returncode = -9

    def wait(self, timeout=None):
        self.wait_grace = timeout
        if self._returncode is None:
            self._returncode = self.final_returncode
        return self._returncode


class BlockingProcess(FakeProcess):
    def __init__(self, command, flag=None):
        super().__init__(command, create_output=False)
        self._released = threading.Event()
        self.flag = flag
        self.stdout = self._lines()

    def _lines(self):
        yield "out_time_us=0\n"
        if self.flag is not None:
            self.flag[0] = True
        self._released.wait()

    def terminate(self):
        self.terminate_called = True
        self._released.set()
        self._returncode = -15

    def kill(self):
        self.kill_called = True
        self._released.set()
        self._returncode = -9

    def wait(self, timeout=None):
        self.wait_grace = timeout
        if self._returncode is None:
            self._returncode = -15
        return self._returncode


class KillFallbackProcess(FakeProcess):
    def __init__(self, command):
        super().__init__(command, create_output=False)
        self.wait_graces = []

    def terminate(self):
        self.terminate_called = True

    def kill(self):
        self.kill_called = True
        self._returncode = -9

    def wait(self, timeout=None):
        self.wait_graces.append(timeout)
        if self._returncode is None and not self.kill_called:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self._returncode if self._returncode is not None else 0


class RaisingProcess(FakeProcess):
    def __init__(self, command):
        super().__init__(command, create_output=True)
        self.stdout = self._lines()

    def _lines(self):
        yield "out_time_us=1\n"
        raise RuntimeError("boom")


class MuxTests(unittest.TestCase):
    def test_cancel_reaps_real_silent_child(self):
        original_popen = subprocess.Popen
        children = []
        started = monotonic()

        def launch(command, **kwargs):
            process = original_popen([sys.executable, "-c", "import time; time.sleep(5)"], **kwargs)
            children.append(process)
            return process

        try:
            with TemporaryDirectory() as directory, patch.object(media.subprocess, "Popen", side_effect=launch):
                target = Path(directory) / "video.mp4"
                media.mux(
                    "ffmpeg", "video.part", "audio.part", target, 1,
                    lambda: monotonic() - started >= 0.2, lambda event: None, lambda process: None,
                )
                self.assertFalse(target.exists())
            self.assertLess(monotonic() - started, 3)
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(children[0].stdout.closed)
        finally:
            for process in children:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=2)

    def _run(self, maker, stopped, duration=10.0, on_register=None):
        made = []
        error = None
        with TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "v.part"
            audio = root / "a.part"
            video.write_bytes(b"v")
            audio.write_bytes(b"a")
            target = root / "out.mp4"
            progress = []
            registered = []

            def register(process):
                registered.append(process)
                if on_register is not None:
                    on_register(process)

            def factory(command, stdout=None, stderr=None, encoding=None, errors=None):
                process = maker(command)
                made.append(process)
                return process

            try:
                with patch.object(media.subprocess, "Popen", factory):
                    media.mux(
                        "ffmpeg", video, audio, target, duration,
                        stopped, progress.append, register,
                    )
            except Exception as exc:
                error = exc
            target_exists = target.exists()
            target_bytes = target.read_bytes() if target_exists else None
            return target_exists, target_bytes, progress, registered, made, error

    def test_success_and_atomic_rename(self):
        maker = lambda command: FakeProcess(command, lines=["out_time_us=1000000\n", "progress=continue\n"])
        exists, content, progress, registered, made, error = self._run(maker, lambda: False)
        self.assertIsNone(error)
        self.assertTrue(exists)
        self.assertEqual(content, b"data")
        self.assertEqual(progress[0], {"Max": 10.0, "Now": 1.0, "finish": 2})
        self.assertEqual(registered, [made[0], None])
        self.assertFalse(made[0].kill_called)

    def test_nonzero_exit_raises(self):
        maker = lambda command: FakeProcess(command, returncode=1, create_output=False)
        exists, content, progress, registered, made, error = self._run(maker, lambda: False)
        self.assertIsInstance(error, RuntimeError)
        self.assertIn("退出码 1", str(error))
        self.assertFalse(exists)

    def test_no_output_but_success(self):
        maker = lambda command: FakeProcess(command, lines=(), create_output=True)
        exists, content, progress, registered, made, error = self._run(maker, lambda: False)
        self.assertIsNone(error)
        self.assertTrue(exists)
        self.assertEqual(progress, [])

    def test_stop_before_start(self):
        maker = lambda command: FakeProcess(command, create_output=False)
        exists, content, progress, registered, made, error = self._run(maker, lambda: True)
        self.assertIsNone(error)
        self.assertFalse(exists)
        self.assertTrue(made[0].terminate_called)
        self.assertFalse(made[0].kill_called)
        self.assertEqual(registered, [made[0], None])

    def test_blocking_stdout_cancel(self):
        flag = [False]
        maker = lambda command: BlockingProcess(command, flag)
        exists, content, progress, registered, made, error = self._run(maker, lambda: flag[0])
        self.assertIsNone(error)
        self.assertFalse(exists)
        self.assertTrue(made[0].terminate_called)
        self.assertFalse(made[0].kill_called)

    def test_terminate_timeout_kill_fallback(self):
        maker = lambda command: KillFallbackProcess(command)
        with patch.object(media, "_TERMINATE_GRACE", 0.01):
            exists, content, progress, registered, made, error = self._run(maker, lambda: True)
        self.assertIsNone(error)
        self.assertTrue(made[0].terminate_called)
        self.assertTrue(made[0].kill_called)
        self.assertEqual(made[0].wait_graces[0], 0.01)

    def test_stdout_exception_cleans_process(self):
        maker = lambda command: RaisingProcess(command)
        exists, content, progress, registered, made, error = self._run(maker, lambda: False)
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(str(error), "boom")
        self.assertFalse(exists)
        self.assertTrue(made[0].terminate_called)
        self.assertIs(registered[-1], None)

    def test_watcher_error_notifies(self):
        calls = {"n": 0}

        def stopped():
            calls["n"] += 1
            if calls["n"] == 1:
                return False
            raise RuntimeError("watcher boom")

        maker = lambda command: BlockingProcess(command)
        exists, content, progress, registered, made, error = self._run(maker, stopped)
        self.assertIsInstance(error, RuntimeError)
        self.assertIn("停止监控失败", str(error))
        self.assertFalse(exists)
        self.assertTrue(made[0].terminate_called)

    def test_register_callback_failure_still_reaps(self):
        def fail_register(process):
            if process is not None:
                raise RuntimeError("register failed")

        maker = lambda command: FakeProcess(command, create_output=False)
        exists, content, progress, registered, made, error = self._run(
            maker, lambda: False, on_register=fail_register
        )
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(str(error), "register failed")
        self.assertTrue(made[0].terminate_called)
        self.assertIsNotNone(made[0]._returncode)
        self.assertEqual(registered, [made[0], None])

    def test_unregister_failure_does_not_skip_reap_or_close(self):
        def fail_unregister(process):
            if process is None:
                raise RuntimeError("unregister failed")

        maker = lambda command: RaisingProcess(command)

        exists, content, progress, registered, made, error = self._run(
            maker, lambda: False, on_register=fail_unregister
        )
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(str(error), "unregister failed")
        self.assertTrue(made[0].terminate_called)
        self.assertIsNotNone(made[0]._returncode)

    def test_stdout_close_called_on_success(self):
        streams = []

        def maker(command):
            process = FakeProcess(command, create_output=True)
            process.stdout = ClosingLines(["out_time_us=1000000\n"])
            streams.append(process.stdout)
            return process

        exists, content, progress, registered, made, error = self._run(maker, lambda: False)
        self.assertIsNone(error)
        self.assertTrue(exists)
        self.assertTrue(streams[0].closed)

    def test_cancel_racing_with_normal_exit_not_published(self):
        holder = []

        def stopped():
            return bool(holder and holder[0]._returncode is not None)

        def maker(command):
            process = FakeProcess(command, lines=["out_time_us=1000000\n"])
            holder.append(process)
            return process

        exists, content, progress, registered, made, error = self._run(maker, stopped)
        self.assertIsNone(error)
        self.assertFalse(exists)
        self.assertFalse(made[0].terminate_called)


if __name__ == "__main__":
    unittest.main()

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from threading import Event, Lock, Thread
from unittest.mock import Mock, patch


class FakeSignal:
    def __init__(self, *args, **kwargs):
        self.values = []

    def emit(self, value=None):
        self.values.append(value)

    def connect(self, callback):
        self.callback = callback


class FakeThread:
    def __init__(self, *args, **kwargs):
        pass


qtcore = types.ModuleType("PySide6.QtCore")
qtcore.QThread = FakeThread
qtcore.Signal = FakeSignal
pyside = types.ModuleType("PySide6")
pyside.QtCore = qtcore
sys.modules.setdefault("PySide6", pyside)
sys.modules.setdefault("PySide6.QtCore", qtcore)

worker_module = importlib.import_module("BiliWorker.main")


class FakeResponse:
    def __init__(self, chunks, status_code=206, headers=None):
        self._chunks = chunks
        self.status_code = status_code
        self.headers = headers or {}
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http error")

    def iter_content(self, chunk_size):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class WorkerContractTests(unittest.TestCase):
    def make_worker(self):
        worker = object.__new__(worker_module.biliWorker)
        worker.business_info = FakeSignal()
        worker.progr_bar = FakeSignal()
        worker.vq_list = FakeSignal()
        worker.aq_list = FakeSignal()
        worker.media_list = FakeSignal()
        worker.is_finished = FakeSignal()
        worker.interact_info = FakeSignal()
        worker.second_headers = {}
        worker.Proxy = None
        worker.ProxyAuth = None
        worker.chunk_size = 4
        worker.set_err = 1
        worker._cancelled = Event()
        worker._paused = Event()
        worker._control_lock = Lock()
        worker._merging = False
        worker.merge_process = None
        worker.pauseprocess = False
        worker.killprocess = False
        return worker

    def test_show_detail_emits_legacy_lists(self):
        worker = self.make_worker()
        worker.index_url = "BV1xx411c7mD"
        worker.search_preinfo = lambda url: (1, "Title", 10, {"video": {0: ["1080P", ["v"], ""]}, "audio": {0: ["AAC", ["a"], ""]}})
        worker.search_videoList = lambda url: (1, {"bvid": "BV1xx411c7mD", "p": 1, "pages": [{"page": 1, "part": "One"}]})
        self.assertEqual(worker.show_preDetail(), 1)
        self.assertEqual(worker.vq_list.values, ["1.1080P"])
        self.assertEqual(worker.aq_list.values, ["1.AAC"])
        self.assertEqual(worker.media_list.values, [[1, "1-->One"]])

    def test_downloader_counts_actual_bytes(self):
        worker = self.make_worker()
        responses = [
            FakeResponse([], headers={"Content-Range": "bytes 0-0/6", "Content-Length": "1"}),
            FakeResponse([b"abc", b"def"], headers={"Content-Range": "bytes 0-5/6", "Content-Length": "6"}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "stream.bin"
            with patch.object(worker_module.request, "get", side_effect=responses):
                result = worker.d_processor(["https://media/test"], directory, str(output), "下载视频")
            self.assertEqual(result, 0)
            self.assertEqual(output.read_bytes(), b"abcdef")
            self.assertEqual(worker.progr_bar.values[-1]["Now"], 6)
            self.assertEqual(worker.progr_bar.values[-1]["finish"], 1)

    def test_downloader_resumes_existing_file(self):
        worker = self.make_worker()
        calls = []

        def fake_get(url, headers, **kwargs):
            calls.append(dict(headers))
            if len(calls) == 1:
                return FakeResponse([], headers={"Content-Range": "bytes 0-0/6"})
            return FakeResponse([b"def"], headers={"Content-Range": "bytes 3-5/6", "Content-Length": "3"})

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "stream.bin"
            output.write_bytes(b"abc")
            with patch.object(worker_module.request, "get", side_effect=fake_get):
                result = worker.d_processor(["https://media/test"], directory, str(output), "下载视频")
            self.assertEqual(result, 0)
            self.assertEqual(output.read_bytes(), b"abcdef")
            self.assertEqual(calls[1]["range"], "bytes=3-5")

    def test_downloader_skips_complete_file(self):
        worker = self.make_worker()
        response = FakeResponse([], headers={"Content-Range": "bytes 0-0/3"})
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "stream.bin"
            output.write_bytes(b"abc")
            with patch.object(worker_module.request, "get", return_value=response) as get:
                result = worker.d_processor(["https://media/test"], directory, str(output), "下载视频")
            self.assertEqual(result, 0)
            self.assertEqual(get.call_count, 1)
            self.assertEqual(worker.progr_bar.values[-1], {"Max": 3, "Now": 3, "finish": 1})

    def test_retry_budget_and_backup(self):
        for failure in (ConnectionResetError(10054, "reset"), FakeResponse([], headers={"Content-Range": "bytes 0-2/3"})):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                worker = self.make_worker()
                output = Path(directory) / "stream"
                calls = []

                def respond(url, headers, **kwargs):
                    calls.append(url)
                    if len(calls) > 5:
                        raise SystemExit("retry limit exceeded")
                    if headers["range"] == "bytes=0-0":
                        return FakeResponse([], headers={"Content-Range": "bytes 0-0/3"})
                    if url == "backup":
                        return FakeResponse([b"abc"], headers={"Content-Range": "bytes 0-2/3"})
                    if isinstance(failure, Exception):
                        raise failure
                    return failure

                with patch.object(worker_module.request, "get", side_effect=respond):
                    self.assertEqual(worker.d_processor(["main", "backup"], directory, str(output), "视频"), 0)
                self.assertEqual(calls, ["main"] * 3 + ["backup"] * 2)
                self.assertEqual(output.read_bytes(), b"abc")

    def test_invalid_range_or_excess_bytes_never_finish(self):
        for header, data in [("bytes 0-2/3", b"xyz"), ("bytes 1-2/4", b"bc"),
                             ("bytes 1-2/3", b"bcd"), ("", b"bc")]:
            with self.subTest(header=header), tempfile.TemporaryDirectory() as directory:
                worker = self.make_worker()
                worker.set_err = 0
                output = Path(directory) / "stream"
                output.write_bytes(b"a")
                probe = FakeResponse([], headers={"Content-Range": "bytes 0-0/3"})
                body = FakeResponse([data], headers={"Content-Range": header})
                with patch.object(worker_module.request, "get", side_effect=[probe, body]):
                    self.assertEqual(worker.d_processor(["main"], directory, str(output), "视频"), 1)
                self.assertEqual(output.read_bytes(), b"a")
                self.assertTrue(probe.closed and body.closed)
                self.assertFalse(any(event["finish"] for event in worker.progr_bar.values))

    def test_ignored_range_restarts_and_throttles_progress(self):
        worker = self.make_worker()
        responses = [FakeResponse([], headers={"Content-Range": "bytes 0-0/1024"}),
                     FakeResponse([b"a"] * 1024, status_code=200, headers={"Content-Length": "1024"})]
        with tempfile.TemporaryDirectory() as directory, patch.object(worker_module.request, "get", side_effect=responses):
            output = Path(directory) / "stream"
            output.write_bytes(b"old")
            self.assertEqual(worker.d_processor(["main"], directory, str(output), "视频"), 0)
            self.assertEqual(output.read_bytes(), b"a" * 1024)
            self.assertEqual(worker.progr_bar.values[0]["Now"], 0)
            self.assertEqual(worker.progr_bar.values[-1]["Now"], 1024)
            self.assertLess(len(worker.progr_bar.values), 10)
            self.assertTrue(all(response.closed for response in responses))

    def test_stop_before_probe(self):
        worker = self.make_worker()
        worker.close_process()
        with tempfile.TemporaryDirectory() as directory, patch.object(worker_module.request, "get", side_effect=SystemExit) as get:
            self.assertEqual(worker.d_processor(["main"], directory, str(Path(directory) / "stream"), "视频"), -1)
            get.assert_not_called()

    def test_interactive_batch_reports_failed_nodes_and_continues(self):
        worker = self.make_worker()
        worker.run_model = 3
        worker.index_url = "BVtest"
        worker.output = "unused"
        worker.now_interact = {"bvid": "BVtest"}
        worker.iv_structure = {"parent": {"cid": 1, "isChoose": True, "choices": {
            "child": {"cid": 2, "isChoose": True}}}}
        worker.down_list_make = Mock(return_value=(False, "节点失效"))
        worker.run()
        self.assertEqual(worker.down_list_make.call_count, 2)
        self.assertIn("失败 2", worker.business_info.values[-1])
        self.assertNotIn("下载交互视频完成。", worker.business_info.values)
        self.assertEqual(worker.is_finished.values, [3])

    def test_pause_resume_and_stop_flags(self):
        worker = self.make_worker()
        worker.merge_process = None
        worker.pause()
        self.assertTrue(worker.pauseprocess)
        worker.resume()
        self.assertFalse(worker.pauseprocess)
        worker.close_process()
        self.assertTrue(worker.killprocess)

    def test_stop_is_idempotent_and_wakes_paused_worker(self):
        worker = self.make_worker()
        worker.pause()
        waiting = Event()
        exited = Event()

        def wait_for_stop():
            waiting.set()
            self.assertTrue(worker._stopped())
            exited.set()

        thread = Thread(target=wait_for_stop, daemon=True)
        thread.start()
        self.assertTrue(waiting.wait(1))
        worker.close_process()
        worker.close_process()
        self.assertTrue(exited.wait(1))
        thread.join(1)
        self.assertFalse(worker.pauseprocess)
        self.assertEqual(worker.business_info.values.count("正在结束下载进程......"), 1)
        self.assertFalse(worker.pause())

    def test_merge_transition_refuses_pause_before_process_registration(self):
        worker = self.make_worker()
        self.assertTrue(worker._begin_merge())
        self.assertIsNone(worker.merge_process)
        self.assertFalse(worker.pause())
        self.assertFalse(worker.pauseprocess)
        worker.close_process()
        self.assertFalse(worker._begin_merge())

    def test_batch_generator_error_keeps_counts_and_emits_one_summary(self):
        worker = self.make_worker()

        def items():
            yield "one", 1
            yield "two", 2
            raise ValueError("列表损坏")

        self.assertFalse(worker._run_batch(items(), lambda item: item == 1))
        summary = worker.business_info.values[-1]
        self.assertIn("成功 1，跳过 1，失败 1", summary)
        self.assertIn("任务列表：列表损坏", summary)
        self.assertEqual(sum(message.startswith("下载结束，") for message in worker.business_info.values), 1)

    def test_batch_cancel_does_not_count_as_skip_or_failure(self):
        worker = self.make_worker()
        download = Mock(side_effect=lambda item: worker.close_process())
        self.assertFalse(worker._run_batch([("one", 1), ("two", 2)], download))
        download.assert_called_once_with(1)
        self.assertIn("下载已终止，成功 0，跳过 0，失败 0", worker.business_info.values[-1])

    def test_batch_all_failures_are_reported(self):
        worker = self.make_worker()
        download = Mock(side_effect=ValueError("失效"))
        self.assertFalse(worker._run_batch([("one", 1), ("two", 2)], download))
        self.assertEqual(download.call_count, 2)
        self.assertIn("成功 0，跳过 0，失败 2", worker.business_info.values[-1])

    def test_invalid_video_selection_does_not_skip_later_valid_item(self):
        worker = self.make_worker()
        worker.d_list = [1, 9, 2]
        worker.index_url = "https://www.bilibili.com/video/BVtest"
        worker.search_videoList = Mock(return_value=(1, {"pages": [{"page": 1}, {"page": 2}]}))
        worker.Download_single = Mock(return_value=True)
        self.assertFalse(worker.Download_List())
        self.assertEqual(worker.Download_single.call_count, 2)
        self.assertTrue(worker.Download_single.call_args.args[0].endswith("?p=2"))
        self.assertIn("成功 2，跳过 0，失败 1", worker.business_info.values[-1])

    def test_invalid_song_selection_does_not_skip_later_valid_item(self):
        worker = self.make_worker()
        worker.d_list = [1, 0, 9, 2]
        worker.index_url = "https://www.bilibili.com/audio/am1"
        songs = [{"title": "one"}, {"title": "two"}]
        worker.search_AUPreinfo = Mock(return_value=(True, {"audio": songs}))
        worker._download_song = Mock(return_value=True)
        self.assertFalse(worker.audio_downloader())
        self.assertEqual(worker._download_song.call_count, 2)
        worker._download_song.assert_called_with(songs[1])
        self.assertIn("成功 2，跳过 0，失败 2", worker.business_info.values[-1])

    def test_metadata_exception_always_emits_one_terminal_notification(self):
        worker = self.make_worker()
        worker.run_model = 0
        worker.interact_preinfo = Mock(side_effect=ValueError("探查失败"))
        worker.run()
        self.assertEqual(worker.is_finished.values, [0])
        self.assertEqual(worker.progr_bar.values, [{"finish": 1}])
        self.assertIn("任务失败：探查失败", worker.business_info.values)

    def test_cancelled_metadata_does_not_start_detail_request(self):
        worker = self.make_worker()
        worker.run_model = 0
        worker.interact_preinfo = Mock(side_effect=lambda: (worker.close_process(), {}))
        worker.show_preDetail = Mock()
        worker.run()
        worker.show_preDetail.assert_not_called()
        self.assertEqual(worker.is_finished.values, [0])

    def test_batch_setup_failure_has_summary_and_one_terminal_notification(self):
        worker = self.make_worker()
        worker.run_model = 1
        worker.d_list = [1]
        worker.Download_List = Mock(side_effect=ValueError("列表请求失败"))
        worker.run()
        self.assertIn("下载结束，成功 0，跳过 0，失败 1", worker.business_info.values[-1])
        self.assertEqual(worker.is_finished.values, [2])

    def test_cancelled_playlist_does_not_request_next_page(self):
        worker = self.make_worker()
        worker.index_headers = {}
        response = Mock()
        response.content = b'{"data": {"data": [], "pageCount": 10}}'

        def first_page(*args, **kwargs):
            worker.close_process()
            return response

        with patch.object(worker_module.request, "get", side_effect=first_page) as get:
            result = worker.AuList_Maker("1", 2)
        get.assert_called_once()
        self.assertEqual(result, (0, "下载已取消"))


if __name__ == "__main__":
    unittest.main()

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QApplication

from BiliModule import About, Interact, Main, Setting
from BiliWorker import extra
from BiliWorker.main import biliWorker


class GatedWorker(biliWorker):
    def __init__(self, args, model=0):
        super().__init__(args, model)
        self.reported = Event()
        self.release = Event()

    def run(self):
        self.is_finished.emit(2)
        self.reported.set()
        self.release.wait(5)


class GatedProxy(QThread):
    _feedback = Signal(dict)

    def __init__(self, proxies, auth=None):
        super().__init__()
        self.release = Event()
        self.started_event = Event()

    def run(self):
        self.started_event.set()
        self.release.wait(5)
        self._feedback.emit({"code": -1})


class GatedLatest(QThread):
    _feedback = Signal(int)

    def __init__(self, version, proxies):
        super().__init__()
        self.release = Event()
        self.started_event = Event()

    def run(self):
        self.started_event.set()
        self.release.wait(5)
        self._feedback.emit(2)


class GatedInteraction(QThread):
    back_result = Signal(dict)

    def __init__(self, args):
        super().__init__()
        self.release = Event()
        self.started_event = Event()
        self.stop_called = False

    def kill_rthread(self):
        self.stop_called = True

    def run(self):
        self.started_event.set()
        self.release.wait(5)
        self.back_result.emit({"code": -1, "data": "已取消"})


class MainWindowCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.config_path = Path(self.directory.name) / "setting.conf"
        self.original_settings = deepcopy(Main.indict)
        self.path_patch = patch.object(Main, "DF_Path", self.directory.name)
        self.path_patch.start()
        self.cache_patch = patch.object(Interact, "DF_Path", self.directory.name)
        self.cache_patch.start()
        self.windows = []
        self.releases = []

    def tearDown(self):
        for release in self.releases:
            release.set()
        for window in self.windows:
            for thread in window.findChildren(QThread):
                stop = getattr(thread, "close_process", None)
                if stop is not None:
                    stop()
                thread.wait(2000)
            window.close()
        self.app.processEvents()
        self.path_patch.stop()
        self.cache_patch.stop()
        Main.indict.clear()
        Main.indict.update(self.original_settings)
        self.directory.cleanup()

    def make_window(self):
        window = Main.MainWindow()
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        return window

    def pump_until(self, predicate):
        deadline = monotonic() + 3
        while not predicate():
            self.app.processEvents()
            if monotonic() >= deadline:
                self.fail("界面状态等待超时")
            sleep(0.005)
        self.app.processEvents()

    def start_gated_download(self, window):
        window.haveINFO = True
        with patch.object(Main, "biliWorker", GatedWorker):
            window.download()
        worker = window.tes
        self.releases.append(worker.release)
        self.assertTrue(worker.reported.wait(1))
        self.app.processEvents()
        return worker

    def test_business_completion_does_not_release_running_thread(self):
        window = self.make_window()
        worker = self.start_gated_download(window)
        self.assertTrue(window.threadBusy)
        self.assertTrue(worker.isRunning())
        self.assertFalse(window.btn_search.isEnabled())
        window.download()
        self.assertIs(window.tes, worker)
        worker.release.set()
        self.pump_until(lambda: not window.threadBusy)
        self.assertTrue(window.btn_search.isEnabled())
        self.assertTrue(window.btn_download.isEnabled())
        self.assertFalse(window.btn_pause.isEnabled())
        self.assertFalse(window.btn_stop.isEnabled())

    def test_close_waits_for_thread_and_keeps_ui_event_loop_responsive(self):
        window = self.make_window()
        worker = self.start_gated_download(window)
        started = monotonic()
        self.assertFalse(window.close())
        self.assertLess(monotonic() - started, 0.5)
        self.assertTrue(window.isVisible())
        self.assertTrue(worker.killprocess)
        self.assertTrue(window.threadBusy)
        worker.release.set()
        self.pump_until(lambda: not window.isVisible())
        self.assertFalse(window.progressBarTimer.isActive())

    def test_close_wakes_paused_download(self):
        window = self.make_window()
        worker = self.start_gated_download(window)
        window.pause_download()
        self.assertTrue(worker.pauseprocess)
        self.assertEqual(window.btn_pause.text(), "恢复下载")
        window.close()
        self.assertTrue(worker.killprocess)
        self.assertFalse(worker.pauseprocess)
        worker.release.set()
        self.pump_until(lambda: not window.isVisible())

    def test_closing_window_does_not_start_interactive_download(self):
        window = self.make_window()
        window.close()
        with patch.object(Main, "biliWorker") as factory:
            window.interact_Page({"baseInfo": {}, "indic": {}})
        factory.assert_not_called()

    def test_main_close_waits_for_settings_proxy_thread(self):
        window = self.make_window()
        window.set_config()
        settings = window.setting_win
        self.assertTrue(settings.isWindow())
        with patch.object(Setting, "checkProxy", GatedProxy):
            settings.testProxy()
        proxy = settings.ts
        self.releases.append(proxy.release)
        self.assertTrue(proxy.started_event.wait(1))
        self.assertFalse(window.close())
        self.assertTrue(settings._closing)
        self.assertTrue(window.isVisible())
        proxy.release.set()
        self.pump_until(lambda: not window.isVisible())
        self.assertFalse(settings.isVisible())

    def test_main_close_waits_for_about_update_thread(self):
        window = self.make_window()
        window.openAbout()
        about = window.about_win
        self.assertTrue(about.isWindow())
        with patch.object(About, "CheckLatest", GatedLatest):
            about.check_latest()
        worker = about.cl
        self.releases.append(worker.release)
        self.assertTrue(worker.started_event.wait(1))
        self.assertFalse(window.close())
        self.assertTrue(about._closing)
        worker.release.set()
        self.pump_until(lambda: not window.isVisible())
        self.assertFalse(about.isVisible())

    def test_interactive_threads_are_waited_before_cache_cleanup(self):
        window = self.make_window()
        window.haveINFO = True
        window.isInteractive = True
        with patch.object(Interact, "biliWorker_interact", GatedInteraction), \
                patch.object(Interact, "BiliImgCache", GatedInteraction):
            window.download()
        interactive = window.iv_tes
        self.assertTrue(interactive.isWindow())
        probe = interactive.iv_init
        cache = interactive.IMGCache_SYS
        cache.start()
        self.releases.extend([probe.release, cache.release])
        self.assertTrue(probe.started_event.wait(1))
        self.assertTrue(cache.started_event.wait(1))
        self.assertIn(probe, window.findChildren(QThread))
        self.assertIn(cache, window.findChildren(QThread))
        cache_directory = Path(self.directory.name) / "temp"
        cache_directory.mkdir()
        thumbnail = cache_directory / "1_node.jpg"
        thumbnail.write_bytes(b"thumbnail")
        retained = cache_directory / "keep.txt"
        retained.write_text("keep", encoding="utf-8")
        feedback = []
        interactive._Signal.connect(feedback.append)
        self.assertFalse(window.close())
        self.assertTrue(probe.stop_called)
        self.assertTrue(cache.isInterruptionRequested())
        self.assertTrue(thumbnail.exists())
        probe.release.set()
        self.pump_until(lambda: not probe.isRunning())
        self.assertTrue(window.isVisible())
        cache.release.set()
        self.pump_until(lambda: not window.isVisible())
        self.assertEqual(feedback, [{}])
        self.assertFalse(thumbnail.exists())
        self.assertTrue(retained.exists())

    def test_interrupted_auxiliary_workers_start_no_network_requests(self):
        args = deepcopy(Main.indict)
        args.update({"imgcache": False, "cache_path": self.directory.name})
        probe = extra.biliWorker_interact(args)
        probe._interrupted = lambda: True
        cache = extra.BiliImgCache(args)
        cache.isInterruptionRequested = lambda: True
        with patch.object(extra.request, "get") as get:
            probe.run()
            self.assertEqual(probe.Get_Edge()[0], 1)
            self.assertEqual(probe.Get_Init_Info("BVtest")[0], 1)
            cache.run()
        get.assert_not_called()
        self.assertFalse(cache.busy)

    def test_options_and_output_are_saved_before_window_close(self):
        window = self.make_window()
        window.checkBox_usecookie.setChecked(True)
        window.useCookie()
        window.checkBox_sym.setChecked(False)
        window.useSym()
        output = str(Path(self.directory.name) / "下载")
        window.lineEdit_dir.setText(output)
        window.lineEdit_dir.editingFinished.emit()
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertTrue(saved["UseCookie"])
        self.assertFalse(saved["synthesis"])
        self.assertEqual(saved["output"], output)
        self.assertTrue(window.isVisible())

    def test_advanced_settings_are_committed_only_after_successful_save(self):
        window = self.make_window()
        candidate = deepcopy(Main.indict)
        candidate["dl_err"] = 0
        candidate["ProxyAuth"]["usr"] = "test-user"
        window.setWindow_catch({"code": 1, "indict": candidate})
        self.assertEqual(Main.indict["dl_err"], 0)
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8"))["dl_err"], 0)
        previous = self.config_path.read_bytes()
        candidate["dl_err"] = 7
        with patch.object(Main, "save_config", side_effect=PermissionError("只读")):
            window.setWindow_catch({"code": 1, "indict": candidate})
        self.assertEqual(Main.indict["dl_err"], 0)
        self.assertEqual(self.config_path.read_bytes(), previous)
        self.assertIn("保存设置失败", window.plainTextEdit.toPlainText())

    def test_save_error_does_not_prevent_window_close(self):
        window = self.make_window()
        with patch.object(Main, "save_config", side_effect=PermissionError("只读")):
            self.assertTrue(window.close())
        self.assertFalse(window.isVisible())
        self.assertIn("保存设置失败", window.plainTextEdit.toPlainText())

    def test_corrupted_configuration_is_not_overwritten_during_load(self):
        self.config_path.write_bytes(b"{broken")
        window = self.make_window()
        self.assertEqual(self.config_path.read_bytes(), b"{broken")
        self.assertEqual(window.lineEdit_dir.text(), self.directory.name)

    def test_metadata_failure_restores_ui_after_actual_thread_exit(self):
        window = self.make_window()
        with patch.object(biliWorker, "interact_preinfo", side_effect=ValueError("离线失败")):
            window.Get_preInfo()
            self.pump_until(lambda: not window.threadBusy)
        self.assertTrue(window.btn_search.isEnabled())
        self.assertTrue(window.groupBox.isEnabled())
        self.assertIn("任务失败：离线失败", window.plainTextEdit.toPlainText())


if __name__ == "__main__":
    unittest.main()

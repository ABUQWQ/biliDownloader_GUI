import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QThread, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from BiliModule.Setting import SettingWindow  # noqa: E402


def make_dict():
    return {
        "cookie": "",
        "useProxy": False,
        "Proxy": {"http": "", "https": ""},
        "dl_err": 3,
        "chunk_size": 1024,
        "ProxyAuth": {"inuse": False, "usr": "", "pwd": ""},
    }


class RecordingThread(QThread):
    _feedback = Signal(dict)

    def run(self):
        pass


class BlockingThread(QThread):
    _feedback = Signal(dict)

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def run(self):
        self.release.wait(30)


class FakeResponse:
    def __init__(self, data):
        self.content = json.dumps(data).encode("utf-8")


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


class SettingWindowQtCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.ins = make_dict()
        self.win = SettingWindow(self.ins)
        self.win.show()
        self.codes = []
        self.win._signal.connect(lambda d: self.codes.append(d.get("code")))

    def tearDown(self):
        ts = getattr(self.win, "ts", None)
        if ts is not None and ts.isRunning():
            ts.wait(3000)
        self.win.deleteLater()
        QApplication.processEvents()

    def test_auth_enabled_passes_strings(self):
        with patch("BiliModule.Setting.checkProxy") as MockCheckProxy:
            thread = RecordingThread()
            MockCheckProxy.return_value = thread
            self.win.cb_useAuth.setChecked(True)
            self.win.le_AuthUsr.setText("usr")
            self.win.le_AuthPwd.setText("pwd")
            self.win.testProxy()
            self.assertEqual(
                MockCheckProxy.call_args[0][1], {"usr": "usr", "pwd": "pwd"}
            )
            thread.wait(3000)

    def test_auth_disabled_passes_none(self):
        with patch("BiliModule.Setting.checkProxy") as MockCheckProxy:
            thread = RecordingThread()
            MockCheckProxy.return_value = thread
            self.win.cb_useAuth.setChecked(False)
            self.win.le_AuthUsr.setText("usr")
            self.win.le_AuthPwd.setText("pwd")
            self.win.testProxy()
            self.assertIsNone(MockCheckProxy.call_args[0][1])
            thread.wait(3000)

    def test_with_parent_stays_top_level_window(self):
        parent = QWidget()
        win = SettingWindow(make_dict(), parent)
        self.assertTrue(win.isWindow())
        win.deleteLater()
        parent.deleteLater()
        QApplication.processEvents()

    def test_duplicate_start_rejected(self):
        thread = BlockingThread()
        with patch("BiliModule.Setting.checkProxy") as MockCheckProxy:
            MockCheckProxy.return_value = thread
            self.win.testProxy()
            self.assertTrue(wait_until(lambda: thread.isRunning()))
            MockCheckProxy.reset_mock()
            self.win.testProxy()
            self.assertEqual(MockCheckProxy.call_count, 0)
            thread.release.set()
            thread.wait(3000)

    def test_restart_rejected_before_finished_delivery(self):
        with patch("BiliModule.Setting.checkProxy") as MockCheckProxy:
            thread = RecordingThread()
            MockCheckProxy.return_value = thread
            self.win.testProxy()
            thread.wait(3000)
            self.assertIsNotNone(self.win.ts)
            self.assertFalse(self.win.ts.isRunning())
            MockCheckProxy.reset_mock()
            self.win.testProxy()
            self.assertEqual(MockCheckProxy.call_count, 0)
        self.assertTrue(wait_until(lambda: self.win.ts is None))

    def test_success_restores_buttons(self):
        response = FakeResponse({"data": {"addr": "1.2.3.4", "country": "中国"}})
        with patch("BiliWorker.extra.request.get", return_value=response):
            self.win.testProxy()
            self.assertTrue(wait_until(lambda: self.win.ts is None))
        self.assertIn("成功", self.win.lineEdit_test.text())
        self.assertTrue(self.win.btn_testProxy.isEnabled())
        self.assertTrue(self.win.lineEdit.isEnabled())
        self.assertEqual(self.win.btn_testProxy.text(), "测试地址")

    def test_fail_restores_buttons(self):
        with patch("BiliWorker.extra.request.get", side_effect=Exception("boom")):
            self.win.testProxy()
            self.assertTrue(wait_until(lambda: self.win.ts is None))
        self.assertIn("连接失败", self.win.lineEdit_test.text())
        self.assertTrue(self.win.btn_testProxy.isEnabled())
        self.assertTrue(self.win.lineEdit.isEnabled())

    def test_close_while_running_waits_then_closes(self):
        thread = BlockingThread()
        with patch("BiliModule.Setting.checkProxy") as MockCheckProxy:
            MockCheckProxy.return_value = thread
            self.win.testProxy()
            self.assertTrue(wait_until(lambda: thread.isRunning()))
            self.win.close()
            self.assertTrue(self.win._closing)
            self.assertNotIn(0, self.codes)
            thread.release.set()
            thread.wait(3000)
        self.assertTrue(wait_until(lambda: 0 in self.codes))
        self.assertIn(0, self.codes)

    def test_setconfig_does_not_mutate_shared_dict(self):
        captured = []
        self.win._signal.connect(lambda sig: captured.append(sig))
        self.win.edit_cookies.setPlainText("cookie123")
        self.win.cb_useProxy.setChecked(True)
        self.win.lineEdit.setText("http://127.0.0.1:7890")
        self.win.cb_useAuth.setChecked(True)
        self.win.le_AuthUsr.setText("u")
        self.win.le_AuthPwd.setText("p")
        self.win.setConfig()
        self.assertEqual(self.ins["cookie"], "")
        self.assertEqual(self.ins["useProxy"], False)
        self.assertEqual(self.ins["Proxy"]["http"], "")
        self.assertEqual(self.ins["ProxyAuth"]["inuse"], False)
        candidates = [s for s in captured if s.get("code") == 1]
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]["indict"]
        self.assertEqual(candidate["cookie"], "cookie123")
        self.assertEqual(candidate["Proxy"]["http"], "http://127.0.0.1:7890")
        self.assertEqual(candidate["ProxyAuth"]["usr"], "u")


if __name__ == "__main__":
    unittest.main()

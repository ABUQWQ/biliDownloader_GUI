import importlib.metadata
import os
import subprocess
import sys
import unittest
from pathlib import Path


def _pyside6_available():
    try:
        importlib.metadata.version("PySide6")
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


class SettingWindowQtTests(unittest.TestCase):
    """在 offscreen 子进程中运行真实 PySide6 用例，避免 discover 直接导入 Qt。"""

    def test_setting_window_qt_offscreen(self):
        if not _pyside6_available():
            self.skipTest("PySide6 未安装")
        here = Path(__file__).resolve().parent
        project_root = here.parent
        runner = here / "qt_setting_cases.py"
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        result = subprocess.run(
            [sys.executable, str(runner)],
            cwd=str(project_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg="Qt offscreen 用例失败：\n" + result.stdout + "\n" + result.stderr,
        )


if __name__ == "__main__":
    unittest.main()

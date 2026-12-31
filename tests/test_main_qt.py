import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import subprocess
import sys
import unittest

try:
    version("PySide6")
    HAS_QT = True
except PackageNotFoundError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "需要安装 PySide6；请使用项目 .venv 运行真实 Qt 测试")
class MainQtTests(unittest.TestCase):
    def test_main_window_lifecycle_in_separate_process(self):
        environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run(
            [sys.executable, "-m", "tests.qt_main_cases", "-v"],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK", result.stderr)


if __name__ == "__main__":
    unittest.main()

"""发布相关约束：版本号可读、CLI 可报版本、插件壳不私自改导入路径。"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

import pcr_data

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    def test_version_exposed(self):
        self.assertIsInstance(pcr_data.__version__, str)
        self.assertTrue(pcr_data.__version__)

    def test_cli_version(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "lib"))
        result = subprocess.run(
            [sys.executable, "-m", "pcr_data", "--version"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(pcr_data.__version__, result.stdout)

    def test_plugin_shell_does_not_touch_sys_path_or_env(self):
        code = """
import os, sys
from pathlib import Path
root = Path.cwd()
lib = str(root / "lib")
path = root / "__init__.py"
sys.path[:] = [entry for entry in sys.path if entry != lib]
namespace = {"__package__": "", "__name__": "shell_under_test", "__file__": str(path)}
exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
assert lib not in sys.path, "插件壳不应把 lib/ 注入 sys.path"
assert "PCR_DATA_DIR" not in os.environ, "插件壳不应改写 PCR_DATA_DIR"
print("ok")
"""
        env = {key: value for key, value in os.environ.items() if key != "PCR_DATA_DIR"}
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()

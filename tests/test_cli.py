"""CLI 区服参数与状态输出。"""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from pcr_data.cli import main


class CliRegionTests(unittest.TestCase):
    def test_status_accepts_tw_region(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(
                    ["--data-dir", tmpdir, "--region", "tw", "status"]
                )
            self.assertEqual(code, 0)
            text = output.getvalue()
            self.assertIn("台服", text)
            self.assertIn("tw", text)
            self.assertTrue((Path(tmpdir) / "tw" / "db").is_dir())

    def test_invalid_region_is_rejected_by_parser(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(SystemExit):
                main(["--data-dir", tmpdir, "--region", "jp", "status"])


if __name__ == "__main__":
    unittest.main()

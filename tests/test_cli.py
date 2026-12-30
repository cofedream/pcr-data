"""CLI 区服参数与状态输出。"""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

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

    def test_rainbow_check_reports_bundled_mapping(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output = io.StringIO()
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCR_DATA_RAINBOW", None)
                with redirect_stdout(output):
                    code = main(
                        ["--data-dir", tmpdir, "--region", "tw", "rainbow", "check"]
                    )
            self.assertEqual(code, 0)
            text = output.getvalue()
            self.assertIn("rainbow_tw.json", text)
            self.assertIn("包内自带", text)
            self.assertIn("表数：993", text)
            self.assertIn("字段数：10903", text)
            self.assertIn("必需表：齐全", text)

    def test_rainbow_requires_explicit_action(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--data-dir", tmpdir, "rainbow"])
            self.assertNotEqual(raised.exception.code, 0)


if __name__ == "__main__":
    unittest.main()

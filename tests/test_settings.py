"""DataSettings 与数据目录布局。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pcr_data import DataSettings


class SettingsTests(unittest.TestCase):
    def test_env_override_data_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "custom"
            with patch.dict(os.environ, {"PCR_DATA_DIR": str(target)}, clear=False):
                self.assertEqual(DataSettings.load().data_dir, target)

    def test_load_creates_directories_and_paths(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            directory = Path(tmpdir) / "data"
            settings = DataSettings.load(directory)
            self.assertTrue(directory.is_dir())
            self.assertEqual(settings.db_dir, directory / "db")
            self.assertEqual(settings.manifest_dir, directory / "manifest")
            self.assertEqual(settings.image_dir, directory / "image")
            self.assertEqual(settings.asset_dir, directory / "asset")
            self.assertEqual(settings.ub_dir, directory / "ub")
            self.assertEqual(settings.recognizer_path, directory / "unit_recognizer.pkl")

    def test_rainbow_prefers_user_file_then_bundled(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            self.assertTrue(settings.rainbow_path.is_file())
            self.assertEqual(settings.rainbow_path.name, "rainbow.json")

            user_rainbow = Path(tmpdir) / "rainbow.json"
            user_rainbow.write_text("{}", encoding="utf-8")
            settings2 = DataSettings.load(tmpdir)
            self.assertEqual(settings2.rainbow_path, user_rainbow)

    def test_env_rainbow_override(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            custom = Path(tmpdir) / "custom-rainbow.json"
            custom.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {"PCR_DATA_RAINBOW": str(custom)}, clear=False):
                settings = DataSettings.load(Path(tmpdir) / "data")
            self.assertEqual(settings.rainbow_path, custom)


if __name__ == "__main__":
    unittest.main()

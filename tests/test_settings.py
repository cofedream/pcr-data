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

    def test_tw_region_uses_isolated_directory_and_bundled_rainbow(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            settings = DataSettings.load(root, region="tw")
            self.assertEqual(settings.region, "tw")
            self.assertEqual(settings.data_dir, root)
            self.assertEqual(settings.region_dir, root / "tw")
            self.assertTrue(settings.region_dir.is_dir())
            self.assertEqual(settings.db_dir, root / "tw" / "db")
            self.assertEqual(settings.manifest_dir, root / "tw" / "manifest")
            self.assertEqual(settings.image_dir, root / "tw" / "image")
            self.assertEqual(settings.asset_dir, root / "tw" / "asset")
            self.assertEqual(settings.ub_dir, root / "tw" / "ub")
            self.assertEqual(
                settings.recognizer_path, root / "tw" / "unit_recognizer.pkl"
            )
            self.assertEqual(settings.rainbow_path.name, "rainbow_tw.json")
            self.assertTrue(settings.rainbow_path.is_file())
            self.assertEqual(settings.resource_version, 620001)
            self.assertEqual(settings.format_version(620001), "00620001")

    def test_tw_user_rainbow_wins_over_bundled(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tw_dir = root / "tw"
            tw_dir.mkdir(parents=True)
            user_rainbow = tw_dir / "rainbow.json"
            user_rainbow.write_text("{}", encoding="utf-8")
            settings = DataSettings.load(root, region="tw")
            self.assertEqual(settings.rainbow_path, user_rainbow)

    def test_rainbow_source_is_bundled_without_overrides(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCR_DATA_RAINBOW", None)
                settings = DataSettings.load(tmpdir)
            self.assertEqual(settings.rainbow_source, "bundled")
            self.assertEqual(settings.rainbow_source_label, "包内自带")
            self.assertEqual(settings.rainbow_path.name, "rainbow.json")

    def test_rainbow_source_is_user_file_when_present(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            user_rainbow = Path(tmpdir) / "rainbow.json"
            user_rainbow.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCR_DATA_RAINBOW", None)
                settings = DataSettings.load(tmpdir)
            self.assertEqual(settings.rainbow_path, user_rainbow)
            self.assertEqual(settings.rainbow_source, "user")
            self.assertEqual(settings.rainbow_source_label, "用户数据目录")

    def test_rainbow_source_env_wins_over_user_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "rainbow.json").write_text("{}", encoding="utf-8")
            custom = root / "custom.json"
            custom.write_text("{}", encoding="utf-8")
            with patch.dict(
                os.environ, {"PCR_DATA_RAINBOW": str(custom)}, clear=False
            ):
                settings = DataSettings.load(root)
            self.assertEqual(settings.rainbow_path, custom)
            self.assertEqual(settings.rainbow_source, "env")
            self.assertIn("PCR_DATA_RAINBOW", settings.rainbow_source_label)

    def test_rainbow_source_explicit_argument_and_assignment(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            explicit = root / "explicit.json"
            explicit.write_text("{}", encoding="utf-8")
            env_rainbow = root / "env.json"
            env_rainbow.write_text("{}", encoding="utf-8")
            with patch.dict(
                os.environ, {"PCR_DATA_RAINBOW": str(env_rainbow)}, clear=False
            ):
                settings = DataSettings.load(root, rainbow_path=explicit)
            self.assertEqual(settings.rainbow_path, explicit)
            self.assertEqual(settings.rainbow_source, "explicit")
            self.assertEqual(settings.rainbow_source_label, "显式指定")

            # 既有代码直接给 rainbow_path 赋值仍然有效，并视为显式指定。
            replacement = root / "replacement.json"
            settings.rainbow_path = replacement
            self.assertEqual(settings.rainbow_path, replacement)
            self.assertEqual(settings.rainbow_source, "explicit")

    def test_rainbow_source_tw_user_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tw_dir = root / "tw"
            tw_dir.mkdir(parents=True)
            user_rainbow = tw_dir / "rainbow.json"
            user_rainbow.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCR_DATA_RAINBOW", None)
                settings = DataSettings.load(root, region="tw")
            self.assertEqual(settings.rainbow_path, user_rainbow)
            self.assertEqual(settings.rainbow_source, "user")

    def test_region_and_resource_version_env(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "data"
            with patch.dict(
                os.environ,
                {
                    "PCR_DATA_REGION": "tw",
                    "PCR_DATA_RESOURCE_VERSION": "00700000",
                },
                clear=False,
            ):
                settings = DataSettings.load(root)
            self.assertEqual(settings.region, "tw")
            self.assertEqual(settings.region_dir, root / "tw")
            self.assertEqual(settings.resource_version, 700000)
            self.assertEqual(settings.format_version(700000), "00700000")

    def test_region_and_version_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(ValueError):
                DataSettings.load(tmpdir, region="jp")
            with self.assertRaises(ValueError):
                DataSettings.load(tmpdir, region="tw", resource_version="123456789")
            settings = DataSettings.load(
                tmpdir, region="tw", resource_version="00620001"
            )
            self.assertEqual(settings.resource_version, 620001)


if __name__ == "__main__":
    unittest.main()

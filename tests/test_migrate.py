"""从 autopcr 缓存目录迁移/合并数据。"""

import pickle
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from pcr_data import (
    DataSettings,
    UnitCell,
    UnitRecognizer,
    migrate_autopcr_cache,
)
from pcr_data.assets import write_compact_cache


def create_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE unlock_unit_condition (unit_id INTEGER PRIMARY KEY)"
        )
        conn.execute("INSERT INTO unlock_unit_condition VALUES (100101)")
        conn.commit()
    finally:
        conn.close()


def create_autopcr_recognizer(path: Path, templates):
    """生成一个类路径为 autopcr.util.unit_recognizer.UnitCell 的 pickle。"""

    class FakeUnitCell:
        pass

    FakeUnitCell.__module__ = "autopcr.util.unit_recognizer"
    FakeUnitCell.__qualname__ = "UnitCell"
    module = types.ModuleType("autopcr.util.unit_recognizer")
    module.UnitCell = FakeUnitCell
    objects = {}
    for key, cell in templates.items():
        obj = FakeUnitCell()
        obj.hist = cell.hist
        obj.template = cell.template
        obj.arr_hash = cell.arr_hash
        obj.md5 = cell.md5
        objects[key] = obj
    with patch.dict(
        sys.modules,
        {
            "autopcr": types.ModuleType("autopcr"),
            "autopcr.util": types.ModuleType("autopcr.util"),
            "autopcr.util.unit_recognizer": module,
        },
    ):
        with open(path, "wb") as fp:
            pickle.dump(objects, fp)


def fake_cell(seed=0):
    return UnitCell(
        hist=np.full((30, 32), seed, dtype=np.float32),
        template=np.full((71, 89), seed, dtype=np.uint8),
        arr_hash=np.full((256,), seed, dtype=np.uint8),
        md5=f"{seed:032d}",
    )


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        root = Path(self.tmpdir.name)
        self.source = root / "autopcr_cache"
        self.settings = DataSettings.load(root / "target")

        create_db(self.source / "db" / "202601010000.db")
        write_compact_cache(
            self.source / "manifest" / "202601010000.compact.msgpack",
            202601010000,
            {"a/unit_icon_unit_100101.unity3d": ("abc", "AssetBundles/Android")},
        )
        image_dir = self.source / "image"
        image_dir.mkdir(parents=True)
        Image.new("RGB", (8, 8), (1, 2, 3)).save(
            image_dir / "unit_icon_unit_100101.png"
        )
        create_autopcr_recognizer(
            self.source / "unit_recognizer.pkl", {100101: fake_cell(1)}
        )

    def test_migrate_copies_merges_and_converts(self):
        # 目标已有同名图片和另一份模板：应跳过/保留已有，只补缺失
        self.settings.image_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8), (9, 9, 9)).save(
            self.settings.image_dir / "unit_icon_unit_100101.png"
        )
        existing = UnitRecognizer(self.settings.recognizer_path)
        existing._templates = {100201: fake_cell(2)}
        existing._loaded = True
        existing.save()

        summary = migrate_autopcr_cache(self.settings, self.source)

        self.assertEqual(summary.db_copied, [202601010000])
        self.assertEqual(summary.manifest_copied, [202601010000])
        self.assertEqual(summary.image_copied, 0)
        self.assertEqual(summary.image_skipped, 1)
        self.assertEqual(summary.recognizer_source_templates, 1)
        self.assertEqual(summary.recognizer_added, 1)
        self.assertEqual(summary.recognizer_total, 2)
        self.assertTrue((self.settings.db_dir / "202601010000.db").is_file())
        self.assertTrue(
            (
                self.settings.manifest_dir / "202601010000.compact.msgpack"
            ).is_file()
        )

        recognizer = UnitRecognizer(self.settings.recognizer_path)
        templates = recognizer.templates
        self.assertEqual(set(templates), {100201, 100101})
        self.assertIsInstance(templates[100101], UnitCell)
        self.assertEqual(templates[100101].md5, f"{1:032d}")

        # 再次迁移幂等：全部跳过
        again = migrate_autopcr_cache(self.settings, self.source)
        self.assertEqual(again.db_copied, [])
        self.assertEqual(again.db_skipped, [202601010000])
        self.assertEqual(again.manifest_copied, [])
        self.assertEqual(again.manifest_skipped, [202601010000])
        self.assertEqual(again.image_skipped, 1)
        self.assertEqual(again.recognizer_added, 0)
        self.assertEqual(again.recognizer_total, 2)

    def test_accepts_autopcr_repo_root(self):
        root = Path(self.tmpdir.name) / "autopcr"
        (root / "cache").parent.mkdir(parents=True, exist_ok=True)
        self.source.rename(root / "cache")
        summary = migrate_autopcr_cache(self.settings, root)
        self.assertEqual(summary.db_copied, [202601010000])

    def test_invalid_source_raises(self):
        from pcr_data import DataError

        with self.assertRaises(DataError):
            migrate_autopcr_cache(self.settings, "/nonexistent/autopcr/cache")

    def test_tw_region_migration_is_rejected(self):
        from pcr_data import DataError

        tw_settings = DataSettings.load(
            Path(self.tmpdir.name) / "target_tw", region="tw"
        )
        with self.assertRaises(DataError):
            migrate_autopcr_cache(tw_settings, self.source)


if __name__ == "__main__":
    unittest.main()

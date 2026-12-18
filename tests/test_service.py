"""DataService：批量下载流程、资源查询与状态汇总。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from pcr_data import DataService, DataSettings


def create_db(path: Path, unit_ids, equip_ids):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE unlock_unit_condition (unit_id INTEGER PRIMARY KEY)"
        )
        conn.executemany(
            "INSERT INTO unlock_unit_condition(unit_id) VALUES (?)",
            [(unit_id,) for unit_id in unit_ids],
        )
        conn.execute(
            "CREATE TABLE ex_equipment_data (ex_equipment_id INTEGER PRIMARY KEY)"
        )
        conn.executemany(
            "INSERT INTO ex_equipment_data(ex_equipment_id) VALUES (?)",
            [(equip_id,) for equip_id in equip_ids],
        )
        conn.commit()
    finally:
        conn.close()


class FakeAssets:
    def __init__(self):
        self.ver = None
        self.loaded = []
        self.unit_calls = []
        self.ex_calls = []
        self.image_calls = []
        self.unit_fail_ids = set()
        self.closed = False

    def set_version(self, ver):
        self.ver = ver

    async def ensure_loaded(self, ver=None):
        self.loaded.append(ver)

    async def latest_manifest_version(self):
        return 202601010000

    async def unit_icon(self, unit_id):
        self.unit_calls.append(unit_id)
        if unit_id in self.unit_fail_ids:
            raise RuntimeError("network")
        return Image.new("RGB", (128, 128), (unit_id % 255, 1, 2))

    async def ex_equip_icon(self, equip_id):
        self.ex_calls.append(equip_id)
        return Image.new("RGB", (64, 64), (equip_id % 255, 2, 3))

    async def get_image(self, prefix, image_name):
        self.image_calls.append((prefix, image_name))
        return Image.new("RGB", (8, 8), (3, 3, 3))

    async def download(self, url):
        return b"asset:" + url.encode()

    async def close(self):
        self.closed = True


class DataServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = DataSettings.load(self.tmpdir.name)
        create_db(
            self.settings.db_dir / "202601010000.db",
            [100101, 100201],
            [4101101, 4101201],
        )
        self.assets = FakeAssets()
        self.service = DataService(self.settings, assets=self.assets)
        await self.service.init()

    async def asyncTearDown(self):
        await self.service.close()
        self.tmpdir.cleanup()

    async def test_download_all_matches_migrated_script(self):
        stages = []
        summary = await self.service.download_all(
            progress=lambda stage, current, total: stages.append((stage, current, total))
        )
        self.assertEqual(summary.db_version, 202601010000)
        self.assertEqual(summary.unit_count, 2)
        self.assertEqual(summary.unit_icon_count, 6)
        self.assertEqual(summary.unit_failures, 0)
        self.assertEqual(summary.ex_equip_count, 2)
        self.assertEqual(summary.ex_equip_icon_count, 2)
        self.assertEqual(summary.ex_equip_failures, 0)
        self.assertEqual(summary.recognizer_templates, 6)

        # 角色图标：2 个角色 * 3 星级；Ex 装备图标：2 个
        self.assertEqual(len(self.assets.unit_calls), 6)
        self.assertEqual(len(self.assets.ex_calls), 2)
        self.assertEqual(len(list(self.settings.image_dir.glob("*.png"))), 8)
        self.assertTrue(self.settings.recognizer_path.is_file())
        self.assertIn(("unit", 2, 2), stages)
        self.assertIn(("ex_equip", 2, 2), stages)
        self.assertEqual(self.assets.loaded[0], 202601010000)

    async def test_download_all_counts_failures_and_continues(self):
        self.assets.unit_fail_ids.update({100111, 100131, 100161})
        summary = await self.service.download_all()
        self.assertEqual(summary.unit_icon_count, 3)
        self.assertEqual(summary.unit_failures, 3)
        self.assertEqual(summary.recognizer_templates, 3)

    async def test_resource_getters(self):
        self.assertEqual(await self.service.get_unit_ids(), [100101, 100201])
        self.assertEqual(await self.service.get_ex_equipment_ids(), [4101101, 4101201])

        image = await self.service.get_ex_equip_icon(4101101)
        self.assertIsNotNone(image)
        self.assertEqual(self.assets.ex_calls, [4101101])
        # 第二次命中缓存，不再请求资源
        await self.service.get_ex_equip_icon(4101101)
        self.assertEqual(self.assets.ex_calls, [4101101])

        self.assertEqual(
            await self.service.get_asset("a/foo.unity3d"),
            b"asset:a/foo.unity3d",
        )
        self.assertEqual(await self.service.ensure_manifest(), 202601010000)

    async def test_status_and_status_text(self):
        status = self.service.status()
        self.assertEqual(status["databases"], [202601010000])
        self.assertEqual(status["image_count"], 0)
        self.assertFalse(status["recognizer_ready"])
        text = self.service.status_text()
        self.assertIn("202601010000", text)
        self.assertIn("未生成", text)

    async def test_close_closes_assets(self):
        await self.service.close()
        self.assertTrue(self.assets.closed)


if __name__ == "__main__":
    unittest.main()

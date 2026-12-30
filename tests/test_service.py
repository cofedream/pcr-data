"""DataService：批量下载流程、资源查询与状态汇总。"""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from pcr_data import DataService, DataSettings

from helpers import prepare_master_database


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
            "CREATE TABLE equipment_data (equipment_id INTEGER PRIMARY KEY)"
        )
        conn.executemany(
            "INSERT INTO equipment_data(equipment_id) VALUES (?)",
            [(140000,), (140001,)],
        )
        conn.execute(
            "CREATE TABLE ex_equipment_data ("
            "ex_equipment_id INTEGER PRIMARY KEY, name TEXT, rarity INTEGER, "
            "category INTEGER, description TEXT, talent_id INTEGER, "
            "restriction_id INTEGER, is_force_protected INTEGER, "
            "clan_battle_equip_flag INTEGER, default_atk INTEGER, max_atk INTEGER)"
        )
        conn.execute(
            "CREATE TABLE ex_equipment_category ("
            "category INTEGER PRIMARY KEY, category_name TEXT, "
            "category_base TEXT, outline TEXT)"
        )
        conn.execute(
            "INSERT INTO ex_equipment_category VALUES (101, '单手剑', 'red', '#D23232')"
        )
        for equip_id in equip_ids:
            rarity = 5 if equip_id == 4101201 else 1
            conn.execute(
                "INSERT INTO ex_equipment_data(ex_equipment_id, name, rarity, category, "
                "description, talent_id, restriction_id, is_force_protected, "
                "clan_battle_equip_flag, default_atk, max_atk) "
                "VALUES (?, ?, ?, 101, 'desc', 0, 0, 0, 0, 10, 100)",
                (equip_id, f"装备{equip_id}", rarity),
            )
        conn.commit()
    finally:
        conn.close()


class FakeAssets:
    def __init__(self):
        self.ver = None
        self.loaded = []
        self.unit_calls = []
        self.equipment_calls = []
        self.ex_calls = []
        self.image_calls = []
        self.unit_fail_ids = set()
        self.missing_assets = set()
        self.closed = False

    def set_version(self, ver):
        self.ver = ver

    async def ensure_loaded(self, ver=None):
        self.loaded.append(ver)

    async def latest_manifest_version(self):
        return 202601010000

    async def has_asset(self, url):
        return url not in self.missing_assets

    async def unit_icon(self, unit_id):
        self.unit_calls.append(unit_id)
        if unit_id in self.unit_fail_ids:
            raise RuntimeError("network")
        return Image.new("RGB", (128, 128), (unit_id % 255, 1, 2))

    async def equipment_icon(self, equip_id):
        self.equipment_calls.append(equip_id)
        return Image.new("RGB", (64, 64), (equip_id % 255, 4, 5))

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
        prepare_master_database(self.settings.db_dir / "202601010000.db")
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
        self.assertEqual(summary.unit_skipped, 0)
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

    async def test_download_all_skips_icons_absent_from_manifest(self):
        self.assets.missing_assets.add("a/unit_icon_unit_100161.unity3d")
        summary = await self.service.download_all()
        self.assertEqual(summary.unit_count, 2)
        self.assertEqual(summary.unit_icon_count, 5)
        self.assertEqual(summary.unit_skipped, 1)
        self.assertEqual(summary.unit_failures, 0)
        self.assertEqual(summary.recognizer_templates, 5)
        self.assertIn("跳过 1", summary.text())
        self.assertIn("失败 0", summary.text())
        # 缺失资源不触发下载，也不会在识别模板阶段产生告警/请求
        self.assertEqual(len(self.assets.unit_calls), 5)

    async def test_resource_getters(self):
        self.assertEqual(await self.service.get_unit_ids(), [100101, 100201])
        self.assertEqual(await self.service.get_equipment_ids(), [140000, 140001])
        self.assertEqual(await self.service.get_ex_equipment_ids(), [4101101, 4101201])

        equip_image = await self.service.get_equipment_icon(140000)
        self.assertIsNotNone(equip_image)
        self.assertEqual(self.assets.equipment_calls, [140000])
        # 第二次命中缓存，不再请求资源
        await self.service.get_equipment_icon(140000)
        self.assertEqual(self.assets.equipment_calls, [140000])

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

    async def test_ex_equipment_info_and_list(self):
        info = await self.service.get_ex_equipment_info(4101201)
        self.assertIsNotNone(info)
        self.assertEqual(info.name, "装备4101201")
        self.assertEqual(info.rarity, 5)
        self.assertEqual(info.category_name, "单手剑")
        self.assertEqual(info.default_stats["atk"], 10)
        self.assertEqual(info.max_stats["atk"], 100)
        self.assertIsNone(await self.service.get_ex_equipment_info(999))

        rainbow = await self.service.list_ex_equipment(rarity=5)
        self.assertEqual([item.ex_equipment_id for item in rainbow], [4101201])
        everything = await self.service.list_ex_equipment(category=101)
        self.assertEqual(len(everything), 2)

    async def test_status_and_status_text(self):
        status = self.service.status()
        self.assertEqual(status["databases"], [202601010000])
        self.assertEqual(status["image_count"], 0)
        self.assertFalse(status["recognizer_ready"])
        text = self.service.status_text()
        self.assertIn("202601010000", text)
        self.assertIn("未生成", text)
        self.assertIn("rainbow", status)
        self.assertIn("rainbow 映射", text)

    async def test_status_reports_rainbow_path_and_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCR_DATA_RAINBOW", None)
                settings = DataSettings.load(tmpdir)
                rainbow = settings.rainbow_path
                self.assertEqual(settings.rainbow_source, "bundled")
                service = DataService(settings, assets=FakeAssets())
                await service.init()
                try:
                    status = service.status()
                    self.assertEqual(status["rainbow"]["path"], str(rainbow))
                    self.assertEqual(status["rainbow"]["source"], "bundled")
                    self.assertEqual(status["rainbow"]["label"], "包内自带")
                    self.assertTrue(status["rainbow"]["exists"])
                    text = service.status_text()
                    self.assertIn(f"rainbow 映射：{rainbow}", text)
                    self.assertIn("包内自带", text)
                finally:
                    await service.close()

            # 数据目录里出现用户 rainbow.json 后，状态来源与路径随之变化。
            user_rainbow = Path(tmpdir) / "rainbow.json"
            user_rainbow.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("PCR_DATA_RAINBOW", None)
                settings = DataSettings.load(tmpdir)
            service = DataService(settings, assets=FakeAssets())
            await service.init()
            try:
                status = service.status()
                self.assertEqual(status["rainbow"]["path"], str(user_rainbow))
                self.assertEqual(status["rainbow"]["source"], "user")
                self.assertEqual(status["rainbow"]["label"], "用户数据目录")
                self.assertIn("用户数据目录", service.status_text())
            finally:
                await service.close()

    async def test_close_closes_assets(self):
        await self.service.close()
        self.assertTrue(self.assets.closed)


if __name__ == "__main__":
    unittest.main()

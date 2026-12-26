"""联网功能测试：真实下载数据库、解析 Ex 装备、下载并解析角色图标。

默认跳过，避免普通单测依赖网络；需要验证真实链路时运行::

    PCR_DATA_FUNCTIONAL=1 pytest -m functional -q
"""

import os
import tempfile
import unittest
from pathlib import Path

import pytest
from PIL import Image

from pcr_data import DataService, DataSettings

pytestmark = [
    pytest.mark.functional,
    pytest.mark.skipif(
        os.environ.get("PCR_DATA_FUNCTIONAL") != "1",
        reason="需要联网：设置 PCR_DATA_FUNCTIONAL=1 后运行",
    ),
]


class FunctionalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings = DataSettings.load(Path(self._tmp.name) / "data")
        self.service = DataService(self.settings)
        await self.service.init()

    async def asyncTearDown(self):
        await self.service.close()

    async def test_database_download_and_ex_equipment(self):
        db_path = await self.service.ensure_database(force_update=True)
        self.assertTrue(db_path.is_file(), f"数据库未落盘：{db_path}")

        unit_ids = await self.service.get_unit_ids()
        self.assertGreater(len(unit_ids), 0)
        self.assertIn(100101, [int(uid) for uid in unit_ids])

        ex_ids = await self.service.get_ex_equipment_ids()
        self.assertGreater(len(ex_ids), 0)
        info = await self.service.get_ex_equipment_info(int(ex_ids[0]))
        self.assertIsNotNone(info)
        self.assertEqual(info.ex_equipment_id, int(ex_ids[0]))

    async def test_unit_icon_download_and_extract(self):
        image = await self.service.get_unit_icon(100101, 3)
        self.assertIsInstance(image, Image.Image)
        width, height = image.size
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        self.assertTrue(
            self.settings.image_dir.glob("unit_icon_unit_100131*"),
            "图标未写入本地缓存",
        )

    async def test_unit_ub_duration_download_and_parse(self):
        normal = await self.service.get_unit_ub_duration(100101)
        plus = await self.service.get_unit_ub_duration(100101, ub_kind="ub_plus")
        self.assertGreater(normal, 0)
        self.assertGreater(plus, 0)
        self.assertAlmostEqual(normal, 4.366667, places=5)
        self.assertAlmostEqual(plus, 6.0, places=5)

        version = int(self.service.database.ver)
        self.assertTrue(
            (
                self.settings.asset_dir
                / str(version)
                / "a"
                / "spine_100101_battle.cysp.unity3d"
            ).is_file(),
            "UB 原始资源包未按版本号缓存",
        )
        self.assertTrue(
            (self.settings.ub_dir / str(version) / "100101.json").is_file(),
            "UB 时长解析结果未按版本号缓存",
        )


if __name__ == "__main__":
    unittest.main()

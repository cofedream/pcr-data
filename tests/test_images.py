"""ImageManager：角色图标编号归一、缓存命中与失败降级。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from PIL import Image

from pcr_data import DataSettings, ImageManager


class FakeAssets:
    def __init__(self):
        self.unit_calls = []
        self.equipment_calls = []
        self.ex_calls = []
        self.image_calls = []
        self.unit_result = None
        self.equipment_result = None
        self.ex_result = None
        self.image_result = None
        self.error = None

    async def unit_icon(self, unit_id):
        self.unit_calls.append(unit_id)
        if self.error:
            raise self.error
        return self.unit_result

    async def equipment_icon(self, equip_id):
        self.equipment_calls.append(equip_id)
        if self.error:
            raise self.error
        return self.equipment_result

    async def ex_equip_icon(self, equip_id):
        self.ex_calls.append(equip_id)
        if self.error:
            raise self.error
        return self.ex_result

    async def get_image(self, prefix, image_name):
        self.image_calls.append((prefix, image_name))
        if self.error:
            raise self.error
        return self.image_result


class ImageManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.settings = DataSettings.load(self.tmpdir.name)
        self.assets = FakeAssets()
        self.manager = ImageManager(self.settings, self.assets)

    def test_normalize_unit_icon(self):
        normalize = ImageManager.normalize_unit_icon
        self.assertEqual(normalize(100101, 3), 100131)
        self.assertEqual(normalize(1001, 3), 100131)
        self.assertEqual(normalize(1001, 6), 100161)
        self.assertEqual(normalize(1001, 1), 100111)
        # 不支持的星级回落到不大于它的最大可用星级
        self.assertEqual(normalize(1001, 5), 100131)
        self.assertEqual(normalize(1001, 0), 100131)

    async def test_cached_unit_icon_is_read_without_download(self):
        path = self.manager.unit_icon_path(100101, 3)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8), (1, 2, 3)).save(path)
        image = await self.manager.get_unit_icon(100101, 3)
        self.assertIsNotNone(image)
        self.assertEqual(self.assets.unit_calls, [])

    async def test_fetch_unit_icon_saves_png(self):
        self.assets.unit_result = Image.new("RGB", (16, 16), (10, 20, 30))
        image = await self.manager.get_unit_icon(100101, 3)
        self.assertIsNotNone(image)
        self.assertEqual(self.assets.unit_calls, [100131])
        self.assertTrue(self.manager.unit_icon_path(100101, 3).is_file())

    async def test_unit_icon_failure_returns_none(self):
        self.assets.error = RuntimeError("boom")
        self.assertIsNone(await self.manager.get_unit_icon(100101, 3))
        self.assertFalse(self.manager.unit_icon_path(100101, 3).exists())

    async def test_equipment_icon_and_cache(self):
        self.assets.equipment_result = Image.new("RGB", (8, 8), (0, 0, 0))
        image = await self.manager.get_equipment_icon(140000)
        self.assertIsNotNone(image)
        self.assertEqual(self.assets.equipment_calls, [140000])
        self.assertTrue(self.manager.equipment_icon_path(140000).is_file())
        # 第二次命中缓存
        await self.manager.get_equipment_icon(140000)
        self.assertEqual(self.assets.equipment_calls, [140000])

    async def test_ex_equip_icon_and_generic_image(self):
        self.assets.ex_result = Image.new("RGB", (8, 8), (0, 0, 0))
        image = await self.manager.get_ex_equip_icon(4101101)
        self.assertIsNotNone(image)
        self.assertEqual(self.assets.ex_calls, [4101101])
        self.assertTrue(self.manager.ex_equip_icon_path(4101101).is_file())

        self.assets.image_result = Image.new("RGB", (8, 8), (5, 5, 5))
        image = await self.manager.get_image("banner", "foo.png")
        self.assertIsNotNone(image)
        self.assertEqual(self.assets.image_calls, [("banner", "foo.png")])
        self.assertTrue((self.settings.image_dir / "banner_foo.png").is_file())


if __name__ == "__main__":
    unittest.main()

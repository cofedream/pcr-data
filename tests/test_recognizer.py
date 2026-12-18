"""UnitRecognizer：特征形状、增量模板更新与持久化。"""

import pickle
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from pcr_data import UnitCell, UnitRecognizer


def gradient_image(width=128, height=128, seed=0):
    x = np.linspace(0, 255, width, dtype=np.int64)
    y = np.linspace(0, 255, height, dtype=np.int64)
    xx, yy = np.meshgrid(x, y)
    arr = np.stack(
        [
            (xx + seed * 10) % 256,
            (yy + seed * 20) % 256,
            ((xx + yy) // 2 + seed * 30) % 256,
        ],
        axis=-1,
    ).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


class RecognizerFeatureTests(unittest.TestCase):
    def test_compute_hash_shape_and_determinism(self):
        image = gradient_image()
        first = UnitRecognizer.compute_hash(image)
        second = UnitRecognizer.compute_hash(image.copy())
        self.assertEqual(first.shape, (256,))
        self.assertEqual(first.dtype, np.uint8)
        np.testing.assert_array_equal(first, second)

    def test_process_image_shapes_and_ranges(self):
        cell = UnitRecognizer.process_image(gradient_image())
        self.assertEqual(cell.hist.shape, (30, 32))
        self.assertEqual(cell.hist.dtype, np.float32)
        self.assertGreaterEqual(float(cell.hist.min()), 0.0)
        self.assertLessEqual(float(cell.hist.max()), 1.0)
        self.assertEqual(cell.template.shape, (71, 89))
        self.assertEqual(cell.template.dtype, np.uint8)
        self.assertEqual(cell.arr_hash.shape, (256,))
        self.assertEqual(len(cell.md5), 32)


class RecognizerUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_incremental_and_persist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "unit_recognizer.pkl"
            recognizer = UnitRecognizer(path)
            calls = []

            async def getter(unit_id, star):
                calls.append((unit_id, star))
                return gradient_image(seed=unit_id + star)

            count = await recognizer.update([100101], getter)
            self.assertEqual(count, 3)
            self.assertEqual(sorted(calls), [(1001, 1), (1001, 3), (1001, 6)])
            self.assertTrue(path.is_file())
            self.assertIn("100131", {str(key) for key in recognizer.templates})

            # 已有模板不再重复获取
            async def fail_getter(unit_id, star):
                raise AssertionError("should not fetch existing icon")

            self.assertEqual(await recognizer.update([100101], fail_getter), 3)

            # 新角色只补新增模板
            async def new_getter(unit_id, star):
                calls.append((unit_id, star))
                return gradient_image(seed=unit_id + star)

            count = await recognizer.update([100101, 100201], new_getter)
            self.assertEqual(count, 6)
            self.assertEqual(sorted(calls[-3:]), [(1002, 1), (1002, 3), (1002, 6)])

            # 重新从磁盘加载仍是同样数量的模板
            reloaded = UnitRecognizer(path)
            self.assertEqual(len(reloaded.templates), 6)

    async def test_failed_icon_does_not_break_update(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            recognizer = UnitRecognizer(Path(tmpdir) / "unit_recognizer.pkl")

            async def getter(unit_id, star):
                if star == 3:
                    return None
                return gradient_image(seed=unit_id)

            count = await recognizer.update([100101], getter)
            self.assertEqual(count, 2)

    def test_loads_autopcr_unit_cell_cache_directly(self):
        """直接读取 autopcr 缓存的 UnitCell 类路径，不需要先 migrate。"""

        class FakeUnitCell:
            pass

        FakeUnitCell.__module__ = "autopcr.util.unit_recognizer"
        FakeUnitCell.__qualname__ = "UnitCell"
        module = types.ModuleType("autopcr.util.unit_recognizer")
        module.UnitCell = FakeUnitCell
        obj = FakeUnitCell()
        obj.hist = np.zeros((30, 32), dtype=np.float32)
        obj.template = np.zeros((71, 89), dtype=np.uint8)
        obj.arr_hash = np.zeros((256,), dtype=np.uint8)
        obj.md5 = "0" * 32
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "unit_recognizer.pkl"
            with patch.dict(
                sys.modules,
                {
                    "autopcr": types.ModuleType("autopcr"),
                    "autopcr.util": types.ModuleType("autopcr.util"),
                    "autopcr.util.unit_recognizer": module,
                },
            ):
                with open(path, "wb") as fp:
                    pickle.dump({100131: obj}, fp)
            templates = UnitRecognizer(path).templates
            self.assertEqual(set(templates), {100131})
            self.assertIsInstance(templates[100131], UnitCell)
            self.assertEqual(templates[100131].md5, "0" * 32)

    async def test_force_rebuild_all(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            recognizer = UnitRecognizer(Path(tmpdir) / "unit_recognizer.pkl")

            async def getter(unit_id, star):
                return gradient_image(seed=star)

            await recognizer.update([100101], getter)
            calls = []

            async def force_getter(unit_id, star):
                calls.append(star)
                return gradient_image(seed=star)

            count = await recognizer.update([100101], force_getter, force=True)
            self.assertEqual(count, 3)
            self.assertEqual(calls, [1, 3, 6])


if __name__ == "__main__":
    unittest.main()

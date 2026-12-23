"""角色基础数据与装备槽位接口。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from pcr_data import (
    DataService,
    DataSettings,
    DatabaseError,
    UnitFact,
    read_unit_equipment_slots,
    read_unit_facts,
)

from helpers import prepare_master_database


def create_units_db(path: Path, *, with_tables: bool = True):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        if with_tables:
            conn.execute(
                "CREATE TABLE unit_data ("
                "unit_id INTEGER PRIMARY KEY, unit_name TEXT, "
                "atk_type INTEGER, search_area_width INTEGER)"
            )
            conn.executemany(
                "INSERT INTO unit_data VALUES (?, ?, ?, ?)",
                [
                    (100101, "日和莉", 1, 200),
                    (100102, "另一形态", 1, 100),
                    (100201, "", 2, 0),
                    (100301, "未知类型", 0, 9999),
                    (100401, "无站位", 3, None),
                    (100501, "浮点站位", 2, 200.5),
                    (99999, "过小ID", 1, 100),
                    (100000001, "过大ID", 1, 100),
                ],
            )
            conn.execute(
                "CREATE TABLE unit_promotion ("
                "unit_id INTEGER, promotion_level INTEGER, "
                "equip_slot_1 INTEGER, equip_slot_2 INTEGER, "
                "equip_slot_3 INTEGER, equip_slot_4 INTEGER, "
                "equip_slot_5 INTEGER, equip_slot_6 INTEGER)"
            )
            conn.executemany(
                "INSERT INTO unit_promotion VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (100101, 1, 0, 999999, 1001, 2, 185, 999998),
                    (100101, 2, 1, 2, 3, 4, 5, 6),
                    (100201, 1, "bad", 2, 3, 4, 5, 6),
                    (100301, 1, 1, 2, 3, 4, 5, 6),
                    (100301, 1, 1, 2, 3, 4, 5, 6),
                ],
            )
        conn.commit()
    finally:
        conn.close()


class UnitFactTests(unittest.TestCase):
    def test_read_unit_facts_filters_and_derives(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "units.db"
            create_units_db(path)
            facts = read_unit_facts(path)
            self.assertEqual(
                [fact.unit_id for fact in facts],
                [100101, 100102, 100201, 100301, 100401, 100501],
            )
            base_facts = read_unit_facts(path, base_form_only=True)
            self.assertEqual(
                [fact.unit_id for fact in base_facts],
                [100101, 100201, 100301, 100401, 100501],
            )
            by_id = {fact.unit_id: fact for fact in facts}
            first = by_id[100101]
            self.assertIsInstance(first, UnitFact)
            self.assertEqual(first.character_id, 1001)
            self.assertEqual(first.damage_type, "PHYSICAL")
            self.assertEqual(first.search_area_width, 200)

            magic = by_id[100201]
            self.assertEqual(magic.unit_name, "")
            self.assertEqual(magic.damage_type, "MAGIC")
            self.assertEqual(magic.search_area_width, 0)

            unknown_atk = by_id[100301]
            self.assertEqual(unknown_atk.atk_type, 0)
            self.assertIsNone(unknown_atk.damage_type)
            self.assertIsNone(unknown_atk.search_area_width)

            none_width = by_id[100401]
            self.assertEqual(none_width.atk_type, 3)
            self.assertIsNone(none_width.damage_type)
            self.assertIsNone(none_width.search_area_width)

            float_width = by_id[100501]
            self.assertEqual(float_width.search_area_width, 200.5)
            self.assertEqual(float_width.to_dict()["character_id"], 1005)

    def test_missing_table_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "empty.db"
            create_units_db(path, with_tables=False)
            with self.assertRaises(DatabaseError):
                read_unit_facts(path)


class UnitEquipmentSlotTests(unittest.TestCase):
    def test_slots_true_false_rules(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "units.db"
            create_units_db(path)
            self.assertEqual(
                read_unit_equipment_slots(path, 100101, 1),
                [False, False, True, True, True, True],
            )
            self.assertEqual(
                read_unit_equipment_slots(path, 100101, 2),
                [True, True, True, True, True, True],
            )

    def test_slots_errors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "units.db"
            create_units_db(path)
            with self.assertRaises(DatabaseError):
                read_unit_equipment_slots(path, 109901, 1)
            with self.assertRaises(DatabaseError):
                read_unit_equipment_slots(path, 100201, 1)
            with self.assertRaises(DatabaseError):
                read_unit_equipment_slots(path, 100301, 1)


class UnitServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_methods(self):
        class FakeAssets:
            async def latest_manifest_version(self):
                return 202601010000

            def set_version(self, ver):
                pass

            async def ensure_loaded(self, ver=None):
                pass

            async def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            create_units_db(settings.db_dir / "202601010000.db")
            prepare_master_database(settings.db_dir / "202601010000.db")
            service = DataService(settings, assets=FakeAssets())
            await service.init()
            facts = await service.get_unit_facts()
            self.assertEqual(len(facts), 6)
            base_facts = await service.get_unit_facts(base_form_only=True)
            self.assertEqual(len(base_facts), 5)
            self.assertEqual(
                await service.get_unit_equipment_slots(100101, 1),
                [False, False, True, True, True, True],
            )
            await service.close()


if __name__ == "__main__":
    unittest.main()

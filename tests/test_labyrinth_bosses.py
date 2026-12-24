"""黎明界区域 BOSS 目录接口。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from pcr_data import (
    DatabaseError,
    DataService,
    DataSettings,
    LabyrinthBoss,
    read_labyrinth_bosses,
)

from helpers import prepare_master_database


def create_boss_db(path: Path, *, bad_cycle: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE labyrinth_quest_data ("
            "quest_id INTEGER, wave_group_id INTEGER, quest_type INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_quest_data VALUES (?, ?, ?)",
            [
                (770330101, 770330101, 3),
                # 同一个 BOSS 波次的第二个关卡编号
                (770330102, 770330101, 3),
                (770330201, 770330201, 3),
                (770330301, 770330301, 3),
                (770530101, 770530101, 3),
                (770530201, 770530201, 3),
                (770530301, 770530301, 3),
                # 非 BOSS 关卡不参与
                (770120101, 770120101, 2),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_wave_group_data ("
            "wave_group_id INTEGER, enemy_id_1 INTEGER, enemy_id_2 INTEGER, "
            "enemy_id_3 INTEGER, enemy_id_4 INTEGER, enemy_id_5 INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_wave_group_data VALUES (?, ?, ?, ?, ?, ?)",
            [
                (770330101, 770330102, 770330101, 0, 0, 0),
                (770330201, 770330201, 770330202, 0, 0, 0),
                (770330301, 770330301, 770330302, 0, 0, 0),
                (770530101, 770530101, 0, 0, 0, 0),
                (770530201, 770530201, 0, 0, 0, 0),
                (770530301, 770530301, 0, 0, 0, 0),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_enemy_parameter ("
            "enemy_id INTEGER, unit_id INTEGER, name TEXT)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_enemy_parameter VALUES (?, ?, ?)",
            [
                (770330101, 301206, "巨型魔像"),
                (770330102, 250700, "魔像"),
                (770330201, 303306, "暗黑滴水嘴兽"),
                (770330202, 251500, "魔界守门人"),
                (770330301, 303306 if bad_cycle else 301206, "巨型魔像"),
                (770330302, 251000, "会动的剑士雕像"),
                (770530101, 302501, "奇美拉"),
                (770530201, 301701, "炸脖龙"),
                (770530301, 302501, "奇美拉"),
                (770120101, 250101, "普通敌人"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class LabyrinthBossTests(unittest.TestCase):
    def test_read_bosses_collapses_cycles_and_keeps_first_order(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "labyrinth.db"
            create_boss_db(path)
            bosses = read_labyrinth_bosses(path)
            self.assertEqual(
                [
                    (boss.area, boss.ordinal, boss.unit_id, boss.name)
                    for boss in bosses
                ],
                [
                    (3, 1, 301206, "巨型魔像"),
                    (3, 2, 303306, "暗黑滴水嘴兽"),
                    (5, 1, 302501, "奇美拉"),
                    (5, 2, 301701, "炸脖龙"),
                ],
            )
            self.assertIsInstance(bosses[0], LabyrinthBoss)
            self.assertEqual(
                bosses[0].to_dict(),
                {
                    "unit_id": 301206,
                    "name": "巨型魔像",
                    "area": 3,
                    "ordinal": 1,
                },
            )

    def test_areas_filter(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "labyrinth.db"
            create_boss_db(path)
            bosses = read_labyrinth_bosses(path, areas=[5])
            self.assertEqual(
                [(boss.area, boss.ordinal, boss.unit_id) for boss in bosses],
                [(5, 1, 302501), (5, 2, 301701)],
            )
            self.assertEqual(read_labyrinth_bosses(path, areas=[]), [])

    def test_inconsistent_cycle_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "labyrinth.db"
            create_boss_db(path, bad_cycle=True)
            with self.assertRaises(DatabaseError):
                read_labyrinth_bosses(path)

    def test_missing_or_empty_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "labyrinth.db"
            create_boss_db(path)
            conn = sqlite3.connect(str(path))
            try:
                conn.execute("DELETE FROM labyrinth_wave_group_data")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                read_labyrinth_bosses(path)
            with self.assertRaises(DatabaseError):
                read_labyrinth_bosses(Path(tmpdir) / "missing.db")


class FakeAssets:
    def __init__(self):
        self.ver = None

    def set_version(self, ver):
        self.ver = ver

    async def ensure_loaded(self, ver=None):
        pass

    async def close(self):
        pass


class LabyrinthBossServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = DataSettings.load(self.tmpdir.name)
        path = self.settings.db_dir / "202601010000.db"
        create_boss_db(path)
        prepare_master_database(path)
        self.service = DataService(self.settings, assets=FakeAssets())
        await self.service.init()

    async def asyncTearDown(self):
        await self.service.close()
        self.tmpdir.cleanup()

    async def test_service_method(self):
        bosses = await self.service.get_labyrinth_bosses(areas=[3])
        self.assertEqual(
            [(boss.area, boss.ordinal, boss.unit_id) for boss in bosses],
            [(3, 1, 301206), (3, 2, 303306)],
        )


if __name__ == "__main__":
    unittest.main()

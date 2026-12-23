"""黎明界 EX 关卡敌人接口。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from pcr_data import (
    DatabaseError,
    LabyrinthExQuestEnemy,
    read_labyrinth_ex_quest_enemies,
)


def create_ex_db(path: Path):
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
                (770120101, 770120101, 2),
                (770120701, 770120701, 2),
                (770320201, 770320201, 2),
                (770620101, 770620101, 2),
                (770120102, 770120101, 1),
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
                (770120101, 7101, 0, 0, 0, 0),
                (770120701, 7201, 7202, 0, 0, 0),
                (770320201, 7301, 7301, 0, 0, 0),
                (770620101, 7901, 0, 0, 0, 0),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_enemy_parameter ("
            "enemy_id INTEGER, name TEXT)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_enemy_parameter VALUES (?, ?)",
            [
                (7101, "幽灵领主 "),
                (7201, "树妖"),
                (7202, "沙铠野猪"),
                (7301, "多敌关卡敌人"),
                (7901, "域外敌人"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class LabyrinthExQuestTests(unittest.TestCase):
    def test_read_ex_quest_enemies(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "labyrinth.db"
            create_ex_db(path)
            enemies = read_labyrinth_ex_quest_enemies(path)
            self.assertTrue(enemies)
            self.assertIsInstance(enemies[0], LabyrinthExQuestEnemy)
            by_quest = {}
            for enemy in enemies:
                by_quest.setdefault(enemy.quest_id, []).append(enemy)

            # quest_type=1 不返回；默认返回全部区域
            self.assertNotIn(770120102, by_quest)
            self.assertIn(770620101, by_quest)
            self.assertEqual(by_quest[770620101][0].region, 6)
            filtered = read_labyrinth_ex_quest_enemies(
                path, regions=range(1, 6)
            )
            self.assertNotIn(770620101, {item.quest_id for item in filtered})
            # 单敌波次：原始名称不去空白
            single = by_quest[770120101][0]
            self.assertEqual(single.region, 1)
            self.assertEqual(single.enemy_id, 7101)
            self.assertEqual(single.enemy_name, "幽灵领主 ")
            self.assertTrue(single.single_enemy)
            self.assertEqual(single.wave_group_id, 770120101)
            # 多敌波次返回两行，single_enemy=False
            self.assertEqual(
                [(item.enemy_id, item.single_enemy) for item in by_quest[770120701]],
                [(7201, False), (7202, False)],
            )
            # 同一敌人占多个槽位只返回一行，但仍是多敌槽位结构
            self.assertEqual(len(by_quest[770320201]), 1)
            self.assertEqual(by_quest[770320201][0].region, 3)
            self.assertFalse(by_quest[770320201][0].single_enemy)

    def test_missing_or_empty_tables_raise(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "missing.db"
            sqlite3.connect(str(missing)).close()
            with self.assertRaises(DatabaseError):
                read_labyrinth_ex_quest_enemies(missing)

            empty = Path(tmpdir) / "empty.db"
            conn = sqlite3.connect(str(empty))
            try:
                conn.execute(
                    "CREATE TABLE labyrinth_quest_data ("
                    "quest_id INTEGER, wave_group_id INTEGER, quest_type INTEGER)"
                )
                conn.execute(
                    "CREATE TABLE labyrinth_wave_group_data ("
                    "wave_group_id INTEGER, enemy_id_1 INTEGER, enemy_id_2 INTEGER, "
                    "enemy_id_3 INTEGER, enemy_id_4 INTEGER, enemy_id_5 INTEGER)"
                )
                conn.execute(
                    "CREATE TABLE labyrinth_enemy_parameter ("
                    "enemy_id INTEGER, name TEXT)"
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                read_labyrinth_ex_quest_enemies(empty)

            conn = sqlite3.connect(str(empty))
            try:
                conn.execute(
                    "INSERT INTO labyrinth_quest_data VALUES (770120102, 770120101, 1)"
                )
                conn.execute(
                    "INSERT INTO labyrinth_wave_group_data VALUES "
                    "(770120101, 7101, 0, 0, 0, 0)"
                )
                conn.execute(
                    "INSERT INTO labyrinth_enemy_parameter VALUES (7101, '敌人')"
                )
                conn.commit()
            finally:
                conn.close()
            self.assertEqual(read_labyrinth_ex_quest_enemies(empty), [])


if __name__ == "__main__":
    unittest.main()

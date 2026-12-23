"""公会战与角色养成长表接口。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from pcr_data import (
    ClanBattleBoss,
    ClanBattleMap,
    ClanBattlePeriod,
    DataService,
    DataSettings,
    DatabaseError,
    ExEquipmentEnhanceLevel,
    ExperienceTalentLevel,
    TalentSkillNode,
    TeamSkillNode,
    UnitRoleMasteryEnhancement,
    UnitRoleMasterySlot,
    read_clan_battle_boss,
    read_clan_battle_bosses,
    read_clan_battle_maps,
    read_clan_battle_periods,
    read_ex_equipment,
    read_ex_equipment_enhance_levels,
    read_experience_talent_levels,
    read_talent_skill_nodes,
    read_team_skill_nodes,
    read_unit_role_mastery_enhancements,
    read_unit_role_mastery_slots,
)

from helpers import prepare_master_database


def create_clan_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE clan_battle_period ("
            "clan_battle_id INTEGER, period INTEGER, "
            "start_time TEXT, end_time TEXT)"
        )
        conn.executemany(
            "INSERT INTO clan_battle_period VALUES (?, ?, ?, ?)",
            [
                (1095, 1, "2026/12/25 5:00:00", "2026/12/29 23:59:59"),
                (1094, 1, "2026/11/25 5:00:00", "2026/11/29 23:59:59"),
            ],
        )

        map_columns = [
            "id", "clan_battle_id", "difficulty", "phase",
            "lap_num_from", "lap_num_to",
            "param_adjust_id", "param_adjust_interval",
            "boss_id_1", "boss_id_2", "boss_id_3", "boss_id_4", "boss_id_5",
            "wave_group_id_1", "wave_group_id_2", "wave_group_id_3",
            "wave_group_id_4", "wave_group_id_5",
        ]
        conn.execute(
            "CREATE TABLE clan_battle_2_map_data ("
            + ", ".join(f"{column} INTEGER" for column in map_columns)
            + ")"
        )
        conn.executemany(
            "INSERT INTO clan_battle_2_map_data VALUES ("
            + ",".join("?" for _ in map_columns)
            + ")",
            [
                (
                    453, 1095, 1, 1, -2, -2, 0, 0,
                    10950101, 10950102, 10950103, 10950104, 10950105,
                    401069661, 401069671, 401069681, 401069691, 401069701,
                ),
                (
                    455, 1095, 1, 2, 2, 6, 0, 0,
                    10950101, 10950102, 10950103, 10950104, 10950105,
                    401069711, 401069721, 401069731, 401069741, 401069751,
                ),
                (
                    456, 1095, 1, 3, 7, 22, 0, 0,
                    10950101, 10950102, 10950103, 10950104, 10950105,
                    401069761, 401069771, 401069781, 401069791, 401069801,
                ),
                (
                    457, 1095, 1, 4, 23, -1, 0, 0,
                    10950101, 10950102, 10950103, 10950104, 10950105,
                    401069811, 401069821, 401069831, 401069841, 401069851,
                ),
            ],
        )
        conn.execute(
            "CREATE TABLE clan_battle_2_boss_data ("
            "boss_id INTEGER, clan_battle_id INTEGER, "
            "difficulty INTEGER, order_num INTEGER)"
        )
        conn.executemany(
            "INSERT INTO clan_battle_2_boss_data VALUES (?, ?, ?, ?)",
            [
                (10950101, 1095, 1, 1),
                (10950102, 1095, 1, 2),
                (10950103, 1095, 1, 3),
                (10950104, 1095, 1, 4),
                (10950105, 1095, 1, 5),
                (10950199, 1095, 1, 1),
            ],
        )
        conn.execute(
            "CREATE TABLE wave_group_data ("
            "id INTEGER, wave_group_id INTEGER, "
            "enemy_id_1 INTEGER, enemy_id_2 INTEGER, enemy_id_3 INTEGER, "
            "enemy_id_4 INTEGER, enemy_id_5 INTEGER)"
        )
        conn.executemany(
            "INSERT INTO wave_group_data VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 401069811, 5001, 0, 0, 0, 0),
                (2, 401069821, 5002, 0, 0, 0, 0),
                (3, 401069831, 5003, 0, 0, 0, 0),
                (4, 401069841, 5004, 0, 0, 0, 0),
                (5, 401069851, 5005, 0, 0, 0, 0),
                (6, 401069861, 5006, 5007, 0, 0, 0),
                (7, 401069871, 5008, 0, 0, 0, 0),
            ],
        )
        conn.execute(
            "CREATE TABLE enemy_parameter ("
            "enemy_id INTEGER, name TEXT, unit_id INTEGER, level INTEGER)"
        )
        conn.executemany(
            "INSERT INTO enemy_parameter VALUES (?, ?, ?, ?)",
            [
                (5001, "Boss1", 301001, 400),
                (5002, "Boss2", 301002, 410),
                (5003, "Boss3", 301003, 420),
                (5004, "Boss4", 301004, 430),
                (5005, "Boss5", 301005, 440),
                (5006, "Multi", 301006, 450),
                (5007, "Multi2", 301007, 450),
                (5008, "EnemyName", 301008, 460),
            ],
        )
        conn.execute(
            "CREATE TABLE unit_enemy_data (unit_id INTEGER, unit_name TEXT)"
        )
        conn.executemany(
            "INSERT INTO unit_enemy_data VALUES (?, ?)",
            [
                (301001, "Boss1"),
                (301002, "Boss2"),
                (301003, "Boss3"),
                (301004, "Boss4"),
                (301005, "Boss5"),
                (301006, "Multi"),
                (301007, "Multi2"),
                (301008, "UnitEnemyName"),
            ],
        )
        conn.execute(
            "CREATE TABLE ex_equipment_enhance_data ("
            "rarity INTEGER, enhance_level INTEGER, "
            "rankup_level INTEGER, total_point INTEGER)"
        )
        conn.executemany(
            "INSERT INTO ex_equipment_enhance_data VALUES (?, ?, ?, ?)",
            [
                (1, 2, 0, 400),
                (1, 1, 0, 150),
                (2, 1, 1, 300),
                (2, 2, 2, 600),
            ],
        )
        conn.execute(
            "CREATE TABLE experience_talent_level ("
            "talent_level INTEGER, total_point INTEGER, "
            "total_enhance_value INTEGER)"
        )
        conn.executemany(
            "INSERT INTO experience_talent_level VALUES (?, ?, ?)",
            [(2, 5, 40), (1, 0, 0)],
        )
        conn.execute(
            "CREATE TABLE talent_skill_node ("
            "node_id INTEGER, page_num INTEGER, "
            "enhance_level_id_1 INTEGER, enhance_level_id_2 INTEGER, "
            "enhance_level_id_3 INTEGER, enhance_level_id_4 INTEGER, "
            "enhance_level_id_5 INTEGER)"
        )
        conn.executemany(
            "INSERT INTO talent_skill_node VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(2, 1, 201, 0, 0, 0, 0), (1, 1, 101, 102, 103, 104, 105)],
        )
        conn.execute(
            "CREATE TABLE team_skill_node ("
            "node_id INTEGER, pre_node_id INTEGER, "
            "enhance_level_id_1 INTEGER, enhance_level_id_2 INTEGER, "
            "enhance_level_id_3 INTEGER, enhance_level_id_4 INTEGER, "
            "enhance_level_id_5 INTEGER)"
        )
        conn.executemany(
            "INSERT INTO team_skill_node VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(2, 1, 201, 0, 0, 0, 0), (1, 0, 101, 0, 0, 0, 0)],
        )
        conn.execute(
            "CREATE TABLE unit_role_mastery_id ("
            "mastery_id INTEGER, unit_role_id INTEGER, slot_id INTEGER)"
        )
        conn.executemany(
            "INSERT INTO unit_role_mastery_id VALUES (?, ?, ?)",
            [(10102, 1, 2), (10101, 1, 1), (99999, 0, 0)],
        )
        conn.execute(
            "CREATE TABLE unit_role_mastery_enhance_data ("
            "mastery_id INTEGER, slot_level INTEGER, enhance_level INTEGER, "
            "enhance_value_1 INTEGER, enhance_value_2 INTEGER, "
            "role_param_type_1 INTEGER, role_param_type_2 INTEGER)"
        )
        conn.executemany(
            "INSERT INTO unit_role_mastery_enhance_data VALUES "
            "(?, ?, ?, ?, ?, ?, ?)",
            [
                (10101, 1, 1, 360, 0, 2, 0),
                (10101, 1, 0, 300, 0, 2, 0),
                (10102, 2, 0, 500, 10, 3, 4),
            ],
        )
        conn.execute(
            "CREATE TABLE ex_equipment_data ("
            "ex_equipment_id INTEGER PRIMARY KEY, name TEXT, "
            "rarity INTEGER, category INTEGER, description TEXT, "
            "talent_id INTEGER, restriction_id INTEGER, "
            "is_force_protected INTEGER, clan_battle_equip_flag INTEGER)"
        )
        conn.executemany(
            "INSERT INTO ex_equipment_data VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (4101101, "木剑", 1, 101, "desc", 0, 0, 0, 0),
                (4101201, "彩装", 5, 101, "desc", 0, 0, 0, 1),
            ],
        )
        conn.execute(
            "CREATE TABLE ex_equipment_sub_status_group ("
            "ex_equipment_id INTEGER, group_id INTEGER)"
        )
        conn.executemany(
            "INSERT INTO ex_equipment_sub_status_group VALUES (?, ?)",
            [(4101101, 1004)],
        )
        conn.commit()
    finally:
        conn.close()


class ClanBattleReadTests(unittest.TestCase):
    def test_periods_and_maps(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "clan.db"
            create_clan_db(path)
            periods = read_clan_battle_periods(path)
            self.assertEqual(
                [period.clan_battle_id for period in periods], [1094, 1095]
            )
            self.assertIsInstance(periods[-1], ClanBattlePeriod)
            self.assertEqual(periods[-1].start_time, "2026/12/25 5:00:00")

            maps = read_clan_battle_maps(path, 1095)
            self.assertEqual([item.map_id for item in maps], [455, 456, 457])
            self.assertIsInstance(maps[0], ClanBattleMap)
            self.assertEqual(maps[0].phase, "B")
            self.assertEqual(maps[0].lap_num_from, 2)
            self.assertEqual(maps[0].lap_num_to, 6)
            self.assertEqual(
                maps[0].boss_ids,
                (10950101, 10950102, 10950103, 10950104, 10950105),
            )
            self.assertEqual(maps[0].wave_group_ids[0], 401069711)
            self.assertEqual(maps[0].param_adjust_id, 0)
            self.assertEqual(maps[-1].phase, "D")
            self.assertIsNone(maps[-1].lap_num_to)
            self.assertEqual(read_clan_battle_maps(path, 999), [])

    def test_read_boss_and_bosses(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "clan.db"
            create_clan_db(path)
            boss = read_clan_battle_boss(path, 457, 1)
            self.assertIsInstance(boss, ClanBattleBoss)
            self.assertEqual(boss.slot, 1)
            self.assertEqual(boss.boss_id, 10950101)
            self.assertEqual(boss.wave_group_id, 401069811)
            self.assertEqual(boss.enemy_id, 5001)
            self.assertEqual(boss.unit_id, 301001)
            self.assertEqual(boss.name, "Boss1")
            self.assertEqual(boss.level, 400)
            bosses = read_clan_battle_bosses(path, 457)
            self.assertEqual([item.slot for item in bosses], [1, 2, 3, 4, 5])
            self.assertEqual(bosses[4].name, "Boss5")
            self.assertEqual(bosses[4].level, 440)

    def test_boss_errors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "clan.db"
            create_clan_db(path)
            with self.assertRaises(ValueError):
                read_clan_battle_boss(path, 457, 0)
            with self.assertRaises(ValueError):
                read_clan_battle_boss(path, 457, 6)
            with self.assertRaises(DatabaseError):
                read_clan_battle_boss(path, 999, 1)

            conn = sqlite3.connect(str(path))
            try:
                # 多敌波次
                conn.execute(
                    "UPDATE clan_battle_2_map_data SET wave_group_id_2 = ? "
                    "WHERE id = 457",
                    (401069861,),
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                read_clan_battle_boss(path, 457, 2)
            with self.assertRaises(DatabaseError):
                read_clan_battle_bosses(path, 457)

            conn = sqlite3.connect(str(path))
            try:
                # 名称不一致
                conn.execute(
                    "UPDATE clan_battle_2_map_data SET wave_group_id_2 = ? "
                    "WHERE id = 457",
                    (401069871,),
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                read_clan_battle_boss(path, 457, 2)
            unchecked = read_clan_battle_boss(
                path, 457, 2, validate_name=False
            )
            self.assertEqual(unchecked.name, "UnitEnemyName")
            self.assertEqual(
                len(read_clan_battle_bosses(path, 457, validate_name=False)),
                5,
            )


class GrowthAndExTests(unittest.TestCase):
    def test_ex_enhance_levels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "clan.db"
            create_clan_db(path)
            levels = read_ex_equipment_enhance_levels(path, 1)
            self.assertEqual(
                levels,
                [
                    ExEquipmentEnhanceLevel(1, 0, 150),
                    ExEquipmentEnhanceLevel(2, 0, 400),
                ],
            )
            self.assertEqual(read_ex_equipment_enhance_levels(path, 99), [])

    def test_ex_equipment_sub_status_group(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "clan.db"
            create_clan_db(path)
            items = {
                item.ex_equipment_id: item for item in read_ex_equipment(path)
            }
            self.assertEqual(items[4101101].sub_status_group_id, 1004)
            self.assertIsNone(items[4101201].sub_status_group_id)
            self.assertEqual(
                items[4101101].to_dict()["sub_status_group_id"], 1004
            )

            conn = sqlite3.connect(str(path))
            try:
                conn.execute(
                    "INSERT INTO ex_equipment_sub_status_group VALUES (4101101, 1005)"
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                read_ex_equipment(path)

    def test_growth_tables(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "clan.db"
            create_clan_db(path)
            levels = read_experience_talent_levels(path)
            self.assertEqual(levels[0], ExperienceTalentLevel(1, 0, 0))
            self.assertEqual(levels[1], ExperienceTalentLevel(2, 5, 40))

            talent_nodes = read_talent_skill_nodes(path)
            self.assertEqual(
                talent_nodes[0],
                TalentSkillNode(1, 1, (101, 102, 103, 104, 105)),
            )
            self.assertEqual(talent_nodes[1].enhance_level_ids, (201, 0, 0, 0, 0))

            team_nodes = read_team_skill_nodes(path)
            self.assertEqual(
                team_nodes[0], TeamSkillNode(1, 0, (101, 0, 0, 0, 0))
            )

            slots = read_unit_role_mastery_slots(path)
            self.assertEqual(
                slots[0], UnitRoleMasterySlot(0, 0, 99999)
            )
            self.assertEqual(
                slots[1], UnitRoleMasterySlot(1, 1, 10101)
            )

            enhancements = read_unit_role_mastery_enhancements(path)
            self.assertEqual(
                enhancements[0],
                UnitRoleMasteryEnhancement(10101, 1, 0, 300, 0, 2, 0),
            )
            self.assertEqual(
                enhancements[-1],
                UnitRoleMasteryEnhancement(10102, 2, 0, 500, 10, 3, 4),
            )

    def test_missing_optional_columns_and_tables(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "growth.db"
            conn = sqlite3.connect(str(path))
            try:
                conn.execute(
                    "CREATE TABLE unit_role_mastery_enhance_data ("
                    "mastery_id INTEGER, slot_level INTEGER, "
                    "enhance_level INTEGER)"
                )
                conn.execute(
                    "INSERT INTO unit_role_mastery_enhance_data VALUES (1, 2, 3)"
                )
                conn.commit()
            finally:
                conn.close()
            items = read_unit_role_mastery_enhancements(path)
            self.assertEqual(
                items,
                [UnitRoleMasteryEnhancement(1, 2, 3, 0, 0, 0, 0)],
            )
            with self.assertRaises(DatabaseError):
                read_experience_talent_levels(path)


class ClanBattleServiceTests(unittest.IsolatedAsyncioTestCase):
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
            db_path = settings.db_dir / "202601010000.db"
            create_clan_db(db_path)
            prepare_master_database(db_path)
            service = DataService(settings, assets=FakeAssets())
            await service.init()

            self.assertEqual(
                len(await service.get_clan_battle_periods()), 2
            )
            maps = await service.get_clan_battle_maps(1095)
            self.assertEqual(len(maps), 3)
            bosses = await service.get_clan_battle_bosses(maps[-1].map_id)
            self.assertEqual(len(bosses), 5)
            boss = await service.get_clan_battle_boss(maps[-1].map_id, 1)
            self.assertEqual(boss.name, "Boss1")
            self.assertEqual(
                len(await service.get_ex_equipment_enhance_levels(1)), 2
            )
            self.assertEqual(len(await service.get_experience_talent_levels()), 2)
            self.assertEqual(len(await service.get_talent_skill_nodes()), 2)
            self.assertEqual(len(await service.get_team_skill_nodes()), 2)
            self.assertEqual(len(await service.get_unit_role_mastery_slots()), 3)
            self.assertEqual(
                len(await service.get_unit_role_mastery_enhancements()), 3
            )
            info = await service.get_ex_equipment_info(4101101)
            self.assertEqual(info.sub_status_group_id, 1004)
            await service.close()


if __name__ == "__main__":
    unittest.main()

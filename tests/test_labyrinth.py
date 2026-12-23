"""黎明界迷宫 API：已开放难度、可选公会（含开局遗物）、按公会查询可选角色。"""

import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from pcr_data import (
    DatabaseError,
    DataService,
    DataSettings,
    LabyrinthDifficulty,
    LabyrinthEnterReward,
    LabyrinthGuild,
    LabyrinthRelic,
    LabyrinthUnit,
    read_labyrinth_difficulties,
    read_labyrinth_guild_units,
    read_labyrinth_guilds,
)
from pcr_data.labyrinth import SUMMON_SPECIAL_COLUMN

from helpers import prepare_master_database

GUILD_COL = "a86311fc7e8d4d7d4a5349f642cad09fb98bd6dd55917e4778486fbe4ed2afc5"


def create_labyrinth_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE labyrinth_difficulty_data ("
            "difficulty INTEGER, map_group_id INTEGER, score_rate INTEGER, "
            "battle_decrease_time INTEGER, skip_reward_coin INTEGER, "
            "skip_reward_shard INTEGER, skip_reward_token INTEGER, "
            "skip_reward_treasure_box INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_difficulty_data VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, 100, 0, 440, 400, 4000, 4),
                (2, 2, 120, 0, 1100, 1000, 10000, 10),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_enter_guild ("
            "add_relic_id INTEGER, guild_master_id INTEGER, "
            "reward_group_id INTEGER, guild_name TEXT, guild_id INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_enter_guild VALUES (?, ?, ?, ?, ?)",
            [
                (50001, 105801, 1, "美食殿堂", 1),
                (50003, 102801, 7, "咲恋\\n救济院", 3),
                (50005, 106801, 15, "拉比林斯", 5),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_enter_reward ("
            "id INTEGER, reward_group_id INTEGER, reward_type INTEGER, "
            "reward_id INTEGER, reward_num INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_enter_reward VALUES (?, ?, ?, ?, ?)",
            [
                (101, 1, 25, 13000001, 1),
                (102, 1, 26, 40001, 1),
                (103, 1, 28, 99012, 1000),
                (701, 7, 25, 13000009, 1),
                (702, 7, 26, 40003, 1),
                (1501, 15, 25, 13000003, 1),
                (1502, 15, 26, 40005, 1),
                (1503, 15, 28, 99012, 1000),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_relic ("
            "relic_id INTEGER, name TEXT, rarity INTEGER, description TEXT, "
            "effect_description TEXT, relic_mark_id INTEGER, "
            "relic_mark_count INTEGER, effect_group_id INTEGER, price INTEGER, "
            "first_acquisition_jewel INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_relic VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    50001, "公主魅惑", 3, "desc",
                    "物理/魔法攻击力提升（加入角色数×4％、最高100％）",
                    4, 1, 50001, 3200, 10,
                ),
                (
                    40001, "公主之力", 3, "desc",
                    "生命值＋15％\\n物理/魔法造成伤害＋15％",
                    5, 1, 40001, 3200, 10,
                ),
                (
                    50005, "拉比林斯之主", 3, "desc",
                    "挑战开始时随机获得1个★1的迷宫遗物",
                    1, 1, 50005, 3200, 10,
                ),
                (
                    40005, "拉比林斯权能", 3, "desc",
                    "挑战开始时，菈比莉斯塔加入",
                    2, 1, 40005, 3200, 10,
                ),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_relic_effect_group ("
            "effect_group_id INTEGER, effect_id_1 INTEGER, effect_id_2 INTEGER, "
            "effect_id_3 INTEGER, effect_id_4 INTEGER, effect_id_5 INTEGER)"
        )
        conn.execute(
            "INSERT INTO labyrinth_relic_effect_group VALUES (40005, 400051, 0, 0, 0, 0)"
        )
        conn.execute(
            "CREATE TABLE labyrinth_relic_effect ("
            "effect_id INTEGER, effect_type INTEGER, effect_value_1 INTEGER, "
            "effect_value_2 INTEGER, effect_value_3 INTEGER, effect_value_4 INTEGER)"
        )
        conn.execute(
            "INSERT INTO labyrinth_relic_effect VALUES (400051, 2, 40005, 1, 0, 0)"
        )
        conn.execute(
            "CREATE TABLE labyrinth_summon_unit ("
            "item_id INTEGER, name TEXT, description TEXT, summon_type INTEGER, "
            "summon_num INTEGER, price INTEGER, "
            f'"{GUILD_COL}" INTEGER, "{SUMMON_SPECIAL_COLUMN}" INTEGER)'
        )
        conn.executemany(
            "INSERT INTO labyrinth_summon_unit VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    13000001, "【美食殿堂】的选择印记",
                    "能够从【美食殿堂】的角色中选出3人成为同伴。",
                    1, 3, 99999999, 1, 0,
                ),
                (
                    13000009, "【咲恋救济院】的选择印记",
                    "能够从【咲恋救济院】的角色中选出3人成为同伴。",
                    1, 3, 99999999, 9, 0,
                ),
                (
                    13000003, "【拉比林斯】的选择印记",
                    "能够从【拉比林斯】的角色中选出3人成为同伴。",
                    1, 3, 99999999, 3, 0,
                ),
                (
                    31040005, "菈比莉斯塔印记",
                    "能够让菈比莉斯塔成为同伴。",
                    3, 1, 99999999, 0, 40005,
                ),
            ],
        )
        conn.execute("CREATE TABLE unit_data (unit_id INTEGER, unit_name TEXT)")
        conn.executemany(
            "INSERT INTO unit_data VALUES (?, ?)",
            [
                (105801, "佩可莉姆"),
                (105901, "可可萝"),
                (102801, "咲恋"),
                (100101, "日和莉"),
                (106801, "菈比莉斯塔"),
                (121201, "菈比莉斯塔（超负荷）"),
            ],
        )
        conn.execute("CREATE TABLE item_data (item_id INTEGER, item_name TEXT)")
        conn.execute(
            "CREATE TABLE guild (guild_id INTEGER, guild_master INTEGER, "
            "member1 INTEGER, member2 INTEGER, member3 INTEGER)"
        )
        conn.executemany(
            "INSERT INTO guild VALUES (?, ?, ?, ?, ?)",
            [
                (1, 1058, 1058, 1059, 0),
                (9, 1028, 1028, 0, 0),
                (3, 1068, 1068, 1212, 0),
            ],
        )
        conn.execute(
            "CREATE TABLE labyrinth_npc_unit_data ("
            "enhance_id INTEGER, start_time TEXT, unit_id INTEGER)"
        )
        conn.executemany(
            "INSERT INTO labyrinth_npc_unit_data VALUES (?, ?, ?)",
            [
                (1002, "2015/4/1 15:00:00", 105801),
                (1001, "2026/6/1 12:00:00", 105901),
                (1001, "2015/4/1 15:00:00", 102801),
                (1001, "2015/4/1 15:00:00", 100101),
                (1001, "2015/4/1 15:00:00", 106801),
                (1001, "2015/4/1 15:00:00", 121201),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class LabyrinthReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "202601010000.db"
        create_labyrinth_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_difficulties_sorted_and_fields(self):
        items = read_labyrinth_difficulties(self.db_path)
        self.assertEqual([item.difficulty for item in items], [1, 2])
        first = items[0]
        self.assertIsInstance(first, LabyrinthDifficulty)
        self.assertEqual(first.map_group_id, 1)
        self.assertEqual(first.score_rate, 100)
        self.assertEqual(first.skip_reward_coin, 440)
        self.assertEqual(first.skip_reward_shard, 400)
        self.assertEqual(first.skip_reward_token, 4000)
        self.assertEqual(first.skip_reward_treasure_box, 4)
        self.assertEqual(first.to_dict()["difficulty"], 1)

    def test_guilds_clean_name_master_and_unit_count(self):
        guilds = read_labyrinth_guilds(self.db_path)
        self.assertEqual(
            [(g.guild_id, g.guild_name) for g in guilds],
            [(1, "美食殿堂"), (3, "咲恋救济院"), (5, "拉比林斯")],
        )
        first = guilds[0]
        self.assertIsInstance(first, LabyrinthGuild)
        self.assertEqual(first.guild_master_id, 105801)
        self.assertEqual(first.guild_master_name, "佩可莉姆")
        self.assertEqual(first.add_relic_id, 50001)
        self.assertEqual(first.reward_group_id, 1)
        # 105801 + 105901；100101 属于其他公会不计入
        self.assertEqual(first.unit_count, 2)
        self.assertEqual(guilds[1].unit_count, 1)

    def test_guild_start_relics_and_enter_rewards(self):
        guilds = read_labyrinth_guilds(self.db_path)
        first = guilds[0]
        self.assertIsInstance(first.add_relic, LabyrinthRelic)
        self.assertEqual(first.add_relic.name, "公主魅惑")
        self.assertEqual(first.add_relic.effect_description,
                         "物理/魔法攻击力提升（加入角色数×4％、最高100％）")
        self.assertEqual(first.enter_relic.name, "公主之力")
        self.assertEqual(
            [relic.relic_id for relic in first.start_relics], [50001, 40001]
        )
        self.assertEqual(
            [(r.reward_type, r.reward_id, r.reward_num, r.reward_name)
             for r in first.enter_rewards],
            [
                (25, 13000001, 1, "【美食殿堂】的选择印记"),
                (26, 40001, 1, "公主之力"),
                (28, 99012, 1000, ""),
            ],
        )
        self.assertEqual(first.granted_unit_ids, [])

    def test_guild_granted_unit_is_filtered(self):
        guilds = read_labyrinth_guilds(self.db_path)
        last = guilds[2]
        self.assertEqual(last.guild_name, "拉比林斯")
        self.assertEqual([r.name for r in last.start_relics],
                         ["拉比林斯之主", "拉比林斯权能"])
        self.assertEqual(last.granted_unit_ids, [106801])
        # 原始成员 106801、121201，剔除遗物赠送的 106801 后剩 1 个
        self.assertEqual(last.unit_count, 1)
        self.assertEqual(last.to_dict()["enter_relic"]["name"], "拉比林斯权能")

    def test_guild_units_filters_by_start_time(self):
        early = read_labyrinth_guild_units(
            self.db_path, 1, as_of=datetime(2026, 1, 1, 12, 0, 0)
        )
        self.assertEqual([u.unit_id for u in early], [105801])
        self.assertIsInstance(early[0], LabyrinthUnit)
        self.assertEqual(early[0].unit_name, "佩可莉姆")
        self.assertEqual(early[0].guild_id, 1)
        self.assertEqual(early[0].enhance_id, 1002)
        self.assertEqual(early[0].start_time, "2015/4/1 15:00:00")

        later = read_labyrinth_guild_units(
            self.db_path, 1, as_of=datetime(2026, 6, 1, 12, 0, 0)
        )
        self.assertEqual([u.unit_id for u in later], [105801, 105901])
        self.assertEqual(later[1].enhance_id, 1001)
        self.assertEqual(later[1].to_dict()["unit_name"], "可可萝")

        guild3 = read_labyrinth_guild_units(self.db_path, 3)
        self.assertEqual([u.unit_id for u in guild3], [102801])

    def test_guild_units_excludes_granted_by_default(self):
        units = read_labyrinth_guild_units(self.db_path, 5)
        self.assertEqual([u.unit_id for u in units], [121201])
        raw_units = read_labyrinth_guild_units(
            self.db_path, 5, exclude_granted=False
        )
        self.assertEqual([u.unit_id for u in raw_units], [106801, 121201])

    def test_unknown_guild_raises(self):
        with self.assertRaises(DatabaseError):
            read_labyrinth_guild_units(self.db_path, 99)


class FakeAssets:
    def __init__(self):
        self.ver = None
        self.loaded = []

    def set_version(self, ver):
        self.ver = ver

    async def ensure_loaded(self, ver=None):
        self.loaded.append(ver)

    async def close(self):
        pass


class LabyrinthServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = DataSettings.load(self.tmpdir.name)
        create_labyrinth_db(self.settings.db_dir / "202601010000.db")
        prepare_master_database(self.settings.db_dir / "202601010000.db")
        self.service = DataService(self.settings, assets=FakeAssets())
        await self.service.init()

    async def asyncTearDown(self):
        await self.service.close()
        self.tmpdir.cleanup()

    async def test_service_methods(self):
        difficulties = await self.service.get_labyrinth_difficulties()
        self.assertEqual([d.difficulty for d in difficulties], [1, 2])

        guilds = await self.service.get_labyrinth_guilds()
        self.assertEqual(len(guilds), 3)
        self.assertEqual(guilds[0].unit_count, 2)
        self.assertIsInstance(guilds[0].enter_rewards[0], LabyrinthEnterReward)
        self.assertEqual(guilds[2].unit_count, 1)
        self.assertEqual(guilds[2].granted_unit_ids, [106801])

        units = await self.service.get_labyrinth_guild_units(
            1, as_of=datetime(2026, 1, 1, 12, 0, 0)
        )
        self.assertEqual([u.unit_id for u in units], [105801])

        all_units = await self.service.get_labyrinth_guild_units(1)
        self.assertEqual([u.unit_id for u in all_units], [105801, 105901])

        filtered = await self.service.get_labyrinth_guild_units(5)
        self.assertEqual([u.unit_id for u in filtered], [121201])
        raw = await self.service.get_labyrinth_guild_units(
            5, exclude_granted=False
        )
        self.assertEqual([u.unit_id for u in raw], [106801, 121201])


if __name__ == "__main__":
    unittest.main()

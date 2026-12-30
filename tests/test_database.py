"""DatabaseManager：本地版本选择、下载还原与 ID 查询。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from pcr_data import (
    DatabaseError,
    DatabaseManager,
    DataSettings,
    database_path,
    latest_cached_version,
    list_cached_databases,
    read_ex_equipment_ids,
    read_unlock_unit_ids,
    read_database_info,
    unhash_database,
    verify_database,
)

from helpers import prepare_master_database

HASHED_TABLE = "v1_" + "a" * 64
HASHED_COL = "b" * 64


def write_unhashed_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE unlock_unit_condition (unit_id INTEGER, unit_name TEXT)"
        )
        conn.executemany(
            "INSERT INTO unlock_unit_condition(unit_id, unit_name) VALUES (?, ?)",
            [(100201, "B"), (100101, "A"), (100101, "dup")],
        )
        conn.execute(
            "CREATE TABLE equipment_data (equipment_id INTEGER PRIMARY KEY)"
        )
        conn.executemany(
            "INSERT INTO equipment_data(equipment_id) VALUES (?)",
            [(140000,), (140001,)],
        )
        conn.execute(
            "CREATE TABLE ex_equipment_data (ex_equipment_id INTEGER PRIMARY KEY)"
        )
        conn.executemany(
            "INSERT INTO ex_equipment_data(ex_equipment_id) VALUES (?)",
            [(4101201,), (4101101,)],
        )
        conn.commit()
    finally:
        conn.close()
    prepare_master_database(path)


def write_hashed_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            f'CREATE TABLE "{HASHED_TABLE}" ("{HASHED_COL}" INTEGER PRIMARY KEY)'
        )
        conn.execute(f'INSERT INTO "{HASHED_TABLE}" VALUES (100101)')
        conn.execute(f'INSERT INTO "{HASHED_TABLE}" VALUES (100201)')
        conn.commit()
    finally:
        conn.close()


class DatabaseHelperTests(unittest.TestCase):
    def test_list_cached_databases_ignores_tmp_and_sorts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            directory = Path(tmpdir)
            write_unhashed_db(directory / "202601010000.db")
            write_unhashed_db(directory / "202602010000.db")
            (directory / "202603010000.db.123.tmp").write_bytes(b"x")
            (directory / "notes.db").write_bytes(b"x")
            self.assertEqual(
                [version for version, _ in list_cached_databases(directory)],
                [202601010000, 202602010000],
            )
            self.assertEqual(latest_cached_version(directory), 202602010000)

    def test_read_ids_sorted_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "202601010000.db"
            write_unhashed_db(path)
            self.assertEqual(read_unlock_unit_ids(path), [100101, 100201])
            from pcr_data import read_equipment_ids

            self.assertEqual(read_equipment_ids(path), [140000, 140001])
            self.assertEqual(read_ex_equipment_ids(path), [4101101, 4101201])

    def test_read_ex_equipment_with_category_and_filters(self):
        from pcr_data import read_ex_equipment

        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "ex.db"
            conn = sqlite3.connect(str(path))
            try:
                conn.execute(
                    "CREATE TABLE ex_equipment_data ("
                    "ex_equipment_id INTEGER PRIMARY KEY, name TEXT, rarity INTEGER, "
                    "category INTEGER, description TEXT, talent_id INTEGER, "
                    "restriction_id INTEGER, is_force_protected INTEGER, "
                    "clan_battle_equip_flag INTEGER, passive_skill_id_1 INTEGER, "
                    "passive_skill_id_2 INTEGER, default_magic_str INTEGER, "
                    "max_magic_str INTEGER, max_rank_flag INTEGER)"
                )
                conn.execute(
                    "CREATE TABLE ex_equipment_category ("
                    "category INTEGER PRIMARY KEY, category_name TEXT, "
                    "category_base TEXT, outline TEXT)"
                )
                conn.execute(
                    "CREATE TABLE ex_equipment_sub_status_group ("
                    "ex_equipment_id INTEGER, group_id INTEGER)"
                )
                conn.execute(
                    "INSERT INTO ex_equipment_category VALUES (109, '杖', 'red', '#D23232')"
                )
                conn.execute(
                    "INSERT INTO ex_equipment_data VALUES "
                    "(4109501, '霸瞳神杖 天之御柱', 5, 109, 'desc', 0, 0, 0, 0, 4109501, 0, 468, 468, 0)"
                )
                conn.execute(
                    "INSERT INTO ex_equipment_data VALUES "
                    "(4101101, '木剑', 1, 109, 'desc', 0, 0, 0, 0, 4101101, 0, 10, 20, 0)"
                )
                conn.commit()
            finally:
                conn.close()

            items = read_ex_equipment(path)
            self.assertEqual([item.ex_equipment_id for item in items], [4101101, 4109501])
            rainbow = read_ex_equipment(path, rarity=5)
            self.assertEqual(len(rainbow), 1)
            info = rainbow[0]
            self.assertEqual(info.name, "霸瞳神杖 天之御柱")
            self.assertEqual(info.category_name, "杖")
            self.assertEqual(info.category_base, "red")
            self.assertEqual(info.default_stats["magic_str"], 468)
            self.assertEqual(info.max_stats["magic_str"], 468)
            self.assertEqual(info.to_dict()["rarity"], 5)
            self.assertEqual(
                [item.ex_equipment_id for item in read_ex_equipment(path, equip_id=4101101)],
                [4101101],
            )
            self.assertEqual(read_ex_equipment(path, category=999), [])

            conn = sqlite3.connect(str(path))
            try:
                conn.execute("DROP TABLE ex_equipment_sub_status_group")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                read_ex_equipment(path)

    def test_unhash_database_restores_table_and_column(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "hashed.db"
            rainbow_path = Path(tmpdir) / "rainbow.json"
            write_hashed_db(db_path)
            import json

            rainbow_path.write_text(
                json.dumps(
                    {
                        HASHED_TABLE: {
                            "--table_name": "unlock_unit_condition",
                            HASHED_COL: "unit_id",
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(unhash_database(db_path, rainbow_path), 1)
            self.assertEqual(read_unlock_unit_ids(db_path), [100101, 100201])
            # 幂等：第二次没有可改的 schema
            self.assertEqual(unhash_database(db_path, rainbow_path), 0)

    def test_tw_database_path_and_verification(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            settings = DataSettings.load(root, region="tw")
            path = database_path(settings.db_dir, 620001, region="tw")
            self.assertEqual(path.name, "00620001.db")
            write_unhashed_db(path)
            info = verify_database(path, region="tw")
            self.assertEqual(info.version, 620001)
            self.assertEqual(read_database_info(path, region="tw").version, 620001)
            # 默认仍按国服 12 位规则处理
            with self.assertRaises(DatabaseError):
                verify_database(path)
            with self.assertRaises(DatabaseError):
                verify_database(path, region="tw", version=123456789)


class FakeAssets:
    def __init__(self, latest=202601010000, db_bytes=b""):
        self.latest = latest
        self.db_bytes = db_bytes
        self.versions = []
        self.loaded = []
        self.extract_calls = 0

    async def latest_manifest_version(self):
        return self.latest

    def set_version(self, ver):
        self.versions.append(ver)

    async def ensure_loaded(self, ver=None):
        self.loaded.append(ver)

    async def extract_database(self):
        self.extract_calls += 1
        return self.db_bytes


class DatabaseManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_cached_latest_without_network(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            cached = database_path(settings.db_dir, 202601010000)
            write_unhashed_db(cached)
            assets = FakeAssets(latest=999)
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure()
            self.assertEqual(path, cached)
            self.assertEqual(manager.ver, 202601010000)
            self.assertEqual(assets.versions[-1], 202601010000)
            self.assertEqual(assets.loaded[-1], 202601010000)

    async def test_can_skip_manifest_load_for_cached_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            cached = database_path(settings.db_dir, 202601010000)
            write_unhashed_db(cached)
            assets = FakeAssets(latest=999)
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure(load_manifest=False)
            self.assertEqual(path, cached)
            self.assertEqual(assets.versions[-1], 202601010000)
            self.assertEqual(assets.loaded, [])

    async def test_downloads_and_unhashes_when_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source = Path(tmpdir) / "source.db"
            write_hashed_db(source)
            settings = DataSettings.load(Path(tmpdir) / "data")
            rainbow = settings.data_dir / "rainbow.json"
            import json

            rainbow.write_text(
                json.dumps(
                    {
                        HASHED_TABLE: {
                            "--table_name": "unlock_unit_condition",
                            HASHED_COL: "unit_id",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = DataSettings.load(settings.data_dir)
            assets = FakeAssets(db_bytes=source.read_bytes())
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure(verify=False)
            self.assertEqual(path.name, "202601010000.db")
            self.assertEqual(assets.extract_calls, 1)
            self.assertEqual(read_unlock_unit_ids(path), [100101, 100201])
            self.assertFalse(list(settings.db_dir.glob("*.tmp")))

    async def test_force_update_checks_latest_version(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            write_unhashed_db(database_path(settings.db_dir, 1))
            write_unhashed_db(database_path(settings.db_dir, 2))
            assets = FakeAssets(latest=2)
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure(force_update=True, verify=False)
            self.assertEqual(path.name, "2.db")

    async def test_failed_download_leaves_no_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            bad = Path(tmpdir) / "bad.db"
            bad.write_bytes(b"not a sqlite database")
            settings = DataSettings.load(tmpdir)
            # 指向不存在的 rainbow，制造还原失败
            settings.rainbow_path = Path(tmpdir) / "missing-rainbow.json"
            assets = FakeAssets(db_bytes=bad.read_bytes())
            manager = DatabaseManager(settings, assets)
            with self.assertRaises(Exception):
                await manager.ensure()
            self.assertFalse(list(settings.db_dir.glob("*.db")))
            self.assertFalse(list(settings.db_dir.glob("*.tmp")))

    async def test_downloads_tw_database_with_eight_digit_filename(self):
        import json

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            source = root / "source.db"
            write_hashed_db(source)
            tw_dir = root / "data" / "tw"
            tw_dir.mkdir(parents=True)
            (tw_dir / "rainbow.json").write_text(
                json.dumps(
                    {
                        HASHED_TABLE: {
                            "--table_name": "unlock_unit_condition",
                            HASHED_COL: "unit_id",
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = DataSettings.load(root / "data", region="tw")
            self.assertEqual(settings.rainbow_path, tw_dir / "rainbow.json")
            assets = FakeAssets(latest=620001, db_bytes=source.read_bytes())
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure(verify=False)
            self.assertEqual(path, tw_dir / "db" / "00620001.db")
            self.assertEqual(manager.ver, 620001)
            self.assertEqual(assets.versions[-1], 620001)
            self.assertEqual(assets.loaded[-1], 620001)
            self.assertEqual(read_unlock_unit_ids(path), [100101, 100201])
            self.assertFalse(list(settings.db_dir.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()

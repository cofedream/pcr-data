"""DatabaseManager：本地版本选择、下载还原与 ID 查询。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from pcr_data import (
    DatabaseManager,
    DataSettings,
    database_path,
    latest_cached_version,
    list_cached_databases,
    read_ex_equipment_ids,
    read_unlock_unit_ids,
    unhash_database,
)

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
            "CREATE TABLE ex_equipment_data (ex_equipment_id INTEGER PRIMARY KEY)"
        )
        conn.executemany(
            "INSERT INTO ex_equipment_data(ex_equipment_id) VALUES (?)",
            [(4101201,), (4101101,)],
        )
        conn.commit()
    finally:
        conn.close()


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
            self.assertEqual(read_ex_equipment_ids(path), [4101101, 4101201])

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
            path = await manager.ensure()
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
            path = await manager.ensure(force_update=True)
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


if __name__ == "__main__":
    unittest.main()

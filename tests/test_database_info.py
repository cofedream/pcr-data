"""数据库校验、信息读取与更新检查。"""

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pcr_data import (
    AssetError,
    DatabaseError,
    DatabaseManager,
    DataService,
    DataSettings,
    database_path,
    read_database_info,
    verify_database,
)

from helpers import prepare_master_database


def make_valid_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE unit_data ("
            "unit_id INTEGER PRIMARY KEY, unit_name TEXT, "
            "atk_type INTEGER, search_area_width INTEGER)"
        )
        conn.execute(
            "INSERT INTO unit_data VALUES (100101, '日和莉', 1, 200)"
        )
        conn.commit()
    finally:
        conn.close()
    return prepare_master_database(path)


class DatabaseVerifyTests(unittest.TestCase):
    def test_verify_and_read_info(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = make_valid_db(Path(tmpdir) / "202612111840.db")
            info = verify_database(path)
            self.assertEqual(info.version, 202612111840)
            self.assertEqual(info.path, path)
            self.assertEqual(info.size_bytes, path.stat().st_size)
            self.assertEqual(
                info.sha256, hashlib.sha256(path.read_bytes()).hexdigest()
            )
            light = read_database_info(path)
            self.assertEqual(light.version, 202612111840)
            self.assertEqual(light.sha256, info.sha256)

    def test_read_info_allows_explicit_version(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = make_valid_db(Path(tmpdir) / "master.db")
            with self.assertRaises(DatabaseError):
                read_database_info(path)
            info = verify_database(path, version=202612111840)
            self.assertEqual(info.version, 202612111840)
            self.assertEqual(
                read_database_info(path, version=202612111840).version,
                202612111840,
            )

    def test_missing_invalid_header_and_size(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "202612111840.db"
            with self.assertRaises(DatabaseError):
                verify_database(missing)
            with self.assertRaises(DatabaseError):
                read_database_info(missing)

            bad_header = Path(tmpdir) / "202612111841.db"
            bad_header.write_bytes(b"x" * 1_100_000)
            with self.assertRaises(DatabaseError):
                verify_database(bad_header)
            with self.assertRaises(DatabaseError):
                read_database_info(bad_header)

            small = Path(tmpdir) / "202612111842.db"
            small.write_bytes(b"SQLite format 3\x00" + b"\x00" * 100)
            with self.assertRaises(DatabaseError):
                verify_database(small)

    def test_rejects_missing_table_and_column(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = make_valid_db(Path(tmpdir) / "202612111840.db")
            conn = sqlite3.connect(str(path))
            try:
                conn.execute("DROP TABLE clan_battle_period")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                verify_database(path)

            column_db = make_valid_db(Path(tmpdir) / "202612111841.db")
            conn = sqlite3.connect(str(column_db))
            try:
                conn.execute("ALTER TABLE unit_data DROP COLUMN atk_type")
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(DatabaseError):
                verify_database(column_db)

    def test_rejects_non_12_digit_version(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = make_valid_db(Path(tmpdir) / "2026121118400.db")
            with self.assertRaises(DatabaseError):
                verify_database(path)
            with self.assertRaises(DatabaseError):
                verify_database(path, version=123)

    def test_rejects_corrupted_sqlite(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = make_valid_db(Path(tmpdir) / "202612111840.db")
            data = bytearray(path.read_bytes())
            data[4096:8192] = b"garbage" * 512
            path.write_bytes(bytes(data))
            with self.assertRaises(DatabaseError):
                verify_database(path)

    def test_tw_eight_digit_version(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = make_valid_db(Path(tmpdir) / "00620001.db")
            info = verify_database(path, region="tw")
            self.assertEqual(info.version, 620001)
            self.assertEqual(read_database_info(path, region="tw").version, 620001)
            with self.assertRaises(DatabaseError):
                verify_database(path)
            with self.assertRaises(DatabaseError):
                verify_database(path, region="tw", version=123456789)


class FakeAssets:
    def __init__(self, latest=202612111840, db_bytes=b"", required=None):
        self.latest = latest
        self.required = required if required is not None else latest
        self.db_bytes = db_bytes
        self.extract_calls = 0
        self.required_calls = []

    async def latest_manifest_version(self, *, required=False):
        if required:
            self.required_calls.append(True)
            return self.required
        return self.latest

    def set_version(self, ver):
        pass

    async def ensure_loaded(self, ver=None):
        pass

    async def extract_database(self):
        self.extract_calls += 1
        return self.db_bytes

    async def close(self):
        pass


class DatabaseManagerVerifyTests(unittest.IsolatedAsyncioTestCase):
    async def test_corrupted_cache_is_redownloaded(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            valid_source = make_valid_db(Path(tmpdir) / "source.db")
            target = database_path(settings.db_dir, 202612111840)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"SQLite format 3\x00" + b"broken" * 1000)
            assets = FakeAssets(db_bytes=valid_source.read_bytes())
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure(load_manifest=False)
            self.assertEqual(path, target)
            self.assertEqual(assets.extract_calls, 1)
            self.assertEqual(verify_database(path).version, 202612111840)

    async def test_failed_redownload_preserves_corrupt_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            target = database_path(settings.db_dir, 202612111840)
            target.parent.mkdir(parents=True, exist_ok=True)
            original = b"SQLite format 3\x00" + b"broken" * 1000
            target.write_bytes(original)
            assets = FakeAssets(db_bytes=b"not sqlite")
            manager = DatabaseManager(settings, assets)
            with self.assertRaises(DatabaseError):
                await manager.ensure(load_manifest=False)
            self.assertEqual(target.read_bytes(), original)
            self.assertFalse(list(settings.db_dir.glob("*.tmp")))

    async def test_failed_update_keeps_old_version_and_no_tmp(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            old = make_valid_db(database_path(settings.db_dir, 202601010000))
            assets = FakeAssets(latest=202612111840, db_bytes=b"not sqlite")
            manager = DatabaseManager(settings, assets)
            with self.assertRaises(DatabaseError):
                await manager.ensure(
                    force_update=True, load_manifest=False
                )
            self.assertTrue(old.is_file())
            self.assertFalse(
                database_path(settings.db_dir, 202612111840).exists()
            )
            self.assertFalse(list(settings.db_dir.glob("*.tmp")))

    async def test_ensure_downloads_and_verifies_before_rename(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            valid_source = make_valid_db(Path(tmpdir) / "source.db")
            assets = FakeAssets(db_bytes=valid_source.read_bytes())
            manager = DatabaseManager(settings, assets)
            path = await manager.ensure(load_manifest=False)
            self.assertEqual(path.name, "202612111840.db")
            self.assertTrue(path.is_file())
            self.assertFalse(list(settings.db_dir.glob("*.tmp")))


class DatabaseServiceInfoTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_database_info_and_check_update(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            path = make_valid_db(
                database_path(settings.db_dir, 202601010000)
            )
            assets = FakeAssets(latest=202612111840)
            service = DataService(settings, assets=assets)
            await service.init()

            self.assertIsNone(service.get_database_info(209901010000))
            info = service.get_database_info()
            self.assertEqual(info.version, 202601010000)
            self.assertEqual(info.path, path)
            self.assertEqual(
                service.get_database_info(202601010000).sha256, info.sha256
            )

            update = await service.check_database_update()
            self.assertEqual(update.local_version, 202601010000)
            self.assertEqual(update.latest_version, 202612111840)
            self.assertTrue(update.update_available)

            required = await service.check_database_update(required=True)
            self.assertEqual(assets.required_calls, [True])
            self.assertEqual(required.latest_version, 202612111840)
            await service.close()

    async def test_check_update_without_local_or_with_corrupt_db(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            assets = FakeAssets(latest=202612111840)
            service = DataService(settings, assets=assets)
            await service.init()
            update = await service.check_database_update()
            self.assertIsNone(update.local_version)
            self.assertTrue(update.update_available)

            corrupt = database_path(settings.db_dir, 202612111840)
            corrupt.write_bytes(b"not a sqlite database" * 1000)
            update = await service.check_database_update()
            self.assertIsNone(update.local_version)
            self.assertTrue(update.update_available)
            with self.assertRaises(DatabaseError):
                service.get_database_info()
            await service.close()

    async def test_check_update_propagates_asset_error(self):
        class FailingAssets(FakeAssets):
            async def latest_manifest_version(self, *, required=False):
                raise AssetError("network down")

        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir)
            service = DataService(settings, assets=FailingAssets())
            with self.assertRaises(AssetError):
                await service.check_database_update()
            await service.close()

    async def test_tw_service_info_and_update_check(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = DataSettings.load(tmpdir, region="tw")
            path = make_valid_db(
                database_path(settings.db_dir, 620001, region="tw")
            )
            assets = FakeAssets(latest=620001)
            service = DataService(settings, assets=assets)
            await service.init()

            info = service.get_database_info()
            self.assertEqual(info.version, 620001)
            self.assertEqual(info.path, path)
            update = await service.check_database_update()
            self.assertEqual(update.local_version, 620001)
            self.assertEqual(update.latest_version, 620001)
            self.assertFalse(update.update_available)
            self.assertIn("00620001", service.status_text())
            await service.close()


if __name__ == "__main__":
    unittest.main()

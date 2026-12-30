"""进程级 DataService 单例。"""

import tempfile
import unittest
from pathlib import Path

from pcr_data import DataSettings
from pcr_data.runtime import (
    close_service,
    configure_service,
    get_ready_service,
    get_service,
    has_service,
)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await close_service()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    async def asyncTearDown(self):
        await close_service()

    def settings(self, name: str = "data") -> DataSettings:
        return DataSettings.load(Path(self._tmp.name) / name)

    async def test_configure_returns_the_same_instance(self):
        settings = self.settings()
        first = configure_service(settings)
        second = configure_service(settings)
        self.assertIs(first, second)
        self.assertIs(get_service(), first)

    async def test_get_ready_service_creates_directories(self):
        settings = self.settings()
        configure_service(settings)
        service = await get_ready_service()
        self.assertIs(service, get_service())
        self.assertTrue(settings.db_dir.is_dir())
        self.assertTrue(settings.manifest_dir.is_dir())
        self.assertTrue(settings.image_dir.is_dir())

    async def test_different_data_dir_is_rejected(self):
        configure_service(self.settings("a"))
        with self.assertRaises(RuntimeError):
            configure_service(self.settings("b"))

    async def test_same_data_dir_different_region_is_rejected(self):
        root = Path(self._tmp.name) / "shared"
        configure_service(DataSettings.load(root, region="cn"))
        with self.assertRaises(RuntimeError):
            configure_service(DataSettings.load(root, region="tw"))

    async def test_close_resets_the_singleton(self):
        configure_service(self.settings("a"))
        self.assertTrue(has_service())
        await close_service()
        self.assertFalse(has_service())
        configure_service(self.settings("b"))
        self.assertTrue(has_service())


if __name__ == "__main__":
    unittest.main()

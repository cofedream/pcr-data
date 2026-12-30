"""AssetClient：清单解析/缓存、资源下载与 Unity 解析。"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pcr_data import AssetClient, AssetError, DataSettings
from pcr_data.assets import (
    load_compact_cache,
    load_legacy_cache,
    validate_registry,
    write_compact_cache,
)
from pcr_data.regions import CN_APP_VERSION, CN_MAINTENANCE_HEADERS


class FakeResponse:
    def __init__(self, text="", content=b"", payload=None, status_code=200):
        self.text = text
        self.content = content
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class FakeHttpClient:
    def __init__(self, routes=None, post_payload=None):
        self.routes = routes or {}
        self.post_payload = post_payload
        self.get_calls = []
        self.get_kwargs = []
        self.post_calls = []
        self.closed = False

    async def get(self, url, **kwargs):
        self.get_calls.append(url)
        self.get_kwargs.append(kwargs)
        value = self.routes.get(url)
        if callable(value):
            value = value(url)
        if value is None:
            return FakeResponse(status_code=404)
        return value

    async def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        payload = self.post_payload
        if callable(payload):
            payload = payload(url, kwargs)
        return FakeResponse(payload=payload)

    async def aclose(self):
        self.closed = True


class ManifestCacheTests(unittest.TestCase):
    def test_compact_round_trip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "1.compact.msgpack"
            registry = {"a/unit_icon_unit_100101.unity3d": ("abc123", "AssetBundles/Android")}
            write_compact_cache(path, 1, registry)
            self.assertEqual(load_compact_cache(path, 1), registry)
            with self.assertRaises(ValueError):
                load_compact_cache(path, 2)

    def test_validate_registry_rejects_empty(self):
        with self.assertRaises(ValueError):
            validate_registry({}, 1)

    def test_load_legacy_cache_child_overrides_parent(self):
        root = {
            "children": [
                {
                    "url": "a/foo.unity3d",
                    "md5": "old",
                    "category": "cat",
                },
                {
                    "url": "a/foo.unity3d",
                    "md5": "new",
                    "category": "cat",
                },
                {
                    "url": "manifest/skip",
                    "md5": "x",
                    "category": "cat",
                },
            ]
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "1.json"
            path.write_text(json.dumps(root), encoding="utf-8")
            registry = load_legacy_cache(path, 1)
        self.assertEqual(registry, {"a/foo.unity3d": ("new", "cat")})


class AssetClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.settings = DataSettings.load(self.tmpdir.name)

    async def test_latest_manifest_version(self):
        http = FakeHttpClient(post_payload={"data": {"manifest_ver": "202612111840"}})
        client = AssetClient(self.settings, http_client=http)
        self.assertEqual(await client.latest_manifest_version(), 202612111840)
        self.assertIn("get_maintenance_status", http.post_calls[0][0])

    async def test_latest_required_manifest_version(self):
        payload = {
            "data": {
                "manifest_ver": "202612111840",
                "required_manifest_ver": "202612101856",
            }
        }
        http = FakeHttpClient(post_payload=payload)
        client = AssetClient(self.settings, http_client=http)
        self.assertEqual(await client.latest_manifest_version(), 202612111840)
        self.assertEqual(
            await client.latest_manifest_version(required=True), 202612101856
        )
        self.assertEqual(
            await client.latest_required_manifest_version(), 202612101856
        )

    async def test_missing_required_manifest_version_raises(self):
        http = FakeHttpClient(post_payload={"data": {"manifest_ver": "1"}})
        client = AssetClient(self.settings, http_client=http)
        with self.assertRaises(AssetError):
            await client.latest_manifest_version(required=True)

    async def test_latest_manifest_version_retries_with_store_url_version(self):
        error_payload = {
            "data_headers": {
                "result_code": 204,
                "store_url": (
                    "https://pkg.biligame.com/games/"
                    "gzlj_12.7.0_20270101_000000_abcd.apk"
                ),
            },
            "data": {
                "server_error": {
                    "status": 3,
                    "title": "错误提示",
                    "message": "发生了错误。",
                }
            },
        }
        ok_payload = {"data": {"manifest_ver": "202612301359"}}
        payloads = iter([error_payload, ok_payload, ok_payload])
        http = FakeHttpClient(post_payload=lambda url, kwargs: next(payloads))
        client = AssetClient(self.settings, http_client=http)
        self.assertEqual(await client.latest_manifest_version(), 202612301359)
        self.assertEqual(len(http.post_calls), 2)
        self.assertEqual(
            http.post_calls[0][1]["headers"]["APP-VER"], CN_APP_VERSION
        )
        self.assertEqual(
            http.post_calls[1][1]["headers"]["APP-VER"], "12.7.0"
        )
        # 同一 client 记住修正后的版本，后续请求直接成功
        self.assertEqual(await client.latest_manifest_version(), 202612301359)
        self.assertEqual(len(http.post_calls), 3)
        self.assertEqual(
            http.post_calls[2][1]["headers"]["APP-VER"], "12.7.0"
        )
        # 自动修正只作用于该 client，不污染全局区服配置
        self.assertEqual(
            CN_MAINTENANCE_HEADERS["APP-VER"], CN_APP_VERSION
        )

    async def test_fetch_manifest_recurses_and_writes_compact_cache(self):
        base = (
            f"{AssetClient(self.settings).manifest_base}"
            "/AssetBundles/Android/7/"
        )
        content_md5 = "f" * 32
        root_text = (
            "manifest/sub_assetmanifest,aaa,bbb,every,1,\n"
            "manifest/sub_assetmanifest_s,ccc,ddd,every,1,\n"
        )
        sub_text = f"a/icon.unity3d,{content_md5},deadbeef,every,2,\n"
        sub_s_text = "a/icon.unity3d,deadbeef,every,2,\n"
        http = FakeHttpClient(
            routes={
                base + "manifest/manifest_assetmanifest": FakeResponse(text=root_text),
                base + "manifest/sub_assetmanifest": FakeResponse(text=sub_text),
                base + "manifest/sub_assetmanifest_s": FakeResponse(text=sub_s_text),
            }
        )
        client = AssetClient(self.settings, http_client=http)
        await client.ensure_loaded(7)
        self.assertEqual(
            client.registries["a/icon.unity3d"],
            ("deadbeef", "AssetBundles/Android"),
        )
        self.assertEqual(client.content_md5s["a/icon.unity3d"], content_md5)
        cache = self.settings.manifest_dir / "7.compact.msgpack"
        self.assertTrue(cache.is_file())
        self.assertEqual(load_compact_cache(cache, 7), client.registries)
        reloaded = AssetClient(self.settings)
        await reloaded.ensure_loaded(7)
        self.assertEqual(
            reloaded.content_md5s["a/icon.unity3d"], content_md5
        )

    async def test_invalid_manifest_line_raises(self):
        base = (
            f"{AssetClient(self.settings).manifest_base}"
            "/AssetBundles/Android/8/"
        )
        http = FakeHttpClient(
            routes={
                base + "manifest/manifest_assetmanifest": FakeResponse(text="bad,line\n"),
            }
        )
        client = AssetClient(self.settings, http_client=http)
        with self.assertRaises(AssetError):
            await client.ensure_loaded(8)

    async def test_download_resolves_pool_url(self):
        md5 = hashlib.md5(b"payload").hexdigest()
        http = FakeHttpClient(
            routes={
                f"{AssetClient(self.settings).pool_base}/cat/de/deadbeef": FakeResponse(
                    content=b"payload"
                )
            }
        )
        client = AssetClient(self.settings, http_client=http)
        client.registries = {"a/foo.unity3d": ("deadbeef", "cat")}
        client.content_md5s = {"a/foo.unity3d": md5}
        client.ver = 1
        client._loaded_ver = 1
        self.assertEqual(await client.download("a/foo.unity3d"), b"payload")

    async def test_download_md5_mismatch_raises(self):
        expected = hashlib.md5(b"expected").hexdigest()
        http = FakeHttpClient(
            routes={
                f"{AssetClient(self.settings).pool_base}/cat/de/deadbeef": FakeResponse(
                    content=b"tampered"
                )
            }
        )
        client = AssetClient(self.settings, http_client=http)
        client.registries = {"a/foo.unity3d": ("deadbeef", "cat")}
        client.content_md5s = {"a/foo.unity3d": expected}
        client.ver = 1
        client._loaded_ver = 1
        with self.assertRaises(AssetError):
            await client.download("a/foo.unity3d")

    async def test_missing_asset_raises(self):
        client = AssetClient(self.settings, http_client=FakeHttpClient())
        client.registries = {}
        client.ver = 1
        client._loaded_ver = 1
        with self.assertRaises(AssetError):
            await client.download("a/missing.unity3d")

    async def test_has_asset(self):
        client = AssetClient(self.settings, http_client=FakeHttpClient())
        client.registries = {"a/foo.unity3d": ("deadbeef", "cat")}
        client.ver = 1
        client._loaded_ver = 1
        self.assertTrue(await client.has_asset("a/foo.unity3d"))
        self.assertFalse(await client.has_asset("a/missing.unity3d"))

    async def test_icon_asset_urls(self):
        client = AssetClient(self.settings, http_client=FakeHttpClient())
        with patch.object(client, "download_texture", AsyncMock(return_value="img")) as mock:
            self.assertEqual(await client.unit_icon(100131), "img")
            self.assertEqual(
                mock.call_args_list[0].args[0],
                "a/unit_icon_unit_100131.unity3d",
            )
            self.assertEqual(await client.ex_equip_icon(4101101), "img")
            self.assertEqual(
                mock.call_args_list[1].args[0],
                "a/icon_icon_extra_equip_4101101.unity3d",
            )
            self.assertEqual(await client.equipment_icon(140000), "img")
            self.assertEqual(
                mock.call_args_list[2].args[0],
                "a/icon_icon_equipment_140000.unity3d",
            )
            await client.get_image("unit_icon", "unit_100131.png")
            self.assertEqual(
                mock.call_args_list[3].args[0],
                "a/unit_icon_unit_100131.unity3d",
            )

    async def test_extract_texture_and_database(self):
        class FakeAsset:
            def __init__(self, image=None, script=None):
                self.image = image
                self.script = script

        class FakeTextureObject:
            type = "texture"

            def read(self):
                return FakeAsset(image="IMAGE")

        class FakeDbObject:
            type = "text"

            def read(self):
                return FakeAsset(script=b"SQLITE")

        class FakeEnvironment:
            def __init__(self, objects):
                self.objects = objects

        class FakeUnityPy:
            @staticmethod
            def load(data):
                if data == b"db":
                    return FakeEnvironment([FakeDbObject()])
                return FakeEnvironment([FakeTextureObject()])

        class FakeClassID:
            Texture2D = "texture"

        client = AssetClient(self.settings, http_client=FakeHttpClient())
        with (
            patch.object(
                AssetClient,
                "_unitypy",
                staticmethod(lambda: (FakeUnityPy, FakeClassID)),
            ),
            patch.object(client, "download", AsyncMock(side_effect=[b"db", b"tex"])),
        ):
            self.assertEqual(await client.extract_database(), b"SQLITE")
            self.assertEqual(await client.download_texture("a/x.unity3d"), "IMAGE")

    async def test_close_does_not_close_injected_client(self):
        http = FakeHttpClient()
        client = AssetClient(self.settings, http_client=http)
        await client.close()
        self.assertFalse(http.closed)


class TaiwanAssetClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.settings = DataSettings.load(self.tmpdir.name, region="tw")

    async def test_latest_version_uses_configured_fallback_without_network(self):
        http = FakeHttpClient()
        client = AssetClient(self.settings, http_client=http)
        self.assertEqual(await client.latest_manifest_version(), 620001)
        self.assertEqual(
            await client.latest_manifest_version(required=True), 620001
        )
        self.assertEqual(http.post_calls, [])

        overridden = AssetClient(
            DataSettings.load(
                self.tmpdir.name, region="tw", resource_version="00700000"
            ),
            http_client=FakeHttpClient(),
        )
        self.assertEqual(await overridden.latest_manifest_version(), 700000)

    async def test_tw_manifest_and_pool_urls(self):
        base = "https://img-pc.so-net.tw/dl/Resources/00620001/Jpn/AssetBundles/Android/"
        content_md5 = hashlib.md5(b"payload").hexdigest()
        root_text = "manifest/masterdata2_assetmanifest,aaa,bbb,every,1,\n"
        sub_text = (
            f"a/masterdata_master.unity3d,{content_md5},deadbeef,tutorial0,7,\n"
        )
        pool_url = "https://img-pc.so-net.tw/dl/pool/AssetBundles/de/deadbeef"
        http = FakeHttpClient(
            routes={
                base + "manifest/manifest_assetmanifest": FakeResponse(
                    text=root_text
                ),
                base + "manifest/masterdata2_assetmanifest": FakeResponse(
                    text=sub_text
                ),
                pool_url: FakeResponse(content=b"payload"),
            }
        )
        client = AssetClient(self.settings, http_client=http)
        self.assertEqual(
            client.manifest_urlroot(620001),
            base,
        )
        await client.init(620001)
        self.assertEqual(client.ver, 620001)
        self.assertEqual(
            client.registries["a/masterdata_master.unity3d"],
            ("deadbeef", "AssetBundles/Android"),
        )
        self.assertEqual(
            client.content_md5s["a/masterdata_master.unity3d"], content_md5
        )
        cache = self.settings.manifest_dir / "00620001.compact.msgpack"
        self.assertTrue(cache.is_file())
        self.assertEqual(load_compact_cache(cache, 620001), client.registries)

        self.assertEqual(await client.download("a/masterdata_master.unity3d"), b"payload")
        self.assertIn(pool_url, http.get_calls)
        download_kwargs = http.get_kwargs[http.get_calls.index(pool_url)]
        self.assertEqual(
            download_kwargs["headers"]["X-Unity-Version"], "6000.0.75f1"
        )

        reloaded = AssetClient(self.settings, http_client=FakeHttpClient())
        await reloaded.ensure_loaded(620001)
        self.assertEqual(
            reloaded.content_md5s["a/masterdata_master.unity3d"], content_md5
        )

    async def test_tw_manifest_rejects_bad_line(self):
        base = "https://img-pc.so-net.tw/dl/Resources/00620001/Jpn/AssetBundles/Android/"
        http = FakeHttpClient(
            routes={
                base + "manifest/manifest_assetmanifest": FakeResponse(
                    text="bad,line\n"
                )
            }
        )
        client = AssetClient(self.settings, http_client=http)
        with self.assertRaises(AssetError):
            await client.ensure_loaded(620001)

    async def test_extract_database_skips_non_script_objects(self):
        class FakeTextAsset:
            m_Script = memoryview(b"SQLite format 3\x00rest")

        class FakeBundleObject:
            def read(self):
                return object()

        class FakeTextObject:
            def read(self):
                return FakeTextAsset()

        class FakeEnvironment:
            objects = [FakeBundleObject(), FakeTextObject()]

        class FakeUnityPy:
            @staticmethod
            def load(data):
                return FakeEnvironment()

        client = AssetClient(self.settings, http_client=FakeHttpClient())
        with (
            patch.object(
                AssetClient,
                "_unitypy",
                staticmethod(lambda: (FakeUnityPy, object())),
            ),
            patch.object(client, "download", AsyncMock(return_value=b"db")),
        ):
            self.assertEqual(
                await client.extract_database(), b"SQLite format 3\x00rest"
            )


if __name__ == "__main__":
    unittest.main()

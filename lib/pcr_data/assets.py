"""游戏资源清单、资源包与 Unity 资源解析。

从 autopcr 的 ``db/assetmgr.py`` 迁移并整理而来：按 manifest 版本拉取
AssetBundle 清单，解析出 ``资源路径 -> (pool hash, category)``，再通过 pool
下载具体资源包，并用 UnityPy 提取数据库脚本或 Texture2D 图片。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple

import httpx
import msgpack
from loguru import logger

from .errors import AssetError
from .regions import (
    CN_MAINTENANCE_HEADERS,
    CN_MAINTENANCE_URL,
    CN_RES_BASE,
    DEFAULT_UNITY_VERSION,
    MANIFEST_CATEGORY,
    ROOT_MANIFEST,
    SQLITE_HEADER,
    get_region_config,
)
from .settings import DataSettings

AssetEntry = Tuple[str, str]
AssetRegistry = Dict[str, AssetEntry]
ContentHashes = Dict[str, str]

COMPACT_MANIFEST_FORMAT = 1
# 兼容旧代码的国服常量；区服相关逻辑请使用 ``AssetClient.region_config``。
RES_BASE = CN_RES_BASE
MAINTENANCE_URL = CN_MAINTENANCE_URL
MAINTENANCE_HEADERS = CN_MAINTENANCE_HEADERS


def validate_registry(raw_assets: Any, ver: int) -> AssetRegistry:
    """校验紧凑缓存的 assets 字段并展开成 ``{url: (md5, category)}``。"""
    if not isinstance(raw_assets, dict):
        raise ValueError(f"compact manifest {ver} assets must be a map")

    registry: AssetRegistry = {}
    for category, urls in raw_assets.items():
        if not isinstance(category, str) or not category:
            raise ValueError(f"compact manifest {ver} contains an invalid category")
        if not isinstance(urls, dict):
            raise ValueError(
                f"compact manifest {ver} assets for {category} must be a map"
            )
        for url, md5 in urls.items():
            if not isinstance(url, str) or not url:
                raise ValueError(f"compact manifest {ver} contains an invalid URL")
            if not isinstance(md5, str) or not md5:
                raise ValueError(
                    f"compact manifest {ver} contains an invalid md5 for {url}"
                )
            registry[url] = (md5, category)

    if not registry:
        raise ValueError(f"compact manifest {ver} contains no assets")
    return registry


def _load_compact_payload(
    path: str | os.PathLike[str], ver: int
) -> Tuple[AssetRegistry, ContentHashes]:
    with open(path, "rb") as fp:
        payload = msgpack.unpackb(fp.read(), raw=False)

    if not isinstance(payload, dict):
        raise ValueError(f"compact manifest {ver} must be a map")
    if payload.get("format") != COMPACT_MANIFEST_FORMAT:
        raise ValueError(f"unsupported compact manifest format for version {ver}")
    if payload.get("version") != ver:
        raise ValueError(f"compact manifest version mismatch: expected {ver}")
    registry = validate_registry(payload.get("assets"), ver)
    raw_hashes = payload.get("content_md5s") or {}
    if not isinstance(raw_hashes, dict):
        raise ValueError(f"compact manifest {ver} content_md5s must be a map")
    content_md5s: ContentHashes = {}
    for url, md5 in raw_hashes.items():
        if not isinstance(url, str) or not url:
            raise ValueError(
                f"compact manifest {ver} contains an invalid URL in content_md5s"
            )
        if not isinstance(md5, str) or not md5:
            raise ValueError(
                f"compact manifest {ver} contains an invalid content md5 for {url}"
            )
        content_md5s[url] = md5
    return registry, content_md5s


def load_compact_cache(path: str | os.PathLike[str], ver: int) -> AssetRegistry:
    registry, _ = _load_compact_payload(path, ver)
    return registry


def load_legacy_cache(path: str | os.PathLike[str], ver: int) -> AssetRegistry:
    """兼容 autopcr 旧版 ``{版本}.json`` 清单缓存。"""
    with open(path, "r", encoding="utf-8") as fp:
        root = json.load(fp)

    # 同一 URL 会同时出现在 xxx_assetmanifest 与后继的 xxx_assetmanifest_s 中，
    # 只有后者的 hash 在 pool 里真实存在，因此必须按先序遍历让后出现条目覆盖前者。
    registry: AssetRegistry = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            raise ValueError(f"legacy manifest {ver} contains a non-object node")

        children = node.get("children") or []
        if not isinstance(children, list):
            raise ValueError(f"legacy manifest {ver} contains invalid children")
        stack.extend(reversed(children))

        url = node.get("url")
        if not isinstance(url, str) or not url or url.startswith("manifest/"):
            continue
        md5 = node.get("md5")
        category = node.get("category")
        if not isinstance(md5, str) or not md5:
            raise ValueError(
                f"legacy manifest {ver} contains an invalid md5 for {url}"
            )
        if not isinstance(category, str) or not category:
            raise ValueError(
                f"legacy manifest {ver} contains an invalid category for {url}"
            )
        registry[url] = (md5, category)

    if not registry:
        raise ValueError(f"legacy manifest {ver} contains no assets")
    return registry


def write_compact_cache(
    path: str | os.PathLike[str],
    ver: int,
    registry: AssetRegistry,
    content_md5s: Optional[ContentHashes] = None,
) -> None:
    assets: Dict[str, Dict[str, str]] = {}
    for url, (pool_hash, category) in registry.items():
        assets.setdefault(category, {})[url] = pool_hash
    payload = {
        "format": COMPACT_MANIFEST_FORMAT,
        "version": ver,
        "assets": assets,
    }
    if content_md5s:
        payload["content_md5s"] = dict(content_md5s)
    data = msgpack.packb(payload, use_bin_type=True)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = f"{target}.{os.getpid()}.tmp"
    try:
        with open(temporary_path, "wb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temporary_path, target)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


class AssetClient:
    """按 manifest 版本解析并下载游戏资源。"""

    def __init__(
        self,
        settings: DataSettings,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
        client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
    ):
        self.settings = settings
        self.ver: Optional[int] = None
        self.registries: AssetRegistry = {}
        self.content_md5s: ContentHashes = {}
        self._loaded_ver: Optional[int] = None
        self._manifest_lock = asyncio.Lock()
        self._http_client = http_client
        self._owns_client = http_client is None
        self._client_factory = client_factory
        self._maintenance_app_version: Optional[str] = None

    # ------------------------------------------------------------ HTTP

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            if self._client_factory is not None:
                self._http_client = self._client_factory()
            else:
                self._http_client = httpx.AsyncClient(
                    timeout=self.settings.timeout,
                    follow_redirects=True,
                )
            self._owns_client = True
        return self._http_client

    @property
    def region_config(self):
        return get_region_config(self.settings.region)

    async def close(self) -> None:
        if self._http_client is not None and self._owns_client:
            await self._http_client.aclose()
        self._http_client = None

    @property
    def manifest_base(self) -> str:
        return self.region_config.manifest_base

    @property
    def pool_base(self) -> str:
        return self.region_config.pool_base

    def manifest_urlroot(self, ver: int | str) -> str:
        """返回该区服、该版本的清单根路径（以 ``/`` 结尾）。"""
        return self.region_config.manifest_urlroot(ver)

    async def latest_manifest_version(self, *, required: bool = False) -> int:
        """获取当前应使用的资源清单版本号。

        国服向维护公告接口查询：默认读取 ``manifest_ver``（客户端当前应拉取的
        资源清单版本）；``required=True`` 读取 ``required_manifest_ver``
        （强制更新要求的最低版本，与 wbero/autopcr-db-builder 的判定一致）。
        更新窗口期两者可能不同。

        台服没有对应的公开维护公告接口：权威版本来自登录后 ``game_start``
        返回的 ``required_res_ver``，本包不实现登录协议，因此返回
        ``DataSettings.resource_version``（默认取 APK 内置兜底值，可用
        ``PCR_DATA_RESOURCE_VERSION`` 或 ``DataSettings(resource_version=...)``
        覆盖）。``required`` 在台服与默认值相同。
        """
        config = self.region_config
        if config.maintenance_url is None:
            if self.settings.resource_version is None:
                raise AssetError(
                    f"{config.label}未配置资源版本；请通过 "
                    "DataSettings(resource_version=...) 或 "
                    "PCR_DATA_RESOURCE_VERSION 指定"
                )
            return int(self.settings.resource_version)
        client = self._get_client()
        payload = await self._post_maintenance(client, config)
        data = payload.get("data") or {}
        key = "required_manifest_ver" if required else "manifest_ver"
        manifest_ver = data.get(key)
        if not manifest_ver:
            # 客户端升级后旧的 APP-VER 会被服务端拒绝（result_code 204 /
            # status 3），但响应仍会带回最新客户端的 APK 地址；从中解析新
            # 版本号后更新请求头并重试一次，避免每次客户端升级都要改常量。
            store_version = self._store_app_version(payload)
            current_version = (
                self._maintenance_app_version
                or config.maintenance_headers.get("APP-VER")
            )
            if store_version and store_version != current_version:
                logger.info(
                    f"维护公告接口客户端版本已过期"
                    f"（{current_version} -> {store_version}），重试一次"
                )
                self._maintenance_app_version = store_version
                payload = await self._post_maintenance(client, config)
                data = payload.get("data") or {}
                manifest_ver = data.get(key)
        if not manifest_ver:
            raise AssetError(f"维护公告接口未返回 {key}：{payload}")
        try:
            return int(manifest_ver)
        except (TypeError, ValueError) as exc:
            raise AssetError(f"无效的 {key}：{manifest_ver}") from exc

    @staticmethod
    def _store_app_version(payload: Any) -> Optional[str]:
        """从维护公告响应的 ``data_headers.store_url`` 解析客户端版本号。"""
        if not isinstance(payload, dict):
            return None
        data_headers = payload.get("data_headers")
        if not isinstance(data_headers, dict):
            return None
        store_url = data_headers.get("store_url")
        if not isinstance(store_url, str):
            return None
        match = re.search(r"gzlj_(\d+\.\d+\.\d+)", store_url)
        return match.group(1) if match else None

    async def _post_maintenance(self, client: Any, config: Any) -> Any:
        headers = dict(config.maintenance_headers)
        if self._maintenance_app_version is not None:
            headers["APP-VER"] = self._maintenance_app_version
        try:
            response = await client.post(
                config.maintenance_url,
                headers=headers,
                json={},
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 - 统一包装成 AssetError
            raise AssetError(f"获取最新游戏版本失败：{exc}") from exc
        if not isinstance(payload, dict):
            raise AssetError(f"维护公告接口响应格式异常：{payload}")
        return payload

    async def latest_required_manifest_version(self) -> int:
        """读取维护公告接口的 ``required_manifest_ver``。"""
        return await self.latest_manifest_version(required=True)

    # ------------------------------------------------------------ manifest

    def set_version(self, ver: int | str) -> None:
        self.ver = self.settings.coerce_version(ver)

    def _compact_cache_path(self, ver: int | str) -> Path:
        formatted = self.settings.format_version(ver)
        return self.settings.manifest_dir / f"{formatted}.compact.msgpack"

    def _legacy_cache_path(self, ver: int | str) -> Path:
        formatted = self.settings.format_version(ver)
        return self.settings.manifest_dir / f"{formatted}.json"

    async def _fetch_manifest(
        self,
        urlroot: str,
        manifest_url: str,
        category: str,
        registry: AssetRegistry,
        content_md5s: ContentHashes,
        visited: Set[str],
    ) -> None:
        if manifest_url in visited:
            return
        visited.add(manifest_url)

        client = self._get_client()
        response = await client.get(f"{urlroot}{manifest_url}")
        response.raise_for_status()
        lines = response.text.splitlines()
        for line_number, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            if not line:
                continue
            fields = line.split(",")
            if len(fields) < 4:
                raise AssetError(
                    f"invalid manifest line {manifest_url}:{line_number}"
                )

            url = fields[0]
            if not url:
                raise AssetError(
                    f"empty asset URL at {manifest_url}:{line_number}"
                )
            if url.startswith("manifest/"):
                await self._fetch_manifest(
                    urlroot,
                    url,
                    category,
                    registry,
                    content_md5s,
                    visited,
                )
                continue

            # 普通 manifest：url, 内容 md5, pool hash, category, size
            # _s manifest：url, pool hash, category, size
            if len(fields) >= 3 and len(fields[1]) == 32:
                content_md5, pool_hash = fields[1], fields[2]
            else:
                content_md5, pool_hash = None, fields[1]
            if not pool_hash:
                raise AssetError(
                    f"empty asset hash at {manifest_url}:{line_number}"
                )
            registry[url] = (pool_hash, category)
            if content_md5:
                content_md5s[url] = content_md5

    async def _fetch_registry(
        self, ver: int
    ) -> Tuple[AssetRegistry, ContentHashes]:
        registry: AssetRegistry = {}
        content_md5s: ContentHashes = {}
        urlroot = self.manifest_urlroot(ver)
        await self._fetch_manifest(
            urlroot,
            ROOT_MANIFEST,
            MANIFEST_CATEGORY,
            registry,
            content_md5s,
            set(),
        )
        if not registry:
            raise AssetError(f"remote manifest {ver} contains no assets")
        return registry, content_md5s

    async def _load_registry(
        self, ver: int
    ) -> Tuple[AssetRegistry, ContentHashes]:
        self.settings.manifest_dir.mkdir(parents=True, exist_ok=True)
        compact_path = self._compact_cache_path(ver)
        legacy_path = self._legacy_cache_path(ver)
        registry: Optional[AssetRegistry] = None
        content_md5s: ContentHashes = {}

        try:
            registry, content_md5s = _load_compact_payload(compact_path, ver)
            logger.info(f"compact manifest version {ver} loaded from cache")
        except FileNotFoundError:
            pass
        except (
            OSError,
            ValueError,
            TypeError,
            msgpack.ExtraData,
            msgpack.FormatError,
            msgpack.StackError,
        ) as exc:
            logger.warning(f"failed to load compact manifest version {ver}: {exc}")

        if registry is None:
            try:
                registry = load_legacy_cache(legacy_path, ver)
                content_md5s = {}
                logger.info(f"legacy manifest version {ver} loaded from cache")
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                logger.warning(f"failed to load legacy manifest version {ver}: {exc}")

            if registry is None:
                registry, content_md5s = await self._fetch_registry(ver)
                logger.info(f"manifest version {ver} loaded from remote")

            # registry 已在内存可用，缓存写失败（如磁盘满）不应阻断本次加载。
            try:
                write_compact_cache(
                    compact_path, ver, registry, content_md5s
                )
            except OSError as exc:
                logger.warning(
                    f"failed to write compact manifest version {ver}: {exc}"
                )

        return registry, content_md5s

    async def _ensure_loaded_locked(self, ver: int) -> None:
        if self._loaded_ver == ver:
            return
        registry, content_md5s = await self._load_registry(ver)
        self.registries = registry
        self.content_md5s = content_md5s
        self._loaded_ver = ver

    async def ensure_loaded(self, ver: Optional[int] = None) -> None:
        target_ver = (
            self.ver if ver is None else self.settings.coerce_version(ver)
        )
        if target_ver is None:
            raise AssetError("asset manifest version is not set")

        if self._loaded_ver == target_ver:
            return
        async with self._manifest_lock:
            target_ver = (
                self.ver if ver is None else self.settings.coerce_version(ver)
            )
            if target_ver is None:
                raise AssetError("asset manifest version is not set")
            await self._ensure_loaded_locked(target_ver)

    async def init(self, ver: int | str) -> None:
        self.set_version(ver)
        await self.ensure_loaded(ver)

    # ------------------------------------------------------------ download

    async def resolve_asset(self, url: str) -> AssetEntry:
        await self.ensure_loaded()
        try:
            return self.registries[url]
        except KeyError as exc:
            raise AssetError(f"资源清单中不存在：{url}") from exc

    async def has_asset(self, url: str) -> bool:
        """判断资源是否存在于当前资源清单中（必要时先加载清单）。"""
        await self.ensure_loaded()
        return url in self.registries

    async def download(self, url: str) -> bytes:
        """下载清单中的任意资源，例如 ``a/unit_icon_unit_100101.unity3d``。"""
        pool_hash, category = await self.resolve_asset(url)
        download_url = self.region_config.pool_url(pool_hash, category)
        logger.info(f"downloading asset {url} -> {download_url}")
        client = self._get_client()
        try:
            headers = dict(self.region_config.download_headers)
            response = await client.get(
                download_url, **({"headers": headers} if headers else {})
            )
            response.raise_for_status()
            content = response.content
        except Exception as exc:  # noqa: BLE001
            raise AssetError(f"下载资源失败 {url}：{exc}") from exc
        expected_md5 = self.content_md5s.get(url)
        if expected_md5:
            actual_md5 = hashlib.md5(content).hexdigest()
            if actual_md5 != expected_md5.lower():
                raise AssetError(
                    f"资源 {url} 校验失败：期望 md5 {expected_md5}，"
                    f"实际 {actual_md5}"
                )
        return content

    # ------------------------------------------------------------ Unity

    def _unitypy(self):
        try:
            import UnityPy
            from UnityPy.enums import ClassIDType
        except ImportError as exc:  # pragma: no cover - 依赖缺失时的提示
            raise AssetError("解析 Unity 资源需要安装 UnityPy") from exc
        UnityPy.config.FALLBACK_UNITY_VERSION = self.region_config.unity_version
        return UnityPy, ClassIDType

    async def extract_database(self) -> bytes:
        """下载当前版本的 masterdata 并返回 SQLite 数据库字节。"""
        UnityPy, _ = self._unitypy()
        data = await self.download("a/masterdata_master.unity3d")
        try:
            environment = UnityPy.load(data)
        except Exception as exc:  # noqa: BLE001
            raise AssetError(f"解析 masterdata 数据库失败：{exc}") from exc
        # 不同区服/Unity 版本的 bundle 里对象顺序不同：台服 masterdata 包首个
        # 对象是 AssetBundle，TextAsset 在后；按 SQLite 文件头优先挑真正脚本。
        fallback_scripts: list[bytes] = []
        for obj in environment.objects:
            try:
                asset = obj.read()
            except Exception:  # noqa: BLE001 - 跳过非脚本/损坏对象
                continue
            script = getattr(asset, "m_Script", None)
            if script is None:
                script = getattr(asset, "script", None)
            if script is None:
                continue
            if isinstance(script, str):
                raw = script.encode("utf-8", "surrogateescape")
            else:
                try:
                    raw = bytes(script)
                except TypeError:
                    continue
            if raw.startswith(SQLITE_HEADER):
                return raw
            fallback_scripts.append(raw)
        if fallback_scripts:
            return fallback_scripts[0]
        raise AssetError("解析 masterdata 数据库失败：资源包中没有脚本文本")

    async def _extract_texture(self, data: bytes) -> Optional[Any]:
        UnityPy, ClassIDType = self._unitypy()
        try:
            environment = UnityPy.load(data)
            for obj in environment.objects:
                if obj.type == ClassIDType.Texture2D:
                    asset = obj.read()
                    return asset.image
        except Exception as exc:  # noqa: BLE001
            raise AssetError(f"解析 Texture2D 失败：{exc}") from exc
        return None

    async def download_texture(self, url: str) -> Optional[Any]:
        data = await self.download(url)
        return await self._extract_texture(data)

    async def unit_icon(self, unit_id: int) -> Optional[Any]:
        """下载并返回指定 unit 图标的 PIL Image；资源不存在时返回 None。"""
        return await self.download_texture(
            f"a/unit_icon_unit_{unit_id}.unity3d"
        )

    async def equipment_icon(self, equip_id: int) -> Optional[Any]:
        """下载并返回普通装备图标的 PIL Image；资源不存在时返回 None。"""
        return await self.download_texture(
            f"a/icon_icon_equipment_{equip_id}.unity3d"
        )

    async def ex_equip_icon(self, equip_id: int) -> Optional[Any]:
        """下载并返回指定 Ex 装备图标的 PIL Image；资源不存在时返回 None。"""
        return await self.download_texture(
            f"a/icon_icon_extra_equip_{equip_id}.unity3d"
        )

    async def get_image(self, prefix: str, image_name: str) -> Optional[Any]:
        """通用图片资源获取，例如 ``get_image("unit_icon", "unit_100101.png")``。"""
        stem = Path(image_name).stem
        return await self.download_texture(f"a/{prefix}_{stem}.unity3d")

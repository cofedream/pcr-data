"""区服（region）配置：资源入口、版本格式与 Unity 版本。

目前支持：

- ``cn``：国服（B 站），当前仓库原有行为；
- ``tw``：台服（So-net），资源版本为 8 位字符串（如 ``00620001``），
  权威版本来自登录后 ``game_start`` 的 ``required_res_ver``。本包不实现
  登录协议，因此用 APK 内置/配置的兜底版本；可通过
  ``DataSettings(resource_version=...)`` 或 ``PCR_DATA_RESOURCE_VERSION``、
  CLI ``--version`` 指定。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

REGION_CN = "cn"
REGION_TW = "tw"
SUPPORTED_REGIONS = (REGION_CN, REGION_TW)

MANIFEST_CATEGORY = "AssetBundles/Android"
ROOT_MANIFEST = "manifest/manifest_assetmanifest"
SQLITE_HEADER = b"SQLite format 3\x00"

DEFAULT_UNITY_VERSION = "6000.0.58f2"
TW_UNITY_VERSION = "6000.0.75f1"
TW_DEFAULT_RESOURCE_VERSION = "00620001"

CN_RES_BASE = "https://l1-prod-patch-gzlj.bilibiligame.net/client_ob_771"
CN_MAINTENANCE_URL = (
    "https://l3-prod-all-gs-gzlj.bilibiligame.net/"
    "source_ini/get_maintenance_status?format=json"
)
CN_APP_VERSION = "11.7.2"
CN_MAINTENANCE_HEADERS = {
    "Accept-Encoding": "gzip",
    "User-Agent": "Dalvik/2.1.0 (Linux, U, Android 5.1.1, PCRT00 Build/LMY48Z)",
    "X-Unity-Version": "2021.3.20f1c1",
    "APP-VER": CN_APP_VERSION,
    "BATTLE-LOGIC-VERSION": "4",
    "BUNDLE-VER": "",
    "DEVICE": "2",
    "DEVICE-NAME": "OPPO PCRT00",
    "EXCEL-VER": "1.0.0",
    "GRAPHICS-DEVICE-NAME": "Adreno (TM) 640",
    "IP-ADDRESS": "10.0.2.15",
    "KEYCHAIN": "",
    "LOCALE": "CN",
    "PLATFORM-OS-VERSION": (
        "Android OS 5.1.1 / API-22 (LMY48Z/rel.se.infra.20200612.100533)"
    ),
    "REGION-CODE": "",
    "RES-VER": "10002200",
    "SHORT-UDID": "0",
    "RES-KEY": "ab00a0a6dd915a052a2ef7fd649083e5",
    "PLATFORM": "2",
    "PLATFORM-ID": "2",
    "CHANNEL-ID": "1",
    "DEVICE-ID": "7b1703a5d9b394e24051d7a5d4818f17",
}

TW_RESOURCE_BASE = "https://img-pc.so-net.tw"
TW_APP_VERSION = "6.0.1"
# CDN 本身不校验登录态；带 Unity 版本头与客户端 UA 更贴近真实请求。
TW_DOWNLOAD_HEADERS = {
    "User-Agent": (
        f"UnityPlayer/{TW_UNITY_VERSION} "
        "(UnityWebRequest/1.0, libcurl/8.10.1-DEV)"
    ),
    "X-Unity-Version": TW_UNITY_VERSION,
}


class RegionError(ValueError):
    """区服或该区服下的版本号不合法。"""


@dataclass(frozen=True)
class RegionConfig:
    code: str
    label: str
    resource_base: str
    manifest_base: str
    pool_base: str
    version_digits: int
    pad_version: bool
    unity_version: str
    app_version: str
    default_resource_version: Optional[int] = None
    maintenance_url: Optional[str] = None
    maintenance_headers: Mapping[str, str] = field(default_factory=dict)
    download_headers: Mapping[str, str] = field(default_factory=dict)

    def format_version(self, version: int | str) -> str:
        """把内部整数版本转成该区服的展示/URL/文件名形式。

        国服保持历史行为（``str(int(version))``）；台服固定补足 8 位前导零。
        """
        number = int(version)
        if number <= 0:
            raise RegionError(f"无效的版本号：{version!r}")
        if self.pad_version:
            return f"{number:0{self.version_digits}d}"
        return str(number)

    def coerce_version(self, value: int | str) -> int:
        """把外部传入的版本规范化成内部整数（不校验位数下限）。"""
        if isinstance(value, bool):
            raise RegionError(f"无效的版本号：{value!r}")
        if isinstance(value, str):
            text = value.strip()
            if not text.isdigit():
                raise RegionError(f"无效的版本号：{value!r}")
            if len(text) > self.version_digits:
                raise RegionError(
                    f"{self.label}版本号最多 {self.version_digits} 位：{value!r}"
                )
            number = int(text)
        else:
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise RegionError(f"无效的版本号：{value!r}") from exc
        if number <= 0 or number >= 10 ** self.version_digits:
            raise RegionError(
                f"{self.label}版本号必须在 1..{10 ** self.version_digits - 1} 之间："
                f"{value!r}"
            )
        return number

    def validate_explicit_version(self, value: int | str) -> int:
        """校验显式传入的数据库版本号。"""
        number = self.coerce_version(value)
        # 国服数据库版本沿用 12 位日期式版本号；台服 00620001 这类值转成
        # 整数会丢失前导零，因此只要求落在 8 位范围内并允许前导零。
        if not self.pad_version and len(str(number)) != self.version_digits:
            raise RegionError(
                f"{self.label}数据库版本号应为 {self.version_digits} 位数字："
                f"{value!r}"
            )
        return number

    def parse_filename_version(self, stem: str) -> int:
        """从 ``{version}.db`` 的文件名解析版本号。"""
        if not stem.isdigit() or len(stem) != self.version_digits:
            raise RegionError(
                f"{self.label}数据库文件名应为 {self.version_digits} 位数字："
                f"{stem!r}"
            )
        return int(stem)

    def manifest_urlroot(self, version: int | str) -> str:
        """资源清单根路径（以 ``/`` 结尾，后面接 ``manifest/...``）。"""
        formatted = self.format_version(self.coerce_version(version))
        if self.code == REGION_TW:
            return (
                f"{self.manifest_base}/{formatted}/Jpn/AssetBundles/Android/"
            )
        return f"{self.manifest_base}/AssetBundles/Android/{formatted}/"

    def pool_url(self, pool_hash: str, category: str) -> str:
        """内容寻址 pool 地址。

        国服：``pool/{category}/{hash[:2]}/{hash}``；
        台服：``dl/pool/AssetBundles/{hash[:2]}/{hash}``（不带 category）。
        """
        if self.code == REGION_TW:
            return f"{self.pool_base}/{pool_hash[:2]}/{pool_hash}"
        return f"{self.pool_base}/{category}/{pool_hash[:2]}/{pool_hash}"


REGION_CONFIGS: dict[str, RegionConfig] = {
    REGION_CN: RegionConfig(
        code=REGION_CN,
        label="国服",
        resource_base=CN_RES_BASE,
        manifest_base=f"{CN_RES_BASE}/Manifest",
        pool_base=f"{CN_RES_BASE}/pool",
        version_digits=12,
        pad_version=False,
        unity_version=DEFAULT_UNITY_VERSION,
        app_version=CN_APP_VERSION,
        default_resource_version=None,
        maintenance_url=CN_MAINTENANCE_URL,
        maintenance_headers=CN_MAINTENANCE_HEADERS,
    ),
    REGION_TW: RegionConfig(
        code=REGION_TW,
        label="台服",
        resource_base=TW_RESOURCE_BASE,
        manifest_base=f"{TW_RESOURCE_BASE}/dl/Resources",
        pool_base=f"{TW_RESOURCE_BASE}/dl/pool/AssetBundles",
        version_digits=8,
        pad_version=True,
        unity_version=TW_UNITY_VERSION,
        app_version=TW_APP_VERSION,
        default_resource_version=int(TW_DEFAULT_RESOURCE_VERSION),
        maintenance_url=None,
        maintenance_headers={},
        download_headers=TW_DOWNLOAD_HEADERS,
    ),
}


def normalize_region(region: Optional[str]) -> str:
    """规范化区服代码；空值回落到国服。"""
    value = (region or "").strip().lower()
    if not value:
        return REGION_CN
    if value not in REGION_CONFIGS:
        raise RegionError(
            f"不支持的区服：{region!r}（支持：{', '.join(SUPPORTED_REGIONS)}）"
        )
    return value


def get_region_config(region: Optional[str]) -> RegionConfig:
    return REGION_CONFIGS[normalize_region(region)]


def default_region() -> str:
    return normalize_region(os.environ.get("PCR_DATA_REGION") or REGION_CN)


def bundled_rainbow_path(region: Optional[str] = REGION_CN) -> Path:
    """包内自带的 rainbow 映射文件。"""
    code = normalize_region(region)
    name = "rainbow_tw.json" if code == REGION_TW else "rainbow.json"
    return Path(__file__).resolve().parent / "data" / name

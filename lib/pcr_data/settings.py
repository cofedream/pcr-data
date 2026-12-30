"""pcr-data 的部署配置。

运行时文件都放在 ``data_dir`` 下，不再写回包目录：

- 国服（``region="cn"``，默认）：``db/``、``manifest/``、``image/``、``asset/``、
  ``ub/``、``unit_recognizer.pkl`` 直接位于 ``data_dir``，兼容旧布局；
- 台服（``region="tw"``）：以上目录与 ``rainbow.json`` 放在
  ``data_dir/tw/`` 下，避免与国服缓存互相覆盖；
- ``db/{版本}.db``：游戏数据库；
- ``manifest/{版本}.compact.msgpack``：资源清单缓存；
- ``image/``：图标等图片缓存；
- ``asset/{版本}/...``：按版本缓存的原始资源包（角色 UB 动画等）；
- ``ub/{版本}/{unit_id}.json``：按版本缓存的角色 UB 时长解析结果；
- ``unit_recognizer.pkl``：角色识别模板；
- ``rainbow.json``：可选，官方数据库哈希表名还原映射（不提供时使用包内自带
  的国服 ``rainbow.json`` 或台服 ``rainbow_tw.json``）。

路径与区服覆盖方式（环境变量优先）：

- ``PCR_DATA_DIR``：数据根目录；
- ``PCR_DATA_REGION``：区服，``cn`` 或 ``tw``；
- ``PCR_DATA_RESOURCE_VERSION``：资源版本兜底值（台服默认 ``00620001``）；
- ``PCR_DATA_RAINBOW``：自定义 rainbow 映射路径。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .regions import (
    REGION_CN,
    RegionConfig,
    bundled_rainbow_path,
    default_region,
    get_region_config,
    normalize_region,
)


def default_data_dir() -> Path:
    override = os.environ.get("PCR_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".pcr_data"


@dataclass
class DataSettings:
    data_dir: Path = field(default_factory=default_data_dir)
    timeout: float = 20.0
    rainbow_path: Optional[Path] = None
    region: str = field(default_factory=default_region)
    resource_version: Optional[int] = None

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser()
        self.region = normalize_region(self.region)
        config = get_region_config(self.region)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.region_dir.mkdir(parents=True, exist_ok=True)

        if self.resource_version is None:
            override = os.environ.get("PCR_DATA_RESOURCE_VERSION")
            if override:
                self.resource_version = override
        if (
            self.resource_version is None
            and config.default_resource_version is not None
        ):
            self.resource_version = config.default_resource_version
        if self.resource_version is not None:
            self.resource_version = config.coerce_version(self.resource_version)

        if self.rainbow_path is None:
            override = os.environ.get("PCR_DATA_RAINBOW")
            if override:
                self.rainbow_path = Path(override).expanduser()
            else:
                user_path = self.region_dir / "rainbow.json"
                self.rainbow_path = (
                    user_path
                    if user_path.exists()
                    else bundled_rainbow_path(self.region)
                )
        else:
            self.rainbow_path = Path(self.rainbow_path).expanduser()

    @classmethod
    def load(
        cls,
        data_dir: str | os.PathLike[str] | None = None,
        *,
        rainbow_path: str | os.PathLike[str] | None = None,
        region: str | None = None,
        resource_version: int | str | None = None,
    ) -> "DataSettings":
        directory = Path(data_dir).expanduser() if data_dir else default_data_dir()
        rainbow = (
            Path(rainbow_path).expanduser() if rainbow_path is not None else None
        )
        region_value = region
        if region_value is None:
            region_value = os.environ.get("PCR_DATA_REGION") or REGION_CN
        version_value = resource_version
        if version_value is None:
            version_value = os.environ.get("PCR_DATA_RESOURCE_VERSION")
        return cls(
            data_dir=directory,
            rainbow_path=rainbow,
            region=region_value,
            resource_version=version_value,
        )

    @property
    def region_config(self) -> RegionConfig:
        return get_region_config(self.region)

    @property
    def region_dir(self) -> Path:
        """该区服实际使用的数据目录。国服兼容旧布局，台服位于 ``data_dir/tw``。"""
        if self.region == REGION_CN:
            return self.data_dir
        return self.data_dir / self.region

    @property
    def version_digits(self) -> int:
        return self.region_config.version_digits

    def format_version(self, version: int | str) -> str:
        return self.region_config.format_version(version)

    def coerce_version(self, version: int | str) -> int:
        return self.region_config.coerce_version(version)

    def validate_explicit_version(self, version: int | str) -> int:
        return self.region_config.validate_explicit_version(version)

    @property
    def db_dir(self) -> Path:
        return self.region_dir / "db"

    @property
    def manifest_dir(self) -> Path:
        return self.region_dir / "manifest"

    @property
    def image_dir(self) -> Path:
        return self.region_dir / "image"

    @property
    def asset_dir(self) -> Path:
        """按版本号隔离的原始资源包缓存目录。"""
        return self.region_dir / "asset"

    @property
    def ub_dir(self) -> Path:
        """按版本号隔离的角色 UB 时长结果缓存目录。"""
        return self.region_dir / "ub"

    @property
    def recognizer_path(self) -> Path:
        return self.region_dir / "unit_recognizer.pkl"

"""pcr-data 的部署配置。

运行时文件都放在 ``data_dir`` 下，不再写回包目录：

- ``db/{版本}.db``：游戏数据库；
- ``manifest/{版本}.compact.msgpack``：资源清单缓存；
- ``image/``：图标等图片缓存；
- ``asset/{版本}/...``：按版本缓存的原始资源包（角色 UB 动画等）；
- ``ub/{版本}/{unit_id}.json``：按版本缓存的角色 UB 时长解析结果；
- ``unit_recognizer.pkl``：角色识别模板；
- ``rainbow.json``：可选，官方数据库哈希表名还原映射（不提供时使用包内自带版本）。

路径覆盖方式（环境变量优先）：

- ``PCR_DATA_DIR``：数据目录；
- ``PCR_DATA_RAINBOW``：自定义 rainbow.json 路径。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


def default_data_dir() -> Path:
    override = os.environ.get("PCR_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".pcr_data"


def bundled_rainbow_path() -> Path:
    """包内自带的 rainbow.json，保证只装包也能还原官方数据库表名。"""
    return Path(__file__).resolve().parent / "data" / "rainbow.json"


@dataclass
class DataSettings:
    data_dir: Path = field(default_factory=default_data_dir)
    timeout: float = 20.0
    rainbow_path: Optional[Path] = None

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if self.rainbow_path is None:
            override = os.environ.get("PCR_DATA_RAINBOW")
            if override:
                self.rainbow_path = Path(override).expanduser()
            else:
                user_path = self.data_dir / "rainbow.json"
                self.rainbow_path = (
                    user_path if user_path.exists() else bundled_rainbow_path()
                )
        else:
            self.rainbow_path = Path(self.rainbow_path).expanduser()

    @classmethod
    def load(
        cls,
        data_dir: str | os.PathLike[str] | None = None,
        *,
        rainbow_path: str | os.PathLike[str] | None = None,
    ) -> "DataSettings":
        directory = Path(data_dir).expanduser() if data_dir else default_data_dir()
        rainbow = (
            Path(rainbow_path).expanduser() if rainbow_path is not None else None
        )
        return cls(data_dir=directory, rainbow_path=rainbow)

    @property
    def db_dir(self) -> Path:
        return self.data_dir / "db"

    @property
    def manifest_dir(self) -> Path:
        return self.data_dir / "manifest"

    @property
    def image_dir(self) -> Path:
        return self.data_dir / "image"

    @property
    def asset_dir(self) -> Path:
        """按版本号隔离的原始资源包缓存目录。"""
        return self.data_dir / "asset"

    @property
    def ub_dir(self) -> Path:
        """按版本号隔离的角色 UB 时长结果缓存目录。"""
        return self.data_dir / "ub"

    @property
    def recognizer_path(self) -> Path:
        return self.data_dir / "unit_recognizer.pkl"

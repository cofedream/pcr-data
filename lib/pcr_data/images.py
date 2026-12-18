"""图片资源缓存管理（角色图标、Ex 装备图标与通用图片）。

缓存布局与 autopcr 兼容：
- 角色图标：``image/unit_icon_unit_{unit}.png``
- Ex 装备图标：``image/icon_icon_extra_equip_{equip_id}.png``
- 通用图片：``image/{prefix}_{image_name}``
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from loguru import logger

from .assets import AssetClient
from .settings import DataSettings


class ImageManager:
    def __init__(self, settings: DataSettings, assets: AssetClient):
        self.settings = settings
        self.assets = assets

    @property
    def path(self) -> Path:
        directory = self.settings.image_dir
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @staticmethod
    def normalize_unit_icon(unit_id: int, star: int = 3) -> int:
        """把角色 ID / 星级归一成图标资源编号。

        与 autopcr 的 ``imagemgr.unit_icon`` 保持一致：大于 100000 的 unit_id
        视为角色完整 ID（如 100101），先整除 100 取角色编号；星级只支持
        1 / 3 / 6，其它值回落到不大于它的最大可用星级（默认 3 星）。
        """
        unit_id = int(unit_id)
        if unit_id > 100000:
            unit_id //= 100
        star = next((s for s in (6, 3, 1) if s <= int(star)), 3)
        return unit_id * 100 + star * 10 + 1

    def unit_icon_path(self, unit_id: int, star: int = 3) -> Path:
        unit = self.normalize_unit_icon(unit_id, star)
        return self.path / f"unit_icon_unit_{unit}.png"

    def equipment_icon_path(self, equip_id: int) -> Path:
        return self.path / f"icon_icon_equipment_{int(equip_id)}.png"

    def ex_equip_icon_path(self, equip_id: int) -> Path:
        return self.path / f"icon_icon_extra_equip_{int(equip_id)}.png"

    def image_path(self, prefix: str, image_name: str) -> Path:
        return self.path / f"{prefix}_{image_name}"

    @staticmethod
    def _open(path: Path) -> Any:
        from PIL import Image

        return Image.open(path)

    async def get_unit_icon(self, unit_id: int, star: int = 3) -> Optional[Any]:
        """获取角色图标（PIL Image）；命中缓存直接读取，失败返回 None。"""
        unit = self.normalize_unit_icon(unit_id, star)
        path = self.path / f"unit_icon_unit_{unit}.png"
        if path.exists():
            try:
                return self._open(path)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"读取角色图标缓存失败 {path}: {exc}")
        try:
            image = await self.assets.unit_icon(unit)
        except Exception as exc:  # noqa: BLE001 - 与 autopcr 一致：单图失败不阻断批处理
            logger.warning(f"获取角色图标失败 unit={unit}: {exc}")
            return None
        if image is None:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            image.save(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"保存角色图标失败 {path}: {exc}")
        return image

    async def get_equipment_icon(self, equip_id: int) -> Optional[Any]:
        """获取普通装备图标（PIL Image）；命中缓存直接读取，失败返回 None。"""
        equip_id = int(equip_id)
        path = self.path / f"icon_icon_equipment_{equip_id}.png"
        if path.exists():
            try:
                return self._open(path)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"读取装备图标缓存失败 {path}: {exc}")
        try:
            image = await self.assets.equipment_icon(equip_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"获取装备图标失败 equip={equip_id}: {exc}")
            return None
        if image is None:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            image.save(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"保存装备图标失败 {path}: {exc}")
        return image

    async def get_ex_equip_icon(self, equip_id: int) -> Optional[Any]:
        """获取 Ex 装备图标（PIL Image）；命中缓存直接读取，失败返回 None。"""
        equip_id = int(equip_id)
        path = self.path / f"icon_icon_extra_equip_{equip_id}.png"
        if path.exists():
            try:
                return self._open(path)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"读取 Ex 装备图标缓存失败 {path}: {exc}")
        try:
            image = await self.assets.ex_equip_icon(equip_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"获取 Ex 装备图标失败 equip={equip_id}: {exc}")
            return None
        if image is None:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            image.save(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"保存 Ex 装备图标失败 {path}: {exc}")
        return image

    async def get_image(self, prefix: str, image_name: str) -> Optional[Any]:
        """通用图片获取：缓存文件名 ``{prefix}_{image_name}``。"""
        path = self.path / f"{prefix}_{image_name}"
        if path.exists():
            try:
                return self._open(path)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"读取图片缓存失败 {path}: {exc}")
        try:
            image = await self.assets.get_image(prefix, image_name)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"获取图片失败 {prefix}/{image_name}: {exc}")
            return None
        if image is None:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            image.save(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"保存图片失败 {path}: {exc}")
        return image

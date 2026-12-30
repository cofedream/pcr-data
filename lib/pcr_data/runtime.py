"""进程级 ``DataService`` 单例：让多个插件共享同一份缓存与资源客户端。

约定与 ``pcr_account.runtime`` 相同：一个进程一个单例；不要在 import 阶段
调用 ``get_service()`` / ``configure_service()``，放到 ``on_startup`` 或
指令处理函数里。所有插件应 import 同一份安装好的 ``pcr_data``。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .service import DataService
from .settings import DataSettings

__all__ = [
    "close_service",
    "configure_service",
    "get_ready_service",
    "get_service",
    "has_service",
]

_service: Optional[DataService] = None


def _same_path(left: Optional[Path], right: Optional[Path]) -> bool:
    if left is None or right is None:
        return left is right
    return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()


def configure_service(settings: Optional[DataSettings] = None) -> DataService:
    """创建或返回进程级单例。

    第一次调用决定数据目录；之后传入不同数据目录会抛 ``RuntimeError``，
    避免两个插件各连一份缓存却以为在共享。
    """
    global _service
    if _service is None:
        _service = DataService(settings or DataSettings.load())
        return _service

    if settings is not None and (
        not _same_path(_service.settings.data_dir, settings.data_dir)
        or _service.settings.region != settings.region
    ):
        raise RuntimeError(
            "pcr-data 已经用另一个数据目录或区服初始化，不能再切换：\n"
            f"  已初始化：{_service.settings.region} @ "
            f"{_service.settings.region_dir}\n"
            f"  本次传入：{settings.region} @ {settings.region_dir}\n"
            "请统一设置 PCR_DATA_DIR / PCR_DATA_REGION，并确保各个插件不要在 "
            "import 阶段就调用 get_service()。"
        )
    return _service


def get_service() -> DataService:
    """取进程级单例；还没有人初始化时按默认配置创建（不创建目录）。"""
    return configure_service()


async def get_ready_service() -> DataService:
    """取单例并确保本地目录已创建（``init`` 幂等）。"""
    service = get_service()
    await service.init()
    return service


def has_service() -> bool:
    return _service is not None


async def close_service() -> None:
    global _service
    if _service is None:
        return
    service, _service = _service, None
    await service.close()

"""公主连结游戏数据与资源核心：数据库、清单、图标与角色识别模板。

不依赖 Hoshino / NoneBot。Hoshino 插件壳在仓库根目录的 ``service.py``；
其他项目只需 ``from pcr_data import get_ready_service``。

典型用法::

    from pcr_data import DataSettings, configure_service

    service = configure_service(DataSettings.load("/path/to/data"))
    await service.init()
    db_path = await service.ensure_database()
    icon = await service.get_unit_icon(100101, 3)
    summary = await service.download_all()
"""

from importlib.metadata import PackageNotFoundError, version as _dist_version

from .assets import AssetClient
from .database import (
    DatabaseManager,
    ExEquipmentInfo,
    database_path,
    latest_cached_version,
    list_cached_databases,
    read_equipment_ids,
    read_ex_equipment,
    read_ex_equipment_ids,
    read_ids,
    read_unlock_unit_ids,
    unhash_database,
)
from .errors import AssetError, DataError, DatabaseError
from .images import ImageManager
from .labyrinth import (
    LabyrinthDifficulty,
    LabyrinthEnterReward,
    LabyrinthGuild,
    LabyrinthRelic,
    LabyrinthUnit,
    read_labyrinth_difficulties,
    read_labyrinth_guild_units,
    read_labyrinth_guilds,
)
from .migrate import MigrationSummary, migrate_autopcr_cache
from .recognizer import UnitCell, UnitRecognizer
from .runtime import (
    close_service,
    configure_service,
    get_ready_service,
    get_service,
    has_service,
)
from .service import DataService, DownloadSummary
from .settings import DataSettings

try:
    __version__ = _dist_version("pcr-data")
except PackageNotFoundError:  # 源码目录直接运行（未安装）时的兜底
    __version__ = "0.0.0+unknown"

__all__ = [
    "__version__",
    "AssetClient",
    "AssetError",
    "DataError",
    "DataService",
    "DataSettings",
    "DatabaseError",
    "DatabaseManager",
    "DownloadSummary",
    "ExEquipmentInfo",
    "ImageManager",
    "LabyrinthDifficulty",
    "LabyrinthEnterReward",
    "LabyrinthGuild",
    "LabyrinthRelic",
    "LabyrinthUnit",
    "MigrationSummary",
    "UnitCell",
    "UnitRecognizer",
    "close_service",
    "configure_service",
    "database_path",
    "get_ready_service",
    "get_service",
    "has_service",
    "latest_cached_version",
    "list_cached_databases",
    "migrate_autopcr_cache",
    "read_equipment_ids",
    "read_ex_equipment",
    "read_ex_equipment_ids",
    "read_ids",
    "read_labyrinth_difficulties",
    "read_labyrinth_guild_units",
    "read_labyrinth_guilds",
    "read_unlock_unit_ids",
    "unhash_database",
]

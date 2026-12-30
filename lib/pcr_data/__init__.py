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
from .clan_battle import (
    ClanBattleBoss,
    ClanBattleMap,
    ClanBattlePeriod,
    read_clan_battle_boss,
    read_clan_battle_bosses,
    read_clan_battle_maps,
    read_clan_battle_periods,
)
from .database import (
    DatabaseInfo,
    DatabaseManager,
    DatabaseUpdateInfo,
    ExEquipmentInfo,
    database_path,
    latest_cached_version,
    list_cached_databases,
    read_database_info,
    read_equipment_ids,
    read_ex_equipment,
    read_ex_equipment_ids,
    read_ids,
    read_unlock_unit_ids,
    unhash_database,
    verify_database,
)
from .errors import AssetError, DataError, DatabaseError, SpineError
from .growth import (
    ExEquipmentEnhanceLevel,
    ExperienceTalentLevel,
    TalentSkillNode,
    TeamSkillNode,
    UnitRoleMasteryEnhancement,
    UnitRoleMasterySlot,
    read_ex_equipment_enhance_levels,
    read_experience_talent_levels,
    read_talent_skill_nodes,
    read_team_skill_nodes,
    read_unit_role_mastery_enhancements,
    read_unit_role_mastery_slots,
)
from .images import ImageManager
from .labyrinth import (
    LabyrinthBoss,
    LabyrinthDifficulty,
    LabyrinthEnterReward,
    LabyrinthExQuestEnemy,
    LabyrinthGuild,
    LabyrinthRelic,
    LabyrinthUnit,
    read_labyrinth_bosses,
    read_labyrinth_difficulties,
    read_labyrinth_ex_quest_enemies,
    read_labyrinth_guild_units,
    read_labyrinth_guilds,
)
from .migrate import MigrationSummary, migrate_autopcr_cache
from .recognizer import UnitCell, UnitRecognizer
from .regions import (
    REGION_CN,
    REGION_TW,
    RegionConfig,
    RegionError,
    get_region_config,
)
from .runtime import (
    close_service,
    configure_service,
    get_ready_service,
    get_service,
    has_service,
)
from .service import DataService, DownloadSummary
from .settings import DataSettings
from .ub_duration import UbDuration, UbDurationManager
from .units import (
    UnitFact,
    read_unit_equipment_slots,
    read_unit_facts,
)

try:
    __version__ = _dist_version("pcr-data")
except PackageNotFoundError:  # 源码目录直接运行（未安装）时的兜底
    __version__ = "0.0.0+unknown"

__all__ = [
    "__version__",
    "AssetClient",
    "AssetError",
    "ClanBattleBoss",
    "ClanBattleMap",
    "ClanBattlePeriod",
    "DataError",
    "DataService",
    "DataSettings",
    "DatabaseError",
    "DatabaseInfo",
    "DatabaseManager",
    "DatabaseUpdateInfo",
    "DownloadSummary",
    "ExEquipmentEnhanceLevel",
    "ExEquipmentInfo",
    "ExperienceTalentLevel",
    "ImageManager",
    "LabyrinthBoss",
    "LabyrinthDifficulty",
    "LabyrinthEnterReward",
    "LabyrinthExQuestEnemy",
    "LabyrinthGuild",
    "LabyrinthRelic",
    "LabyrinthUnit",
    "MigrationSummary",
    "REGION_CN",
    "REGION_TW",
    "RegionConfig",
    "RegionError",
    "SpineError",
    "TalentSkillNode",
    "TeamSkillNode",
    "UbDuration",
    "UbDurationManager",
    "UnitCell",
    "UnitFact",
    "UnitRecognizer",
    "UnitRoleMasteryEnhancement",
    "UnitRoleMasterySlot",
    "close_service",
    "configure_service",
    "database_path",
    "get_ready_service",
    "get_region_config",
    "get_service",
    "has_service",
    "latest_cached_version",
    "list_cached_databases",
    "migrate_autopcr_cache",
    "read_clan_battle_boss",
    "read_clan_battle_bosses",
    "read_clan_battle_maps",
    "read_clan_battle_periods",
    "read_database_info",
    "read_equipment_ids",
    "read_ex_equipment",
    "read_ex_equipment_enhance_levels",
    "read_ex_equipment_ids",
    "read_experience_talent_levels",
    "read_ids",
    "read_labyrinth_bosses",
    "read_labyrinth_difficulties",
    "read_labyrinth_ex_quest_enemies",
    "read_labyrinth_guild_units",
    "read_labyrinth_guilds",
    "read_talent_skill_nodes",
    "read_team_skill_nodes",
    "read_unit_equipment_slots",
    "read_unit_facts",
    "read_unit_role_mastery_enhancements",
    "read_unit_role_mastery_slots",
    "read_unlock_unit_ids",
    "unhash_database",
    "verify_database",
]

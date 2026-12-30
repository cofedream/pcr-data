"""资源核心服务：数据库、清单、图片、识别模板的统一入口。

这一层不依赖 Hoshino / NoneBot，插件壳（仓库根目录的 ``service.py``）只
负责收指令、发消息；其他项目可以直接复用这里的 API。

典型用法::

    from pcr_data import DataSettings, configure_service

    service = configure_service(DataSettings.load("/path/to/data"))
    await service.init()

    db_path = await service.ensure_database()
    icon = await service.get_unit_icon(100101, 3)
    summary = await service.download_all()
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from loguru import logger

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
    read_unlock_unit_ids,
    verify_database,
)
from .errors import DatabaseError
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
from .recognizer import UnitRecognizer
from .settings import DataSettings
from .ub_duration import (
    UbDuration,
    UbDurationManager,
    normalize_ub_kind,
)
from .units import (
    UnitFact,
    read_unit_equipment_slots,
    read_unit_facts,
)

ProgressCallback = Callable[[str, int, int], None]


@dataclass
class DownloadSummary:
    """一次完整资源下载的结果统计。"""

    db_version: Optional[int] = None
    db_version_text: Optional[str] = None
    unit_count: int = 0
    unit_icon_count: int = 0
    unit_failures: int = 0
    ex_equip_count: int = 0
    ex_equip_icon_count: int = 0
    ex_equip_failures: int = 0
    recognizer_templates: int = 0
    unit_skipped: int = 0

    def text(self) -> str:
        version = self.db_version_text or self.db_version or "未知"
        return (
            f"数据库版本：{version}\n"
            f"角色图标：{self.unit_icon_count}/{self.unit_count * 3} 张"
            f"（跳过 {self.unit_skipped}，失败 {self.unit_failures}）\n"
            f"Ex装备图标：{self.ex_equip_icon_count}/{self.ex_equip_count} 张"
            f"（失败 {self.ex_equip_failures}）\n"
            f"识别模板：{self.recognizer_templates} 个"
        )


class DataService:
    def __init__(
        self,
        settings: Optional[DataSettings] = None,
        *,
        assets: Optional[AssetClient] = None,
        database: Optional[DatabaseManager] = None,
        images: Optional[ImageManager] = None,
        recognizer: Optional[UnitRecognizer] = None,
        ub_durations: Optional[UbDurationManager] = None,
    ):
        self.settings = settings or DataSettings.load()
        self.assets = assets or AssetClient(self.settings)
        self.database = database or DatabaseManager(self.settings, self.assets)
        self.images = images or ImageManager(self.settings, self.assets)
        self.recognizer = recognizer or UnitRecognizer(
            self.settings.recognizer_path
        )
        self.ub_durations = ub_durations or UbDurationManager(
            self.settings, self.assets
        )
        self._initialized = False

    async def init(self) -> None:
        """创建本地目录；幂等。"""
        if self._initialized:
            return
        for directory in (
            self.settings.db_dir,
            self.settings.manifest_dir,
            self.settings.image_dir,
            self.settings.asset_dir,
            self.settings.ub_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self._initialized = True

    async def close(self) -> None:
        await self.assets.close()

    async def migrate_from_autopcr(self, source_dir: str | Path) -> MigrationSummary:
        """从 autopcr 缓存目录迁移/合并数据（不重新下载）。"""
        await self.init()
        summary = migrate_autopcr_cache(self.settings, source_dir)
        if self.recognizer.data_path == self.settings.recognizer_path:
            self.recognizer._loaded = False
            self.recognizer._templates = {}
        return summary

    # ------------------------------------------------------------ 数据库与清单

    @property
    def db_path(self) -> Optional[Path]:
        return self.database.path

    @property
    def db_version(self) -> Optional[int]:
        return self.database.ver

    @property
    def manifest_version(self) -> Optional[int]:
        return self.assets.ver

    async def latest_manifest_version(self) -> int:
        return await self.assets.latest_manifest_version()

    async def latest_required_manifest_version(self) -> int:
        return await self.assets.latest_manifest_version(required=True)

    async def ensure_database(
        self,
        version: Optional[int] = None,
        *,
        force_update: bool = False,
        load_manifest: bool = True,
        verify: bool = True,
    ) -> Path:
        """确保数据库可用：本地有最新版就直接用，缺失或强制更新时再下载。

        ``load_manifest=False`` 时只准备数据库，资源清单等首次获取图片时再加载。
        ``verify=True`` 时复用或落盘前都会校验数据库完整性与表结构。
        """
        await self.init()
        return await self.database.ensure(
            version,
            force_update=force_update,
            load_manifest=load_manifest,
            verify=verify,
        )

    async def update_database(self) -> Path:
        """查询线上最新版本并更新数据库。"""
        return await self.ensure_database(force_update=True)

    def get_database_info(
        self, version: Optional[int] = None
    ) -> Optional[DatabaseInfo]:
        """返回本地已缓存数据库的版本/大小/SHA-256；不联网。

        ``version=None`` 取本地最新版本文件；没有该版本文件时返回 None。
        """
        if version is None:
            cached = list_cached_databases(self.settings.db_dir)
            if not cached:
                return None
            version = cached[-1][0]
        path = database_path(
            self.settings.db_dir, int(version), region=self.settings.region
        )
        if not path.is_file():
            return None
        return read_database_info(
            path, version=int(version), region=self.settings.region
        )

    async def check_database_update(
        self, *, required: bool = False
    ) -> DatabaseUpdateInfo:
        """查询线上最新版本并与本地最新已校验版本比较，不下载数据库。

        国服：``required=True`` 时使用维护公告接口的 ``required_manifest_ver``
        （与 autopcr-db-builder 一致），默认使用 ``manifest_ver``。
        台服：使用 ``DataSettings.resource_version``（APK 内置/配置的兜底
        版本），不发起登录请求。两个区服返回的版本号均为内部整数，台服可用
        :meth:`DataSettings.format_version` 显示为 8 位字符串。
        网络失败抛 :class:`AssetError`。
        """
        if required:
            latest_version = await self.assets.latest_manifest_version(
                required=True
            )
        else:
            latest_version = await self.assets.latest_manifest_version()
        local_version: Optional[int] = None
        for version, path in reversed(list_cached_databases(self.settings.db_dir)):
            try:
                verify_database(
                    path, version=version, region=self.settings.region
                )
            except DatabaseError as exc:
                logger.warning(
                    f"ignore invalid local database version {version}: {exc}"
                )
                continue
            local_version = version
            break
        return DatabaseUpdateInfo(
            local_version=local_version,
            latest_version=int(latest_version),
            update_available=(
                local_version is None or int(latest_version) > local_version
            ),
        )

    async def ensure_manifest(self, version: Optional[int] = None) -> int:
        """确保指定/本地最新版本的资源清单已加载，返回清单版本。"""
        await self.init()
        if version is None:
            if self.database.ver is not None:
                version = self.database.ver
            else:
                version = latest_cached_version(self.settings.db_dir)
            if version is None:
                version = await self.assets.latest_manifest_version()
        version = self.settings.coerce_version(version)
        self.assets.set_version(version)
        await self.assets.ensure_loaded(version)
        return version

    async def get_asset(self, url: str) -> bytes:
        """获取清单中的任意 Unity 资源包字节。"""
        await self.ensure_manifest()
        return await self.assets.download(url)

    async def get_unit_ids(self) -> List[int]:
        """读取所有可解锁角色 ID（``unlock_unit_condition.unit_id``）。"""
        db_path = await self.ensure_database()
        return read_unlock_unit_ids(db_path)

    async def get_equipment_ids(self) -> List[int]:
        """读取所有普通装备 ID（``equipment_data.equipment_id``）。"""
        db_path = await self.ensure_database()
        return read_equipment_ids(db_path)

    async def get_ex_equipment_ids(self) -> List[int]:
        """读取所有 Ex 装备 ID（``ex_equipment_data.ex_equipment_id``）。"""
        db_path = await self.ensure_database()
        return read_ex_equipment_ids(db_path)

    async def get_ex_equipment_info(
        self, equip_id: int
    ) -> Optional[ExEquipmentInfo]:
        """读取单件 Ex 装备的完整信息；不存在时返回 None。"""
        db_path = await self.ensure_database()
        items = read_ex_equipment(db_path, equip_id=equip_id)
        return items[0] if items else None

    async def list_ex_equipment(
        self,
        *,
        rarity: Optional[int] = None,
        category: Optional[int] = None,
    ) -> List[ExEquipmentInfo]:
        """列出 Ex 装备信息；彩装（EX★5）传 ``rarity=5``。"""
        db_path = await self.ensure_database()
        return read_ex_equipment(db_path, rarity=rarity, category=category)

    # ------------------------------------------------------------ 角色基础数据

    async def get_unit_facts(
        self, *, base_form_only: bool = False
    ) -> List[UnitFact]:
        """读取角色攻击类型、伤害类型与站位；可按基础形态过滤。"""
        db_path = await self.ensure_database()
        return read_unit_facts(db_path, base_form_only=base_form_only)

    async def get_unit_equipment_slots(
        self, unit_id: int, promotion_level: int
    ) -> List[bool]:
        """读取角色某品级的 6 个装备槽位是否存在装备。"""
        db_path = await self.ensure_database()
        return read_unit_equipment_slots(db_path, unit_id, promotion_level)

    async def get_unit_ub_durations(
        self,
        unit_id: Optional[int] = None,
        *,
        ub_kind: Optional[str] = None,
        version: Optional[int] = None,
        refresh: bool = False,
    ) -> List[UbDuration]:
        """获取角色 UB 的 Spine 动画时长列表。

        不传 ``unit_id`` 返回全部可编队角色；``ub_kind`` 可选
        ``"normal"``（常态 UB）或 ``"ub_plus"``（6★ UB+）。需要实例与资源
        清单；下载的 ``.cysp.unity3d`` 与解析结果都按版本号缓存在本地。
        """
        kind = normalize_ub_kind(ub_kind)
        db_path = await self.ensure_database(version)
        actual_version = int(self.database.ver)
        await self.ensure_manifest(actual_version)
        rows = await self.ub_durations.get_unit_ub_durations(
            db_path,
            version=actual_version,
            unit_ids=None if unit_id is None else [int(unit_id)],
            refresh=refresh,
        )
        if kind is not None:
            rows = [row for row in rows if row.ub_kind == kind]
        return rows

    async def get_unit_ub_duration(
        self,
        unit_id: int,
        *,
        ub_kind: str = "normal",
        variant: int = 0,
        version: Optional[int] = None,
        refresh: bool = False,
    ) -> Optional[float]:
        """获取某角色一类 UB 的耗时（秒），没有对应记录时返回 ``None``。

        同一角色同一类 UB 有多个状态分支时用 ``variant`` 选择（按片段编号
        排序，默认取第一个）；需要片段名或分支全貌时用
        :meth:`get_unit_ub_durations`。
        """
        kind = normalize_ub_kind(ub_kind)
        rows = await self.get_unit_ub_durations(
            unit_id,
            ub_kind=kind,
            version=version,
            refresh=refresh,
        )
        selected = [row for row in rows if row.ub_kind == kind]
        if variant < 0 or variant >= len(selected):
            return None
        return selected[variant].seconds

    # ------------------------------------------------------------ 公会战与养成长表

    async def get_clan_battle_periods(self) -> List[ClanBattlePeriod]:
        db_path = await self.ensure_database()
        return read_clan_battle_periods(db_path)

    async def get_clan_battle_maps(
        self, clan_battle_id: int
    ) -> List[ClanBattleMap]:
        db_path = await self.ensure_database()
        return read_clan_battle_maps(db_path, clan_battle_id)

    async def get_clan_battle_bosses(
        self, map_id: int, *, validate_name: bool = True
    ) -> List[ClanBattleBoss]:
        db_path = await self.ensure_database()
        return read_clan_battle_bosses(
            db_path, map_id, validate_name=validate_name
        )

    async def get_clan_battle_boss(
        self, map_id: int, slot: int, *, validate_name: bool = True
    ) -> ClanBattleBoss:
        db_path = await self.ensure_database()
        return read_clan_battle_boss(
            db_path, map_id, slot, validate_name=validate_name
        )

    async def get_ex_equipment_enhance_levels(
        self, rarity: int
    ) -> List[ExEquipmentEnhanceLevel]:
        db_path = await self.ensure_database()
        return read_ex_equipment_enhance_levels(db_path, rarity)

    async def get_experience_talent_levels(
        self,
    ) -> List[ExperienceTalentLevel]:
        db_path = await self.ensure_database()
        return read_experience_talent_levels(db_path)

    async def get_talent_skill_nodes(self) -> List[TalentSkillNode]:
        db_path = await self.ensure_database()
        return read_talent_skill_nodes(db_path)

    async def get_team_skill_nodes(self) -> List[TeamSkillNode]:
        db_path = await self.ensure_database()
        return read_team_skill_nodes(db_path)

    async def get_unit_role_mastery_slots(
        self,
    ) -> List[UnitRoleMasterySlot]:
        db_path = await self.ensure_database()
        return read_unit_role_mastery_slots(db_path)

    async def get_unit_role_mastery_enhancements(
        self,
    ) -> List[UnitRoleMasteryEnhancement]:
        db_path = await self.ensure_database()
        return read_unit_role_mastery_enhancements(db_path)

    # ------------------------------------------------------------ 黎明界迷宫

    async def get_labyrinth_bosses(
        self, *, areas: Optional[Sequence[int]] = None
    ) -> List[LabyrinthBoss]:
        """读取黎明界区域 BOSS 目录；可传 ``areas`` 过滤区域。"""
        db_path = await self.ensure_database()
        return read_labyrinth_bosses(db_path, areas=areas)

    async def get_labyrinth_difficulties(self) -> List[LabyrinthDifficulty]:
        """读取黎明界迷宫的已开放难度（当前数据版本定义的全部难度）。"""
        db_path = await self.ensure_database()
        return read_labyrinth_difficulties(db_path)

    async def get_labyrinth_ex_quest_enemies(
        self,
        *,
        regions: Optional[Sequence[int]] = None,
    ) -> List[LabyrinthExQuestEnemy]:
        """读取黎明界 EX 挑战关卡的敌人；可传 ``regions`` 过滤区域。"""
        db_path = await self.ensure_database()
        return read_labyrinth_ex_quest_enemies(db_path, regions=regions)

    async def get_labyrinth_guilds(self) -> List[LabyrinthGuild]:
        """读取已开放可选公会（含开局遗物、入场奖励与剔除赠送角色后的可选人数）。"""
        db_path = await self.ensure_database()
        return read_labyrinth_guilds(db_path)

    async def get_labyrinth_guild_units(
        self,
        guild_id: int,
        *,
        as_of: Optional[datetime] = None,
        exclude_granted: bool = True,
    ) -> List[LabyrinthUnit]:
        """按公会查询黎明界迷宫的可选角色。

        默认剔除开局遗物赠送且不可再选择的角色；``as_of`` 用于按时间过滤
        ``start_time``；``exclude_granted=False`` 返回未剔除的原始公会成员。
        """
        db_path = await self.ensure_database()
        return read_labyrinth_guild_units(
            db_path, guild_id, as_of=as_of, exclude_granted=exclude_granted
        )

    # ------------------------------------------------------------ 图片资源

    async def get_unit_icon(self, unit_id: int, star: int = 3) -> Optional[Any]:
        await self.ensure_manifest()
        return await self.images.get_unit_icon(unit_id, star)

    async def get_equipment_icon(self, equip_id: int) -> Optional[Any]:
        await self.ensure_manifest()
        return await self.images.get_equipment_icon(equip_id)

    async def get_ex_equip_icon(self, equip_id: int) -> Optional[Any]:
        await self.ensure_manifest()
        return await self.images.get_ex_equip_icon(equip_id)

    async def get_image(self, prefix: str, image_name: str) -> Optional[Any]:
        await self.ensure_manifest()
        return await self.images.get_image(prefix, image_name)

    # ------------------------------------------------------------ 批量任务

    async def update_unit_recognizer(self, *, force: bool = False) -> int:
        """根据数据库角色列表更新 ``unit_recognizer.pkl``，返回模板总数。"""
        unit_ids = await self.get_unit_ids()

        async def get_available_icon(unit_id: int, star: int) -> Optional[Any]:
            icon_url = (
                "a/unit_icon_unit_"
                f"{ImageManager.normalize_unit_icon(unit_id, star)}.unity3d"
            )
            if not await self.assets.has_asset(icon_url):
                return None
            return await self.get_unit_icon(unit_id, star)

        return await self.recognizer.update(
            unit_ids, get_available_icon, force=force
        )

    async def download_all(
        self, *, progress: Optional[ProgressCallback] = None
    ) -> DownloadSummary:
        """完整资源准备流程（对应 autopcr 的 ``_download_data.py``）。

        顺序：确保数据库 -> 下载所有角色的 1/3/6 星图标 -> 生成识别模板
        -> 下载所有 Ex 装备图标。
        """
        await self.init()
        db_path = await self.ensure_database()
        summary = DownloadSummary(
            db_version=self.database.ver,
            db_version_text=(
                self.settings.format_version(self.database.ver)
                if self.database.ver is not None
                else None
            ),
        )

        unit_ids = read_unlock_unit_ids(db_path)
        summary.unit_count = len(unit_ids)
        for index, raw_unit_id in enumerate(unit_ids, start=1):
            unit_id = int(raw_unit_id) // 100
            for star in (1, 3, 6):
                icon_url = (
                    "a/unit_icon_unit_"
                    f"{ImageManager.normalize_unit_icon(unit_id, star)}.unity3d"
                )
                if not await self.assets.has_asset(icon_url):
                    summary.unit_skipped += 1
                    continue
                image = await self.get_unit_icon(unit_id, star)
                if image is None:
                    summary.unit_failures += 1
                else:
                    summary.unit_icon_count += 1
            if progress is not None:
                progress("unit", index, len(unit_ids))

        summary.recognizer_templates = await self.update_unit_recognizer()

        ex_equip_ids = read_ex_equipment_ids(db_path)
        summary.ex_equip_count = len(ex_equip_ids)
        for index, equip_id in enumerate(ex_equip_ids, start=1):
            image = await self.get_ex_equip_icon(equip_id)
            if image is None:
                summary.ex_equip_failures += 1
            else:
                summary.ex_equip_icon_count += 1
            if progress is not None:
                progress("ex_equip", index, len(ex_equip_ids))

        logger.info(
            f"pcr-data download finished: db={summary.db_version}, "
            f"units={summary.unit_icon_count}/{summary.unit_count * 3}, "
            f"ex_equips={summary.ex_equip_icon_count}/{summary.ex_equip_count}, "
            f"recognizer={summary.recognizer_templates}"
        )
        return summary

    # ------------------------------------------------------------ 状态

    def status(self) -> Dict[str, Any]:
        images_dir = self.settings.image_dir
        image_count = (
            len(list(images_dir.glob("*.png"))) if images_dir.is_dir() else 0
        )

        manifest_versions = set()
        manifest_dir = self.settings.manifest_dir
        if manifest_dir.is_dir():
            for path in manifest_dir.iterdir():
                if path.suffix not in (".msgpack", ".json"):
                    continue
                stem = path.name.split(".", 1)[0]
                if stem.isdigit():
                    manifest_versions.add(int(stem))

        databases = list_cached_databases(self.settings.db_dir)
        rainbow_path = self.settings.rainbow_path
        rainbow = {
            "path": str(rainbow_path) if rainbow_path is not None else None,
            "source": self.settings.rainbow_source,
            "label": self.settings.rainbow_source_label,
            "exists": bool(
                rainbow_path is not None and Path(rainbow_path).is_file()
            ),
        }
        return {
            "data_dir": str(self.settings.data_dir),
            "region": self.settings.region,
            "region_dir": str(self.settings.region_dir),
            "rainbow": rainbow,
            "db_version": self.database.ver,
            "databases": [version for version, _ in databases],
            "manifests": sorted(manifest_versions),
            "ub_versions": self.ub_durations.list_cached_versions(),
            "image_count": image_count,
            "recognizer_ready": self.settings.recognizer_path.is_file(),
        }

    def status_text(self) -> str:
        status = self.status()
        format_version = self.settings.format_version
        db_text = "未下载"
        if status["databases"]:
            db_text = "、".join(format_version(v) for v in status["databases"])
        current_db = status["db_version"] or (
            status["databases"][-1] if status["databases"] else "未下载"
        )
        if status["db_version"] is not None or status["databases"]:
            current_db = format_version(current_db)
        else:
            current_db = "未下载"
        manifest_text = (
            "、".join(format_version(v) for v in status["manifests"])
            if status["manifests"]
            else "无"
        )
        ub_text = (
            "、".join(str(v) for v in status["ub_versions"])
            if status["ub_versions"]
            else "无"
        )
        rainbow = status["rainbow"]
        rainbow_text = rainbow["path"] or "未配置"
        if not rainbow["exists"]:
            rainbow_text += "（文件不存在）"
        return (
            f"区服：{self.settings.region_config.label}"
            f"（{self.settings.region}）\n"
            f"数据目录：{status['region_dir']}\n"
            f"rainbow 映射：{rainbow_text}（{rainbow['label']}，{rainbow['source']}）\n"
            f"数据库版本：{current_db}\n"
            f"本地数据库：{db_text}\n"
            f"本地清单：{manifest_text}\n"
            f"UB 时长缓存：{ub_text}\n"
            f"图片缓存：{status['image_count']} 张\n"
            f"识别模板：{'已生成' if status['recognizer_ready'] else '未生成'}"
        )

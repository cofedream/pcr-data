"""游戏数据库的下载、还原与查询。

官方下发的 masterdata 数据库里表名/列名是哈希后的，需要用 rainbow.json
还原成可读表名（与 autopcr 的 ``dbmgr.unhash`` 等价）。本模块只依赖标准库
``sqlite3``，不引入 SQLAlchemy ORM。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Tuple

from loguru import logger

from .assets import AssetClient
from .errors import AssetError, DatabaseError
from .regions import REGION_CN, RegionError, get_region_config
from .settings import DataSettings

# rainbow 表项中指向真实表名的特殊键
TABLE_NAME_KEY = "--table_name"
# 哈希名形态：表名 = 'v1_' + sha256 十六进制，列名 = sha256 十六进制
HASHED_NAME = re.compile(r"(?:v1_)?[0-9a-f]{64}")

UNLOCK_UNIT_TABLE = "unlock_unit_condition"
UNLOCK_UNIT_COLUMN = "unit_id"
EQUIPMENT_TABLE = "equipment_data"
EQUIPMENT_COLUMN = "equipment_id"
EX_EQUIP_TABLE = "ex_equipment_data"
EX_EQUIP_COLUMN = "ex_equipment_id"
EX_EQUIP_CATEGORY_TABLE = "ex_equipment_category"
EX_EQUIP_SUB_STATUS_GROUP_TABLE = "ex_equipment_sub_status_group"

SQLITE_HEADER = b"SQLite format 3\x00"
DEFAULT_MIN_DB_SIZE = 1_000_000
DEFAULT_MAX_DB_SIZE = 512 * 1024 * 1024

# 接口依赖的表与关键列：verify_database 用来确认表名/列名已用 rainbow.json 还原。
REQUIRED_DATABASE_SCHEMA: Dict[str, Tuple[str, ...]] = {
    "unlock_unit_condition": ("unit_id",),
    "unit_data": ("unit_id", "unit_name", "atk_type", "search_area_width"),
    "unit_promotion": (
        "unit_id", "promotion_level",
        "equip_slot_1", "equip_slot_2", "equip_slot_3",
        "equip_slot_4", "equip_slot_5", "equip_slot_6",
    ),
    "labyrinth_quest_data": ("quest_id", "wave_group_id", "quest_type"),
    "labyrinth_wave_group_data": (
        "wave_group_id", "enemy_id_1", "enemy_id_2",
        "enemy_id_3", "enemy_id_4", "enemy_id_5",
    ),
    "labyrinth_enemy_parameter": ("enemy_id", "name"),
    "clan_battle_period": ("clan_battle_id", "start_time", "end_time"),
    "clan_battle_2_map_data": (
        "id", "clan_battle_id", "difficulty", "phase",
        "lap_num_from", "lap_num_to",
        "param_adjust_id", "param_adjust_interval",
        "boss_id_1", "boss_id_2", "boss_id_3", "boss_id_4", "boss_id_5",
        "wave_group_id_1", "wave_group_id_2", "wave_group_id_3",
        "wave_group_id_4", "wave_group_id_5",
    ),
    "clan_battle_2_boss_data": (
        "boss_id", "clan_battle_id", "difficulty", "order_num",
    ),
    "wave_group_data": (
        "wave_group_id", "enemy_id_1", "enemy_id_2",
        "enemy_id_3", "enemy_id_4", "enemy_id_5",
    ),
    "enemy_parameter": ("enemy_id", "unit_id", "name", "level"),
    "unit_enemy_data": ("unit_id", "unit_name"),
    "ex_equipment_data": (
        "ex_equipment_id", "name", "rarity", "clan_battle_equip_flag",
    ),
    "ex_equipment_sub_status_group": ("ex_equipment_id", "group_id"),
    "ex_equipment_enhance_data": (
        "rarity", "enhance_level", "rankup_level", "total_point",
    ),
    "experience_talent_level": (
        "talent_level", "total_point", "total_enhance_value",
    ),
    "talent_skill_node": (
        "node_id", "page_num",
        "enhance_level_id_1", "enhance_level_id_2", "enhance_level_id_3",
        "enhance_level_id_4", "enhance_level_id_5",
    ),
    "team_skill_node": (
        "node_id", "pre_node_id",
        "enhance_level_id_1", "enhance_level_id_2", "enhance_level_id_3",
        "enhance_level_id_4", "enhance_level_id_5",
    ),
    "unit_role_mastery_id": ("unit_role_id", "slot_id", "mastery_id"),
    "unit_role_mastery_enhance_data": (
        "mastery_id", "slot_level", "enhance_level",
    ),
}


@dataclass(frozen=True)
class DatabaseInfo:
    """本地已校验数据库的信息。"""

    version: int
    path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class DatabaseUpdateInfo:
    """本地版本与线上最新版本的比较结果（不下载数据库）。"""

    local_version: Optional[int]
    latest_version: int
    update_available: bool


@dataclass
class ExEquipmentInfo:
    """一条 Ex 装备记录（含类别名称与基础/满强化属性）。"""

    ex_equipment_id: int
    name: str
    rarity: int
    category: int
    category_name: str = ""
    category_base: str = ""
    category_outline: str = ""
    description: str = ""
    talent_id: int = 0
    restriction_id: int = 0
    is_force_protected: bool = False
    clan_battle_equip_flag: bool = False
    max_rank_flag: bool = False
    default_stats: Dict[str, int] = field(default_factory=dict)
    max_stats: Dict[str, int] = field(default_factory=dict)
    sub_status_group_id: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ex_equipment_id": self.ex_equipment_id,
            "name": self.name,
            "rarity": self.rarity,
            "category": self.category,
            "category_name": self.category_name,
            "category_base": self.category_base,
            "category_outline": self.category_outline,
            "description": self.description,
            "talent_id": self.talent_id,
            "restriction_id": self.restriction_id,
            "is_force_protected": self.is_force_protected,
            "clan_battle_equip_flag": self.clan_battle_equip_flag,
            "max_rank_flag": self.max_rank_flag,
            "default_stats": dict(self.default_stats),
            "max_stats": dict(self.max_stats),
            "sub_status_group_id": self.sub_status_group_id,
        }


def parse_database_version(path: str | os.PathLike[str]) -> Optional[int]:
    """从 ``{版本}.db`` 文件名解析版本号；不是该格式时返回 None。"""
    stem = Path(path).stem
    if not stem.isdigit():
        return None
    return int(stem)


def list_cached_databases(db_dir: str | os.PathLike[str]) -> List[Tuple[int, Path]]:
    """返回按版本升序排列的本地数据库 ``[(版本, 路径)]``。"""
    directory = Path(db_dir)
    if not directory.is_dir():
        return []
    result: List[Tuple[int, Path]] = []
    for path in directory.glob("*.db"):
        version = parse_database_version(path)
        if version is not None:
            result.append((version, path))
    result.sort(key=lambda item: item[0])
    return result


def latest_cached_version(db_dir: str | os.PathLike[str]) -> Optional[int]:
    cached = list_cached_databases(db_dir)
    return cached[-1][0] if cached else None


def database_path(
    db_dir: str | os.PathLike[str],
    version: int | str,
    *,
    region: str = REGION_CN,
) -> Path:
    """数据库文件路径；台服版本号会补足 8 位前导零。"""
    config = get_region_config(region)
    return Path(db_dir) / f"{config.format_version(version)}.db"


def _resolve_database_version(
    path: Path,
    version: Optional[int | str] = None,
    *,
    region: str = REGION_CN,
) -> int:
    """确定该区服的数据库版本号（显式参数优先，否则取文件名）。"""
    config = get_region_config(region)
    if version is not None:
        try:
            return config.validate_explicit_version(version)
        except RegionError as exc:
            raise DatabaseError(f"无效的数据库版本号：{version!r}") from exc
    try:
        return config.parse_filename_version(Path(path).stem)
    except RegionError as exc:
        raise DatabaseError(
            f"无法从文件名确定 {config.version_digits} 位数据库版本号："
            f"{Path(path).name}"
        ) from exc


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_database_file(
    path: str | os.PathLike[str],
    *,
    min_size: Optional[int] = None,
    max_size: Optional[int] = None,
) -> Tuple[Path, int]:
    """检查文件存在、大小范围与 SQLite 文件头，返回路径与大小。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise DatabaseError(f"数据库不存在：{file_path}")
    try:
        size_bytes = file_path.stat().st_size
    except OSError as exc:
        raise DatabaseError(f"读取数据库信息失败：{exc}") from exc
    if min_size is not None and size_bytes < min_size:
        raise DatabaseError(
            f"数据库文件过小：{size_bytes} 字节（至少 {min_size}）"
        )
    if max_size is not None and size_bytes > max_size:
        raise DatabaseError(
            f"数据库文件过大：{size_bytes} 字节（最多 {max_size}）"
        )
    try:
        with open(file_path, "rb") as fp:
            header = fp.read(len(SQLITE_HEADER))
    except OSError as exc:
        raise DatabaseError(f"读取数据库失败：{exc}") from exc
    if header != SQLITE_HEADER:
        raise DatabaseError(
            f"不是有效的 SQLite 数据库（文件头不正确）：{file_path}"
        )
    return file_path, size_bytes


def _sha256_or_error(path: Path) -> str:
    try:
        return _sha256_file(path)
    except OSError as exc:
        raise DatabaseError(f"计算数据库摘要失败：{exc}") from exc


def read_database_info(
    path: str | os.PathLike[str],
    *,
    version: Optional[int | str] = None,
    region: str = REGION_CN,
) -> DatabaseInfo:
    """轻量读取数据库版本、大小与 SHA-256（不做 full/quick_check）。"""
    file_path, size_bytes = _open_database_file(path)
    resolved_version = _resolve_database_version(
        file_path, version, region=region
    )
    return DatabaseInfo(
        version=resolved_version,
        path=file_path,
        size_bytes=size_bytes,
        sha256=_sha256_or_error(file_path),
    )


def verify_database(
    path: str | os.PathLike[str],
    *,
    min_size: int = DEFAULT_MIN_DB_SIZE,
    max_size: int = DEFAULT_MAX_DB_SIZE,
    version: Optional[int | str] = None,
    region: str = REGION_CN,
) -> DatabaseInfo:
    """校验本地 SQLite 数据库完整性、大小、版本号与必需的还原后表结构。

    ``region="tw"`` 时按台服 8 位资源版本号（如 ``00620001``）校验。
    """
    file_path, size_bytes = _open_database_file(
        path, min_size=min_size, max_size=max_size
    )
    resolved_version = _resolve_database_version(
        file_path, version, region=region
    )

    connection: Optional[sqlite3.Connection] = None
    try:
        uri = f"{file_path.resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        check_rows = connection.execute("PRAGMA quick_check").fetchall()
        if [tuple(row) for row in check_rows] != [("ok",)]:
            raise DatabaseError(f"数据库完整性检查失败：{check_rows}")
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        for table, columns in REQUIRED_DATABASE_SCHEMA.items():
            if table not in tables:
                raise DatabaseError(
                    f"数据库缺少表 {table}；"
                    "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
                )
            actual_columns = {
                str(row[1])
                for row in connection.execute(
                    f'PRAGMA table_info("{table}")'
                ).fetchall()
            }
            missing = [column for column in columns if column not in actual_columns]
            if missing:
                raise DatabaseError(
                    f"数据库表 {table} 缺少列 {', '.join(missing)}；"
                    "请确认数据库已用最新 rainbow.json 还原"
                )
    except sqlite3.Error as exc:
        raise DatabaseError(f"校验数据库失败：{exc}") from exc
    finally:
        if connection is not None:
            connection.close()

    return DatabaseInfo(
        version=resolved_version,
        path=file_path,
        size_bytes=size_bytes,
        sha256=_sha256_or_error(file_path),
    )


def _build_replacer(rainbow: dict) -> Tuple[Dict[str, str], Pattern]:
    # 表名与列名可以合并进同一个映射：哈希名全局唯一
    mapping: Dict[str, str] = {}
    for hashed_table, cols in rainbow.items():
        if not isinstance(cols, dict):
            continue
        intact_table = cols.get(TABLE_NAME_KEY)
        if intact_table:
            mapping[hashed_table] = intact_table
        for hashed_col, intact_col in cols.items():
            if hashed_col != TABLE_NAME_KEY:
                mapping[hashed_col] = intact_col
    mapping = {
        hashed: intact for hashed, intact in mapping.items() if hashed != intact
    }

    # 定长正则扫描 + 查表比上万个字面量拼成的 alternation 快两个数量级；
    # 形态不符时退回后者。
    if all(HASHED_NAME.fullmatch(hashed) for hashed in mapping):
        return mapping, HASHED_NAME
    pattern = "|".join(
        sorted((re.escape(hashed) for hashed in mapping), key=len, reverse=True)
    )
    return mapping, re.compile(pattern)


def unhash_database(
    db_path: str | os.PathLike[str], rainbow_path: str | os.PathLike[str]
) -> int:
    """把数据库 schema 里的哈希表名/列名还原成可读名称。

    只修改 ``sqlite_master`` 文本，不搬运数据行，索引/触发器/视图保持原样。
    返回被改名的表数量；已经还原过的库返回 0。
    """
    rainbow_file = Path(rainbow_path)
    if not rainbow_file.is_file():
        raise DatabaseError(f"找不到 rainbow.json：{rainbow_file}")
    try:
        rainbow = json.loads(rainbow_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DatabaseError(f"读取 rainbow.json 失败：{exc}") from exc
    if not isinstance(rainbow, dict):
        raise DatabaseError("rainbow.json 格式不正确，顶层应为对象")

    mapping, pattern = _build_replacer(rainbow)

    def restore(text):
        if not text:
            return text
        return pattern.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)

    logger.info("start unhashing database")
    connection = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        schema_version = connection.execute(
            "PRAGMA schema_version"
        ).fetchone()[0]
        rows = connection.execute(
            "SELECT rowid, type, name, tbl_name, sql FROM sqlite_master"
        ).fetchall()

        updates = []
        renamed_tables = 0
        unresolved_tables = 0
        for rowid, type_, name, tbl_name, sql in rows:
            restored = (restore(name), restore(tbl_name), restore(sql))
            if type_ == "table" and HASHED_NAME.fullmatch(restored[0]):
                unresolved_tables += 1
            if restored == (name, tbl_name, sql):
                continue
            updates.append((*restored, rowid))
            if type_ == "table" and restored[0] != name:
                renamed_tables += 1

        if unresolved_tables:
            logger.warning(
                f"{unresolved_tables} tables missing from rainbow table, left hashed"
            )
        if not updates:
            logger.info("database is already unhashed, nothing to do")
            return 0

        try:
            connection.execute("PRAGMA writable_schema=ON")
            connection.execute("BEGIN")
            connection.executemany(
                "UPDATE sqlite_master SET name=?, tbl_name=?, sql=? WHERE rowid=?",
                updates,
            )
            connection.execute("COMMIT")
            # 直改 sqlite_master 不会更新库头的 schema cookie，手动 +1 让后续连接重载 schema
            connection.execute(f"PRAGMA schema_version={schema_version + 1}")
            # RESET 让当前连接立刻重载，需要 SQLite >= 3.32；老版本不支持也无妨
            try:
                connection.execute("PRAGMA writable_schema=RESET")
            except sqlite3.Error:
                pass
        except sqlite3.Error:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            connection.execute("PRAGMA writable_schema=OFF")

        # sqlite_stat1 里记的还是旧哈希名，统计已失效，按真实名重建
        connection.execute("ANALYZE")
        logger.info(f"unhashing complete, {renamed_tables} tables restored")
        return renamed_tables
    finally:
        connection.close()


def read_ids(
    db_path: str | os.PathLike[str], table: str, column: str
) -> List[int]:
    """读取某张表某一整型 ID 列并去重排序。"""
    path = Path(db_path)
    if not path.is_file():
        raise DatabaseError(f"数据库不存在：{path}")
    connection = sqlite3.connect(str(path))
    try:
        rows = connection.execute(
            f'SELECT DISTINCT "{column}" FROM "{table}" '
            f'WHERE "{column}" IS NOT NULL ORDER BY "{column}"'
        ).fetchall()
    except sqlite3.Error as exc:
        raise DatabaseError(
            f"查询数据库失败（表 {table} 列 {column}）：{exc}；"
            "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
        ) from exc
    finally:
        connection.close()
    return [int(row[0]) for row in rows]


def read_unlock_unit_ids(db_path: str | os.PathLike[str]) -> List[int]:
    return read_ids(db_path, UNLOCK_UNIT_TABLE, UNLOCK_UNIT_COLUMN)


def read_equipment_ids(db_path: str | os.PathLike[str]) -> List[int]:
    """读取所有普通装备 ID（``equipment_data.equipment_id``）。"""
    return read_ids(db_path, EQUIPMENT_TABLE, EQUIPMENT_COLUMN)


def read_ex_equipment_ids(db_path: str | os.PathLike[str]) -> List[int]:
    return read_ids(db_path, EX_EQUIP_TABLE, EX_EQUIP_COLUMN)


def _row_to_ex_equipment(
    row: sqlite3.Row, *, sub_status_group_id: Optional[int] = None
) -> ExEquipmentInfo:
    keys = set(row.keys())
    default_stats: Dict[str, int] = {}
    max_stats: Dict[str, int] = {}
    for key in keys:
        value = row[key]
        if value is None:
            continue
        if key.startswith("default_"):
            default_stats[key[len("default_"):]] = int(value)
        elif key.startswith("max_") and key != "max_rank_flag":
            max_stats[key[len("max_"):]] = int(value)

    def get(key: str, fallback: Any = None) -> Any:
        return row[key] if key in keys else fallback

    return ExEquipmentInfo(
        ex_equipment_id=int(row["ex_equipment_id"]),
        name=str(get("name", "") or ""),
        rarity=int(get("rarity", 0) or 0),
        category=int(get("category", 0) or 0),
        category_name=str(get("category_name", "") or ""),
        category_base=str(get("category_base", "") or ""),
        category_outline=str(get("category_outline", "") or ""),
        description=str(get("description", "") or ""),
        talent_id=int(get("talent_id", 0) or 0),
        restriction_id=int(get("restriction_id", 0) or 0),
        is_force_protected=bool(get("is_force_protected", 0)),
        clan_battle_equip_flag=bool(get("clan_battle_equip_flag", 0)),
        max_rank_flag=bool(get("max_rank_flag", 0)),
        default_stats=default_stats,
        max_stats=max_stats,
        sub_status_group_id=sub_status_group_id,
    )


def read_ex_equipment(
    db_path: str | os.PathLike[str],
    *,
    equip_id: Optional[int] = None,
    rarity: Optional[int] = None,
    category: Optional[int] = None,
) -> List[ExEquipmentInfo]:
    """读取 Ex 装备完整信息，可按 ID / 稀有度 / 类别过滤。

    彩装（EX★5）对应 ``rarity=5``；类别名称来自 ``ex_equipment_category``。
    """
    path = Path(db_path)
    if not path.is_file():
        raise DatabaseError(f"数据库不存在：{path}")
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    try:
        has_category = (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (EX_EQUIP_CATEGORY_TABLE,),
            ).fetchone()
            is not None
        )
        if has_category:
            sql = (
                "SELECT e.*, c.category_name AS category_name, "
                "c.category_base AS category_base, c.outline AS category_outline "
                "FROM ex_equipment_data e "
                "LEFT JOIN ex_equipment_category c ON e.category = c.category "
                "WHERE 1=1"
            )
        else:
            sql = "SELECT e.* FROM ex_equipment_data e WHERE 1=1"
        params: List[Any] = []
        if equip_id is not None:
            sql += " AND e.ex_equipment_id = ?"
            params.append(int(equip_id))
        if rarity is not None:
            sql += " AND e.rarity = ?"
            params.append(int(rarity))
        if category is not None:
            sql += " AND e.category = ?"
            params.append(int(category))
        sql += " ORDER BY e.ex_equipment_id"
        rows = connection.execute(sql, params).fetchall()
        sub_status_groups: Dict[int, Optional[int]] = {}
        duplicate_sub_status_groups = set()
        for row in connection.execute(
            "SELECT ex_equipment_id, group_id "
            "FROM ex_equipment_sub_status_group"
        ).fetchall():
            equipment_id = int(row[0])
            if equipment_id in sub_status_groups:
                duplicate_sub_status_groups.add(equipment_id)
            sub_status_groups[equipment_id] = (
                int(row[1]) if row[1] is not None else None
            )
    except DatabaseError:
        raise
    except sqlite3.Error as exc:
        raise DatabaseError(
            f"查询 Ex 装备信息失败：{exc}；"
            "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
        ) from exc
    finally:
        connection.close()
    result: List[ExEquipmentInfo] = []
    for row in rows:
        equipment_id = int(row["ex_equipment_id"])
        if equipment_id in duplicate_sub_status_groups:
            raise DatabaseError(
                "ex_equipment_sub_status_group 中 "
                f"ex_equipment_id={equipment_id} 存在多条记录"
            )
        result.append(
            _row_to_ex_equipment(
                row,
                sub_status_group_id=sub_status_groups.get(equipment_id),
            )
        )
    return result


class DatabaseManager:
    """管理本地数据库版本：优先使用本地最新版本，缺失时从官方资源下载。"""

    def __init__(self, settings: DataSettings, assets: AssetClient):
        self.settings = settings
        self.assets = assets
        self.ver: Optional[int] = None
        self.path: Optional[Path] = None

    async def ensure(
        self,
        version: Optional[int] = None,
        *,
        force_update: bool = False,
        load_manifest: bool = True,
        verify: bool = True,
    ) -> Path:
        """确保对应版本的数据库存在并可用，返回数据库路径。

        - ``force_update=True``：先查询线上最新 manifest 版本，存在新版本就下载；
        - ``version=None`` 且本地已有数据库：沿用本地最新版本（与 autopcr 的
          ``db_start`` 行为一致，不额外发请求）；
        - 本地没有数据库：查询线上最新版本并下载；
        - ``load_manifest=False``：只准备数据库，不立刻加载资源清单（调用方
          可以等到真正需要图片资源时再懒加载，离线也能先启动）；
        - ``verify=True``：复用或落盘前都用 :func:`verify_database` 校验，
          本地文件损坏时会保留原文件并重新下载，临时文件校验通过后才原子
          替换；下载失败不会破坏已有缓存。
        """
        if force_update:
            version = await self.assets.latest_manifest_version()
        if version is None:
            version = latest_cached_version(self.settings.db_dir)
        if version is None:
            version = await self.assets.latest_manifest_version()

        version = self.settings.coerce_version(version)
        path = database_path(
            self.settings.db_dir, version, region=self.settings.region
        )
        needs_download = not path.is_file()
        if path.is_file() and verify:
            try:
                verify_database(
                    path, version=version, region=self.settings.region
                )
            except DatabaseError as exc:
                logger.warning(
                    f"cached database version {version} is invalid, "
                    f"will redownload: {exc}"
                )
                needs_download = True
        if needs_download:
            await self._download(version, path, verify=verify)

        self.ver = version
        self.path = path
        self.assets.set_version(version)
        if load_manifest:
            await self.assets.ensure_loaded(version)
        return path

    async def _download(
        self, version: int, path: Path, *, verify: bool = True
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.assets.set_version(version)
        await self.assets.ensure_loaded(version)
        data = await self.assets.extract_database()

        # 先写临时文件再还原表名/校验，成功后原子改名；临时后缀不能是 .db，
        # 避免被 list_cached_databases 当成可用版本。
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp_path, "wb") as fp:
                fp.write(data)
                fp.flush()
                os.fsync(fp.fileno())
            unhash_database(tmp_path, self.settings.rainbow_path)
            if verify:
                verify_database(
                    tmp_path, version=version, region=self.settings.region
                )
            os.replace(tmp_path, path)
            logger.info(f"database version {version} updated -> {path}")
        except Exception as exc:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            if isinstance(exc, (DatabaseError, AssetError)):
                raise
            raise DatabaseError(f"写入数据库失败：{exc}") from exc
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

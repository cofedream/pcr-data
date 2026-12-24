"""黎明界迷宫（``labyrinth_*``）相关查询。

提供三类查询，数据全部来自已还原表名的官方 masterdata：

- 已开放难度：``labyrinth_difficulty_data``（当前数据版本的全部可用难度）；
- 已开放公会：``labyrinth_enter_guild``（当前数据版本可选的全部起始公会），
  并附带开局遗物（``add_relic_id`` + 入场奖励 ``reward_type=26``）与入场奖励；
- 指定公会的可选角色：公会所属角色来自 ``guild`` 表的 ``member1..member30``
  成员列，与全局可招募 NPC 池 ``labyrinth_npc_unit_data`` 求交，按
  ``start_time`` 过滤，并默认剔除开局遗物自动赠送、不可再选择的角色
  （例如拉比林斯的「拉比林斯权能」会赠送菈比莉斯塔）。

注意：masterdata 不包含账号级的开放进度（例如某账号已解锁到难度几），
这里的「已开放」指该数据版本内已定义、可用的全量内容。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

from ._query import open_database as _open, query_error
from .errors import DatabaseError

DIFFICULTY_TABLE = "labyrinth_difficulty_data"
ENTER_GUILD_TABLE = "labyrinth_enter_guild"
ENTER_REWARD_TABLE = "labyrinth_enter_reward"
NPC_UNIT_TABLE = "labyrinth_npc_unit_data"
RELIC_TABLE = "labyrinth_relic"
RELIC_EFFECT_TABLE = "labyrinth_relic_effect"
RELIC_EFFECT_GROUP_TABLE = "labyrinth_relic_effect_group"
SUMMON_UNIT_TABLE = "labyrinth_summon_unit"
GUILD_TABLE = "guild"
UNIT_TABLE = "unit_data"
ITEM_TABLE = "item_data"

# 入场奖励类型
REWARD_TYPE_GUILD_MARK = 25
REWARD_TYPE_RELIC = 26

# 遗物效果类型：开局赠送指定角色
EFFECT_TYPE_ADD_UNIT = 2

# labyrinth_summon_unit 未被 rainbow.json 还原的筛选列：
# 公会选择印记取值为 guild.guild_id，单角色印记为特殊编号。
SUMMON_GUILD_COLUMN = (
    "a86311fc7e8d4d7d4a5349f642cad09fb98bd6dd55917e4778486fbe4ed2afc5"
)
SUMMON_SPECIAL_COLUMN = (
    "3ee6c7b4d59fbc46172ac7efc00519ac745b38975d006ab4178e8f04ed4276bf"
)

START_TIME_FORMAT = "%Y/%m/%d %H:%M:%S"
_GRANT_NAME_PATTERN = re.compile(r"能够让(.+?)成为同伴")


@dataclass
class LabyrinthDifficulty:
    """一档黎明界迷宫难度。"""

    difficulty: int
    map_group_id: int = 0
    score_rate: int = 0
    battle_decrease_time: int = 0
    skip_reward_coin: int = 0
    skip_reward_shard: int = 0
    skip_reward_token: int = 0
    skip_reward_treasure_box: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "difficulty": self.difficulty,
            "map_group_id": self.map_group_id,
            "score_rate": self.score_rate,
            "battle_decrease_time": self.battle_decrease_time,
            "skip_reward_coin": self.skip_reward_coin,
            "skip_reward_shard": self.skip_reward_shard,
            "skip_reward_token": self.skip_reward_token,
            "skip_reward_treasure_box": self.skip_reward_treasure_box,
        }


@dataclass
class LabyrinthRelic:
    """黎明界迷宫遗物。"""

    relic_id: int
    name: str
    rarity: int = 0
    description: str = ""
    effect_description: str = ""
    relic_mark_id: int = 0
    relic_mark_count: int = 0
    effect_group_id: int = 0
    price: int = 0
    first_acquisition_jewel: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "relic_id": self.relic_id,
            "name": self.name,
            "rarity": self.rarity,
            "description": self.description,
            "effect_description": self.effect_description,
            "relic_mark_id": self.relic_mark_id,
            "relic_mark_count": self.relic_mark_count,
            "effect_group_id": self.effect_group_id,
            "price": self.price,
            "first_acquisition_jewel": self.first_acquisition_jewel,
        }


@dataclass
class LabyrinthEnterReward:
    """选择公会时的入场奖励（选择印记 / 遗物 / 货币）。"""

    reward_type: int
    reward_id: int
    reward_num: int
    reward_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "reward_type": self.reward_type,
            "reward_id": self.reward_id,
            "reward_num": self.reward_num,
            "reward_name": self.reward_name,
        }


@dataclass
class LabyrinthGuild:
    """一个可选起始公会。"""

    guild_id: int
    guild_name: str
    guild_master_id: int
    guild_master_name: str = ""
    add_relic_id: int = 0
    reward_group_id: int = 0
    unit_count: int = 0
    add_relic: Optional[LabyrinthRelic] = None
    enter_relic: Optional[LabyrinthRelic] = None
    start_relics: List[LabyrinthRelic] = field(default_factory=list)
    enter_rewards: List[LabyrinthEnterReward] = field(default_factory=list)
    granted_unit_ids: List[int] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "guild_id": self.guild_id,
            "guild_name": self.guild_name,
            "guild_master_id": self.guild_master_id,
            "guild_master_name": self.guild_master_name,
            "add_relic_id": self.add_relic_id,
            "reward_group_id": self.reward_group_id,
            "unit_count": self.unit_count,
            "add_relic": self.add_relic.to_dict() if self.add_relic else None,
            "enter_relic": self.enter_relic.to_dict() if self.enter_relic else None,
            "start_relics": [relic.to_dict() for relic in self.start_relics],
            "enter_rewards": [reward.to_dict() for reward in self.enter_rewards],
            "granted_unit_ids": list(self.granted_unit_ids),
        }


@dataclass
class LabyrinthUnit:
    """指定公会的一个可选角色。"""

    unit_id: int
    unit_name: str
    guild_id: int
    enhance_id: int = 0
    start_time: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "unit_name": self.unit_name,
            "guild_id": self.guild_id,
            "enhance_id": self.enhance_id,
            "start_time": self.start_time,
        }


@dataclass(frozen=True)
class LabyrinthExQuestEnemy:
    """黎明界 EX 关卡中出现的敌人（一行对应一个 (quest_id, enemy_id)）。"""

    quest_id: int
    region: int
    wave_group_id: int
    enemy_id: int
    enemy_name: str
    single_enemy: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "quest_id": self.quest_id,
            "region": self.region,
            "wave_group_id": self.wave_group_id,
            "enemy_id": self.enemy_id,
            "enemy_name": self.enemy_name,
            "single_enemy": self.single_enemy,
        }


@dataclass(frozen=True)
class LabyrinthBoss:
    """黎明界一个区域轮转位次上的常驻 BOSS。"""

    unit_id: int
    name: str
    area: int
    ordinal: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "name": self.name,
            "area": self.area,
            "ordinal": self.ordinal,
        }


def _clean_guild_name(name: str) -> str:
    """去掉表里用于换行的字面 ``\\n`` 和真实换行。"""
    return (name or "").replace("\\n", "").replace("\n", "")


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def _columns(connection: sqlite3.Connection, table: str) -> List[str]:
    return [
        row[1]
        for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    ]


def _get(row: sqlite3.Row, key: str, default: Any = 0) -> Any:
    keys = set(row.keys())
    if key not in keys:
        return default
    value = row[key]
    return default if value is None else value


def _parse_start_time(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), START_TIME_FORMAT)
    except ValueError:
        return None


# ------------------------------------------------------------ EX 关卡敌人


def read_labyrinth_ex_quest_enemies(
    db_path: str | Path,
    *,
    regions: Optional[Sequence[int]] = None,
) -> List[LabyrinthExQuestEnemy]:
    """读取黎明界 EX 挑战关卡（``quest_type=2``）的敌人列表。

    一行对应一个 ``(quest_id, enemy_id)`` 命中；默认返回全部区域，传
    ``regions`` 时只保留指定区域。调用方需自行完成名称 NFKC/trim
    归一化、按 ``(region, 敌人名)`` 归组，以及剔除同名多敌波次的规则。
    任一源表缺失或为空时抛 :class:`DatabaseError`。
    """
    allowed_regions = (
        None if regions is None else {int(region) for region in regions}
    )
    connection = _open(db_path)
    try:
        for table in (
            "labyrinth_quest_data",
            "labyrinth_wave_group_data",
            "labyrinth_enemy_parameter",
        ):
            has_rows = connection.execute(
                f'SELECT 1 FROM "{table}" LIMIT 1'
            ).fetchone()
            if has_rows is None:
                raise DatabaseError(f"黎明界 EX 源表 {table} 为空，数据库可能不完整")
        rows = connection.execute(
            """
            SELECT q.quest_id AS quest_id,
                   q.wave_group_id AS wave_group_id,
                   w.enemy_id_1 AS enemy_id_1,
                   w.enemy_id_2 AS enemy_id_2,
                   w.enemy_id_3 AS enemy_id_3,
                   w.enemy_id_4 AS enemy_id_4,
                   w.enemy_id_5 AS enemy_id_5,
                   e.enemy_id AS enemy_id,
                   e.name AS enemy_name
            FROM labyrinth_quest_data q
            JOIN labyrinth_wave_group_data w
              ON w.wave_group_id = q.wave_group_id
            JOIN labyrinth_enemy_parameter e
              ON e.enemy_id IN (
                  w.enemy_id_1, w.enemy_id_2, w.enemy_id_3,
                  w.enemy_id_4, w.enemy_id_5
              )
             AND e.enemy_id > 0
            WHERE q.quest_type = 2
            ORDER BY q.quest_id, e.enemy_id
            """
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询黎明界 EX 关卡敌人失败", exc) from exc
    finally:
        connection.close()

    result: List[LabyrinthExQuestEnemy] = []
    seen: Set[tuple] = set()
    for row in rows:
        quest_id = int(row["quest_id"])
        region = quest_id // 100000 - 7700
        if allowed_regions is not None and region not in allowed_regions:
            continue
        enemy_id = int(row["enemy_id"])
        key = (quest_id, enemy_id)
        if key in seen:
            continue
        seen.add(key)
        enemy_ids = [int(_get(row, f"enemy_id_{index}", 0)) for index in range(1, 6)]
        single_enemy = (
            enemy_ids[0] > 0 and all(value == 0 for value in enemy_ids[1:])
        )
        result.append(
            LabyrinthExQuestEnemy(
                quest_id=quest_id,
                region=region,
                wave_group_id=int(_get(row, "wave_group_id", 0)),
                enemy_id=enemy_id,
                enemy_name=str(row["enemy_name"] or ""),
                single_enemy=single_enemy,
            )
        )
    return result


# ------------------------------------------------------------ 区域 BOSS


def read_labyrinth_bosses(
    db_path: str | Path,
    *,
    areas: Optional[Sequence[int]] = None,
) -> List[LabyrinthBoss]:
    """读取黎明界区域 BOSS 目录。

    BOSS 关卡取自 ``labyrinth_quest_data`` 的 ``quest_type=3``。每个关卡
    通过 ``wave_group_id`` 关联波次，波次中 ``enemy_id == wave_group_id``
    的敌人是该轮次的 BOSS；名称与 ``unit_id`` 取自
    ``labyrinth_enemy_parameter``。同一 BOSS 的后续轮次合并为一条，
    ``ordinal`` 是该区域首次出现顺序中的位次（从 1 开始，当前为 1..5）。
    传 ``areas`` 时只保留指定区域。

    三个源表缺失或为空时抛 :class:`DatabaseError`；表有数据但不存在
    ``quest_type=3`` 的 BOSS 关卡时返回空列表。无法解析区域/轮转序号，
    或同一区域的轮转序列前后不一致时也抛 :class:`DatabaseError`。
    """
    allowed_areas = None if areas is None else {int(area) for area in areas}
    connection = _open(db_path)
    try:
        for table in (
            "labyrinth_quest_data",
            "labyrinth_wave_group_data",
            "labyrinth_enemy_parameter",
        ):
            if connection.execute(
                f'SELECT 1 FROM "{table}" LIMIT 1'
            ).fetchone() is None:
                raise DatabaseError(f"黎明界 BOSS 源表 {table} 为空，数据库可能不完整")
        rows = connection.execute(
            """
            SELECT DISTINCT q.wave_group_id AS wave_group_id,
                   e.unit_id AS unit_id,
                   e.name AS name
            FROM labyrinth_quest_data q
            JOIN labyrinth_wave_group_data w
              ON w.wave_group_id = q.wave_group_id
            JOIN labyrinth_enemy_parameter e
              ON e.enemy_id = w.wave_group_id
            WHERE q.quest_type = 3
            ORDER BY q.wave_group_id, e.unit_id
            """
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询黎明界区域 BOSS 失败", exc) from exc
    finally:
        connection.close()

    appearances: Dict[int, tuple] = {}
    for row in rows:
        wave_group_id = int(row["wave_group_id"])
        unit_id = int(row["unit_id"] or 0)
        name = str(row["name"] or "")
        if unit_id <= 0 or not name.strip():
            raise DatabaseError(
                f"黎明界 BOSS 波次 {wave_group_id} 缺少有效的 unit_id 或名称"
            )
        value = (unit_id, name)
        previous = appearances.get(wave_group_id)
        if previous is not None and previous != value:
            raise DatabaseError(
                f"黎明界 BOSS 波次 {wave_group_id} 对应多个敌人：{previous} / {value}"
            )
        appearances[wave_group_id] = value

    grouped: Dict[int, List[tuple]] = {}
    for wave_group_id, (unit_id, name) in sorted(appearances.items()):
        area = wave_group_id // 100000 - 7700
        ordinal = (wave_group_id // 100) % 100
        if area < 1 or ordinal < 1:
            raise DatabaseError(
                f"无法解析黎明界 BOSS 波次 {wave_group_id} 的区域或轮转序号"
            )
        grouped.setdefault(area, []).append((ordinal, unit_id, name))

    result: List[LabyrinthBoss] = []
    for area in sorted(grouped):
        entries = sorted(grouped[area])
        if [entry[0] for entry in entries] != list(range(1, len(entries) + 1)):
            raise DatabaseError(f"黎明界区域 {area} 的 BOSS 轮转序号不连续")

        canonical: List[tuple] = []
        seen: Dict[int, int] = {}
        for ordinal, unit_id, name in entries:
            if unit_id not in seen:
                seen[unit_id] = len(canonical)
                canonical.append((unit_id, name))
            elif canonical[seen[unit_id]][1] != name:
                raise DatabaseError(
                    f"黎明界 BOSS {unit_id} 在区域 {area} 的轮转中名称不一致"
                )

        period = len(canonical)
        for ordinal, unit_id, name in entries:
            if (unit_id, name) != canonical[(ordinal - 1) % period]:
                raise DatabaseError(
                    f"黎明界区域 {area} 的 BOSS 轮转序列在第 {ordinal} 位不一致"
                )

        if allowed_areas is not None and area not in allowed_areas:
            continue
        for ordinal, (unit_id, name) in enumerate(canonical, 1):
            result.append(
                LabyrinthBoss(
                    unit_id=unit_id,
                    name=name,
                    area=area,
                    ordinal=ordinal,
                )
            )
    return result


# ------------------------------------------------------------ 难度


def read_labyrinth_difficulties(db_path: str | Path) -> List[LabyrinthDifficulty]:
    """返回数据版本内定义的全部迷宫难度（按 difficulty 升序）。"""
    connection = _open(db_path)
    try:
        rows = connection.execute(
            f'SELECT * FROM "{DIFFICULTY_TABLE}" ORDER BY "difficulty"'
        ).fetchall()
    except sqlite3.Error as exc:
        raise DatabaseError(
            f"查询黎明界难度失败：{exc}；"
            "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
        ) from exc
    finally:
        connection.close()
    return [
        LabyrinthDifficulty(
            difficulty=int(_get(row, "difficulty")),
            map_group_id=int(_get(row, "map_group_id")),
            score_rate=int(_get(row, "score_rate")),
            battle_decrease_time=int(_get(row, "battle_decrease_time")),
            skip_reward_coin=int(_get(row, "skip_reward_coin")),
            skip_reward_shard=int(_get(row, "skip_reward_shard")),
            skip_reward_token=int(_get(row, "skip_reward_token")),
            skip_reward_treasure_box=int(_get(row, "skip_reward_treasure_box")),
        )
        for row in rows
    ]


# ------------------------------------------------------------ 遗物与入场奖励


def _row_to_relic(row: sqlite3.Row) -> LabyrinthRelic:
    return LabyrinthRelic(
        relic_id=int(_get(row, "relic_id")),
        name=str(_get(row, "name", "")),
        rarity=int(_get(row, "rarity")),
        description=str(_get(row, "description", "")),
        effect_description=str(_get(row, "effect_description", "")),
        relic_mark_id=int(_get(row, "relic_mark_id")),
        relic_mark_count=int(_get(row, "relic_mark_count")),
        effect_group_id=int(_get(row, "effect_group_id")),
        price=int(_get(row, "price")),
        first_acquisition_jewel=int(_get(row, "first_acquisition_jewel")),
    )


def _read_relic_map(connection: sqlite3.Connection) -> Dict[int, LabyrinthRelic]:
    if not _has_table(connection, RELIC_TABLE):
        return {}
    try:
        rows = connection.execute(f'SELECT * FROM "{RELIC_TABLE}"').fetchall()
    except sqlite3.Error:
        return {}
    return {int(row["relic_id"]): _row_to_relic(row) for row in rows}


def _read_summon_rows(connection: sqlite3.Connection) -> List[sqlite3.Row]:
    if not _has_table(connection, SUMMON_UNIT_TABLE):
        return []
    columns = _columns(connection, SUMMON_UNIT_TABLE)
    wanted = [
        column
        for column in ("item_id", "name", "description", SUMMON_SPECIAL_COLUMN)
        if column in columns
    ]
    if not wanted:
        return []
    select = ", ".join(f'"{column}"' for column in wanted)
    try:
        return connection.execute(
            f'SELECT {select} FROM "{SUMMON_UNIT_TABLE}"'
        ).fetchall()
    except sqlite3.Error:
        return []


def _read_item_names(connection: sqlite3.Connection) -> Dict[int, str]:
    if not _has_table(connection, ITEM_TABLE):
        return {}
    columns = _columns(connection, ITEM_TABLE)
    if "item_id" not in columns or "item_name" not in columns:
        return {}
    try:
        rows = connection.execute(
            f'SELECT "item_id", "item_name" FROM "{ITEM_TABLE}"'
        ).fetchall()
    except sqlite3.Error:
        return {}
    return {int(row["item_id"]): str(row["item_name"] or "") for row in rows}


def _read_enter_rewards(
    connection: sqlite3.Connection,
    reward_group_id: int,
    relics: Dict[int, LabyrinthRelic],
    summon_names: Dict[int, str],
    item_names: Dict[int, str],
) -> List[LabyrinthEnterReward]:
    if not _has_table(connection, ENTER_REWARD_TABLE):
        return []
    try:
        rows = connection.execute(
            f'SELECT * FROM "{ENTER_REWARD_TABLE}" '
            f'WHERE "reward_group_id" = ? ORDER BY "id"',
            (int(reward_group_id),),
        ).fetchall()
    except sqlite3.Error:
        return []
    rewards: List[LabyrinthEnterReward] = []
    for row in rows:
        reward_type = int(_get(row, "reward_type"))
        reward_id = int(_get(row, "reward_id"))
        reward_num = int(_get(row, "reward_num"))
        if reward_type == REWARD_TYPE_RELIC:
            relic = relics.get(reward_id)
            name = relic.name if relic is not None else ""
        elif reward_type == REWARD_TYPE_GUILD_MARK:
            name = summon_names.get(reward_id, "")
        else:
            name = item_names.get(reward_id, "")
        rewards.append(
            LabyrinthEnterReward(
                reward_type=reward_type,
                reward_id=reward_id,
                reward_num=reward_num,
                reward_name=name,
            )
        )
    return rewards


def _granted_unit_ids(
    connection: sqlite3.Connection,
    start_relics: Sequence[LabyrinthRelic],
    roster: Sequence[LabyrinthUnit],
) -> List[int]:
    """找出开局遗物会自动赠送、因此不可再选择的角色。

    读取遗物效果里 ``effect_type=2`` 的条目，其 ``effect_value_1`` 对应
    ``labyrinth_summon_unit`` 的特殊编号（如 40005 → 31040005 菈比莉斯塔印记），
    从印记描述/名称解析角色名，再在公会可选角色里匹配同名角色。
    """
    if not start_relics or not roster:
        return []
    if not (
        _has_table(connection, RELIC_EFFECT_GROUP_TABLE)
        and _has_table(connection, RELIC_EFFECT_TABLE)
    ):
        return []
    summon_rows = _read_summon_rows(connection)
    granted: List[int] = []
    for relic in start_relics:
        try:
            group_rows = connection.execute(
                f'SELECT * FROM "{RELIC_EFFECT_GROUP_TABLE}" '
                f'WHERE "effect_group_id" = ?',
                (int(relic.effect_group_id),),
            ).fetchall()
        except sqlite3.Error:
            continue
        effect_ids: List[int] = []
        for group in group_rows:
            for key in (
                "effect_id_1", "effect_id_2", "effect_id_3",
                "effect_id_4", "effect_id_5",
            ):
                value = _get(group, key, 0)
                if value:
                    effect_ids.append(int(value))
        if not effect_ids:
            continue
        placeholders = ",".join("?" for _ in effect_ids)
        try:
            effects = connection.execute(
                f'SELECT * FROM "{RELIC_EFFECT_TABLE}" '
                f'WHERE "effect_id" IN ({placeholders}) '
                f'AND "effect_type" = ?',
                (*effect_ids, EFFECT_TYPE_ADD_UNIT),
            ).fetchall()
        except sqlite3.Error:
            continue
        for effect in effects:
            special_id = int(_get(effect, "effect_value_1", 0))
            if not special_id:
                continue
            target_name = ""
            for summon in summon_rows:
                if SUMMON_SPECIAL_COLUMN not in summon.keys():
                    continue
                raw_special = summon[SUMMON_SPECIAL_COLUMN]
                if raw_special is None or int(raw_special) != special_id:
                    continue
                description = str(
                    summon["description"] if "description" in summon.keys() else ""
                )
                match = _GRANT_NAME_PATTERN.search(description)
                if match:
                    target_name = match.group(1).strip()
                else:
                    target_name = str(summon["name"]).removesuffix("印记")
                break
            if not target_name:
                continue
            for unit in roster:
                if unit.unit_name == target_name and unit.unit_id not in granted:
                    granted.append(unit.unit_id)
    return granted


# ------------------------------------------------------------ 公会与角色


def _guild_member_numbers(
    connection: sqlite3.Connection, guild_master: int
) -> Set[int]:
    """读取 ``guild`` 表某公会的成员角色编号集合（member1..member30）。"""
    if not _has_table(connection, GUILD_TABLE):
        return set()
    member_columns = [
        name for name in _columns(connection, GUILD_TABLE)
        if name.startswith("member")
    ]
    if not member_columns:
        return set()
    select_columns = ", ".join(f'"{name}"' for name in member_columns)
    row = connection.execute(
        f'SELECT {select_columns} FROM "{GUILD_TABLE}" WHERE "guild_master" = ?',
        (int(guild_master),),
    ).fetchone()
    if row is None:
        return set()
    return {int(row[name]) for name in member_columns if row[name]}


def _read_npc_units(connection: sqlite3.Connection) -> List[sqlite3.Row]:
    try:
        return connection.execute(
            f'SELECT n."unit_id" AS unit_id, n."enhance_id" AS enhance_id, '
            f'n."start_time" AS start_time, u."unit_name" AS unit_name '
            f'FROM "{NPC_UNIT_TABLE}" n '
            f'LEFT JOIN "{UNIT_TABLE}" u ON u."unit_id" = n."unit_id" '
            f'ORDER BY n."unit_id"'
        ).fetchall()
    except sqlite3.Error as exc:
        raise DatabaseError(
            f"查询黎明界 NPC 角色失败：{exc}；"
            "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
        ) from exc


def _filter_roster(
    rows: Sequence[sqlite3.Row],
    member_numbers: Set[int],
    guild_id: int,
    as_of: Optional[datetime],
) -> List[LabyrinthUnit]:
    result: List[LabyrinthUnit] = []
    for row in rows:
        unit_id = int(row["unit_id"])
        if unit_id // 100 not in member_numbers:
            continue
        start_time = str(row["start_time"] or "")
        if as_of is not None:
            parsed = _parse_start_time(start_time)
            if parsed is not None and parsed > as_of:
                continue
        result.append(
            LabyrinthUnit(
                unit_id=unit_id,
                unit_name=str(row["unit_name"] or ""),
                guild_id=int(guild_id),
                enhance_id=int(row["enhance_id"] or 0),
                start_time=start_time,
            )
        )
    return result


def _require_enter_guilds(connection: sqlite3.Connection) -> List[sqlite3.Row]:
    try:
        return connection.execute(
            f'SELECT * FROM "{ENTER_GUILD_TABLE}" ORDER BY "guild_id"'
        ).fetchall()
    except sqlite3.Error as exc:
        raise DatabaseError(
            f"查询黎明界可选公会失败：{exc}；"
            "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
        ) from exc


def _find_enter_guild(
    connection: sqlite3.Connection, guild_id: int
) -> Optional[sqlite3.Row]:
    for row in _require_enter_guilds(connection):
        if int(row["guild_id"]) == int(guild_id):
            return row
    return None


def _guild_context(
    connection: sqlite3.Connection, enter_guild: sqlite3.Row
) -> Dict[str, Any]:
    """读取单公会的成员编号、NPC 池、开局遗物与入场奖励。"""
    relics = _read_relic_map(connection)
    summon_rows = _read_summon_rows(connection)
    summon_names = {
        int(row["item_id"]): str(row["name"] or "")
        for row in summon_rows
        if "item_id" in row.keys()
    }
    item_names = _read_item_names(connection)
    add_relic_id = int(_get(enter_guild, "add_relic_id"))
    reward_group_id = int(_get(enter_guild, "reward_group_id"))
    add_relic = relics.get(add_relic_id)
    enter_rewards = _read_enter_rewards(
        connection, reward_group_id, relics, summon_names, item_names
    )
    enter_relic: Optional[LabyrinthRelic] = None
    for reward in enter_rewards:
        if reward.reward_type == REWARD_TYPE_RELIC:
            enter_relic = relics.get(reward.reward_id)
            if enter_relic is not None:
                break
    start_relics: List[LabyrinthRelic] = []
    seen_relics: Set[int] = set()
    for relic in (add_relic, enter_relic):
        if relic is not None and relic.relic_id not in seen_relics:
            seen_relics.add(relic.relic_id)
            start_relics.append(relic)
    master_id = int(_get(enter_guild, "guild_master_id"))
    members = _guild_member_numbers(connection, master_id // 100)
    npc_rows = _read_npc_units(connection)
    return {
        "add_relic": add_relic,
        "enter_relic": enter_relic,
        "start_relics": start_relics,
        "enter_rewards": enter_rewards,
        "members": members,
        "npc_rows": npc_rows,
        "guild_id": int(enter_guild["guild_id"]),
    }


def read_labyrinth_guilds(db_path: str | Path) -> List[LabyrinthGuild]:
    """返回数据版本内可选的全部起始公会（按 ``guild_id`` 升序）。

    每个公会附带开局遗物 ``start_relics``（``add_relic`` 与入场奖励里的
    ``enter_relic``）、入场奖励列表 ``enter_rewards`` 与开局赠送角色
    ``granted_unit_ids``；``unit_count`` 为剔除赠送角色后的可选角色数。
    """
    connection = _open(db_path)
    try:
        enter_guilds = _require_enter_guilds(connection)
        master_names: Dict[int, str] = {}
        if _has_table(connection, UNIT_TABLE):
            for row in connection.execute(
                f'SELECT "unit_id", "unit_name" FROM "{UNIT_TABLE}"'
            ).fetchall():
                master_names[int(row["unit_id"])] = str(row["unit_name"] or "")
        guilds: List[LabyrinthGuild] = []
        for row in enter_guilds:
            context = _guild_context(connection, row)
            roster = _filter_roster(
                context["npc_rows"],
                context["members"],
                context["guild_id"],
                None,
            )
            granted = _granted_unit_ids(
                connection, context["start_relics"], roster
            )
            selectable = [unit for unit in roster if unit.unit_id not in granted]
            master_id = int(_get(row, "guild_master_id"))
            guilds.append(
                LabyrinthGuild(
                    guild_id=context["guild_id"],
                    guild_name=_clean_guild_name(str(_get(row, "guild_name", ""))),
                    guild_master_id=master_id,
                    guild_master_name=master_names.get(master_id, ""),
                    add_relic_id=int(_get(row, "add_relic_id")),
                    reward_group_id=int(_get(row, "reward_group_id")),
                    unit_count=len(selectable),
                    add_relic=context["add_relic"],
                    enter_relic=context["enter_relic"],
                    start_relics=context["start_relics"],
                    enter_rewards=context["enter_rewards"],
                    granted_unit_ids=granted,
                )
            )
        return guilds
    finally:
        connection.close()


def read_labyrinth_guild_units(
    db_path: str | Path,
    guild_id: int,
    *,
    as_of: Optional[datetime] = None,
    exclude_granted: bool = True,
) -> List[LabyrinthUnit]:
    """查询指定公会的可选角色。

    ``as_of`` 为空时按当前时间过滤 ``labyrinth_npc_unit_data.start_time``；
    传入指定时间点可做历史/未来回放。``exclude_granted=True``（默认）会剔除
    开局遗物自动赠送、不可再选择的角色（传 ``False`` 可取原始公会成员）。
    未知公会抛出 :class:`DatabaseError`。
    """
    connection = _open(db_path)
    try:
        guild = _find_enter_guild(connection, guild_id)
        if guild is None:
            raise DatabaseError(f"未知的黎明界公会：{guild_id}")
        context = _guild_context(connection, guild)
        roster = _filter_roster(
            context["npc_rows"],
            context["members"],
            int(guild_id),
            as_of if as_of is not None else datetime.now(),
        )
        if exclude_granted:
            granted = set(
                _granted_unit_ids(connection, context["start_relics"], roster)
            )
            roster = [unit for unit in roster if unit.unit_id not in granted]
        return roster
    finally:
        connection.close()

"""公会战（``clan_battle_*``）期次、周目与 Boss 查询。

只提供官方 masterdata 中的期次、周目与 Boss 数据，不做期次/周目
选择、阶段匹配、Boss 名称核对等业务决策。

公会战 Boss 解析链：
``clan_battle_2_map_data``（按 map_id 定位周目与 slot）
→ ``clan_battle_2_boss_data``（boss_id + clan_battle_id + difficulty + order_num）
→ ``wave_group_data``（单 Boss 波次，enemy_id_1 > 0 且 enemy_id_2..5 == 0）
→ ``enemy_parameter`` → ``unit_enemy_data``（名称必须一致且非空）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ._query import open_database, query_error
from .errors import DatabaseError
# 保持从 pcr_data.clan_battle 导入养成相关接口的旧路径兼容。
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

PERIOD_TABLE = "clan_battle_period"
MAP_TABLE = "clan_battle_2_map_data"
BOSS_TABLE = "clan_battle_2_boss_data"
WAVE_GROUP_TABLE = "wave_group_data"
ENEMY_PARAMETER_TABLE = "enemy_parameter"
UNIT_ENEMY_TABLE = "unit_enemy_data"

BOSS_SLOT_COUNT = 5


@dataclass(frozen=True)
class ClanBattlePeriod:
    clan_battle_id: int
    start_time: str
    end_time: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "clan_battle_id": self.clan_battle_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
        }


@dataclass(frozen=True)
class ClanBattleMap:
    map_id: int
    clan_battle_id: int
    difficulty: int
    phase: str
    lap_num_from: int
    lap_num_to: Optional[int]
    param_adjust_id: int
    param_adjust_interval: int
    boss_ids: Tuple[int, ...]
    wave_group_ids: Tuple[int, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "map_id": self.map_id,
            "clan_battle_id": self.clan_battle_id,
            "difficulty": self.difficulty,
            "phase": self.phase,
            "lap_num_from": self.lap_num_from,
            "lap_num_to": self.lap_num_to,
            "param_adjust_id": self.param_adjust_id,
            "param_adjust_interval": self.param_adjust_interval,
            "boss_ids": list(self.boss_ids),
            "wave_group_ids": list(self.wave_group_ids),
        }


@dataclass(frozen=True)
class ClanBattleBoss:
    slot: int
    boss_id: int
    wave_group_id: int
    enemy_id: int
    unit_id: int
    name: str
    level: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "slot": self.slot,
            "boss_id": self.boss_id,
            "wave_group_id": self.wave_group_id,
            "enemy_id": self.enemy_id,
            "unit_id": self.unit_id,
            "name": self.name,
            "level": self.level,
        }


def _phase_to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if 1 <= value <= 26:
            return chr(ord("A") + value - 1)
        return str(value)
    if value is None:
        return ""
    return str(value)


# ------------------------------------------------------------ 期次 / 周目 / Boss


def read_clan_battle_periods(db_path: str | Path) -> List[ClanBattlePeriod]:
    """读取全部公会战期次，按 clan_battle_id 排序。"""
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT clan_battle_id, start_time, end_time "
            f"FROM {PERIOD_TABLE} ORDER BY clan_battle_id"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询公会战期次失败", exc) from exc
    finally:
        connection.close()
    return [
        ClanBattlePeriod(
            clan_battle_id=int(row["clan_battle_id"]),
            start_time=str(row["start_time"] or ""),
            end_time=str(row["end_time"] or ""),
        )
        for row in rows
    ]


def read_clan_battle_maps(
    db_path: str | Path, clan_battle_id: int
) -> List[ClanBattleMap]:
    """读取某期公会战的有效周目（``lap_num_from > 0``），按周目升序。"""
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT * FROM {MAP_TABLE} "
            f"WHERE clan_battle_id = ? AND lap_num_from > 0 "
            f"ORDER BY lap_num_from, id",
            (int(clan_battle_id),),
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询公会战周目失败", exc) from exc
    finally:
        connection.close()

    maps: List[ClanBattleMap] = []
    for row in rows:
        try:
            raw_lap_to = row["lap_num_to"]
            lap_num_to = None if raw_lap_to is None or int(raw_lap_to) == -1 else int(raw_lap_to)
            maps.append(
                ClanBattleMap(
                    map_id=int(row["id"]),
                    clan_battle_id=int(row["clan_battle_id"]),
                    difficulty=int(row["difficulty"]),
                    phase=_phase_to_text(row["phase"]),
                    lap_num_from=int(row["lap_num_from"]),
                    lap_num_to=lap_num_to,
                    param_adjust_id=int(row["param_adjust_id"] or 0),
                    param_adjust_interval=int(row["param_adjust_interval"] or 0),
                    boss_ids=tuple(
                        int(row[f"boss_id_{slot}"] or 0)
                        for slot in range(1, BOSS_SLOT_COUNT + 1)
                    ),
                    wave_group_ids=tuple(
                        int(row[f"wave_group_id_{slot}"] or 0)
                        for slot in range(1, BOSS_SLOT_COUNT + 1)
                    ),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DatabaseError(f"解析公会战周目记录失败：{exc}") from exc
    return maps


def _resolve_clan_battle_boss(
    connection: sqlite3.Connection,
    map_id: int,
    slot: int,
    *,
    validate_name: bool = True,
) -> ClanBattleBoss:
    if (
        isinstance(slot, bool)
        or not isinstance(slot, int)
        or slot < 1
        or slot > BOSS_SLOT_COUNT
    ):
        raise ValueError(f"slot 必须在 1..{BOSS_SLOT_COUNT} 之间：{slot!r}")

    map_rows = connection.execute(
        f"SELECT * FROM {MAP_TABLE} WHERE id = ?", (int(map_id),)
    ).fetchall()
    if len(map_rows) != 1:
        raise DatabaseError(
            f"公会战周目 map_id={map_id} "
            f"{'不存在' if not map_rows else '不唯一'}"
        )
    map_row = map_rows[0]
    try:
        clan_battle_id = int(map_row["clan_battle_id"])
        difficulty = int(map_row["difficulty"])
        boss_id = int(map_row[f"boss_id_{slot}"] or 0)
        wave_group_id = int(map_row[f"wave_group_id_{slot}"] or 0)
    except (KeyError, TypeError, ValueError) as exc:
        raise DatabaseError(f"解析公会战周目 map_id={map_id} 失败：{exc}") from exc
    if boss_id <= 0:
        raise DatabaseError(
            f"公会战周目 map_id={map_id} slot={slot} 的 boss_id 无效：{boss_id}"
        )

    boss_rows = connection.execute(
        f"SELECT boss_id, clan_battle_id, difficulty, order_num "
        f"FROM {BOSS_TABLE} "
        f"WHERE boss_id = ? AND clan_battle_id = ? "
        f"AND difficulty = ? AND order_num = ?",
        (boss_id, clan_battle_id, difficulty, slot),
    ).fetchall()
    if len(boss_rows) != 1:
        raise DatabaseError(
            f"未找到唯一的公会战 Boss 记录：map_id={map_id} slot={slot} "
            f"boss_id={boss_id} clan_battle_id={clan_battle_id} "
            f"difficulty={difficulty} order_num={slot}"
        )

    wave_rows = connection.execute(
        f"SELECT enemy_id_1, enemy_id_2, enemy_id_3, enemy_id_4, enemy_id_5 "
        f"FROM {WAVE_GROUP_TABLE} WHERE wave_group_id = ?",
        (wave_group_id,),
    ).fetchall()
    if len(wave_rows) != 1:
        raise DatabaseError(
            f"未找到唯一的波次记录：wave_group_id={wave_group_id} "
            f"（map_id={map_id} slot={slot}）"
        )
    wave_row = wave_rows[0]
    enemies = [int(wave_row[f"enemy_id_{index}"] or 0) for index in range(1, 6)]
    if enemies[0] <= 0 or any(value != 0 for value in enemies[1:]):
        raise DatabaseError(
            f"wave_group_id={wave_group_id} 不是单 Boss 波次："
            f"enemy_ids={enemies}"
        )
    enemy_id = enemies[0]

    enemy_rows = connection.execute(
        f"SELECT enemy_id, name, unit_id, level FROM {ENEMY_PARAMETER_TABLE} "
        f"WHERE enemy_id = ?",
        (enemy_id,),
    ).fetchall()
    if len(enemy_rows) != 1:
        raise DatabaseError(
            f"未找到唯一的 enemy_parameter 记录：enemy_id={enemy_id}"
        )
    enemy_row = enemy_rows[0]
    enemy_name = str(enemy_row["name"] or "")
    unit_id = int(enemy_row["unit_id"])
    level = int(enemy_row["level"])

    unit_rows = connection.execute(
        f"SELECT unit_name FROM {UNIT_ENEMY_TABLE} WHERE unit_id = ?",
        (unit_id,),
    ).fetchall()
    if len(unit_rows) != 1:
        raise DatabaseError(
            f"未找到唯一的 unit_enemy_data 记录：unit_id={unit_id} "
            f"（enemy_id={enemy_id}）"
        )
    unit_name = str(unit_rows[0]["unit_name"] or "")
    if validate_name and (not enemy_name or enemy_name != unit_name):
        raise DatabaseError(
            f"Boss 名称不一致或为空：enemy_parameter.name={enemy_name!r}，"
            f"unit_enemy_data.name={unit_name!r}（enemy_id={enemy_id}）"
        )

    return ClanBattleBoss(
        slot=slot,
        boss_id=boss_id,
        wave_group_id=wave_group_id,
        enemy_id=enemy_id,
        unit_id=unit_id,
        name=unit_name,
        level=level,
    )


def read_clan_battle_boss(
    db_path: str | Path,
    map_id: int,
    slot: int,
    *,
    validate_name: bool = True,
) -> ClanBattleBoss:
    """精确查询某周目某 slot（1..5）的 Boss；查无或不唯一时抛 DatabaseError。

    ``validate_name=False`` 时跳过 ``enemy_parameter.name`` 与
    ``unit_enemy_data.name`` 的一致性校验，名称仍取后者。
    """
    connection = open_database(db_path)
    try:
        return _resolve_clan_battle_boss(
            connection, int(map_id), slot, validate_name=validate_name
        )
    except sqlite3.Error as exc:
        raise query_error("查询公会战 Boss 失败", exc) from exc
    finally:
        connection.close()


def read_clan_battle_bosses(
    db_path: str | Path,
    map_id: int,
    *,
    validate_name: bool = True,
) -> List[ClanBattleBoss]:
    """读取某周目 5 个 slot 的 Boss（按 slot 升序），任一缺失即抛错。"""
    connection = open_database(db_path)
    try:
        return [
            _resolve_clan_battle_boss(
                connection,
                int(map_id),
                slot,
                validate_name=validate_name,
            )
            for slot in range(1, BOSS_SLOT_COUNT + 1)
        ]
    except sqlite3.Error as exc:
        raise query_error("查询公会战 Boss 失败", exc) from exc
    finally:
        connection.close()

"""角色基础数据（``unit_data`` / ``unit_promotion``）查询。

只提供官方 masterdata 中的事实字段，不包含任何角色评分或推荐值；
站位、攻击类型等机械派生字段由调用方按需使用。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Union

from ._query import open_database, query_error
from .errors import DatabaseError

UNIT_DATA_TABLE = "unit_data"
UNIT_PROMOTION_TABLE = "unit_promotion"
EQUIP_SLOT_COLUMNS = tuple(f"equip_slot_{index}" for index in range(1, 7))
EMPTY_SLOT_VALUES = {0, 999999}


@dataclass(frozen=True)
class UnitFact:
    """角色基础形态的一条官方事实记录。"""

    unit_id: int
    character_id: int
    unit_name: str
    atk_type: Optional[int]
    damage_type: Optional[str]
    search_area_width: Optional[Union[int, float]]

    def to_dict(self) -> dict:
        return {
            "unit_id": self.unit_id,
            "character_id": self.character_id,
            "unit_name": self.unit_name,
            "atk_type": self.atk_type,
            "damage_type": self.damage_type,
            "search_area_width": self.search_area_width,
        }


def _damage_type(atk_type: Optional[int]) -> Optional[str]:
    if atk_type == 1:
        return "PHYSICAL"
    if atk_type == 2:
        return "MAGIC"
    return None


def _optional_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _search_area_width(value: Any) -> Optional[Union[int, float]]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if 0 <= value <= 5000:
        return value
    return None


def read_unit_facts(
    db_path: str | Path, *, base_form_only: bool = False
) -> List[UnitFact]:
    """读取 ``unit_data`` 的官方事实字段。

    默认返回全部有效 ``unit_id`` 行；传 ``base_form_only=True`` 时只保留
    基础形态（``unit_id % 100 == 1``）。按 ``unit_id`` 升序返回；
    ``unit_name`` 为空的行仍保留；同名 ``character_id`` 出现多行时不合并。
    """
    base_form_filter = (
        "AND unit_id % 100 = 1 " if base_form_only else ""
    )
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT unit_id, unit_name, atk_type, search_area_width "
            f"FROM {UNIT_DATA_TABLE} "
            f"WHERE unit_id BETWEEN 100000 AND 99999999 "
            f"{base_form_filter}"
            f"ORDER BY unit_id"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询角色基础数据失败", exc) from exc
    finally:
        connection.close()

    facts: List[UnitFact] = []
    for row in rows:
        unit_id = int(row["unit_id"])
        raw_atk_type = row["atk_type"]
        atk_type = _optional_int(raw_atk_type)
        facts.append(
            UnitFact(
                unit_id=unit_id,
                character_id=unit_id // 100,
                unit_name=str(row["unit_name"] or ""),
                atk_type=atk_type,
                damage_type=_damage_type(atk_type),
                search_area_width=_search_area_width(row["search_area_width"]),
            )
        )
    return facts


def read_unit_equipment_slots(
    db_path: str | Path, unit_id: int, promotion_level: int
) -> List[bool]:
    """读取某角色某品级（rank）的 6 个装备槽位是否存在装备。

    槽位值为 ``0`` 或 ``999999`` 视为空（``False``），其余正整数为 ``True``。
    记录缺失/不唯一或槽位值非法时抛 :class:`DatabaseError`。
    """
    slot_select = ", ".join(f'"{column}"' for column in EQUIP_SLOT_COLUMNS)
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT {slot_select} "
            f"FROM {UNIT_PROMOTION_TABLE} "
            f"WHERE unit_id = ? AND promotion_level = ?",
            (int(unit_id), int(promotion_level)),
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询角色装备槽位失败", exc) from exc
    finally:
        connection.close()

    if not rows:
        raise DatabaseError(
            f"未找到角色 {unit_id} 品级 {promotion_level} 的装备槽位记录"
        )
    if len(rows) > 1:
        raise DatabaseError(
            f"角色 {unit_id} 品级 {promotion_level} 的装备槽位记录不唯一"
        )
    row = rows[0]
    result: List[bool] = []
    for column in EQUIP_SLOT_COLUMNS:
        value = row[column]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise DatabaseError(
                f"角色 {unit_id} 品级 {promotion_level} 的 {column} "
                f"不是非负整数：{value!r}"
            )
        result.append(value not in EMPTY_SLOT_VALUES)
    return result

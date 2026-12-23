"""Ex 装备强化与角色养成长表查询。

只返回官方 masterdata 中的整表快照，不做等级计算、进度校验等业务决策。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

from ._query import open_database, query_error
from .errors import DatabaseError

EX_ENHANCE_TABLE = "ex_equipment_enhance_data"
TALENT_LEVEL_TABLE = "experience_talent_level"
TALENT_NODE_TABLE = "talent_skill_node"
TEAM_NODE_TABLE = "team_skill_node"
MASTERY_SLOT_TABLE = "unit_role_mastery_id"
MASTERY_ENHANCE_TABLE = "unit_role_mastery_enhance_data"


@dataclass(frozen=True)
class ExEquipmentEnhanceLevel:
    enhance_level: int
    rankup_level: int
    total_point: int

    def to_dict(self) -> dict:
        return {
            "enhance_level": self.enhance_level,
            "rankup_level": self.rankup_level,
            "total_point": self.total_point,
        }


@dataclass(frozen=True)
class ExperienceTalentLevel:
    talent_level: int
    total_point: int
    total_enhance_value: int

    def to_dict(self) -> dict:
        return {
            "talent_level": self.talent_level,
            "total_point": self.total_point,
            "total_enhance_value": self.total_enhance_value,
        }


@dataclass(frozen=True)
class TalentSkillNode:
    node_id: int
    page_num: int
    enhance_level_ids: Tuple[int, ...]

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "page_num": self.page_num,
            "enhance_level_ids": list(self.enhance_level_ids),
        }


@dataclass(frozen=True)
class TeamSkillNode:
    node_id: int
    pre_node_id: int
    enhance_level_ids: Tuple[int, ...]

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "pre_node_id": self.pre_node_id,
            "enhance_level_ids": list(self.enhance_level_ids),
        }


@dataclass(frozen=True)
class UnitRoleMasterySlot:
    unit_role_id: int
    slot_id: int
    mastery_id: int

    def to_dict(self) -> dict:
        return {
            "unit_role_id": self.unit_role_id,
            "slot_id": self.slot_id,
            "mastery_id": self.mastery_id,
        }


@dataclass(frozen=True)
class UnitRoleMasteryEnhancement:
    mastery_id: int
    slot_level: int
    enhance_level: int
    enhance_value_1: int
    enhance_value_2: int
    role_param_type_1: int
    role_param_type_2: int

    def to_dict(self) -> dict:
        return {
            "mastery_id": self.mastery_id,
            "slot_level": self.slot_level,
            "enhance_level": self.enhance_level,
            "enhance_value_1": self.enhance_value_1,
            "enhance_value_2": self.enhance_value_2,
            "role_param_type_1": self.role_param_type_1,
            "role_param_type_2": self.role_param_type_2,
        }


def read_ex_equipment_enhance_levels(
    db_path: str | Path, rarity: int
) -> List[ExEquipmentEnhanceLevel]:
    """读取指定稀有度的 Ex 装备强化等级表，按 enhance_level 升序。"""
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT enhance_level, rankup_level, total_point "
            f"FROM {EX_ENHANCE_TABLE} WHERE rarity = ? "
            f"ORDER BY enhance_level",
            (int(rarity),),
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询 Ex 装备强化等级失败", exc) from exc
    finally:
        connection.close()
    return [
        ExEquipmentEnhanceLevel(
            enhance_level=int(row["enhance_level"]),
            rankup_level=int(row["rankup_level"]),
            total_point=int(row["total_point"]),
        )
        for row in rows
    ]


def read_experience_talent_levels(
    db_path: str | Path,
) -> List[ExperienceTalentLevel]:
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT talent_level, total_point, total_enhance_value "
            f"FROM {TALENT_LEVEL_TABLE} ORDER BY total_point"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询经验天赋等级表失败", exc) from exc
    finally:
        connection.close()
    return [
        ExperienceTalentLevel(
            talent_level=int(row["talent_level"]),
            total_point=int(row["total_point"]),
            total_enhance_value=int(row["total_enhance_value"]),
        )
        for row in rows
    ]


def _enhance_level_ids(row: sqlite3.Row) -> Tuple[int, ...]:
    return tuple(
        int(row[f"enhance_level_id_{index}"] or 0) for index in range(1, 6)
    )


def read_talent_skill_nodes(db_path: str | Path) -> List[TalentSkillNode]:
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT node_id, page_num, "
            f"enhance_level_id_1, enhance_level_id_2, enhance_level_id_3, "
            f"enhance_level_id_4, enhance_level_id_5 "
            f"FROM {TALENT_NODE_TABLE} ORDER BY node_id"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询天赋技能节点表失败", exc) from exc
    finally:
        connection.close()
    return [
        TalentSkillNode(
            node_id=int(row["node_id"]),
            page_num=int(row["page_num"]),
            enhance_level_ids=_enhance_level_ids(row),
        )
        for row in rows
    ]


def read_team_skill_nodes(db_path: str | Path) -> List[TeamSkillNode]:
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT node_id, pre_node_id, "
            f"enhance_level_id_1, enhance_level_id_2, enhance_level_id_3, "
            f"enhance_level_id_4, enhance_level_id_5 "
            f"FROM {TEAM_NODE_TABLE} ORDER BY node_id"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询团队技能节点表失败", exc) from exc
    finally:
        connection.close()
    return [
        TeamSkillNode(
            node_id=int(row["node_id"]),
            pre_node_id=int(row["pre_node_id"] or 0),
            enhance_level_ids=_enhance_level_ids(row),
        )
        for row in rows
    ]


def read_unit_role_mastery_slots(
    db_path: str | Path,
) -> List[UnitRoleMasterySlot]:
    connection = open_database(db_path)
    try:
        rows = connection.execute(
            f"SELECT unit_role_id, slot_id, mastery_id "
            f"FROM {MASTERY_SLOT_TABLE} ORDER BY unit_role_id, slot_id"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询职业强化槽位表失败", exc) from exc
    finally:
        connection.close()
    return [
        UnitRoleMasterySlot(
            unit_role_id=int(row["unit_role_id"]),
            slot_id=int(row["slot_id"]),
            mastery_id=int(row["mastery_id"]),
        )
        for row in rows
    ]


def read_unit_role_mastery_enhancements(
    db_path: str | Path,
) -> List[UnitRoleMasteryEnhancement]:
    """读取职业强化数值表；非关键列缺失时按 0 返回。"""
    connection = open_database(db_path)
    try:
        columns = {
            str(row[1])
            for row in connection.execute(
                f'PRAGMA table_info("{MASTERY_ENHANCE_TABLE}")'
            ).fetchall()
        }
        required = ("mastery_id", "slot_level", "enhance_level")
        missing = [column for column in required if column not in columns]
        if missing:
            raise DatabaseError(
                f"表 {MASTERY_ENHANCE_TABLE} 缺少列 {', '.join(missing)}"
            )
        optional = (
            "enhance_value_1",
            "enhance_value_2",
            "role_param_type_1",
            "role_param_type_2",
        )
        selects = [f'"{column}"' for column in required] + [
            f'"{column}"' if column in columns else f'0 AS "{column}"'
            for column in optional
        ]
        rows = connection.execute(
            f"SELECT {', '.join(selects)} FROM {MASTERY_ENHANCE_TABLE} "
            f"ORDER BY mastery_id, slot_level, enhance_level"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询职业强化数值表失败", exc) from exc
    finally:
        connection.close()
    return [
        UnitRoleMasteryEnhancement(
            mastery_id=int(row["mastery_id"]),
            slot_level=int(row["slot_level"]),
            enhance_level=int(row["enhance_level"]),
            enhance_value_1=int(row["enhance_value_1"] or 0),
            enhance_value_2=int(row["enhance_value_2"] or 0),
            role_param_type_1=int(row["role_param_type_1"] or 0),
            role_param_type_2=int(row["role_param_type_2"] or 0),
        )
        for row in rows
    ]

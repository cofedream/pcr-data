#!/usr/bin/env python3
"""rainbow 映射解码核心：从 APK / XAPK / APKS 的 ``global-metadata.dat`` 生成映射。

本模块只使用 Python 标准库，不依赖 ``pcr_data`` 的其它模块、相对导入或第三方
库，因此既可以随包安装后通过 ``python -m pcr_data rainbow ...`` 使用，也可以
直接作为脚本运行::

    python lib/pcr_data/rainbow.py <apk> --region cn|tw [-o OUTPUT]
        [--check-against PATH]

算法：

1. 读取安装包（含嵌套拆分包）内唯一的 IL2CPP v31 metadata。
2. 对每个带 ``TABLE_NAME = "v1_<sha256>"`` 字段的类型：
   - 取该表所有 SELECT 字符串字面量中最长的投影列哈希列表；
   - 在其嵌套类型中找到去掉 ``Master`` 前缀的同名记录类；
   - 取唯一一个去掉 ``*IsNull`` 参数后参数数等于列数的 ``.ctor``；
   - 按投影顺序把列哈希映射到 ``snake_case(参数名)``。
3. 套用上游验证过的表/列别名（国服额外修正 ``MasterExUniqueEquipment1``）。

参考：jajajag/autopcr 的 ``data/decode_rainbow_tw.py``（table_constant / queries /
snake / 已验证别名）；本实现改为只解析 metadata，不依赖原生库反汇编。
https://github.com/jajajag/autopcr/blob/main/data/decode_rainbow_tw.py

输出与包内自带的 ``rainbow.json`` / ``rainbow_tw.json`` 结构相同：
``{"v1_<hash>": {"<列哈希>": "<列名>", ..., "--table_name": "<表名>"}}``。

退出码：0 成功；1 解析或 IO 失败；2 ``--check-against`` 语义不一致。
任何失败都不会覆盖已有输出文件。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from zipfile import BadZipFile, ZipFile

# 包内的数据目录；`tools/decode_rainbow.py` 薄包装也指向同一位置。
DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_OUTPUTS = {
    "cn": DATA_DIR / "rainbow.json",
    "tw": DATA_DIR / "rainbow_tw.json",
}
REGIONS = ("cn", "tw")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_MISMATCH = 2

METADATA_MAGIC = 0xFAB11BAF
METADATA_VERSION = 31
HEADER_WORDS = 64
# 嵌套拆分包只向下找有限层数，避免异常包无限递归。
MAX_PACKAGE_DEPTH = 3

TABLE_HASH_BYTES = re.compile(rb"v1_[0-9a-f]{64}")
SELECT_QUERY = re.compile(
    r"^SELECT ((?:`[0-9a-f]{64}`)(?:,`[0-9a-f]{64}`)*) "
    r"FROM `(v1_[0-9a-f]{64})`"
)
QUOTED_NAME = re.compile(r"`([^`]+)`")

TABLE_NAME_KEY = "--table_name"
TABLE_KEY_PATTERN = re.compile(r"v1_[0-9a-f]{64}")
COLUMN_KEY_PATTERN = re.compile(r"[0-9a-f]{64}")
TABLE_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
# 安装已有目标前的备份后缀：``rainbow.json`` -> ``rainbow.json.bak``。
BACKUP_SUFFIX = ".bak"


class RainbowError(ValueError):
    """metadata 无法解析，或无法从中可靠生成 rainbow 映射。"""


# BEGIN VERIFIED ALIASES
# 与上游 jajajag/autopcr data/decode_rainbow_tw.py 的 VERIFIED ALIASES 段一致。
TABLE_ALIASES = {
    "MasterAsm4ChoiceData": "asm_4_choice_data",
    "MasterClanBattle2BossData": "clan_battle_2_boss_data",
    "MasterClanBattle2MapData": "clan_battle_2_map_data",
    "MasterGoldsetData2": "goldset_data_2",
    "MasterRarity6QuestData": "rarity_6_quest_data",
    "MasterUnlockRarity6": "unlock_rarity_6",
}
COLUMN_ALIASES = {
    "MasterAlbumVoiceList": {"CueName": "voice_id", "CueSheetName": "sheet_id"},
    "MasterBirthdayLoginBonusData": {"storyId": "adv_id"},
    "MasterDungeonArea": {
        "ContentReleaseStoryId": "content_release_story",
        "InitialClearStoryId": "initial_clear_story",
    },
    "MasterDungeonAreaData": {
        "ContentReleaseStoryId": "content_release_story",
        "InitialClearStoryId": "initial_clear_story",
    },
    "MasterEReduction": {
        "Threshold1": "threshold_1",
        "Threshold2": "threshold_2",
        "Threshold3": "threshold_3",
        "Threshold4": "threshold_4",
        "Threshold5": "threshold_5",
        "Value1": "value_1",
        "Value2": "value_2",
        "Value3": "value_3",
        "Value4": "value_4",
        "Value5": "value_5",
    },
    "MasterEquipmentCraft": {"Id": "equipment_id"},
    "MasterEquipmentData": {
        "Attack": "atk",
        "CraftFlag": "craft_flg",
        "Critical": "physical_critical",
        "Defense": "def",
        "EnhancementPoint": "equipment_enhance_point",
        "Id": "equipment_id",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Name": "equipment_name",
        "Penetration": "physical_penetrate",
        "SellPrice": "sale_price",
    },
    "MasterEquipmentEnhanceData": {"EnhanceLevel": "equipment_enhance_level"},
    "MasterEquipmentEnhanceRate": {
        "Attack": "atk",
        "Critical": "physical_critical",
        "Defense": "def",
        "Id": "equipment_id",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Penetration": "physical_penetrate",
    },
    "MasterEventNaviComment": {
        "commentType": "comment_id",
        "unitId": "character_id",
        "unitName": "character_name",
    },
    "MasterEventNaviCommentCondition": {"commentType": "comment_id"},
    "MasterExEquipmentData": {
        "DefaultCritical": "default_physical_critical",
        "DefaultPenetrate": "default_physical_penetrate",
        "MaxCritical": "max_physical_critical",
        "MaxPenetrate": "max_physical_penetrate",
        "Skill1": "passive_skill_id_1",
        "Skill2": "passive_skill_id_2",
        "SkillPower": "passive_skill_power",
    },
    "MasterExEquipmentEnhanceData": {"NeededGold": "needed_mana"},
    "MasterGoldsetData": {"UserJewelCount": "use_jewel_count"},
    "MasterGoldsetData2": {"UserJewelCount": "use_jewel_count"},
    "MasterGrowthParameter": {
        "Equipment1": "equipment_1",
        "Equipment2": "equipment_2",
        "Equipment3": "equipment_3",
        "Equipment4": "equipment_4",
        "Equipment5": "equipment_5",
        "Equipment6": "equipment_6",
        "Rarity": "unit_rarity",
    },
    "MasterItemData": {"Id": "item_id", "Name": "item_name", "Type": "item_type"},
    "MasterLegionEffect": {
        "ExSkillBonus": "bonus_5",
        "LevelBonus": "bonus_1",
        "SkillBonus1": "bonus_3",
        "SkillBonus2": "bonus_4",
        "UbBonus": "bonus_2",
    },
    "MasterLoginBonusAdv": {"storyId": "adv_id", "targetDay": "count_key"},
    "MasterNaviComment": {
        "commentType": "comment_id",
        "unitId": "character_id",
        "unitName": "character_name",
    },
    "MasterPromotionBonus": {
        "Attack": "atk",
        "Critical": "physical_critical",
        "Defense": "def",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Penetration": "physical_penetrate",
    },
    "MasterRewardCollectGuide": {"Id": "object_id"},
    "MasterRoomCharacterPersonality": {"characterPersonality": "personality_id"},
    "MasterRoomChatFormation": {
        "unit1Dir": "unit_1_dir",
        "unit1X": "unit_1_x",
        "unit1Y": "unit_1_y",
        "unit2Dir": "unit_2_dir",
        "unit2X": "unit_2_x",
        "unit2Y": "unit_2_y",
        "unit3Dir": "unit_3_dir",
        "unit3X": "unit_3_x",
        "unit3Y": "unit_3_y",
        "unit4Dir": "unit_4_dir",
        "unit4X": "unit_4_x",
        "unit4Y": "unit_4_y",
        "unit5Dir": "unit_5_dir",
        "unit5X": "unit_5_x",
        "unit5Y": "unit_5_y",
    },
    "MasterRoomItem": {"effectID1": "effect_id_1"},
    "MasterRoomItemAnnouncement": {
        "endTime": "announcement_end",
        "startTime": "announcement_start",
    },
    "MasterRoomItemDetail": {
        "levelUpId": "lvup_trigger_id",
        "levelUpId2": "lvup_trigger_id_2",
        "levelUpItemNum1": "lvup_item1_num",
        "levelUpItemType1": "lvup_item1_type",
        "levelUpTime": "lvup_time",
        "levelUpType": "lvup_trigger_type",
        "levelUpType2": "lvup_trigger_type_2",
        "levelUpValue": "lvup_trigger_value",
        "levelUpValue2": "lvup_trigger_value_2",
    },
    "MasterSdNaviComment": {"commentType": "comment_id", "unitId": "character_id"},
    "MasterSpDetailVoice": {
        "CueName01": "cue_name_1",
        "CueName02": "cue_name_2",
        "CueName03": "cue_name_3",
        "CueName04": "cue_name_4",
        "CueName05": "cue_name_5",
    },
    "MasterSreEffect": {
        "ExSkillBonus": "bonus_5",
        "LevelBonus": "bonus_1",
        "SkillBonus1": "bonus_3",
        "SkillBonus2": "bonus_4",
        "UbBonus": "bonus_2",
    },
    "MasterUniqueEquipEnhanceRate": {
        "Attack": "atk",
        "Critical": "physical_critical",
        "Defense": "def",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Penetration": "physical_penetrate",
    },
    "MasterUniqueEquipmentCraft": {"Id": "equip_id"},
    "MasterUniqueEquipmentData": {
        "Attack": "atk",
        "CraftFlag": "craft_flg",
        "Critical": "physical_critical",
        "Defense": "def",
        "EnhancementPoint": "equipment_enhance_point",
        "Id": "equipment_id",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Name": "equipment_name",
        "Penetration": "physical_penetrate",
        "SellPrice": "sale_price",
    },
    "MasterUniqueEquipmentEnhanceData": {"NeededGold": "needed_mana"},
    "MasterUniqueEquipmentEnhanceRate": {
        "Attack": "atk",
        "Critical": "physical_critical",
        "Defense": "def",
        "Id": "equipment_id",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Penetration": "physical_penetrate",
    },
    "MasterUniqueEquipmentRankup": {"Id": "equip_id"},
    "MasterUnitData": {
        "AtkCastTime": "normal_atk_cast_time",
        "CutIn1": "cutin_1",
        "CutIn2": "cutin_2",
    },
    "MasterUnitPromotionStatus": {
        "Attack": "atk",
        "Critical": "physical_critical",
        "Defense": "def",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Penetration": "physical_penetrate",
    },
    "MasterUnlockRarity6": {
        "Attack": "atk",
        "Critical": "physical_critical",
        "Defense": "def",
        "MagicAttack": "magic_str",
        "MagicDefense": "magic_def",
        "MagicPenetration": "magic_penetrate",
        "Penetration": "physical_penetrate",
    },
}
# END VERIFIED ALIASES

# 国服仓库历史表名与台服不同；仅在国服追加，台服保持上游行为。
REGION_TABLE_ALIASES: dict[str, dict[str, str]] = {
    "cn": {"MasterExUniqueEquipment1": "ex_unique_equipment_1"},
    "tw": {},
}


def snake(name: str) -> str:
    """把客户端 PascalCase / camelCase 名称转成仓库使用的 snake_case。"""
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def _check_slice(start: int, count: int, total: int, label: str) -> None:
    # 空表（count == 0）在 v31 中的起点常为 -1（如无字段的类型），按空区间处理。
    if count == 0:
        return
    if start < 0 or count < 0 or start > total or count > total - start:
        raise RainbowError(
            f"{label} 范围越界（start={start}, count={count}, total={total}）"
        )


def _duplicate_names(names) -> list[str]:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for name in names:
        if name in seen:
            duplicates.add(name)
        seen.add(name)
    return sorted(duplicates)


class Metadata:
    """IL2CPP v31 ``global-metadata.dat`` 的最小只读解析器。

    只解析生成 rainbow 所需的段：type/field/method/parameter 定义、
    字段默认值、嵌套类型、字符串字面量与字符串。
    """

    def __init__(self, source: bytes | bytearray | memoryview | str | os.PathLike[str]):
        if isinstance(source, (bytes, bytearray, memoryview)):
            data = bytes(source)
        else:
            data = Path(source).read_bytes()
        self.data = data
        if len(data) < HEADER_WORDS * 4:
            raise RainbowError(
                f"metadata 过短（{len(data)} 字节），不足 {HEADER_WORDS} 个 uint32 header"
            )
        header = struct.unpack_from("<64I", data)
        self.header = header
        if header[0] != METADATA_MAGIC:
            raise RainbowError(
                f"不是未加密的 IL2CPP metadata：magic=0x{header[0]:08X}，"
                f"期望 0x{METADATA_MAGIC:08X}"
            )
        if header[1] != METADATA_VERSION:
            raise RainbowError(
                f"不支持的 IL2CPP metadata 版本 {header[1]}；"
                f"当前仅支持版本 {METADATA_VERSION}"
            )
        for section in range(2, HEADER_WORDS, 2):
            offset, size = header[section], header[section + 1]
            if offset > len(data) or size > len(data) - offset:
                raise RainbowError(
                    f"metadata 第 {section}-{section + 1} 段超出文件范围"
                    f"（offset={offset}, size={size}, file={len(data)}）"
                )
        self.types = self._records(40, 88, "<16i8H2I", "typeDefinitions")
        self.fields = self._records(24, 12, "<IiI", "fields")
        self.methods = self._records(12, 36, "<7i4H", "methods")
        self.parameters = self._records(22, 12, "<3I", "parameters")
        self.defaults = {
            field_index: (type_index, data_index)
            for field_index, type_index, data_index in self._records(
                16, 12, "<iii", "fieldDefaultValues"
            )
        }
        self.nested = [
            item[0] for item in self._records(32, 4, "<i", "nestedTypes")
        ]
        self.literals: list[str] = []
        for size, offset in self._records(2, 8, "<II", "stringLiterals"):
            start = header[4] + offset
            if start > len(data) or size > len(data) - start:
                raise RainbowError(
                    f"字符串字面量数据越界（offset={offset}, size={size}）"
                )
            try:
                self.literals.append(data[start:start + size].decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise RainbowError(
                    f"字符串字面量不是合法 UTF-8（offset={offset}）：{exc}"
                ) from exc

    def _records(self, section: int, record_size: int, fmt: str, label: str) -> list:
        offset, size = self.header[section], self.header[section + 1]
        if size % record_size:
            raise RainbowError(
                f"metadata {label} 段大小 {size} 不是记录大小 {record_size} 的整数倍"
            )
        return list(struct.iter_unpack(fmt, self.data[offset:offset + size]))

    def string(self, index: int) -> str:
        """按字节偏移读取字符串区中的 NUL 结尾字符串。"""
        if not 0 <= index < self.header[7]:
            raise RainbowError(
                f"metadata 字符串索引越界：{index}（字符串区大小 {self.header[7]}）"
            )
        start = self.header[6] + index
        end = self.data.find(b"\0", start)
        if end < 0:
            raise RainbowError(f"metadata 字符串缺少 NUL 结束符（index={index}）")
        try:
            return self.data[start:end].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RainbowError(
                f"metadata 字符串不是合法 UTF-8（index={index}）：{exc}"
            ) from exc

    def table_constant(self, type_index: int) -> str | None:
        """返回类型字段 ``TABLE_NAME`` 的默认值（``v1_<sha256>``），没有则 None。"""
        type_def = self.types[type_index]
        _check_slice(
            type_def[8], type_def[18], len(self.fields),
            f"类型索引 {type_index} 的字段表",
        )
        for field_index in range(type_def[8], type_def[8] + type_def[18]):
            if self.string(self.fields[field_index][0]) != "TABLE_NAME":
                continue
            default = self.defaults.get(field_index)
            if default is None:
                continue
            start = self.header[18] + default[1]
            # IL2CPP v29+ 以压缩长度存储字符串默认值；
            # 67 字节的 v1_ SHA256 标识前缀固定为 0x80 0x86。
            raw = self.data[start:start + 69]
            if raw[:2] == b"\x80\x86" and TABLE_HASH_BYTES.fullmatch(raw[2:]):
                return raw[2:].decode("ascii")
        return None

    def queries(self) -> dict[str, set[tuple[str, ...]]]:
        """扫描字符串字面量，返回 表哈希 -> {SELECT 投影列哈希元组}。"""
        result: defaultdict[str, set[tuple[str, ...]]] = defaultdict(set)
        for text in self.literals:
            match = SELECT_QUERY.match(text)
            if match:
                result[match[2]].add(tuple(QUOTED_NAME.findall(match[1])))
        return result


def analyze_metadata(
    metadata: Metadata,
) -> tuple[dict[str, dict[str, str]], dict[str, dict]]:
    """从 metadata 推导原始映射（未套用别名）。

    返回 ``(mapping, evidence)``。evidence 记录每张表的类名和列哈希到原始
    参数名的对应，供 :func:`standard_names` 精确套用列别名。任何一张带
    ``TABLE_NAME`` 的表无法唯一解析都会抛出 :class:`RainbowError`，不会静默跳过。
    """
    projections = metadata.queries()
    output: dict[str, dict[str, str]] = {}
    evidence: dict[str, dict] = {}
    failures: list[tuple[str, str, str]] = []
    seen_tables: dict[str, str] = {}

    for type_index, type_def in enumerate(metadata.types):
        table = metadata.table_constant(type_index)
        if table is None:
            continue
        class_name = metadata.string(type_def[0])
        if table in seen_tables:
            raise RainbowError(
                f"重复的表常量 {table}：{seen_tables[table]} 与 {class_name} "
                "都声明了它"
            )
        seen_tables[table] = class_name

        def fail(reason: str) -> None:
            failures.append((table, class_name, reason))

        if not class_name.startswith("Master"):
            fail("类型名不是 Master* 形式，无法推导嵌套记录类名")
            continue
        record_name = class_name[6:]

        table_projections = projections.get(table, set())
        if not table_projections:
            fail("字符串字面量中没有该表的 SELECT 投影")
            continue
        longest = max(len(query) for query in table_projections)
        longest_queries = {
            query for query in table_projections if len(query) == longest
        }
        if len(longest_queries) != 1:
            fail(
                f"有 {len(longest_queries)} 个等长的 SELECT 投影（各 {longest} 列），"
                "无法唯一确定列顺序"
            )
            continue
        columns = next(iter(longest_queries))

        nested_start, nested_count = type_def[12], type_def[20]
        if nested_start < 0:
            fail(f"类型没有嵌套类型，找不到记录类 {record_name}")
            continue
        _check_slice(
            nested_start, nested_count, len(metadata.nested),
            f"类型 {class_name} 的嵌套类型表",
        )
        record_types = []
        for nested_index in metadata.nested[nested_start:nested_start + nested_count]:
            if not 0 <= nested_index < len(metadata.types):
                raise RainbowError(
                    f"类型 {class_name} 的嵌套类型索引越界：{nested_index}"
                )
            record = metadata.types[nested_index]
            if metadata.string(record[0]) == record_name:
                record_types.append(record)
        if not record_types:
            fail(f"找不到嵌套记录类 {record_name}")
            continue

        constructors = []
        for record in record_types:
            _check_slice(
                record[9], record[16], len(metadata.methods),
                f"记录类 {record_name} 的方法表",
            )
            for method_index in range(record[9], record[9] + record[16]):
                method = metadata.methods[method_index]
                if metadata.string(method[0]) == ".ctor":
                    constructors.append(method)
        if not constructors:
            fail(f"记录类 {record_name} 没有 .ctor 方法")
            continue

        matches: list[list[str]] = []
        observed_counts: list[int] = []
        for ctor in constructors:
            start, count = ctor[4], ctor[10]
            _check_slice(
                start, count, len(metadata.parameters),
                f"记录类 {record_name} 的 .ctor 参数表",
            )
            names = [
                metadata.string(metadata.parameters[i][0])
                for i in range(start, start + count)
            ]
            names = [name for name in names if not name.endswith("IsNull")]
            observed_counts.append(len(names))
            if len(names) == len(columns):
                matches.append(names)
        if not matches:
            fail(
                f"记录类 {record_name} 的 .ctor 去掉 *IsNull 参数后有 "
                f"{observed_counts} 个参数，均不等于 SELECT 投影列数 {len(columns)}"
            )
            continue
        if len(matches) > 1:
            fail(
                f"记录类 {record_name} 有 {len(matches)} 个 .ctor 去掉 *IsNull 参数后"
                f"都等于 SELECT 投影列数 {len(columns)}，无法唯一确定"
            )
            continue
        parameter_names = matches[0]
        if any(not name for name in parameter_names):
            fail(f"记录类 {record_name} 的 .ctor 存在空参数名")
            continue

        entry: dict[str, str] = {}
        for column, parameter in zip(columns, parameter_names):
            entry[column] = snake(parameter)
        duplicates = _duplicate_names(entry.values())
        if duplicates:
            fail(f"snake_case 后列名冲突：{', '.join(duplicates)}")
            continue
        entry["--table_name"] = snake(record_name)
        output[table] = entry
        evidence[table] = {
            "class": class_name,
            "columns": dict(zip(columns, parameter_names)),
        }

    if failures:
        shown = failures[:10]
        detail = "；".join(
            f"{table}（{class_name}）：{reason}"
            for table, class_name, reason in shown
        )
        remaining = (
            f"；另有 {len(failures) - len(shown)} 张表失败"
            if len(failures) > len(shown) else ""
        )
        raise RainbowError(
            f"{len(failures)} 张表未能可靠解析：{detail}{remaining}"
        )
    if not output:
        raise RainbowError(
            "没有从 metadata 中解析到任何表；请确认安装包属于受支持的客户端版本"
        )
    duplicates = _duplicate_names(
        entry["--table_name"] for entry in output.values()
    )
    if duplicates:
        detail = "；".join(
            f"{name} ← "
            + ", ".join(
                evidence[table]["class"]
                for table, entry in output.items()
                if entry["--table_name"] == name
            )
            for name in duplicates
        )
        raise RainbowError(f"标准化后的表名重复：{detail}")
    return output, evidence


def standard_names(
    mapping: dict[str, dict[str, str]],
    evidence: dict[str, dict],
    region: str,
) -> dict[str, dict[str, str]]:
    """套用与仓库现有 rainbow JSON 兼容的表/列别名。"""
    if region not in REGIONS:
        raise RainbowError(f"未知区服 {region!r}；可选：{', '.join(REGIONS)}")
    table_aliases = dict(TABLE_ALIASES)
    table_aliases.update(REGION_TABLE_ALIASES[region])
    result: dict[str, dict[str, str]] = {}
    for table, entry in mapping.items():
        if table not in evidence:
            raise RainbowError(f"缺少表 {table} 的解析证据")
        source = evidence[table]
        class_name = source["class"]
        column_aliases = COLUMN_ALIASES.get(class_name, {})
        raw_columns = source["columns"]
        restored: dict[str, str] = {}
        for column, name in entry.items():
            if column == "--table_name":
                continue
            if column not in raw_columns:
                raise RainbowError(
                    f"表 {table}（{class_name}）缺少列 {column} 的原始参数名"
                )
            restored[column] = column_aliases.get(raw_columns[column], name)
        duplicates = _duplicate_names(restored.values())
        if duplicates:
            raise RainbowError(
                f"{class_name}（{table}）套用别名后的列名冲突："
                f"{', '.join(duplicates)}"
            )
        restored["--table_name"] = table_aliases.get(
            class_name, entry["--table_name"]
        )
        result[table] = restored
    owners: dict[str, list[str]] = {}
    for table, entry in result.items():
        owners.setdefault(entry["--table_name"], []).append(
            evidence[table]["class"]
        )
    duplicates = {
        name: classes for name, classes in owners.items() if len(classes) > 1
    }
    if duplicates:
        detail = "；".join(
            f"{name} ← {', '.join(classes)}"
            for name, classes in sorted(duplicates.items())
        )
        raise RainbowError(f"套用别名后的表名冲突：{detail}")
    return result


def build_mapping(
    metadata_data: bytes | bytearray | memoryview,
    region: str,
) -> dict[str, dict[str, str]]:
    """从 metadata 字节生成标准 rainbow 映射（含别名）。"""
    mapping, evidence = analyze_metadata(Metadata(metadata_data))
    return standard_names(mapping, evidence, region)


def mapping_stats(mapping: dict[str, dict[str, str]]) -> tuple[int, int]:
    """返回 ``(表数, 字段数)``；字段数不含 ``--table_name``。"""
    fields = sum(len(entry) - ("--table_name" in entry) for entry in mapping.values())
    return len(mapping), fields


def _collect_metadata(archive: ZipFile, depth: int, found: list[bytes]) -> None:
    """读取 zip 及其嵌套拆分包内的 global-metadata.dat，不落地到用户目录。"""
    for item in archive.infolist():
        lower = item.filename.lower()
        if lower.endswith("global-metadata.dat"):
            found.append(archive.read(item))
        elif depth < MAX_PACKAGE_DEPTH and lower.endswith((".apk", ".apks", ".xapk")):
            with archive.open(item) as source:
                with tempfile.SpooledTemporaryFile(max_size=16 << 20) as temporary:
                    shutil.copyfileobj(source, temporary)
                    temporary.seek(0)
                    try:
                        with ZipFile(temporary) as nested:
                            _collect_metadata(nested, depth + 1, found)
                    except BadZipFile as exc:
                        raise RainbowError(
                            f"嵌套包 {item.filename} 不是合法的 ZIP/APK：{exc}"
                        ) from exc


def load_package(source: str | os.PathLike[str]) -> bytes:
    """读取 APK / XAPK / APKS（可含嵌套拆分包）中的 global-metadata.dat。

    包内出现多份内容不同的 metadata 时报错；内容完全相同的重复成员可接受。
    也接受直接传入 ``global-metadata.dat`` 文件，便于调试。
    """
    path = Path(source)
    if not path.is_file():
        raise RainbowError(f"安装包不存在或不是文件：{path}")
    if path.name.lower() == "global-metadata.dat":
        try:
            return path.read_bytes()
        except OSError as exc:
            raise RainbowError(f"读取 {path} 失败：{exc}") from exc
    try:
        archive = ZipFile(path)
    except (BadZipFile, OSError) as exc:
        raise RainbowError(f"无法以 ZIP 打开安装包 {path}：{exc}") from exc
    with archive:
        found: list[bytes] = []
        try:
            _collect_metadata(archive, 0, found)
        except OSError as exc:
            raise RainbowError(f"读取安装包 {path} 失败：{exc}") from exc
        except BadZipFile as exc:
            raise RainbowError(f"读取安装包 {path} 失败：{exc}") from exc
    if not found:
        raise RainbowError(f"包内未找到 global-metadata.dat：{path}")
    metadata = found[0]
    if any(item != metadata for item in found[1:]):
        raise RainbowError(
            f"包内包含多个不同的 global-metadata.dat（共 {len(found)} 份）；"
            "请使用单一客户端版本的安装包"
        )
    return metadata


def generate_from_package(
    package: str | os.PathLike[str],
    region: str,
) -> dict[str, dict[str, str]]:
    """从安装包读取 metadata 并生成标准 rainbow 映射。"""
    return build_mapping(load_package(package), region)


def _write_temporary(path: Path, mapping: dict[str, dict[str, str]]) -> Path:
    """把映射写入目标同目录的临时文件并 fsync，返回临时文件路径。

    失败时清理临时文件并重新抛出异常；目标文件不会被动到。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
            newline="\n",
        ) as fp:
            temporary = Path(fp.name)
            json.dump(mapping, fp, ensure_ascii=False, indent=4)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
    except BaseException:
        if temporary is not None and temporary.exists():
            temporary.unlink()
        raise
    return temporary


def write_mapping(
    path: str | os.PathLike[str],
    mapping: dict[str, dict[str, str]],
) -> None:
    """同目录临时文件 + ``os.replace`` 原子写入；失败时不发布半成品。"""
    path = Path(path)
    temporary = _write_temporary(path, mapping)
    try:
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def backup_mapping_path(path: str | os.PathLike[str]) -> Path:
    """返回 rainbow 目标对应的备份路径（``<target>.bak``）。"""
    target = Path(path)
    return target.with_name(target.name + BACKUP_SUFFIX)


def _backup_file(target: Path) -> Path:
    """把已有目标原子复制为 ``<target>.bak``，返回备份路径。"""
    backup = backup_mapping_path(target)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=backup.name + ".",
            suffix=".tmp",
            delete=False,
        ) as fp:
            temporary = Path(fp.name)
            with open(target, "rb") as source:
                shutil.copyfileobj(source, fp)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temporary, backup)
        temporary = None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return backup


def install_mapping(
    path: str | os.PathLike[str],
    mapping: dict[str, dict[str, str]],
    *,
    backup: bool = True,
) -> Path | None:
    """安装映射：已有目标先备份为 ``<target>.bak``，再原子替换。

    新内容会先完整写入同目录临时文件，序列化失败不会触碰旧目标或备份；
    ``os.replace`` 失败时旧目标保持不变，临时文件会被清理。返回备份路径
    （目标原本不存在或 ``backup=False`` 时为 ``None``）。
    """
    target = Path(path)
    if target.exists() and not target.is_file():
        raise RainbowError(f"目标已存在但不是文件：{target}")
    if target.parent.exists() and not target.parent.is_dir():
        raise RainbowError(f"目标目录不是目录：{target.parent}")
    temporary = _write_temporary(target, mapping)
    backup_path: Path | None = None
    try:
        if backup and target.is_file():
            backup_path = _backup_file(target)
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return backup_path


def load_mapping(path: str | os.PathLike[str]) -> dict[str, dict[str, str]]:
    """读取已有 rainbow JSON，并做最小结构校验。"""
    with open(path, encoding="utf-8") as fp:
        mapping = json.load(fp)
    if not isinstance(mapping, dict):
        raise ValueError("顶层必须是 JSON 对象")
    for table, entry in mapping.items():
        if not isinstance(entry, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in entry.items()
        ):
            raise ValueError(f"表 {table} 必须是从列哈希到列名的字符串对象")
        if "--table_name" not in entry:
            raise ValueError(f"表 {table} 缺少 --table_name")
    return mapping


def compare_mappings(
    expected: dict[str, dict[str, str]],
    actual: dict[str, dict[str, str]],
) -> list[str]:
    """返回两份映射的语义差异（忽略键顺序与 JSON 空白）；空列表表示一致。"""
    differences: list[str] = []
    expected_tables, actual_tables = set(expected), set(actual)
    for table in sorted(expected_tables - actual_tables):
        differences.append(
            f"缺少表 {table}（期望 --table_name="
            f"{expected[table].get('--table_name')!r}）"
        )
    for table in sorted(actual_tables - expected_tables):
        differences.append(
            f"多出表 {table}（生成 --table_name="
            f"{actual[table].get('--table_name')!r}）"
        )
    for table in sorted(expected_tables & actual_tables):
        expected_entry, actual_entry = expected[table], actual[table]
        expected_name = expected_entry.get("--table_name")
        actual_name = actual_entry.get("--table_name")
        if expected_name != actual_name:
            differences.append(
                f"表 {table} 的表名不同：期望 {expected_name!r}，"
                f"生成 {actual_name!r}"
            )
        expected_columns = {
            key: value for key, value in expected_entry.items()
            if key != "--table_name"
        }
        actual_columns = {
            key: value for key, value in actual_entry.items()
            if key != "--table_name"
        }
        for column in sorted(expected_columns.keys() - actual_columns.keys()):
            differences.append(
                f"表 {table}（{expected_name}）缺少列 {column}"
                f"（期望列名 {expected_columns[column]!r}）"
            )
        for column in sorted(actual_columns.keys() - expected_columns.keys()):
            differences.append(
                f"表 {table}（{actual_name}）多出列 {column}"
                f"（生成列名 {actual_columns[column]!r}）"
            )
        for column in sorted(expected_columns.keys() & actual_columns.keys()):
            if expected_columns[column] != actual_columns[column]:
                differences.append(
                    f"表 {table}（{expected_name}）列 {column} 的列名不同："
                    f"期望 {expected_columns[column]!r}，"
                    f"生成 {actual_columns[column]!r}"
                )
    return differences


def missing_required_tables(
    mapping: dict[str, dict[str, str]],
    required_tables: Iterable[str] = (),
) -> list[str]:
    """返回映射中缺失的必需表名（按 ``required_tables`` 的顺序）。"""
    names = {
        entry.get(TABLE_NAME_KEY)
        for entry in mapping.values()
        if isinstance(entry, dict)
    }
    return [name for name in required_tables if name not in names]


def validate_mapping(
    mapping: dict[str, dict[str, str]],
    *,
    required_tables: Iterable[str] = (),
) -> None:
    """校验 rainbow 映射结构、名称唯一性与必需表覆盖；失败抛 :class:`RainbowError`。

    ``required_tables`` 传入必需的表名集合（例如
    ``pcr_data.database.REQUIRED_DATABASE_SCHEMA`` 的键），会检查映射中是否存在
    对应的 ``--table_name``。本函数只读，不写入文件。
    """
    if not isinstance(mapping, dict):
        raise RainbowError("rainbow 映射顶层必须是 JSON 对象")
    if not mapping:
        raise RainbowError("rainbow 映射为空，没有任何表")
    table_names: dict[str, str] = {}
    for table, entry in mapping.items():
        if not isinstance(table, str) or not TABLE_KEY_PATTERN.fullmatch(table):
            raise RainbowError(
                f"表哈希名不合法：{table!r}（应为 v1_ 加 64 位小写十六进制）"
            )
        if not isinstance(entry, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in entry.items()
        ):
            raise RainbowError(f"表 {table} 必须是从列哈希到列名的字符串对象")
        table_name = entry.get(TABLE_NAME_KEY)
        if table_name is None:
            raise RainbowError(f"表 {table} 缺少 --table_name")
        if not table_name:
            raise RainbowError(f"表 {table} 的 --table_name 不能为空")
        if not TABLE_NAME_PATTERN.fullmatch(table_name):
            raise RainbowError(f"表 {table} 的表名 {table_name!r} 不是 snake_case")
        if table_name in table_names:
            raise RainbowError(
                f"表名冲突：{table_name} 同时被 {table_names[table_name]} 与 {table} 使用"
            )
        table_names[table_name] = table
        columns: dict[str, str] = {}
        for key, value in entry.items():
            if key == TABLE_NAME_KEY:
                continue
            if not COLUMN_KEY_PATTERN.fullmatch(key):
                raise RainbowError(
                    f"表 {table}（{table_name}）的列哈希名不合法：{key!r}"
                )
            if not value:
                raise RainbowError(
                    f"表 {table}（{table_name}）的列 {key} 的列名不能为空"
                )
            if value in columns:
                raise RainbowError(
                    f"表 {table}（{table_name}）的列名冲突：{value!r} 同时对应 "
                    f"{columns[value]} 与 {key}"
                )
            columns[value] = key
        if not columns:
            raise RainbowError(f"表 {table}（{table_name}）没有任何列映射")
    missing = missing_required_tables(mapping, required_tables)
    if missing:
        raise RainbowError(
            "缺少必需表："
            + "、".join(missing)
            + "（rainbow 映射可能过旧或不属于官方客户端）"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="decode_rainbow.py",
        description=(
            "从 APK/XAPK/APKS 的 IL2CPP v31 global-metadata.dat 纯静态生成 "
            "rainbow 映射 JSON；不依赖 capstone 或原生反汇编。"
        ),
        epilog=(
            "退出码：0 成功；1 解析或 IO 失败；2 --check-against 语义不一致"
            "（不一致时不写入输出）。"
        ),
    )
    parser.add_argument("package", help="客户端安装包路径（.apk / .xapk / .apks）")
    parser.add_argument(
        "--region",
        required=True,
        choices=REGIONS,
        help="区服：cn（国服）或 tw（台服），决定表名别名与默认输出文件",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="OUTPUT",
        help=(
            "输出 JSON 路径；默认写入仓库 lib/pcr_data/data/rainbow.json（cn）"
            "或 rainbow_tw.json（tw）"
        ),
    )
    parser.add_argument(
        "--check-against",
        metavar="PATH",
        help="生成后与已有 rainbow JSON 做语义对比；不一致则退出码 2 且不写入输出",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        mapping = generate_from_package(args.package, args.region)
    except (RainbowError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_ERROR
    region_label = "国服" if args.region == "cn" else "台服"
    tables, fields = mapping_stats(mapping)
    print(f"已从 metadata 解析出 {region_label} {tables} 张表、{fields} 个字段")
    output = (
        Path(args.output).expanduser()
        if args.output else DEFAULT_OUTPUTS[args.region]
    )
    if args.check_against:
        check_path = Path(args.check_against).expanduser()
        try:
            expected = load_mapping(check_path)
        except (OSError, ValueError) as exc:
            print(
                f"错误：无法读取对照 JSON {check_path}：{exc}", file=sys.stderr
            )
            return EXIT_ERROR
        differences = compare_mappings(expected, mapping)
        if differences:
            print(
                f"校验失败：与 {check_path} 存在 {len(differences)} 处语义差异，"
                "未写入输出：",
                file=sys.stderr,
            )
            for line in differences[:20]:
                print(f"  - {line}", file=sys.stderr)
            if len(differences) > 20:
                print("  ...（仅显示前 20 处差异）", file=sys.stderr)
            return EXIT_MISMATCH
        print(f"校验通过：与 {check_path} 语义一致")
    try:
        write_mapping(output, mapping)
    except OSError as exc:
        print(f"错误：写入 {output} 失败：{exc}", file=sys.stderr)
        return EXIT_ERROR
    print(f"已写入 {output}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())

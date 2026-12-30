"""解码核心（lib/pcr_data/rainbow.py）与其工具薄包装 decode_rainbow.py 的测试。

除最后的集成测试外，全部基于临时构造的 IL2CPP v31 metadata 与 zip 包，
不依赖网络、真实客户端或大文件。真实回归在对应本机安装包不存在时自动跳过。
CLI 与默认输出通过 ``tools/decode_rainbow.py`` 薄包装验证，确保旧入口行为不变。
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "decode_rainbow.py"
META_MEMBER = "assets/bin/Data/Managed/Metadata/global-metadata.dat"
TW_APKS = Path(r"F:\Downloads\PrincessConnect_6.0.1.apks")
CN_APK = Path(r"F:\Downloads\gzlj_12.6.1_20261214_191600_6c3da_039853.apk")


def _load_tool():
    spec = importlib.util.spec_from_file_location("decode_rainbow_tool", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


decode = _load_tool()
RainbowError = decode.RainbowError

_UNSET = object()


def column_hash(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def table_hash(label: str) -> str:
    return "v1_" + hashlib.sha256(label.encode("utf-8")).hexdigest()


def select_literal(table: str, columns: list[str]) -> str:
    projection = ",".join(f"`{column}`" for column in columns)
    return f"SELECT {projection} FROM `{table}`"


def encoded_table(table: str) -> bytes:
    return b"\x80\x86" + table.encode("ascii")


class MetadataBuilder:
    """按 IL2CPP v31 布局拼装测试用 metadata。

    只填写解码器实际读取的字段（类型/字段/方法/参数/默认值/嵌套/字面量/字符串），
    其余字段留 0 或 -1。类型记录布局（v31，88 字节）：

    - ``[0]`` 名称；``[8]`` 字段起点；``[9]`` 方法起点；``[12]`` 嵌套类型起点；
    - ``[16]`` 方法数；``[18]`` 字段数；``[20]`` 嵌套类型数。
    - 方法记录 36 字节：``[0]`` 名称、``[4]`` 参数起点、``[10]`` 参数个数。
    """

    def __init__(self) -> None:
        self._types: list[dict] = []
        self._strings = bytearray(b"\0")
        self._string_offsets: dict[str, int] = {"": 0}
        self._literals: list[str] = []

    def _string(self, value: str) -> int:
        if value not in self._string_offsets:
            self._string_offsets[value] = len(self._strings)
            self._strings += value.encode("utf-8") + b"\0"
        return self._string_offsets[value]

    def add_literal(self, text: str) -> None:
        self._literals.append(text)

    def add_type(
        self,
        name: str,
        *,
        fields: tuple[tuple[str, bytes | None], ...] = (),
        methods: tuple[tuple[str, list[str]], ...] = (),
        nested: list[str] | None = None,
    ) -> int:
        index = len(self._types)
        self._types.append(
            {
                "name": name,
                "fields": list(fields),
                "methods": [(method, list(params)) for method, params in methods],
                "nested": list(nested or []),
            }
        )
        return index

    def index_of(self, name: str) -> int:
        return [item["name"] for item in self._types].index(name)

    def add_master(
        self,
        class_name: str,
        table: str,
        columns: list[str],
        parameters: list[str] | None = None,
        *,
        record_name: str | None = None,
        table_default: bytes | None | object = _UNSET,
        literal: bool = True,
        extra_literals: tuple[str, ...] = (),
        add_ctor: bool = True,
        record_methods: tuple[tuple[str, list[str]], ...] = (),
        nested: list[str] | None = None,
    ) -> int:
        """添加一个 Master* 基类和嵌套记录类，返回基类在 types 中的下标。"""
        record_name = record_name if record_name is not None else class_name[6:]
        methods: list[tuple[str, list[str]]] = []
        if add_ctor:
            assert parameters is not None, "add_ctor=True 时必须提供 parameters"
            methods.append((".ctor", list(parameters)))
        methods.extend((method, list(params)) for method, params in record_methods)
        record_index = self.add_type(record_name, methods=tuple(methods))

        if table_default is _UNSET:
            table_default = encoded_table(table)
        fields: list[tuple[str, bytes | None]] = [("TABLE_NAME", table_default)]
        fields.append(("_db", None))  # 与真实类一样带一个无默认值的字段
        class_index = self.add_type(
            class_name,
            fields=tuple(fields),
            nested=[record_name] if nested is None else list(nested),
        )
        if literal:
            self.add_literal(select_literal(table, columns))
        for text in extra_literals:
            self.add_literal(text)
        assert record_index == class_index - 1
        return class_index

    def build(self) -> bytes:
        type_index: dict[str, int] = {}
        for index, item in enumerate(self._types):
            if item["name"] in type_index:
                raise AssertionError(f"测试 metadata 中类型名重复：{item['name']}")
            type_index[item["name"]] = index

        fields: list[tuple[int, int, int]] = []
        field_starts: list[int] = []
        defaults: list[tuple[int, int, int]] = []
        default_data = bytearray()
        for item in self._types:
            field_starts.append(len(fields))
            for name, default in item["fields"]:
                field_index = len(fields)
                fields.append((self._string(name), 0, 0))
                if default is not None:
                    defaults.append((field_index, 0, len(default_data)))
                    default_data += default

        parameters: list[tuple[int, int, int]] = []
        methods: list[tuple[int, int, int, int, int, int, int, int, int, int, int]] = []
        method_starts: list[int] = []
        for item in self._types:
            method_starts.append(len(methods))
            for name, param_names in item["methods"]:
                parameter_start = len(parameters)
                for param_name in param_names:
                    parameters.append((self._string(param_name), 0, 0))
                methods.append(
                    (
                        self._string(name), 0, 0, 0, parameter_start, -1, 0,
                        0, 0, 0, len(param_names),
                    )
                )

        nested: list[int] = []
        nested_starts: list[int] = []
        for item in self._types:
            if item["nested"]:
                nested_starts.append(len(nested))
                nested.extend(type_index[name] for name in item["nested"])
            else:
                nested_starts.append(-1)

        literal_data = bytearray()
        literal_records: list[tuple[int, int]] = []
        for text in self._literals:
            raw = text.encode("utf-8")
            literal_records.append((len(raw), len(literal_data)))
            literal_data += raw

        type_records = []
        for index, item in enumerate(self._types):
            type_records.append(
                (
                    self._string(item["name"]), 0, 0, 0, 0, 0, 0, 0,
                    field_starts[index], method_starts[index], 0, 0,
                    nested_starts[index], 0, 0, 0,
                    len(item["methods"]), 0, len(item["fields"]), 0,
                    len(item["nested"]), 0, 0, 0,
                    0, 0,
                )
            )

        sections = {
            2: b"".join(struct.pack("<II", *record) for record in literal_records),
            4: bytes(literal_data),
            6: bytes(self._strings),
            12: b"".join(struct.pack("<7i4H", *record) for record in methods),
            16: b"".join(struct.pack("<iii", *record) for record in defaults),
            18: bytes(default_data),
            22: b"".join(struct.pack("<3I", *record) for record in parameters),
            24: b"".join(struct.pack("<IiI", *record) for record in fields),
            32: b"".join(struct.pack("<i", value) for value in nested),
            40: b"".join(struct.pack("<16i8H2I", *record) for record in type_records),
        }
        header = [0] * 64
        header[0] = 0xFAB11BAF
        header[1] = 31
        chunks: list[bytes] = []
        cursor = 256
        for section in range(2, 64, 2):
            blob = sections.get(section, b"")
            header[section] = cursor
            header[section + 1] = len(blob)
            if blob:
                chunks.append(blob)
                cursor += len(blob)
        return struct.pack("<64I", *header) + b"".join(chunks)


def zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def write_zip(path: Path, members: dict[str, bytes]) -> Path:
    path.write_bytes(zip_bytes(members))
    return path


def make_apk(path: Path, metadata: bytes) -> Path:
    return write_zip(path, {META_MEMBER: metadata})


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run(
        [sys.executable, str(TOOL_PATH), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        check=False,
    )


class TestSnake:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("id", "id"),
            ("UserId", "user_id"),
            ("unitId", "unit_id"),
            ("Unit1Dir", "unit1_dir"),
            ("CutIn1", "cut_in1"),
            ("CueName01", "cue_name01"),
            ("Asm4ChoiceData", "asm4_choice_data"),
            ("GoldsetData2", "goldset_data2"),
            ("Rarity6QuestData", "rarity6_quest_data"),
            ("ExUniqueEquipment1", "ex_unique_equipment1"),
            ("IsShowRoom", "is_show_room"),
            ("Unit_Data", "unit_data"),
            ("UnitData", "unit_data"),
        ],
    )
    def test_snake(self, raw: str, expected: str) -> None:
        assert decode.snake(raw) == expected


class TestMetadataParsing:
    def test_parses_sections_and_table_constant(self) -> None:
        table = table_hash("unit-data")
        columns = [column_hash(f"unit-{index}") for index in range(3)]
        builder = MetadataBuilder()
        class_index = builder.add_master(
            "MasterUnitData", table, columns, ["id", "name", "comment"]
        )
        record_index = builder.index_of("UnitData")
        metadata = decode.Metadata(builder.build())

        assert metadata.header[0] == 0xFAB11BAF
        assert metadata.header[1] == 31
        assert len(metadata.types) == 2
        assert metadata.table_constant(class_index) == table
        assert metadata.table_constant(record_index) is None
        assert metadata.queries() == {table: {tuple(columns)}}
        assert metadata.literals == [select_literal(table, columns)]
        assert metadata.string(metadata.types[class_index][0]) == "MasterUnitData"

    def test_table_constant_requires_v1_compressed_default(self) -> None:
        table = table_hash("unit-data")
        columns = [column_hash("id")]
        builder = MetadataBuilder()
        plain = builder.add_master(
            "MasterPlainData", table, columns, ["id"],
            table_default=b"v1_" + b"0" * 64 + b"\0", literal=False,
        )
        compressed_bad = builder.add_master(
            "MasterBadData", table, columns, ["id"],
            table_default=b"\x80\x86" + b"x" * 67, literal=False,
        )
        missing_default = builder.add_master(
            "MasterNoDefault", table, columns, ["id"],
            table_default=None, literal=False,
        )
        good = builder.add_master(
            "MasterGoodData", table, columns, ["id"], literal=False
        )
        metadata = decode.Metadata(builder.build())

        assert metadata.table_constant(plain) is None
        assert metadata.table_constant(compressed_bad) is None
        assert metadata.table_constant(missing_default) is None
        assert metadata.table_constant(good) == table

    def test_queries_only_match_expected_sql(self) -> None:
        table = table_hash("probe")
        columns = [column_hash(f"col-{index}") for index in range(2)]
        builder = MetadataBuilder()
        builder.add_type("Dummy")
        builder.add_literal(select_literal(table, columns))
        # 同一投影重复出现、带尾随 SQL 都归并为同一列列表。
        builder.add_literal(select_literal(table, columns) + " WHERE 1=1")
        # 以下均不应被识别。
        builder.add_literal("select " + select_literal(table, columns)[7:])
        builder.add_literal(" " + select_literal(table, columns))
        builder.add_literal(f"SELECT `abc` FROM `{table}`")
        builder.add_literal(f"SELECT `{columns[0]}` FROM `v1_short`")
        builder.add_literal("UPDATE something SET x = 1")
        metadata = decode.Metadata(builder.build())

        assert metadata.queries() == {table: {tuple(columns)}}


class TestMetadataValidation:
    @staticmethod
    def _base() -> bytearray:
        builder = MetadataBuilder()
        builder.add_master(
            "MasterBaseData", table_hash("base"), [column_hash("id")], ["id"]
        )
        return bytearray(builder.build())

    def test_rejects_wrong_magic(self) -> None:
        data = self._base()
        struct.pack_into("<I", data, 0, 0x12345678)
        with pytest.raises(RainbowError, match="magic"):
            decode.Metadata(bytes(data))

    def test_rejects_unsupported_version(self) -> None:
        data = self._base()
        struct.pack_into("<I", data, 4, 30)
        with pytest.raises(RainbowError, match="版本"):
            decode.Metadata(bytes(data))

    def test_rejects_short_input(self) -> None:
        with pytest.raises(RainbowError, match="过短"):
            decode.Metadata(b"\xaf\x1b\xb1\xfa")

    def test_rejects_section_outside_file(self) -> None:
        data = self._base()
        struct.pack_into("<I", data, 4 * 41, len(data))  # typeDefinitions 段大小
        with pytest.raises(RainbowError, match="超出文件范围"):
            decode.Metadata(bytes(data))


class TestBuildMapping:
    def test_maps_columns_in_projection_order_and_skips_isnull(self) -> None:
        unit_table = table_hash("unit")
        unit_columns = [
            column_hash("unit-id"),
            column_hash("unit-name"),
            column_hash("unit-comment"),
        ]
        world_table = table_hash("world")
        world_columns = [column_hash("world-id")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterUnitData", unit_table, unit_columns,
            ["unitId", "unitNameIsNull", "unitName", "comment"],
        )
        builder.add_master(
            "MasterWorldData", world_table, world_columns, ["worldId"]
        )
        mapping = decode.build_mapping(builder.build(), "tw")

        assert list(mapping) == [unit_table, world_table]
        assert list(mapping[unit_table]) == [*unit_columns, "--table_name"]
        assert mapping[unit_table] == {
            unit_columns[0]: "unit_id",
            unit_columns[1]: "unit_name",
            unit_columns[2]: "comment",
            "--table_name": "unit_data",
        }
        assert mapping[world_table] == {
            world_columns[0]: "world_id",
            "--table_name": "world_data",
        }
        assert decode.mapping_stats(mapping) == (2, 4)

    def test_uses_longest_projection(self) -> None:
        table = table_hash("longest")
        long_columns = [column_hash(f"long-{index}") for index in range(3)]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterLongData", table, long_columns, ["a", "b", "c"],
            extra_literals=(
                select_literal(table, long_columns[:2]),
                select_literal(table, long_columns[:1]),
            ),
        )
        mapping = decode.build_mapping(builder.build(), "tw")

        assert list(mapping[table]) == [*long_columns, "--table_name"]
        assert list(mapping[table].values()) == ["a", "b", "c", "long_data"]

    def test_select_literal_with_trailing_sql(self) -> None:
        table = table_hash("trailing")
        columns = [column_hash("x"), column_hash("y")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterTrailData", table, columns, ["x", "y"], literal=False
        )
        builder.add_literal(select_literal(table, columns) + " WHERE id = ?")
        mapping = decode.build_mapping(builder.build(), "tw")

        assert list(mapping[table]) == [*columns, "--table_name"]

    def test_equal_length_projections_fail(self) -> None:
        table = table_hash("ambiguous")
        columns = [column_hash("a"), column_hash("b")]
        other_columns = [column_hash("c"), column_hash("d")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterAmbigData", table, columns, ["a", "b"],
            extra_literals=(select_literal(table, other_columns),),
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterAmbigData" in message
        assert "等长的 SELECT 投影" in message

    def test_ctor_with_matching_filtered_parameter_count_wins(self) -> None:
        table = table_hash("ctor-pick")
        columns = [column_hash(f"c{index}") for index in range(3)]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterPickData", table, columns, add_ctor=False,
            record_methods=(
                (".ctor", ["x", "y"]),
                (".ctor", ["a", "bIsNull", "b", "c"]),
                ("OtherMethod", ["z"]),
            ),
        )
        mapping = decode.build_mapping(builder.build(), "tw")

        assert mapping[table] == {
            columns[0]: "a",
            columns[1]: "b",
            columns[2]: "c",
            "--table_name": "pick_data",
        }

    def test_multiple_matching_ctors_fail(self) -> None:
        table = table_hash("ctor-twice")
        columns = [column_hash("a"), column_hash("b")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterTwiceData", table, columns, add_ctor=False,
            record_methods=((".ctor", ["a", "b"]), (".ctor", ["c", "d"])),
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterTwiceData" in message
        assert "无法唯一确定" in message

    def test_no_matching_ctor_fails(self) -> None:
        table = table_hash("ctor-none")
        columns = [column_hash("a"), column_hash("b")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterNoCtorData", table, columns, add_ctor=False,
            record_methods=((".ctor", ["onlyOne"]),),
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterNoCtorData" in message
        assert "均不等于 SELECT 投影列数 2" in message

    def test_missing_record_class_fails(self) -> None:
        table = table_hash("no-record")
        columns = [column_hash("a")]
        builder = MetadataBuilder()
        builder.add_master("MasterLonelyData", table, columns, ["a"], nested=[])
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterLonelyData" in message
        assert "LonelyData" in message

        # 有嵌套类型但名字不匹配记录类名，同样失败。
        builder = MetadataBuilder()
        builder.add_type("UnrelatedType")
        builder.add_master(
            "MasterLonelyData", table, columns, ["a"], nested=["UnrelatedType"]
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "找不到嵌套记录类 LonelyData" in message

    def test_record_without_ctor_fails(self) -> None:
        table = table_hash("no-ctor")
        columns = [column_hash("a")]
        builder = MetadataBuilder()
        builder.add_master("MasterEmptyData", table, columns, add_ctor=False)
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterEmptyData" in message
        assert "没有 .ctor" in message

    def test_missing_projection_fails(self) -> None:
        table = table_hash("no-select")
        columns = [column_hash("a")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterNoSelectData", table, columns, ["a"], literal=False
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterNoSelectData" in message
        assert "SELECT" in message

    def test_non_master_table_type_fails(self) -> None:
        table = table_hash("odd")
        columns = [column_hash("a")]
        builder = MetadataBuilder()
        builder.add_type(
            "OddType", fields=(("TABLE_NAME", encoded_table(table)),)
        )
        builder.add_literal(select_literal(table, columns))
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "OddType" in message
        assert "Master*" in message

    def test_mixed_failures_are_reported_together(self) -> None:
        good_table = table_hash("good")
        good_columns = [column_hash("good-id")]
        bad_one = table_hash("bad-one")
        bad_two = table_hash("bad-two")
        columns = [column_hash("bad-col")]
        builder = MetadataBuilder()
        builder.add_master("MasterGoodData", good_table, good_columns, ["id"])
        builder.add_master("MasterBadOne", bad_one, columns, add_ctor=False)
        builder.add_master(
            "MasterBadTwo", bad_two, columns, add_ctor=False, literal=False
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert message.startswith("2 张表未能可靠解析")
        for token in (bad_one, bad_two, "MasterBadOne", "MasterBadTwo"):
            assert token in message
        assert good_table not in message

    def test_no_tables_fails(self) -> None:
        builder = MetadataBuilder()
        builder.add_type("Something")
        with pytest.raises(RainbowError, match="没有从 metadata 中解析到任何表"):
            decode.build_mapping(builder.build(), "tw")

    def test_duplicate_table_constant_fails(self) -> None:
        table = table_hash("duplicate")
        columns = [column_hash("id")]
        builder = MetadataBuilder()
        builder.add_master("MasterAlpha", table, columns, ["id"])
        builder.add_master(
            "MasterBeta", table, columns, ["id"], literal=False
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert "重复的表常量" in message
        assert table in message
        assert "MasterAlpha" in message
        assert "MasterBeta" in message

    def test_table_name_collision_after_snake_fails(self) -> None:
        first_table = table_hash("unit-a")
        second_table = table_hash("unit-b")
        columns = [column_hash("id")]
        builder = MetadataBuilder()
        builder.add_master("MasterUnitData", first_table, columns, ["id"])
        builder.add_master("MasterUnit_Data", second_table, columns, ["id"])
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert "标准化后的表名重复" in message
        assert "unit_data" in message
        assert "MasterUnitData" in message
        assert "MasterUnit_Data" in message


class TestAliases:
    def test_columns_and_tables_use_verified_aliases(self) -> None:
        album_table = table_hash("album-voice")
        album_columns = [column_hash("album-cue"), column_hash("album-sheet")]
        asm_table = table_hash("asm4")
        asm_columns = [column_hash("asm-id")]
        unit_table = table_hash("unit")
        unit_columns = [column_hash(f"unit-{index}") for index in range(3)]
        gold_table = table_hash("gold")
        gold_columns = [column_hash("gold-user-jewel")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterAlbumVoiceList", album_table, album_columns,
            ["CueName", "CueSheetName"],
        )
        builder.add_master("MasterAsm4ChoiceData", asm_table, asm_columns, ["Id"])
        builder.add_master(
            "MasterUnitData", unit_table, unit_columns,
            ["AtkCastTime", "CutIn1", "CutIn2"],
        )
        builder.add_master(
            "MasterGoldsetData2", gold_table, gold_columns, ["UserJewelCount"]
        )
        mapping = decode.build_mapping(builder.build(), "tw")

        assert mapping[album_table] == {
            album_columns[0]: "voice_id",
            album_columns[1]: "sheet_id",
            "--table_name": "album_voice_list",
        }
        assert mapping[asm_table] == {
            asm_columns[0]: "id",
            "--table_name": "asm_4_choice_data",
        }
        assert mapping[unit_table] == {
            unit_columns[0]: "normal_atk_cast_time",
            unit_columns[1]: "cutin_1",
            unit_columns[2]: "cutin_2",
            "--table_name": "unit_data",
        }
        assert mapping[gold_table] == {
            gold_columns[0]: "use_jewel_count",
            "--table_name": "goldset_data_2",
        }

    def test_aliases_are_scoped_to_their_class(self) -> None:
        table = table_hash("scope")
        columns = [column_hash("a"), column_hash("b")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterScopeData", table, columns, ["Attack", "CueName"]
        )
        mapping = decode.build_mapping(builder.build(), "tw")

        assert mapping[table] == {
            columns[0]: "attack",
            columns[1]: "cue_name",
            "--table_name": "scope_data",
        }

    def test_ex_unique_equipment_alias_only_for_cn(self) -> None:
        table = table_hash("ex-unique")
        columns = [column_hash("ex-id")]
        builder = MetadataBuilder()
        builder.add_master("MasterExUniqueEquipment1", table, columns, ["id"])
        data = builder.build()

        tw = decode.build_mapping(data, "tw")
        cn = decode.build_mapping(data, "cn")

        assert tw[table]["--table_name"] == "ex_unique_equipment1"
        assert cn[table]["--table_name"] == "ex_unique_equipment_1"
        assert tw[table][columns[0]] == cn[table][columns[0]] == "id"

    def test_unknown_region_is_rejected(self) -> None:
        builder = MetadataBuilder()
        builder.add_master(
            "MasterRegionData", table_hash("region"), [column_hash("id")], ["id"]
        )
        with pytest.raises(RainbowError, match="未知区服"):
            decode.build_mapping(builder.build(), "jp")

    def test_snake_case_column_collision_fails_before_alias(self) -> None:
        table = table_hash("snake-collision")
        columns = [column_hash("a"), column_hash("b")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterCollisionData", table, columns, ["FooBar", "fooBar"]
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert table in message
        assert "MasterCollisionData" in message
        assert "snake_case 后列名冲突" in message
        assert "foo_bar" in message

    def test_alias_column_collision_fails(self) -> None:
        table = table_hash("alias-collision")
        columns = [column_hash("a"), column_hash("b")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterAlbumVoiceList", table, columns, ["CueName", "voiceId"]
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert "MasterAlbumVoiceList" in message
        assert table in message
        assert "套用别名后的列名冲突" in message
        assert "voice_id" in message

    def test_table_name_collision_after_alias_fails(self) -> None:
        alias_table = table_hash("asm-alias")
        plain_table = table_hash("asm-plain")
        columns = [column_hash("id")]
        builder = MetadataBuilder()
        builder.add_master("MasterAsm4ChoiceData", alias_table, columns, ["id"])
        builder.add_master(
            "MasterAsm_4_ChoiceData", plain_table, columns, ["id"]
        )
        with pytest.raises(RainbowError) as excinfo:
            decode.build_mapping(builder.build(), "tw")
        message = str(excinfo.value)
        assert "套用别名后的表名冲突" in message
        assert "asm_4_choice_data" in message
        assert "MasterAsm4ChoiceData" in message
        assert "MasterAsm_4_ChoiceData" in message


class TestLoadPackage:
    def test_direct_apk(self, tmp_path: Path) -> None:
        metadata = b"metadata-bytes"
        apk = make_apk(tmp_path / "client.apk", metadata)
        assert decode.load_package(apk) == metadata

    @pytest.mark.parametrize("suffix", [".xapk", ".apks"])
    def test_nested_split_packages(self, tmp_path: Path, suffix: str) -> None:
        metadata = b"real-metadata"
        outer = write_zip(
            tmp_path / f"client{suffix}",
            {
                "manifest.json": b"{}",
                "base.apk": zip_bytes({META_MEMBER: metadata}),
                "split_config.arm64_v8a.apk": zip_bytes(
                    {"lib/arm64-v8a/libil2cpp.so": b"ELF"}
                ),
            },
        )
        assert decode.load_package(outer) == metadata

    def test_identical_metadata_in_multiple_members_is_accepted(
        self, tmp_path: Path
    ) -> None:
        metadata = b"same"
        apk = write_zip(
            tmp_path / "multi.apk",
            {
                META_MEMBER: metadata,
                "assets/other/global-metadata.dat": metadata,
            },
        )
        assert decode.load_package(apk) == metadata

    def test_conflicting_metadata_rejected(self, tmp_path: Path) -> None:
        apk = write_zip(
            tmp_path / "conflict.xapk",
            {
                "base.apk": zip_bytes({META_MEMBER: b"one"}),
                "split.apk": zip_bytes({META_MEMBER: b"two"}),
            },
        )
        with pytest.raises(RainbowError, match="多个不同的 global-metadata.dat"):
            decode.load_package(apk)

    def test_missing_metadata(self, tmp_path: Path) -> None:
        apk = write_zip(
            tmp_path / "empty.apk", {"AndroidManifest.xml": b"<manifest/>"}
        )
        with pytest.raises(RainbowError, match="未找到 global-metadata.dat"):
            decode.load_package(apk)

    def test_not_a_zip(self, tmp_path: Path) -> None:
        path = tmp_path / "broken.apk"
        path.write_bytes(b"not a zip")
        with pytest.raises(RainbowError, match="无法以 ZIP 打开安装包"):
            decode.load_package(path)

    def test_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(RainbowError, match="不存在或不是文件"):
            decode.load_package(tmp_path / "nope.apk")

    def test_direct_metadata_file(self, tmp_path: Path) -> None:
        path = tmp_path / "global-metadata.dat"
        path.write_bytes(b"raw-metadata")
        assert decode.load_package(path) == b"raw-metadata"


class TestWriteAndCompare:
    def test_write_mapping_is_utf8_structured_and_has_no_temp_leftovers(
        self, tmp_path: Path
    ) -> None:
        mapping = {"v1_x": {"col": "名称", "--table_name": "表"}}
        output = tmp_path / "out" / "rainbow.json"
        decode.write_mapping(output, mapping)

        raw = output.read_text(encoding="utf-8")
        assert "名称" in raw
        assert raw.endswith("\n")
        assert '\n    "v1_x": {\n' in raw
        assert '\n        "--table_name": "表"\n' in raw
        assert json.loads(raw) == mapping
        assert list(output.parent.glob("*.tmp")) == []

    def test_write_mapping_failure_keeps_existing_file(
        self, tmp_path: Path
    ) -> None:
        output = tmp_path / "rainbow.json"
        output.write_text("OLD CONTENT", encoding="utf-8")
        with pytest.raises(TypeError):
            decode.write_mapping(output, {"v1_x": {"col": object()}})
        assert output.read_text(encoding="utf-8") == "OLD CONTENT"
        assert list(tmp_path.glob("*.tmp")) == []

    def test_compare_mappings_ignores_order_and_reports_differences(self) -> None:
        expected = {
            "t1": {"a": "id", "b": "name", "--table_name": "one"},
            "t2": {"c": "x", "--table_name": "two"},
        }
        reordered = {
            "t2": {"--table_name": "two", "c": "x"},
            "t1": {"--table_name": "one", "b": "name", "a": "id"},
        }
        assert decode.compare_mappings(expected, reordered) == []

        actual = {
            "t1": {
                "a": "id", "b": "renamed", "d": "extra", "--table_name": "one"
            },
            "t3": {"e": "y", "--table_name": "three"},
        }
        differences = decode.compare_mappings(expected, actual)
        assert any("缺少表 t2" in line for line in differences)
        assert any("多出表 t3" in line for line in differences)
        assert any(
            "列 b" in line and "name" in line and "renamed" in line
            for line in differences
        )
        assert any("多出列 d" in line and "extra" in line for line in differences)

        renamed_table = {
            "t1": {"a": "id", "b": "name", "--table_name": "uno"},
            "t2": {"c": "x", "z": "zzz", "--table_name": "two"},
        }
        differences = decode.compare_mappings(expected, renamed_table)
        assert any("表 t1 的表名不同" in line for line in differences)
        assert any("多出列 z" in line for line in differences)

        missing_column = {
            "t1": {"a": "id", "--table_name": "one"},
            "t2": {"c": "x", "--table_name": "two"},
        }
        differences = decode.compare_mappings(expected, missing_column)
        assert any("缺少列 b" in line for line in differences)

    def test_load_mapping_rejects_bad_structure(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.json"
        path.write_text(json.dumps({"t": {"a": 1}}), encoding="utf-8")
        with pytest.raises(ValueError):
            decode.load_mapping(path)
        path.write_text(json.dumps({"t": {"a": "x"}}), encoding="utf-8")
        with pytest.raises(ValueError, match="--table_name"):
            decode.load_mapping(path)
        path.write_text("[]", encoding="utf-8")
        with pytest.raises(ValueError, match="顶层"):
            decode.load_mapping(path)


class TestCli:
    def test_default_outputs_follow_region(self) -> None:
        assert decode.DEFAULT_OUTPUTS["cn"] == (
            ROOT / "lib" / "pcr_data" / "data" / "rainbow.json"
        )
        assert decode.DEFAULT_OUTPUTS["tw"] == (
            ROOT / "lib" / "pcr_data" / "data" / "rainbow_tw.json"
        )

    @staticmethod
    def _cli_metadata() -> bytes:
        builder = MetadataBuilder()
        first_table = table_hash("cli-one")
        first_columns = [column_hash("cli-one-a"), column_hash("cli-one-b")]
        second_table = table_hash("cli-two")
        second_columns = [column_hash("cli-two-a")]
        builder.add_master(
            "MasterCliOneData", first_table, first_columns,
            ["firstId", "secondName"],
        )
        builder.add_master(
            "MasterCliTwoData", second_table, second_columns, ["itemId"]
        )
        return builder.build()

    def test_generates_json_and_checks_against_itself(
        self, tmp_path: Path
    ) -> None:
        metadata = self._cli_metadata()
        apk = make_apk(tmp_path / "client.apk", metadata)
        output = tmp_path / "nested" / "rainbow_tw.json"

        result = run_cli(
            str(apk), "--region", "tw", "-o", str(output), cwd=tmp_path
        )

        assert result.returncode == 0, result.stderr
        expected = decode.build_mapping(metadata, "tw")
        assert json.loads(output.read_text(encoding="utf-8")) == expected
        assert "台服" in result.stdout
        assert "2 张表、3 个字段" in result.stdout
        assert str(output) in result.stdout

        checked = run_cli(
            str(apk), "--region", "tw",
            "-o", str(tmp_path / "again.json"),
            "--check-against", str(output),
            cwd=tmp_path,
        )
        assert checked.returncode == 0, checked.stderr
        assert "校验通过" in checked.stdout
        assert "语义一致" in checked.stdout
        assert json.loads(
            (tmp_path / "again.json").read_text(encoding="utf-8")
        ) == expected

    def test_check_against_mismatch_is_nonzero_and_keeps_output(
        self, tmp_path: Path
    ) -> None:
        metadata = self._cli_metadata()
        apk = make_apk(tmp_path / "client.apk", metadata)
        expected = decode.build_mapping(metadata, "tw")
        wrong = json.loads(json.dumps(expected))
        first_table = next(iter(wrong))
        wrong[first_table]["--table_name"] = "definitely_wrong"
        check_path = tmp_path / "expected.json"
        check_path.write_text(
            json.dumps(wrong, ensure_ascii=False), encoding="utf-8"
        )
        output = tmp_path / "rainbow.json"
        output.write_text("OLD OUTPUT", encoding="utf-8")

        result = run_cli(
            str(apk), "--region", "tw", "-o", str(output),
            "--check-against", str(check_path), cwd=tmp_path,
        )

        assert result.returncode == 2
        assert output.read_text(encoding="utf-8") == "OLD OUTPUT"
        assert "校验失败" in result.stderr
        assert "未写入输出" in result.stderr
        assert "definitely_wrong" in result.stderr
        assert "2 张表、3 个字段" in result.stdout

    def test_generation_failure_is_nonzero_and_keeps_output(
        self, tmp_path: Path
    ) -> None:
        table = table_hash("bad")
        columns = [column_hash("bad-id")]
        builder = MetadataBuilder()
        builder.add_master(
            "MasterBadData", table, columns, ["id"], add_ctor=False
        )
        apk = make_apk(tmp_path / "bad.apk", builder.build())
        output = tmp_path / "existing.json"
        output.write_text("KEEP ME", encoding="utf-8")

        result = run_cli(
            str(apk), "--region", "tw", "-o", str(output), cwd=tmp_path
        )

        assert result.returncode == 1
        assert output.read_text(encoding="utf-8") == "KEEP ME"
        assert "错误" in result.stderr
        assert table in result.stderr
        assert "MasterBadData" in result.stderr
        assert "没有 .ctor" in result.stderr

    def test_package_without_metadata_reports_clear_error(
        self, tmp_path: Path
    ) -> None:
        apk = write_zip(
            tmp_path / "empty.apk", {"AndroidManifest.xml": b"x"}
        )
        output = tmp_path / "out.json"

        result = run_cli(
            str(apk), "--region", "cn", "-o", str(output), cwd=tmp_path
        )

        assert result.returncode == 1
        assert "global-metadata.dat" in result.stderr
        assert not output.exists()

    def test_region_is_required(self, tmp_path: Path) -> None:
        apk = make_apk(tmp_path / "client.apk", b"x")
        result = run_cli(str(apk), cwd=tmp_path)
        assert result.returncode == 2
        assert "--region" in result.stderr


@pytest.mark.skipif(
    not TW_APKS.is_file(), reason="需要本地台服 6.0.1 APKS 做真实回归"
)
def test_integration_tw_matches_repository_json() -> None:
    mapping = decode.generate_from_package(TW_APKS, "tw")
    expected = decode.load_mapping(decode.DEFAULT_OUTPUTS["tw"])
    assert mapping == expected
    assert decode.mapping_stats(mapping) == decode.mapping_stats(expected)


@pytest.mark.skipif(
    not CN_APK.is_file(), reason="需要本地国服 12.6.1 APK 做真实回归"
)
def test_integration_cn_matches_repository_json() -> None:
    mapping = decode.generate_from_package(CN_APK, "cn")
    expected = decode.load_mapping(decode.DEFAULT_OUTPUTS["cn"])
    assert mapping == expected
    assert decode.mapping_stats(mapping) == decode.mapping_stats(expected)


class TestPackageModule:
    """解码核心只有一份：tools 薄包装与 pcr_data.rainbow 行为一致。"""

    def test_package_module_exposes_same_defaults(self) -> None:
        from pcr_data import rainbow as package

        assert package.DEFAULT_OUTPUTS == decode.DEFAULT_OUTPUTS
        assert package.DEFAULT_OUTPUTS["cn"] == (
            ROOT / "lib" / "pcr_data" / "data" / "rainbow.json"
        )
        assert package.DEFAULT_OUTPUTS["tw"] == (
            ROOT / "lib" / "pcr_data" / "data" / "rainbow_tw.json"
        )

    def test_package_module_and_tool_generate_same_mapping(
        self, tmp_path: Path
    ) -> None:
        from pcr_data import rainbow as package

        builder = MetadataBuilder()
        table = table_hash("package-module")
        columns = [column_hash("package-module-id")]
        builder.add_master(
            "MasterPackageModuleData", table, columns, ["itemId"]
        )
        metadata = builder.build()
        apk = make_apk(tmp_path / "client.apk", metadata)

        expected = package.build_mapping(metadata, "tw")
        assert decode.build_mapping(metadata, "tw") == expected
        assert package.generate_from_package(apk, "tw") == expected
        assert decode.generate_from_package(apk, "tw") == expected

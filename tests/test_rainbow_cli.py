"""``python -m pcr_data rainbow ...`` 与包内 rainbow 解码核心的测试。

全部使用临时构造的 IL2CPP v31 metadata 与仓库自带 rainbow 文件，不依赖网络或
真实客户端安装包。覆盖 generate/install/check、备份与失败回滚、来源优先级、
状态文本，以及直接运行 ``lib/pcr_data/rainbow.py`` 和
``tools/decode_rainbow.py`` 薄包装的兼容性。
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from pcr_data import cli as cli_module
from pcr_data import rainbow as rainbow_module
from pcr_data.database import REQUIRED_DATABASE_SCHEMA
from pcr_data.rainbow import (
    RainbowError,
    build_mapping,
    load_mapping,
    mapping_stats,
    validate_mapping,
)
from pcr_data.regions import bundled_rainbow_path

ROOT = Path(__file__).resolve().parents[1]
RAINBOW_MODULE = ROOT / "lib" / "pcr_data" / "rainbow.py"
TOOL_PATH = ROOT / "tools" / "decode_rainbow.py"
REPO_CN = ROOT / "lib" / "pcr_data" / "data" / "rainbow.json"
REPO_TW = ROOT / "lib" / "pcr_data" / "data" / "rainbow_tw.json"
META_MEMBER = "assets/bin/Data/Managed/Metadata/global-metadata.dat"

_UNSET = object()


@pytest.fixture(autouse=True)
def _clear_rainbow_env(monkeypatch):
    monkeypatch.delenv("PCR_DATA_RAINBOW", raising=False)


# ---------------------------------------------------------------------------
# 合成 metadata 的工具（与 tests/test_rainbow_decode.py 中的辅助类一致）
# ---------------------------------------------------------------------------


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
    """按 IL2CPP v31 布局拼装测试用 metadata（只填解码器读取的字段）。"""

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
        fields.append(("_db", None))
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


def make_apk(path: Path, metadata: bytes) -> Path:
    path.write_bytes(zip_bytes({META_MEMBER: metadata}))
    return path


def master_class_name(table_name: str) -> str:
    return "Master" + "".join(part.capitalize() for part in table_name.split("_"))


def build_metadata(table_names, *, extra: bool = False, broken: bool = False) -> bytes:
    """为每张表生成一个可解码的 Master* 类型（1 列）。"""
    builder = MetadataBuilder()
    for table_name in table_names:
        builder.add_master(
            master_class_name(table_name),
            table_hash(table_name),
            [column_hash(f"{table_name}-col")],
            ["itemId"],
        )
    if extra:
        builder.add_master(
            "MasterExtraData",
            table_hash("extra-table"),
            [column_hash("extra-col")],
            ["extraId"],
        )
    if broken:
        builder.add_master(
            "MasterBrokenData",
            table_hash("broken-table"),
            [column_hash("broken-col")],
            ["brokenId"],
            add_ctor=False,
        )
    return builder.build()


def valid_mapping() -> dict[str, dict[str, str]]:
    """直接构造一份满足必需表覆盖的 rainbow 映射。"""
    return {
        table_hash(name): {
            column_hash(f"{name}-col"): "item_id",
            "--table_name": name,
        }
        for name in REQUIRED_DATABASE_SCHEMA
    }


def backup_of(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def run_cli(capsys, *argv: str):
    code = cli_module.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def subprocess_env() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "PCR_DATA_RAINBOW")
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


# ---------------------------------------------------------------------------
# generate
# ---------------------------------------------------------------------------


def test_generate_cn_writes_region_default_target(tmp_path, capsys):
    metadata = build_metadata(list(REQUIRED_DATABASE_SCHEMA))
    apk = make_apk(tmp_path / "client.apk", metadata)
    data_dir = tmp_path / "data"

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "generate", str(apk)
    )

    assert code == 0, err
    target = data_dir / "rainbow.json"
    assert target.is_file()
    assert load_mapping(target) == build_mapping(metadata, "cn")
    assert mapping_stats(load_mapping(target)) == (
        len(REQUIRED_DATABASE_SCHEMA),
        len(REQUIRED_DATABASE_SCHEMA),
    )
    assert str(target) in out
    assert f"{len(REQUIRED_DATABASE_SCHEMA)} 张表" in out
    assert "未创建备份" in out
    assert not backup_of(target).exists()
    assert list(data_dir.rglob("*.tmp")) == []


def test_generate_tw_writes_region_subdirectory(tmp_path, capsys):
    metadata = build_metadata(list(REQUIRED_DATABASE_SCHEMA))
    apk = make_apk(tmp_path / "client.apk", metadata)
    data_dir = tmp_path / "data"

    code, out, err = run_cli(
        capsys,
        "--data-dir",
        str(data_dir),
        "--region",
        "tw",
        "rainbow",
        "generate",
        str(apk),
    )

    assert code == 0, err
    target = data_dir / "tw" / "rainbow.json"
    assert target.is_file()
    assert not (data_dir / "rainbow.json").exists()
    assert load_mapping(target) == build_mapping(metadata, "tw")
    assert "台服" in out
    assert str(target) in out


def test_generate_custom_output_backs_up_existing_file(tmp_path, capsys):
    metadata = build_metadata(list(REQUIRED_DATABASE_SCHEMA))
    apk = make_apk(tmp_path / "client.apk", metadata)
    data_dir = tmp_path / "data"
    custom = tmp_path / "out" / "rainbow.json"
    custom.parent.mkdir(parents=True)
    custom.write_text("OLD CONTENT", encoding="utf-8")

    code, out, err = run_cli(
        capsys,
        "--data-dir",
        str(data_dir),
        "rainbow",
        "generate",
        str(apk),
        "-o",
        str(custom),
    )

    assert code == 0, err
    assert load_mapping(custom) == build_mapping(metadata, "cn")
    assert backup_of(custom).read_text(encoding="utf-8") == "OLD CONTENT"
    assert str(custom) in out
    assert str(backup_of(custom)) in out
    assert "已备份原文件" in out
    # -o 时默认目标不应被创建。
    assert not (data_dir / "rainbow.json").exists()
    assert list(custom.parent.glob("*.tmp")) == []


def test_generate_parse_failure_keeps_target_and_creates_no_backup(tmp_path, capsys):
    metadata = build_metadata(list(REQUIRED_DATABASE_SCHEMA), broken=True)
    apk = make_apk(tmp_path / "bad.apk", metadata)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "rainbow.json"
    target.write_text("KEEP ME", encoding="utf-8")

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "generate", str(apk)
    )

    assert code == 1
    assert "MasterBrokenData" in err
    assert target.read_text(encoding="utf-8") == "KEEP ME"
    assert not backup_of(target).exists()
    assert list(data_dir.glob("*.tmp")) == []


def test_generate_rejects_mapping_missing_required_tables(tmp_path, capsys):
    metadata = build_metadata(["extra_table"])
    apk = make_apk(tmp_path / "client.apk", metadata)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "rainbow.json"
    target.write_text("KEEP ME", encoding="utf-8")

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "generate", str(apk)
    )

    assert code == 1
    assert "缺少必需表" in err
    assert "unlock_unit_condition" in err
    assert target.read_text(encoding="utf-8") == "KEEP ME"
    assert not backup_of(target).exists()
    assert list(data_dir.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------


def test_install_repository_mapping_then_backup_previous(tmp_path, capsys):
    data_dir = tmp_path / "data"
    repo_cn = load_mapping(REPO_CN)
    tables, fields = mapping_stats(repo_cn)

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(REPO_CN)
    )

    assert code == 0, err
    target = data_dir / "rainbow.json"
    assert load_mapping(target) == repo_cn
    assert f"{tables} 张表" in out
    assert f"{fields} 个字段" in out
    assert str(target) in out
    assert "未创建备份" in out
    assert not backup_of(target).exists()
    first_install = target.read_bytes()

    repo_tw = load_mapping(REPO_TW)
    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(REPO_TW)
    )

    assert code == 0, err
    assert load_mapping(target) == repo_tw
    backup = backup_of(target)
    assert backup.read_bytes() == first_install
    assert str(backup) in out
    assert "已备份原文件" in out
    assert list(data_dir.glob("*.tmp")) == []


def test_install_backup_can_be_used_to_roll_back(tmp_path, capsys):
    data_dir = tmp_path / "data"
    target = data_dir / "rainbow.json"
    backup = backup_of(target)
    for source in (REPO_CN, REPO_TW):
        code, _out, err = run_cli(
            capsys, "--data-dir", str(data_dir), "rainbow", "install", str(source)
        )
        assert code == 0, err
    assert load_mapping(target) == load_mapping(REPO_TW)
    assert load_mapping(backup) == load_mapping(REPO_CN)

    # 用 .bak 再安装一次即可回到旧映射（同时旧目标又成为新的 .bak）。
    code, _out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(backup)
    )
    assert code == 0, err
    assert load_mapping(target) == load_mapping(REPO_CN)
    assert load_mapping(backup) == load_mapping(REPO_TW)


def test_install_tw_defaults_to_region_subdirectory(tmp_path, capsys):
    data_dir = tmp_path / "data"

    code, out, err = run_cli(
        capsys,
        "--data-dir",
        str(data_dir),
        "--region",
        "tw",
        "rainbow",
        "install",
        str(REPO_TW),
    )

    assert code == 0, err
    target = data_dir / "tw" / "rainbow.json"
    assert target.is_file()
    assert load_mapping(target) == load_mapping(REPO_TW)
    assert not (data_dir / "rainbow.json").exists()


def test_install_custom_output(tmp_path, capsys):
    data_dir = tmp_path / "data"
    custom = tmp_path / "custom" / "community-rainbow.json"

    code, out, err = run_cli(
        capsys,
        "--data-dir",
        str(data_dir),
        "rainbow",
        "install",
        str(REPO_CN),
        "-o",
        str(custom),
    )

    assert code == 0, err
    assert load_mapping(custom) == load_mapping(REPO_CN)
    assert not (data_dir / "rainbow.json").exists()
    assert str(custom) in out


def test_install_rejects_mapping_missing_required_tables(tmp_path, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "rainbow.json"
    target.write_text("KEEP ME", encoding="utf-8")
    repo = load_mapping(REPO_CN)
    partial = {next(iter(repo)): next(iter(repo.values()))}
    source = tmp_path / "partial.json"
    source.write_text(
        json.dumps(partial, ensure_ascii=False), encoding="utf-8"
    )

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(source)
    )

    assert code == 1
    assert "缺少必需表" in err
    assert "unlock_unit_condition" in err
    assert target.read_text(encoding="utf-8") == "KEEP ME"
    assert not backup_of(target).exists()
    assert sorted(path.name for path in data_dir.iterdir()) == ["rainbow.json"]


def test_install_rejects_duplicate_table_names(tmp_path, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "rainbow.json"
    target.write_text("KEEP ME", encoding="utf-8")
    mapping = valid_mapping()
    first_entry = next(iter(mapping.values()))
    duplicate_name = first_entry["--table_name"]
    mapping[table_hash("duplicate-table")] = {
        column_hash("duplicate-col"): "other_id",
        "--table_name": duplicate_name,
    }
    source = tmp_path / "conflict.json"
    source.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(source)
    )

    assert code == 1
    assert "表名冲突" in err
    assert duplicate_name in err
    assert target.read_text(encoding="utf-8") == "KEEP ME"
    assert not backup_of(target).exists()


@pytest.mark.parametrize(
    ("content", "needle"),
    [
        ("{not valid json", "无法读取"),
        ("[]", "顶层"),
        (
            json.dumps({"v1_" + "0" * 64: {"a" * 64: 1}}),
            "字符串",
        ),
        (
            json.dumps({"v1_" + "0" * 64: {"a" * 64: "col"}}),
            "--table_name",
        ),
        (
            json.dumps({"v1_" + "0" * 64: {"--table_name": "lonely"}}),
            "没有任何列",
        ),
    ],
)
def test_install_rejects_malformed_input_without_touching_target(
    tmp_path, capsys, content, needle
):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "rainbow.json"
    target.write_text("KEEP ME", encoding="utf-8")
    source = tmp_path / "bad.json"
    source.write_text(content, encoding="utf-8")

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(source)
    )

    assert code == 1
    assert needle in err
    assert target.read_text(encoding="utf-8") == "KEEP ME"
    assert not backup_of(target).exists()
    assert sorted(path.name for path in data_dir.iterdir()) == ["rainbow.json"]


def test_install_write_failure_keeps_target_and_cleans_temp(
    tmp_path, capsys, monkeypatch
):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    target = data_dir / "rainbow.json"
    target.write_text("OLD TARGET", encoding="utf-8")
    real_replace = os.replace

    def failing_replace(src, dst, *args, **kwargs):
        if Path(dst) == target:
            raise OSError("模拟替换失败")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(rainbow_module.os, "replace", failing_replace)

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "install", str(REPO_CN)
    )

    assert code == 1
    assert "失败" in err
    assert target.read_text(encoding="utf-8") == "OLD TARGET"
    # 备份是旧目标的完整副本；新内容没有发布，临时文件已清理。
    assert backup_of(target).read_text(encoding="utf-8") == "OLD TARGET"
    assert list(data_dir.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("region", "repo"),
    [("cn", REPO_CN), ("tw", REPO_TW)],
)
def test_check_reports_bundled_source_and_stats(tmp_path, capsys, region, repo):
    data_dir = tmp_path / "data"
    tables, fields = mapping_stats(load_mapping(repo))

    code, out, err = run_cli(
        capsys,
        "--data-dir",
        str(data_dir),
        "--region",
        region,
        "rainbow",
        "check",
    )

    assert code == 0, err
    assert str(bundled_rainbow_path(region)) in out
    assert "包内自带" in out
    assert f"表数：{tables}" in out
    assert f"字段数：{fields}" in out
    assert "必需表：齐全" in out
    assert "本地数据库：无" in out


def test_check_prefers_user_file(tmp_path, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    user_rainbow = data_dir / "rainbow.json"
    user_rainbow.write_bytes(REPO_CN.read_bytes())

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "check"
    )

    assert code == 0, err
    assert str(user_rainbow) in out
    assert "用户数据目录" in out
    tables, fields = mapping_stats(load_mapping(REPO_CN))
    assert f"表数：{tables}" in out
    assert f"字段数：{fields}" in out


def test_check_env_override_wins_over_user_file(tmp_path, capsys, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "rainbow.json").write_bytes(REPO_CN.read_bytes())
    custom = tmp_path / "community.json"
    custom.write_bytes(REPO_TW.read_bytes())
    monkeypatch.setenv("PCR_DATA_RAINBOW", str(custom))

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "check"
    )

    assert code == 0, err
    assert str(custom) in out
    assert "PCR_DATA_RAINBOW" in out
    tables, fields = mapping_stats(load_mapping(REPO_TW))
    assert f"表数：{tables}" in out
    assert f"字段数：{fields}" in out


def test_check_missing_mapping_is_error(tmp_path, capsys, monkeypatch):
    custom = tmp_path / "missing.json"
    monkeypatch.setenv("PCR_DATA_RAINBOW", str(custom))

    code, out, err = run_cli(
        capsys, "--data-dir", str(tmp_path / "data"), "rainbow", "check"
    )

    assert code == 1
    assert "不存在" in err
    assert str(custom) in err


def test_check_malformed_mapping_is_error(tmp_path, capsys, monkeypatch):
    custom = tmp_path / "broken.json"
    custom.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setenv("PCR_DATA_RAINBOW", str(custom))

    code, out, err = run_cli(
        capsys, "--data-dir", str(tmp_path / "data"), "rainbow", "check"
    )

    assert code == 1
    assert "无法读取" in err
    assert str(custom) in out


def test_check_reports_missing_required_tables(tmp_path, capsys, monkeypatch):
    partial = {
        next(iter(valid_mapping())): next(iter(valid_mapping().values()))
    }
    custom = tmp_path / "partial.json"
    custom.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("PCR_DATA_RAINBOW", str(custom))

    code, out, err = run_cli(
        capsys, "--data-dir", str(tmp_path / "data"), "rainbow", "check"
    )

    assert code == 1
    assert "必需表：不齐全" in out
    assert "缺少必需表" in err
    assert "unlock_unit_condition" not in out
    assert "unit_data" in err
    assert "表数：1" in out


def test_check_reports_unrestored_hashes_in_latest_cn_database(tmp_path, capsys):
    data_dir = tmp_path / "data"
    db_dir = data_dir / "db"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "202601010000.db"
    hashed_table = "v1_" + "a" * 64
    hashed_column = "b" * 64
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            f'CREATE TABLE "{hashed_table}" ("{hashed_column}" TEXT, "plain" TEXT)'
        )
        connection.execute("CREATE TABLE normal_table (id INTEGER)")
        connection.commit()
    finally:
        connection.close()
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "rainbow", "check"
    )

    assert code == 0, err
    assert "202601010000" in out
    assert "v1_ 表 1 张" in out
    assert "哈希列 1 列" in out
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before
    assert sorted(path.name for path in db_dir.iterdir()) == [db_path.name]


def test_check_supports_tw_eight_digit_database_filenames(tmp_path, capsys):
    data_dir = tmp_path / "data"
    db_dir = data_dir / "tw" / "db"
    db_dir.mkdir(parents=True)
    # 台服数据目录里的 8 位版本文件被采用（表已还原）。
    clean_db = db_dir / "00620001.db"
    connection = sqlite3.connect(clean_db)
    try:
        connection.execute("CREATE TABLE normal_table (id INTEGER)")
        connection.commit()
    finally:
        connection.close()
    # 12 位文件名不属于台服，即使含未还原哈希也应被忽略。
    other_db = db_dir / "202601010000.db"
    connection = sqlite3.connect(other_db)
    try:
        hashed_table = "v1_" + "c" * 64
        hashed_column = "d" * 64
        connection.execute(
            f'CREATE TABLE "{hashed_table}" ("{hashed_column}" TEXT)'
        )
        connection.commit()
    finally:
        connection.close()

    code, out, err = run_cli(
        capsys,
        "--data-dir",
        str(data_dir),
        "--region",
        "tw",
        "rainbow",
        "check",
    )

    assert code == 0, err
    assert "00620001" in out
    assert "202601010000" not in out
    assert "已全部还原" in out
    assert "v1_ 表 1 张" not in out


# ---------------------------------------------------------------------------
# 状态文本与独立的解码核心入口
# ---------------------------------------------------------------------------


def test_status_text_includes_rainbow_path_and_source(tmp_path, capsys):
    data_dir = tmp_path / "data"

    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "status"
    )

    assert code == 0, err
    assert "rainbow 映射" in out
    assert "包内自带" in out
    assert str(bundled_rainbow_path("cn")) in out

    user_rainbow = data_dir / "rainbow.json"
    user_rainbow.write_bytes(REPO_CN.read_bytes())
    code, out, err = run_cli(
        capsys, "--data-dir", str(data_dir), "status"
    )

    assert code == 0, err
    assert str(user_rainbow) in out
    assert "用户数据目录" in out


def test_package_module_runs_as_standalone_script(tmp_path):
    metadata = build_metadata(list(REQUIRED_DATABASE_SCHEMA))
    apk = make_apk(tmp_path / "client.apk", metadata)
    output = tmp_path / "script-out.json"

    completed = subprocess.run(
        [
            sys.executable,
            str(RAINBOW_MODULE),
            str(apk),
            "--region",
            "cn",
            "-o",
            str(output),
        ],
        cwd=str(tmp_path),
        env=subprocess_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert load_mapping(output) == build_mapping(metadata, "cn")
    assert "国服" in completed.stdout
    assert "已写入" in completed.stdout


def test_tools_decoder_wrapper_delegates_to_package_module(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "decode_rainbow_cli_test", TOOL_PATH
    )
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    assert tool.DEFAULT_OUTPUTS["cn"] == REPO_CN
    assert tool.DEFAULT_OUTPUTS["tw"] == REPO_TW
    assert callable(tool.load_package)
    assert callable(tool.generate_from_package)

    metadata = build_metadata(list(REQUIRED_DATABASE_SCHEMA), extra=True)
    apk = make_apk(tmp_path / "client.apk", metadata)
    assert tool.load_package(apk) == metadata
    assert tool.build_mapping(metadata, "cn") == build_mapping(metadata, "cn")

    output = tmp_path / "tool-out.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL_PATH),
            str(apk),
            "--region",
            "tw",
            "-o",
            str(output),
        ],
        cwd=str(tmp_path),
        env=subprocess_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert load_mapping(output) == build_mapping(metadata, "tw")
    assert "台服" in completed.stdout


# ---------------------------------------------------------------------------
# validate_mapping 单元测试
# ---------------------------------------------------------------------------


def test_validate_mapping_accepts_repository_files():
    for path in (REPO_CN, REPO_TW):
        validate_mapping(
            load_mapping(path), required_tables=REQUIRED_DATABASE_SCHEMA
        )


def test_validate_mapping_rejects_duplicate_column_names():
    mapping = valid_mapping()
    entry = mapping[next(iter(mapping))]
    existing_key = next(key for key in entry if key != "--table_name")
    entry["e" * 64] = entry[existing_key]

    with pytest.raises(RainbowError, match="列名冲突"):
        validate_mapping(mapping, required_tables=REQUIRED_DATABASE_SCHEMA)


def test_validate_mapping_reports_missing_required_tables():
    with pytest.raises(RainbowError, match="缺少必需表"):
        validate_mapping(valid_mapping(), required_tables=("not_a_table",))

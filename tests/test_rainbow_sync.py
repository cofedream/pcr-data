"""tools/rainbow_sync.py 的单元测试与本地集成测试。

全部基于临时构造的 IL2CPP v31 metadata / APK / XAPK / APKS 与可注入的
FakeHttp（不访问真实网络、不需要真实大安装包）。真实安装包回归放在文件末尾，
对应文件不存在时自动跳过。

MetadataBuilder 与 tests/test_rainbow_decode.py 中的同名辅助类保持一致，
这里保留一份独立实现，避免测试之间互相 import。
"""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "rainbow_sync.py"
DECODER_PATH = ROOT / "tools" / "decode_rainbow.py"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "rainbow-auto.yml"
META_MEMBER = "assets/bin/Data/Managed/Metadata/global-metadata.dat"
REPO_CN = ROOT / "lib" / "pcr_data" / "data" / "rainbow.json"
REPO_TW = ROOT / "lib" / "pcr_data" / "data" / "rainbow_tw.json"
TW_APKS = Path(r"F:\Downloads\PrincessConnect_6.0.1.apks")
CN_APK = Path(r"F:\Downloads\gzlj_12.6.1_20261214_191600_6c3da_039853.apk")

APK_URL = "https://pkg.example.test/games/gzlj_12.6.1_20261214_191600_6c3da_039853.apk"
NEW_APK_URL = "https://pkg.example.test/games/gzlj_12.7.0_20270105_101010_abcde_040000.apk"
TW_URL = "https://example.test/tw/PrincessConnect_6.0.1.apks"
OTHER_URL = "https://mirror.example.test/cn/gzlj_12.6.1_20261214_191600_6c3da_039853.apk"

UNSET = object()


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses 等依赖 sys.modules[cls.__module__]，加载前先注册。
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


sync = _load_module("rainbow_sync_under_test", TOOL_PATH)
decode = _load_module("decode_rainbow_for_sync_tests", DECODER_PATH)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """隔离宿主环境，避免真的往 CI 的 GITHUB_OUTPUT 里写内容。"""
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("RAINBOW_SYNC_FAKE_SPEC", raising=False)


# ---------------------------------------------------------------------------
# 测试用 metadata / 安装包构造
# ---------------------------------------------------------------------------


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
    ) -> int:
        record_name = record_name if record_name is not None else class_name[6:]
        assert parameters is not None
        record_index = self.add_type(record_name, methods=((".ctor", list(parameters)),))
        if table_default is _UNSET:
            table_default = encoded_table(table)
        fields: list[tuple[str, bytes | None]] = [
            ("TABLE_NAME", table_default),
            ("_db", None),
        ]
        class_index = self.add_type(
            class_name, fields=tuple(fields), nested=[record_name]
        )
        self.add_literal(select_literal(table, columns))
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


@functools.lru_cache(maxsize=None)
def build_metadata(table_count: int = 3, label: str = "T") -> bytes:
    """生成 table_count 张表的合法 IL2CPP v31 metadata（每表 2 列）。"""
    builder = MetadataBuilder()
    for index in range(table_count):
        class_name = f"Master{label}{index}Data"
        columns = [f"{label}{index}Id", f"{label}{index}Name"]
        builder.add_master(
            class_name,
            table_hash(class_name),
            [column_hash(column) for column in columns],
            ["Id", "Name"],
        )
    return builder.build()


@functools.lru_cache(maxsize=None)
def pseudo_random(size: int) -> bytes:
    chunks: list[bytes] = []
    counter = 0
    while sum(len(chunk) for chunk in chunks) < size:
        chunks.append(hashlib.sha256(f"pad-{counter}".encode()).digest())
        counter += 1
    return b"".join(chunks)[:size]


def zip_bytes(members: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def make_apk_bytes(
    metadata: bytes, *, padding: int = 0, stored: bool = False
) -> bytes:
    buffer = io.BytesIO()
    compression = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        if padding:
            archive.writestr("assets/padding.bin", pseudo_random(padding))
        archive.writestr(META_MEMBER, metadata)
    return buffer.getvalue()


def make_nested_package_bytes(
    metadata: bytes, *, inner_name: str = "base.apk"
) -> bytes:
    """模拟 XAPK/APKS：外层 zip 内是 base.apk 与无 metadata 的拆分包。"""
    inner_apk = make_apk_bytes(metadata)
    split = zip_bytes({"lib/arm64-v8a/libil2cpp.so": b"split-" * 32})
    return zip_bytes({inner_name: inner_apk, "split_config.arm64_v8a.apk": split})


# ---------------------------------------------------------------------------
# Fake HTTP
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int = 200, headers: dict[str, str] | None = None, body: bytes = b""):
        self.status = status
        self.headers = dict(headers or {})
        self._body = bytes(body)
        self._pos = 0

    def read(self, amt: int = -1) -> bytes:
        if amt is None or amt < 0:
            data = self._body[self._pos :]
            self._pos = len(self._body)
            return data
        data = self._body[self._pos : self._pos + amt]
        self._pos += len(data)
        return data

    def close(self) -> None:
        pass

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False


class FakeResource:
    """可配置的假远端资源：HEAD/GET/Range/错误/畸形响应。"""

    def __init__(
        self,
        body: bytes = b"",
        *,
        supports_range: bool = True,
        advertise_ranges: str | None = "bytes",
        etag: str | None = None,
        last_modified: str | None = None,
        head_error: Exception | None = None,
        get_error: Exception | None = None,
        include_content_range: bool = True,
        range_content_range: str | None = None,
        range_body_delta: int = 0,
        range_declared_length: int | None = None,
        declared_length: int | None = None,
        truncate_by: int = 0,
    ) -> None:
        self.body = bytes(body)
        self.supports_range = supports_range
        self.advertise_ranges = advertise_ranges
        self.etag = etag
        self.last_modified = last_modified
        self.head_error = head_error
        self.get_error = get_error
        self.include_content_range = include_content_range
        self.range_content_range = range_content_range
        self.range_body_delta = range_body_delta
        self.range_declared_length = range_declared_length
        self.declared_length = declared_length
        self.truncate_by = truncate_by

    def respond(self, url: str, method: str, headers: dict[str, str]) -> FakeResponse:
        if method == "HEAD":
            if self.head_error is not None:
                raise self.head_error
            length = (
                self.declared_length
                if self.declared_length is not None
                else len(self.body)
            )
            response_headers = {"Content-Length": str(length)}
            if self.etag is not None:
                response_headers["ETag"] = self.etag
            if self.last_modified is not None:
                response_headers["Last-Modified"] = self.last_modified
            if self.advertise_ranges is not None:
                response_headers["Accept-Ranges"] = self.advertise_ranges
            return FakeResponse(200, response_headers)
        if self.get_error is not None:
            raise self.get_error
        range_header = headers.get("Range")
        if range_header and self.supports_range:
            start_text, end_text = range_header[len("bytes=") :].split("-", 1)
            start, end = int(start_text), int(end_text)
            total = len(self.body)
            if start > end or end >= total:
                return FakeResponse(416, {"Content-Range": f"bytes */{total}"}, b"")
            chunk = self.body[start : end + 1]
            if self.range_body_delta > 0:
                chunk = chunk + b"\x00" * self.range_body_delta
            elif self.range_body_delta < 0:
                chunk = chunk[: self.range_body_delta]
            response_headers = {}
            if self.include_content_range:
                response_headers["Content-Range"] = (
                    self.range_content_range
                    if self.range_content_range is not None
                    else f"bytes {start}-{end}/{total}"
                )
            declared = (
                self.range_declared_length
                if self.range_declared_length is not None
                else len(chunk)
            )
            response_headers["Content-Length"] = str(declared)
            return FakeResponse(206, response_headers, chunk)
        body = self.body
        if self.truncate_by:
            body = body[: max(0, len(body) - self.truncate_by)]
        length = (
            self.declared_length if self.declared_length is not None else len(self.body)
        )
        return FakeResponse(200, {"Content-Length": str(length)}, body)


class FakeHttp:
    """按 URL 路由的 FakeHttp；记录每次请求以便断言方法/头/次数。"""

    def __init__(self, routes: dict[str, FakeResource] | None = None) -> None:
        self.routes = dict(routes or {})
        self.requests: list[dict[str, Any]] = []

    def add(self, url: str, resource: FakeResource) -> FakeResource:
        self.routes[url] = resource
        return resource

    def open(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        method: str = "GET",
        timeout: float = 60,
    ):
        headers = dict(headers or {})
        self.requests.append(
            {"url": url, "method": method, "headers": headers, "timeout": timeout}
        )
        resource = self.routes.get(url)
        if resource is None:
            raise sync.HttpError(
                f"{method} {sync.redact_url(url)} 返回 HTTP 404（测试未配置该路由）",
                status=404,
            )
        return resource.respond(url, method, headers)

    def calls(self, url: str, method: str | None = None) -> list[dict[str, Any]]:
        return [
            request
            for request in self.requests
            if request["url"] == url and (method is None or request["method"] == method)
        ]


class _DummyOpener:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[Any, float | None]] = []
        self.response = response
        self.error = error

    def open(self, request: Any, timeout: float | None = None):
        self.calls.append((request, timeout))
        if self.error is not None:
            raise self.error
        return self.response


# ---------------------------------------------------------------------------
# 其它辅助
# ---------------------------------------------------------------------------


def gameinfo_body(
    apk_url: str = APK_URL, version_code: int | str = 366, size: int | None = None
) -> bytes:
    data: dict[str, Any] = {
        "android_download_link": apk_url,
        "android_pkg_ver": version_code,
    }
    if size is not None:
        data["android_pkg_size"] = size
    return json.dumps({"data": data}, ensure_ascii=False).encode("utf-8")


def config_body(apk_url: str = APK_URL) -> bytes:
    return (
        'var pcr_config = {"pc": {"android_link": "%s"}, "h5": {"android_link": "%s"}};'
        % (apk_url, apk_url)
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_state(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def cli_args(
    tmp_path: Path,
    *,
    regions: str = "cn",
    state: Path | None = None,
    out: Path | None = None,
    extra: tuple[str, ...] = (),
) -> list[str]:
    state = state if state is not None else tmp_path / "prev.json"
    out = out if out is not None else tmp_path / "out"
    return [
        "--regions", regions,
        "--state", str(state),
        "--out-dir", str(out),
        "--decoder", str(DECODER_PATH),
        *extra,
    ]


def parse_github_output(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key] = value
    return result


def mapping_payload(tables: int = 3, label: str = "t") -> dict[str, dict[str, str]]:
    payload: dict[str, dict[str, str]] = {}
    for index in range(tables):
        entry = {
            column_hash(f"{label}-{index}-column-{column}"): f"col_{column}"
            for column in range(2)
        }
        entry["--table_name"] = f"{label}_{index}"
        payload[table_hash(f"{label}-table-{index}")] = entry
    return payload


def generated_cn_state(
    metadata: bytes,
    *,
    apk_url: str = APK_URL,
    version_code: int | str = 366,
    app_version: str = "12.6.1",
    tables: int = 3,
    fields: int = 6,
    **extra: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "source": "biligame-gameinfo",
        "app_version": app_version,
        "version_code": version_code,
        "apk_url": apk_url,
        "metadata_sha256": sha256_hex(metadata),
        "table_count": tables,
        "field_count": fields,
        "generated_at": "2026-01-01T00:00:00Z",
        "checked_at": "2026-01-01T00:00:00Z",
    }
    entry.update(extra)
    return {"schema": 1, "cn": entry}


FAKE_DECODER_SOURCE = r'''import json
import os
import sys
from pathlib import Path


def load_package(path):
    # 假解码器只用于测试生成/校验流程；本地 metadata 路径不需要 load_package。
    raise RuntimeError("fake decoder 不提供 load_package")


def main():
    args = sys.argv[1:]
    region = args[args.index("--region") + 1]
    out = Path(args[args.index("-o") + 1])
    spec = json.loads(Path(os.environ["RAINBOW_SYNC_FAKE_SPEC"]).read_text(encoding="utf-8"))
    action = spec.get(region, spec.get("default", {}))
    if action.get("fail"):
        if action.get("stdout"):
            print(action["stdout"])
        print(action["fail"], file=sys.stderr)
        sys.exit(int(action.get("code", 1)))
    out.parent.mkdir(parents=True, exist_ok=True)
    if "raw" in action:
        out.write_text(action["raw"], encoding="utf-8")
    else:
        out.write_text(json.dumps(action["mapping"], ensure_ascii=False, indent=4) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
'''


def install_fake_decoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any]
) -> Path:
    """写一个假解码器并设置环境变量；返回脚本路径。"""
    script = tmp_path / "fake_decoder.py"
    script.write_text(FAKE_DECODER_SOURCE, encoding="utf-8")
    spec_path = tmp_path / "fake-decoder-spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("RAINBOW_SYNC_FAKE_SPEC", str(spec_path))
    return script


def sentinel_out(out_dir: Path) -> tuple[Path, Path]:
    """在 out-dir 放旧输出，用于验证失败时不覆盖已有文件。"""
    mapping = out_dir / "lib" / "pcr_data" / "data" / "rainbow.json"
    mapping.parent.mkdir(parents=True, exist_ok=True)
    mapping.write_bytes(b"OLD MAPPING\n")
    state = out_dir / "rainbow-state.json"
    state.write_bytes(b"OLD STATE\n")
    return mapping, state


# ===========================================================================
# URL 与日志脱敏
# ===========================================================================


class TestUrlValidation:
    def test_https_url_is_accepted(self):
        assert sync.validate_https_url("  https://example.test/a.apk?x=1  ") == (
            "https://example.test/a.apk?x=1"
        )

    @pytest.mark.parametrize(
        "url",
        [
            "http://example.test/a.apk",
            "ftp://example.test/a.apk",
            "file:///C:/a.apk",
            "/local/path.apk",
            "example.test/a.apk",
        ],
    )
    def test_non_https_urls_are_rejected(self, url):
        with pytest.raises(sync.SyncError, match="仅允许 https"):
            sync.validate_https_url(url)

    @pytest.mark.parametrize(
        "url, message",
        [
            ("", "不能为空"),
            ("https:///nohost", "缺少主机名"),
            ("https://user:pass@example.test/a.apk", "用户名或密码"),
            ("https://example.test/a b.apk", "空白字符"),
            ("https://example.test:notaport/a.apk", "端口非法"),
            ("https://example.test:99999/a.apk", "端口非法"),
        ],
    )
    def test_bad_urls_are_rejected(self, url, message):
        with pytest.raises(sync.SyncError, match=message):
            sync.validate_https_url(url)

    def test_redact_url_hides_query_and_credentials(self):
        redacted = sync.redact_url(
            "https://user:secret@example.test:8443/a.apk?token=SECRET#frag"
        )
        assert "secret" not in redacted
        assert "SECRET" not in redacted
        assert "frag" not in redacted
        assert redacted.startswith("https://***@example.test:8443/a.apk")
        assert redacted.endswith("?***")

    def test_redact_url_without_query_is_unchanged(self):
        assert sync.redact_url(APK_URL) == APK_URL


# ===========================================================================
# HTTP 客户端（真实 urllib 包装，用注入的 opener 验证，不联网）
# ===========================================================================


class TestUrllibHttpClient:
    def test_open_sets_headers_and_preserves_range(self):
        response = FakeResponse(200, {"Content-Length": "4"}, b"data")
        opener = _DummyOpener(response=response)
        client = sync.UrllibHttpClient(user_agent="TestAgent/1.0", opener=opener)
        got = client.open(
            "https://example.test/a.apk?token=SECRET",
            headers={"Range": "bytes=0-3"},
            method="GET",
            timeout=12,
        )
        assert got is response
        request, timeout = opener.calls[0]
        assert timeout == 12
        assert request.get_method() == "GET"
        assert request.full_url == "https://example.test/a.apk?token=SECRET"
        headers = {key.lower(): value for key, value in request.header_items()}
        assert headers["range"] == "bytes=0-3"
        assert headers["user-agent"] == "TestAgent/1.0"
        assert headers["accept-encoding"] == "identity"

    def test_head_uses_head_method(self):
        opener = _DummyOpener(response=FakeResponse(200, {"Content-Length": "1"}))
        client = sync.UrllibHttpClient(opener=opener)
        client.open("https://example.test/a", method="HEAD")
        request, _ = opener.calls[0]
        assert request.get_method() == "HEAD"

    def test_http_url_is_rejected_before_opening(self):
        opener = _DummyOpener(response=FakeResponse(200))
        client = sync.UrllibHttpClient(opener=opener)
        with pytest.raises(sync.SyncError, match="仅允许 https"):
            client.open("http://example.test/a.apk")
        assert opener.calls == []

    def test_http_error_is_wrapped_and_redacted(self):
        error = urllib.error.HTTPError(
            "https://example.test/a.apk?token=SECRET", 503, "Service Unavailable", None, None
        )
        opener = _DummyOpener(error=error)
        client = sync.UrllibHttpClient(opener=opener)
        with pytest.raises(sync.HttpError) as info:
            client.open("https://example.test/a.apk?token=SECRET")
        assert info.value.status == 503
        assert "503" in str(info.value)
        assert "SECRET" not in str(info.value)

    def test_network_error_is_wrapped(self):
        opener = _DummyOpener(error=urllib.error.URLError(OSError("connection reset")))
        client = sync.UrllibHttpClient(opener=opener)
        with pytest.raises(sync.HttpError) as info:
            client.open("https://example.test/a.apk")
        assert info.value.status is None
        assert "connection reset" in str(info.value)

    def test_timeout_error_mentions_timeout(self):
        opener = _DummyOpener(error=urllib.error.URLError(TimeoutError("timed out")))
        client = sync.UrllibHttpClient(opener=opener)
        with pytest.raises(sync.HttpError, match="超时"):
            client.open("https://example.test/a.apk")

    def test_redirect_handler_rejects_https_to_http(self):
        handler = sync._HttpsOnlyRedirectHandler()
        request = urllib.request.Request(
            "https://example.test/start", headers={"Range": "bytes=0-3"}, method="GET"
        )
        with pytest.raises(sync.HttpError) as info:
            handler.redirect_request(
                request, None, 302, "Found", {}, "http://insecure.example.test/final"
            )
        assert info.value.status == 302
        assert "非 https" in str(info.value)

    def test_redirect_handler_keeps_https_method_and_range(self):
        handler = sync._HttpsOnlyRedirectHandler()
        request = urllib.request.Request(
            "https://example.test/start", headers={"Range": "bytes=0-3"}, method="HEAD"
        )
        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://cdn.example.test/final"
        )
        assert redirected is not None
        assert redirected.full_url == "https://cdn.example.test/final"
        assert redirected.get_method() == "HEAD"
        headers = {key.lower(): value for key, value in redirected.header_items()}
        assert headers["range"] == "bytes=0-3"


# ===========================================================================
# Range / HEAD / 整包下载的底层校验
# ===========================================================================


RANGE_URL = "https://range.example.test/blob.bin"


class TestContentRangeAndFetchRange:
    @pytest.mark.parametrize(
        "value, expected",
        [
            ("bytes 0-9/100", (0, 9, 100)),
            ("Bytes 10-19/20", (10, 19, 20)),
            ("  bytes 5-5/6  ", (5, 5, 6)),
        ],
    )
    def test_parse_content_range_valid(self, value, expected):
        assert sync.parse_content_range(value) == expected

    @pytest.mark.parametrize(
        "value",
        [
            "bytes 0-9/*",
            "bytes 9-0/100",
            "bytes 0-100/100",
            "bytes */100",
            "items 0-9/100",
            "bytes 0-9/100, bytes 10-19/100",
            "",
        ],
    )
    def test_parse_content_range_invalid(self, value):
        assert sync.parse_content_range(value) is None

    def test_fetch_range_returns_requested_bytes(self):
        body = bytes(range(100))
        fake = FakeHttp({RANGE_URL: FakeResource(body)})
        assert sync.fetch_range(fake, RANGE_URL, 10, 19, total=100) == body[10:20]
        request = fake.requests[0]
        assert request["headers"]["Range"] == "bytes=10-19"
        assert request["method"] == "GET"

    def test_fetch_range_raises_on_out_of_bounds_request(self):
        fake = FakeHttp({RANGE_URL: FakeResource(b"x" * 10)})
        with pytest.raises(sync.RangeExtractionError, match="越界"):
            sync.fetch_range(fake, RANGE_URL, 5, 10, total=10)
        assert fake.requests == []

    @pytest.mark.parametrize(
        "resource, error_type, message",
        [
            (
                FakeResource(b"x" * 100, supports_range=False),
                sync.RangeUnsupported,
                "未按 Range 返回 206",
            ),
            (
                FakeResource(b"x" * 100, include_content_range=False),
                sync.RangeExtractionError,
                "缺少 Content-Range",
            ),
            (
                FakeResource(b"x" * 100, range_content_range="bytes 0-9/100"),
                sync.RangeExtractionError,
                "与请求不符",
            ),
            (
                FakeResource(b"x" * 100, range_content_range="bytes nope"),
                sync.RangeExtractionError,
                "格式非法",
            ),
            (
                FakeResource(b"x" * 100, range_declared_length=5),
                sync.RangeExtractionError,
                "Content-Length 与 Range 长度不符",
            ),
            (
                FakeResource(
                    b"x" * 100, range_body_delta=-1, range_declared_length=10
                ),
                sync.RangeExtractionError,
                "响应体长度不符",
            ),
            (
                FakeResource(
                    b"x" * 100, range_body_delta=1, range_declared_length=10
                ),
                sync.RangeExtractionError,
                "响应体长度不符",
            ),
        ],
    )
    def test_fetch_range_validates_206_response(self, resource, error_type, message):
        fake = FakeHttp({RANGE_URL: resource})
        with pytest.raises(error_type, match=message):
            sync.fetch_range(fake, RANGE_URL, 10, 19, total=100)


class TestHeadDownload:
    def test_head_info_reads_headers(self):
        fake = FakeHttp(
            {
                RANGE_URL: FakeResource(
                    b"x" * 1234,
                    etag='"etag-1"',
                    last_modified="Mon, 14 Dec 2026 11:24:40 GMT",
                    advertise_ranges="bytes",
                )
            }
        )
        info = sync.head_info(fake, RANGE_URL)
        assert info == {
            "apk_size": 1234,
            "apk_etag": '"etag-1"',
            "apk_last_modified": "Mon, 14 Dec 2026 11:24:40 GMT",
            "accept_ranges": "bytes",
        }
        assert fake.requests[0]["method"] == "HEAD"
        assert "Range" not in fake.requests[0]["headers"]

    def test_head_info_omits_absent_headers(self):
        fake = FakeHttp({RANGE_URL: FakeResource(b"x" * 10, advertise_ranges=None)})
        info = sync.head_info(fake, RANGE_URL)
        assert info == {"apk_size": 10, "accept_ranges": None}
        assert "apk_etag" not in info
        assert "apk_last_modified" not in info

    def test_head_failure_is_not_fatal(self, capsys):
        fake = FakeHttp(
            {
                RANGE_URL: FakeResource(
                    head_error=sync.HttpError("HEAD 模拟失败", status=500)
                )
            }
        )
        assert sync.head_info(fake, RANGE_URL) == {}
        assert "HEAD" in capsys.readouterr().out

    def test_download_package_streams_and_hashes(self, tmp_path):
        body = b"payload-" * 500
        fake = FakeHttp({RANGE_URL: FakeResource(body)})
        destination = tmp_path / "pkg.bin"
        size, digest = sync.download_package(fake, RANGE_URL, destination, max_bytes=10_000)
        assert size == len(body)
        assert digest == sha256_hex(body)
        assert destination.read_bytes() == body
        assert "Range" not in fake.requests[0]["headers"]
        assert fake.requests[0]["method"] == "GET"

    def test_download_package_rejects_declared_oversize(self, tmp_path):
        fake = FakeHttp({RANGE_URL: FakeResource(b"x" * 1000)})
        destination = tmp_path / "pkg.bin"
        with pytest.raises(sync.LimitError, match="100|999"):
            sync.download_package(fake, RANGE_URL, destination, max_bytes=999)
        assert not destination.exists()
        assert len(fake.calls(RANGE_URL)) == 1

    def test_download_package_rejects_streamed_oversize(self, tmp_path):
        fake = FakeHttp(
            {RANGE_URL: FakeResource(b"x" * 1000, declared_length=10)}
        )
        destination = tmp_path / "pkg.bin"
        with pytest.raises(sync.LimitError, match="超过上限"):
            sync.download_package(fake, RANGE_URL, destination, max_bytes=100)

    def test_download_package_detects_incomplete_body(self, tmp_path):
        fake = FakeHttp({RANGE_URL: FakeResource(b"x" * 1000, truncate_by=10)})
        destination = tmp_path / "pkg.bin"
        with pytest.raises(sync.SyncError, match="不完整"):
            sync.download_package(fake, RANGE_URL, destination, max_bytes=5000)
        assert destination.stat().st_size == 990

    def test_download_package_wraps_read_errors(self, tmp_path):
        class BrokenResponse(FakeResponse):
            def read(self, amt: int = -1) -> bytes:
                raise OSError("connection lost")

        class BrokenHttp(FakeHttp):
            def open(self, url, *, headers=None, method="GET", timeout=60):
                return BrokenResponse(200, {"Content-Length": "10"})

        destination = tmp_path / "pkg.bin"
        with pytest.raises(sync.SyncError, match="connection lost"):
            sync.download_package(BrokenHttp(), RANGE_URL, destination, max_bytes=100)


# ===========================================================================
# ZIP 结构解析
# ===========================================================================


def make_eocd(
    *,
    disk: int = 0,
    cd_disk: int = 0,
    entries_disk: int = 3,
    entries_total: int = 3,
    cd_size: int = 111,
    cd_offset: int = 222,
    comment: bytes = b"",
) -> bytes:
    return (
        struct.pack(
            "<4sHHHHIIH",
            b"PK\x05\x06",
            disk,
            cd_disk,
            entries_disk,
            entries_total,
            cd_size,
            cd_offset,
            len(comment),
        )
        + comment
    )


def make_cd_entry(
    name: str,
    *,
    method: int = 8,
    flags: int = 0,
    crc: int = 0x12345678,
    csize: int = 10,
    usize: int = 20,
    lho: int = 100,
    extra: bytes = b"",
    comment: bytes = b"",
    disk: int = 0,
) -> bytes:
    raw = name.encode("utf-8")
    header = struct.pack(
        "<4sHHHHHHIIIHHHHHII",
        b"PK\x01\x02",
        45,
        45,
        flags,
        method,
        0,
        0,
        crc,
        csize,
        usize,
        len(raw),
        len(extra),
        len(comment),
        disk,
        0,
        0,
        lho,
    )
    return header + raw + extra + comment


class TestZipParsing:
    def test_find_eocd_and_parse(self):
        eocd = make_eocd(entries_total=5, cd_size=1234, cd_offset=5678, comment=b"abc")
        tail = b"prefix-bytes" + eocd
        index = sync.find_eocd(tail)
        assert index == len(tail) - len(eocd)
        record = sync.parse_eocd(tail, index)
        assert record.entries_total == 5
        assert record.cd_size == 1234
        assert record.cd_offset == 5678
        assert record.comment_length == 3
        assert record.index == index

    def test_find_eocd_ignores_signature_inside_comment(self):
        comment = b"xxPK\x05\x06yy"
        eocd = make_eocd(comment=comment, cd_size=77, cd_offset=88)
        tail = eocd
        index = sync.find_eocd(tail)
        assert index == 0
        assert sync.parse_eocd(tail, index).cd_size == 77

    def test_find_eocd_rejects_non_zip(self):
        with pytest.raises(sync.RangeExtractionError, match="EOCD"):
            sync.find_eocd(b"this is definitely not a zip file" * 4)

    def test_find_eocd_rejects_truncated_tail(self):
        with pytest.raises(sync.RangeExtractionError):
            sync.find_eocd(b"PK\x05\x06" + b"\x00" * 5)

    def test_parse_eocd_rejects_bad_signature(self):
        with pytest.raises(sync.RangeExtractionError, match="签名"):
            sync.parse_eocd(b"X" * 30, 0)

    def test_parse_zip64_locator_and_eocd(self):
        zip64 = struct.pack(
            "<4sQHHIIQQQQ",
            b"PK\x06\x06",
            44,
            45,
            45,
            0,
            0,
            70000,
            70000,
            123456,
            789,
        )
        info = sync.parse_zip64_eocd(zip64)
        assert info == sync.CentralDirectoryInfo(
            offset=789, size=123456, entries=70000, zip64=True
        )
        locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, 555, 1)
        assert sync.parse_zip64_locator(locator) == (555, 1)

    def test_parse_zip64_rejects_multidisk(self):
        locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, 555, 2)
        with pytest.raises(sync.RangeExtractionError, match="分卷"):
            sync.parse_zip64_locator(locator)
        zip64 = struct.pack(
            "<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 1, 0, 2, 2, 100, 10
        )
        with pytest.raises(sync.RangeExtractionError, match="分卷"):
            sync.parse_zip64_eocd(zip64)

    def test_parse_zip64_rejects_bad_signature_or_short_record(self):
        with pytest.raises(sync.RangeExtractionError, match="签名不符"):
            sync.parse_zip64_eocd(b"PK\x06\x07" + b"\x00" * 60)
        with pytest.raises(sync.RangeExtractionError, match="数据不足"):
            sync.parse_zip64_eocd(b"PK\x06\x06" + b"\x00" * 10)

    def test_apply_zip64_extra(self):
        extra = struct.pack("<HHQQQI", 0x0001, 28, 111, 222, 333, 0)
        result = sync.apply_zip64_extra(
            extra, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFF
        )
        assert result == (111, 222, 333, 0)

    def test_apply_zip64_extra_only_replaces_sentinels(self):
        extra = struct.pack("<HHQQQQI", 0x0001, 36, 111, 222, 333, 444, 0)
        # 只有 usize 是哨兵：仍按顺序读取第一个字段，其余保持原值。
        assert sync.apply_zip64_extra(extra, 0xFFFFFFFF, 10, 20, 0) == (111, 10, 20, 0)
        # 没有哨兵时不应读取/要求 extra 内容。
        assert sync.apply_zip64_extra(b"", 1, 2, 3, 0) == (1, 2, 3, 0)

    def test_apply_zip64_extra_skips_other_fields_and_rejects_truncation(self):
        extra = struct.pack("<HH", 0x9999, 2) + b"zz" + struct.pack(
            "<HHQ", 0x0001, 8, 999
        )
        assert sync.apply_zip64_extra(extra, 0xFFFFFFFF, 5, 6, 0) == (999, 5, 6, 0)
        with pytest.raises(sync.RangeExtractionError, match="数据不足"):
            sync.apply_zip64_extra(
                struct.pack("<HHQ", 0x0001, 8, 999), 0xFFFFFFFF, 0xFFFFFFFF, 1, 0
            )

    def test_parse_central_directory(self):
        zip64_extra = struct.pack("<HHQQQ", 0x0001, 24, 200, 100, 300)
        normal = make_cd_entry(
            "assets/a.txt", method=0, flags=0x800, crc=1, csize=2, usize=2, lho=50
        )
        large = make_cd_entry(
            "assets/large.bin",
            crc=2,
            csize=0xFFFFFFFF,
            usize=0xFFFFFFFF,
            lho=0xFFFFFFFF,
            extra=zip64_extra,
        )
        with_comment = make_cd_entry("assets/c.txt", comment=b"hello")
        entries = sync.parse_central_directory(normal + large + with_comment, 3)
        assert [entry.name for entry in entries] == [
            "assets/a.txt",
            "assets/large.bin",
            "assets/c.txt",
        ]
        assert entries[0].method == 0
        assert entries[0].flags == 0x800
        assert entries[0].crc == 1
        assert entries[0].local_header_offset == 50
        assert entries[1].compressed_size == 100
        assert entries[1].uncompressed_size == 200
        assert entries[1].local_header_offset == 300

    def test_parse_central_directory_rejects_bad_signature(self):
        with pytest.raises(sync.RangeExtractionError, match="签名错误"):
            sync.parse_central_directory(b"XXXX" + b"\x00" * 60, 1)

    def test_parse_central_directory_rejects_truncated_or_extra_entries(self):
        entry = make_cd_entry("a")
        with pytest.raises(sync.RangeExtractionError, match="过早结束"):
            sync.parse_central_directory(entry, 2)
        with pytest.raises(sync.RangeExtractionError, match="越界"):
            sync.parse_central_directory(entry[:-1], 1)

    def test_parse_central_directory_rejects_multidisk_entry(self):
        with pytest.raises(sync.RangeExtractionError, match="分卷"):
            sync.parse_central_directory(make_cd_entry("a", disk=1), 1)


class TestInflateMetadata:
    @staticmethod
    def _deflate(raw: bytes) -> bytes:
        compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
        return compressor.compress(raw) + compressor.flush()

    def test_valid_deflate(self):
        raw = b"hello metadata " * 100
        assert (
            sync._inflate_metadata(
                self._deflate(raw), uncompressed_size=len(raw), crc=zlib.crc32(raw)
            )
            == raw
        )

    def test_bad_crc(self):
        raw = b"hello metadata " * 100
        with pytest.raises(sync.RangeExtractionError, match="CRC32"):
            sync._inflate_metadata(
                self._deflate(raw),
                uncompressed_size=len(raw),
                crc=(zlib.crc32(raw) + 1) & 0xFFFFFFFF,
            )

    def test_smaller_declared_size_is_rejected(self):
        raw = b"hello metadata " * 100
        with pytest.raises(sync.RangeExtractionError, match="超过声明大小"):
            sync._inflate_metadata(
                self._deflate(raw),
                uncompressed_size=len(raw) - 1,
                crc=zlib.crc32(raw),
            )

    def test_truncated_stream_is_rejected(self):
        raw = b"hello metadata " * 100
        compressed = self._deflate(raw)
        with pytest.raises(sync.RangeExtractionError, match="不完整"):
            sync._inflate_metadata(
                compressed[:-5], uncompressed_size=len(raw), crc=zlib.crc32(raw)
            )

    def test_trailing_bytes_are_rejected(self):
        raw = b"hello metadata " * 100
        compressed = self._deflate(raw) + b"\x00"
        with pytest.raises(sync.RangeExtractionError, match="多余字节"):
            sync._inflate_metadata(
                compressed, uncompressed_size=len(raw), crc=zlib.crc32(raw)
            )

    def test_invalid_stream_is_rejected(self):
        with pytest.raises(sync.RangeExtractionError, match="解压失败"):
            sync._inflate_metadata(
                b"\xff\xff\xff\xff", uncompressed_size=10, crc=0
            )


# ===========================================================================
# Range 提取 global-metadata.dat
# ===========================================================================


class TestRangeExtraction:
    def _extract(self, apk: bytes, **kwargs):
        head = {"apk_size": len(apk), "accept_ranges": "bytes"}
        fake = FakeHttp({RANGE_URL: FakeResource(apk, **kwargs.pop("resource", {}))})
        result = sync.extract_metadata_via_range(fake, RANGE_URL, head, **kwargs)
        return fake, result

    def test_extracts_metadata_with_padding_and_limits_download(self):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata, padding=400_000)
        fake, (extracted, fetched) = self._extract(apk)
        assert extracted == metadata
        # 只需 ZIP 尾部 + 中央目录 + 本地文件头 + metadata 压缩数据，远小于整包。
        assert fetched < 250_000
        assert fetched < len(apk)
        range_gets = [
            request for request in fake.requests if request["method"] == "GET"
        ]
        assert range_gets
        assert all("Range" in request["headers"] for request in range_gets)

    def test_extracts_stored_metadata(self):
        metadata = build_metadata(2, "S")
        apk = make_apk_bytes(metadata, stored=True)
        _, (extracted, fetched) = self._extract(apk)
        assert extracted == metadata
        assert fetched > 0

    def test_extracts_metadata_when_entry_is_not_first(self):
        metadata = build_metadata(2, "N")
        # 其他 deflate 条目在 metadata 之前，metadata 的偏移不是 0。
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("assets/other.txt", b"other" * 1000)
            archive.writestr(META_MEMBER, metadata)
        apk = buffer.getvalue()
        _, (extracted, _) = self._extract(apk)
        assert extracted == metadata

    def test_rejects_oversized_metadata(self):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        head = {"apk_size": len(apk), "accept_ranges": "bytes"}
        fake = FakeHttp({RANGE_URL: FakeResource(apk)})
        with pytest.raises(sync.LimitError, match="超过上限"):
            sync.extract_metadata_via_range(
                fake, RANGE_URL, head, max_metadata_bytes=100
            )

    def test_rejects_missing_direct_metadata_entry(self):
        apk = make_nested_package_bytes(build_metadata(3))
        head = {"apk_size": len(apk), "accept_ranges": "bytes"}
        fake = FakeHttp({RANGE_URL: FakeResource(apk)})
        with pytest.raises(sync.RangeExtractionError, match="没有直接包含"):
            sync.extract_metadata_via_range(fake, RANGE_URL, head)

    def test_rejects_when_accept_ranges_is_not_bytes(self):
        head = {"apk_size": 100, "accept_ranges": "none"}
        fake = FakeHttp({RANGE_URL: FakeResource(b"x" * 100)})
        with pytest.raises(sync.RangeUnsupported, match="Accept-Ranges"):
            sync.extract_metadata_via_range(fake, RANGE_URL, head)
        assert fake.requests == []

    def test_rejects_when_total_size_unknown(self):
        fake = FakeHttp({RANGE_URL: FakeResource(b"x" * 100)})
        with pytest.raises(sync.RangeUnsupported, match="Content-Length"):
            sync.extract_metadata_via_range(fake, RANGE_URL, {"accept_ranges": "bytes"})
        assert fake.requests == []

    def test_rejects_oversized_central_directory(self):
        apk = make_apk_bytes(build_metadata(3))
        head = {"apk_size": len(apk), "accept_ranges": "bytes"}
        fake = FakeHttp({RANGE_URL: FakeResource(apk)})
        with pytest.raises(sync.LimitError, match="中央目录过大"):
            sync.extract_metadata_via_range(fake, RANGE_URL, head, max_cd_bytes=10)

    def test_extracts_from_zip64_archive(self):
        metadata = build_metadata(2, "Z")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for index in range(65535):
                archive.writestr(f"p/{index:05d}", b"")
            archive.writestr(META_MEMBER, metadata)
        apk = buffer.getvalue()
        # 65536 个条目超过 0xFFFF，zipfile 会写出 ZIP64 EOCD + locator。
        assert apk.count(b"PK\x06\x06") >= 1
        fake, (extracted, fetched) = self._extract(apk)
        assert extracted == metadata
        assert 0 < fetched < len(apk)
        # 只下载了尾部/中央目录/metadata，没有下载 65535 个小条目数据。
        assert fetched < len(apk) - 200_000


# ===========================================================================
# 国服来源解析
# ===========================================================================


class TestCnSource:
    def test_gameinfo_source(self):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    gameinfo_body(APK_URL, 366, 1898442347)
                )
            }
        )
        src = sync.parse_cn_source(fake)
        assert src == {
            "source": "biligame-gameinfo",
            "apk_url": APK_URL,
            "version_code": 366,
            "apk_size": 1898442347,
            "app_version": "12.6.1",
            "apk_build": "20261214_191600",
            "apk_build_hash": "6c3da",
            "apk_build_seq": "039853",
        }
        assert [request["url"] for request in fake.requests] == [sync.CN_GAMEINFO_URL]

    def test_gameinfo_string_version_code_is_normalized(self):
        fake = FakeHttp(
            {sync.CN_GAMEINFO_URL: FakeResource(gameinfo_body(APK_URL, "367"))}
        )
        assert sync.parse_cn_source(fake)["version_code"] == 367

    def test_falls_back_to_config_when_gameinfo_fails(self, capsys):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    get_error=sync.HttpError("gameinfo 模拟 503", status=503)
                ),
                sync.CN_CONFIG_URL: FakeResource(config_body(NEW_APK_URL)),
            }
        )
        src = sync.parse_cn_source(fake)
        assert src["source"] == "biligame-config"
        assert src["apk_url"] == NEW_APK_URL
        assert src["app_version"] == "12.7.0"
        assert "version_code" not in src
        assert "apk_size" not in src
        assert [request["url"] for request in fake.requests] == [
            sync.CN_GAMEINFO_URL,
            sync.CN_CONFIG_URL,
        ]
        assert "config.js" in capsys.readouterr().out

    def test_falls_back_when_gameinfo_json_is_malformed(self):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(b"<html>not json</html>"),
                sync.CN_CONFIG_URL: FakeResource(config_body(APK_URL)),
            }
        )
        src = sync.parse_cn_source(fake)
        assert src["source"] == "biligame-config"
        assert src["apk_url"] == APK_URL

    def test_falls_back_when_gameinfo_link_is_not_https(self):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    gameinfo_body("http://insecure.example.test/a.apk", 366)
                ),
                sync.CN_CONFIG_URL: FakeResource(config_body(APK_URL)),
            }
        )
        src = sync.parse_cn_source(fake)
        assert src["source"] == "biligame-config"
        assert src["apk_url"] == APK_URL

    def test_falls_back_when_gameinfo_data_missing(self):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(b'{"code": 0}'),
                sync.CN_CONFIG_URL: FakeResource(config_body(APK_URL)),
            }
        )
        assert sync.parse_cn_source(fake)["source"] == "biligame-config"

    def test_all_sources_fail_with_clear_message(self):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    get_error=sync.HttpError("gameinfo 模拟 503", status=503)
                ),
                sync.CN_CONFIG_URL: FakeResource(
                    get_error=sync.HttpError("config 模拟 500", status=500)
                ),
            }
        )
        with pytest.raises(sync.SyncError) as info:
            sync.parse_cn_source(fake)
        message = str(info.value)
        assert "全部失败" in message
        assert "gameinfo" in message
        assert "config.js" in message

    def test_config_without_android_link_fails(self):
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(b"{}"),
                sync.CN_CONFIG_URL: FakeResource(b"var x = {};"),
            }
        )
        with pytest.raises(sync.SyncError, match="android_link"):
            sync.parse_cn_source(fake)


# ===========================================================================
# 国服自动流程（FakeHttp + 真实解码器）
# ===========================================================================


class TestAutoCnFlow:
    def test_skips_when_source_unchanged(self, tmp_path, monkeypatch):
        metadata = build_metadata(3)
        write_state(tmp_path / "prev.json", generated_cn_state(metadata))
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        fake = FakeHttp(
            {sync.CN_GAMEINFO_URL: FakeResource(gameinfo_body(APK_URL, 366, 123))}
        )
        assert sync.main(cli_args(tmp_path), http=fake) == 0
        # 只查询了 gameinfo：不 HEAD、不 Range、不下载。
        assert [request["url"] for request in fake.requests] == [sync.CN_GAMEINFO_URL]
        assert parse_github_output(gh) == {"changed": "false"}
        out = tmp_path / "out"
        assert not (out / "rainbow-state.json").exists()
        assert not (out / "lib").exists()

    def test_state_only_when_metadata_sha_unchanged(self, tmp_path, monkeypatch, capsys):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        old_state = generated_cn_state(metadata)
        write_state(tmp_path / "prev.json", old_state)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    gameinfo_body(NEW_APK_URL, 367, len(apk))
                ),
                NEW_APK_URL: FakeResource(
                    apk, etag='"etag-2"', last_modified="Mon, 05 Jan 2027 10:10:10 GMT"
                ),
            }
        )
        assert sync.main(cli_args(tmp_path), http=fake) == 0
        out = tmp_path / "out"
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        entry = state["cn"]
        assert state["schema"] == 1
        assert entry["source"] == "biligame-gameinfo"
        assert entry["apk_url"] == NEW_APK_URL
        assert entry["version_code"] == 367
        assert entry["app_version"] == "12.7.0"
        assert entry["apk_size"] == len(apk)
        assert entry["apk_etag"] == '"etag-2"'
        assert entry["apk_last_modified"] == "Mon, 05 Jan 2027 10:10:10 GMT"
        assert entry["metadata_sha256"] == sha256_hex(metadata)
        # 没有重新生成：表数/字段数/生成时间沿用上一份 state。
        assert entry["table_count"] == 3
        assert entry["field_count"] == 6
        assert entry["generated_at"] == "2026-01-01T00:00:00Z"
        assert entry["checked_at"] != "2026-01-01T00:00:00Z"
        assert "artifact_sha256" not in entry
        assert not (out / "lib" / "pcr_data" / "data" / "rainbow.json").exists()
        assert parse_github_output(gh) == {"changed": "true"}
        assert "只更新 state" in capsys.readouterr().out

    def test_generates_mapping_when_metadata_changes(self, tmp_path, monkeypatch):
        old_metadata = build_metadata(3, "Old")
        new_metadata = build_metadata(3, "New")
        apk = make_apk_bytes(new_metadata)
        write_state(tmp_path / "prev.json", generated_cn_state(old_metadata))
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    gameinfo_body(NEW_APK_URL, 367, len(apk))
                ),
                NEW_APK_URL: FakeResource(apk, etag='"etag-3"'),
            }
        )
        assert sync.main(cli_args(tmp_path), http=fake) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(new_metadata, "cn")
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        entry = state["cn"]
        assert entry["metadata_sha256"] == sha256_hex(new_metadata)
        assert entry["table_count"] == 3
        assert entry["field_count"] == 6
        assert entry["generated_at"] != "2026-01-01T00:00:00Z"
        assert entry["apk_url"] == NEW_APK_URL
        assert entry["version_code"] == 367
        assert parse_github_output(gh) == {"changed": "true"}

    def test_force_regenerates_when_source_unchanged(self, tmp_path, monkeypatch, capsys):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        write_state(tmp_path / "prev.json", generated_cn_state(metadata))
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(gameinfo_body(APK_URL, 366, len(apk))),
                APK_URL: FakeResource(apk, etag='"etag-1"'),
            }
        )
        assert sync.main(cli_args(tmp_path, extra=("--force",)), http=fake) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "cn")
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        assert state["cn"]["table_count"] == 3
        assert state["cn"]["generated_at"] != "2026-01-01T00:00:00Z"
        assert "已生成" in capsys.readouterr().out

    def test_config_fallback_end_to_end(self, tmp_path, monkeypatch):
        metadata = build_metadata(2, "Cfg")
        apk = make_apk_bytes(metadata)
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    get_error=sync.HttpError("gameinfo 模拟 503", status=503)
                ),
                sync.CN_CONFIG_URL: FakeResource(config_body(APK_URL)),
                APK_URL: FakeResource(apk),
            }
        )
        assert sync.main(cli_args(tmp_path), http=fake) == 0
        out = tmp_path / "out"
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        entry = state["cn"]
        assert entry["source"] == "biligame-config"
        assert entry["apk_url"] == APK_URL
        assert entry["app_version"] == "12.6.1"
        assert "version_code" not in entry
        assert entry["apk_size"] == len(apk)
        assert entry["table_count"] == 2
        assert entry["field_count"] == 4
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "cn")

    def test_config_fallback_keeps_previous_version_code_for_same_url(
        self, tmp_path
    ):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        prev = generated_cn_state(metadata)
        prev["cn"]["source"] = "biligame-gameinfo"
        write_state(tmp_path / "prev.json", prev)
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(
                    get_error=sync.HttpError("gameinfo 模拟 503", status=503)
                ),
                sync.CN_CONFIG_URL: FakeResource(config_body(APK_URL)),
                APK_URL: FakeResource(apk),
            }
        )
        # 同一 URL/versionCode 本会命中「客户端未变化」跳过；--force 强制重新生成，
        # 此时来源变为 biligame-config，versionCode 仍应沿用旧 state 的值。
        assert sync.main(cli_args(tmp_path, extra=("--force",)), http=fake) == 0
        out = tmp_path / "out"
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["cn"]
        assert entry["source"] == "biligame-config"
        assert entry["version_code"] == 366
        assert entry["metadata_sha256"] == sha256_hex(metadata)

    @pytest.mark.parametrize(
        "advertise, expect_range_get",
        [("none", False), (None, True), ("bytes", True)],
    )
    def test_full_download_fallback_when_range_unavailable(
        self, tmp_path, advertise, expect_range_get
    ):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(gameinfo_body(APK_URL, 366, len(apk))),
                APK_URL: FakeResource(
                    apk, supports_range=False, advertise_ranges=advertise
                ),
            }
        )
        assert sync.main(cli_args(tmp_path), http=fake) == 0
        out = tmp_path / "out"
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        entry = state["cn"]
        assert entry["artifact_sha256"] == sha256_hex(apk)
        assert entry["apk_size"] == len(apk)
        assert entry["table_count"] == 3
        apk_gets = fake.calls(APK_URL, "GET")
        range_gets = [request for request in apk_gets if "Range" in request["headers"]]
        full_gets = [request for request in apk_gets if "Range" not in request["headers"]]
        assert bool(range_gets) is expect_range_get
        assert len(full_gets) == 1
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "cn")

    def test_full_download_blocked_by_size_cap(self, tmp_path, monkeypatch, capsys):
        apk = make_apk_bytes(build_metadata(3))
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(gameinfo_body(APK_URL, 366, len(apk))),
                APK_URL: FakeResource(
                    apk, supports_range=False, advertise_ranges="none"
                ),
            }
        )
        args = cli_args(tmp_path, extra=("--max-download-bytes", "100"))
        assert sync.main(args, http=fake) == 1
        assert "超过下载上限" in capsys.readouterr().err
        # 预检就拒绝：没有发起任何整包 GET。
        assert fake.calls(APK_URL, "GET") == []
        assert parse_github_output(gh) == {}
        assert not (tmp_path / "out" / "rainbow-state.json").exists()


# ===========================================================================
# 手动 URL 来源
# ===========================================================================


class TestManualUrlFlow:
    def test_manual_url_range_success_for_tw(self, tmp_path, monkeypatch):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        fake = FakeHttp(
            {
                TW_URL: FakeResource(
                    apk,
                    etag='"tw-etag"',
                    last_modified="Tue, 01 Dec 2026 00:00:00 GMT",
                )
            }
        )
        args = cli_args(
            tmp_path, regions="tw", extra=("--apk-url", TW_URL)
        )
        assert sync.main(args, http=fake) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow_tw.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "tw")
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        entry = state["tw"]
        assert entry["source"] == "manual-url"
        assert entry["apk_url"] == TW_URL
        assert entry["app_version"] == "6.0.1"
        assert entry["apk_size"] == len(apk)
        assert entry["apk_etag"] == '"tw-etag"'
        assert entry["apk_last_modified"] == "Tue, 01 Dec 2026 00:00:00 GMT"
        assert entry["metadata_sha256"] == sha256_hex(metadata)
        assert entry["table_count"] == 3
        assert entry["field_count"] == 6
        assert "artifact_sha256" not in entry
        assert "version_code" not in entry
        assert parse_github_output(gh) == {"changed": "true"}

    def test_manual_url_nested_apks_falls_back_to_full_download(self, tmp_path):
        metadata = build_metadata(3)
        package = make_nested_package_bytes(metadata)
        fake = FakeHttp(
            {
                TW_URL: FakeResource(package, etag='"apks-etag"'),
            }
        )
        args = cli_args(tmp_path, regions="tw", extra=("--apk-url", TW_URL))
        assert sync.main(args, http=fake) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow_tw.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "tw")
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        entry = state["tw"]
        assert entry["source"] == "manual-url"
        assert entry["artifact_sha256"] == sha256_hex(package)
        assert entry["apk_size"] == len(package)
        assert entry["table_count"] == 3
        apk_gets = fake.calls(TW_URL, "GET")
        assert any("Range" in request["headers"] for request in apk_gets)
        assert any("Range" not in request["headers"] for request in apk_gets)

    def test_manual_url_rejects_multiple_regions(self, tmp_path):
        fake = FakeHttp()
        args = cli_args(tmp_path, regions="cn,tw", extra=("--apk-url", TW_URL))
        assert sync.main(args, http=fake) == 1
        assert fake.requests == []

    @pytest.mark.parametrize(
        "url",
        ["http://example.test/a.apk", "file:///C:/a.apk", "ftp://example.test/a.apk"],
    )
    def test_manual_url_rejects_non_https(self, tmp_path, url, capsys):
        fake = FakeHttp()
        args = cli_args(tmp_path, extra=("--apk-url", url))
        assert sync.main(args, http=fake) == 1
        assert fake.requests == []
        assert "仅允许 https" in capsys.readouterr().err

    def test_apk_url_and_apk_file_together_are_rejected(self, tmp_path, capsys):
        fake = FakeHttp()
        args = cli_args(
            tmp_path, extra=("--apk-url", TW_URL, "--apk-file", str(tmp_path / "x.apk"))
        )
        assert sync.main(args, http=fake) == 1
        assert fake.requests == []
        assert "不能同时使用" in capsys.readouterr().err

    def test_manual_url_rejects_non_https_before_any_request(self, tmp_path):
        fake = FakeHttp()
        args = cli_args(tmp_path, extra=("--apk-url", "http://example.test/a.apk"))
        assert sync.main(args, http=fake) == 1
        assert fake.requests == []

    def test_manual_url_nested_package_blocked_by_size_cap(self, tmp_path, capsys):
        package = make_nested_package_bytes(build_metadata(3))
        fake = FakeHttp({TW_URL: FakeResource(package)})
        args = cli_args(
            tmp_path,
            regions="tw",
            extra=("--apk-url", TW_URL, "--max-download-bytes", "100"),
        )
        assert sync.main(args, http=fake) == 1
        err = capsys.readouterr().err
        assert "超过下载上限" in err
        assert fake.calls(TW_URL, "GET") and all(
            "Range" in request["headers"] for request in fake.calls(TW_URL, "GET")
        )
        assert not (tmp_path / "out" / "rainbow-state.json").exists()

    def test_manual_url_pointing_to_direct_metadata_file(self, tmp_path):
        metadata = build_metadata(2, "Direct")
        url = "https://example.test/tw/global-metadata.dat"
        fake = FakeHttp({url: FakeResource(metadata, etag='"meta-etag"')})
        args = cli_args(tmp_path, regions="tw", extra=("--apk-url", url))
        assert sync.main(args, http=fake) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow_tw.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "tw")
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["tw"]
        assert entry["source"] == "manual-url"
        assert entry["apk_url"] == url
        assert entry["metadata_sha256"] == sha256_hex(metadata)
        assert entry["artifact_sha256"] == sha256_hex(metadata)
        assert entry["apk_size"] == len(metadata)
        assert entry["table_count"] == 2
        # Range 尝试失败后回退到整包（此处即 metadata 本体）下载。
        apk_gets = fake.calls(url, "GET")
        assert any("Range" not in request["headers"] for request in apk_gets)

    def test_manual_url_switching_from_auto_cleans_stale_fields(self, tmp_path):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        write_state(tmp_path / "prev.json", generated_cn_state(metadata))
        fake = FakeHttp({OTHER_URL: FakeResource(apk, etag='"mirror-etag"')})
        args = cli_args(tmp_path, extra=("--apk-url", OTHER_URL))
        assert sync.main(args, http=fake) == 0
        out = tmp_path / "out"
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["cn"]
        assert entry["source"] == "manual-url"
        assert entry["apk_url"] == OTHER_URL
        # 旧来源（自动源）的 version_code 不应残留；生成信息保留。
        assert "version_code" not in entry
        assert "artifact_sha256" not in entry
        assert entry["generated_at"] == "2026-01-01T00:00:00Z"
        assert entry["table_count"] == 3
        assert not (out / "lib" / "pcr_data" / "data" / "rainbow.json").exists()


# ===========================================================================
# 本地文件来源
# ===========================================================================


class TestLocalFileFlow:
    def test_direct_metadata_file(self, tmp_path, monkeypatch):
        metadata = build_metadata(3)
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        args = cli_args(tmp_path, regions="tw", extra=("--apk-file", str(meta_file)))
        assert sync.main(args) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow_tw.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "tw")
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["tw"]
        assert set(entry) == {
            "source",
            "input",
            "metadata_sha256",
            "table_count",
            "field_count",
            "generated_at",
            "checked_at",
        }
        assert entry["source"] == "manual-metadata"
        assert entry["input"] == "global-metadata.dat"
        assert entry["metadata_sha256"] == sha256_hex(metadata)
        assert entry["table_count"] == 3
        assert entry["field_count"] == 6
        assert entry["generated_at"].endswith("Z")
        assert parse_github_output(gh) == {"changed": "true"}
        assert meta_file.read_bytes() == metadata  # 输入文件不被修改

    def test_metadata_with_arbitrary_name_is_detected_by_magic(self, tmp_path):
        metadata = build_metadata(2, "Mag")
        meta_file = tmp_path / "payload.bin"
        meta_file.write_bytes(metadata)
        args = cli_args(tmp_path, extra=("--apk-file", str(meta_file)))
        assert sync.main(args) == 0
        out = tmp_path / "out"
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["cn"]
        assert entry["source"] == "manual-metadata"
        assert entry["input"] == "payload.bin"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "cn")

    def test_local_apk_records_artifact_and_version_fields(self, tmp_path):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        apk_file = tmp_path / "gzlj_12.7.0_20270105_101010_abcde_040000.apk"
        apk_file.write_bytes(apk)
        args = cli_args(tmp_path, extra=("--apk-file", str(apk_file)))
        assert sync.main(args) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "cn")
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["cn"]
        assert entry["source"] == "manual-file"
        assert entry["input"] == apk_file.name
        assert entry["app_version"] == "12.7.0"
        assert entry["apk_build"] == "20270105_101010"
        assert entry["apk_build_hash"] == "abcde"
        assert entry["apk_build_seq"] == "040000"
        assert entry["apk_size"] == len(apk)
        assert entry["artifact_sha256"] == sha256_hex(apk)
        assert entry["metadata_sha256"] == sha256_hex(metadata)
        assert entry["table_count"] == 3
        assert entry["field_count"] == 6

    @pytest.mark.parametrize(
        "suffix, inner_name",
        [(".apks", "base.apk"), (".xapk", "com.example.app.apk")],
    )
    def test_nested_packages_use_decoder_load_package(self, tmp_path, suffix, inner_name):
        metadata = build_metadata(2, "Nest")
        package = make_nested_package_bytes(metadata, inner_name=inner_name)
        package_file = tmp_path / f"PrincessConnect_6.0.1{suffix}"
        package_file.write_bytes(package)
        args = cli_args(tmp_path, regions="tw", extra=("--apk-file", str(package_file)))
        assert sync.main(args) == 0
        out = tmp_path / "out"
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow_tw.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "tw")
        entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["tw"]
        assert entry["source"] == "manual-file"
        assert entry["app_version"] == "6.0.1"
        assert entry["artifact_sha256"] == sha256_hex(package)
        assert entry["metadata_sha256"] == sha256_hex(metadata)
        assert entry["table_count"] == 2
        assert entry["field_count"] == 4

    def test_missing_local_file_fails_cleanly(self, tmp_path, monkeypatch, capsys):
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        args = cli_args(tmp_path, extra=("--apk-file", str(tmp_path / "nope.apk")))
        assert sync.main(args) == 1
        assert "不存在" in capsys.readouterr().err
        assert parse_github_output(gh) == {}
        assert not (tmp_path / "out").exists()

    def test_invalid_package_fails_cleanly(self, tmp_path, capsys):
        bad = tmp_path / "bad.apk"
        bad.write_bytes(b"this is not a zip archive")
        args = cli_args(tmp_path, extra=("--apk-file", str(bad)))
        assert sync.main(args) == 1
        err = capsys.readouterr().err
        assert "无法从安装包读取" in err
        assert "global-metadata.dat" in err
        assert not (tmp_path / "out").exists()

    def test_same_input_twice_is_idempotent(self, tmp_path, monkeypatch, capsys):
        metadata = build_metadata(3)
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        out = tmp_path / "out"
        args = cli_args(tmp_path, extra=("--apk-file", str(meta_file)))
        assert sync.main(args) == 0
        state_before = (out / "rainbow-state.json").read_bytes()
        mapping_before = (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_bytes()
        # 模拟 workflow：下一轮把上一轮生成的 state 作为输入。
        next_state = tmp_path / "next-prev.json"
        next_state.write_bytes(state_before)
        capsys.readouterr()
        args2 = cli_args(
            tmp_path, state=next_state, extra=("--apk-file", str(meta_file))
        )
        assert sync.main(args2) == 0
        assert "state 无需更新" in capsys.readouterr().out
        assert (out / "rainbow-state.json").read_bytes() == state_before
        assert (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_bytes() == mapping_before
        lines = gh.read_text(encoding="utf-8").splitlines()
        assert lines == ["changed=true", "changed=false"]

    def test_force_regenerates_even_if_unchanged(self, tmp_path, monkeypatch):
        metadata = build_metadata(3)
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        out = tmp_path / "out"
        assert sync.main(cli_args(tmp_path, extra=("--apk-file", str(meta_file)))) == 0
        next_state = tmp_path / "next-prev.json"
        next_state.write_bytes((out / "rainbow-state.json").read_bytes())
        args2 = cli_args(
            tmp_path,
            state=next_state,
            extra=("--apk-file", str(meta_file), "--force"),
        )
        assert sync.main(args2) == 0
        lines = gh.read_text(encoding="utf-8").splitlines()
        assert lines == ["changed=true", "changed=true"]
        generated = json.loads(
            (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
        )
        assert generated == decode.build_mapping(metadata, "cn")

    def test_dry_run_still_writes_staging_and_reports_changed(
        self, tmp_path, monkeypatch, capsys
    ):
        metadata = build_metadata(2, "Dry")
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        out = tmp_path / "out"
        args = cli_args(tmp_path, extra=("--apk-file", str(meta_file), "--dry-run"))
        assert sync.main(args) == 0
        assert (out / "rainbow-state.json").is_file()
        assert (out / "lib" / "pcr_data" / "data" / "rainbow.json").is_file()
        assert parse_github_output(gh) == {"changed": "true"}
        assert "dry-run" in capsys.readouterr().out

    def test_input_state_is_not_modified_and_other_regions_are_preserved(
        self, tmp_path
    ):
        metadata = build_metadata(3)
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        prev = {
            "schema": 1,
            "cn": {
                "source": "biligame-gameinfo",
                "version_code": 366,
                "apk_url": APK_URL,
                "metadata_sha256": "0" * 64,
                "table_count": 3,
                "field_count": 6,
                "generated_at": "2026-01-01T00:00:00Z",
            },
            "tw": {
                "source": "manual-url",
                "apk_url": TW_URL,
                "metadata_sha256": "f" * 64,
                "table_count": 993,
                "field_count": 10903,
                "generated_at": "2026-01-01T00:00:00Z",
            },
            "unknown": {"junk": True},
        }
        prev_path = tmp_path / "prev.json"
        write_state(prev_path, prev)
        before = prev_path.read_bytes()
        args = cli_args(tmp_path, extra=("--apk-file", str(meta_file)))
        assert sync.main(args) == 0
        assert prev_path.read_bytes() == before
        out = tmp_path / "out"
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        assert state["tw"] == prev["tw"]
        assert state["cn"]["metadata_sha256"] == sha256_hex(metadata)
        assert "unknown" not in state

    def test_state_path_equal_to_output_state_is_rejected(self, tmp_path, capsys):
        out = tmp_path / "out"
        out.mkdir()
        state_path = out / "rainbow-state.json"
        state_path.write_bytes(b"ORIGINAL\n")
        args = cli_args(tmp_path, state=state_path, out=out)
        assert sync.main(args) == 1
        assert "输入 state" in capsys.readouterr().err
        assert state_path.read_bytes() == b"ORIGINAL\n"

    def test_tw_without_manual_source_is_skipped(self, tmp_path, monkeypatch, capsys):
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        fake = FakeHttp()
        args = cli_args(tmp_path, regions="tw")
        assert sync.main(args, http=fake) == 0
        assert fake.requests == []
        assert parse_github_output(gh) == {"changed": "false"}
        output = capsys.readouterr().out
        assert "跳过" in output
        assert "changed=false" in output
        assert not (tmp_path / "out").exists()

    def test_cn_and_tw_auto_runs_cn_and_skips_tw(self, tmp_path):
        metadata = build_metadata(3)
        apk = make_apk_bytes(metadata)
        fake = FakeHttp(
            {
                sync.CN_GAMEINFO_URL: FakeResource(gameinfo_body(APK_URL, 366, len(apk))),
                APK_URL: FakeResource(apk),
            }
        )
        args = cli_args(tmp_path, regions="cn,tw")
        assert sync.main(args, http=fake) == 0
        out = tmp_path / "out"
        state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        assert set(state) == {"schema", "cn"}
        assert (out / "lib" / "pcr_data" / "data" / "rainbow.json").is_file()
        assert not (out / "lib" / "pcr_data" / "data" / "rainbow_tw.json").exists()

    def test_no_change_leaves_existing_out_dir_untouched(
        self, tmp_path, monkeypatch, capsys
    ):
        out = tmp_path / "out"
        mapping, state = sentinel_out(out)
        gh = tmp_path / "gh.txt"
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        assert sync.main(cli_args(tmp_path, regions="tw")) == 0
        assert mapping.read_bytes() == b"OLD MAPPING\n"
        assert state.read_bytes() == b"OLD STATE\n"
        assert parse_github_output(gh) == {"changed": "false"}

    def test_invalid_prev_state_is_ignored_with_warning(self, tmp_path, capsys):
        prev = tmp_path / "prev.json"
        prev.write_text("{not json", encoding="utf-8")
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(build_metadata(2, "BadState"))
        args = cli_args(tmp_path, extra=("--apk-file", str(meta_file)))
        assert sync.main(args) == 0
        output = capsys.readouterr().out
        assert "按空 state 处理" in output
        state = json.loads((tmp_path / "out" / "rainbow-state.json").read_text(encoding="utf-8"))
        assert state["cn"]["table_count"] == 2

    def test_missing_and_extra_regions_validation(self, tmp_path, capsys):
        assert sync.main(cli_args(tmp_path, regions="xx")) == 1
        assert "非法区服" in capsys.readouterr().err
        assert sync.main(cli_args(tmp_path, regions="")) == 1
        assert "不能为空" in capsys.readouterr().err
        assert sync.main(cli_args(tmp_path, regions="cn", extra=("--max-download-bytes", "-1"))) == 1
        assert "--max-download-bytes" in capsys.readouterr().err
        assert sync.main(cli_args(tmp_path, regions="cn", extra=("--min-table-ratio", "1.5"))) == 1
        assert "--min-table-ratio" in capsys.readouterr().err
        assert sync.main(cli_args(tmp_path, regions="cn", extra=("--min-table-ratio", "0"))) == 1


class TestParseRegions:
    def test_dedupes_and_normalizes(self):
        assert sync.parse_regions(" CN , tw,cn ") == ["cn", "tw"]
        assert sync.parse_regions("tw") == ["tw"]

    def test_rejects_unknown_and_empty(self):
        with pytest.raises(sync.SyncError, match="非法区服"):
            sync.parse_regions("cn,jp")
        with pytest.raises(sync.SyncError, match="不能为空"):
            sync.parse_regions(" , ")


# ===========================================================================
# state 读取
# ===========================================================================


class TestStateLoading:
    def test_missing_file_is_empty(self, tmp_path):
        assert sync.load_state(tmp_path / "nope.json") == ({}, [])

    @pytest.mark.parametrize("text", ["{not json", "[]", '"text"', "\xff\xfe"])
    def test_bad_state_is_ignored_with_warning(self, tmp_path, text):
        path = tmp_path / "prev.json"
        path.write_bytes(text.encode("latin-1"))
        state, warnings = sync.load_state(path)
        assert state == {}
        assert warnings and "按空 state" in warnings[0]

    def test_unknown_keys_and_bad_region_entries_are_dropped(self, tmp_path):
        path = tmp_path / "prev.json"
        write_state(
            path,
            {
                "schema": 2,
                "cn": {"source": "x"},
                "tw": "not-an-object",
                "other": {"source": "y"},
            },
        )
        state, warnings = sync.load_state(path)
        assert state == {"cn": {"source": "x"}}
        assert any("schema" in warning for warning in warnings)
        assert any("tw" in warning for warning in warnings)

    def test_state_directory_is_rejected(self, tmp_path):
        with pytest.raises(sync.SyncError, match="不是文件"):
            sync.load_state(tmp_path)

    def test_merge_state_only_unchanged(self):
        prev = {
            "source": "manual-metadata",
            "input": "global-metadata.dat",
            "metadata_sha256": "a" * 64,
            "table_count": 3,
            "field_count": 6,
            "generated_at": "2026-01-01T00:00:00Z",
            "checked_at": "2026-01-02T00:00:00Z",
        }
        src = {
            "source": "manual-metadata",
            "input": "global-metadata.dat",
            "metadata_sha256": "a" * 64,
        }
        entry, changed = sync.merge_state_only(prev, src, "2026-01-03T00:00:00Z")
        assert changed is False
        assert entry == prev

    def test_merge_state_only_updates_checked_at_when_changed(self):
        prev = {
            "source": "biligame-gameinfo",
            "apk_url": APK_URL,
            "version_code": 366,
            "metadata_sha256": "a" * 64,
            "table_count": 3,
            "field_count": 6,
            "generated_at": "2026-01-01T00:00:00Z",
            "checked_at": "2026-01-02T00:00:00Z",
        }
        src = {
            "source": "biligame-gameinfo",
            "apk_url": APK_URL,
            "version_code": 367,
            "metadata_sha256": "a" * 64,
        }
        entry, changed = sync.merge_state_only(prev, src, "2026-01-03T00:00:00Z")
        assert changed is True
        assert entry["version_code"] == 367
        assert entry["checked_at"] == "2026-01-03T00:00:00Z"
        assert entry["generated_at"] == "2026-01-01T00:00:00Z"
        assert entry["table_count"] == 3


class TestAtomicWriteMany:
    def test_replaces_all_files_on_success(self, tmp_path):
        first = tmp_path / "a.txt"
        second = tmp_path / "nested" / "b.txt"
        first.write_bytes(b"OLD A")
        second.parent.mkdir()
        second.write_bytes(b"OLD B")
        sync.atomic_write_many([(first, b"NEW A"), (second, b"NEW B")])
        assert first.read_bytes() == b"NEW A"
        assert second.read_bytes() == b"NEW B"
        assert not list(tmp_path.rglob("*.tmp"))

    def test_failure_before_replace_leaves_existing_files_untouched(self, tmp_path):
        first = tmp_path / "a.txt"
        second = tmp_path / "b.txt"
        first.write_bytes(b"OLD A")
        second.write_bytes(b"OLD B")
        with pytest.raises(TypeError):
            # 第二个数据故意不是 bytes：写入临时文件阶段失败，不得替换任何目标文件。
            sync.atomic_write_many([(first, b"NEW A"), (second, "not-bytes")])  # type: ignore[list-item]
        assert first.read_bytes() == b"OLD A"
        assert second.read_bytes() == b"OLD B"
        assert not list(tmp_path.rglob("*.tmp"))


# ===========================================================================
# 结果校验
# ===========================================================================


class TestValidateMapping:
    def test_valid_mapping(self, tmp_path):
        path = tmp_path / "rainbow.json"
        path.write_text(json.dumps(mapping_payload(3), ensure_ascii=False), encoding="utf-8")
        tables, fields = sync.validate_mapping(path, "cn")
        assert (tables, fields) == (3, 6)

    @pytest.mark.parametrize(
        "data, message",
        [
            ({}, "为空"),
            ([], "为空"),
            ({table_hash("x"): {}}, "不是非空对象"),
            ({table_hash("x"): []}, "不是非空对象"),
            ({table_hash("x"): {"--table_name": "x"}}, "没有任何列映射"),
            (
                {table_hash("x"): {column_hash("c"): "c"}},
                "--table_name",
            ),
            (
                {table_hash("x"): {column_hash("c"): "c", "--table_name": "Bad-Name"}},
                "--table_name",
            ),
            (
                {table_hash("x"): {column_hash("c"): "c", "--table_name": ""}},
                "--table_name",
            ),
            (
                {"not-a-table": {column_hash("c"): "c", "--table_name": "x"}},
                "表键格式错误",
            ),
            (
                {table_hash("x"): {"not-a-column": "c", "--table_name": "x"}},
                "列键格式错误",
            ),
            (
                {table_hash("x"): {column_hash("c"): "", "--table_name": "x"}},
                "列名不是非空字符串",
            ),
            (
                {table_hash("x"): {column_hash("c"): 123, "--table_name": "x"}},
                "列名不是非空字符串",
            ),
            (
                {
                    table_hash("a"): {column_hash("c1"): "c", "--table_name": "same"},
                    table_hash("b"): {column_hash("c2"): "c", "--table_name": "same"},
                },
                "重复",
            ),
        ],
    )
    def test_invalid_structure_is_rejected(self, tmp_path, data, message):
        path = tmp_path / "rainbow.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(sync.ValidationError, match=message):
            sync.validate_mapping(path, "cn")

    def test_malformed_json_is_rejected(self, tmp_path):
        path = tmp_path / "rainbow.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(sync.ValidationError, match="不是合法 JSON"):
            sync.validate_mapping(path, "cn")

    def test_missing_file_is_rejected(self, tmp_path):
        with pytest.raises(sync.ValidationError, match="无法读取"):
            sync.validate_mapping(tmp_path / "missing.json", "cn")

    def test_table_drop_threshold_boundary(self, tmp_path):
        path = tmp_path / "rainbow.json"
        path.write_text(json.dumps(mapping_payload(9)), encoding="utf-8")
        # 9 >= 10 * 0.9：刚好达到阈值，允许。
        assert sync.validate_mapping(path, "cn", prev_tables=10, min_ratio=0.9)[0] == 9
        with pytest.raises(sync.ValidationError, match="表数量骤降"):
            sync.validate_mapping(path, "cn", prev_tables=11, min_ratio=0.9)

    def test_table_drop_threshold_is_configurable(self, tmp_path):
        path = tmp_path / "rainbow.json"
        path.write_text(json.dumps(mapping_payload(5)), encoding="utf-8")
        with pytest.raises(sync.ValidationError, match="表数量骤降"):
            sync.validate_mapping(path, "cn", prev_tables=10, min_ratio=0.9)
        tables, fields = sync.validate_mapping(
            path, "cn", prev_tables=10, min_ratio=0.5
        )
        assert (tables, fields) == (5, 10)

    def test_no_previous_table_count_skips_threshold(self, tmp_path):
        path = tmp_path / "rainbow.json"
        path.write_text(json.dumps(mapping_payload(1)), encoding="utf-8")
        assert sync.validate_mapping(path, "cn", prev_tables=None) == (1, 2)
        assert sync.validate_mapping(path, "cn", prev_tables=0) == (1, 2)
        assert sync.validate_mapping(path, "cn", prev_tables=-5) == (1, 2)


class TestValidationFailuresEndToEnd:
    def _setup(self, tmp_path, monkeypatch, spec, *, prev_tables=10):
        metadata = build_metadata(2, "Fake")
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        decoder = install_fake_decoder(tmp_path, monkeypatch, spec)
        prev = {
            "schema": 1,
            "cn": {
                "source": "manual-metadata",
                "input": "global-metadata.dat",
                # 与当前 metadata 不同，确保会调用（假）解码器重新生成。
                "metadata_sha256": "0" * 64,
                "table_count": prev_tables,
                "field_count": 20,
                "generated_at": "2026-01-01T00:00:00Z",
            },
        }
        write_state(tmp_path / "prev.json", prev)
        out = tmp_path / "out"
        mapping, state = sentinel_out(out)
        gh = tmp_path / "gh.txt"
        gh.write_text("previous=1\n", encoding="utf-8")
        monkeypatch.setenv("GITHUB_OUTPUT", str(gh))
        return meta_file, decoder, out, mapping, state, gh

    @pytest.mark.parametrize(
        "spec, message",
        [
            (
                {"cn": {"mapping": {}}},
                "为空",
            ),
            (
                {"cn": {"raw": "{not json"}},
                "不是合法 JSON",
            ),
            (
                {"cn": {"raw": json.dumps({"v1_" + "0" * 64: {"--table_name": "x"}})}},
                "没有任何列映射",
            ),
            (
                {"cn": {"mapping": mapping_payload(8)}},
                "表数量骤降",
            ),
        ],
    )
    def test_bad_generated_output_keeps_existing_out_dir(
        self, tmp_path, monkeypatch, capsys, spec, message
    ):
        _, decoder, out, mapping, state, gh = self._setup(tmp_path, monkeypatch, spec)
        args = cli_args(tmp_path, extra=("--apk-file", str(tmp_path / "global-metadata.dat")))
        args[args.index(str(DECODER_PATH))] = str(decoder)
        assert sync.main(args) == 1
        err = capsys.readouterr().err
        assert message in err
        assert mapping.read_bytes() == b"OLD MAPPING\n"
        assert state.read_bytes() == b"OLD STATE\n"
        assert gh.read_text(encoding="utf-8") == "previous=1\n"

    def test_decoder_failure_keeps_existing_out_dir(self, tmp_path, monkeypatch, capsys):
        spec = {"cn": {"fail": "模拟解码失败", "code": 2, "stdout": "decoder stdout"}}
        _, decoder, out, mapping, state, gh = self._setup(tmp_path, monkeypatch, spec)
        args = cli_args(tmp_path, extra=("--apk-file", str(tmp_path / "global-metadata.dat")))
        args[args.index(str(DECODER_PATH))] = str(decoder)
        assert sync.main(args) == 1
        err = capsys.readouterr().err
        assert "解码器生成失败" in err
        assert "模拟解码失败" in err
        assert "退出码 2" in err
        assert mapping.read_bytes() == b"OLD MAPPING\n"
        assert state.read_bytes() == b"OLD STATE\n"
        assert gh.read_text(encoding="utf-8") == "previous=1\n"

    def test_lowered_table_ratio_is_accepted(self, tmp_path, monkeypatch):
        spec = {"cn": {"mapping": mapping_payload(5)}}
        _, decoder, out, mapping, state, gh = self._setup(
            tmp_path, monkeypatch, spec, prev_tables=10
        )
        args = cli_args(
            tmp_path,
            extra=(
                "--apk-file", str(tmp_path / "global-metadata.dat"),
                "--min-table-ratio", "0.5",
            ),
        )
        args[args.index(str(DECODER_PATH))] = str(decoder)
        assert sync.main(args) == 0
        # GITHUB_OUTPUT 是追加写入：原有内容保留，只追加 changed。
        assert parse_github_output(gh) == {"previous": "1", "changed": "true"}
        new_state = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))
        assert new_state["cn"]["table_count"] == 5
        assert new_state["cn"]["field_count"] == 10
        generated = json.loads(mapping.read_text(encoding="utf-8"))
        assert generated == mapping_payload(5)


# ===========================================================================
# 命令行入口
# ===========================================================================


def run_cli_subprocess(*args: str, cwd: Path | None = None, env: dict | None = None):
    environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    environment.pop("GITHUB_OUTPUT", None)
    if env:
        environment.update(env)
    return subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd) if cwd is not None else None,
        env=environment,
        check=False,
    )


class TestCli:
    def test_help_exits_zero(self):
        result = run_cli_subprocess(str(TOOL_PATH), "--help")
        assert result.returncode == 0
        assert "usage:" in result.stdout
        assert "--max-download-bytes" in result.stdout

    def test_missing_required_args_exits_one(self):
        result = run_cli_subprocess(str(TOOL_PATH))
        assert result.returncode == 1
        assert "--state" in result.stderr

    def test_invalid_region_exits_one(self, tmp_path):
        result = run_cli_subprocess(
            str(TOOL_PATH),
            "--regions", "jp",
            "--state", str(tmp_path / "prev.json"),
            "--out-dir", str(tmp_path / "out"),
            cwd=ROOT,
        )
        assert result.returncode == 1
        assert "非法区服" in result.stderr

    def test_invalid_http_url_exits_one_without_network(self, tmp_path):
        result = run_cli_subprocess(
            str(TOOL_PATH),
            "--regions", "cn",
            "--state", str(tmp_path / "prev.json"),
            "--out-dir", str(tmp_path / "out"),
            "--apk-url", "http://example.test/a.apk",
            cwd=ROOT,
        )
        assert result.returncode == 1
        assert "仅允许 https" in result.stderr

    def test_module_invocation_generates_and_writes_github_output(self, tmp_path):
        metadata = build_metadata(2, "Mod")
        meta_file = tmp_path / "global-metadata.dat"
        meta_file.write_bytes(metadata)
        gh = tmp_path / "gh.txt"
        result = run_cli_subprocess(
            "-m", "tools.rainbow_sync",
            "--regions", "tw",
            "--state", str(tmp_path / "prev.json"),
            "--out-dir", str(tmp_path / "out"),
            "--decoder", str(DECODER_PATH),
            "--apk-file", str(meta_file),
            cwd=ROOT,
            env={"GITHUB_OUTPUT": str(gh)},
        )
        assert result.returncode == 0, result.stderr
        assert parse_github_output(gh) == {"changed": "true"}
        assert (tmp_path / "out" / "lib" / "pcr_data" / "data" / "rainbow_tw.json").is_file()
        assert "changed=true" in result.stdout

    def test_script_invocation_local_apk(self, tmp_path):
        metadata = build_metadata(2, "Script")
        apk = tmp_path / "client.apk"
        apk.write_bytes(make_apk_bytes(metadata))
        gh = tmp_path / "gh.txt"
        result = run_cli_subprocess(
            str(TOOL_PATH),
            "--regions", "cn",
            "--state", str(tmp_path / "prev.json"),
            "--out-dir", str(tmp_path / "out"),
            "--decoder", str(DECODER_PATH),
            "--apk-file", str(apk),
            cwd=ROOT,
            env={"GITHUB_OUTPUT": str(gh)},
        )
        assert result.returncode == 0, result.stderr
        assert parse_github_output(gh) == {"changed": "true"}
        generated = json.loads(
            (tmp_path / "out" / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(
                encoding="utf-8"
            )
        )
        assert generated == decode.build_mapping(metadata, "cn")


# ===========================================================================
# workflow 文件
# ===========================================================================


class TestWorkflowFile:
    def test_workflow_exists(self):
        assert WORKFLOW_PATH.is_file()

    def test_workflow_contains_required_guards(self):
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        required = [
            "workflow_dispatch:",
            "schedule:",
            "cron:",
            "inputs.regions || 'cn'",
            "inputs.dry_run != true",
            "steps.sync.outputs.changed == 'true'",
            "fetch-depth: 0",
            'python-version: "3.12"',
            "contents: write",
            "issues: write",
            "group: rainbow-auto",
            "cancel-in-progress: false",
            "timeout-minutes: 30",
            "git reset --hard HEAD",
            "git checkout -B rainbow-auto",
            "git push origin HEAD:refs/heads/rainbow-auto",
            "if: always()",
            "if: failure()",
            "if-no-files-found: ignore",
            "GITHUB_STEP_SUMMARY",
            "gh issue list",
            "gh issue comment",
            "gh issue create",
            "rainbow-output",
            "max_download_mb",
        ]
        for needle in required:
            assert needle in text, f"workflow 缺少：{needle}"
        assert "git push --force" not in text
        assert "git push -f" not in text
        # 发布步骤显式只推送 rainbow-auto；不存在向 main 的 push。
        assert "refs/heads/main:refs/heads/main" not in text
        assert "git push origin main" not in text

    def test_workflow_yaml_parses(self):
        yaml = pytest.importorskip("yaml")
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        # safe_load 按 YAML 1.1 会把裸键 on 解析成布尔 True；两种都兼容。
        data = yaml.safe_load(text)
        assert isinstance(data, dict)
        triggers = data.get("on", data.get(True))
        assert isinstance(triggers, dict)
        assert "schedule" in triggers
        assert "workflow_dispatch" in triggers
        inputs = triggers["workflow_dispatch"]["inputs"]
        assert set(inputs) >= {"regions", "apk_url", "force", "dry_run", "max_download_mb"}
        assert inputs["regions"]["default"] == "cn"
        assert data["permissions"] == {"contents": "write", "issues": "write"}
        assert data["concurrency"] == {"group": "rainbow-auto", "cancel-in-progress": False}
        job = data["jobs"]["update"]
        assert job["timeout-minutes"] == 30
        steps = job["steps"]
        assert any(step.get("id") == "sync" for step in steps)
        publish = next(
            step for step in steps if step.get("name") == "Publish to rainbow-auto"
        )
        assert "inputs.dry_run != true" in publish["if"]
        assert "steps.sync.outputs.changed == 'true'" in publish["if"]
        checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout"))
        assert checkout["with"]["fetch-depth"] == 0
        upload = next(
            step for step in steps if step.get("uses", "").startswith("actions/upload-artifact")
        )
        assert upload["if"] == "always()"
        assert upload["with"]["if-no-files-found"] == "ignore"


# ===========================================================================
# 真实安装包回归（文件不存在则跳过；不访问网络）
# ===========================================================================


@pytest.mark.skipif(not TW_APKS.is_file(), reason="本机没有台服 APKS 样本")
def test_integration_tw_apks_matches_repository_json(tmp_path):
    state = tmp_path / "prev.json"
    out = tmp_path / "out"
    args = cli_args(tmp_path, regions="tw", state=state, out=out, extra=("--apk-file", str(TW_APKS)))
    assert sync.main(args) == 0
    generated = out / "lib" / "pcr_data" / "data" / "rainbow_tw.json"
    assert generated.read_bytes() == REPO_TW.read_bytes()
    entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["tw"]
    assert entry["table_count"] == 993
    assert entry["field_count"] == 10903
    assert entry["source"] == "manual-file"
    assert entry["artifact_sha256"] == sha256_hex(TW_APKS.read_bytes())


@pytest.mark.skipif(not CN_APK.is_file(), reason="本机没有国服 APK 样本")
def test_integration_cn_apk_matches_repository_json_semantically(tmp_path):
    state = tmp_path / "prev.json"
    out = tmp_path / "out"
    args = cli_args(tmp_path, regions="cn", state=state, out=out, extra=("--apk-file", str(CN_APK)))
    assert sync.main(args) == 0
    generated = json.loads(
        (out / "lib" / "pcr_data" / "data" / "rainbow.json").read_text(encoding="utf-8")
    )
    expected = json.loads(REPO_CN.read_text(encoding="utf-8"))
    assert generated == expected
    entry = json.loads((out / "rainbow-state.json").read_text(encoding="utf-8"))["cn"]
    assert entry["table_count"] == 982
    assert entry["field_count"] == 10768

#!/usr/bin/env python3
"""pcr-data rainbow 映射自动同步工具（仅标准库，Python >= 3.10）。

把「检测客户端新版本 -> 取出 global-metadata.dat -> 调用解码器生成
rainbow 映射 -> 校验 -> 写入 staging」串成一条可每日自动运行的流水线。

用法::

    python tools/rainbow_sync.py --regions cn --state prev.json \\
        --out-dir staging --decoder tools/decode_rainbow.py

国服自动来源
    1. ``GET gameinfo`` 取 ``android_download_link`` / ``android_pkg_ver``
       （失败回退官网 ``pcr.config.js`` 的 ``android_link``）；
    2. 与 state 中记录的 ``(apk_url, version_code)`` 比较，相同则跳过
       （不下载 APK、不写 staging）；
    3. 变化时 HEAD + HTTP Range：只下载 ZIP 尾部、中央目录、本地文件头与
       ``global-metadata.dat`` 的压缩数据（当前国服 APK 约 13 MB，不是 1.9 GB），
       校验 206 / Content-Range / CRC32 / 解压后大小；支持 ZIP64；
    4. metadata sha256 与 state 相同则只更新 state；不同则调用解码器生成；
    5. 生成结果经过结构校验（v1_ 键、``--table_name``、无空映射、表数骤降阈值）
       后才写入 ``--out-dir``。

手动来源
    ``--apk-url``（仅 https）先尝试 Range，嵌套包 / 不支持 Range / Range 失败时
    回退整包下载（``--max-download-bytes``，默认 400 MB，0 表示禁用回退）。
    ``--apk-file`` 支持本地 APK / XAPK / APKS 与直接传入的 global-metadata.dat。
    手动来源一次只能配一个区服。台服（tw）没有官方自动来源：不提供手动来源时
    明确记录后跳过，不算失败。

输出（仅 staging，由 workflow 决定是否提交）
    <out-dir>/lib/pcr_data/data/rainbow.json      （cn）
    <out-dir>/lib/pcr_data/data/rainbow_tw.json   （tw）
    <out-dir>/rainbow-state.json                  （仅 changed 时写）
    所有输出先在工作目录生成/校验，全部成功后才原子替换到 out-dir；任何失败都
    不会覆盖 out-dir 已有文件，也不会产生半成品 state。``--state`` 指定的是输入
    state，本工具不会修改它。

changed 含义与 ``--dry-run``
    changed=true 表示本次需要更新：生成了映射，或仅 state 发生变化（例如客户端
    URL/版本变化但 metadata sha256 未变，或使用了 ``--force``）。changed 会追加
    到环境变量 ``GITHUB_OUTPUT``（若存在）。``--dry-run`` 仍会检测、生成并写入
    staging，只是日志中标记；workflow 据此不提交。「不写 state 到 branch」由
    workflow 的发布步骤负责，本工具从不直接写远端分支。

退出码
    0 成功（无论是否 changed）；1 失败（参数、网络、Range、解码、校验、IO 等）。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

CN_GAMEINFO_URL = (
    "https://line1-h5-pc-api.biligame.com/game/detail/gameinfo?game_base_id=102216"
)
CN_CONFIG_URL = "https://static.biligame.com/config/pcr.config.js"
DEFAULT_DECODER = "tools/decode_rainbow.py"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

REGIONS = ("cn", "tw")
OUTPUT_NAMES = {"cn": "rainbow.json", "tw": "rainbow_tw.json"}
AUTO_CN_SOURCES = ("biligame-gameinfo", "biligame-config")
META_ENTRY = "assets/bin/Data/Managed/Metadata/global-metadata.dat"
STATE_FILENAME = "rainbow-state.json"
STATE_SCHEMA = 1

DEFAULT_MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024  # 整包回退上限
DEFAULT_MAX_METADATA_BYTES = 256 * 1024 * 1024  # metadata 解压后上限（防解压炸弹）
DEFAULT_MAX_CD_BYTES = 64 * 1024 * 1024  # ZIP 中央目录上限
DEFAULT_MIN_TABLE_RATIO = 0.9  # 表数骤降阈值：tables < prev * ratio 即拒绝
TAIL_BYTES = 128 * 1024  # 读取 ZIP 尾部找 EOCD 的窗口
API_MAX_BYTES = 4 * 1024 * 1024  # gameinfo / config.js 响应上限
DOWNLOAD_CHUNK = 1 << 20

API_TIMEOUT = 30
HEAD_TIMEOUT = 30
RANGE_TIMEOUT = 120
DOWNLOAD_TIMEOUT = 300
DECODER_TIMEOUT = 10 * 60

METADATA_MAGIC = 0xFAB11BAF
METADATA_VERSION = 31

EOCD_SIG = b"PK\x05\x06"
ZIP64_LOCATOR_SIG = b"PK\x06\x07"
ZIP64_EOCD_SIG = b"PK\x06\x06"
CENTRAL_SIG = b"PK\x01\x02"
LOCAL_SIG = b"PK\x03\x04"

TABLE_KEY_RE = re.compile(r"v1_[0-9a-f]{64}")
COLUMN_KEY_RE = re.compile(r"[0-9a-f]{64}")
TABLE_NAME_RE = re.compile(r"[a-z][a-z0-9_]*")
CN_BUILD_RE = re.compile(
    r"gzlj_(\d+(?:\.\d+)+)_(\d{8})_(\d{6})_([0-9a-fA-F]+)_(\d+)\.apk"
)
GENERIC_VERSION_RE = re.compile(
    r"(?<![0-9A-Za-z])(\d+\.\d+(?:\.\d+)+)(?![0-9A-Za-z])"
)


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class SyncError(RuntimeError):
    """同步过程中的可预期失败；CLI 以退出码 1 结束。"""


class HttpError(SyncError):
    """HTTP 请求失败（含非 2xx 状态、超时、连接错误）。"""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RangeUnsupported(SyncError):
    """源站不支持 Range 或无法确定总大小；可回退整包下载。"""


class RangeExtractionError(SyncError):
    """Range / ZIP 解析失败（签名、越界、CRC 等）；可回退整包下载。"""


class LimitError(SyncError):
    """超过大小/解压上限；出于安全考虑不回退整包下载。"""


class ValidationError(SyncError):
    """生成的 rainbow JSON 未通过结构或表数校验。"""


# ---------------------------------------------------------------------------
# 日志与 URL
# ---------------------------------------------------------------------------


def log(message: str) -> None:
    print(message, flush=True)


def redact_url(url: str) -> str:
    """日志用：去掉查询串内容与用户信息，避免把签名/令牌打印出来。"""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "<无法解析的 URL>"
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        host = f"{host}:{port}"
    if parts.username is not None or parts.password is not None:
        host = "***@" + host
    query = "***" if parts.query else ""
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, query, ""))


def validate_https_url(url: str) -> str:
    """仅允许 https URL；拒绝空白、凭据与非法端口。返回清理后的 URL。"""
    if not isinstance(url, str) or not url.strip():
        raise SyncError("URL 不能为空")
    url = url.strip()
    if any(ch.isspace() for ch in url):
        raise SyncError(f"URL 不能包含空白字符：{redact_url(url)}")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise SyncError(f"URL 无法解析：{redact_url(url)}（{exc}）") from exc
    if parts.scheme.lower() != "https":
        raise SyncError(
            f"仅允许 https URL（本地文件请用 --apk-file）：{redact_url(url)}"
        )
    if not parts.hostname:
        raise SyncError(f"URL 缺少主机名：{redact_url(url)}")
    if parts.username is not None or parts.password is not None:
        raise SyncError("URL 不能包含用户名或密码")
    try:
        port = parts.port
    except ValueError as exc:
        raise SyncError(f"URL 端口非法：{redact_url(url)}（{exc}）") from exc
    if port is not None and not 1 <= port <= 65535:
        raise SyncError(f"URL 端口非法：{redact_url(url)}")
    return url


def _basename_of_url(url: str) -> str:
    return urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]


def _normalize_version_code(value: Any) -> int | str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    return text


def _optional_int(value: Any) -> int | None:
    """解析正整数（Content-Length / size 等）；非法或非正数返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            number = int(text)
            return number if number > 0 else None
    return None


def version_fields_from_name(name: str) -> dict[str, Any]:
    """从版本文件名解析 app_version / 构建信息（解析不到则返回空 dict）。"""
    fields: dict[str, Any] = {}
    match = CN_BUILD_RE.search(name)
    if match:
        fields["app_version"] = match.group(1)
        fields["apk_build"] = f"{match.group(2)}_{match.group(3)}"
        fields["apk_build_hash"] = match.group(4)
        fields["apk_build_seq"] = match.group(5)
        return fields
    match = GENERIC_VERSION_RE.search(name)
    if match:
        fields["app_version"] = match.group(1)
    return fields


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# HTTP 层
# ---------------------------------------------------------------------------

# 测试用：任何带 status/headers/read()/close() 且支持上下文管理器的对象都可以
# 作为 response；任何实现 open(url, headers=..., method=..., timeout=...) 的对象
# 都可以作为 http 客户端（见 tests/test_rainbow_sync.py 的 FakeHttp）。


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跟随重定向，但拒绝任何降级到非 https 的目标（防止 https->http）。"""

    max_redirections = 5
    max_repeats = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        try:
            scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme != "https":
            if fp is not None:
                try:
                    fp.read()
                    fp.close()
                except Exception:  # noqa: BLE001 - 清理旧响应，不掩盖原始错误
                    pass
            raise HttpError(
                f"拒绝重定向到非 https 地址（HTTP {code}）：{redact_url(newurl)}",
                status=code,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UrllibHttpClient:
    """基于 urllib 的默认 HTTP 客户端。"""

    def __init__(
        self,
        user_agent: str = USER_AGENT,
        opener: Any = None,
    ) -> None:
        self.user_agent = user_agent
        self._opener = (
            opener
            if opener is not None
            else urllib.request.build_opener(_HttpsOnlyRedirectHandler())
        )

    def open(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        method: str = "GET",
        timeout: float = 60,
    ):
        url = validate_https_url(url)
        merged = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        }
        if headers:
            merged.update(headers)
        request = urllib.request.Request(url, headers=merged, method=method)
        try:
            return self._opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            raise HttpError(
                f"{method} {redact_url(url)} 返回 HTTP {status} {exc.reason}",
                status=status,
            ) from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise HttpError(
                    f"{method} {redact_url(url)} 超时：{reason}"
                ) from exc
            raise HttpError(
                f"{method} {redact_url(url)} 请求失败：{reason}"
            ) from exc


def fetch_bytes(
    http: Any,
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    headers: Mapping[str, str] | None = None,
    what: str = "响应",
) -> bytes:
    with http.open(url, headers=headers, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        if status != 200:
            raise HttpError(
                f"GET {redact_url(url)} 返回 HTTP {status}（期望 200）",
                status=status,
            )
        raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise LimitError(f"{what}大小超过上限 {max_bytes} 字节（{redact_url(url)}）")
    return raw


def parse_cn_source(http: Any) -> dict[str, Any]:
    """国服版本来源：gameinfo（JSON）优先，失败回退官网 config.js。"""
    errors: list[str] = []
    try:
        raw = fetch_bytes(
            http,
            CN_GAMEINFO_URL,
            timeout=API_TIMEOUT,
            max_bytes=API_MAX_BYTES,
            headers={"Accept": "application/json"},
            what="gameinfo 响应",
        )
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise SyncError(f"gameinfo 不是合法 JSON：{exc}") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise SyncError("gameinfo JSON 缺少 data 对象")
        url = data.get("android_download_link")
        if not isinstance(url, str) or not url.strip():
            raise SyncError("gameinfo 缺少 android_download_link")
        url = validate_https_url(url)
        src: dict[str, Any] = {"source": "biligame-gameinfo", "apk_url": url}
        version_code = _normalize_version_code(data.get("android_pkg_ver"))
        if version_code is not None:
            src["version_code"] = version_code
        size = _optional_int(data.get("android_pkg_size"))
        if size is not None:
            src["apk_size"] = size
        src.update(version_fields_from_name(_basename_of_url(url)))
        log(
            f"cn: gameinfo 来源可用，版本 {src.get('app_version') or '?'}，"
            f"versionCode {src.get('version_code', '?')}"
        )
        return src
    except Exception as exc:  # noqa: BLE001 - 任何异常都回退 config.js
        errors.append(f"gameinfo：{exc}")
        log(f"cn: gameinfo 获取失败（{exc}），回退官网 config.js")
    try:
        raw = fetch_bytes(
            http,
            CN_CONFIG_URL,
            timeout=API_TIMEOUT,
            max_bytes=API_MAX_BYTES,
            what="config.js 响应",
        )
        text = raw.decode("utf-8", "replace")
        match = re.search(r'"android_link"\s*:\s*"([^"]+)"', text)
        if not match:
            raise SyncError("config.js 中找不到 android_link")
        url = validate_https_url(match.group(1).replace("\\/", "/"))
        src = {"source": "biligame-config", "apk_url": url}
        src.update(version_fields_from_name(_basename_of_url(url)))
        log(f"cn: 已回退官网 config.js，版本 {src.get('app_version') or '?'}")
        return src
    except Exception as exc:  # noqa: BLE001
        errors.append(f"config.js：{exc}")
    raise SyncError("国服版本来源全部失败：" + "；".join(errors))


def head_info(http: Any, url: str) -> dict[str, Any]:
    """HEAD 获取大小/ETag/Last-Modified/Accept-Ranges；失败返回空 dict（不致命）。"""
    try:
        with http.open(url, method="HEAD", timeout=HEAD_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                log(f"警告：HEAD {redact_url(url)} 返回 HTTP {status}，忽略其响应头")
                return {}
            info: dict[str, Any] = {}
            size = _optional_int(resp.headers.get("Content-Length"))
            if size is not None:
                info["apk_size"] = size
            etag = resp.headers.get("ETag")
            if etag:
                info["apk_etag"] = etag.strip()
            last_modified = resp.headers.get("Last-Modified")
            if last_modified:
                info["apk_last_modified"] = last_modified.strip()
            accept = resp.headers.get("Accept-Ranges")
            info["accept_ranges"] = accept.strip().lower() if accept else None
            return info
    except SyncError as exc:
        log(f"警告：HEAD {redact_url(url)} 失败（忽略，稍后仍会尝试 Range）：{exc}")
        return {}


def _apply_head_fields(src: dict[str, Any], head: Mapping[str, Any]) -> None:
    size = head.get("apk_size")
    if isinstance(size, int) and size > 0:
        src["apk_size"] = size
    if head.get("apk_etag"):
        src["apk_etag"] = head["apk_etag"]
    if head.get("apk_last_modified"):
        src["apk_last_modified"] = head["apk_last_modified"]


CONTENT_RANGE_RE = re.compile(r"\s*bytes\s+(\d+)-(\d+)/(\d+)\s*", re.IGNORECASE)


def parse_content_range(value: str) -> tuple[int, int, int] | None:
    """解析 ``bytes start-end/total``；格式非法返回 None。"""
    match = CONTENT_RANGE_RE.fullmatch(value)
    if not match:
        return None
    start, end, total = (int(group) for group in match.groups())
    if end < start or total <= end:
        return None
    return start, end, total


def fetch_range(
    http: Any, url: str, start: int, end: int, *, total: int
) -> bytes:
    """请求 ``Range: bytes=start-end`` 并校验 206 / Content-Range / 长度。"""
    if start < 0 or end < start or end >= total:
        raise RangeExtractionError(
            f"Range 越界：{start}-{end}（总大小 {total}）"
        )
    want = end - start + 1
    with http.open(
        url, headers={"Range": f"bytes={start}-{end}"}, timeout=RANGE_TIMEOUT
    ) as resp:
        status = getattr(resp, "status", None)
        if status == 200:
            raise RangeUnsupported("服务器未按 Range 返回 206（忽略了 Range 头）")
        if status != 206:
            raise RangeExtractionError(f"Range 请求返回意外状态 {status}（期望 206）")
        content_range = resp.headers.get("Content-Range")
        if not content_range:
            raise RangeExtractionError("206 响应缺少 Content-Range 头")
        parsed = parse_content_range(content_range)
        if parsed is None:
            raise RangeExtractionError(f"Content-Range 格式非法：{content_range!r}")
        if parsed != (start, end, total):
            raise RangeExtractionError(
                f"Content-Range 与请求不符：{content_range!r}"
                f"（请求 {start}-{end}/{total}）"
            )
        declared = resp.headers.get("Content-Length")
        if declared is not None:
            try:
                declared_int = int(declared)
            except ValueError as exc:
                raise RangeExtractionError(
                    f"Content-Length 非法：{declared!r}"
                ) from exc
            if declared_int != want:
                raise RangeExtractionError(
                    f"Content-Length 与 Range 长度不符：{declared_int} != {want}"
                )
        data = resp.read(want + 1)
    if len(data) != want:
        raise RangeExtractionError(f"Range 响应体长度不符：{len(data)} != {want}")
    return data


def download_package(
    http: Any, url: str, dest: Path, *, max_bytes: int
) -> tuple[int, str]:
    """流式下载整包到 dest，带大小上限与 Content-Length 校验；返回 (大小, sha256)。"""
    try:
        with http.open(url, timeout=DOWNLOAD_TIMEOUT) as resp:
            status = getattr(resp, "status", None)
            if status != 200:
                raise SyncError(f"整包下载返回意外状态 {status}（期望 200）")
            declared = _optional_int(resp.headers.get("Content-Length"))
            if declared is not None and declared > max_bytes:
                raise LimitError(
                    f"整包大小 {declared} 字节超过下载上限 {max_bytes} 字节"
                )
            total = 0
            digest = hashlib.sha256()
            with open(dest, "wb") as handle:
                while True:
                    chunk = resp.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise LimitError(
                            f"整包下载超过上限 {max_bytes} 字节（已读取 {total} 字节）"
                        )
                    digest.update(chunk)
                    handle.write(chunk)
            if declared is not None and total != declared:
                raise SyncError(
                    f"整包下载不完整：收到 {total} 字节，Content-Length 为 {declared}"
                )
        return total, digest.hexdigest()
    except SyncError:
        raise
    except OSError as exc:
        raise SyncError(f"下载 {redact_url(url)} 失败：{exc}") from exc


# ---------------------------------------------------------------------------
# ZIP 结构解析（EOCD / ZIP64 / 中央目录 / 本地文件头）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EocdRecord:
    disk_number: int
    cd_disk: int
    entries_disk: int
    entries_total: int
    cd_size: int
    cd_offset: int
    comment_length: int
    index: int


@dataclass(frozen=True)
class CentralDirectoryInfo:
    offset: int
    size: int
    entries: int
    zip64: bool = False


@dataclass(frozen=True)
class ZipEntry:
    name: str
    flags: int
    method: int
    crc: int
    compressed_size: int
    uncompressed_size: int
    local_header_offset: int


def find_eocd(tail: bytes) -> int:
    """在 ZIP 尾部数据中找「注释长度正好到末尾」的 EOCD，返回其相对偏移。"""
    if len(tail) < 22:
        raise RangeExtractionError(f"ZIP 尾部过短（{len(tail)} 字节），找不到 EOCD")
    search_end = len(tail)
    while True:
        index = tail.rfind(EOCD_SIG, 0, search_end)
        if index < 0:
            break
        if index + 22 <= len(tail):
            comment_length = struct.unpack_from("<H", tail, index + 20)[0]
            if index + 22 + comment_length == len(tail):
                return index
        search_end = index
    raise RangeExtractionError("找不到 ZIP EOCD（不是 ZIP/APK，或文件尾部不完整）")


def parse_eocd(tail: bytes, index: int) -> EocdRecord:
    if tail[index : index + 4] != EOCD_SIG:
        raise RangeExtractionError("EOCD 签名不符")
    if index + 22 > len(tail):
        raise RangeExtractionError("EOCD 不完整")
    (
        disk_number,
        cd_disk,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
        comment_length,
    ) = struct.unpack_from("<HHHHIIH", tail, index + 4)
    return EocdRecord(
        disk_number=disk_number,
        cd_disk=cd_disk,
        entries_disk=entries_disk,
        entries_total=entries_total,
        cd_size=cd_size,
        cd_offset=cd_offset,
        comment_length=comment_length,
        index=index,
    )


def parse_zip64_locator(blob: bytes) -> tuple[int, int]:
    """解析 ZIP64 EOCD locator（20 字节），返回 (ZIP64 EOCD 偏移, 磁盘总数)。"""
    if len(blob) < 20 or blob[:4] != ZIP64_LOCATOR_SIG:
        raise RangeExtractionError("ZIP64 locator 签名不符")
    disk_with_eocd, eocd_offset, total_disks = struct.unpack_from("<IQI", blob, 4)
    if disk_with_eocd != 0 or total_disks != 1:
        raise RangeExtractionError("不支持分卷 ZIP64 归档")
    return eocd_offset, total_disks


def parse_zip64_eocd(blob: bytes) -> CentralDirectoryInfo:
    """解析 ZIP64 EOCD 记录（至少 56 字节）。"""
    if len(blob) < 56 or blob[:4] != ZIP64_EOCD_SIG:
        raise RangeExtractionError("ZIP64 EOCD 签名不符或数据不足")
    (
        size_of_record,
        _version_made,
        _version_needed,
        disk_number,
        cd_disk,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
    ) = struct.unpack_from("<QHHIIQQQQ", blob, 4)
    if size_of_record < 44:
        raise RangeExtractionError(f"ZIP64 EOCD 记录大小非法：{size_of_record}")
    if disk_number != 0 or cd_disk != 0 or entries_disk != entries_total:
        raise RangeExtractionError("不支持分卷 ZIP64 归档")
    return CentralDirectoryInfo(
        offset=cd_offset, size=cd_size, entries=entries_total, zip64=True
    )


def _u64(data: bytes, offset: int) -> int:
    if offset + 8 > len(data):
        raise RangeExtractionError("ZIP64 extra field 数据不足")
    return struct.unpack_from("<Q", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    if offset + 4 > len(data):
        raise RangeExtractionError("ZIP64 extra field 数据不足")
    return struct.unpack_from("<I", data, offset)[0]


def apply_zip64_extra(
    extra: bytes,
    uncompressed_size: int,
    compressed_size: int,
    local_header_offset: int,
    disk_start: int,
) -> tuple[int, int, int, int]:
    """按 0x0001 extra field 补全 32 位字段中的 0xFFFFFFFF 哨兵值。"""
    pos = 0
    while pos + 4 <= len(extra):
        header_id, size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        if pos + size > len(extra):
            raise RangeExtractionError("ZIP extra field 越界")
        data = extra[pos : pos + size]
        pos += size
        if header_id != 0x0001:
            continue
        cursor = 0
        if uncompressed_size == 0xFFFFFFFF:
            uncompressed_size = _u64(data, cursor)
            cursor += 8
        if compressed_size == 0xFFFFFFFF:
            compressed_size = _u64(data, cursor)
            cursor += 8
        if local_header_offset == 0xFFFFFFFF:
            local_header_offset = _u64(data, cursor)
            cursor += 8
        if disk_start == 0xFFFF:
            disk_start = _u32(data, cursor)
            cursor += 4
        return uncompressed_size, compressed_size, local_header_offset, disk_start
    return uncompressed_size, compressed_size, local_header_offset, disk_start


def _decode_zip_name(raw: bytes, flags: int) -> str:
    if flags & 0x800:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RangeExtractionError("ZIP 条目名不是合法 UTF-8") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp437", "replace")


CENTRAL_STRUCT = struct.Struct("<4sHHHHHHIIIHHHHHII")


def parse_central_directory(cd: bytes, expected_entries: int) -> list[ZipEntry]:
    """解析中央目录，返回条目列表；ZIP64 extra field 会被自动展开。"""
    entries: list[ZipEntry] = []
    pos = 0
    for index in range(expected_entries):
        if pos + CENTRAL_STRUCT.size > len(cd):
            raise RangeExtractionError(
                f"中央目录过早结束（已解析 {index}/{expected_entries} 条）"
            )
        if cd[pos : pos + 4] != CENTRAL_SIG:
            raise RangeExtractionError(
                f"中央目录第 {index} 条签名错误（偏移 {pos}）"
            )
        (
            _signature,
            _version_made,
            _version_needed,
            flags,
            method,
            _mod_time,
            _mod_date,
            crc,
            compressed_size,
            uncompressed_size,
            name_length,
            extra_length,
            comment_length,
            disk_start,
            _internal_attr,
            _external_attr,
            local_header_offset,
        ) = CENTRAL_STRUCT.unpack_from(cd, pos)
        pos += CENTRAL_STRUCT.size
        if pos + name_length + extra_length + comment_length > len(cd):
            raise RangeExtractionError(f"中央目录第 {index} 条数据越界")
        raw_name = cd[pos : pos + name_length]
        extra = cd[pos + name_length : pos + name_length + extra_length]
        pos += name_length + extra_length + comment_length
        if (
            uncompressed_size == 0xFFFFFFFF
            or compressed_size == 0xFFFFFFFF
            or local_header_offset == 0xFFFFFFFF
            or disk_start == 0xFFFF
        ):
            (
                uncompressed_size,
                compressed_size,
                local_header_offset,
                disk_start,
            ) = apply_zip64_extra(
                extra,
                uncompressed_size,
                compressed_size,
                local_header_offset,
                disk_start,
            )
        if disk_start != 0:
            raise RangeExtractionError("不支持分卷 ZIP（条目不在 0 号磁盘）")
        entries.append(
            ZipEntry(
                name=_decode_zip_name(raw_name, flags),
                flags=flags,
                method=method,
                crc=crc,
                compressed_size=compressed_size,
                uncompressed_size=uncompressed_size,
                local_header_offset=local_header_offset,
            )
        )
    return entries


def _inflate_metadata(
    compressed: bytes, *, uncompressed_size: int, crc: int
) -> bytes:
    """inflate raw deflate 并校验大小/CRC，防止解压炸弹与截断。"""
    try:
        decoder = zlib.decompressobj(-15)
        raw = decoder.decompress(compressed, uncompressed_size + 1)
    except zlib.error as exc:
        raise RangeExtractionError(f"deflate 解压失败：{exc}") from exc
    if len(raw) > uncompressed_size or decoder.unconsumed_tail:
        raise RangeExtractionError(
            f"metadata 解压后超过声明大小 {uncompressed_size} 字节"
        )
    if not decoder.eof:
        raise RangeExtractionError("deflate 数据不完整（未到达流结尾）")
    if decoder.unused_data:
        raise RangeExtractionError("deflate 数据末尾存在多余字节")
    if len(raw) != uncompressed_size:
        raise RangeExtractionError(
            f"metadata 解压大小不符：{len(raw)} != {uncompressed_size}"
        )
    if (zlib.crc32(raw) & 0xFFFFFFFF) != crc:
        raise RangeExtractionError("metadata CRC32 校验失败")
    return raw


def _read_cd_info(
    http: Any, url: str, tail: bytes, total: int, *, max_cd_bytes: int
) -> tuple[CentralDirectoryInfo, int]:
    """综合 EOCD / ZIP64 locator / ZIP64 EOCD，返回中央目录信息与额外下载字节数。"""
    index = find_eocd(tail)
    eocd = parse_eocd(tail, index)
    needs_zip64 = (
        eocd.disk_number == 0xFFFF
        or eocd.cd_disk == 0xFFFF
        or eocd.entries_disk == 0xFFFF
        or eocd.entries_total == 0xFFFF
        or eocd.cd_size == 0xFFFFFFFF
        or eocd.cd_offset == 0xFFFFFFFF
    )
    extra_fetched = 0
    if needs_zip64:
        locator_start = index - 20
        if locator_start < 0:
            raise RangeExtractionError("ZIP64 归档缺少 EOCD locator")
        z64_offset, _ = parse_zip64_locator(tail[locator_start:index])
        if z64_offset + 56 > total:
            raise RangeExtractionError("ZIP64 EOCD 越界")
        blob = fetch_range(http, url, z64_offset, z64_offset + 55, total=total)
        extra_fetched += len(blob)
        info = parse_zip64_eocd(blob)
    else:
        if eocd.disk_number != 0 or eocd.cd_disk != 0:
            raise RangeExtractionError("不支持分卷 ZIP（EOCD 指向其它磁盘）")
        if eocd.entries_disk != eocd.entries_total:
            raise RangeExtractionError("不支持分卷 ZIP（条目数不一致）")
        info = CentralDirectoryInfo(
            offset=eocd.cd_offset, size=eocd.cd_size, entries=eocd.entries_total
        )
    if info.size <= 0 or info.entries <= 0:
        raise RangeExtractionError("ZIP 中央目录为空（不是有效的 APK/ZIP）")
    if info.size > max_cd_bytes:
        raise LimitError(
            f"ZIP 中央目录过大（{info.size} 字节，上限 {max_cd_bytes} 字节）"
        )
    if info.offset + info.size > total:
        raise RangeExtractionError("ZIP 中央目录越界")
    return info, extra_fetched


def extract_metadata_via_range(
    http: Any,
    url: str,
    head: Mapping[str, Any],
    *,
    max_cd_bytes: int = DEFAULT_MAX_CD_BYTES,
    max_metadata_bytes: int = DEFAULT_MAX_METADATA_BYTES,
) -> tuple[bytes, int]:
    """只通过 HTTP Range 从远程 APK 提取 global-metadata.dat。

    返回 ``(metadata 字节, 本次下载的总字节数)``。任何 ZIP 结构/网络校验失败
    都抛出 SyncError 子类；``LimitError`` 表示超过安全上限（调用方不应回退整包）。
    """
    accept = head.get("accept_ranges")
    if accept is not None and "bytes" not in accept:
        raise RangeUnsupported(f"源站声明不支持 Range（Accept-Ranges: {accept}）")
    total = head.get("apk_size")
    if not isinstance(total, int) or total <= 0:
        raise RangeUnsupported("HEAD 未返回可用的 Content-Length，无法定位 ZIP 尾部")
    fetched = 0

    tail_length = min(TAIL_BYTES, total)
    tail = fetch_range(http, url, total - tail_length, total - 1, total=total)
    fetched += len(tail)
    info, extra_fetched = _read_cd_info(
        http, url, tail, total, max_cd_bytes=max_cd_bytes
    )
    fetched += extra_fetched

    cd = fetch_range(
        http, url, info.offset, info.offset + info.size - 1, total=total
    )
    fetched += len(cd)
    entries = parse_central_directory(cd, info.entries)
    target = next((entry for entry in entries if entry.name == META_ENTRY), None)
    if target is None:
        raise RangeExtractionError(
            f"APK 中没有直接包含 {META_ENTRY}（可能是 XAPK/APKS 嵌套包）"
        )
    if target.flags & 0x1:
        raise RangeExtractionError("目标条目被加密，无法读取")
    if target.compressed_size <= 0 or target.uncompressed_size <= 0:
        raise RangeExtractionError("目标条目大小非法（为空或超出预期）")
    if target.uncompressed_size > max_metadata_bytes:
        raise LimitError(
            f"metadata 解压后 {target.uncompressed_size} 字节超过上限 "
            f"{max_metadata_bytes} 字节"
        )
    if target.method not in (0, 8):
        raise RangeExtractionError(
            f"不支持的 ZIP 压缩方式 {target.method}（仅支持 stored/deflate）"
        )
    if target.method == 0 and target.compressed_size != target.uncompressed_size:
        raise RangeExtractionError("stored 条目的压缩/解压大小不一致")

    local_offset = target.local_header_offset
    if local_offset < 0 or local_offset + 30 > total:
        raise RangeExtractionError("本地文件头越界")
    header = fetch_range(
        http, url, local_offset, local_offset + 29, total=total
    )
    fetched += len(header)
    if header[:4] != LOCAL_SIG:
        raise RangeExtractionError("本地文件头签名错误")
    (
        local_flags,
        local_method,
        _mod_time,
        _mod_date,
        _local_crc,
        _local_csize,
        _local_usize,
        name_length,
        extra_length,
    ) = struct.unpack_from("<HHHHIIIHH", header, 6)
    if local_method != target.method:
        raise RangeExtractionError("本地文件头与中央目录的压缩方式不一致")
    if local_flags & 0x1:
        raise RangeExtractionError("本地文件头标记了加密，无法读取")
    names: bytes = b""
    if name_length or extra_length:
        names_end = local_offset + 30 + name_length + extra_length
        if names_end > total:
            raise RangeExtractionError("本地文件头的文件名/extra 越界")
        names = fetch_range(
            http, url, local_offset + 30, names_end - 1, total=total
        )
        fetched += len(names)
    local_name = _decode_zip_name(names[:name_length], local_flags)
    if local_name != target.name:
        raise RangeExtractionError("本地文件头文件名与中央目录不一致")
    data_start = local_offset + 30 + name_length + extra_length
    data_end = data_start + target.compressed_size
    if data_end > total:
        raise RangeExtractionError("metadata 压缩数据越界")
    compressed = fetch_range(
        http, url, data_start, data_end - 1, total=total
    )
    fetched += len(compressed)
    if target.method == 0:
        raw = compressed
        if len(raw) != target.uncompressed_size:
            raise RangeExtractionError(
                f"stored metadata 大小不符：{len(raw)} != {target.uncompressed_size}"
            )
        if (zlib.crc32(raw) & 0xFFFFFFFF) != target.crc:
            raise RangeExtractionError("metadata CRC32 校验失败")
    else:
        raw = _inflate_metadata(
            compressed,
            uncompressed_size=target.uncompressed_size,
            crc=target.crc,
        )
    return raw, fetched


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------


def load_state(path: Path) -> tuple[dict[str, dict], list[str]]:
    """读取上一份 state。

    容错策略：文件不存在视为首次（空 state）；文件存在但不是合法 JSON / 顶层不是
    对象时忽略并给出警告（下一次成功运行会自愈地重写完整 state）；region 条目不是
    对象时忽略该条目；读取文件本身的 IO 错误则直接失败。只保留 cn/tw 两个已知
    region，未知顶层键在写出时丢弃。
    """
    warnings: list[str] = []
    if not path.exists():
        return {}, warnings
    if not path.is_file():
        raise SyncError(f"--state 不是文件：{path}")
    try:
        text = path.read_text(encoding="utf-8")
    except ValueError as exc:  # UnicodeDecodeError 等
        warnings.append(f"state 文件不是合法 UTF-8（{exc}），按空 state 处理")
        return {}, warnings
    except OSError as exc:
        raise SyncError(f"无法读取 state {path}：{exc}") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        warnings.append(f"state 不是合法 JSON（{exc}），按空 state 处理")
        return {}, warnings
    if not isinstance(raw, dict):
        warnings.append("state 顶层不是 JSON 对象，按空 state 处理")
        return {}, warnings
    schema = raw.get("schema")
    if schema not in (None, STATE_SCHEMA):
        warnings.append(
            f"state schema={schema!r} 与当前支持的 {STATE_SCHEMA} 不一致，按兼容方式读取"
        )
    state: dict[str, dict] = {}
    for region in REGIONS:
        entry = raw.get(region)
        if entry is None:
            continue
        if isinstance(entry, dict):
            state[region] = entry
        else:
            warnings.append(f"state 中 region={region!r} 不是对象，已忽略")
    return state, warnings


def _has_generated_state(prev: Mapping[str, Any]) -> bool:
    return (
        isinstance(prev.get("metadata_sha256"), str)
        and bool(prev.get("metadata_sha256"))
        and isinstance(prev.get("table_count"), int)
        and not isinstance(prev.get("table_count"), bool)
        and prev["table_count"] > 0
        and isinstance(prev.get("field_count"), int)
        and not isinstance(prev.get("field_count"), bool)
        and isinstance(prev.get("generated_at"), str)
        and bool(prev.get("generated_at"))
    )


def merge_state_only(
    prev: Mapping[str, Any], src: Mapping[str, Any], now: str
) -> tuple[dict[str, Any], bool]:
    """metadata sha256 未变时只更新来源/版本字段。

    保留上一层生成结果的 table_count/field_count/generated_at；旧来源特有的字段
    （例如从手动来源切回自动来源后残留的 artifact_sha256）不会带入新 state。
    返回 ``(entry, changed)``；除 ``checked_at`` 外完全一致时 changed=False 并原样
    返回 prev。
    """
    entry: dict[str, Any] = {
        **src,
        "table_count": prev["table_count"],
        "field_count": prev["field_count"],
        "generated_at": prev["generated_at"],
    }
    prev_without_checked = {
        key: value for key, value in prev.items() if key != "checked_at"
    }
    if entry == prev_without_checked:
        return dict(prev), False
    entry["checked_at"] = now
    return entry, True


# ---------------------------------------------------------------------------
# 解码器调用与结果校验
# ---------------------------------------------------------------------------


def load_decoder(path: str | os.PathLike[str]) -> Any:
    """用 importlib 加载 decode_rainbow.py（避免依赖包安装方式）。"""
    decoder_path = Path(path)
    if not decoder_path.is_file():
        raise SyncError(f"解码器不存在或不是文件：{decoder_path}")
    spec = importlib.util.spec_from_file_location(
        "rainbow_sync_decoder_module", decoder_path
    )
    if spec is None or spec.loader is None:
        raise SyncError(f"无法加载解码器模块：{decoder_path}")
    module = importlib.util.module_from_spec(spec)
    module_name = "rainbow_sync_decoder_module"
    # dataclasses 等依赖 sys.modules[cls.__module__]，exec 前先注册。
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        sys.modules.pop(module_name, None)
        raise SyncError(f"加载解码器失败（{decoder_path}）：{exc}") from exc
    if not callable(getattr(module, "load_package", None)):
        raise SyncError(f"解码器缺少 load_package()：{decoder_path}")
    return module


def _tail_text(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "…" + text[-limit:]


def run_decoder(
    decoder_path: Path,
    metadata_path: Path,
    region: str,
    output_path: Path,
) -> None:
    """把解码器当作独立进程调用，生成到 output_path（工作目录内的临时文件）。"""
    cmd = [
        sys.executable,
        str(decoder_path),
        str(metadata_path),
        "--region",
        region,
        "-o",
        str(output_path),
    ]
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    log(f"{region}: 调用解码器生成（metadata {metadata_path.stat().st_size} 字节）")
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DECODER_TIMEOUT,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SyncError(f"{region}: 解码器运行超时（>{DECODER_TIMEOUT} 秒）") from exc
    except OSError as exc:
        raise SyncError(f"{region}: 无法启动解码器：{exc}") from exc
    if completed.returncode != 0:
        detail = _tail_text(completed.stderr) or _tail_text(completed.stdout) or "（无输出）"
        raise SyncError(
            f"{region}: 解码器生成失败（退出码 {completed.returncode}）：{detail}"
        )
    if not output_path.is_file():
        raise SyncError(
            f"{region}: 解码器报告成功但没有写出输出文件：{output_path.name}"
        )


def validate_mapping(
    path: Path,
    region: str,
    prev_tables: int | None = None,
    min_ratio: float = DEFAULT_MIN_TABLE_RATIO,
) -> tuple[int, int]:
    """校验生成的 rainbow JSON；返回 ``(表数, 字段数)``，失败抛 ValidationError。

    校验项：顶层非空对象；表键为 ``v1_<64位小写hex>``；每张表有非空
    ``--table_name``（snake_case）；至少一个列哈希映射；列键为 64 位小写 hex；
    列名为非空字符串；表名不重复；表数不低于 ``prev_tables * min_ratio``。
    任何一项失败都不会写入 out-dir（校验发生在工作目录中的临时输出上）。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"{region}: 无法读取生成的 rainbow JSON：{exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValidationError(
            f"{region}: 生成的 rainbow JSON 不是合法 JSON：{exc}"
        ) from exc
    if not isinstance(data, dict) or not data:
        raise ValidationError(f"{region}: 生成的 rainbow 映射为空或顶层不是对象")
    owners: dict[str, str] = {}
    fields = 0
    for table, entry in data.items():
        if not isinstance(table, str) or not TABLE_KEY_RE.fullmatch(table):
            raise ValidationError(f"{region}: 表键格式错误：{table!r}")
        if not isinstance(entry, dict) or not entry:
            raise ValidationError(f"{region}: 表 {table} 不是非空对象")
        table_name = entry.get("--table_name")
        if not isinstance(table_name, str) or not TABLE_NAME_RE.fullmatch(table_name):
            raise ValidationError(
                f"{region}: 表 {table} 缺少合法的 --table_name：{table_name!r}"
            )
        if table_name in owners:
            raise ValidationError(
                f"{region}: --table_name 重复：{table_name!r}"
                f"（{owners[table_name]} 与 {table}）"
            )
        owners[table_name] = table
        columns = 0
        for column, value in entry.items():
            if column == "--table_name":
                continue
            if not isinstance(column, str) or not COLUMN_KEY_RE.fullmatch(column):
                raise ValidationError(
                    f"{region}: 表 {table}（{table_name}）的列键格式错误：{column!r}"
                )
            if not isinstance(value, str) or not value.strip():
                raise ValidationError(
                    f"{region}: 表 {table}（{table_name}）的列名不是非空字符串：{value!r}"
                )
            columns += 1
        if columns == 0:
            raise ValidationError(
                f"{region}: 表 {table}（{table_name}）没有任何列映射（空映射）"
            )
        fields += columns
    tables = len(data)
    if isinstance(prev_tables, int) and not isinstance(prev_tables, bool) and prev_tables > 0:
        if tables < prev_tables * min_ratio:
            raise ValidationError(
                f"{region}: 表数量骤降（{prev_tables} -> {tables}，阈值 {min_ratio}），"
                "拒绝写入，需人工确认（确认无误可用 --min-table-ratio 调低阈值）"
            )
    log(f"{region}: 校验通过：{tables} 张表、{fields} 个字段")
    return tables, fields


# ---------------------------------------------------------------------------
# 文件工具
# ---------------------------------------------------------------------------


def _same_path(first: Path, second: Path) -> bool:
    try:
        left = os.path.normcase(str(first.resolve()))
        right = os.path.normcase(str(second.resolve()))
    except OSError:
        left = os.path.normcase(str(first.absolute()))
        right = os.path.normcase(str(second.absolute()))
    return left == right


def atomic_write_many(items: list[tuple[Path, bytes]]) -> None:
    """多文件发布：先把所有内容写成同目录临时文件并 fsync，再逐个 os.replace。

    所有临时文件都写成功之后才开始替换目标文件；因此写入阶段的任何失败（磁盘满、
    权限等）都不会触碰已有输出。``os.replace`` 在同一目录内是原子的；调用方按
    「映射先、state 最后」的顺序传入。
    """
    prepared: list[tuple[Path, str]] = []
    try:
        for path, data in items:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle_fd, temporary = tempfile.mkstemp(
                prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
            )
            try:
                handle = os.fdopen(handle_fd, "wb")
            except BaseException:
                os.close(handle_fd)
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            try:
                with handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            prepared.append((path, temporary))
        for path, temporary in prepared:
            os.replace(temporary, path)
    finally:
        for _, temporary in prepared:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """单文件版本：同目录临时文件 + fsync + os.replace，失败时清理临时文件。"""
    atomic_write_many([(path, data)])


def _sha256_file(path: Path, region: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(DOWNLOAD_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as exc:
        raise SyncError(f"{region}: 读取本地文件失败 {path}：{exc}") from exc
    return digest.hexdigest()


def looks_like_metadata(path: Path) -> bool:
    """按文件名或 IL2CPP magic 判断是否为直接传入的 global-metadata.dat。"""
    if path.name.lower() == "global-metadata.dat":
        return True
    try:
        with open(path, "rb") as handle:
            header = handle.read(8)
    except OSError:
        return False
    if len(header) < 8:
        return False
    return struct.unpack_from("<I", header, 0)[0] == METADATA_MAGIC


def _load_package_metadata(
    decoder_module: Any,
    package_path: Path,
    region: str,
    max_metadata_bytes: int,
) -> bytes:
    """读取安装包（APK/XAPK/APKS，含嵌套拆分包）或直接传入的 metadata 文件。

    远程整包回退下载的目标文件名是临时的，因此这里按内容 magic 同时兼容
    「URL 直接指向 global-metadata.dat」的情况。
    """
    if looks_like_metadata(package_path):
        try:
            size = package_path.stat().st_size
            if size > max_metadata_bytes:
                raise LimitError(
                    f"{region}: metadata {size} 字节超过上限 {max_metadata_bytes} 字节"
                )
            metadata = package_path.read_bytes()
        except OSError as exc:
            raise SyncError(f"{region}: 读取 metadata 文件失败：{exc}") from exc
        if not metadata:
            raise SyncError(f"{region}: metadata 文件为空")
        return metadata
    try:
        metadata = decoder_module.load_package(package_path)
    except Exception as exc:  # noqa: BLE001 - decoder 的 RainbowError 是动态模块里的类
        raise SyncError(
            f"{region}: 无法从安装包读取 global-metadata.dat：{exc}"
        ) from exc
    if not isinstance(metadata, (bytes, bytearray, memoryview)):
        raise SyncError(
            f"{region}: 解码器 load_package 返回了意外类型 {type(metadata).__name__}"
        )
    metadata = bytes(metadata)
    if not metadata:
        raise SyncError(f"{region}: 安装包中的 global-metadata.dat 为空")
    if len(metadata) > max_metadata_bytes:
        raise LimitError(
            f"{region}: metadata {len(metadata)} 字节超过上限 {max_metadata_bytes} 字节"
        )
    return metadata


# ---------------------------------------------------------------------------
# 各来源的 metadata 获取
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RemoteMetadata:
    metadata: bytes
    artifact_sha256: str | None
    package_size: int | None
    used_full_download: bool


def _obtain_remote_metadata(
    http: Any,
    url: str,
    head: Mapping[str, Any],
    workdir: Path,
    region: str,
    decoder_path: Path,
    decoder_module: Any,
    opts: argparse.Namespace,
) -> RemoteMetadata:
    """先 Range 只取 metadata；失败时按上限回退整包下载。"""
    try:
        metadata, fetched = extract_metadata_via_range(
            http,
            url,
            head,
            max_cd_bytes=DEFAULT_MAX_CD_BYTES,
            max_metadata_bytes=DEFAULT_MAX_METADATA_BYTES,
        )
        log(
            f"{region}: Range 提取成功，本次下载 {fetched} 字节（{fetched / 1e6:.2f} MB），"
            f"metadata {len(metadata)} 字节（{len(metadata) / 1e6:.1f} MB）"
        )
        return RemoteMetadata(
            metadata=metadata,
            artifact_sha256=None,
            package_size=head.get("apk_size"),
            used_full_download=False,
        )
    except LimitError:
        raise
    except (RangeUnsupported, RangeExtractionError, HttpError) as exc:
        range_error: SyncError = exc
        log(f"{region}: Range 提取失败（{exc}），尝试整包下载回退")

    expected = head.get("apk_size")
    if expected is not None and expected > opts.max_download_bytes:
        raise SyncError(
            f"{region}: Range 提取失败（{range_error}）；整包大小 {expected} 字节超过"
            f"下载上限 {opts.max_download_bytes} 字节，未尝试整包下载"
            "（可用 --max-download-bytes 调大上限，或改用手动来源/稍后重试）"
        )
    package_path = workdir / f"{region}-package.bin"
    try:
        try:
            size, artifact_sha = download_package(
                http, url, package_path, max_bytes=opts.max_download_bytes
            )
        except LimitError as exc:
            raise SyncError(
                f"{region}: Range 提取失败（{range_error}）；整包下载回退也失败：{exc}"
            ) from exc
        log(
            f"{region}: 整包下载完成（{size} 字节，{size / 1e6:.1f} MB），"
            "用解码器提取 metadata"
        )
        metadata = _load_package_metadata(
            decoder_module, package_path, region, DEFAULT_MAX_METADATA_BYTES
        )
    finally:
        try:
            package_path.unlink(missing_ok=True)
        except OSError:
            pass
    return RemoteMetadata(
        metadata=metadata,
        artifact_sha256=artifact_sha,
        package_size=size,
        used_full_download=True,
    )


@dataclass
class RegionResult:
    region: str
    action: str  # skip-source | skip-no-source | unchanged | state-only | generated
    entry: dict[str, Any] | None
    mapping_path: Path | None

    @property
    def changed(self) -> bool:
        return self.action in ("state-only", "generated")


def _finalize_region(
    region: str,
    prev: Mapping[str, Any],
    src: Mapping[str, Any],
    metadata: bytes,
    workdir: Path,
    decoder_path: Path,
    opts: argparse.Namespace,
    now: str,
) -> RegionResult:
    """metadata sha256 决定「只更新 state」还是「重新生成」，并完成校验。"""
    meta_sha = hashlib.sha256(metadata).hexdigest()
    src = {**src, "metadata_sha256": meta_sha}
    if (
        not opts.force
        and prev.get("metadata_sha256") == meta_sha
        and _has_generated_state(prev)
    ):
        entry, changed = merge_state_only(prev, src, now)
        if not changed:
            log(f"{region}: metadata 未变化（{meta_sha[:12]}…），state 无需更新")
            return RegionResult(region, "unchanged", entry, None)
        log(f"{region}: metadata 未变化（{meta_sha[:12]}…），只更新 state（不重新生成映射）")
        return RegionResult(region, "state-only", entry, None)

    metadata_dir = workdir / region
    metadata_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = metadata_dir / "global-metadata.dat"
    atomic_write_bytes(metadata_path, metadata)
    output_path = workdir / f"{region}-rainbow.json"
    run_decoder(decoder_path, metadata_path, region, output_path)
    prev_tables = prev.get("table_count")
    tables, fields = validate_mapping(
        output_path,
        region,
        prev_tables if isinstance(prev_tables, int) else None,
        opts.min_table_ratio,
    )
    entry = {
        **src,
        "table_count": tables,
        "field_count": fields,
        "generated_at": now,
        "checked_at": now,
    }
    log(
        f"{region}: 已生成 {tables} 张表、{fields} 个字段"
        f"（metadata sha256 {meta_sha[:12]}…）"
    )
    return RegionResult(region, "generated", entry, output_path)


def _process_auto_cn(
    prev: Mapping[str, Any],
    http: Any,
    workdir: Path,
    decoder_path: Path,
    decoder_module: Any,
    opts: argparse.Namespace,
    now: str,
) -> RegionResult:
    src = parse_cn_source(http)
    if (
        "version_code" not in src
        and prev.get("apk_url") == src.get("apk_url")
        and prev.get("version_code") is not None
    ):
        # config.js 回退时没有 versionCode；同一 URL 下沿用上次记录，避免 state 抖动。
        src["version_code"] = prev["version_code"]
    same_source = (
        prev.get("source") in AUTO_CN_SOURCES
        and prev.get("apk_url") == src.get("apk_url")
        and prev.get("version_code") == src.get("version_code")
        and _has_generated_state(prev)
    )
    if same_source and not opts.force:
        log(
            f"cn: 客户端未变化（apk_url/versionCode 与 state 相同，"
            f"版本 {src.get('app_version') or '?'}），跳过"
        )
        return RegionResult("cn", "skip-source", dict(prev), None)
    head = head_info(http, src["apk_url"])
    _apply_head_fields(src, head)
    remote = _obtain_remote_metadata(
        http,
        src["apk_url"],
        head,
        workdir,
        "cn",
        decoder_path,
        decoder_module,
        opts,
    )
    if remote.used_full_download:
        if remote.package_size is not None:
            src["apk_size"] = remote.package_size
        if remote.artifact_sha256:
            src["artifact_sha256"] = remote.artifact_sha256
    return _finalize_region(
        "cn", prev, src, remote.metadata, workdir, decoder_path, opts, now
    )


def _process_manual_url(
    region: str,
    url: str,
    prev: Mapping[str, Any],
    http: Any,
    workdir: Path,
    decoder_path: Path,
    decoder_module: Any,
    opts: argparse.Namespace,
    now: str,
) -> RegionResult:
    url = validate_https_url(url)
    src: dict[str, Any] = {"source": "manual-url", "apk_url": url}
    src.update(version_fields_from_name(_basename_of_url(url)))
    log(f"{region}: 使用手动 URL：{redact_url(url)}")
    head = head_info(http, url)
    _apply_head_fields(src, head)
    remote = _obtain_remote_metadata(
        http, url, head, workdir, region, decoder_path, decoder_module, opts
    )
    if remote.used_full_download:
        if remote.package_size is not None:
            src["apk_size"] = remote.package_size
        if remote.artifact_sha256:
            src["artifact_sha256"] = remote.artifact_sha256
    return _finalize_region(
        region, prev, src, remote.metadata, workdir, decoder_path, opts, now
    )


def _process_local(
    region: str,
    path: Path,
    prev: Mapping[str, Any],
    workdir: Path,
    decoder_path: Path,
    decoder_module: Any,
    opts: argparse.Namespace,
    now: str,
) -> RegionResult:
    metadata_source = looks_like_metadata(path)
    source = "manual-metadata" if metadata_source else "manual-file"
    src: dict[str, Any] = {"source": source, "input": path.name}
    src.update(version_fields_from_name(path.name))
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise SyncError(f"{region}: 无法读取本地文件 {path}：{exc}") from exc
    if metadata_source:
        if size > DEFAULT_MAX_METADATA_BYTES:
            raise LimitError(
                f"{region}: metadata {size} 字节超过上限 {DEFAULT_MAX_METADATA_BYTES} 字节"
            )
        try:
            metadata = path.read_bytes()
        except OSError as exc:
            raise SyncError(f"{region}: 读取 metadata 文件失败 {path}：{exc}") from exc
        if not metadata:
            raise SyncError(f"{region}: metadata 文件为空：{path}")
        log(f"{region}: 使用本地 metadata：{path.name}（{len(metadata)} 字节）")
    else:
        log(
            f"{region}: 使用本地安装包：{path.name}（{size} 字节），"
            "计算 sha256 并用解码器提取 metadata"
        )
        artifact_sha = _sha256_file(path, region)
        metadata = _load_package_metadata(
            decoder_module, path, region, DEFAULT_MAX_METADATA_BYTES
        )
        src["apk_size"] = size
        src["artifact_sha256"] = artifact_sha
    return _finalize_region(
        region, prev, src, metadata, workdir, decoder_path, opts, now
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def parse_regions(text: str) -> list[str]:
    regions: list[str] = []
    for part in str(text or "").split(","):
        region = part.strip().lower()
        if not region:
            continue
        if region not in OUTPUT_NAMES:
            raise SyncError(
                f"非法区服 {part.strip()!r}；可选：{', '.join(REGIONS)}"
            )
        if region not in regions:
            regions.append(region)
    if not regions:
        raise SyncError(f"--regions 不能为空；可选：{', '.join(REGIONS)}")
    return regions


def _commit_outputs(
    out_dir: Path,
    out_state_path: Path,
    new_state: Mapping[str, dict],
    pending: list[RegionResult],
) -> None:
    """把工作目录中已校验的结果原子写入 out-dir（映射在前，state 最后）。"""
    items: list[tuple[Path, bytes]] = []
    for result in pending:
        if result.mapping_path is None:
            continue
        destination = (
            out_dir / "lib" / "pcr_data" / "data" / OUTPUT_NAMES[result.region]
        )
        items.append((destination, result.mapping_path.read_bytes()))
    payload: dict[str, Any] = {"schema": STATE_SCHEMA}
    for region in REGIONS:
        entry = new_state.get(region)
        if isinstance(entry, dict):
            payload[region] = entry
    items.append(
        (
            out_state_path,
            (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )
    )
    try:
        atomic_write_many(items)
    except OSError as exc:
        raise SyncError(f"写入 staging 输出失败：{exc}") from exc


def run_sync(args: argparse.Namespace, *, http: Any = None) -> bool:
    """执行同步，返回 changed。任何失败抛 SyncError（不触碰 out-dir 已有文件）。"""
    regions = parse_regions(args.regions)
    if args.apk_url and args.apk_file:
        raise SyncError("--apk-url 与 --apk-file 不能同时使用")
    if (args.apk_url or args.apk_file) and len(regions) != 1:
        raise SyncError(
            "--apk-url/--apk-file 一次只能用于一个区服；请让 --regions 只包含 cn 或 tw"
        )
    if args.max_download_bytes < 0:
        raise SyncError("--max-download-bytes 不能为负数（0 表示禁用整包回退）")
    if not 0 < args.min_table_ratio <= 1:
        raise SyncError("--min-table-ratio 必须在 (0, 1] 之间")

    state_path = Path(args.state).expanduser()
    out_dir = Path(args.out_dir).expanduser()
    out_state_path = out_dir / STATE_FILENAME
    if _same_path(state_path, out_state_path):
        raise SyncError(
            "--state 是输入 state，不能与输出 state（<out-dir>/rainbow-state.json）相同；"
            "请为输入 state 使用独立路径"
        )

    prev_state, warnings = load_state(state_path)
    for warning in warnings:
        log(f"警告：{warning}")

    decoder_path = Path(args.decoder).expanduser()
    decoder_module = load_decoder(decoder_path)

    local_path: Path | None = None
    if args.apk_file:
        local_path = Path(args.apk_file).expanduser()
        if not local_path.is_file():
            raise SyncError(f"本地文件不存在或不是普通文件：{local_path}")

    http_client = http if http is not None else UrllibHttpClient()
    now = utc_now()
    new_state: dict[str, dict] = dict(prev_state)
    results: list[RegionResult] = []
    with tempfile.TemporaryDirectory(prefix="rainbow-sync-") as tmp:
        workdir = Path(tmp)
        for region in regions:
            previous = prev_state.get(region)
            prev: Mapping[str, Any] = previous if isinstance(previous, dict) else {}
            if local_path is not None:
                result = _process_local(
                    region, local_path, prev, workdir, decoder_path,
                    decoder_module, args, now,
                )
            elif args.apk_url:
                result = _process_manual_url(
                    region, args.apk_url, prev, http_client, workdir, decoder_path,
                    decoder_module, args, now,
                )
            elif region == "cn":
                result = _process_auto_cn(
                    prev, http_client, workdir, decoder_path,
                    decoder_module, args, now,
                )
            else:
                log(
                    "tw: 没有官方自动来源（官方仅提供 Google Play），跳过；"
                    "请用 workflow_dispatch 的 apk_url 或本地 --apk-file 手动更新"
                )
                results.append(RegionResult("tw", "skip-no-source", None, None))
                continue
            if result.entry is not None:
                new_state[region] = result.entry
            results.append(result)
        changed = any(result.changed for result in results)
        if changed:
            _commit_outputs(
                out_dir,
                out_state_path,
                new_state,
                [result for result in results if result.mapping_path is not None],
            )
        else:
            log("没有需要写入的内容（不修改 out-dir）")
    summary = "，".join(f"{result.region}={result.action}" for result in results)
    log(
        f"完成：{summary}；changed={'true' if changed else 'false'}"
        + ("（dry-run：仅写入 staging，不发布）" if args.dry_run else "")
    )
    return changed


def write_github_output(changed: bool) -> None:
    """把 changed 追加到 $GITHUB_OUTPUT（若设置）；失败视为本次运行失败。"""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    line = f"changed={'true' if changed else 'false'}\n"
    try:
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
    except OSError as exc:
        raise SyncError(f"无法写入 GITHUB_OUTPUT（{path}）：{exc}") from exc


class _ArgumentParser(argparse.ArgumentParser):
    """让参数错误也以退出码 1 结束（任务约定：0 成功 / 1 失败）。"""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: 错误：{message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="rainbow_sync.py",
        description=(
            "检测国服客户端更新（或读取手动提供的安装包），只下载 global-metadata.dat，"
            "调用 tools/decode_rainbow.py 生成 rainbow 映射并校验后写入 staging。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python tools/rainbow_sync.py --regions cn --state prev.json \\\n"
            "      --out-dir staging --decoder tools/decode_rainbow.py\n"
            "  python tools/rainbow_sync.py --regions tw --state prev.json \\\n"
            "      --out-dir staging --apk-file PrincessConnect.apks\n"
            "\n"
            "说明：\n"
            "  * 仅接受 https URL（本地文件用 --apk-file）；手动来源一次只能配一个区服。\n"
            "  * 台服无官方自动来源；不提供手动来源时记录并跳过（不算失败）。\n"
            "  * --state 是输入，不会被修改；输出 state 固定为 <out-dir>/rainbow-state.json。\n"
            "  * 仅当需要更新（生成或 state 变化）时才写 out-dir；失败不覆盖已有输出。\n"
            "  * changed 追加到 $GITHUB_OUTPUT（若存在）；--dry-run 仍会生成到 staging，\n"
            "    是否提交由 workflow 决定（本工具从不直接写远端分支）。\n"
            "退出码：0 成功（无论 changed）；1 失败。\n"
        ),
    )
    parser.add_argument(
        "--regions", default="cn",
        help="逗号分隔的区服：cn（国服）、tw（台服）；默认 cn",
    )
    parser.add_argument(
        "--state", required=True,
        help="上一份 state JSON 路径（不存在视为首次；本工具不会修改它）",
    )
    parser.add_argument(
        "--out-dir", required=True,
        help="输出 staging 目录（写入 lib/pcr_data/data/rainbow*.json 与 rainbow-state.json）",
    )
    parser.add_argument(
        "--decoder", default=DEFAULT_DECODER,
        help=f"decode_rainbow.py 路径（默认 {DEFAULT_DECODER}）",
    )
    parser.add_argument(
        "--apk-url", default="",
        help="手动安装包 https 直链（APK/XAPK/APKS/global-metadata.dat）；只能配合单个区服",
    )
    parser.add_argument(
        "--apk-file", default="",
        help="本地安装包或 global-metadata.dat；只能配合单个区服",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="忽略版本/metadata 未变化，强制重新生成",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="仍检测/生成到 staging，仅标记为演练（workflow 据此不提交）",
    )
    parser.add_argument(
        "--max-download-bytes", type=int, default=DEFAULT_MAX_DOWNLOAD_BYTES,
        metavar="N",
        help=(
            "Range 失败时整包下载的大小上限（字节；默认 400MB；"
            "0 表示禁用整包回退）"
        ),
    )
    parser.add_argument(
        "--min-table-ratio", type=float, default=DEFAULT_MIN_TABLE_RATIO,
        metavar="RATIO",
        help="表数骤降阈值：生成表数 < 上次表数 * RATIO 时拒绝（默认 0.9）",
    )
    return parser


def main(argv: list[str] | None = None, *, http: Any = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        changed = run_sync(args, http=http)
        write_github_output(changed)
        return 0
    except SystemExit as exc:  # argparse 的 -h / 参数错误
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1
    except SyncError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - 兜底：退出码 1 且保留 traceback 便于排障
        traceback.print_exc()
        print(f"错误（未预期）：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

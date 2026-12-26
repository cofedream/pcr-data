"""角色 UB（Union Burst）动画时长查询与版本化资源缓存。

口径与 ``ub-duration-cn-202612111840`` 交付一致：返回 UB 对应的 Spine
``Animation.duration``（多段顺序播放时求和），单位秒。它不包含过场影片
（USM）、镜头、粒子特效或 1x/2x/4x 倍速造成的墙钟时间差异；公主形态的
专属 USM 也不在本模块范围内。

缓存布局（全部按游戏版本号隔离）::

    pcr_data/
    ├── asset/{版本}/a/spine_{...}.cysp.unity3d   # 下载的原始资源包
    └── ub/{版本}/{unit_id}.json                   # 解析后的每角色 UB 结果

原始资源包缺失时才联网下载；同一版本内结果缓存命中后不再解析。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from loguru import logger

from ._query import open_database, query_error
from .assets import AssetClient
from .database import parse_database_version
from .errors import AssetError, DatabaseError, SpineError
from .settings import DataSettings
from .spine import extract_cysp_from_bundle, read_cysp_animations

UB_KIND_NORMAL = "normal"
UB_KIND_PLUS = "ub_plus"
UB_KINDS = (UB_KIND_NORMAL, UB_KIND_PLUS)
UB_CACHE_SCHEMA = "pcr-data-ub-durations/v1"

# 这 7 个单位是客户端里的公主形态：UB 使用 eSpineCharacterAnimeId.PRINCESS_SKILL，
# 依次播放 <unitId>_p_1_skill … <unitId>_p_N_skill，而不是 _skill0。
PRINCESS_SKILL_UNITS = frozenset(
    {180101, 180201, 180301, 180401, 180501, 180601, 181201}
)


@dataclass(frozen=True)
class UbDuration:
    """一个角色的一类 UB 动画时长。

    常规情况每单位有 ``normal`` 与（若已开放 6★）``ub_plus`` 两条；
    同一 ``ub_kind`` 可能有多条（例如 111501 的硬币状态分支）。
    """

    unit_id: int
    unit_name: str
    ub_kind: str
    clip_names: Tuple[str, ...]
    seconds: float
    note: str = ""

    @property
    def clip_name(self) -> str:
        return " + ".join(self.clip_names)

    @property
    def frames_30fps(self) -> int:
        return int(round(self.seconds * 30))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "unit_name": self.unit_name,
            "ub_kind": self.ub_kind,
            "clip_names": list(self.clip_names),
            "clip_name": self.clip_name,
            "seconds": self.seconds,
            "frames_30fps": self.frames_30fps,
            "note": self.note,
        }


@dataclass(frozen=True)
class _UnitUbMeta:
    """UB 查询需要的 unit_data / unit_skill_data 字段。"""

    unit_id: int
    unit_name: str
    motion_type: int
    union_burst: int
    union_burst_evolution: int
    sp_union_burst: int

    @property
    def base_id(self) -> str:
        if self.motion_type != 0:
            return "000000"
        return f"{self.unit_id // 100}01"

    @property
    def class_id(self) -> str:
        if self.motion_type != 0:
            return f"{self.motion_type:02d}"
        return self.base_id

    @property
    def base_url(self) -> str:
        return f"a/spine_{self.base_id}_chara_base.cysp.unity3d"

    @property
    def common_url(self) -> str:
        return f"a/spine_{self.class_id}_common_battle.cysp.unity3d"

    @property
    def battle_url(self) -> str:
        return f"a/spine_{self.unit_id}_battle.cysp.unity3d"

    @property
    def ub_plus_alt_unit_id(self) -> Optional[int]:
        """UB+ 技能若挂在另一形态上（如 105701 → 170301），返回那一形态。"""
        if not self.union_burst_evolution:
            return None
        alt_unit_id = self.union_burst_evolution // 10
        if alt_unit_id == self.unit_id:
            return None
        return alt_unit_id


def _read_unit_ub_meta(
    db_path: str | Path, unit_ids: Optional[Sequence[int]] = None
) -> List[_UnitUbMeta]:
    """读取可编队且拥有 UB 技能记录的角色。"""
    query = (
        "SELECT u.unit_id, u.unit_name, u.motion_type, "
        "us.union_burst, us.union_burst_evolution, us.sp_union_burst "
        "FROM unit_data u "
        "JOIN chara_identity ci ON ci.unit_id = u.unit_id "
        "JOIN unit_skill_data us ON us.unit_id = u.unit_id "
        "WHERE us.union_burst != 0 "
        "OR us.union_burst_evolution != 0 "
        "OR us.sp_union_burst != 0 "
        "ORDER BY u.unit_id"
    )
    connection = open_database(db_path)
    try:
        rows = connection.execute(query).fetchall()
    except sqlite3.Error as exc:
        raise query_error("查询角色 UB 数据失败", exc) from exc
    finally:
        connection.close()

    wanted = None if unit_ids is None else {int(unit_id) for unit_id in unit_ids}
    result: List[_UnitUbMeta] = []
    for row in rows:
        unit_id = int(row["unit_id"])
        if wanted is not None and unit_id not in wanted:
            continue
        result.append(
            _UnitUbMeta(
                unit_id=unit_id,
                unit_name=str(row["unit_name"] or ""),
                motion_type=int(row["motion_type"] or 0),
                union_burst=int(row["union_burst"] or 0),
                union_burst_evolution=int(row["union_burst_evolution"] or 0),
                sp_union_burst=int(row["sp_union_burst"] or 0),
            )
        )
    return result


def _round_seconds(value: float) -> float:
    return round(float(value), 6)


def _resolve_ub_rows(
    meta: _UnitUbMeta,
    animations: Mapping[str, float],
    *,
    alt_animations: Optional[Mapping[str, float]] = None,
) -> Tuple[List[UbDuration], List[str]]:
    """按客户端动画映射从完整动画表得到该单位的 UB 行。"""
    unit_id = meta.unit_id
    prefix = f"{unit_id}_"
    rows: List[UbDuration] = []
    notes: List[str] = []

    if unit_id in PRINCESS_SKILL_UNITS:
        phase_clips: List[Tuple[int, str]] = []
        for name in sorted(animations):
            if not (name.startswith(prefix + "p_") and name.endswith("_skill")):
                continue
            middle = name[len(prefix) + 2 : -len("_skill")]
            if middle.isdigit():
                phase_clips.append((int(middle), name))
        phase_clips.sort()
        phases = [phase for phase, _ in phase_clips]
        if phases != list(range(1, len(phases) + 1)):
            raise AssetError(
                f"角色 {unit_id}（{meta.unit_name}）公主 UB 阶段片段不连续："
                f"{[clip for _, clip in phase_clips]}"
            )
        total = sum(float(animations[clip]) for _, clip in phase_clips)
        if total <= 0:
            raise AssetError(
                f"角色 {unit_id}（{meta.unit_name}）公主 UB 时长为 0："
                f"{[clip for _, clip in phase_clips]}"
            )
        rows.append(
            UbDuration(
                unit_id=unit_id,
                unit_name=meta.unit_name,
                ub_kind=UB_KIND_NORMAL,
                clip_names=tuple(clip for _, clip in phase_clips),
                seconds=_round_seconds(total),
                note="公主专属 PRINCESS_SKILL：多段 p_N_skill 顺序播放之和（不含过场影片）",
            )
        )
        notes.append(
            "公主形态 UB 使用 PRINCESS_SKILL，按 p_1_skill…p_N_skill 顺序播放；"
            "另有配套 p_skill_a_normal_<skillId>_<phase>.usm 过场影片"
        )
    else:
        skill0 = animations.get(prefix + "skill0")
        if skill0 is not None and float(skill0) > 0:
            rows.append(
                UbDuration(
                    unit_id=unit_id,
                    unit_name=meta.unit_name,
                    ub_kind=UB_KIND_NORMAL,
                    clip_names=(prefix + "skill0",),
                    seconds=_round_seconds(skill0),
                )
            )
        else:
            branch_pattern = re.compile(re.escape(prefix) + r"skill0_(\d+)")
            branches = sorted(
                (int(match.group(1)), name)
                for name in animations
                if (match := branch_pattern.fullmatch(name))
            )
            if not branches:
                raise AssetError(
                    f"角色 {unit_id}（{meta.unit_name}）缺少常态 UB 动画 "
                    f"{prefix}skill0（或状态分支）"
                )
            for _, clip in branches:
                value = float(animations[clip])
                if value <= 0:
                    raise AssetError(
                        f"角色 {unit_id}（{meta.unit_name}）UB 状态分支 {clip} 时长为 0"
                    )
                rows.append(
                    UbDuration(
                        unit_id=unit_id,
                        unit_name=meta.unit_name,
                        ub_kind=UB_KIND_NORMAL,
                        clip_names=(clip,),
                        seconds=_round_seconds(value),
                        note="状态分支；_skill0 为 0 秒占位或不存在",
                    )
                )
            notes.append(
                f"union_burst 的 _skill0 为 0 秒，实际时长取状态分支 "
                f"{'/'.join(clip for _, clip in branches)}"
            )

    if meta.union_burst_evolution:
        alt_unit_id = meta.ub_plus_alt_unit_id
        if alt_unit_id is not None:
            clip = f"{alt_unit_id}_skill_evolution0"
            source = alt_animations if alt_animations is not None else {}
            note = f"UB+ 使用 {alt_unit_id} 形态的战斗动画"
        else:
            clip = f"{unit_id}_skill_evolution0"
            source = animations
            note = ""
        if clip not in source:
            raise AssetError(
                f"角色 {unit_id}（{meta.unit_name}）缺少 UB+ 动画 {clip}"
            )
        value = float(source[clip])
        if value <= 0:
            raise AssetError(
                f"角色 {unit_id}（{meta.unit_name}）UB+ 动画 {clip} 时长为 0"
            )
        rows.append(
            UbDuration(
                unit_id=unit_id,
                unit_name=meta.unit_name,
                ub_kind=UB_KIND_PLUS,
                clip_names=(clip,),
                seconds=_round_seconds(value),
                note=note,
            )
        )

    return rows, notes


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temporary_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(temporary_path, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink(missing_ok=True)


class UbDurationManager:
    """解析并缓存角色 UB 动画时长。"""

    def __init__(
        self,
        settings: DataSettings,
        assets: AssetClient,
        *,
        concurrency: int = 8,
    ):
        self.settings = settings
        self.assets = assets
        self.concurrency = max(1, int(concurrency))
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ 缓存路径

    def asset_cache_path(self, version: int, url: str) -> Path:
        """原始资源包缓存：``asset/{版本}/{清单内 URL}``。"""
        relative = Path(url)
        if relative.is_absolute() or ".." in relative.parts:
            raise AssetError(f"非法的资源 URL：{url!r}")
        return self.settings.asset_dir / str(int(version)) / relative

    def unit_cache_path(self, version: int, unit_id: int) -> Path:
        """解析结果缓存：``ub/{版本}/{unit_id}.json``。"""
        return self.settings.ub_dir / str(int(version)) / f"{int(unit_id)}.json"

    def list_cached_versions(self) -> List[int]:
        """返回已有 UB 结果缓存的版本号（升序）。"""
        directory = self.settings.ub_dir
        if not directory.is_dir():
            return []
        versions: List[int] = []
        for path in directory.iterdir():
            if path.is_dir() and path.name.isdigit():
                versions.append(int(path.name))
        return sorted(versions)

    @staticmethod
    def _is_cached_bundle_valid(path: Path) -> bool:
        try:
            with open(path, "rb") as stream:
                return stream.read(8) == b"UnityFS\x00"
        except OSError:
            return False

    # ------------------------------------------------------------ 下载

    async def _ensure_assets(self, version: int, urls: Sequence[str]) -> None:
        """确保指定版本的原始资源包已落盘；只下载缺失/损坏的文件。"""
        self.assets.set_version(version)
        await self.assets.ensure_loaded(version)
        missing = sorted(
            {
                url
                for url in urls
                if not self._is_cached_bundle_valid(
                    self.asset_cache_path(version, url)
                )
            }
        )
        if not missing:
            return

        semaphore = asyncio.Semaphore(self.concurrency)

        async def fetch(url: str) -> None:
            async with semaphore:
                data = await self.assets.download(url)
                if not data.startswith(b"UnityFS\x00"):
                    raise AssetError(f"资源 {url} 不是 UnityFS 资源包")
                target = self.asset_cache_path(version, url)
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary_path = target.with_name(
                    f"{target.name}.{os.getpid()}.{id(data)}.tmp"
                )
                try:
                    with open(temporary_path, "wb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary_path, target)
                finally:
                    if temporary_path.exists():
                        temporary_path.unlink(missing_ok=True)

        results = await asyncio.gather(
            *(fetch(url) for url in missing), return_exceptions=True
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        if errors:
            error = errors[0]
            if isinstance(error, AssetError):
                raise error
            raise AssetError(f"下载 UB 资源失败：{error}") from error

    # ------------------------------------------------------------ 解析

    def _read_cysp(
        self,
        version: int,
        url: str,
        extracted: Dict[str, bytes],
    ) -> bytes:
        cached = extracted.get(url)
        if cached is not None:
            return cached
        path = self.asset_cache_path(version, url)
        try:
            bundle = path.read_bytes()
        except OSError as exc:
            raise AssetError(f"读取 UB 资源缓存失败 {path}：{exc}") from exc
        try:
            cysp = extract_cysp_from_bundle(bundle)
        except SpineError as exc:
            raise AssetError(f"解析 UB 资源 {url} 失败：{exc}") from exc
        extracted[url] = cysp
        return cysp

    def _compute_unit(
        self,
        version: int,
        meta: _UnitUbMeta,
        extracted: Dict[str, bytes],
    ) -> Tuple[List[UbDuration], List[str], str]:
        base = self._read_cysp(version, meta.base_url, extracted)
        common = self._read_cysp(version, meta.common_url, extracted)
        battle = self._read_cysp(version, meta.battle_url, extracted)
        try:
            spine_version, animations = read_cysp_animations(base, common, battle)
        except SpineError as exc:
            raise AssetError(
                f"解析角色 {meta.unit_id}（{meta.unit_name}）UB 动画失败：{exc}"
            ) from exc

        alt_animations: Optional[Mapping[str, float]] = None
        alt_unit_id = meta.ub_plus_alt_unit_id
        if alt_unit_id is not None:
            alt_url = f"a/spine_{alt_unit_id}_battle.cysp.unity3d"
            alt_battle = self._read_cysp(version, alt_url, extracted)
            try:
                _, alt_animations = read_cysp_animations(
                    base, common, alt_battle
                )
            except SpineError as exc:
                raise AssetError(
                    f"解析角色 {meta.unit_id}（{meta.unit_name}）UB+ 替代形态 "
                    f"{alt_unit_id} 失败：{exc}"
                ) from exc

        rows, notes = _resolve_ub_rows(
            meta, animations, alt_animations=alt_animations
        )
        return rows, notes, spine_version

    def _load_cached_unit(
        self, version: int, meta: _UnitUbMeta
    ) -> Optional[List[UbDuration]]:
        path = self.unit_cache_path(version, meta.unit_id)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(f"读取 UB 时长缓存失败 {path}: {exc}")
            return None
        if not isinstance(payload, dict):
            return None
        if (
            payload.get("schema") != UB_CACHE_SCHEMA
            or payload.get("version") != int(version)
            or payload.get("unit_id") != meta.unit_id
        ):
            return None
        raw_rows = payload.get("rows")
        if not isinstance(raw_rows, list):
            return None
        try:
            rows: List[UbDuration] = []
            for item in raw_rows:
                clips = tuple(str(name) for name in item["clip_names"])
                rows.append(
                    UbDuration(
                        unit_id=meta.unit_id,
                        unit_name=meta.unit_name,
                        ub_kind=str(item["ub_kind"]),
                        clip_names=clips,
                        seconds=float(item["seconds"]),
                        note=str(item.get("note") or ""),
                    )
                )
        except (KeyError, TypeError, ValueError):
            return None
        return rows

    def _write_unit_cache(
        self,
        version: int,
        meta: _UnitUbMeta,
        rows: List[UbDuration],
        notes: List[str],
        spine_version: str,
    ) -> None:
        payload = {
            "schema": UB_CACHE_SCHEMA,
            "version": int(version),
            "unit_id": meta.unit_id,
            "unit_name": meta.unit_name,
            "motion_type": meta.motion_type,
            "union_burst": meta.union_burst,
            "union_burst_evolution": meta.union_burst_evolution,
            "sp_union_burst": meta.sp_union_burst,
            "spine_version": spine_version,
            "notes": list(notes),
            "rows": [
                {
                    "ub_kind": row.ub_kind,
                    "clip_names": list(row.clip_names),
                    "seconds": row.seconds,
                    "note": row.note,
                }
                for row in rows
            ],
        }
        _write_json_atomic(self.unit_cache_path(version, meta.unit_id), payload)

    # ------------------------------------------------------------ 公共 API

    async def get_unit_ub_durations(
        self,
        db_path: str | Path,
        *,
        version: Optional[int] = None,
        unit_ids: Optional[Sequence[int]] = None,
        refresh: bool = False,
    ) -> List[UbDuration]:
        """返回角色 UB 动画时长列表（按 unit_id、normal→ub_plus、分支顺序）。

        - ``version`` 默认取 ``db_path`` 文件名中的 12 位版本号；
        - ``unit_ids`` 为 ``None`` 时返回全部可编队角色；传入时只计算/读取
          这些角色（未收录或没有 UB 的角色不会出现在结果中）；
        - ``refresh=True`` 忽略并重建所选单位的 UB 结果缓存；原始资源包仍
          按版本复用（同一版本的资源内容由清单固定）；
        - 缺资源、缺动画或解析失败抛 :class:`AssetError`；数据库缺表/缺列
          抛 :class:`DatabaseError`。
        """
        if isinstance(unit_ids, int):
            unit_ids = [unit_ids]
        requested_ids: Optional[List[int]] = None
        if unit_ids is not None:
            requested_ids = sorted({int(unit_id) for unit_id in unit_ids})
            if not requested_ids:
                return []

        database_version = (
            int(version)
            if version is not None
            else parse_database_version(Path(db_path))
        )
        if database_version is None:
            raise AssetError(
                f"无法从数据库路径确定版本号：{db_path}；请显式传 version"
            )

        metas = _read_unit_ub_meta(db_path, requested_ids)
        if not metas:
            return []

        async with self._lock:
            pending: List[_UnitUbMeta] = []
            rows_by_unit: Dict[int, List[UbDuration]] = {}
            for meta in metas:
                cached = None if refresh else self._load_cached_unit(
                    database_version, meta
                )
                if cached is None:
                    pending.append(meta)
                else:
                    rows_by_unit[meta.unit_id] = cached

            if pending:
                required_urls: List[str] = []
                for meta in pending:
                    required_urls.extend(
                        (meta.base_url, meta.common_url, meta.battle_url)
                    )
                    alt_unit_id = meta.ub_plus_alt_unit_id
                    if alt_unit_id is not None:
                        required_urls.append(
                            f"a/spine_{alt_unit_id}_battle.cysp.unity3d"
                        )
                await self._ensure_assets(
                    database_version, sorted(set(required_urls))
                )

                extracted: Dict[str, bytes] = {}
                for meta in pending:
                    rows, notes, spine_version = await asyncio.to_thread(
                        self._compute_unit,
                        database_version,
                        meta,
                        extracted,
                    )
                    self._write_unit_cache(
                        database_version, meta, rows, notes, spine_version
                    )
                    rows_by_unit[meta.unit_id] = rows
                    logger.debug(
                        f"UB duration parsed: unit={meta.unit_id} "
                        f"({meta.unit_name}), rows={len(rows)}"
                    )

        result: List[UbDuration] = []
        for meta in metas:
            result.extend(rows_by_unit.get(meta.unit_id, []))
        result.sort(
            key=lambda row: (
                row.unit_id,
                UB_KINDS.index(row.ub_kind) if row.ub_kind in UB_KINDS else 99,
            )
        )
        return result

    async def get_unit_ub_duration(
        self,
        db_path: str | Path,
        unit_id: int,
        *,
        ub_kind: str = UB_KIND_NORMAL,
        variant: int = 0,
        version: Optional[int] = None,
        refresh: bool = False,
    ) -> Optional[float]:
        """返回某角色某类 UB 的时长（秒）；没有对应记录时返回 ``None``。

        ``variant`` 用于同类 UB 有多个状态分支时选择第几个（按片段编号
        排序，默认 0）。需要全部片段名时请用 :meth:`get_unit_ub_durations`。
        """
        if ub_kind not in UB_KINDS:
            raise ValueError(f"未知的 ub_kind：{ub_kind!r}，可选 {UB_KINDS}")
        rows = await self.get_unit_ub_durations(
            db_path,
            version=version,
            unit_ids=[int(unit_id)],
            refresh=refresh,
        )
        selected = [row for row in rows if row.ub_kind == ub_kind]
        if variant < 0 or variant >= len(selected):
            return None
        return selected[variant].seconds


def normalize_ub_kind(ub_kind: Optional[str]) -> Optional[str]:
    """校验可选的 UB 类型过滤参数。"""
    if ub_kind is None:
        return None
    if ub_kind not in UB_KINDS:
        raise ValueError(f"未知的 ub_kind：{ub_kind!r}，可选 {UB_KINDS}")
    return ub_kind

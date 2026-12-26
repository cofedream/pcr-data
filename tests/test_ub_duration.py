"""角色 UB 时长：Spine 解析、动画映射与按版本缓存。"""

from __future__ import annotations

import json
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pcr_data import (
    AssetError,
    DataService,
    DataSettings,
    DatabaseError,
    SpineError,
    UbDuration,
    UbDurationManager,
)
from pcr_data.spine import (
    encode_varint,
    merge_cysp_parts,
    parse_cysp,
    read_cysp_animations,
    read_skeleton_data,
)
from pcr_data.ub_duration import (
    _UnitUbMeta,
    _resolve_ub_rows,
    _read_unit_ub_meta,
)

from helpers import prepare_master_database

VERSION = 202612111840


# ---------------------------------------------------------------- Spine 夹具


def _text(value: str) -> bytes:
    if value is None:
        return encode_varint(0)
    encoded = value.encode("utf-8")
    if not encoded:
        return encode_varint(1)
    return encode_varint(len(encoded) + 1) + encoded


def _f32(value: float) -> bytes:
    return struct.pack(">f", value)


def _i32(value: int) -> bytes:
    return struct.pack(">i", value)


def _skeleton_prefix(version: str = "3.6.39") -> bytes:
    """最小 3.6 骨架头：一个 root 骨骼、无插槽/皮肤/事件。"""
    out = bytearray()
    out += _text("fixture-hash")
    out += _text(version)
    out += _f32(1.0) + _f32(1.0)
    out += b"\x00"  # nonessential
    out += encode_varint(1)  # bones
    out += _text("root")
    out += _f32(0.0) * 8  # rotation, x, y, scaleX, scaleY, shearX, shearY, length
    out += encode_varint(0)  # transform mode
    out += encode_varint(0)  # slots
    out += encode_varint(0)  # IK constraints
    out += encode_varint(0)  # transform constraints
    out += encode_varint(0)  # path constraints
    out += encode_varint(0)  # default skin
    out += encode_varint(0)  # named skins
    out += encode_varint(0)  # events
    return bytes(out)


def _tail_sections() -> bytes:
    """bone 时间轴之后的 6 个空段落（IK/transform/path/deform/draw/event）。"""
    return encode_varint(0) * 6


def _rotate_animation(name: str, frames, *, curve: int = 2) -> bytes:
    out = bytearray(_text(name))
    out += encode_varint(0)  # slot timelines
    out += encode_varint(1) + encode_varint(0) + encode_varint(1)  # bone, index, count
    out += b"\x00" + encode_varint(len(frames))  # rotate, frames
    for index, (time, value) in enumerate(frames):
        out += _f32(time) + _f32(value)
        if index < len(frames) - 1:
            if curve == 2:
                out += b"\x02" + _f32(0.25) * 4
            else:
                out += bytes([curve])
    out += _tail_sections()
    return bytes(out)


def _translate_animation(name: str, frames) -> bytes:
    out = bytearray(_text(name))
    out += encode_varint(0)  # slot timelines
    out += encode_varint(1) + encode_varint(0) + encode_varint(1)
    out += b"\x01" + encode_varint(len(frames))  # translate
    for index, (time, x, y) in enumerate(frames):
        out += _f32(time) + _f32(x) + _f32(y)
        if index < len(frames) - 1:
            out += b"\x00"  # linear
    out += _tail_sections()
    return bytes(out)


def _rich_animation(name: str) -> bytes:
    """覆盖 slot/IK/transform/path/deform/drawOrder/event 时间轴的合成动画。"""
    out = bytearray(_text(name))
    # slot timelines：attachment、color、two-color
    out += encode_varint(1) + encode_varint(0) + encode_varint(3)
    out += b"\x00" + encode_varint(2) + _f32(0.0) + _text("a") + _f32(0.5) + _text("b")
    out += b"\x01" + encode_varint(1) + _f32(1.0) + _i32(-1)
    out += b"\x02" + encode_varint(1) + _f32(1.5) + _i32(-1) + _i32(0)
    # bone：translate 两帧，第一帧带 bezier 曲线
    out += encode_varint(1) + encode_varint(0) + encode_varint(1)
    out += b"\x01" + encode_varint(2)
    out += _f32(0.0) + _f32(0.0) + _f32(0.0) + b"\x02" + _f32(0.0) * 4
    out += _f32(3.0) + _f32(1.0) + _f32(1.0)
    # IK：两帧，第一帧 stepped
    out += encode_varint(1) + encode_varint(0) + encode_varint(2)
    out += _f32(0.0) + _f32(1.0) + b"\xff" + b"\x01"
    out += _f32(4.0) + _f32(1.0) + b"\x01"
    # transform constraint
    out += encode_varint(1) + encode_varint(0) + encode_varint(1)
    out += _f32(5.0) + _f32(0.0) * 4
    # path constraint：position + mix
    out += encode_varint(1) + encode_varint(0) + encode_varint(2)
    out += b"\x00" + encode_varint(1) + _f32(6.0) + _f32(0.0)
    out += b"\x02" + encode_varint(2)
    out += _f32(0.0) + _f32(0.0) + _f32(0.0) + b"\x02" + _f32(0.0) * 4
    out += _f32(7.0) + _f32(1.0) + _f32(1.0)
    # deform：两帧，第一帧带 offset 与曲线
    out += encode_varint(1) + encode_varint(0) + encode_varint(1) + encode_varint(0)
    out += encode_varint(1) + _text("mesh") + encode_varint(2)
    out += _f32(0.0) + encode_varint(1) + encode_varint(0) + _f32(0.5) + b"\x01"
    out += _f32(8.0) + encode_varint(0)
    # draw order
    out += encode_varint(1) + _f32(9.0) + encode_varint(1) + encode_varint(0) + encode_varint(0)
    # event
    out += encode_varint(1) + _f32(10.0) + encode_varint(0) + encode_varint(0) + _f32(0.0)
    out += b"\x01" + _text("x")
    return bytes(out)


def _cysp(count: int, payload: bytes) -> bytes:
    header = bytearray(32 * (count + 1))
    header[:4] = b"cysp"
    struct.pack_into("<I", header, 12, count)
    return bytes(header) + payload


class SpineParserTests(unittest.TestCase):
    def test_read_skeleton_data_durations(self):
        skeleton = _skeleton_prefix() + encode_varint(2)
        skeleton += _rotate_animation(
            "100101_skill0", [(0.0, 0.0), (1.5, 30.0)]
        )
        skeleton += _translate_animation(
            "100101_skill_evolution0", [(0.0, 0.0, 0.0), (2.25, 1.0, 1.0)]
        )
        version, animations = read_skeleton_data(skeleton)
        self.assertEqual(version, "3.6.39")
        self.assertEqual(set(animations), {"100101_skill0", "100101_skill_evolution0"})
        self.assertAlmostEqual(animations["100101_skill0"], 1.5)
        self.assertAlmostEqual(animations["100101_skill_evolution0"], 2.25)

    def test_read_skeleton_data_all_timeline_types(self):
        skeleton = _skeleton_prefix() + encode_varint(1) + _rich_animation("rich")
        _version, animations = read_skeleton_data(skeleton)
        self.assertAlmostEqual(animations["rich"], 10.0)

    def test_read_skeleton_data_rejects_bad_version_and_trailing_bytes(self):
        with self.assertRaises(SpineError):
            read_skeleton_data(_skeleton_prefix("4.0.0") + encode_varint(0))
        with self.assertRaises(SpineError):
            read_skeleton_data(_skeleton_prefix() + encode_varint(0) + b"junk")
        with self.assertRaises(SpineError):
            read_skeleton_data(b"\x00")

    def test_cysp_header_and_merge(self):
        self.assertEqual(parse_cysp(_cysp(2, b"payload")), (2, b"payload"))
        with self.assertRaises(SpineError):
            parse_cysp(b"not-cysp")
        with self.assertRaises(SpineError):
            parse_cysp(b"cysp" + b"\x00" * 8 + struct.pack("<I", 999) + b"\x00" * 8)

        merged = merge_cysp_parts(
            _cysp(1, b"BASE"), _cysp(2, b"COMMON"), _cysp(3, b"BATTLE")
        )
        self.assertEqual(
            merged,
            b"BASE" + encode_varint(5) + b"COMMON" + b"BATTLE",
        )

    def test_read_cysp_animations_merges_common_and_battle(self):
        base = _cysp(1, _skeleton_prefix())
        common = _cysp(
            1,
            _rotate_animation("01_attack", [(0.0, 0.0), (1.25, 0.0)], curve=1),
        )
        battle = _cysp(
            1,
            _rotate_animation(
                "100101_skill0", [(0.0, 0.0), (4.366666793823242, 0.0)]
            ),
        )
        version, animations = read_cysp_animations(base, common, battle)
        self.assertEqual(version, "3.6.39")
        self.assertEqual(set(animations), {"01_attack", "100101_skill0"})
        self.assertAlmostEqual(animations["01_attack"], 1.25)
        self.assertAlmostEqual(animations["100101_skill0"], 4.366666793823242)

    def test_empty_common_and_battle_is_rejected(self):
        with self.assertRaises(SpineError):
            merge_cysp_parts(
                _cysp(1, _skeleton_prefix()), _cysp(0, b""), _cysp(0, b"")
            )

    def test_encode_varint(self):
        self.assertEqual(encode_varint(0), b"\x00")
        self.assertEqual(encode_varint(127), b"\x7f")
        self.assertEqual(encode_varint(128), b"\x80\x01")
        self.assertEqual(encode_varint(300), b"\xac\x02")


class UbMappingTests(unittest.TestCase):
    def _meta(self, unit_id=100101, motion_type=1, evolution=0, sp=0, name="角色"):
        return _UnitUbMeta(
            unit_id=unit_id,
            unit_name=name,
            motion_type=motion_type,
            union_burst=unit_id * 10 + 1,
            union_burst_evolution=evolution,
            sp_union_burst=sp,
        )

    def test_normal_and_ub_plus(self):
        meta = self._meta(evolution=1001011, name="日和莉")
        rows, notes = _resolve_ub_rows(
            meta,
            {
                "100101_skill0": 4.366666793823242,
                "100101_skill_evolution0": 6.0,
                "100101_skill1": 2.0,
            },
        )
        self.assertEqual(notes, [])
        self.assertEqual(
            [(row.ub_kind, row.clip_name, row.seconds) for row in rows],
            [
                ("normal", "100101_skill0", 4.366667),
                ("ub_plus", "100101_skill_evolution0", 6.0),
            ],
        )
        self.assertEqual(rows[0].frames_30fps, 131)
        self.assertEqual(rows[1].frames_30fps, 180)
        self.assertEqual(rows[0].clip_names, ("100101_skill0",))
        payload = rows[0].to_dict()
        self.assertEqual(payload["ub_kind"], "normal")
        self.assertEqual(payload["clip_name"], "100101_skill0")
        self.assertEqual(payload["frames_30fps"], 131)

    def test_princess_sums_phase_clips_only(self):
        meta = self._meta(180101, motion_type=0, name="日和莉（公主）")
        rows, notes = _resolve_ub_rows(
            meta,
            {
                "180101_p_2_skill": 0.25,
                "180101_p_1_skill": 0.5,
                "180101_skill1": 9.0,
                "180101_skill2": 9.0,
                "180101_p_1_skill_extra": 9.0,
            },
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].ub_kind, "normal")
        self.assertEqual(
            rows[0].clip_names,
            ("180101_p_1_skill", "180101_p_2_skill"),
        )
        self.assertEqual(rows[0].seconds, 0.75)
        self.assertTrue(notes)

    def test_princess_requires_contiguous_phases(self):
        meta = self._meta(180101, motion_type=0, name="日和莉（公主）")
        with self.assertRaises(AssetError):
            _resolve_ub_rows(
                meta,
                {"180101_p_1_skill": 0.5, "180101_p_3_skill": 0.5},
            )

    def test_state_branches_for_zero_skill0(self):
        meta = self._meta(111501, motion_type=10, name="克莉丝提娜（圣诞节）")
        rows, notes = _resolve_ub_rows(
            meta,
            {
                "111501_skill0": 0.0,
                "111501_skill0_2": 4.1,
                "111501_skill0_1": 3.933333396911621,
                "111501_skill1": 2.0,
            },
        )
        self.assertEqual(
            [(row.ub_kind, row.clip_names, row.seconds) for row in rows],
            [
                ("normal", ("111501_skill0_1",), 3.933333),
                ("normal", ("111501_skill0_2",), 4.1),
            ],
        )
        self.assertTrue(notes)

    def test_ub_plus_can_use_alternate_form(self):
        meta = self._meta(105701, motion_type=4, evolution=1703011, name="姬塔")
        rows, _notes = _resolve_ub_rows(
            meta,
            {"105701_skill0": 4.766666889190674},
            alt_animations={"170301_skill_evolution0": 6.0},
        )
        self.assertEqual(
            [(row.ub_kind, row.clip_names, row.seconds) for row in rows],
            [
                ("normal", ("105701_skill0",), 4.766667),
                ("ub_plus", ("170301_skill_evolution0",), 6.0),
            ],
        )

    def test_missing_clips_raise(self):
        meta = self._meta(100101)
        with self.assertRaises(AssetError):
            _resolve_ub_rows(meta, {"100101_skill1": 2.0})
        with self.assertRaises(AssetError):
            _resolve_ub_rows(
                self._meta(100101, evolution=1001011),
                {"100101_skill0": 1.0},
            )
        with self.assertRaises(AssetError):
            _resolve_ub_rows(
                self._meta(100101, evolution=1001011),
                {"100101_skill0": 1.0, "100101_skill_evolution0": 0.0},
            )


# ---------------------------------------------------------------- 合成数据库/资源


UNIT_SPECS = [
    # unit_id, unit_name, motion_type, union_burst, union_burst_evolution, sp_union_burst
    (100101, "日和莉", 1, 1001001, 1001011, 0),
    (100201, "优衣", 7, 0, 0, 0),  # 没有 UB：不应出现在结果中
    (105701, "姬塔", 4, 1057001, 1703011, 0),
    (111501, "克莉丝提娜（圣诞节）", 10, 1115001, 0, 1115100),
    (180101, "日和莉（公主）", 0, 1801001, 0, 0),
]
UB_SPECS = [spec for spec in UNIT_SPECS if any(spec[3:])]
V1_ANIMATIONS = {
    100101: {"100101_skill0": 1.5, "100101_skill_evolution0": 2.25},
    105701: {"105701_skill0": 3.0},
    111501: {
        "111501_skill0": 0.0,
        "111501_skill0_1": 1.25,
        "111501_skill0_2": 2.5,
    },
    180101: {
        "180101_p_1_skill": 0.5,
        "180101_p_2_skill": 0.25,
        "180101_skill1": 9.0,
    },
}
V1_ALT_ANIMATIONS = {170301: {"170301_skill_evolution0": 4.0}}


def build_bundles(animations=None, alt_animations=None):
    """构造 ``{url: UnityFS 字节}``；战斗包内是 JSON 描述，由测试桩读取。"""
    animations = V1_ANIMATIONS if animations is None else animations
    alt_animations = V1_ALT_ANIMATIONS if alt_animations is None else alt_animations
    bundles = {}

    def put(url, payload):
        bundles[url] = b"UnityFS\x00" + payload

    for unit_id, _name, motion_type, _ub, evolution, _sp in UB_SPECS:
        base_id = "000000" if motion_type != 0 else f"{unit_id // 100}01"
        class_id = f"{motion_type:02d}" if motion_type != 0 else base_id
        put(f"a/spine_{base_id}_chara_base.cysp.unity3d", b"BASE")
        put(f"a/spine_{class_id}_common_battle.cysp.unity3d", b"COMMON")
        put(
            f"a/spine_{unit_id}_battle.cysp.unity3d",
            json.dumps({"animations": animations[unit_id]}).encode("utf-8"),
        )
        alt_unit = evolution // 10 if evolution else 0
        if alt_unit and alt_unit != unit_id:
            put(
                f"a/spine_{alt_unit}_battle.cysp.unity3d",
                json.dumps({"animations": alt_animations[alt_unit]}).encode("utf-8"),
            )
    return bundles


def create_ub_db(path: Path, *, prepare: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path))
    try:
        connection.execute(
            "CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY, unit_name TEXT, "
            "motion_type INTEGER)"
        )
        connection.execute(
            "CREATE TABLE chara_identity (unit_id INTEGER PRIMARY KEY)"
        )
        connection.execute(
            "CREATE TABLE unit_skill_data (unit_id INTEGER PRIMARY KEY, "
            "union_burst INTEGER, union_burst_evolution INTEGER, "
            "sp_union_burst INTEGER)"
        )
        for spec in UNIT_SPECS:
            unit_id, name, motion_type, ub, evolution, sp = spec
            connection.execute(
                "INSERT INTO unit_data VALUES (?, ?, ?)",
                (unit_id, name, motion_type),
            )
            connection.execute(
                "INSERT INTO chara_identity VALUES (?)", (unit_id,)
            )
            connection.execute(
                "INSERT INTO unit_skill_data VALUES (?, ?, ?, ?)",
                (unit_id, ub, evolution, sp),
            )
        connection.commit()
    finally:
        connection.close()
    if prepare:
        prepare_master_database(path)
    return path


class FakeUbAssets:
    def __init__(self, bundles_by_version):
        self.bundles_by_version = bundles_by_version
        self.ver = None
        self.loaded = []
        self.download_calls = []
        self.closed = False

    def set_version(self, ver):
        self.ver = int(ver)

    async def ensure_loaded(self, ver=None):
        if ver is not None:
            self.ver = int(ver)
        self.loaded.append(self.ver)

    async def download(self, url):
        self.download_calls.append((self.ver, url))
        try:
            return self.bundles_by_version[self.ver][url]
        except KeyError as exc:
            raise AssetError(f"资源清单中不存在：{url}") from exc

    async def close(self):
        self.closed = True


def fake_extract(bundle: bytes) -> bytes:
    if not bundle.startswith(b"UnityFS\x00"):
        raise SpineError("not UnityFS")
    return bundle[8:]


class UbManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.settings = DataSettings.load(self.tmpdir.name)
        self.db_path = create_ub_db(
            self.settings.db_dir / f"{VERSION}.db"
        )
        self.read_calls = 0
        self.extract_patch = patch(
            "pcr_data.ub_duration.extract_cysp_from_bundle",
            side_effect=fake_extract,
        )
        self.read_patch = patch(
            "pcr_data.ub_duration.read_cysp_animations",
            side_effect=self._fake_read,
        )
        self.extract_patch.start()
        self.read_patch.start()
        self.addCleanup(self.extract_patch.stop)
        self.addCleanup(self.read_patch.stop)

    def _fake_read(self, base, common, battle):
        self.read_calls += 1
        return "3.6.39", json.loads(battle.decode("utf-8"))["animations"]

    def _manager(self, version=VERSION, bundles=None):
        bundles = {version: build_bundles() if bundles is None else bundles}
        assets = FakeUbAssets(bundles)
        return UbDurationManager(self.settings, assets), assets

    async def test_full_mapping_and_filters(self):
        manager, assets = self._manager()
        rows = await manager.get_unit_ub_durations(self.db_path, version=VERSION)
        self.assertEqual(
            [
                (row.unit_id, row.ub_kind, row.clip_name, row.seconds)
                for row in rows
            ],
            [
                (100101, "normal", "100101_skill0", 1.5),
                (100101, "ub_plus", "100101_skill_evolution0", 2.25),
                (105701, "normal", "105701_skill0", 3.0),
                (105701, "ub_plus", "170301_skill_evolution0", 4.0),
                (111501, "normal", "111501_skill0_1", 1.25),
                (111501, "normal", "111501_skill0_2", 2.5),
                (180101, "normal", "180101_p_1_skill + 180101_p_2_skill", 0.75),
            ],
        )
        # 100201 整行都是 0，不是有 UB 的角色。
        self.assertNotIn(100201, {row.unit_id for row in rows})

        only = await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[180101]
        )
        self.assertEqual([row.unit_id for row in only], [180101])
        self.assertEqual(
            await manager.get_unit_ub_duration(
                self.db_path, 100101, ub_kind="ub_plus", version=VERSION
            ),
            2.25,
        )
        self.assertEqual(
            await manager.get_unit_ub_duration(
                self.db_path,
                111501,
                ub_kind="normal",
                variant=1,
                version=VERSION,
            ),
            2.5,
        )
        self.assertIsNone(
            await manager.get_unit_ub_duration(
                self.db_path, 111501, ub_kind="normal", variant=2, version=VERSION
            )
        )
        self.assertIsNone(
            await manager.get_unit_ub_duration(
                self.db_path, 100201, version=VERSION
            )
        )
        with self.assertRaises(ValueError):
            await manager.get_unit_ub_duration(
                self.db_path, 100101, ub_kind="bad", version=VERSION
            )

    async def test_only_requested_assets_are_downloaded(self):
        manager, assets = self._manager()
        rows = await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[100101]
        )
        self.assertEqual([row.unit_id for row in rows], [100101, 100101])
        self.assertEqual(
            {url for _version, url in assets.download_calls},
            {
                "a/spine_000000_chara_base.cysp.unity3d",
                "a/spine_01_common_battle.cysp.unity3d",
                "a/spine_100101_battle.cysp.unity3d",
            },
        )

    async def test_cache_hit_raw_cache_and_refresh(self):
        manager, assets = self._manager()
        first = await manager.get_unit_ub_durations(self.db_path, version=VERSION)
        download_count = len(assets.download_calls)
        read_count = self.read_calls
        cache_dir = self.settings.ub_dir / str(VERSION)
        self.assertEqual(len(list(cache_dir.glob("*.json"))), len(UB_SPECS))
        self.assertTrue(
            (self.settings.asset_dir / str(VERSION) / "a" / "spine_100101_battle.cysp.unity3d").is_file()
        )

        second = await manager.get_unit_ub_durations(self.db_path, version=VERSION)
        self.assertEqual(second, first)
        self.assertEqual(len(assets.download_calls), download_count)
        self.assertEqual(self.read_calls, read_count)

        # 只删解析结果：应复用原始资源包，不重新下载，但要重新解析。
        (cache_dir / "100101.json").unlink()
        third = await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[100101]
        )
        self.assertEqual([row.seconds for row in third], [1.5, 2.25])
        self.assertEqual(len(assets.download_calls), download_count)
        self.assertEqual(self.read_calls, read_count + 1)

        # refresh 忽略结果缓存，但仍复用原始资源包。
        await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[100101], refresh=True
        )
        self.assertEqual(len(assets.download_calls), download_count)
        self.assertEqual(self.read_calls, read_count + 2)

        # 结果缓存损坏：自动重算。
        (cache_dir / "111501.json").write_text("{broken", encoding="utf-8")
        recovered = await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[111501]
        )
        self.assertEqual([row.seconds for row in recovered], [1.25, 2.5])
        self.assertEqual(len(assets.download_calls), download_count)

        # 原始包损坏：refresh 时按版本缓存检查并重新下载。
        raw_path = (
            self.settings.asset_dir
            / str(VERSION)
            / "a"
            / "spine_100101_battle.cysp.unity3d"
        )
        raw_path.write_bytes(b"broken-bundle")
        await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[100101], refresh=True
        )
        self.assertEqual(len(assets.download_calls), download_count + 1)
        self.assertTrue(raw_path.read_bytes().startswith(b"UnityFS\x00"))

    async def test_versions_are_cached_separately(self):
        version2 = VERSION + 1
        animations2 = dict(V1_ANIMATIONS)
        animations2[100101] = {
            "100101_skill0": 8.5,
            "100101_skill_evolution0": 9.5,
        }
        second_db = create_ub_db(self.settings.db_dir / f"{version2}.db")
        bundles2 = build_bundles(animations2)
        assets = FakeUbAssets(
            {VERSION: build_bundles(), version2: bundles2}
        )
        manager = UbDurationManager(self.settings, assets)

        rows1 = await manager.get_unit_ub_durations(
            self.db_path, version=VERSION, unit_ids=[100101]
        )
        rows2 = await manager.get_unit_ub_durations(
            second_db, version=version2, unit_ids=[100101]
        )
        self.assertEqual([row.seconds for row in rows1], [1.5, 2.25])
        self.assertEqual([row.seconds for row in rows2], [8.5, 9.5])
        self.assertTrue(
            (self.settings.ub_dir / str(VERSION) / "100101.json").is_file()
        )
        self.assertTrue(
            (self.settings.ub_dir / str(version2) / "100101.json").is_file()
        )
        self.assertEqual(
            manager.list_cached_versions(), [VERSION, version2]
        )
        self.assertTrue(
            (
                self.settings.asset_dir
                / str(version2)
                / "a"
                / "spine_100101_battle.cysp.unity3d"
            ).is_file()
        )

    async def test_missing_asset_and_database_errors(self):
        manager, assets = self._manager()
        del assets.bundles_by_version[VERSION][
            "a/spine_180101_battle.cysp.unity3d"
        ]
        with self.assertRaises(AssetError):
            await manager.get_unit_ub_durations(
                self.db_path, version=VERSION, unit_ids=[180101]
            )

        empty_db = self.settings.data_dir / "empty.db"
        sqlite3.connect(str(empty_db)).close()
        with self.assertRaises(DatabaseError):
            await manager.get_unit_ub_durations(empty_db, version=VERSION)

    async def test_version_from_database_filename(self):
        manager, _assets = self._manager()
        rows = await manager.get_unit_ub_durations(
            self.db_path, unit_ids=[100101]
        )
        self.assertEqual([row.seconds for row in rows], [1.5, 2.25])


class DataServiceUbDurationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.settings = DataSettings.load(self.tmpdir.name)
        create_ub_db(self.settings.db_dir / f"{VERSION}.db", prepare=True)
        self.read_calls = 0
        self.extract_patch = patch(
            "pcr_data.ub_duration.extract_cysp_from_bundle",
            side_effect=fake_extract,
        )
        self.read_patch = patch(
            "pcr_data.ub_duration.read_cysp_animations",
            side_effect=self._fake_read,
        )
        self.extract_patch.start()
        self.read_patch.start()
        self.addCleanup(self.extract_patch.stop)
        self.addCleanup(self.read_patch.stop)
        self.assets = FakeUbAssets({VERSION: build_bundles()})
        self.service = DataService(self.settings, assets=self.assets)
        await self.service.init()

    def _fake_read(self, base, common, battle):
        self.read_calls += 1
        return "3.6.39", json.loads(battle.decode("utf-8"))["animations"]

    async def asyncTearDown(self):
        await self.service.close()
        self.tmpdir.cleanup()

    async def test_service_character_ub_methods(self):
        rows = await self.service.get_unit_ub_durations(100101)
        self.assertEqual(
            [(row.ub_kind, row.seconds) for row in rows],
            [("normal", 1.5), ("ub_plus", 2.25)],
        )
        self.assertEqual(await self.service.get_unit_ub_duration(100101), 1.5)
        self.assertEqual(
            await self.service.get_unit_ub_duration(100101, ub_kind="ub_plus"),
            2.25,
        )
        self.assertEqual(
            await self.service.get_unit_ub_duration(
                111501, ub_kind="normal", variant=1
            ),
            2.5,
        )
        self.assertIsNone(await self.service.get_unit_ub_duration(100201))
        self.assertIsNone(await self.service.get_unit_ub_duration(999999))

        plus_rows = await self.service.get_unit_ub_durations(ub_kind="ub_plus")
        self.assertEqual(
            [(row.unit_id, row.ub_kind) for row in plus_rows],
            [(100101, "ub_plus"), (105701, "ub_plus")],
        )
        self.assertEqual(
            [row.unit_id for row in await self.service.get_unit_ub_durations(180101)],
            [180101],
        )
        with self.assertRaises(ValueError):
            await self.service.get_unit_ub_durations(ub_kind="bad")

        status = self.service.status()
        self.assertEqual(status["ub_versions"], [VERSION])
        self.assertIn(str(VERSION), self.service.status_text())
        self.assertTrue(
            (
                self.settings.asset_dir
                / str(VERSION)
                / "a"
                / "spine_100101_battle.cysp.unity3d"
            ).is_file()
        )
        self.assertTrue(
            (self.settings.ub_dir / str(VERSION) / "100101.json").is_file()
        )
        assert self.read_calls > 0
        await self.service.close()
        self.assertTrue(self.assets.closed)


if __name__ == "__main__":
    unittest.main()

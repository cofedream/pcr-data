"""读取公主连结战斗资源里的 cysp / Spine 3.6 动画时长。

这里只做一件事：把 ``spine_<unit_id>_battle.cysp.unity3d`` 里的动画名与
``Animation.duration`` 读出来。实现是 Spine 3.6 二进制格式的最小只读
解析器（对照 Esoteric Software 的 ``SkeletonBinary`` 3.6 移植），不依赖
Spine 商业运行时，也不加载贴图、不应用动画。

cysp 的分段规则（与游戏客户端一致）：

- ``*_CHARA_BASE.cysp`` 是骨架定义；
- ``*_COMMON_BATTLE.cysp`` 是职业通用动画；
- ``*_BATTLE.cysp`` 是该角色的专属动画；
- 角色完整骨架 = base 数据 + 动画总数 varint + common 数据 + battle 数据。

本模块抛出 :class:`SpineError`；上层会按需转换成 ``AssetError`` 或缓存
解析失败信息。
"""

from __future__ import annotations

import struct
from typing import Dict, Tuple

from .errors import SpineError

CYSP_MAGIC = b"cysp"
CYSP_HEADER_ENTRY_SIZE = 32
SUPPORTED_SPINE_MAJOR = "3.6"


def encode_varint(value: int) -> bytes:
    """Spine 二进制使用无符号 LEB128 写长度/计数。"""
    number = int(value)
    if number < 0:
        raise ValueError("varint 不能为负数")
    out = bytearray()
    while number > 0x7F:
        out.append((number & 0x7F) | 0x80)
        number >>= 7
    out.append(number)
    return bytes(out)


class _Reader:
    """按 Spine 3.6 二进制约定读取缓冲区。"""

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def _require(self, size: int) -> int:
        if size < 0 or self.pos + size > len(self.data):
            raise SpineError(
                f"Spine 数据在偏移 {self.pos} 处提前结束（需要 {size} 字节）"
            )
        start = self.pos
        self.pos += size
        return start

    def byte(self) -> int:
        return self.data[self._require(1)]

    def sbyte(self) -> int:
        value = self.byte()
        return value - 256 if value >= 128 else value

    def boolean(self) -> bool:
        return self.byte() != 0

    def float(self) -> float:
        return struct.unpack_from(">f", self.data, self._require(4))[0]

    def int32(self) -> int:
        return struct.unpack_from(">i", self.data, self._require(4))[0]

    def varint(self, positive: bool = True) -> int:
        result = 0
        for index in range(5):
            value = self.byte()
            result |= (value & 0x7F) << (7 * index)
            if not value & 0x80:
                break
            if index == 4:
                raise SpineError(
                    f"Spine varint 过长（偏移 {self.pos}）"
                )
        if not positive:
            return (result >> 1) ^ -(result & 1)
        return result

    def string(self) -> str | None:
        length = self.varint()
        if length == 0:
            return None
        if length == 1:
            return ""
        start = self._require(length - 1)
        try:
            return self.data[start : start + length - 1].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SpineError(f"Spine 字符串不是合法 UTF-8：{exc}") from exc

    def skip(self, size: int) -> None:
        self._require(size)


def parse_cysp(data: bytes) -> Tuple[int, bytes]:
    """校验 cysp 头并返回 ``(分段计数, 数据区)``。

    cysp 以 ``cysp`` 开头，偏移 12 处是 uint32 计数；其后是
    ``(计数 + 1)`` 个 32 字节的头表项，真正的数据从 ``32 * (计数 + 1)``
    开始。
    """
    raw = bytes(data)
    if len(raw) < 16 or raw[:4] != CYSP_MAGIC:
        raise SpineError("不是 cysp 资源（缺少 cysp 魔数）")
    count = struct.unpack_from("<I", raw, 12)[0]
    start = CYSP_HEADER_ENTRY_SIZE * (count + 1)
    if start > len(raw):
        raise SpineError(
            f"cysp 头表越界：count={count}, size={len(raw)}"
        )
    return count, raw[start:]


def merge_cysp_parts(
    chara_base: bytes,
    common_battle: bytes,
    battle: bytes,
) -> bytes:
    """把骨架与两段动画数据合成一个可读取的 Spine 二进制。"""
    _base_count, base_data = parse_cysp(chara_base)
    common_count, common_data = parse_cysp(common_battle)
    battle_count, battle_data = parse_cysp(battle)
    animation_count = common_count + battle_count
    if animation_count <= 0:
        raise SpineError("common_battle 与 battle 没有动画数据")
    return b"".join(
        (
            base_data,
            encode_varint(animation_count),
            common_data,
            battle_data,
        )
    )


def _read_short_array(reader: _Reader) -> None:
    count = reader.varint()
    reader.skip(count * 2)


def _read_vertices(reader: _Reader, vertex_count: int) -> None:
    if not reader.boolean():
        reader.skip(vertex_count * 2 * 4)
        return
    for _ in range(vertex_count):
        bone_count = reader.varint()
        for _ in range(bone_count):
            reader.varint()
            reader.float()
            reader.float()
            reader.float()


def _read_attachment(reader: _Reader, nonessential: bool) -> None:
    reader.string()  # attachment name
    attachment_type = reader.byte()
    if attachment_type == 0:  # region
        reader.string()  # path
        for _ in range(7):  # rotation, x, y, scaleX, scaleY, width, height
            reader.float()
        reader.int32()  # color
    elif attachment_type == 1:  # bounding box
        vertex_count = reader.varint()
        _read_vertices(reader, vertex_count)
        if nonessential:
            reader.int32()
    elif attachment_type == 2:  # mesh
        reader.string()  # path
        reader.int32()  # color
        vertex_count = reader.varint()
        reader.skip(vertex_count * 2 * 4)  # uvs
        _read_short_array(reader)  # triangles
        _read_vertices(reader, vertex_count)
        reader.varint()  # hull length
        if nonessential:
            _read_short_array(reader)  # edges
            reader.float()
            reader.float()
    elif attachment_type == 3:  # linked mesh
        reader.string()  # path
        reader.int32()  # color
        reader.string()  # skin name
        reader.string()  # parent
        reader.boolean()  # inherit deform
        if nonessential:
            reader.float()
            reader.float()
    elif attachment_type == 4:  # path
        reader.boolean()  # closed
        reader.boolean()  # constant speed
        vertex_count = reader.varint()
        _read_vertices(reader, vertex_count)
        for _ in range(vertex_count // 3):
            reader.float()
        if nonessential:
            reader.int32()
    elif attachment_type == 5:  # point
        reader.float()  # rotation
        reader.float()  # x
        reader.float()  # y
        if nonessential:
            reader.int32()
    elif attachment_type == 6:  # clipping
        reader.varint()  # end slot index
        vertex_count = reader.varint()
        _read_vertices(reader, vertex_count)
        if nonessential:
            reader.int32()
    else:
        raise SpineError(f"未知的 Spine attachment 类型：{attachment_type}")


def _read_skin(reader: _Reader, nonessential: bool) -> None:
    slot_count = reader.varint()
    if slot_count == 0:
        return
    for _ in range(slot_count):
        reader.varint()  # slot index
        attachment_count = reader.varint()
        for _ in range(attachment_count):
            reader.string()  # attachment entry name
            _read_attachment(reader, nonessential)


def _read_curve(reader: _Reader) -> None:
    curve_type = reader.byte()
    if curve_type == 2:  # bezier
        reader.float()
        reader.float()
        reader.float()
        reader.float()
    elif curve_type not in (0, 1):  # linear / stepped
        raise SpineError(f"未知的 Spine 曲线类型：{curve_type}")


def _read_animation(reader: _Reader) -> float:
    duration = 0.0

    # Slot timelines.
    for _ in range(reader.varint()):
        reader.varint()  # slot index
        for _ in range(reader.varint()):
            timeline_type = reader.byte()
            frame_count = reader.varint()
            last_time = 0.0
            if timeline_type == 0:  # attachment
                for _ in range(frame_count):
                    last_time = reader.float()
                    reader.string()
            elif timeline_type == 1:  # color
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    reader.int32()
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
            elif timeline_type == 2:  # two color
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    reader.int32()
                    reader.int32()
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
            else:
                raise SpineError(f"未知的 slot 时间轴类型：{timeline_type}")
            if frame_count and last_time > duration:
                duration = last_time

    # Bone timelines.
    for _ in range(reader.varint()):
        reader.varint()  # bone index
        for _ in range(reader.varint()):
            timeline_type = reader.byte()
            frame_count = reader.varint()
            last_time = 0.0
            if timeline_type == 0:  # rotate
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    reader.float()
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
            elif timeline_type in (1, 2, 3):  # translate / scale / shear
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    reader.float()
                    reader.float()
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
            else:
                raise SpineError(f"未知的 bone 时间轴类型：{timeline_type}")
            if frame_count and last_time > duration:
                duration = last_time

    # IK constraint timelines.
    for _ in range(reader.varint()):
        reader.varint()  # constraint index
        frame_count = reader.varint()
        last_time = 0.0
        for frame_index in range(frame_count):
            last_time = reader.float()
            reader.float()
            reader.sbyte()  # bend direction
            if frame_index < frame_count - 1:
                _read_curve(reader)
        if frame_count and last_time > duration:
            duration = last_time

    # Transform constraint timelines.
    for _ in range(reader.varint()):
        reader.varint()  # constraint index
        frame_count = reader.varint()
        last_time = 0.0
        for frame_index in range(frame_count):
            last_time = reader.float()
            reader.float()
            reader.float()
            reader.float()
            reader.float()
            if frame_index < frame_count - 1:
                _read_curve(reader)
        if frame_count and last_time > duration:
            duration = last_time

    # Path constraint timelines.
    for _ in range(reader.varint()):
        reader.varint()  # constraint index
        for _ in range(reader.varint()):
            timeline_type = reader.sbyte()
            frame_count = reader.varint()
            last_time = 0.0
            if timeline_type in (0, 1):  # position / spacing
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    reader.float()
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
            elif timeline_type == 2:  # mix
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    reader.float()
                    reader.float()
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
            else:
                raise SpineError(f"未知的 path 时间轴类型：{timeline_type}")
            if frame_count and last_time > duration:
                duration = last_time

    # Deform timelines. 只关心时间轴末帧时间，attachment 的顶点数据已经在
    # 读取 skin 时跳过，这里不需要它们的具体数值。
    for _ in range(reader.varint()):
        reader.varint()  # skin index
        for _ in range(reader.varint()):
            reader.varint()  # slot index
            for _ in range(reader.varint()):
                reader.string()  # attachment name
                frame_count = reader.varint()
                last_time = 0.0
                for frame_index in range(frame_count):
                    last_time = reader.float()
                    end = reader.varint()
                    if end:
                        reader.varint()  # start
                        reader.skip(end * 4)
                    if frame_index < frame_count - 1:
                        _read_curve(reader)
                if frame_count and last_time > duration:
                    duration = last_time

    # Draw order timeline.
    draw_order_count = reader.varint()
    if draw_order_count:
        last_time = 0.0
        for _ in range(draw_order_count):
            last_time = reader.float()
            for _ in range(reader.varint()):
                reader.varint()  # slot index
                reader.varint()  # offset
        if last_time > duration:
            duration = last_time

    # Event timeline.
    event_count = reader.varint()
    if event_count:
        last_time = 0.0
        for _ in range(event_count):
            last_time = reader.float()
            reader.varint()  # event data index
            reader.varint(positive=False)  # int value
            reader.float()  # float value
            if reader.boolean():
                reader.string()
        if last_time > duration:
            duration = last_time

    return duration


def read_skeleton_data(data: bytes) -> Tuple[str, Dict[str, float]]:
    """读取完整 Spine 二进制，返回 ``(version, {动画名: 时长秒})``。"""
    reader = _Reader(bytes(data))
    _hash = reader.string()
    version = reader.string() or ""
    if version and not version.startswith(SUPPORTED_SPINE_MAJOR):
        raise SpineError(
            f"不支持的 Spine 版本 {version!r}，当前解析器只支持 3.6.x"
        )
    reader.float()  # width
    reader.float()  # height
    nonessential = reader.boolean()
    if nonessential:
        reader.float()  # fps
        reader.string()  # images path

    # Bones.
    for index in range(reader.varint()):
        reader.string()  # name
        if index > 0:
            reader.varint()  # parent
        for _ in range(8):  # rotation, x, y, scaleX, scaleY, shearX, shearY, length
            reader.float()
        reader.varint()  # transform mode
        if nonessential:
            reader.int32()  # bone color

    # Slots.
    for _ in range(reader.varint()):
        reader.string()  # slot name
        reader.varint()  # bone index
        reader.int32()  # color
        reader.int32()  # dark color
        reader.string()  # attachment name
        reader.varint()  # blend mode

    # IK constraints.
    for _ in range(reader.varint()):
        reader.string()
        reader.varint()  # order
        for _ in range(reader.varint()):
            reader.varint()  # bone index
        reader.varint()  # target
        reader.float()  # mix
        reader.sbyte()  # bend direction

    # Transform constraints.
    for _ in range(reader.varint()):
        reader.string()
        reader.varint()  # order
        for _ in range(reader.varint()):
            reader.varint()  # bone index
        reader.varint()  # target
        reader.boolean()  # local
        reader.boolean()  # relative
        for _ in range(6):  # offsets: rotation, x, y, scaleX, scaleY, shearY
            reader.float()
        for _ in range(4):  # rotateMix, translateMix, scaleMix, shearMix
            reader.float()

    # Path constraints.
    for _ in range(reader.varint()):
        reader.string()
        reader.varint()  # order
        for _ in range(reader.varint()):
            reader.varint()  # bone index
        reader.varint()  # target slot
        reader.varint()  # position mode
        reader.varint()  # spacing mode
        reader.varint()  # rotate mode
        for _ in range(5):  # offsetRotation, position, spacing, rotateMix, translateMix
            reader.float()

    # Default skin and named skins.
    _read_skin(reader, nonessential)
    for _ in range(reader.varint()):
        reader.string()  # skin name
        _read_skin(reader, nonessential)

    # Events.
    for _ in range(reader.varint()):
        reader.string()
        reader.varint(positive=False)
        reader.float()
        reader.string()

    animations: Dict[str, float] = {}
    for _ in range(reader.varint()):
        name = reader.string() or ""
        animations[name] = _read_animation(reader)

    if reader.pos != len(reader.data):
        raise SpineError(
            f"Spine 数据解析后仍有 {len(reader.data) - reader.pos} 字节未消费"
        )
    return version, animations


def read_cysp_animations(
    chara_base: bytes,
    common_battle: bytes,
    battle: bytes,
) -> Tuple[str, Dict[str, float]]:
    """合并并解析三段 cysp，返回 ``(version, {动画名: 时长秒})``。"""
    return read_skeleton_data(
        merge_cysp_parts(chara_base, common_battle, battle)
    )


def extract_cysp_from_bundle(bundle: bytes) -> bytes:
    """从 ``.cysp.unity3d`` UnityFS 包里取出 cysp 的 TextAsset 字节。"""
    try:
        import UnityPy
        from UnityPy.enums import ClassIDType
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的提示
        raise SpineError("解析 Unity 资源需要安装 UnityPy") from exc
    from .assets import DEFAULT_UNITY_VERSION

    UnityPy.config.FALLBACK_UNITY_VERSION = DEFAULT_UNITY_VERSION
    try:
        environment = UnityPy.load(bytes(bundle))
        for obj in environment.objects:
            if obj.type != ClassIDType.TextAsset:
                continue
            asset = obj.read()
            script = getattr(asset, "m_Script", None)
            if script is None:
                script = getattr(asset, "script", None)
            if isinstance(script, str):
                return script.encode("utf-8", "surrogateescape")
            if script is not None:
                return bytes(script)
        raise SpineError("UnityFS 资源中没有 TextAsset")
    except SpineError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SpineError(f"从 UnityFS 资源包提取 cysp 失败：{exc}") from exc


def read_cysp_bundle_animations(bundle: bytes) -> Tuple[str, Dict[str, float]]:
    """直接从 ``.cysp.unity3d`` 包读取动画表。"""
    return read_skeleton_data(extract_cysp_from_bundle(bundle))


def read_cysp_bundles_animations(
    chara_base_bundle: bytes,
    common_battle_bundle: bytes,
    battle_bundle: bytes,
) -> Tuple[str, Dict[str, float]]:
    """直接从三个 ``.cysp.unity3d`` 包读取合并后的完整动画表。"""
    return read_cysp_animations(
        extract_cysp_from_bundle(chara_base_bundle),
        extract_cysp_from_bundle(common_battle_bundle),
        extract_cysp_from_bundle(battle_bundle),
    )

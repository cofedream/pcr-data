"""角色头像识别模板的构建与缓存。

对应 autopcr 的 ``util/unit_recognizer.py`` 中 ``update_dic()`` 的数据准备
部分：为每个可解锁角色下载 1/3/6 星头像，提取 ROI 灰度模板、dHash 与
HSV 二维直方图特征，保存到 ``unit_recognizer.pkl``，供后续识别逻辑直接使用。

这里只做特征提取（不包含图片检测/模板匹配），特征形状与语义与 autopcr
保持一致：ROI 灰度模板 ``(71, 89)``、dHash ``(256,)``、直方图 ``(30, 32)``。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import numpy as np
from PIL import Image
from loguru import logger

from .settings import DataSettings

UnitIconGetter = Callable[[int, int], Awaitable[Optional[Any]]]


@dataclass
class UnitCell:
    hist: np.ndarray
    template: np.ndarray
    arr_hash: np.ndarray
    md5: str


class _TemplateUnpickler(pickle.Unpickler):
    """兼容读取 autopcr 旧缓存里的 ``autopcr.util.unit_recognizer.UnitCell``。

    两个类字段完全一致，映射到本地 ``UnitCell`` 后可直接复用，不需要
    import autopcr 或重新生成模板。
    """

    def find_class(self, module: str, name: str):
        if name == "UnitCell" and (
            module == "pcr_data.recognizer"
            or module.endswith(".unit_recognizer")
            or module.endswith(".recognizer")
        ):
            return UnitCell
        return super().find_class(module, name)


class UnitRecognizer:
    """角色图标模板仓库；负责按数据库角色列表增量补齐模板。"""

    _ROI_Y = (25, 96)
    _ROI_X = (8, 97)
    _HIST_BINS = (30, 32)
    _HIST_RANGE = ((0.0, 180.0), (0.0, 256.0))

    def __init__(self, path: str | os.PathLike[str] | None = None, *, settings: Optional[DataSettings] = None):
        if path is None:
            if settings is None:
                settings = DataSettings.load()
            path = settings.recognizer_path
        self.data_path = Path(path)
        self._templates: Dict[int, UnitCell] = {}
        self._loaded = False
        self._lock = asyncio.Lock()

    @property
    def templates(self) -> Dict[int, UnitCell]:
        if not self._loaded:
            self._templates = self._load_from_disk()
            self._loaded = True
        return self._templates

    # ------------------------------------------------------------ 特征

    @staticmethod
    def compute_hash(image: Any, hash_size: int = 16) -> np.ndarray:
        """计算图片的 dHash（差异哈希），返回 ``(hash_size*hash_size,)`` uint8。"""
        gray = np.asarray(
            image.resize(
                (hash_size + 1, hash_size),
                Image.Resampling.BILINEAR,
            ).convert("L"),
            dtype=np.uint8,
        )
        return (gray[:, :-1] > gray[:, 1:]).astype(np.uint8).reshape(-1)

    @classmethod
    def _extract_roi(cls, img_arr: np.ndarray) -> np.ndarray:
        y1, y2 = cls._ROI_Y
        x1, x2 = cls._ROI_X
        return img_arr[y1:y2, x1:x2]

    @classmethod
    def _rgb_to_gray(cls, roi_rgb: np.ndarray) -> np.ndarray:
        rgb = roi_rgb[..., :3].astype(np.float32)
        gray = rgb[..., 0] * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114
        return np.clip(gray, 0, 255).astype(np.uint8)

    @classmethod
    def _calc_hs_hist(cls, roi_rgb: np.ndarray) -> np.ndarray:
        """近似 cv2.calcHist(HSV, [0,1]) 的二维直方图并做 0~1 归一化。"""
        rgb = roi_rgb[..., :3].astype(np.float32) / 255.0
        r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        max_c = np.maximum(np.maximum(r, g), b)
        min_c = np.minimum(np.minimum(r, g), b)
        diff = max_c - min_c

        hue = np.zeros_like(max_c)
        mask = diff > 1e-6
        nonzero = mask & (max_c == r)
        hue[nonzero] = ((g[nonzero] - b[nonzero]) / diff[nonzero]) % 6.0
        nonzero = mask & (max_c == g) & ~(max_c == r)
        hue[nonzero] = ((b[nonzero] - r[nonzero]) / diff[nonzero]) + 2.0
        nonzero = mask & (max_c == b) & ~(max_c == r) & ~(max_c == g)
        hue[nonzero] = ((r[nonzero] - g[nonzero]) / diff[nonzero]) + 4.0
        hue = hue * 30.0  # OpenCV 的 Hue 范围是 0~180，对应 0~360 度除以 2
        hue = np.where(hue >= 180.0, hue - 180.0, hue)

        sat = np.zeros_like(max_c)
        safe_max = np.where(max_c > 1e-6, max_c, 1.0)
        sat = np.where(max_c > 1e-6, diff / safe_max * 255.0, 0.0)

        hist, _, _ = np.histogram2d(
            hue.reshape(-1),
            sat.reshape(-1),
            bins=list(cls._HIST_BINS),
            range=[list(cls._HIST_RANGE[0]), list(cls._HIST_RANGE[1])],
        )
        hist = hist.astype(np.float32)
        if hist.size:
            low, high = float(hist.min()), float(hist.max())
            if high > low:
                hist = (hist - low) / (high - low)
        return hist.astype(np.float32)

    @classmethod
    def process_image(cls, image: Any) -> UnitCell:
        """从完整角色图标中提取 ``UnitCell`` 特征。"""
        full_rgb = image.convert("RGB")
        roi = cls._extract_roi(np.asarray(full_rgb))
        return UnitCell(
            hist=cls._calc_hs_hist(roi),
            template=cls._rgb_to_gray(roi),
            arr_hash=cls.compute_hash(
                image.convert("RGB").crop(
                    (cls._ROI_X[0], cls._ROI_Y[0], cls._ROI_X[1], cls._ROI_Y[1])
                )
            ),
            md5=hashlib.md5(np.asarray(image).tobytes()).hexdigest(),
        )

    # ------------------------------------------------------------ 读写

    def _load_from_disk(self) -> Dict[int, UnitCell]:
        if not self.data_path.exists():
            return {}
        try:
            with open(self.data_path, "rb") as fp:
                data = _TemplateUnpickler(fp).load()
            if not isinstance(data, dict):
                logger.warning(f"识别模板缓存格式不正确，已忽略：{self.data_path}")
                return {}
            return data
        except Exception as exc:  # noqa: BLE001 - 缓存损坏时重建即可
            logger.warning(f"读取识别模板缓存失败 {self.data_path}: {exc}")
            return {}

    def save(self) -> None:
        self.data_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.data_path.with_name(
            f"{self.data_path.name}.{os.getpid()}.tmp"
        )
        try:
            with open(tmp_path, "wb") as fp:
                pickle.dump(self._templates, fp)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_path, self.data_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    async def update(
        self,
        unit_ids: List[int],
        icon_getter: UnitIconGetter,
        *,
        force: bool = False,
    ) -> int:
        """按 ``unlock_unit_condition`` 的角色列表补齐模板，返回模板总数。

        ``icon_getter(unit_id, star)`` 应与 ``ImageManager.get_unit_icon`` 一致：
        传入角色编号（完整 ID 整除 100 后）与星级，返回 PIL Image 或 None。
        """
        async with self._lock:
            templates = self.templates
            updated = False
            for raw_unit_id in unit_ids:
                unit_id = int(raw_unit_id) // 100
                for star in (1, 3, 6):
                    uid_id = unit_id * 100 + star * 10 + 1
                    if not force and uid_id in templates:
                        continue
                    image = await icon_getter(unit_id, star)
                    if image is None:
                        continue
                    md5_new = hashlib.md5(np.asarray(image).tobytes()).hexdigest()
                    if (
                        uid_id not in templates
                        or force
                        or templates[uid_id].md5 != md5_new
                    ):
                        templates[uid_id] = self.process_image(image)
                        updated = True
            self._templates = templates
            if updated:
                self.save()
            return len(templates)

"""从 autopcr 缓存目录迁移/合并数据到 pcr-data 数据目录。

两者缓存布局兼容（``db/``、``manifest/``、``image/``、``unit_recognizer.pkl``），
但 ``unit_recognizer.pkl`` 里 pickled 的类路径是
``autopcr.util.unit_recognizer.UnitCell``，pcr-data 需要先映射成
``pcr_data.recognizer.UnitCell`` 才能复用。本模块只复制目标缺失的文件，
不会删除或覆盖目标已有数据，也不会修改源目录。
"""

from __future__ import annotations

import pickle
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Union

from loguru import logger

from .assets import load_compact_cache
from .database import parse_database_version
from .errors import DataError, DatabaseError
from .recognizer import UnitCell, UnitRecognizer
from .regions import REGION_CN
from .settings import DataSettings


@dataclass
class MigrationSummary:
    source: str = ""
    target: str = ""
    db_copied: List[int] = field(default_factory=list)
    db_skipped: List[int] = field(default_factory=list)
    manifest_copied: List[int] = field(default_factory=list)
    manifest_skipped: List[int] = field(default_factory=list)
    image_copied: int = 0
    image_skipped: int = 0
    recognizer_found: bool = False
    recognizer_source_templates: int = 0
    recognizer_added: int = 0
    recognizer_total: int = 0

    def text(self) -> str:
        lines = [
            f"源目录：{self.source}",
            f"目标目录：{self.target}",
            f"数据库：复制 {self.db_copied or '无'}，跳过已存在 {self.db_skipped or '无'}",
            f"资源清单：复制 {self.manifest_copied or '无'}，跳过已存在 {self.manifest_skipped or '无'}",
            f"图片缓存：复制 {self.image_copied} 张，跳过已存在 {self.image_skipped} 张",
        ]
        if not self.recognizer_found:
            lines.append("识别模板：源目录没有 unit_recognizer.pkl，跳过")
        else:
            lines.append(
                f"识别模板：源 {self.recognizer_source_templates} 个，"
                f"合并新增 {self.recognizer_added} 个，当前共 {self.recognizer_total} 个"
            )
        return "\n".join(lines)


class _AutopcrUnpickler(pickle.Unpickler):
    """把 autopcr 的 UnitCell 类映射到 pcr_data 的 UnitCell。"""

    def find_class(self, module: str, name: str):
        if name == "UnitCell" and module.endswith("unit_recognizer"):
            return UnitCell
        return super().find_class(module, name)


def load_autopcr_templates(path: Union[str, Path]) -> Dict[int, UnitCell]:
    with open(path, "rb") as fp:
        data = _AutopcrUnpickler(fp).load()
    if not isinstance(data, dict):
        raise DataError(f"识别模板缓存格式不正确：{path}")
    return {int(key): value for key, value in data.items()}


def _resolve_source(source_dir: Union[str, Path]) -> Path:
    source = Path(source_dir).expanduser()
    if not source.is_dir():
        raise DataError(f"autopcr 缓存目录不存在：{source}")
    # 也允许直接传 autopcr 仓库根目录
    if not (source / "db").is_dir() and (source / "cache").is_dir():
        source = source / "cache"
    return source


def _check_sqlite(path: Path) -> None:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = connection.execute("PRAGMA quick_check").fetchone()
    except sqlite3.Error as exc:
        raise DatabaseError(f"数据库校验失败 {path}：{exc}") from exc
    finally:
        connection.close()
    if not result or result[0] != "ok":
        raise DatabaseError(f"数据库完整性校验失败 {path}：{result}")


def migrate_autopcr_cache(
    settings: DataSettings, source_dir: Union[str, Path]
) -> MigrationSummary:
    """把国服 autopcr 缓存合并到 ``settings.data_dir``。

    仅复制目标缺少的数据库、清单和图片；识别模板会转换类路径后按 key 合并，
    目标已有的模板优先保留。

    台服 autopcr 分支的缓存布局（``cache/db/tw/...``）与国服不同，本函数
    暂不支持，传入台服设置会抛 :class:`DataError`。
    """
    if settings.region != REGION_CN:
        raise DataError(
            "自动迁移目前仅支持国服 autopcr 缓存布局；"
            "台服请直接使用 download 让 pcr-data 自行下载。"
        )
    source = _resolve_source(source_dir)
    summary = MigrationSummary(source=str(source), target=str(settings.region_dir))
    for directory in (
        settings.db_dir,
        settings.manifest_dir,
        settings.image_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    # 1. 数据库
    source_db_dir = source / "db"
    if source_db_dir.is_dir():
        for source_path in sorted(source_db_dir.glob("*.db")):
            version = parse_database_version(source_path)
            if version is None:
                continue
            target_path = settings.db_dir / source_path.name
            if target_path.exists():
                summary.db_skipped.append(version)
                continue
            _check_sqlite(source_path)
            shutil.copy2(source_path, target_path)
            summary.db_copied.append(version)

    # 2. 资源清单
    source_manifest_dir = source / "manifest"
    if source_manifest_dir.is_dir():
        for source_path in sorted(source_manifest_dir.iterdir()):
            if not source_path.is_file():
                continue
            if source_path.suffix not in (".msgpack", ".json"):
                continue
            stem = source_path.name.split(".", 1)[0]
            if not stem.isdigit():
                continue
            version = int(stem)
            target_path = settings.manifest_dir / source_path.name
            if target_path.exists():
                summary.manifest_skipped.append(version)
                continue
            if source_path.name.endswith(".compact.msgpack"):
                try:
                    load_compact_cache(source_path, version)
                except Exception as exc:  # noqa: BLE001
                    raise DataError(f"资源清单校验失败 {source_path}：{exc}") from exc
            shutil.copy2(source_path, target_path)
            summary.manifest_copied.append(version)

    # 3. 图片缓存
    source_image_dir = source / "image"
    if source_image_dir.is_dir():
        for source_path in sorted(source_image_dir.iterdir()):
            if not source_path.is_file():
                continue
            target_path = settings.image_dir / source_path.name
            if target_path.exists():
                summary.image_skipped += 1
                continue
            shutil.copy2(source_path, target_path)
            summary.image_copied += 1

    # 4. 识别模板（转换 autopcr 类路径后合并）
    source_recognizer = source / "unit_recognizer.pkl"
    if source_recognizer.is_file():
        summary.recognizer_found = True
        try:
            source_templates = load_autopcr_templates(source_recognizer)
        except DataError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DataError(f"读取 autopcr 识别模板失败 {source_recognizer}：{exc}") from exc
        summary.recognizer_source_templates = len(source_templates)

        recognizer = UnitRecognizer(settings.recognizer_path)
        target_templates = dict(recognizer.templates)
        added = 0
        for key, cell in source_templates.items():
            if key not in target_templates:
                target_templates[key] = cell
                added += 1
        if added:
            recognizer._templates = target_templates
            recognizer._loaded = True
            recognizer.save()
        summary.recognizer_added = added
        summary.recognizer_total = len(target_templates)

    logger.info(
        f"migrated autopcr cache {source} -> {settings.region_dir}: "
        f"db={summary.db_copied}, manifests={summary.manifest_copied}, "
        f"images={summary.image_copied}, recognizer+{summary.recognizer_added}"
    )
    return summary

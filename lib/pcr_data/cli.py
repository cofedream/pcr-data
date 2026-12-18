"""命令行入口：``python -m pcr_data [命令]``。

常用：
- ``python -m pcr_data download``：等价于 autopcr 的 ``_download_data.py``；
- ``python -m pcr_data status``：查看本地缓存状态；
- ``python -m pcr_data db --update``：更新游戏数据库；
- ``python -m pcr_data unit-icon 100101 --star 3``：获取单张角色图标。
"""

from __future__ import annotations

import argparse
import asyncio
from typing import List, Optional

from . import __version__
from .service import DataService
from .settings import DataSettings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pcr-data",
        description="公主连结游戏数据与资源获取工具",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="数据目录（默认 PCR_DATA_DIR 或 ~/.pcr_data）",
    )
    sub = parser.add_subparsers(dest="command")

    download = sub.add_parser("download", help="下载数据库、图标并生成识别模板")
    download.add_argument("--force-db", action="store_true", help="强制检查线上数据库更新")

    sub.add_parser("status", help="查看本地缓存状态")

    migrate = sub.add_parser("migrate", help="从 autopcr 缓存目录迁移/合并数据")
    migrate.add_argument("source", help="autopcr 缓存目录（或 autopcr 仓库根目录）")

    database = sub.add_parser("db", help="准备或更新游戏数据库")
    database.add_argument("--version", type=int, default=None, help="指定数据库版本")
    database.add_argument("--update", action="store_true", help="强制检查线上最新版本")

    manifest = sub.add_parser("manifest", help="加载并缓存资源清单")
    manifest.add_argument("--version", type=int, default=None, help="指定清单版本")

    unit = sub.add_parser("unit-icon", help="获取角色图标并打印缓存路径")
    unit.add_argument("unit_id", type=int)
    unit.add_argument("--star", type=int, default=3, choices=(1, 3, 6))

    equipment = sub.add_parser("equipment-icon", help="获取普通装备图标并打印缓存路径")
    equipment.add_argument("equip_id", type=int)

    ex_equip = sub.add_parser("ex-equip-icon", help="获取 Ex 装备图标并打印缓存路径")
    ex_equip.add_argument("equip_id", type=int)

    ex_info = sub.add_parser("ex-equip-info", help="查看 Ex 装备信息")
    ex_info.add_argument("equip_ids", type=int, nargs="+")

    ex_list = sub.add_parser("ex-equip-list", help="列出 Ex 装备信息")
    ex_list.add_argument("--rarity", type=int, default=None, help="按稀有度过滤，彩装为 5")
    ex_list.add_argument("--category", type=int, default=None, help="按类别编号过滤")

    recognizer = sub.add_parser("recognizer", help="生成角色识别模板")
    recognizer.add_argument("--force", action="store_true", help="忽略已有模板重新生成")

    return parser


def _print_ex_equipment(info) -> None:
    category = info.category_name or str(info.category)
    if info.category_base:
        category += f"/{info.category_base}"
    print(f"{info.ex_equipment_id}  {info.name}  ★{info.rarity}  [{category}]")
    if info.description:
        print("  " + info.description.replace("\\n", "\n  "))
    if info.default_stats or info.max_stats:
        print(f"  基础属性：{info.default_stats}")
        print(f"  满强化属性：{info.max_stats}")


def _progress(stage: str, current: int, total: int) -> None:
    if stage == "unit" and (current % 20 == 0 or current == total):
        print(f"[角色图标] {current}/{total}")
    elif stage == "ex_equip" and (current % 50 == 0 or current == total):
        print(f"[Ex装备图标] {current}/{total}")


async def _run(args: argparse.Namespace) -> int:
    settings = DataSettings.load(args.data_dir)
    service = DataService(settings)
    try:
        await service.init()
        command = args.command or "download"
        if command == "status":
            print(service.status_text())
            return 0
        if command == "migrate":
            summary = await service.migrate_from_autopcr(args.source)
            print(summary.text())
            return 0
        if command == "download":
            summary = await service.download_all(progress=_progress)
            print(summary.text())
            return 0
        if command == "db":
            if args.version is not None:
                path = await service.ensure_database(args.version)
            else:
                path = await service.ensure_database(force_update=args.update)
            print(f"数据库已就绪：{path}")
            return 0
        if command == "manifest":
            version = await service.ensure_manifest(args.version)
            print(f"资源清单已就绪：{version}")
            return 0
        if command == "unit-icon":
            image = await service.get_unit_icon(args.unit_id, args.star)
            if image is None:
                print("角色图标获取失败")
                return 1
            print(f"角色图标已缓存：{service.images.unit_icon_path(args.unit_id, args.star)}")
            return 0
        if command == "equipment-icon":
            image = await service.get_equipment_icon(args.equip_id)
            if image is None:
                print("装备图标获取失败")
                return 1
            print(f"装备图标已缓存：{service.images.equipment_icon_path(args.equip_id)}")
            return 0
        if command == "ex-equip-icon":
            image = await service.get_ex_equip_icon(args.equip_id)
            if image is None:
                print("Ex 装备图标获取失败")
                return 1
            print(f"Ex 装备图标已缓存：{service.images.ex_equip_icon_path(args.equip_id)}")
            return 0
        if command == "ex-equip-info":
            missing = 0
            for equip_id in args.equip_ids:
                info = await service.get_ex_equipment_info(equip_id)
                if info is None:
                    print(f"{equip_id}：不存在")
                    missing += 1
                else:
                    _print_ex_equipment(info)
            return 1 if missing else 0
        if command == "ex-equip-list":
            items = await service.list_ex_equipment(
                rarity=args.rarity, category=args.category
            )
            for info in items:
                _print_ex_equipment(info)
            print(f"共 {len(items)} 件 Ex 装备")
            return 0
        if command == "recognizer":
            count = await service.update_unit_recognizer(force=args.force)
            print(f"识别模板已生成：{count} 个 -> {settings.recognizer_path}")
            return 0
        return 1
    finally:
        await service.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())

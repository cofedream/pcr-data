"""资源管理 Hoshino 插件壳：只负责指令、消息和启动钩子。

核心逻辑都在安装好的 ``pcr_data`` 包里；这个文件不直接碰网络、数据库和
图片缓存，也不在 import 阶段初始化单例或修改 ``PCR_DATA_DIR``。所有插件
通过 ``pcr_data.get_ready_service()`` 拿到同一份数据目录和资源客户端。
"""

from __future__ import annotations

import traceback

from hoshino import Service
from hoshino.typing import CommandSession, CQEvent, HoshinoBot
from nonebot import logger, on_command, on_startup

from pcr_data import get_ready_service

sv_help = """
【更新pcr资源】下载/更新游戏数据库、角色图标、Ex装备图标和识别模板
【查看pcr资源】查看本地数据目录与缓存状态
"""

sv = Service("pcr资源", help_=sv_help, visible=True, bundle="pcr数据")


@on_startup
async def init_data_dir() -> None:
    await get_ready_service()


@sv.on_fullmatch("更新pcr资源")
async def update_resources(bot: HoshinoBot, ev: CQEvent):
    service = await get_ready_service()
    await bot.send(ev, "开始更新pcr资源，请稍候……")
    try:
        summary = await service.download_all()
        await bot.send(ev, summary.text())
    except Exception as exc:  # noqa: BLE001
        logger.error(traceback.format_exc())
        await bot.send(ev, f"更新pcr资源失败：{exc}")


@sv.on_fullmatch("查看pcr资源")
async def view_resources(bot: HoshinoBot, ev: CQEvent):
    service = await get_ready_service()
    await bot.send(ev, service.status_text())


@on_command("更新pcr资源")
async def update_resources_private(session: CommandSession):
    if session.ctx.detail_type != "private":
        return
    service = await get_ready_service()
    await session.send("开始更新pcr资源，请稍候……")
    try:
        summary = await service.download_all()
        await session.send(summary.text())
    except Exception as exc:  # noqa: BLE001
        logger.error(traceback.format_exc())
        await session.send(f"更新pcr资源失败：{exc}")


@on_command("查看pcr资源")
async def view_resources_private(session: CommandSession):
    if session.ctx.detail_type != "private":
        return
    service = await get_ready_service()
    await session.send(service.status_text())

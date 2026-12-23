"""SQLite 查询共享辅助函数。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .errors import DatabaseError


def open_database(db_path: str | Path) -> sqlite3.Connection:
    """打开本地数据库并按列名访问；文件不存在时抛 DatabaseError。"""
    path = Path(db_path)
    if not path.is_file():
        raise DatabaseError(f"数据库不存在：{path}")
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    return connection


def query_error(action: str, exc: sqlite3.Error) -> DatabaseError:
    """把 sqlite3 错误包装成带 rainbow 还原提示的 DatabaseError。"""
    return DatabaseError(
        f"{action}：{exc}；"
        "如果这是官方数据库，请确认已经用 rainbow.json 还原表名"
    )

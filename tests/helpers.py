"""测试夹具：给最小数据库补齐 verify_database 需要的表结构并扩容。"""

import sqlite3
from pathlib import Path

from pcr_data.database import REQUIRED_DATABASE_SCHEMA

TEXT_COLUMNS = {"unit_name", "name", "start_time", "end_time"}


def _column_type(column: str) -> str:
    return "TEXT" if column in TEXT_COLUMNS else "INTEGER"


def prepare_master_database(path: Path, pad_size: int = 1_200_000) -> Path:
    """补齐数据库表/列，并写入填充行使文件超过 verify 的最小大小。"""
    conn = sqlite3.connect(str(path))
    try:
        for table, columns in REQUIRED_DATABASE_SCHEMA.items():
            existing = {
                row[1]
                for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            }
            if not existing:
                definitions = ", ".join(
                    f'"{column}" {_column_type(column)}' for column in columns
                )
                conn.execute(f'CREATE TABLE "{table}" ({definitions})')
                continue
            for column in columns:
                if column not in existing:
                    conn.execute(
                        f'ALTER TABLE "{table}" ADD COLUMN '
                        f'"{column}" {_column_type(column)}'
                    )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS _test_padding (data BLOB)"
        )
        if pad_size:
            count = conn.execute(
                "SELECT COUNT(*) FROM _test_padding"
            ).fetchone()[0]
            if count == 0:
                conn.execute(
                    "INSERT INTO _test_padding(data) VALUES (zeroblob(?))",
                    (int(pad_size),),
                )
        conn.commit()
    finally:
        conn.close()
    return path

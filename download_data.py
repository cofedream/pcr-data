"""兼容 autopcr/_download_data.py 的快速入口：``python download_data.py``。

功能已迁移到 ``pcr_data.DataService.download_all()``；需要更细粒度的操作
请使用 ``python -m pcr_data --help``。
"""

import sys
from pathlib import Path

_LIB = Path(__file__).resolve().parent / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from pcr_data.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["download", *sys.argv[1:]]))

"""兼容 autopcr/_download_data.py 的快速入口：``python download_data.py``。

功能已迁移到 ``pcr_data.DataService.download_all()``；需要更细粒度的操作
请使用 ``python -m pcr_data --help``。运行前需要先安装本包（按版本安装
或用 ``pip install -e .`` 做本地开发）。
"""

import sys

try:
    from pcr_data.cli import main
except ModuleNotFoundError as exc:  # pragma: no cover - 仅部署提示
    raise SystemExit(
        "未安装 pcr-data：请在仓库根目录执行 pip install -e .，"
        "或按版本安装（见 README 的“安装”一节）。"
    ) from exc

if __name__ == "__main__":
    raise SystemExit(main(["download", *sys.argv[1:]]))

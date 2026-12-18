"""Hoshino 插件入口（壳）。

真正的库是 pip 安装的 ``pcr_data`` 发行版：本壳不再把 ``lib/`` 注入
``sys.path``，也不在 import 阶段改写 ``PCR_DATA_DIR``。这样插件壳、其他
插件和独立脚本 import 的一定是同一个按版本安装好的包。

部署时按版本安装（见 README），本地开发用 ``pip install -e .``。
"""

if __package__:
    from .service import sv
else:  # pytest 把仓库根当成普通模块导入时会走到这里
    sv = None

__all__ = ["sv"]

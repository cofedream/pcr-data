"""Hoshino 插件入口。

仓库根目录是插件壳，真正的库在 ``lib/pcr_data``。把库放在没有
``__init__.py`` 的 ``lib/`` 里，既能让 ``import pcr_data`` 成立，又不会
被 Hoshino 的插件加载器重复导入成子插件。

插件壳还负责在 import 阶段把默认数据目录写进 ``PCR_DATA_DIR``：这样其他
插件（autopcr 适配层等）通过 ``pcr_data.runtime.get_service()`` 拿到的
数据库、资源清单和图片缓存，和本插件是同一份。部署时显式设置该环境变量
可以覆盖。
"""

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_LIB = _ROOT / "lib"
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

# 必须在 import .service（进而 import pcr_data）之前设置：
# 否则库会退回 ~/.pcr_data，和其他插件各用一份缓存。
os.environ.setdefault("PCR_DATA_DIR", str(_ROOT / "data"))

if __package__:
    from .service import sv  # noqa: E402
else:  # pytest 把仓库根当成普通模块导入时会走到这里
    sv = None

__all__ = ["sv"]

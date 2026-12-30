#!/usr/bin/env python3
"""tools/decode_rainbow.py：rainbow 解码核心的薄包装（保留原独立脚本入口）。

解码逻辑只有一份，位于 ``lib/pcr_data/rainbow.py``（单文件、纯标准库）。本文件
只负责加载并原样转发，因此 ``tools/rainbow_sync.py`` 通过 importlib 加载本
文件后仍能调用 ``load_package`` 等函数，命令行行为（默认输出到仓库
``lib/pcr_data/data/rainbow*.json``、``--check-against``、退出码 0/1/2）也保持
不变。

这里直接用标准库按文件加载 ``lib/pcr_data/rainbow.py``，而不是
``import pcr_data.rainbow``：包导入会执行 ``pcr_data/__init__.py``，进而要求
loguru、Pillow 等运行依赖；维护脚本和 CI 需要本工具只依赖标准库也能运行。

用法::

    python tools/decode_rainbow.py <apk> --region cn|tw [-o OUTPUT]
        [--check-against PATH]

新用户请优先使用 ``python -m pcr_data rainbow generate <apk>``。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RAINBOW_MODULE = REPO_ROOT / "lib" / "pcr_data" / "rainbow.py"
_MODULE_NAME = "_pcr_data_rainbow_tool"


def _load_rainbow_module():
    if not RAINBOW_MODULE.is_file():
        raise ImportError(f"找不到 rainbow 解码核心：{RAINBOW_MODULE}")
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, RAINBOW_MODULE)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 rainbow 解码核心：{RAINBOW_MODULE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(_MODULE_NAME, None)
        raise
    return module


_rainbow = _load_rainbow_module()

# 原样暴露解码核心的全部公共名称：
# DEFAULT_OUTPUTS、build_mapping、load_package、generate_from_package、
# compare_mappings、load_mapping、mapping_stats、write_mapping、RainbowError...
globals().update(
    {
        name: value
        for name, value in vars(_rainbow).items()
        if not name.startswith("_")
    }
)

DATA_DIR = REPO_ROOT / "lib" / "pcr_data" / "data"


if __name__ == "__main__":
    raise SystemExit(main())

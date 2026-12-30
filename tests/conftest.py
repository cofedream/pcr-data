"""让测试直接 import lib/ 下的 pcr_data，不需要 pip install -e。"""

import sys
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[1] / "lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))


@pytest.fixture(autouse=True)
def _isolate_region_environment(monkeypatch):
    """避免开发机/CI 上的区服环境变量影响以 cn 为默认断言的测试。"""
    monkeypatch.delenv("PCR_DATA_REGION", raising=False)
    monkeypatch.delenv("PCR_DATA_RESOURCE_VERSION", raising=False)

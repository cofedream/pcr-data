"""资源层自己的异常。"""


class DataError(Exception):
    """pcr-data 的基类异常。"""


class AssetError(DataError):
    """游戏资源清单或资源包获取/解析失败。"""


class SpineError(AssetError):
    """cysp / Spine 动画资源解析失败。"""


class DatabaseError(DataError):
    """游戏数据库下载、还原或查询失败。"""

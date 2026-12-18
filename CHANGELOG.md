# Changelog

## 0.1.0

首个按版本发布的版本。

- 提供 `pcr_data` 库：游戏数据库下载与表名还原、资源清单与资源下载、角色/装备/Ex 装备图标缓存、角色识别模板、`DataService` 与进程级单例、CLI（`python -m pcr_data` / `pcr-data`）。
- 提供 Hoshino 插件壳（仓库根目录 `__init__.py` / `service.py`）与 `download_data.py` 兼容入口。
- 插件壳不再注入 `sys.path` 或改写 `PCR_DATA_DIR`，统一使用按版本安装的 `pcr-data` 发行版；数据目录由部署环境统一配置。
- 增加 `__version__`、`--version`、console script 与联网功能测试（`PCR_DATA_FUNCTIONAL=1 pytest -m functional`）。

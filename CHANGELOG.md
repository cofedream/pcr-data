# Changelog

## 0.8.0

- 新增自主 rainbow 生成：从客户端 APK/XAPK/APKS 的 IL2CPP v31 `global-metadata.dat` 纯静态提取表哈希、SQL 投影与构造函数参数，支持国服/台服别名与校验，无需 capstone 或原生反汇编；实测国服 12.6.1（982 张表/10768 字段）与台服 6.0.1（993 张表/10903 字段）与仓库现有映射一致。
- 新增包内模块 `pcr_data.rainbow`（纯标准库，可单文件直接运行）与 CLI：`python -m pcr_data [--region cn|tw] rainbow generate <apk> [-o PATH]`、`rainbow install <json>`、`rainbow check`；默认安装到当前区服用户数据目录，校验结构/必需表，备份旧文件为 `.bak` 后原子替换。`DataSettings` 记录 `rainbow_source`（explicit/env/user/bundled），`status`/`status_text` 展示当前生效 rainbow 路径与来源。
- 新增 `tools/decode_rainbow.py`（兼容旧独立入口）、`tools/rainbow_sync.py` 与 `.github/workflows/rainbow-auto.yml`：每日通过 B 站官方 gameinfo（失败回退官网 config）检测客户端 APK 版本，仅用 HTTP Range 读取约 13MB metadata 并比对 sha256，变化时生成、校验并提交到独立 `rainbow-auto` 分支（`rainbow.json`/`rainbow_tw.json`/`rainbow-state.json`），不自动合并 main/tag/release；失败保留 artifact 并创建/更新 issue；台服可通过 `workflow_dispatch` 的 `apk_url` 手动更新。
- 用户无需等待发版即可自助：可使用 `rainbow-auto` 分支的 raw 映射或独立脚本 `lib/pcr_data/rainbow.py` 生成后覆盖用户数据目录，再用 `db --update` / `db --version` 更新数据库；现有 `PCR_DATA_RAINBOW` 与区服目录优先级保持不变，不引入默认联网/后台任务。
- 补充解包/元数据、同步、CLI、设置与状态相关测试（全量 414 passed）；README/NOTICE 增加对台服分支 [jajajag/autopcr](https://github.com/jajajag/autopcr) 的显式引用与致谢。

## 0.7.1

- 修复国服维护公告接口因客户端版本过期（`APP-VER`）返回 `result_code 204 / status 3` 导致无法获取最新资源版本的问题：内置版本更新至 `12.6.1`，并在接口拒绝时自动从 `data_headers.store_url` 解析最新客户端版本、更新请求头后重试一次。
- 更新内置 `lib/pcr_data/data/rainbow.json` 为 autopcr 最新映射（982 项），支持还原国服 `202612301359` 新版数据库（982/987 张表，包含 `unlock_unit_condition` 等必需表）。
- `DownloadSummary` 新增 `unit_skipped`：`download_all()` 与识别模板更新遇到资源清单中不存在的角色图标（如未开放的 6★ 图标）时跳过并计数，不再计入失败数或产生下载告警。
- 新增 `AssetClient.has_asset()` 及维护公告版本自动纠正、缺失图标跳过的回归测试。

## 0.7.0

- 新增台服（`region="tw"`）资源下载支持：`DataSettings.load(..., region="tw", resource_version=...)`、环境变量 `PCR_DATA_REGION` / `PCR_DATA_RESOURCE_VERSION` 与 CLI 全局 `--region {cn,tw}`。
- 台服资源链路：清单根路径 `https://img-pc.so-net.tw/dl/Resources/{版本:08d}/Jpn/AssetBundles/Android/`，pool `https://img-pc.so-net.tw/dl/pool/AssetBundles/{xxhash[:2]}/{xxhash}`（不带 category）；`AssetClient` 自动按区服生成 URL、请求头与 Unity fallback 版本（台服 6.0.1 为 `6000.0.75f1`）。
- 台服资源版本沿用 8 位字符串（如 `00620001`）：内部仍以整数保存，台服统一补零；`database_path(..., region="tw")`、`verify_database(..., region="tw")`、`read_database_info(..., region="tw")` 支持 8 位版本校验，国服 12 位规则不变。
- 台服使用独立数据目录 `data_dir/tw/` 与包内 `rainbow_tw.json`（993 张表映射）；`DatabaseManager` / `DataService` 下载、还原并校验台服 masterdata，`DataSettings.resource_version` 提供资源版本兜底（默认 `00620001`）。
- `extract_database()` 改为遍历 Unity 对象并按 SQLite 文件头选择 `master` TextAsset，兼容台服 bundle 中 TextAsset 不在首位的结构。
- `DownloadSummary` 新增 `db_version_text`；`status_text` 显示区服与按区服格式化的版本；台服状态/缓存目录与国服隔离；`migrate` 明确仅支持国服 autopcr 缓存布局。
- 补充台服设置、清单/pool URL、版本校验、数据库下载还原、CLI 与 runtime 隔离测试。

## 0.6.0

- 新增角色 UB 时长 API：`UbDuration`、`UbDurationManager`、`DataService.get_unit_ub_durations(unit_id=None, *, ub_kind=None, version=None, refresh=False)` 与 `DataService.get_unit_ub_duration(unit_id, *, ub_kind="normal", variant=0, version=None, refresh=False)`，以及 CLI `ub-duration`。
- 口径为 UB 对应的 Spine `Animation.duration`（秒，附 `frames_30fps`）：常态 UB 默认取 `<unit_id>_skill0`，`ub_plus` 取 `<unit_id>_skill_evolution0`；7 个公主形态按 `PRINCESS_SKILL` 顺序求和 `p_1_skill…p_N_skill`；`111501` 的 `_skill0` 是 0 秒占位，返回 `_skill0_1`/`_skill0_2` 两个状态分支；`105701` 的 UB+ 使用 `170301` 形态动画。不含 USM 过场影片、镜头与特效墙钟时间，也不展开 `sp_union_burst`。
- 新增 `spine.py`：纯 Python 的 cysp/Spine 3.6 最小只读解析器，从 `spine_*.cysp.unity3d` 的 TextAsset 合并 `CHARA_BASE` + `COMMON_BATTLE` + `BATTLE` 并读取每个动画时长；不依赖 Node/Spine 商业运行时。
- 资源按版本号本地缓存：原始资源包写入 `asset/{版本}/a/...`，每个角色的解析结果写入 `ub/{版本}/{unit_id}.json`；命中结果缓存不再下载/解析，只拉取所查询角色缺失的资源包，`refresh=True` 可忽略结果缓存重建。
- 新增 `SpineError`；`DataSettings` 新增 `asset_dir`、`ub_dir`；`DataService.status()` 增加 `ub_versions`。

## 0.5.0

- 新增黎明界区域 BOSS 目录 API：`LabyrinthBoss`、`read_labyrinth_bosses(db_path, *, areas=None)`、`DataService.get_labyrinth_bosses(areas=None)` 与 CLI `labyrinth-bosses`。
- BOSS 目录从 `labyrinth_quest_data`（`quest_type=3`）+ `labyrinth_wave_group_data` + `labyrinth_enemy_parameter` 推导：波次中 `enemy_id == wave_group_id` 的敌人为 BOSS，`unit_id`/名称为 BOSS 单位与名称，`area`/`ordinal` 由波次编号推导（当前区域 3/5 各 5 个，每区 1..5 位）。
- 同一 BOSS 的后续轮转合并为一条；`areas` 可按区域过滤。源表缺失/为空、区域或轮转序号不可解析、同一区域轮转序列不一致时抛 `DatabaseError`。图标与消费方默认勾选不在该接口内。

## 0.4.0

- 主库数据 API 通用化：Maa-PCR 的需求作为设计参考与验证场景，接口不再定位为其专用；消费方特定的过滤/校验改为显式参数：
  - `read_unit_facts` / `get_unit_facts` 默认返回全部有效 `unit_data` 行，传 `base_form_only=True` 保留基础形态过滤；
  - `read_labyrinth_ex_quest_enemies` / `get_labyrinth_ex_quest_enemies` 默认返回全部区域，传 `regions` 过滤；
  - `read_clan_battle_boss` / `read_clan_battle_bosses` 及 `DataService` 对应方法新增 `validate_name`，可关闭名称一致性校验。
  - 前两项默认行为相比 0.3.0 有变化，依赖旧默认过滤的调用方需显式传参。

## 0.3.0

- 新增参考 Maa-PCR 需求设计的主库数据接口：数据库校验/信息（`verify_database`、`read_database_info`、`DatabaseInfo`、`DatabaseUpdateInfo`、`DataService.get_database_info` / `check_database_update`、`ensure_database(verify=True)`）、角色事实与装备槽位（`UnitFact`、`read_unit_facts`、`read_unit_equipment_slots`）、黎明界 EX 关卡敌人（`LabyrinthExQuestEnemy`、`read_labyrinth_ex_quest_enemies`）、公会战期次/周目/Boss（`clan_battle.py`）、Ex 装备补充与养成长表查询（`growth.py`）。
- `DatabaseManager.ensure` / `DataService.ensure_database` 新增 `verify` 参数：复用或落盘前校验数据库大小、文件头、`quick_check`、必需表列与 12 位版本号；`AssetClient.download` 增加 manifest md5 校验；损坏缓存保留至新文件校验通过后再原子替换。
- `AssetClient.latest_manifest_version(required=True)` / `latest_required_manifest_version()` / `DataService.check_database_update(required=True)` 支持读取维护公告的 `required_manifest_ver`。
- `ExEquipmentInfo` 新增 `sub_status_group_id` 字段（默认 `None`）。
- 新增黎明界迷宫查询 API：`read_labyrinth_difficulties` / `read_labyrinth_guilds` / `read_labyrinth_guild_units` 与数据类 `LabyrinthDifficulty` / `LabyrinthGuild` / `LabyrinthUnit`，并挂在 `DataService` 上：`get_labyrinth_difficulties()`、`get_labyrinth_guilds()`、`get_labyrinth_guild_units(guild_id, as_of=..., exclude_granted=...)`。
- `LabyrinthGuild` 新增开局遗物与入场奖励：`LabyrinthRelic`（`add_relic` / `enter_relic` / `start_relics`）、`LabyrinthEnterReward`（`enter_rewards`）、`granted_unit_ids`；`unit_count` 改为剔除开局赠送角色后的可选人数。
- 按公会查询可选角色默认剔除开局遗物赠送且不可再选择的角色（拉比林斯 → 菈比莉斯塔 106801），可传 `exclude_granted=False` 取原始成员。
- CLI 新增 `labyrinth-difficulties`、`labyrinth-guilds`、`labyrinth-guild-units <guild_id> [--as-of ...] [--include-granted]`。

## 0.2.0

- 新增 `migrate` 命令 / `migrate_autopcr_cache()` / `service.migrate_from_autopcr()`：复用 autopcr 的 `db/`、`manifest/`、`image/` 与 `unit_recognizer.pkl` 缓存，自动转换识别模板类路径并合并，目标已有文件不覆盖。
- `UnitRecognizer` 直接读取 autopcr 旧缓存的 `autopcr.util.unit_recognizer.UnitCell` 类路径，autopcr 适配层无需先 migrate 也能复用已有识别模板。
- `ensure_database()` / `DatabaseManager.ensure()` 新增 `load_manifest=False` 选项：只准备数据库、延迟到首次获取图片时再加载资源清单，离线也能先启动。
- 补充 Ex 装备/彩装信息 API（`ExEquipmentInfo`、`get_ex_equipment_info`、`list_ex_equipment`）与普通装备图标 API（`get_equipment_icon`、`read_equipment_ids`）。

## 0.1.0

首个按版本发布的版本。

- 提供 `pcr_data` 库：游戏数据库下载与表名还原、资源清单与资源下载、角色/装备/Ex 装备图标缓存、角色识别模板、`DataService` 与进程级单例、CLI（`python -m pcr_data` / `pcr-data`）。
- 提供 Hoshino 插件壳（仓库根目录 `__init__.py` / `service.py`）与 `download_data.py` 兼容入口。
- 插件壳不再注入 `sys.path` 或改写 `PCR_DATA_DIR`，统一使用按版本安装的 `pcr-data` 发行版；数据目录由部署环境统一配置。
- 增加 `__version__`、`--version`、console script 与联网功能测试（`PCR_DATA_FUNCTIONAL=1 pytest -m functional`）。

# pcr-data

公主连结游戏数据与资源核心。把 [autopcr](https://github.com/cc004/autopcr) 的 `_download_data.py` 及其数据/图片/清单获取能力抽取出来，做成与 [pcr-account](https://github.com/cofedream/pcr-account) 同风格的基础包：

台服的资源链路与 rainbow 方案参考了社区台服分支 [jajajag/autopcr](https://github.com/jajajag/autopcr)（其 `data/rainbow_tw.json`、`data/decode_rainbow_tw.py` 等），详见[参考与致谢](#参考与致谢)。

- 获取/更新官方游戏数据库，并用 rainbow 表还原可读表名（支持国服 `cn` 与台服 `tw`）；
- 可从客户端 APK 的 IL2CPP metadata 自主生成国服/台服 rainbow 映射，并支持每日自动检测与用户自助更新（不再必须等待上游维护者）；
- 获取 AssetBundle 资源清单并按需下载任意游戏资源；
- 从官方战斗动画资源解析角色 UB（Union Burst）Spine 动画时长，资源与解析结果按版本号缓存；
- 缓存角色头像、Ex 装备图标及通用图片；
- 生成角色头像识别模板 `unit_recognizer.pkl`；
- 提供 `DataService` API、进程级单例、命令行入口和 Hoshino 插件壳。

仓库里有一个可独立发布、独立安装的顶层包，外面套一个很薄的 Hoshino 插件壳：

```text
pcr-data/
├── __init__.py          # Hoshino 插件入口（壳）：只 import 已安装的 pcr_data
├── service.py           # Service("pcr资源") + 更新/查看资源指令
├── download_data.py     # 兼容 autopcr/_download_data.py 的快速入口
├── lib/
│   └── pcr_data/        # 数据与资源核心（不 import bot 框架，pip 包本体）
│       ├── settings.py  # 数据目录与环境变量
│       ├── regions.py   # 区服配置（国服/台服资源入口、版本格式）
│       ├── rainbow.py   # 从 APK metadata 自主生成/校验/安装 rainbow（纯标准库）
│       ├── assets.py    # 清单解析、资源下载、Unity 资源解析
│       ├── spine.py     # cysp / Spine 3.6 二进制动画时长解析
│       ├── ub_duration.py # 角色 UB 时长映射与版本化资源缓存
│       ├── database.py  # 数据库下载/校验/版本选择/表名还原/ID 查询
│       ├── units.py     # 角色事实与装备槽位查询
│       ├── clan_battle.py # 公会战期次/周目/Boss 查询
│       ├── growth.py    # Ex 装备强化与角色养成长表查询
│       ├── labyrinth.py # 黎明界迷宫难度/公会/可选角色/EX 关卡敌人
│       ├── images.py    # 角色图标、Ex 装备图标、通用图片缓存
│       ├── recognizer.py# 角色识别模板构建
│       ├── service.py   # DataService：统一资源获取入口
│       ├── runtime.py   # 进程级 DataService 单例
│       ├── cli.py       # python -m pcr_data / pcr-data 命令
│       └── data/
│           ├── rainbow.json      # 国服表名/列名还原映射
│           └── rainbow_tw.json   # 台服表名/列名还原映射
├── tools/
│   ├── decode_rainbow.py  # 从 APK 独立生成 rainbow 的薄包装（兼容旧入口）
│   └── rainbow_sync.py    # 每日自动检测/只取 metadata/生成 rainbow 的同步脚本
├── .github/workflows/
│   └── rainbow-auto.yml   # 每日定时检测并更新独立的 rainbow-auto 分支
├── tests/               # pytest / unittest（含联网功能测试）
├── pyproject.toml       # 打包 pcr-data 发行版（版本号唯一来源）
└── requirements.txt
```

> 为什么库放在 `lib/`：Hoshino 的插件加载器会把插件目录下每个带 `__init__.py` 的子包当成子插件导入。放在没有 `__init__.py` 的 `lib/` 里，既能 `import pcr_data`，又不会被重复导入成 `hoshino.modules.pcr_data.pcr_data`。
>
> 插件壳不再把 `lib/` 注入 `sys.path`，也不在 import 阶段改写 `PCR_DATA_DIR`；它和业务插件一样，只 import **按版本安装好的** `pcr_data` 包。这样不会出现「venv 里装了一个版本、仓库目录里又跑另一份」的双来源问题。

## 安装

### 按版本安装（推荐）

发版以 Git tag 为准（版本号见 `pyproject.toml`，当前为 `0.8.0`）：

```bash
# 在 HoshinoBot（或任何消费方）的 venv 里：
pip install "pcr-data @ git+https://github.com/cofedream/pcr-data.git@v0.8.0"
```

- **始终 pin 到 tag，不要写 `@main`**：tag 不可变，`pip freeze` 可复现；`@main` 还会遇到「版本号没变，pip 认为已满足不去拉新提交」的问题。
- 其他插件在自己的依赖里声明同一个 pin（例如 `requirements.txt`）+ 用到的版本范围；整个 bot 进程只装一份 `pcr-data`。
- 未安装时，其他插件 `from pcr_data import ...` 会直接 `ModuleNotFoundError`，而不是悄悄落到某个仓库副本上。
- 后续如果发布到 PyPI，可以改用 `pcr-data==0.8.0`，语义相同。

### 本地开发 / 作为 Hoshino 插件部署

```bash
# 在仓库根目录，本地开发用 editable：
pip install -e ".[dev]"

# 部署插件壳（Hoshino 侧）：
cd HoshinoBot/hoshino/modules
git clone <repo-url> pcr-data     # 或 symlink 到已有 checkout
```

然后在 Hoshino 的 `config.py` 里把插件目录名加进 `MODULES_ON`（与目录名一致，例如 `"pcr-data"`）。壳本身不携带依赖解析逻辑，**部署前必须先在 bot 的 venv 里按上面的方式装好某个版本的 `pcr-data`**；运行时依赖（httpx / msgpack / UnityPy / Pillow / numpy / loguru）会随发行版一起安装。

### 作为库（autopcr 适配层、独立脚本）

安装后可以直接：

```python
from pcr_data import DataSettings, DataService, configure_service
```

## 数据目录

数据库、资源清单、按版本缓存的 UB 资源/结果、图片和识别模板默认放在 `~/.pcr_data`；所有插件应通过部署环境统一设置 `PCR_DATA_DIR`（例如写在 HoshinoBot 的环境里），不要在插件 import 时各自改写。默认区服为国服（`cn`），目录布局与国服 autopcr 的 `cache/` 兼容，已有国服 autopcr 缓存可以直接迁移/合并进来（不会重新下载）：

```bash
python -m pcr_data migrate /path/to/autopcr/cache
# 也可以传 autopcr 仓库根目录：python -m pcr_data migrate /path/to/autopcr
```

迁移只复制目标缺失的数据库、资源清单和图片；`unit_recognizer.pkl` 里的 `autopcr.util.unit_recognizer.UnitCell` 会自动转换成 `pcr_data.UnitCell` 并按 key 合并。目标已有的文件保留不动，可重复执行。autopcr 适配层首次启动且目标目录还没有数据库时也会自动执行同样的迁移。

台服使用独立的 `data_dir/tw/` 子目录，不与国服缓存混用；迁移命令目前只支持国服 autopcr 缓存布局。

```text
pcr_data/
├── db/
│   └── 202612111840.db           # 官方数据库（已还原表名）
├── manifest/
│   └── 202612111840.compact.msgpack  # 资源清单缓存（兼容旧 .json）
├── asset/
│   └── 202612111840/
│       └── a/spine_100101_battle.cysp.unity3d   # 按版本缓存的 UB 原始动画包
├── ub/
│   └── 202612111840/
│       └── 100101.json                           # 按版本缓存的 UB 时长结果
├── image/
│   ├── unit_icon_unit_100131.png     # 角色图标
│   ├── icon_icon_equipment_140000.png        # 普通装备图标
│   ├── icon_icon_extra_equip_4101101.png     # Ex 装备图标
│   └── {prefix}_{image_name}
└── unit_recognizer.pkl           # 角色识别模板

# 台服（region="tw"）实际目录：data_dir/tw/ 下使用与上面相同的 db、manifest、
# image、asset、ub 结构，并使用包内自带的 rainbow_tw.json（或在 tw/ 下放置
# 自定义 rainbow.json / 设置 PCR_DATA_RAINBOW 覆盖）。
```

可以用环境变量覆盖：

| 变量 | 作用 |
| --- | --- |
| `PCR_DATA_DIR` | 数据目录；默认 `~/.pcr_data` |
| `PCR_DATA_REGION` | 区服：`cn`（默认）或 `tw`；也可用 CLI `--region` 或 `DataSettings(region=...)` |
| `PCR_DATA_RESOURCE_VERSION` | 台服资源版本兜底值；默认取 APK 内置的 `00620001`，台服更新后可覆盖 |
| `PCR_DATA_RAINBOW` | 自定义 rainbow 映射路径；默认优先用区服数据目录下的 `rainbow.json`，否则用包内自带的 `rainbow.json` / `rainbow_tw.json` |

多个插件要共享缓存时，建议在部署环境里统一设置 `PCR_DATA_DIR`，并通过 `pcr_data.runtime` 的进程级单例获取服务。

## 命令行

```bash
# 完整流程，等价于 autopcr 的 _download_data.py：
# 数据库 -> 全部角色 1/3/6 星图标 -> 识别模板 -> 全部 Ex 装备图标
python -m pcr_data download
pcr-data download                       # 安装后等价的 console script
python download_data.py                  # 同样的等价入口

pcr-data --version                       # 查看当前安装的发行版版本
python -m pcr_data status                # 查看本地缓存状态
python -m pcr_data migrate /path/to/autopcr/cache  # 从 autopcr 缓存迁移/合并
python -m pcr_data db --update           # 检查线上最新版本并更新数据库
python -m pcr_data db --version 202612111840
python -m pcr_data manifest              # 加载并缓存当前资源清单
python -m pcr_data unit-icon 100101 --star 3
python -m pcr_data ub-duration 100101 100201    # 查看角色 UB 时长（Spine 动画）
python -m pcr_data ub-duration --kind ub_plus   # 列出全部 UB+
python -m pcr_data ub-duration 100101 --refresh # 忽略结果缓存重新解析
python -m pcr_data equipment-icon 140000     # 普通装备图标
python -m pcr_data ex-equip-icon 4101101     # Ex 装备图标
python -m pcr_data ex-equip-info 4109501 4204501 4304514   # 查看 Ex 装备/彩装信息
python -m pcr_data ex-equip-list --rarity 5                # 列出全部彩装（EX★5）
python -m pcr_data recognizer --force    # 重新生成全部角色识别模板
python -m pcr_data labyrinth-difficulties          # 黎明界已开放难度
python -m pcr_data labyrinth-bosses                # 黎明界区域 BOSS 目录
python -m pcr_data labyrinth-guilds                # 黎明界可选公会
python -m pcr_data labyrinth-guild-units 1         # 公会 1 的可选角色（默认剔除开局赠送角色）
python -m pcr_data labyrinth-guild-units 1 --include-granted   # 含开局赠送、不可选的角色
python -m pcr_data labyrinth-guild-units 1 --as-of "2026/01/01 12:00:00"

python -m pcr_data --data-dir /var/lib/pcr-data download

# 台服：数据落到 <data_dir>/tw/ 下，资源版本默认用内置兜底 00620001
python -m pcr_data --region tw download
PCR_DATA_REGION=tw python -m pcr_data download
python -m pcr_data --region tw db --version 00620001
python -m pcr_data --region tw manifest
python -m pcr_data --region tw unit-icon 100101 --star 3

# rainbow：自主生成/安装/检查（本地操作，不联网）
python -m pcr_data --region cn rainbow generate /path/to/gzlj_12.6.1.apk
python -m pcr_data --region tw rainbow generate /path/to/PrincessConnect.apks
python -m pcr_data rainbow check
python -m pcr_data rainbow install /path/to/rainbow.json
```

`--region`、`--data-dir` 是全局参数，写在子命令之前；`download_data.py` 兼容入口可通过 `PCR_DATA_REGION` / `PCR_DATA_RESOURCE_VERSION` 环境变量指定台服。

## rainbow 映射：自主生成与自动更新

游戏的 masterdata SQLite 中表名/列名是哈希形式，rainbow 映射决定如何还原成可读名称。本仓库既可继续使用包内自带的 `rainbow.json` / `rainbow_tw.json`，也可以**直接从客户端 APK 自主生成**，不再依赖上游维护者更新。

### 什么时候需要更新 rainbow

- rainbow 的哈希值来自客户端 APK 的 IL2CPP metadata（`TABLE_NAME` 常量、ORM SQL 和记录类构造参数）；**只有客户端 APK/metadata 变了，映射才可能变**。
- 资源版本（国服 `manifest_ver` / `required_manifest_ver`、台服 `required_res_ver`）与客户端 APK 版本相互独立；日常资源更新但客户端未换包时，不需要重新生成 rainbow（已有映射仍可还原原 schema；新表未覆盖时会保留哈希名并告警）。
- 典型需要更新的症状：`pcr-data db --update` 或下载数据库后提示缺少 `unit_data`/`unlock_unit_condition` 等必需表/列，或新 DB 中出现大量 `v1_` 哈希表。可先用 `python -m pcr_data rainbow check` 查看当前生效映射与未还原表/列数量。
- 仅靠资源解包/数据库文件不能反推映射：解密 masterdata 得到的仍是哈希化 SQLite，且换包后哈希会整体变化；映射必须来自客户端代码/metadata（或使用别人已还原好的映射/数据库）。

### 方式一：从客户端 APK 本地生成（推荐）

生成器只解析 APK/ZIP 内的 `global-metadata.dat`（纯标准库，不执行 APK、不需要 capstone/libil2cpp），几秒即可完成：

```bash
# pcr-data >= 0.8.0 内置命令：生成到当前区服用户数据目录并原子安装
# 默认 CN -> <data_dir>/rainbow.json；TW -> <data_dir>/tw/rainbow.json
python -m pcr_data --region cn rainbow generate /path/to/gzlj_12.6.1.apk
python -m pcr_data --region tw rainbow generate /path/to/PrincessConnect_6.0.1.apks

# 只生成/自定义输出路径
python -m pcr_data --region cn rainbow generate /path/to/client.apk -o /tmp/rainbow.json

# 安装外部下载的映射（校验结构 + 必需表覆盖后原子安装）
python -m pcr_data --region cn rainbow install /tmp/rainbow.json
python -m pcr_data --region tw rainbow install /tmp/rainbow_tw.json

# 检查当前生效映射来源、表/字段数、必需表覆盖与本地 DB 中未还原名称
python -m pcr_data --region cn rainbow check
python -m pcr_data --region tw rainbow check
```

- `--region` 必须与 APK 区服一致（国服/台服用不同的表名别名，特别是 `MasterExUniqueEquipment1` 的修正）。
- 目标已存在时会先备份为 `<目标>.bak`（如 `~/.pcr_data/rainbow.json.bak`），写入失败不会覆盖旧文件；可用 `rainbow install <目标>.bak` 回滚。
- 生成/安装后还需要让 `pcr-data` 用新映射下载并还原新数据库：国服执行 `python -m pcr_data db --update`；台服没有公开维护公告接口，需要显式指定版本 `python -m pcr_data --region tw db --version 00620030`。**替换 rainbow 不会自动重写已经还原好的旧 DB**。
- 默认目标已按区服分开；若设置了 `PCR_DATA_RAINBOW`，它优先于用户数据目录文件，`rainbow check` 会显示实际生效来源。替换后建议重新启动已运行的 bot/服务（进程启动后才新建的用户映射不会被已创建的 `DataSettings` 重新读取）；也可以在外部终端用同一 venv 先生成再运行 `db --version`，bot 下一次查询会自动选用新 DB，无需重启。

**不升级 pcr-data 的独立脚本（适合旧版本用户）：**

[lib/pcr_data/rainbow.py](https://raw.githubusercontent.com/cofedream/pcr-data/main/lib/pcr_data/rainbow.py) 是单文件、纯标准库脚本，可直接下载运行（把 `rainbow.py` 放到任意目录即可，无需安装或升级 `pcr-data`）：

```powershell
# Windows PowerShell 示例：生成到现有用户数据目录
python .\rainbow.py .\gzlj_12.6.1.apk --region cn -o "$env:USERPROFILE\.pcr_data\rainbow.json"
python .\rainbow.py .\PrincessConnect_6.0.1.apks --region tw -o "$env:USERPROFILE\.pcr_data\tw\rainbow.json"

# 然后让现有 pcr-data 更新数据库（国服；台服用 --version）
python -m pcr_data db --update
python -m pcr_data --region tw db --version 00620030
```

克隆了仓库时也可以用 `python tools/decode_rainbow.py <apk> --region cn|tw -o <path>`（与包内实现保持同一份逻辑，默认写入仓库自带映射文件，便于维护者回归）。如已有旧版 bot 进程在运行，建议在外部终端完成上述生成和 `db --version`/`db --update`，或重启 bot。

当前解析支持 IL2CPP metadata **v31**（国服 12.6.1 / 台服 6.0.1 均为此格式）；未来客户端升级到其他 metadata 版本或加密时会明确报错，不会写入半成品。生成器仅读取 ZIP 成员，不执行 APK 代码；`rainbow check` 对本地 DB 只做只读检查。

### 方式二：每日自动检测并更新独立分支 `rainbow-auto`

仓库内置 [.github/workflows/rainbow-auto.yml](.github/workflows/rainbow-auto.yml)：

- **每日定时**（每天 `23 8 * * *` UTC，即 16:23 北京时间）检查国服客户端版本；也支持 Actions 页面 **Run workflow** 手动触发（`regions`、`apk_url`、`force`、`dry_run`、`max_download_mb`）。
- 国服流程：官方 `gameinfo` 接口（`line1-h5-pc-api.biligame.com/game/detail/gameinfo?game_base_id=102216`）检测 APK 链接/版本 → 失败回退官网 `pcr.config.js`；与上次 state 比较，未变化只花约 5KB 请求。变化时通过官方 CDN 的 HTTP Range **只读取 APK 中 metadata 相关字节（约 13MB）**，再用 metadata sha256 判断是否真的需要重新生成；不下载 1.9GB 整包（不支持 Range 时才回退整包下载，默认上限 400MB）。
- 生成结果只提交到独立分支 **`rainbow-auto`**：`lib/pcr_data/data/rainbow.json`、`rainbow_tw.json` 和根目录 `rainbow-state.json`（来源、版本、metadata sha、表/字段数、时间）。**不自动合并 main、不打 tag、不发 release、不修改 CHANGELOG**；失败时保留 Actions artifact，并创建/更新单个 open issue。
- 首次运行会自动从 `main` 创建 `rainbow-auto` 分支；因为 GitHub `schedule` 只运行默认分支上的工作流，**需要先把包含该 workflow 的提交合并到默认分支 main**。如果仓库的 Actions 令牌权限/分支保护阻止推送，需要配置可写权限或使用 PAT（届时按失败 issue 排查）。
- 台服官网只提供 Google Play 链接，没有官方 APK 直链，所以定时任务默认只处理 `cn`；台服请用 **Run workflow** 设置 `regions=tw` 并填入 `apk_url`（APK/XAPK/APKS 或 `global-metadata.dat` 的 https 直链），或在本地执行 `rainbow generate`。
- `schedule` 是 best-effort（高负载可能延迟/丢弃，公共仓库长时间无活动可能被禁用）；需要即时更新时用 `workflow_dispatch`。`apk_url` 会记录到 state，请勿在 URL 中放敏感凭据。

`rainbow-auto` 分支首次成功运行后，可直接消费 raw 文件（无需安装新版 pcr-data）：

```text
https://raw.githubusercontent.com/cofedream/pcr-data/rainbow-auto/lib/pcr_data/data/rainbow.json
https://raw.githubusercontent.com/cofedream/pcr-data/rainbow-auto/lib/pcr_data/data/rainbow_tw.json
https://raw.githubusercontent.com/cofedream/pcr-data/rainbow-auto/rainbow-state.json
```

下载后分别放到 `~/.pcr_data/rainbow.json`（CN）或 `~/.pcr_data/tw/rainbow.json`（TW），再按上面的 `db --update` / `db --version` 更新数据库即可；`rainbow check` 可确认已生效（来源显示为“用户数据目录”）。若担心 raw CDN 缓存，可先看 `rainbow-state.json` 中的 metadata sha/版本，或使用带 commit SHA 的 URL。

### 当前限制

- 生成器依赖客户端 metadata 中“SELECT 投影列顺序 == 记录类构造函数非 `IsNull` 参数顺序”的生成代码结构；已在国服 12.6.1（982 表/10768 字段）与台服 6.0.1（993 表/10903 字段）上验证逐字段一致。若未来出现多个等长构造函数/投影，生成器会明确失败而不是静默错配。
- 不支持加密或非 v31 的 metadata；遇到新格式需要更新生成器/包。
- 现有旧版本数据库可继续使用；只有下载/还原新版本 DB 时才会使用当前生效的 rainbow。

> 本仓库的 metadata-only 提取方案与已验证的表/列别名参考自 [jajajag/autopcr 的 decode_rainbow_tw.py](https://github.com/jajajag/autopcr/blob/main/data/decode_rainbow_tw.py)；本仓库将其改写为无需 capstone/libil2cpp 的纯 metadata 实现，并补充国服表名别名修正与自动同步/自助流程。

## 库 API

```python
from datetime import datetime

from pcr_data import DataSettings, configure_service

service = configure_service(DataSettings.load("/var/lib/pcr-data"))
await service.init()

# 数据库：本地已有最新版本时直接复用，没有才去线上取版本并下载
db_path = await service.ensure_database()
db_path = await service.ensure_database(force_update=True)   # 检查线上新版本
unit_ids = await service.get_unit_ids()                      # unlock_unit_condition.unit_id
ex_ids = await service.get_ex_equipment_ids()                # ex_equipment_data.ex_equipment_id
ex_info = await service.get_ex_equipment_info(4109501)       # 单件 Ex 装备完整信息
rainbow = await service.list_ex_equipment(rarity=5)          # 彩装（EX★5）列表

# 资源清单与任意资源
version = await service.ensure_manifest()
raw = await service.get_asset("a/unit_icon_unit_100131.unity3d")

# 角色 UB 时长（Spine 动画；首次查询会按版本下载所需资源并缓存解析结果）
ub = await service.get_unit_ub_duration(100101)             # 常态 UB，单位秒
ub_plus = await service.get_unit_ub_duration(100101, ub_kind="ub_plus")
rows = await service.get_unit_ub_durations(100101)          # List[UbDuration]
all_normal = await service.get_unit_ub_durations(ub_kind="normal")

# 图片资源（PIL.Image；命中缓存不再下载；单张失败返回 None）
icon = await service.get_unit_icon(100101, 3)                # 角色图标（支持完整角色 ID 或角色编号）
equip_icon = await service.get_equipment_icon(140000)        # 普通装备图标
ex_icon = await service.get_ex_equip_icon(4101101)           # Ex 装备图标（含彩装 EX★5）
image = await service.get_image("banner", "foo.png")         # 通用：image/banner_foo.png

# 识别模板
count = await service.update_unit_recognizer()               # 增量补齐
count = await service.update_unit_recognizer(force=True)     # 全部重建

# 一键完整准备（迁移自 _download_data.py）
summary = await service.download_all()
print(summary.text())

# 基础信息
print(service.status_text())

# 黎明界迷宫：已开放难度 / 可选公会（含开局遗物）/ 按公会查询可选角色
difficulties = await service.get_labyrinth_difficulties()   # List[LabyrinthDifficulty]
guilds = await service.get_labyrinth_guilds()               # List[LabyrinthGuild]
for guild in guilds:
    print(guild.guild_name, guild.unit_count, [r.name for r in guild.start_relics])
units = await service.get_labyrinth_guild_units(1)          # List[LabyrinthUnit]（已剔除赠送角色）
units = await service.get_labyrinth_guild_units(
    1, as_of=datetime(2026, 1, 1, 12, 0, 0)
)                                                           # 按时间点过滤 start_time
units = await service.get_labyrinth_guild_units(1, exclude_granted=False)  # 原始公会成员
```

### 台服（tw）

台服共享同一套 AssetBundle / manifest / masterdata 模型，但资源入口和版本规则不同；`DataSettings` 的 `region="tw"` 会统一切换这些差异：

| 项目 | 国服（`cn`） | 台服（`tw`） |
| --- | --- | --- |
| 数据目录 | `data_dir/` | `data_dir/tw/`（国服旧布局不变） |
| 资源清单根路径 | `.../Manifest/AssetBundles/Android/{版本}/` | `https://img-pc.so-net.tw/dl/Resources/{版本:08d}/Jpn/AssetBundles/Android/` |
| 清单行格式 | `name,md5,xxhash64,category,size` | 相同；台服使用 `masterdata2_assetmanifest` 等 `*2_assetmanifest` |
| 资源池 | `/pool/{category}/{hash[:2]}/{hash}` | `/dl/pool/AssetBundles/{hash[:2]}/{hash}`（不带 category） |
| 资源版本 | 维护公告接口 `manifest_ver`（12 位） | `game_start.required_res_ver`（8 位，如 `00620001`）；本包不实现登录，使用配置的兜底版本 |
| 数据库映射 | `rainbow.json` | `rainbow_tw.json`（随包内置） |
| 数据库版本 | 12 位，如 `202612111840.db` | 8 位，如 `00620001.db` |
| Unity fallback | `6000.0.58f2` | `6000.0.75f1`（APK 6.0.1） |

```python
from pcr_data import DataService, DataSettings

# 方式一：通过环境变量 PCR_DATA_REGION=tw；方式二：显式指定
settings = DataSettings.load("/var/lib/pcr-data", region="tw")
# 台服 APK 6.0.1 的内置资源版本常量；游戏更新后可覆盖
settings = DataSettings.load(
    "/var/lib/pcr-data", region="tw", resource_version="00620001"
)
service = DataService(settings)
await service.init()
db_path = await service.ensure_database()   # -> /var/lib/pcr-data/tw/db/00620001.db
icon = await service.get_unit_icon(100101, 3)
```

- 台服权威资源版本来自登录后 `game_start` 响应的 `required_res_ver`。本包**不实现登录协议**，因此 `latest_manifest_version()` / `check_database_update()` 返回 `DataSettings.resource_version`（默认 `00620001`，来自 APK 字符串常量）；
- 台服更新后请用 `PCR_DATA_RESOURCE_VERSION` 或 `DataSettings(resource_version=...)` 指定新版资源版本，或在 CLI 中使用 `manifest --version` / `db --version`；`--version` 可写 `00620001`（argparse 会转成整数 `620001`，内部按区服补零）；
- 台服资源 CDN 无需登录即可下载；`AssetClient` 会自动使用 `img-pc.so-net.tw` 清单/pool 模板及台服请求头；
- 台服 masterdata 的 `master` TextAsset 解出后同样是 SQLite；`DatabaseManager` 会用 `rainbow_tw.json` 还原表名并校验。当前版本有 1002 张表，`rainbow_tw.json` 可还原 993 张，其余新表保留哈希名；
- 台服 `00620001` 的 6★ 角色图标并非全部开放（约 72/341 有对应资源），`download_all()` 会跳过资源清单中不存在的图标并计入 `unit_skipped`，不再计为失败，也不会中断；1★/3★ 图标、普通装备与 Ex 装备图标均可按原命名下载；
- `migrate` 迁移命令只支持国服 autopcr 缓存布局；台服请直接让 `pcr-data` 下载。

### 主库数据 API

主库只读数据接口：以 Maa-PCR 的主库读取需求作为设计参考和首批验证场景，面向任意需要 masterdata 的调用方（国服为主要验证范围；台服下载/还原/校验已支持，具体查询接口的字段兼容性需按台服数据版本验证）。只返回官方 masterdata 字段与机械派生值，不包含期次/周目/Boss 选择、名称匹配、评分等业务逻辑；消费方特定的过滤与校验通过可选参数控制。除更新检查外均不联网；底层同步函数为 `read_*` 或数据库校验/信息函数 `verify_database` / `read_database_info`（失败抛 `DatabaseError`），`DataService` 上为对应 `get_*` 异步方法（`get_database_info` 为同步方法）。

| 领域 | 模块函数 / 数据类 | DataService | 来源表 |
| --- | --- | --- | --- |
| 数据库校验 | `verify_database(path, *, min_size=1_000_000, max_size=512*1024*1024, version=None, region="cn") -> DatabaseInfo`、`read_database_info(path, *, version=None, region="cn") -> DatabaseInfo`、`DatabaseInfo`、`DatabaseUpdateInfo` | `get_database_info(version=None)`（同步、不联网）、`check_database_update(required=False)`、`ensure_database(..., verify=True)` | 本地 SQLite + 维护公告接口（台服为配置的兜底版本） |
| 角色事实 | `read_unit_facts(db_path, *, base_form_only=False) -> List[UnitFact]`、`UnitFact` | `get_unit_facts(base_form_only=False)` | `unit_data` |
| 装备槽位 | `read_unit_equipment_slots(db_path, unit_id, promotion_level) -> List[bool]` | `get_unit_equipment_slots(unit_id, promotion_level)` | `unit_promotion` |
| 黎明界 EX 敌人 | `read_labyrinth_ex_quest_enemies(db_path, *, regions=None) -> List[LabyrinthExQuestEnemy]`、`LabyrinthExQuestEnemy` | `get_labyrinth_ex_quest_enemies(regions=None)` | `labyrinth_quest_data` / `labyrinth_wave_group_data` / `labyrinth_enemy_parameter` |
| 黎明界区域 BOSS | `read_labyrinth_bosses(db_path, *, areas=None) -> List[LabyrinthBoss]`、`LabyrinthBoss` | `get_labyrinth_bosses(areas=None)` | `labyrinth_quest_data` / `labyrinth_wave_group_data` / `labyrinth_enemy_parameter` |
| 公会战期次/周目/Boss | `read_clan_battle_periods` / `read_clan_battle_maps` / `read_clan_battle_bosses(map_id, *, validate_name=True)` / `read_clan_battle_boss(map_id, slot, *, validate_name=True)`、`ClanBattlePeriod` / `ClanBattleMap` / `ClanBattleBoss` | `get_clan_battle_periods` / `get_clan_battle_maps(clan_battle_id)` / `get_clan_battle_bosses(map_id, *, validate_name=True)` / `get_clan_battle_boss(map_id, slot, *, validate_name=True)` | `clan_battle_period` / `clan_battle_2_map_data` / `clan_battle_2_boss_data` / `wave_group_data` / `enemy_parameter` / `unit_enemy_data` |
| Ex 装备补充 | `ExEquipmentInfo.sub_status_group_id`、`read_ex_equipment_enhance_levels(db_path, rarity) -> List[ExEquipmentEnhanceLevel]` | `get_ex_equipment_enhance_levels(rarity)`、`get_ex_equipment_info(...)` | `ex_equipment_sub_status_group` / `ex_equipment_enhance_data` |
| 养成长表 | `read_experience_talent_levels` / `read_talent_skill_nodes` / `read_team_skill_nodes` / `read_unit_role_mastery_slots` / `read_unit_role_mastery_enhancements` | 对应 `get_*` 方法 | `experience_talent_level` / `talent_skill_node` / `team_skill_node` / `unit_role_mastery_id` / `unit_role_mastery_enhance_data` |

约定与注意：

- **数据库校验**：`verify_database` 依次检查文件存在与大小、`SQLite format 3\0` 文件头、只读连接 `PRAGMA quick_check == ok`、上述接口依赖的表和关键列齐全、版本号可确定（国服为 12 位数字；台服传 `region="tw"` 时为 8 位，如 `00620001`）；任一失败抛 `DatabaseError`。`database_path(db_dir, version, *, region="cn")` 会按区服生成文件名。`ensure_database(verify=True)` 下载时会校验资源 md5（`AssetClient.download`）、写临时文件并 `fsync`、还原表名、校验通过后原子改名为 `{version}.db`（台服为 8 位补零文件名）；本地缓存校验失败会保留原文件并重新下载，下载失败不会破坏已有缓存，旧版本文件保留。
- **版本来源差异**：国服 `latest_manifest_version()` / `check_database_update()` 默认读维护公告接口的 `manifest_ver`（客户端当前应拉取的清单版本）；传 `required=True`（或调用 `latest_required_manifest_version()`）读 `required_manifest_ver`（强制更新要求的最低版本，与 `wbero/autopcr-db-builder` 一致）。更新窗口期两者可能不同。若维护公告接口因客户端版本过期拒绝请求（`result_code 204 / status 3`），客户端会自动从响应 `data_headers.store_url` 解析最新客户端版本、更新 `APP-VER` 后重试一次。台服没有公开维护公告接口，返回 `DataSettings.resource_version`（APK 内置/配置兜底，默认 `00620001`），`required=True` 与之相同。
- **rainbow 映射与数据库版本耦合**：`rainbow.json` 是游戏 masterdata 表名/列名的哈希映射，游戏大版本更新可能整体更换哈希方案（例如国服 `202612111840` → `202612301359`），此时必须同步更新映射（可用本仓库 `rainbow generate` 从客户端 APK 自主生成，或通过 `PCR_DATA_RAINBOW` 指定自定义映射），否则数据库还原/校验会失败；`APP-VER` 的自动纠错不能替代映射更新。
- **角色事实**：`read_unit_facts` 默认返回 `unit_data` 中 `100000 <= unit_id <= 99999999` 的全部行；传 `base_form_only=True` 时只保留 `unit_id % 100 == 1` 的基础形态。`damage_type` 仅由 `atk_type` 1/2 派生为 `PHYSICAL`/`MAGIC`；`search_area_width` 仅数值类型且 0..5000 时有效；空名称保留，不合并同名 `character_id`。
- **黎明界 EX**：`region = quest_id // 100000 - 7700`；默认返回全部区域，`regions` 可传入需要保留的区域集合。EX 依赖的三张源表缺失或为空时抛 `DatabaseError`，表中有数据但没有匹配记录时返回空列表；一行对应一个 `(quest_id, enemy_id)` 命中，名称归一化/归组/多敌剔除由调用方完成。
- **黎明界区域 BOSS**：只读取 `labyrinth_quest_data.quest_type=3` 的关卡，以波次中 `enemy_id == wave_group_id` 的敌人为 BOSS，`unit_id` 与名称取自 `labyrinth_enemy_parameter`。同一 BOSS 的后续轮转合并为一条，`ordinal` 为同区域首次出现顺序（当前区域 3/5 各 5 个，为 1..5）；`areas` 可只返回指定区域。三张源表缺失或为空、无法解析区域/轮转序号、或同一区域轮转序列前后不一致时抛 `DatabaseError`。
- **公会战 Boss**：`ClanBattleMap.phase` 由库中整数 1..5 转成 `"A".."E"`；`lap_num_to == -1` 转 `None`；`read_clan_battle_maps` 只返回 `lap_num_from > 0` 的周目。`read_clan_battle_boss` / `read_clan_battle_bosses` 查无、不唯一、非单 Boss 波次或 `slot` 不在 1..5 时抛错；默认还会校验 `enemy_parameter.name` 与 `unit_enemy_data.name` 一致且非空，可传 `validate_name=False` 关闭该校验（名称仍取 `unit_enemy_data.name`）。
- **Ex 装备与成长表**：`ExEquipmentInfo.sub_status_group_id` 来自 `ex_equipment_sub_status_group`，无记录为 `None`，该表缺失或同一装备多行时抛 `DatabaseError`；`unit_role_mastery_enhance_data` 的非关键列（`enhance_value_*` / `role_param_type_*`）缺失时按 0 返回；带 `_ids` 的字段为按列顺序组成的长度 5 tuple（`0` 表示无该级）。

### 角色 UB 时长 API

从官方 AssetBundle 里的战斗 Spine 动画解析每个可编队角色释放 UB 的动画时长，口径是 **Spine `Animation.duration`（秒；多段顺序播放时求和）**，`UbDuration.frames_30fps` 给出按 30fps 折算的帧数。它**不包含**过场影片（USM）、镜头、粒子特效或 1x/2x/4x 倍速带来的实际墙钟差异；`sp_union_burst` 是另一套机制，当前不展开。

| 方法 / 数据类 | 说明 |
| --- | --- |
| `DataService.get_unit_ub_durations(unit_id=None, *, ub_kind=None, version=None, refresh=False) -> List[UbDuration]` | 不传 `unit_id` 返回全部可编队角色的 UB 记录；`ub_kind` 可选 `"normal"` / `"ub_plus"`；需要联网时只下载所选角色缺失的资源包 |
| `DataService.get_unit_ub_duration(unit_id, *, ub_kind="normal", variant=0, version=None, refresh=False) -> Optional[float]` | 返回某一类 UB 的耗时（秒）。同一角色同一类有多个状态分支时用 `variant` 选择（按片段编号排序）；没有该记录返回 `None` |
| `UbDurationManager.get_unit_ub_durations(db_path, *, version=None, unit_ids=None, refresh=False)` / `get_unit_ub_duration(...)` | 不经过 `DataService` 的底层管理器；`version` 默认取 `db_path` 文件名中的数字版本号（国服 12 位、台服 8 位） |
| `UbDuration` | 字段：`unit_id`、`unit_name`、`ub_kind`、`clip_names`（tuple）、`clip_name`（用 ` + ` 连接的展示串）、`seconds`、`frames_30fps`、`note`；`to_dict()` 便于序列化 |

映射规则（与国服 `202612111840` 核对）：

- 只统计 `unit_data` ∩ `chara_identity` ∩ `unit_skill_data` 中至少一个 UB 技能非 0 的单位；当前 322 个单位、394 条记录（`normal` 323 条 + `ub_plus` 71 条），与 `ub-duration-cn-202612111840` 的交付逐项一致。
- 常态 UB 默认取 `<unit_id>_skill0`；`ub_plus` 取 `<unit_id>_skill_evolution0`。
- 7 个公主形态（`180101`、`180201`、`180301`、`180401`、`180501`、`180601`、`181201`）没有 `_skill0`，UB 使用 `PRINCESS_SKILL`，按阶段顺序对 `<unit_id>_p_1_skill … <unit_id>_p_N_skill` 求和；`_skill1` 是主技能 1，不会误用。其专属 USM 过场影片不在本接口内。
- `111501`（克莉丝提娜（圣诞节））的 `_skill0` 是 0 秒占位，返回 `_skill0_1`（3.933333s）与 `_skill0_2`（4.1s）两个硬币状态分支。
- `105701`（姬塔）的 UB+ 使用 `170301` 形态战斗动画 `170301_skill_evolution0`（6s）；映射由 `union_burst_evolution // 10` 自动识别。
- 缺失必要动画、时长非正或解析失败抛 `AssetError`（Spine 层为它的子类 `SpineError`）；缺少 `unit_data` / `chara_identity` / `unit_skill_data` 等表或列抛 `DatabaseError`。

资源缓存（全部按版本号隔离）：

- 原始资源包：`asset/{版本}/a/spine_*.cysp.unity3d`，由 `AssetClient` 从清单下载，命中缓存不联网；同一版本的资源内容由清单固定。
- 解析结果：`ub/{版本}/{unit_id}.json`，命中后不再解析任何动画；只查一个角色时不会下载其他角色的资源。
- `refresh=True` 忽略并重建所选角色的结果缓存，仍复用原始资源包；若原始包已损坏（不是有效 UnityFS 头）会按版本重新下载。切换数据库版本后使用各自的 `asset/{新版本}` 与 `ub/{新版本}`，不会混版。

```python
# 单个角色的常态 UB / UB+
seconds = await service.get_unit_ub_duration(100101)            # 4.366667
seconds_plus = await service.get_unit_ub_duration(100101, ub_kind="ub_plus")  # 6.0

# 全部状态分支与片段名
rows = await service.get_unit_ub_durations(111501)
[(row.ub_kind, row.clip_names, row.seconds) for row in rows]
# [('normal', ('111501_skill0_1',), 3.933333), ('normal', ('111501_skill0_2',), 4.1)]

# 全量（仅首次需要下载/解析）
normal_rows = await service.get_unit_ub_durations(ub_kind="normal")
```

底层解析可直接使用 `pcr_data.spine`：`parse_cysp()`、`merge_cysp_parts()`、`read_skeleton_data()`、`read_cysp_animations()`、`extract_cysp_from_bundle()`。解析器按 Spine 3.6 二进制格式实现，只读动画名与时长，不依赖 Node 或 Spine 商业运行时。

### 黎明界迷宫 API

数据全部来自已还原表名的官方 masterdata，不联网、只查本地数据库；「已开放」指当前数据版本内已定义的全量内容，账号级解锁进度不在 masterdata 中。

| 方法 / 数据类 | 对应表 | 说明 |
| --- | --- | --- |
| `get_labyrinth_bosses(*, areas=None) -> List[LabyrinthBoss]` | `labyrinth_quest_data`（`quest_type=3`）+ `labyrinth_wave_group_data` + `labyrinth_enemy_parameter` | 区域 BOSS 目录（当前区域 3/5、每区 5 个）；`unit_id` 为 BOSS 单位 ID，`area`/`ordinal` 由波次编号推导；后续轮转合并，不含图标与默认勾选 |
| `get_labyrinth_difficulties() -> List[LabyrinthDifficulty]` | `labyrinth_difficulty_data` | 可用难度（当前版本 1~5，按 difficulty 升序），含 `map_group_id`、`score_rate` 与扫荡奖励 |
| `get_labyrinth_guilds() -> List[LabyrinthGuild]` | `labyrinth_enter_guild` + `enter_reward` + `relic` + `guild` + `labyrinth_npc_unit_data` | 可选起始公会（当前 10 个）；含 `start_relics`（叠加遗物 `add_relic` 与入场奖励遗物 `enter_relic`，带名称/效果/描述）、`enter_rewards`（选择印记/遗物/货币）、`granted_unit_ids`（遗物赠送不可选角色）；`unit_count` 为剔除赠送角色后的可选人数 |
| `get_labyrinth_guild_units(guild_id, *, as_of=None, exclude_granted=True) -> List[LabyrinthUnit]` | `guild.member1..30` ∩ `labyrinth_npc_unit_data` | 指定公会的可选角色（含 `unit_id`、`unit_name`、`enhance_id`、`start_time`）；默认 `exclude_granted=True` 剔除开局遗物自动赠送的角色（如拉比林斯赠送的菈比莉斯塔 106801），传 `False` 可取原始公会成员；`as_of` 默认当前时间，按 `start_time` 过滤已生效角色；未知公会抛 `DatabaseError` |

- 迷宫 `guild_id` 是独立编号（1~10），与 `guild` 表的 `guild_id` 不一致；实现里通过 `guild.guild_master = labyrinth_enter_guild.guild_master_id // 100` 定位公会成员列。
- 开局遗物：`labyrinth_enter_guild.add_relic_id`（50001~50010）+ `labyrinth_enter_reward` 的 `reward_type=26`（40001~40010），均指向 `labyrinth_relic` 的 ★3 公会专属遗物；`LabyrinthRelic` 包含名称、描述、效果文案、`relic_mark_id` 等字段。
- 赠送角色判定：读取开局遗物 `labyrinth_relic_effect.effect_type=2` 的效果，映射 `labyrinth_summon_unit` 特殊编号（如 40005 → 31040005 菈比莉斯塔印记）解析角色名，再从公会可选角色中剔除同名角色。
- 底层同步读取函数：`read_labyrinth_bosses`、`read_labyrinth_difficulties`、`read_labyrinth_guilds`、`read_labyrinth_guild_units`，均已从 `pcr_data` 导出。

`download_all()` 的统计对象 `DownloadSummary` 包含 `db_version`（内部整数）、`db_version_text`（按区服格式化，如台服 `00620001`）、角色图标成功/跳过/失败数（`unit_icon_count` / `unit_skipped` / `unit_failures`）、Ex 装备图标成功/失败数、识别模板数量；资源清单中不存在的图标会计入 `unit_skipped`，单张图片下载或解析失败只会计数并记录日志，不会中断整个流程（与 autopcr 行为一致）。

### 三类主要图片资源 API

| 资源 | 获取方法 | 缓存文件 | 对应资源包 |
| --- | --- | --- | --- |
| 角色 ICON | `service.get_unit_icon(unit_id, star=3)` | `image/unit_icon_unit_{编号}.png` | `a/unit_icon_unit_{编号}.unity3d` |
| 普通装备图片 | `service.get_equipment_icon(equipment_id)` | `image/icon_icon_equipment_{id}.png` | `a/icon_icon_equipment_{id}.unity3d` |
| EX 装备图片（含彩装） | `service.get_ex_equip_icon(equip_id)` | `image/icon_icon_extra_equip_{id}.png` | `a/icon_icon_extra_equip_{id}.unity3d` |
| 通用图片 | `service.get_image(prefix, image_name)` | `image/{prefix}_{image_name}` | `a/{prefix}_{去扩展名}.unity3d` |

- 返回值都是 `PIL.Image`；命中本地缓存直接读取，不存在时下载 `.unity3d` 并用 UnityPy 提取 `Texture2D` 后落盘；
- 单张获取失败返回 `None` 并记录警告日志，不抛异常；
- 角色图标支持 1 / 3 / 6 星，传入完整角色 ID（如 `100101`）或角色编号（如 `1001`）都可以；
- 普通装备 ID 和 Ex 装备 ID 可分别用 `service.get_equipment_ids()`、`service.get_ex_equipment_ids()` 获取。

### 单项管理器

不想用 `DataService` 时，也可以直接用底层类：

```python
from pcr_data import (
    AssetClient,
    DatabaseManager,
    ImageManager,
    UbDurationManager,
    UnitRecognizer,
    DataSettings,
)

settings = DataSettings.load("/var/lib/pcr-data")
assets = AssetClient(settings)
database = DatabaseManager(settings, assets)
images = ImageManager(settings, assets)
recognizer = UnitRecognizer(settings.recognizer_path)
ub_durations = UbDurationManager(settings, assets)
```

- `AssetClient`：`latest_manifest_version()`、`init(ver)`、`download(url)`、`unit_icon(unit_number)`、`equipment_icon(equip_id)`、`ex_equip_icon(equip_id)`、`get_image(prefix, name)`、`extract_database()`；
- `DatabaseManager`：`ensure(version=None, *, force_update=False, load_manifest=True, verify=True)`；
- `ImageManager`：`get_unit_icon(unit_id, star=3)`、`get_equipment_icon(equip_id)`、`get_ex_equip_icon(equip_id)`、`get_image(prefix, image_name)`、`normalize_unit_icon(...)`；
- `UbDurationManager`：`get_unit_ub_durations(db_path, *, version=None, unit_ids=None, refresh=False)`、`get_unit_ub_duration(db_path, unit_id, *, ub_kind="normal", variant=0, ...)`、`asset_cache_path(version, url)`、`unit_cache_path(version, unit_id)`、`list_cached_versions()`；
- `UnitRecognizer`：`update(unit_ids, icon_getter, force=False)`、`templates`、`process_image(image)`；
- 模块函数：`read_unlock_unit_ids`、`read_equipment_ids`、`read_ex_equipment_ids`、`read_ex_equipment`、`read_ids`、`unhash_database`、`list_cached_databases`、`read_labyrinth_difficulties`、`read_labyrinth_guilds`、`read_labyrinth_guild_units` 等。

### 多插件共享（进程级单例）

```python
from pcr_data import get_ready_service

# 不要在 import 阶段调用；放到 on_startup 或指令处理函数里
service = await get_ready_service()
db_path = await service.ensure_database()
icon = await service.get_unit_icon(100101, 3)
```

- `pcr_data.runtime` 里只有一个 `DataService`，所有插件共用同一个 `AssetClient`、清单缓存和资源目录；
- 第一次 `configure_service()` 决定数据目录与区服；之后传入不同目录或不同区服会抛 `RuntimeError`；
- 所有插件必须 import **同一份**安装好的 `pcr_data`，不要把库再 vendor 一份到插件目录里；
- 只在**单进程**内有效，多进程部署需要外部共享存储。

独立进程（脚本/测试）可以不用单例，直接 `DataService(settings)`；需要独立实例时用完 `await service.close()`。

## 指令

```text
【更新pcr资源】下载/更新游戏数据库、角色图标、Ex装备图标和识别模板
【查看pcr资源】查看本地数据目录与缓存状态
```

群聊与私聊都可以使用。

## 从 autopcr 迁移的对应关系

| autopcr | pcr-data |
| --- | --- |
| `db_start()` | `service.ensure_database()` |
| `datamgr.try_update_database()` + `dbmgr.update_db()` | `DatabaseManager.ensure()` + `unhash_database()` |
| `assetmgr.download()` / `init()` / `latest manifest` | `AssetClient.download()` / `ensure_loaded()` / `latest_manifest_version()` |
| `imagemgr.unit_icon()` / `ex_equip_icon()` / `get_image()` | `ImageManager.get_unit_icon()` / `get_ex_equip_icon()` / `get_image()`（另新增普通装备 `get_equipment_icon()`） |
| `unit_recognizer.update_dic()` | `UnitRecognizer.update()` / `service.update_unit_recognizer()` |
| `_download_data.py` 主流程 | `service.download_all()` / `python -m pcr_data download` |

数据库表名还原使用与 autopcr 相同的 `rainbow.json` 映射（国服）或台服 `rainbow_tw.json`（均随包内置）；官方 masterdata 下载后先写到临时文件、还原表名成功后再原子改名为 `{版本}.db`，失败不会留下半成品缓存。

## 设计说明

- **不依赖 bot 框架**：`lib/pcr_data` 不 import hoshino / nonebot，协议与获取逻辑可被 autopcr 适配层、独立脚本复用；
- **不依赖 SQLAlchemy**：只读取少量 ID 列表，直接用标准库 `sqlite3`，避免引入 autopcr 庞大的 ORM 模型；
- **缓存兼容 autopcr**：图片文件名、清单 compact 缓存格式、数据库文件名和识别模板路径都与 autopcr 保持一致；
- **UB 时长资源按版本隔离**：原始 `.cysp.unity3d` 与解析结果分别落在 `asset/{版本}/`、`ub/{版本}/`；Spine 3.6 解析器为纯 Python 实现，不引入 Node/Spine 运行时依赖；
- **单图失败降级**：图标下载/解析失败返回 `None` 并记日志，不阻断批量任务；
- **不偷偷建后台任务**：所有网络与文件操作都在显式调用的方法里完成；
- **壳不劫持导入**：`lib/` 只通过 pip 发行版对外提供，插件壳不修改 `sys.path` / `PCR_DATA_DIR`，也不在 import 阶段初始化单例，避免进程里出现两份 `pcr_data`。

## 开发

```bash
cd /path/to/pcr-data
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

- 需要 Python >= 3.10。
- 默认测试不联网：清单、数据库、图片、识别特征全部用 fake / mock 覆盖。
- 联网功能测试单独一组（真实下载数据库、解析 Ex 装备、下载并解析角色图标），默认跳过：

```bash
PCR_DATA_FUNCTIONAL=1 pytest -m functional -q
```

- 单独跑某个文件：`pytest tests/test_service.py -q`。

### 版本与发布

版本号只在 `pyproject.toml` 的 `[project] version` 维护；发版流程：

1. 更新 `pyproject.toml` 的版本号（遵循 SemVer：破坏性改动升 minor、修复升 patch，0.x 阶段 minor 也可能不兼容），更新 `CHANGELOG.md`；
2. `pytest -q` 与 `PCR_DATA_FUNCTIONAL=1 pytest -m functional -q` 通过；
3. 提交并打 annotated tag：`git tag -a v0.8.0 -m "pcr-data 0.8.0"`；
4. 推送 `main` 和 tag：`git push origin main --follow-tags`；
5. 消费方按 tag 安装：`pip install "pcr-data @ git+https://github.com/cofedream/pcr-data.git@v0.8.0"`。

其他项目依赖本仓库时，**用仓库地址 + 版本 tag，不要用相对路径或 `@main`**：

```text
pcr-data @ git+https://github.com/cofedream/pcr-data.git@v0.8.0
```

本地开发需要改 pcr-data 时，再在目标项目的 venv 里用 `pip install -e /path/to/pcr-data` 覆盖；不要把 `-e ../pcr-data` 写进提交的依赖文件。

## 参考与致谢

- [cc004/autopcr](https://github.com/cc004/autopcr)：国服数据/资源获取流程与 `data/rainbow.json` 的来源。
- [jajajag/autopcr](https://github.com/jajajag/autopcr)（台服分支）：台服资源清单/pool 适配、`data/rainbow_tw.json` 与 `data/decode_rainbow_tw.py`（metadata/别名解析方案）的来源；本仓库在此基础上实现了纯 metadata 解析、无需原生反汇编的生成器。
- [wbero/autopcr-db-builder](https://github.com/wbero/autopcr-db-builder)：国服数据库自动构建流程的参考之一。
- [pcr-account](https://github.com/cofedream/pcr-account)：项目结构与代码风格参考。

上游来源与许可证说明见 [NOTICE](NOTICE)。

## License

本项目以 **GNU Affero General Public License v3.0（AGPL-3.0-only）** 发布，全文见 [LICENSE](LICENSE)，上游来源与许可证说明见 [NOTICE](NOTICE)。

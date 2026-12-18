# pcr-data

公主连结游戏数据与资源核心。把 [autopcr](https://github.com/cc004/autopcr) 的 `_download_data.py` 及其数据/图片/清单获取能力抽取出来，做成与 [pcr-account](https://github.com/cofedream/pcr-account) 同风格的基础包：

- 获取/更新官方游戏数据库，并用 rainbow 表还原可读表名；
- 获取 AssetBundle 资源清单并按需下载任意游戏资源；
- 缓存角色头像、Ex 装备图标及通用图片；
- 生成角色头像识别模板 `unit_recognizer.pkl`；
- 提供 `DataService` API、进程级单例、命令行入口和 Hoshino 插件壳。

仓库里有一个可独立使用的顶层包，外面套一个很薄的 Hoshino 插件壳：

```text
pcr-data/
├── __init__.py          # Hoshino 插件入口：把 lib/ 加进 sys.path，再 import .service
├── service.py           # Service("pcr资源") + 更新/查看资源指令
├── download_data.py     # 兼容 autopcr/_download_data.py 的快速入口
├── lib/
│   └── pcr_data/        # 数据与资源核心（不 import bot 框架）
│       ├── settings.py  # 数据目录与环境变量
│       ├── assets.py    # 清单解析、资源下载、Unity 资源解析
│       ├── database.py  # 数据库下载/版本选择/表名还原/ID 查询
│       ├── images.py    # 角色图标、Ex 装备图标、通用图片缓存
│       ├── recognizer.py# 角色识别模板构建
│       ├── service.py   # DataService：统一资源获取入口
│       ├── runtime.py   # 进程级 DataService 单例
│       ├── cli.py       # python -m pcr_data
│       └── data/rainbow.json
├── tests/               # pytest / unittest
├── pyproject.toml       # 安装 pcr_data 包
└── requirements.txt
```

> 为什么库放在 `lib/`：Hoshino 的插件加载器会把插件目录下每个带 `__init__.py` 的子包当成子插件导入。放在没有 `__init__.py` 的 `lib/` 里，既能 `import pcr_data`，又不会被重复导入成 `hoshino.modules.pcr_data.pcr_data`。

## 安装

### 作为 Hoshino 插件

```bash
cd HoshinoBot/hoshino/modules
git clone <repo-url> pcr_data
```

然后在 Hoshino 的 `config.py` 里把 `pcr_data` 加进 `MODULES_ON`：

```python
MODULES_ON = {
    # ...
    "pcr_data",
}
```

插件入口会自动把 `lib/` 加到 `sys.path`，**不需要**先 `pip install` 就能加载。运行时依赖见 `requirements.txt`（httpx / msgpack / UnityPy / Pillow / numpy / loguru）。

> 如果**其他插件**也要 `from pcr_data import ...` 共享同一份缓存，建议仍然执行 `pip install -e`。插件壳的 `sys.path` 注入只在它自己被 import 之后生效，而 Hoshino 按插件名排序加载，先加载的插件顶层 import `pcr_data` 可能失败。

### 作为库（autopcr 适配层、独立脚本）

```bash
# 其他项目依赖本仓库时用仓库地址：
pip install "pcr-data @ git+https://github.com/cofedream/pcr-data.git@main"

# 本地开发需要改代码时用 editable：
pip install -e /path/to/pcr-data

# 或者只装运行时依赖：
pip install -r /path/to/pcr-data/requirements.txt
```

安装后可以直接：

```python
from pcr_data import DataSettings, DataService, configure_service
```

## 数据目录

数据库、资源清单、图片和识别模板默认放在 `~/.pcr_data`（Hoshino 插件壳在 import 时会把 `PCR_DATA_DIR` 默认设为插件目录下的 `data/`）。目录布局与 autopcr 的 `cache/` 兼容，已有 autopcr 缓存可以直接把 `PCR_DATA_DIR` 指过去复用：

```text
pcr_data/
├── db/
│   └── 202612111840.db           # 官方数据库（已还原表名）
├── manifest/
│   └── 202612111840.compact.msgpack  # 资源清单缓存（兼容旧 .json）
├── image/
│   ├── unit_icon_unit_100131.png     # 角色图标
│   ├── icon_icon_equipment_140000.png        # 普通装备图标
│   ├── icon_icon_extra_equip_4101101.png     # Ex 装备图标
│   └── {prefix}_{image_name}
└── unit_recognizer.pkl           # 角色识别模板
```

可以用环境变量覆盖：

| 变量 | 作用 |
| --- | --- |
| `PCR_DATA_DIR` | 数据目录；默认 `~/.pcr_data` |
| `PCR_DATA_RAINBOW` | 自定义 `rainbow.json` 路径；默认优先用数据目录下的，否则用包内自带版本 |

多个插件要共享缓存时，建议在部署环境里统一设置 `PCR_DATA_DIR`，并通过 `pcr_data.runtime` 的进程级单例获取服务。

## 命令行

```bash
# 完整流程，等价于 autopcr 的 _download_data.py：
# 数据库 -> 全部角色 1/3/6 星图标 -> 识别模板 -> 全部 Ex 装备图标
python -m pcr_data download
python download_data.py                  # 同样的等价入口

python -m pcr_data status                # 查看本地缓存状态
python -m pcr_data db --update           # 检查线上最新版本并更新数据库
python -m pcr_data db --version 202612111840
python -m pcr_data manifest              # 加载并缓存当前资源清单
python -m pcr_data unit-icon 100101 --star 3
python -m pcr_data equipment-icon 140000     # 普通装备图标
python -m pcr_data ex-equip-icon 4101101     # Ex 装备图标
python -m pcr_data ex-equip-info 4109501 4204501 4304514   # 查看 Ex 装备/彩装信息
python -m pcr_data ex-equip-list --rarity 5                # 列出全部彩装（EX★5）
python -m pcr_data recognizer --force    # 重新生成全部角色识别模板

python -m pcr_data --data-dir /var/lib/pcr-data download
```

## 库 API

```python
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

# 状态
print(service.status_text())
```

`download_all()` 的统计对象 `DownloadSummary` 包含 `db_version`、角色图标成功/失败数、Ex 装备图标成功/失败数、识别模板数量；单张图片失败只会计数并记录日志，不会中断整个流程（与 autopcr 行为一致）。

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
    UnitRecognizer,
    DataSettings,
)

settings = DataSettings.load("/var/lib/pcr-data")
assets = AssetClient(settings)
database = DatabaseManager(settings, assets)
images = ImageManager(settings, assets)
recognizer = UnitRecognizer(settings.recognizer_path)
```

- `AssetClient`：`latest_manifest_version()`、`init(ver)`、`download(url)`、`unit_icon(unit_number)`、`equipment_icon(equip_id)`、`ex_equip_icon(equip_id)`、`get_image(prefix, name)`、`extract_database()`；
- `DatabaseManager`：`ensure(version=None, force_update=False)`；
- `ImageManager`：`get_unit_icon(unit_id, star=3)`、`get_equipment_icon(equip_id)`、`get_ex_equip_icon(equip_id)`、`get_image(prefix, image_name)`、`normalize_unit_icon(...)`；
- `UnitRecognizer`：`update(unit_ids, icon_getter, force=False)`、`templates`、`process_image(image)`；
- 模块函数：`read_unlock_unit_ids`、`read_equipment_ids`、`read_ex_equipment_ids`、`read_ex_equipment`、`read_ids`、`unhash_database`、`list_cached_databases` 等。

### 多插件共享（进程级单例）

```python
from pcr_data import get_ready_service

# 不要在 import 阶段调用；放到 on_startup 或指令处理函数里
service = await get_ready_service()
db_path = await service.ensure_database()
icon = await service.get_unit_icon(100101, 3)
```

- `pcr_data.runtime` 里只有一个 `DataService`，所有插件共用同一个 `AssetClient`、清单缓存和资源目录；
- 第一次 `configure_service()` 决定数据目录；之后传入不同目录会抛 `RuntimeError`；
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

数据库表名还原使用与 autopcr 相同的 `rainbow.json` 映射（已随包内置）；官方 masterdata 下载后先写到临时文件、还原表名成功后再原子改名为 `{版本}.db`，失败不会留下半成品缓存。

## 设计说明

- **不依赖 bot 框架**：`lib/pcr_data` 不 import hoshino / nonebot，协议与获取逻辑可被 autopcr 适配层、独立脚本复用；
- **不依赖 SQLAlchemy**：只读取少量 ID 列表，直接用标准库 `sqlite3`，避免引入 autopcr 庞大的 ORM 模型；
- **缓存兼容 autopcr**：图片文件名、清单 compact 缓存格式、数据库文件名和识别模板路径都与 autopcr 保持一致；
- **单图失败降级**：图标下载/解析失败返回 `None` 并记日志，不阻断批量任务；
- **不偷偷建后台任务**：所有网络与文件操作都在显式调用的方法里完成。

## 开发

```bash
cd /path/to/pcr-data
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

- 需要 Python >= 3.10。
- 测试不联网：清单、数据库、图片、识别特征全部用 fake / mock 覆盖。
- 单独跑某个文件：`pytest tests/test_service.py -q`。

其他项目依赖本仓库时，**用仓库地址而不是相对路径**：

```text
pcr-data @ git+https://github.com/cofedream/pcr-data.git@main
```

本地开发需要改 pcr-data 时，再在目标项目的 venv 里用 `pip install -e /path/to/pcr-data` 覆盖；不要把 `-e ../pcr-data` 写进提交的依赖文件。

## License

本项目以 **GNU Affero General Public License v3.0（AGPL-3.0-only）** 发布，全文见 [LICENSE](LICENSE)，上游来源与许可证说明见 [NOTICE](NOTICE)。

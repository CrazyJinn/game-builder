# game-builder

「代恋」AI 游戏生产流水线的**代码仓**：Claude Code 的编排 agent 与生产 skill（`.claude/`）、跨仓共享库（`gamebuilder/`）、图数据库 Schema（`schema/`）、凭证与各仓位置（`settings.json`）。工作区里三仓并列、各司其职：

| 仓 | 放什么 |
|---|---|
| **game-builder**（本仓） | `.claude/`（agents / skills / scripts）、`gamebuilder/`、`schema/`、`settings.json`、`pyproject.toml` |
| **ProxyLove**（Asset） | 纯数据：`00_init/` 创作输入（游戏概览、美术风格）、`02_剧情数据`、`06_/07_/13_/14_/15_/25_`、`99_game/`。没有 `.claude/`，没有 Schema |
| **world_harness** | 推进器 / 信封工具 / 洗稿器 / 跑团守护进程 + 创作土壤目录；import 本仓的 `gamebuilder`，不拷贝 |
| **dailian-dashboard** | 人工治理后台；import 本仓的 `gamebuilder`，从本仓的 `.claude/` 取解析器与 `blend_rules.py` |

**Claude Code 在本仓根下跑**（交互与推进器的无头会话都是）：skill / agent 只从工作区根的 `.claude/` 加载，Asset 没有它。skill 读写产物不靠自己的文件位置，一律经 `gamebuilder.paths.asset_root()` 找到 Asset 根。

## 目录

```
game-builder/
├── .claude/
│   ├── agents/        # event-design（事件链与意图式追加的编排层）；角色 / 场景 / 节的推进归 Harness 推进器（pipeline-driver）
│   ├── scripts/       # cypher_exec.py · snowflake_base62.py · venv_run.py · Blender 场景背景链 · suggest_lint.py · standing_anchor.py …
│   └── skills/        # 全部生产 skill（三段式：查状态 → 完成任务 → 保存结果），入口与流程见各 SKILL.md
├── gamebuilder/       # 共享库：纯函数、零业务、不写图（下表）
├── schema/            # 图数据库 Schema：Schema总览.md + 四域目录（见下「schema/」一节）
├── pyproject.toml     # 包 game-builder（只打包 gamebuilder/）；[graph] extra 带 neo4j driver，依赖组 skills 是 skill 脚本的运行依赖
├── uv.lock            # 本仓环境的锁
├── .python-version    # 本仓环境的 Python 版本
├── settings.json      # 已 gitignore：各仓位置 + 凭证（模板 settings.example.json）
└── settings.example.json
```

流水线怎么走（事件链、design 链、status 流转）在 Asset 的 `README.md` 与 `CLAUDE.md`，路径以本仓为准。

## schema/

图数据库的 Schema：节点、边、字段、方向、基数、sync 的唯一事实来源。`Schema总览.md` 是全局规则、模块索引与属性撰写总则；四个域目录各一份**数据字典**（写对一条 Cypher 所需的全部事实：节点与边的字段表）加一份**约定**（定义、纪律、生成规范、取法）。agent 写 Cypher 前 Read 对应域的数据字典；skill md 用相对链接指向它。其他仓提到 Schema 一律写纯文本「game-builder 的 `schema/…`」，不做跨仓链接。**Schema 变更须用户确认**。

## 项目输入（复用到新项目）

本仓、Harness、Dashboard 是引擎；项目 = 一个 Asset 仓（`settings.json` 的 `asset_root` 指过去）+ 图里的数据。skill 链都是引擎通用能力，不随项目改；项目自己的东西只有两类：Asset 里的数据与创作输入，以及图库。新项目 = 新 Asset 仓，本仓不改代码。

代码从 Asset 读的创作输入只有一份，契约如下（模板 `美术风格.example.md`，解析在 `.claude/scripts/art_style.py`，`test_art_style.py` 锁着）：

| 文件 | 机器读的字段 | 谁读 | 缺了 |
|---|---|---|---|
| `<asset_root>/00_init/美术风格.md` | 「英文画风句」反引号串 | `char-stand-video/scripts/gen_prompts.py` `style_en` | 回落代码里的 `DEFAULT_STYLE` |
| 同上 | 「提示词硬约束」节的「风格收尾串」反引号串 | `.claude/scripts/prompt_i2i.py` `style_tail` | 报错 |

字段写法：标签行之后（同一行或下一行缩进）一个反引号串。改画风只改这份文件，代码与模板不写死风格词。其余创作输入（`游戏概览.md` 等）只给 agent 和人读，代码不解析。

## gamebuilder/ 共享库

| 模块 | 内容 | 谁在用 |
|---|---|---|
| `paths` | `core_root()` / `asset_root()` / `harness_root()` / `load_settings()`（含 `inherit`） | 全部 skill 脚本 |
| `ids` | 雪花 Base62 ↔ hexid（`to_hexid` / `from_hexid`，64 bit 守卫） | skill 脚本、Dashboard（`services/hexid.py` 是壳）、Harness（`tt_paths.hexid`） |
| `ink_parser` / `ink_line_rules` | 台词.ink 方言 v4 的解析、舞台校验、行分类与量化规则；方言规范的唯一出处是 `.claude/skills/section-voice-publisher/references/ink方言规范.md` | section-voice-publisher / chapter-dialoguer（原位是壳）、Dashboard `script_sync`、Harness ink-washer |
| `graph` | `Client` / `resolve_auth(settings_path)`（含 `inherit`）/ CLI `main` | Harness 四个工具目录下的 `graph_client.py` 是壳 |
| `ink_script` | 台词.ink 定稿行 vs 图上 LineAudio 的对齐、定序、写图语句（`align` / `assign_orders` / `build_actions`）、LineAudio 音频产物落盘规则（给 asset_root）、external 放行查询 | `section-voice-publisher/scripts/script_splitter.py` 是壳（只剩连图与删文件）；Dashboard `services/script_sync.py` 直接 import |
| `lint` | 建议 Cypher 语句级护栏 R1–R8（拆条、掩码、`lint_statement` / `lint_cypher`） | `.claude/scripts/suggest_lint.py`（建议文案 / 文档级 lint / CLI）与 Dashboard `services/cypher_lint.py`（展示包装）、`cascade.split_statements` 都是壳 |
| `schema` | `schema/` 数据字典的解析：`node_fields()`（label → 字段中文）、`status_enum()`（总览「status 通用态」）、`node_status()`（各节点 status 行 → 取值全集 / 到位 / 有无审批 / 节点级文案）、`status_whitelist()`、`video_priorities()` / `variant_caps()`（角色/约定 priority 表）、`labels()`、`node_table()` | Dashboard `node_fields.py`（字段中文，`FIELD_ZH_DIFF` 只留展示提示）、`status.py`（`NODE_STATUS` / `STATUS_TEXT` / `PRODUCTION_LABELS`）、`hints.py`（视频准入）；Harness `pd_rules`（`STATUS_WHITELIST` / `VIDEO_PRIORITIES`）；skill `graph.py`（视频准入）、`portrait_binder`（变体上限） |

原脚本位置（如 `.claude/scripts/snowflake_base62.py`、`section-voice-publisher/scripts/ink_parser.py`）保留为三行壳，SKILL.md 里的 CLI 契约（`${CLAUDE_SKILL_DIR}/../../scripts/x.py`）不变。

**不进 gamebuilder**：连图 / 写文件 / 读 settings 之外的 I/O、业务流程（`script_splitter.split` 的拆分主流程、级联、审批、信封新鲜度）、建议文案与 prompt。判据是「给文本、出结构」的纯函数——lint 规则、ink 对齐、Schema 表解析都是，所以进；同一条规则不允许在 skill 脚本、Dashboard、Harness 里各写一份，谁要就用 `gamebuilder`。

## settings.json

各仓的 settings.json 互相指向兄弟仓；本仓这份是源头：

```json
{
  "asset_root": "../ProxyLove",
  "harness_root": "../world_harness",
  "neo4j_uri": "bolt://localhost:7687",
  "neo4j_user": "neo4j",
  "neo4j_password": "",
  "ofox_api_key": "",
  "voice": { "model_dir": "" },
  "blender_path": ""
}
```

- 相对路径按**本仓根**解析，与仓库放在哪无关。环境变量（`NEO4J_*` / `VOICE_MODEL_DIR` / `BLENDER_EXE` / `PROXYLOVE_ASSET_ROOT` …）只是覆盖口，不是第二来源。
- `asset_root()` **不兜底当前目录**，没配就报错：产物写错仓没有任何报警比报错贵得多。
- Dashboard 与 Harness 的 settings.json 写 `"inherit": "../game-builder/settings.json"`，neo4j 密码只在本仓一份；它们读不到本地键时去继承（被继承的 `asset_root` / `harness_root` 按本仓根解析成绝对路径）。
- **Neo4j 改密只改本仓这一份。**

## 环境

Python 的包与环境一律用 uv 管：不往全局 Python 装包，文档与代码里不写解释器路径。每个可运行单元是一个 uv 项目，各有 `pyproject.toml` 与 `uv.lock`，`uv sync` 在仓根装出 `.venv`，Python 版本由 `.python-version` 钉住。

| 项目 | 依赖 | 环境 |
|---|---|---|
| 本仓 | `gamebuilder`、依赖组 `skills` 与 `dev` | `.venv` |
| Harness | `game-builder[graph]`、`dev` | `Harness/.venv` |
| Dashboard | 见其 `pyproject.toml`，`game-builder` 是路径依赖 | `Dashboard/.venv` |

- **运行命令在所在仓的根下以 `uv run python` 起头**，不用裸 `python`：它落在 PATH 上的哪个环境不受控。调别的仓的工具写 `uv run --project <那个仓> python …`。
- **仓的目录名区分大小写**：三仓以相对路径 `../game-builder` 互指，uv 找路径依赖时大小写必须对得上。克隆到别的目录名时把各份 `pyproject.toml` 与 `settings.json` 里的路径一并改掉。
- **各机的 uv 版本保持一致**：旧版 uv 遇到新版写出的 `uv.lock` 会把整份锁重新解析。
- **`pyproject.toml` 一改，依赖本仓的两份锁要跟着 `uv lock`**：锁里记着本仓的依赖声明。

### 两条独立环境

声音与环境音两条链的模型运行库各钉一个 torch 大版本，不进上表任何一个环境，单独放在 `<asset_root>/env/.venv-<名字>/`，不入 git：

| 名字 | 链 | Python | 依赖清单 |
|---|---|---|---|
| `qwen` | 声音：char-voice-design、section-voice-publisher | 3.14 | `15_声音/requirements/qwen.txt` |
| `audiofly` | 环境音：ambient-sfx-designer | 3.11 | `15_声音/requirements/audiofly.txt` |

- 调用：`uv run python .claude/scripts/venv_run.py <名字> <脚本> [参数…]`，解释器在哪由脚本解析。
- 重建：`uv venv <asset_root>/env/.venv-<名字> --python <上表的版本>`，再 `uv pip install --python <同一个环境> -r <清单>`；torch 的 CUDA 版要从 PyTorch 的 index 或本地 wheel 取。
- 权重不是 Python 包，不进环境：声音模型在 `voice.model_dir`，立绘视频的经 ComfyUI 的 `extra_model_paths.yaml` 登记。

### 不归 uv 管的

- **Blender 内嵌的 Python**：`bpy`、`mathutils` 只在它里面可用。`gamebuilder` 是纯标准库，`blend_rules.py` 把仓根放进 `sys.path` 就能 import。
- **`99_game/tools`**：不入库，自带 `requirements.txt`，用哪个解释器由那台机器自定。

## 常用命令

```bash
# 单测（纯逻辑，不进 Blender、不连图库）
uv run python -m pytest .claude/scripts -q

# 图数据库（读本仓根 settings.json 的 neo4j_*，与工作目录无关）
uv run python .claude/scripts/cypher_exec.py -c "MATCH (n:Character) RETURN n.name AS name LIMIT 10" --json

# 场景背景出图链（Blender 5.2 LTS；产物落 <asset_root>/07_场景美术/，中间物在 <asset_root>/.tmp/scene-bg/）
uv run python .claude/scripts/blend_run.py status --loc <loc_hexid>
```

## 协作纪律（与各仓一致）

1. 记忆写入先征得同意；2. 不写更新日志（历史由 git 追溯）；3. 名词解释进字典不散落正文；4. 不擅自 commit / push。

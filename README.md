# game-builder

「代恋」AI 游戏生产流水线的**代码仓**：Claude Code 的编排 agent 与生产 skill（`.claude/`）、跨仓共享库（`gamebuilder/`）、凭证与各仓位置（`settings.json`）。工作区里三仓并列、各司其职：

| 仓 | 放什么 |
|---|---|
| **game-builder**（本仓） | `.claude/`（agents / skills / scripts）、`gamebuilder/`、`settings.json`、`pyproject.toml` |
| **ProxyLove**（Asset） | 纯数据：`00_init/Schema`（字段权威）、`02_剧情数据`、`06_/07_/13_/14_/15_/25_`、`99_game/`。没有 `.claude/` |
| **world_harness** | 推进器 / 信封工具 / 洗稿器 / 跑团守护进程 + 创作土壤目录；import 本仓的 `gamebuilder`，不拷贝 |
| **dailian-dashboard** | 人工治理后台；import 本仓的 `gamebuilder`，从本仓的 `.claude/` 取解析器与 `blend_rules.py` |

**Claude Code 在本仓根下跑**（交互与推进器的无头会话都是）：skill / agent 只从工作区根的 `.claude/` 加载，Asset 没有它。skill 读写产物不靠自己的文件位置，一律经 `gamebuilder.paths.asset_root()` 找到 Asset 根。

## 目录

```
game-builder/
├── .claude/
│   ├── agents/        # event-design（事件链与意图式追加的编排层）；角色 / 场景 / 节的推进归 Harness 推进器（pipeline-driver）
│   ├── scripts/       # cypher_exec.py · snowflake_base62.py · Blender 场景背景链 · suggest_lint.py · standing_anchor.py …
│   └── skills/        # 全部生产 skill（三段式：查状态 → 完成任务 → 保存结果），入口与流程见各 SKILL.md
├── gamebuilder/       # 共享库：纯函数、零业务、不写图（下表）
├── pyproject.toml     # 包 game-builder（只打包 gamebuilder/），[graph] extra 带 neo4j driver
├── settings.json      # 已 gitignore：各仓位置 + 凭证（模板 settings.example.json）
└── settings.example.json
```

流水线怎么走（事件链、design 链、status 流转、Schema 约束）在 Asset 的 `README.md` 与 `CLAUDE.md`，路径以本仓为准。

## gamebuilder/ 共享库

| 模块 | 内容 | 谁在用 |
|---|---|---|
| `paths` | `core_root()` / `asset_root()` / `harness_root()` / `load_settings()`（含 `inherit`） | 全部 skill 脚本 |
| `ids` | 雪花 Base62 ↔ hexid（`to_hexid` / `from_hexid`，64 bit 守卫） | skill 脚本、Dashboard（`services/hexid.py` 是壳）、Harness（`tt_paths.hexid`） |
| `ink_parser` / `ink_line_rules` | 台词.ink 方言 v4 的解析、舞台校验、行分类与量化规则；方言规范的唯一出处是 `.claude/skills/section-voice-publisher/references/ink方言规范.md` | section-voice-publisher / chapter-dialoguer（原位是壳）、Dashboard `script_sync`、Harness ink-washer |
| `graph` | `Client` / `resolve_auth(settings_path)`（含 `inherit`）/ CLI `main` | Harness 四个工具目录下的 `graph_client.py` 是壳 |

原脚本位置（如 `.claude/scripts/snowflake_base62.py`、`section-voice-publisher/scripts/ink_parser.py`）保留为三行壳，SKILL.md 里的 CLI 契约（`${CLAUDE_SKILL_DIR}/../../scripts/x.py`）不变。

**不进 gamebuilder**：读 Schema 或图的逻辑（`script_splitter`、`suggest_lint`）、业务逻辑（级联、审批、信封新鲜度）、prompt。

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

## 解释器与安装

本仓本体 stdlib-only；`[graph]` extra 装 neo4j driver。每个要跑本仓代码的解释器各装一次（路径依赖，假定四仓并排）：

| 解释器 | 安装 |
|---|---|
| Dashboard venv | `pyproject` 已声明 `[tool.uv.sources] game-builder = { path = "../game-builder", editable = true }`，`uv sync` 即可 |
| Harness 的 `harness_python`（dashboard 配置）/ 跑工具的 python | `pip install -e ../game-builder[graph]` |
| Blender 链用的 python（`D:/python`） | `pip install -e ../game-builder`（只用 stdlib 部分） |
| `99_game/tools` 的 python | 其 requirements 加 `-e ../../game-builder` |

## 常用命令

```bash
# 单测（纯逻辑，不进 Blender、不连图库；解释器要带 pytest）
python -m pytest .claude/scripts -q

# 图数据库（读本仓根 settings.json 的 neo4j_*，与工作目录无关）
python .claude/scripts/cypher_exec.py -c "MATCH (n:Character) RETURN n.name AS name LIMIT 10" --json

# 场景背景出图链（Blender 5.2 LTS；产物落 <asset_root>/07_场景美术/，中间物在 <asset_root>/.tmp/scene-bg/）
python .claude/scripts/blend_run.py status --loc <loc_hexid>
```

## 协作纪律（与各仓一致）

1. 记忆写入先征得同意；2. 不写更新日志（历史由 git 追溯）；3. 名词解释进字典不散落正文；4. 不擅自 commit / push。

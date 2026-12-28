# 待办（拆分 core 之后）

拆分终态与各仓职责见 [README.md](README.md)。下面是还没做完、或要人拍板的事；做完一条删一条。

## 1. 文档同步（CLAUDE.md 由用户本人改）

- [ ] **Asset `CLAUDE.md`**：整篇以 `.claude/` 在本仓、`settings.json` 在仓根为前提——要改成「skill / agent / 脚本在 game-builder，Claude Code 在那边跑；本仓是数据仓，`asset_root` 指回来」。具体：开头的项目定义与「三大子系统」表、§1 的 `cypher_exec` 路径与 Blender 命令、§5/§6 的 skill 路径、凭证一节（`settings.json` 在 game-builder 根；Neo4j 改密只改那一处）、临时文件一节（`.tmp/` 仍在 Asset 根，由 `asset_root()` 解析）、ID 约定里的 `snowflake_base62.py` 路径、「何时用 skill / agent」各条的 `${CLAUDE_SKILL_DIR}` 说明不变。
- [ ] **Dashboard `CLAUDE.md`**：`cli_cwd` 回退改为 `core_root`；settings 一节补 `inherit` / `core_root`；「与 ProxyLove 主线的关系」段（`55_dashboard` 分叉副本）已过时；本地路径 `D:\project\ProxyLove\Dashboard\`。
- [ ] **game-builder 自己的 `CLAUDE.md`**：目前没有。Asset 那份里关于 skill 纪律、写 Cypher 硬约束、Event 图拓扑铁律、容易踩的坑这几节的内容应落在这里（它们约束的是 skill 行为）。
- [ ] game-builder 的 skill / agent md 里「项目根 settings.json」「Asset 仓库根 settings.json」的措辞 → 「game-builder 根 settings.json」（41 份 md 自引用 `.claude/` 路径的不用动，相对关系没变）。

## 2. Windows 机部署

- [ ] game-builder 克隆到哪由用户定（四仓并排即可；settings 里的相对路径按并排算）。
- [ ] Dashboard：`uv sync`（`pyproject` 已声明 `../game-builder` 路径依赖）。
- [ ] Harness 的 `harness_python`、Blender 链用的 `D:/python`：`pip install -e ..\game-builder[graph]` / `pip install -e ..\game-builder`。
- [ ] `99_game/tools` 的 requirements 加 `-e ../../game-builder`（本机镜像没同步 tools，以 Windows 那台为准）。
- [ ] game-builder `settings.json`：从 Asset 根那份搬 `ofox_api_key` / `voice.model_dir` / `blender_path`（本机只迁了 neo4j 与两个指针）；R2 凭证留给 Asset 根（`99_game/tools` 读）。
- [ ] skill md 里写死 `D:\project\ProxyLove\Asset\.claude…` 的 2 个文件改成 game-builder 的实际路径。
- [ ] Dashboard 服务重启（本机 8502 还是旧代码；systemd `dailian-dashboard.service`）。

## 3. 分支与远端

- [ ] 四仓 `split-core` 已 commit，**未 push**。
- [ ] game-builder 的 `main` 仍是 2026-09 的旧插件布局（4 commit）；用 `split-core` 替换 `main`、还是先打标签留档，由用户定。
- [ ] 旧 `main` 上 4 个 ProxyLove 没有的 skill（`chapter-outliner`、`nrt-graph-builder` / `nrt-narrative-extractor` / `nrt-narrative-grower`）：随旧内容一起归档，还是有要捡回来的。

## 4. 没做完的收口

- [ ] `fingerprint.py`：game-builder `.claude/scripts/` 与 Harness `tabletop-dialoguer/scripts/` 仍是逐字节拷贝（tabletop 的一致性测试锁着）——可进 `gamebuilder`，让 tabletop 改 import。
- [ ] `suggest_lint.py`（game-builder）与 `cypher_lint.py`（Dashboard）「同规格两侧同改」：规则体（R7 / R8 等）可进 `gamebuilder`。
- [ ] `NODE_STATUS`：只在 Dashboard 一处定义、Harness 没引用，暂不进 lib；哪天 Harness 要按它判到位态再搬。
- [ ] Harness `ink-washer/prompts/dialect.md` 仍是方言规范「写法速览」的拷贝（测试锁着）——这是 prompt 文本，保留拷贝是刻意的，只记一笔。
- [ ] 既有红测试 3 个（与拆分无关）：Dashboard `test_plan_ctx::test_plan_ctx_lists_zones`（mass 断言，依赖 game-builder 的 `svg_plan.py`）；Harness event-enveloper `test_paths_helper`、`test_submit_writes_novel_into_the_workshop_and_registers`。

## 5. 流程

- [ ] Hermes 的 `proxylove-pull` / `proxylove-commit` 已改为四仓；`proxylove-architecture` 记了拆分终态与实施时踩的坑。

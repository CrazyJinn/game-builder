# 待办（拆分 core 之后）

拆分终态与各仓职责见 [README.md](README.md)，环境规范见它的「环境」一节。下面是还没做完、或要人拍板的事；做完一条删一条。

## 1. 文档同步（CLAUDE.md 由用户本人改）

- [ ] **Asset `CLAUDE.md`**：整篇以 `.claude/` 在本仓、`settings.json` 在仓根为前提——要改成「skill / agent / 脚本在 game-builder，Claude Code 在那边跑；本仓是数据仓，`asset_root` 指回来」。具体：开头的项目定义与「三大子系统」表、§1 的 `cypher_exec` 路径与 Blender 命令、§5/§6 的 skill 路径、凭证一节（`settings.json` 在 game-builder 根；Neo4j 改密只改那一处）、临时文件一节（`.tmp/` 仍在 Asset 根，由 `asset_root()` 解析）、ID 约定里的 `snowflake_base62.py` 路径、「何时用 skill / agent」各条的 `${CLAUDE_SKILL_DIR}` 说明不变。
- [ ] **Dashboard `CLAUDE.md`**：`cli_cwd` 回退改为 `core_root`；settings 一节补 `inherit` / `core_root` / `harness_root`；「与 ProxyLove 主线的关系」段（`55_dashboard` 分叉副本）已过时；本地路径 `D:\project\ProxyLove\Dashboard\`。
- [ ] **game-builder `CLAUDE.md`**：`:14` 仓库定义补 `schema/`；`:77`「定义在 Asset 的 `00_init/Schema/`」与 `:116`「字段级的契约在 Asset 的 `00_init/Schema/`」改为本仓 `schema/`（Asset 没有它了）。
- [ ] **Asset `CLAUDE.md`**：`:16`「在本仓能改的是数据与 Schema」、`:25` 表 `00_init/` 行、`:36-41`「Schema」整节——Schema 已迁到 game-builder 的 `schema/`，本仓 `00_init/` 只剩创作输入；「Schema 变更须用户确认」与「字段中文名要同步 dashboard `node_fields.py`」两条纪律不变。
- [ ] **Dashboard `CLAUDE.md`**：`:82`「Asset 的 Schema 改了…」→「game-builder 的 `schema/` 改了…」。
- [ ] **game-builder `CLAUDE.md` `:138`**「只放纯函数。读 Schema 或图的逻辑、业务逻辑、prompt 都不进它」——按 README 新口径改：「给文本、出结构」的纯函数（lint 规则、ink 对齐、Schema 表解析）进 `gamebuilder`；连图 / 写文件 / 业务流程 / 建议文案与 prompt 不进。
- [ ] **Dashboard `CLAUDE.md` `:16`**「这里不生产，只治理」补一句例外：定稿编辑器的保存是人审动作（写 `台词.ink` + 对齐 LineAudio + 置 11），对齐规则来自 `gamebuilder.ink_script`。
- [ ] **Schema 另三域**（剧情 / 场景美术 / 声音）按角色域的样子拆成「数据字典.md + 约定.md」，角色域是模板。
- [ ] **各仓 `CLAUDE.md` 与工作区根那份的命令口径**：写死的 `D:/python/python.exe`、「这条链的命令用 D:/python/python.exe」「Harness 用 D:/python/python.exe」「uv 优先，pip/venv 兜底」「uv run pytest」都改成所在仓根下的 `uv run python …`；`harness_python` 指 `Harness/.venv`。
- [ ] game-builder 的 skill / agent md 里「项目根 settings.json」「Asset 仓库根 settings.json」的措辞 → 「game-builder 根 settings.json」（41 份 md 自引用 `.claude/` 路径的不用动，相对关系没变）。
- [ ] Dashboard `README.md` 的 `deeplink_kind` 一行还写着「要求 Asset 工程已在 VS Code 打开」，应为 game-builder。
- [ ] skill md 里相对当前目录的 `.tmp/…`（47 处）：Claude Code 的 cwd 是 game-builder 根，照着执行会落在 game-builder 根下，而脚本读写的 `.tmp/` 在 Asset 根（经 `asset_root()`）。定一个写法后统一改。

## 2. Windows 机

- [ ] `99_game/tools`：不入库，自带 `requirements.txt`，仍用全局 Python。`portrait_key.py`、`manifest_builder.py`、`merge_sections_to_chapter.py`、`generate_portrait_map.py`、`init_portrait_scales.py` 与几个测试文件还按 Asset 根的 `.claude/scripts` 找共享脚本，那个位置已经没有脚本。前三个导入即失败，`chapter-publisher` 依赖它们，所以发布链跑不起来。要把路径指到 game-builder，改之前按惯例先备份到 Asset 的 `.tmp/99_game-backup-<日期>/`；顺便定它要不要也做成 uv 项目。

## 3. Linux 机

- [ ] uv 升到 0.14.0，与本机一致。
- [ ] Harness 与 game-builder 各 `uv sync`（两仓有 `pyproject.toml` 与 `uv.lock`）；Dashboard `uv sync`。
- [ ] Dashboard 的 `harness_python` 改指 `Harness/.venv/bin/python`。
- [ ] systemd 服务（`dailian-dashboard.service`）的 PATH 里要有 `uv`：skill 文档的命令都以 `uv run python` 起头，推进器的无头会话继承服务的环境。
- [ ] game-builder 与 Harness 的 `.python-version` 是 3.14；那台机器没有的话 uv 会自己下载，下不动就配 `UV_PYTHON_INSTALL_MIRROR`。
- [ ] Dashboard 服务重启。

## 4. 要人拍板

- [ ] Python 版本：Dashboard 的环境是 3.11 且没钉，game-builder 与 Harness 钉 3.14。要不要三仓收成一个版本。
- [ ] game-builder 的 `main` 仍是 2026-09 的旧插件布局（4 commit）；用 `split-core` 替换 `main`、还是先打标签留档，由用户定。
- [ ] 旧 `main` 上 4 个 ProxyLove 没有的 skill（`chapter-outliner`、`nrt-graph-builder` / `nrt-narrative-extractor` / `nrt-narrative-grower`）：随旧内容一起归档，还是有要捡回来的。

## 5. 没做完的收口

- [ ] `fingerprint.py`：game-builder `.claude/scripts/` 与 Harness `tabletop-dialoguer/scripts/` 仍是逐字节拷贝（tabletop 的一致性测试锁着）——可进 `gamebuilder`，让 tabletop 改 import。
- [ ] **还在手抄的 Schema 枚举**（下一步可派生）：`SUBEVENT_TYPES`（`gamebuilder/lint.py`，SubEvent.type 行）、`SCENE_TYPES`（harness `pd_rules`，Scene.kind 行）、`CUTSCENE_TYPES`（`pd_rules` + dashboard `event_sub_crud` 各一份，SubEvent.type 的非 normal 三值）——先把对应字段行的取值列写成 `a / b / c` 格式。
- [ ] Harness `ink-washer/prompts/dialect.md` 仍是方言规范「写法速览」的拷贝（测试锁着）——这是 prompt 文本，保留拷贝是刻意的，只记一笔。
- [ ] Dashboard 的 `inherit` 只读一层，也不把继承来的相对路径键换算成绝对路径（Harness 的实现两样都做）；现在靠本地显式写 `harness_root` 规避。
- [ ] 测试对真实数据的依赖：`test_prompt_i2i` 要读 Asset 根的 `00_init/美术风格.md`；Dashboard 的 `test_route_reachability` 里 `/healthz` 真连图库，连不上是 503。

## 6. 流程

- [ ] Hermes 的 `proxylove-pull` / `proxylove-commit` 已改为四仓；`proxylove-architecture` 记了拆分终态与实施时踩的坑。

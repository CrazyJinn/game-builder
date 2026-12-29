# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 协作纪律

1. **记忆写入先征得同意**:写入任何长期记忆(自动记忆目录、MEMORY.md 索引等)之前,必须先征得用户明确同意,不自行存档。
2. **不写更新日志**:文档、SKILL.md、代码注释等一切文件里不写更新日志、变更记录(「某日新增/修改了…」类内容)——历史由 git 追溯。
3. **名词解释进字典,不散落正文**:不要在名词后面跟一长串括号解释;需要解释的术语集中写进专门的字典文档,正文只保留名词本身。
4. **不擅自 commit / push**:除非用户明确表示,否则不 commit、不 push;汇报时也**不必**每次声明「未 commit」。

## 这个仓库是什么

「代恋」AI 游戏生产流水线的代码仓。Claude Code 的生产 skill、编排 agent 与脚本在 `.claude/` 下，`gamebuilder/` 是跨仓共享的纯函数库，`schema/` 是图数据库的 Schema，`settings.json` 放凭证与各仓的位置。数据在同工作区的 Asset 仓，调度工具在 Harness 仓，人工治理后台在 Dashboard 仓。四仓怎么协作见上一级目录的 CLAUDE.md。

Claude Code 在本仓根下跑，skill 只从工作区根的 `.claude/` 加载。读 Schema、写产物一律经 `gamebuilder.paths.asset_root()` 找到 Asset 根，不靠脚本自己的文件位置，也不靠当前目录。

- [README.md](README.md)：仓库职责、共享库、环境规范、`settings.json` 的键。
- [TODO.md](TODO.md)：没收口的事与要人拍板的事。
- Asset 的 `README.md`：流水线怎么走。
- 术语集中在文末。跨仓通用的术语在上一级 CLAUDE.md 的文末。

## 环境

Python 的包与环境一律由 uv 管，不往全局 Python 装包，文档与代码里不写解释器路径。在本仓根下 `uv sync` 装出 `.venv`，命令以 `uv run python` 起头。细则见 README 的「环境」。

## 常用命令

都在本仓根下执行。

```bash
# 单测：纯逻辑，不进 Blender、不连图库
uv run python -m pytest .claude/scripts -q
uv run python -m pytest .claude/scripts/test_svg_plan.py -q                 # 一个文件
uv run python -m pytest .claude/scripts/test_svg_plan.py::test_xxx -q       # 一个用例

# 图数据库
uv run python .claude/scripts/cypher_exec.py -c "MATCH (n:Character) RETURN n.name AS name LIMIT 10" --json
uv run python .claude/scripts/cypher_exec.py -f <文件.cypher> --multi --json   # 多语句，单事务
uv run python .claude/scripts/cypher_exec.py -c "…" --raw                     # 裸标量，给管道取 id

# 节点 id
uv run python .claude/scripts/snowflake_base62.py -n 1 -q                     # 生成；-x <id…> 转 hexid

# 场景背景出图链
uv run python .claude/scripts/blend_run.py all --loc <loc_hexid>              # 不花钱的几步
uv run python .claude/scripts/blend_run.py i2i --loc <loc> --scene <scene> --yes   # 付费出图，归 scene-layer-designer

# 独立环境里的脚本：声音、环境音
uv run python .claude/scripts/venv_run.py qwen <脚本> [参数…]
uv run python .claude/scripts/venv_run.py audiofly <脚本> [参数…]

# Harness 的工具
uv run --project ../Harness python ../Harness/pipeline-driver/scripts/pipeline_driver.py plan --format md   # 只读的推进计划
```

无全局 lint 与 formatter。

## 架构

### skill 是生产的单位

每个 skill 的入口与流程在它自己的 `SKILL.md`，内部固定为三段：查状态、完成任务、保存结果。两条通则对所有 skill 成立：

- **先产出物再写图**。图片、音频这类由外部脚本产出的文件，先落盘并校验成功，才在保存结果步写图与 status；生成失败不写 status。
- **纯产出层不碰图**。`char-prompt-assembler` 与 `infra-image-generator` 只产 prompt 或图片文件，不读写图、不写 status。节点字段与 status 由调用方的生产 skill 在保存结果步用 MERGE 写入。

### 调度只有两个入口

- **批量推进归 Harness 的推进器**。它扫全图，按规则表判断能不能推，再拉起无头会话。一个会话跑一轮，也就是一种 skill 乘以全部就绪的节点，指令是一份 skill 加入参的清单。角色、场景、节三条链都这样推进。
- **交互只留 `event-design` 一个编排 agent**。它管事件叙事链的编排，也是意图式追加的入口：给角色追接着装或形象版本，给地点追加场景。它是纯分发层，只做解析入口、只读查证、用 Skill 工具加载生产 skill、复查、汇报。分发阶段不亲自写 Cypher，不亲自调生成脚本，不绕过生产 skill 直调纯产出层。写图只经 `suggest-consumer` 的执行确认门，由用户本人确认，agent 不代答。

加载了生产 skill 之后，按它的指示调用它声明的子 skill 是预期行为。越界指两种：没先加载生产 skill 就直调子 skill；调子 skill 产出文件后不走生产 skill 的保存结果步。

### 图是唯一事实来源

所有对图的读写经 `.claude/scripts/cypher_exec.py`。节点与边的英文名、字段、方向、基数、sync 定义在本仓的 `schema/`，分四个域目录：角色域是数据字典与约定各一份，另三域每个节点一份文件、每个域一份边的文件，另有 `Schema总览.md`。写 Cypher 前先读对应的 Schema；写自由文本属性时，写法纪律与正反例在对应字段表的说明列。

**Schema 变更须用户确认**。节点、边、字段的任何增删改都是设计决策，先单独列出变更项请用户裁定。

status 白名单与各标签的到位态在 `schema/` 的 status 行，代码经 `gamebuilder/schema.py` 派生，Dashboard 与 Harness 都从它取。级联在 Dashboard 的 `app/services/cascade.py`。三仓的口径必须一致。

### 事件草稿有两条互斥的车道

洗稿车道是默认：Harness 的信封工具给事件出信封，外部写作 Agent 交轻小说，Harness 的洗稿器把轻小说洗成事件级 ink。人在 Dashboard 批准后，洗稿器再把一个节的成员事件拼成节级 `台词.ink`。跑团车道可开关：Harness 的跑团守护进程出跑团草稿，批准后由 `chapter-dialoguer` 定稿。两条车道在节定稿之后汇合，之后的拆分、配音、发布相同。

`台词.ink` 是人读人改的唯一定稿格式，方言规则的唯一出处是 `.claude/skills/section-voice-publisher/references/ink方言规范.md`。解析器与行规则在 `gamebuilder/ink_parser.py` 与 `ink_line_rules.py`，它们是规范的机器侧实现。改规则先改规范。

### 场景背景出图链

场景背景由 Blender 链出图，真源是两层：Location 的平面图与 Spot 脚本，都在 Asset 的 `07_场景美术/` 下。平面图是锚点，脚本与它冲突时改脚本。`.claude/scripts/blend_run.py` 是驱动。

**这条链没有实施文档，也没有交接文档**。流程、用户定的规矩、读数表、术语都在 `.claude/skills/scene-designer/references/blend-build-v2.md`，写脚本前必读，里面定过的规矩不要再问。现状看图上的 status 与 `blend_run.py status`。

## 写 Cypher 的硬约束

与 `cypher_exec.py` 顶部的说明同源，改一处同步另一处。违反多数不会报错，只会静默出错。

1. 先读 Schema 再写 Cypher，按英文标签、属性名与方向生成。
2. 值直接内联，不用 `$param`，命令行下它会被 shell 解析。字符串用单引号并转义内部的单引号，长语句走 `-f` 或 `--stdin`。
3. 写操作用 MERGE，保证幂等。
4. 必须带标签：`MERGE (n:DesignSheet {id:'…'})`，不写裸 `MERGE (n {id:…})`。
5. 属性名严格按 Schema 的英文名。
6. 查询加 `LIMIT`。
7. 多语句按依赖排序，先节点后边。
8. status 只取 `-1`、`0`、`1`、`2`、`10`、`11`。
9. `--multi` 只按 `;` 分割语句。只靠换行分开的多条 `MATCH … SET` 会被拼成一条，只有首条生效而退出码仍是 0。批量写图必须用 `;` 分隔，写后读回验证。
10. map 字面量的键用裸标识符：`SET n += {name: 'x'}`，不用带双引号的键。
11. 两个图后端都要能跑。多段 `OPTIONAL MATCH` 之后不能直接 `RETURN` 聚合，每段后用 `WITH <锚>, collect(…) AS …` 物化；聚合后 `ORDER BY` 只用返回的别名；计数用列表推导并显式滤掉 null。段数多或行粒度混合时拆成多条查询。
12. 不用 pattern comprehension，改成 `OPTIONAL MATCH` 加 `collect`，或拆查询。
13. 谓词与 `CASE` 里避免 `IN` 字面量列表。常量多值判断用 `=` 加 `OR`；动态 id 集合的 `IN` 可以保留。
14. 属性值只存当下有效的值，不写备忘与解释性文字。占位文字允许。

## 图的拓扑铁律

写边、建节点之前必读。字段级的契约在本仓的 `schema/`，这里只列跨节点的结构约定。

- Event 的定位边是 `occurs_at → Location`，可以多挂。细化是 `Event ─refines→ SubEvent`，一对多。SubEvent 只挂 `anchored_at → Scene` 与 `appears_as → IllusDesign`，Event 直接挂这两条边是违规。删 Event 连带删它的 SubEvent。时间轴与分节的查询只碰 Event。
- `SubEvent.type` 必填，取 normal、video、comic、narration 之一。非 normal 的拍是过场拍，不写进小说、不占机位，事件级 ink 里只留一行 `cutscene: <类型> // <拍 id>`。
- 建拍的语句必须同时写 `Event.status` 与 `SubEvent.type`。事件一有 SubEvent 就是已细化，此刻起 `Event.status` 是 `0`。两条护栏是建议 Cypher 护栏的 R7 与 R8，规则实体在 `gamebuilder/lint.py`，`suggest_lint.py` 与 Dashboard 的 `cypher_lint.py` 都是壳。
- 事件之间禁建 `evt_relation`，先后由 `Event.start_time` 承载。因果只用 `leads_to`。
- Info 只有一个标签，没有出边，按挂靠边分两类且互斥。固有 Info 挂 `has_info`。事件 Info 挂 `establishes`；成立动作在戏外的改挂 `origin_of`。
- 认知走 `has_cognition`、`about`、`forms`、`source_of` 四条边。来路是 `TOLD` 时必带 `source_of`。`forms` 的锚不得早于事实的成立时刻。参与事件不推导知情。
- 分支事件照常建 Info 与认知。图与周目无关。
- `at` 与 `relation` 的起止时间必填。久远的写哨兵 `开篇前`，持续的写 `至今`；哨兵不参与字符串序的比较，区间查询要特判。
- `Event.condition` 用 `choice:<id>[<n>]` 表达，`|` 表示或。
- 占位节点由 `event-ideator` 与 `event-stager` 建。Character、Location 是裸节点，没有 status；Spot 的 status 只有占位 `0` 与已建模 `11`；其余占位以 status 0 起步。占位人物的细化归 `entity-refiner`。
- priority 决定进不进生产链。Character 取 P0 到 P5，P5 不进。Location 取 P0 到 P3，占位恒为 P3。P5 角色的台词写成代述行。

## 容易踩的坑

- status 为 -1 与 0 都算待推进。查待办时不要写 `status >= 0`。
- 调度只看 status，不看产物文件在不在。-1 必须重新生成并覆盖，不读旧的 prompt 与旧图。
- 判断节点有没有 status 用 `is None`。0 是合法值，真值判断会把它藏起来。
- 边的方向按 Schema，上游指向下游。写反了 MATCH 静默返回空，看起来像节点没建。
- 级联把下游置为 -1，不是 0。
- 进文件名、目录名、运行时键的 id 一律用 hexid。
- `gamebuilder/` 只放给文本、出结构的纯函数，lint 规则、ink 对齐、Schema 表解析都在里面。连图、写文件、业务流程、建议文案与 prompt 都不进它。

## 临时文件

一次性的脚本、批量的 Cypher、任务与中间 JSON 放 Asset 根的 `.tmp/`，用后即删。skill 已有的子目录名与文件名前缀沿用。要长期保留的东西不进 `.tmp/`。

立绘视频的固定工作区在 Asset 的 `.cache/char-stand-video/`，不是临时文件，不得清理。原片的清理入口是 `standing-video-finish` 的 `finish.py clean`。

## ID 约定

节点 id 是雪花算法的 Base62 串，全局唯一，没有前缀。节点的 name 与 title 只用于显示，不锚定任何路径。

- 图内部做 join 与 MERGE 锚，用裸 Base62 id。
- 进文件系统路径、运行时键、manifest 键的，用 hexid，也就是 `to_hexid(id)` 得到的 16 位小写十六进制。

引用已有节点时用名称查出 id，不靠前缀推断。

## 何时用哪个入口

| 要做什么 | 入口 |
|---|---|
| 产出新事件，建故事线或对账，盘点 Info 与认知 | `event-ideator` |
| 把事件细化到机位层 | `event-stager` |
| 严检共识或定稿并写回图 | `suggest-consumer`，执行前必停等用户确认 |
| 走完整条事件链；给角色追接着装或形象版本，给地点追加场景 | `event-design` agent |
| 推进一个角色、一个地点或一个节 | Harness 推进器，`run --only char:<名>`、`scene:<名>`、`section:<id>` |
| 建章与分节 | `chapter-structurer` |
| 跑团、洗稿、拼节 | Harness 的工具，本仓的 skill 只是入口说明 |
| 给已批准的立绘出视频，或批准后抠像装进游戏 | `char-stand-video`，`standing-video-finish` |
| 把一章发布进运行时 | `chapter-publisher` |
| 画平面图，写 Spot 脚本，出背景图 | `scene-planner`，`scene-setter`，`scene-designer`，`scene-layer-designer` |

## 术语

- **三段式**：skill 内部的固定流程，查状态、完成任务、保存结果。
- **纯产出层**：只产文件、不碰图的 skill。
- **保存结果步**：skill 写图与 status 的那一步。
- **执行确认门**：`suggest-consumer` 写回图之前必须停下来，等用户本人明确同意。
- **意图式追加**：人口述一句要新建什么，由 `event-design` 查证后调 skill 建节点。
- **拍**：SubEvent，事件在机位层的一次演出。
- **过场拍**：`type` 不是 normal 的拍。
- **机位**：Scene，背景图按它出。
- **锚点立绘**：每套着装一张平静站姿的立绘，`static=1`，是立绘视频的首帧。
- **代述行**：不出图的角色的台词，写成 `旁白:【角色名】:原话`。
- **占位节点**：先建出来表示缺口、等后续生产填充的节点。
- **stitch**：ink 方言里分支落点的标签。
- **hexid**：节点 id 的 16 位小写十六进制形态，用于一切路径与键。

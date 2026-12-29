---
name: scene-setter
description: |
  为已建模的 Spot 写空间脚本 `<spot>.build.py`（原生 bpy 经 scene_kit 登记——近场物件、楼梯、剪影卡、每个 Scene 的灯与相机），读数自检至多 3 轮，房间太空补常规家具，桌椅板凳的形制与材质跟场所走；写图上 Scene 的 vibe / deco / time_of_day 与 status=11、Spot 的 dsl_path，构图变了把图层置 -1。出图归 scene-layer-designer，本 skill 不出图。
  不画平面图、不改布局（归 scene-planner），不建 Spot、不写 anchored_at（归 event-stager）。墙、地板、天花、门扇由平面图在 build 步自动生成，脚本里不重建。
  在需要给 Spot 建模、给已有 Spot 加 Scene、消化 status 为 0 / -1 的 Scene 占位、房间太空要补家具（轻审驳回说「空」「东西少」，或读数把「家具占画幅」判空）、家具不合这个场所要换（轻审说「椅子不对」「不像酒吧」）、按主审或驳回意见改机位与构图、灯不对（过暗 / 过曝 / 时段）、平面图改过之后对齐脚本时使用。用户只说「这间屋太空」「机位不对」「酒吧里不该是木头椅子」「给卧室加个夜晚机位」也是它。入参是 Spot 的 id / 名（兼容 Location 入参 = 该地点全部 Spot），后面可以跟一句来意或驳回意见。
argument-hint: <spot_id 或 Spot 名（兼容 location_id / Location 名），可跟一句来意>
arguments:
  - spot
allowed-tools: Read, Bash, Write, Edit, AskUserQuestion
---

# 场景陈设（Spot 粒度入口 · 脚本真源）

为一个 Spot 维护空间脚本 `<spot>.build.py`，把它 realizes 的 Scene 写到 status=11。

- **脚本是这个 Spot 的陈设真源**：近场物件、楼梯、剪影卡、每个 Scene 的灯与相机。布局在 `<loc>.svg`（scene-planner 的），墙、地板、天花、门扇、建筑外观件由平面图在 build 步自动派生，脚本里不重建。
- **机位归 Spot，Scene = 这个机位的时段 / 版本变体 = 一组灯 + 它的视觉文字**。脚本里每个 Scene 一个相机对象、一组灯；图上 Scene 的 vibe / deco / time_of_day 由你写。同 Spot 下各 Scene 通常同位，只换灯。
- **本 skill 写四样**：脚本、Scene 的字段与 status、Spot 的 `dsl_path`、构图变了的 `SceneLayer.status=-1`。不建 Spot、不写 `anchored_at`（归 event-stager），不画 svg、不改布局（归 scene-planner——布局不对的驳回意见回给它，它改完交你清单对齐脚本）。
- **所有建模都走这条链**：没有别的建模方式。**出图不归这里**：渲染之后的提示词、图生图由 scene-layer-designer 做。

规程是 [references/build.md](references/build.md)：脚本怎么写（§2）、读数（§4）、命令（§5）、自检循环（§6）、平面图改后对齐（§7）、经验（§8）。开头有目录。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| spot | Spot 节点 ID 或名（全名 `八楼出租屋-卧室`、短名 `卧室`）；也接 Location ID / 名 = 该地点下全部 Spot。后面可以跟一句来意或驳回意见（原话），有就照它分诊 | 必传 |

## 先分诊

| 这次来干什么 | 怎么认出来 | 段 2 走哪几步 | 规程先读 |
|---|---|---|---|
| **新 Spot 建模** | `dsl_path` 空；磁盘上没 `<spot>.build.py` | 2a → 2b → 2c → 2d → 2e | §2–§6，加 furnish / furniture |
| **已有 Spot 加 Scene** | 新 Scene 是占位（0 / -1）或用户点名加；脚本在 | 2a → 2c（灯 + 相机）→ 2e | §2、§4、§6 |
| **补家具** | 来意「空」「东西少」；读数 `empty=1` | 2d → 2e | §6，加 furnish.md |
| **换家具** | 来意「椅子不对」「不像酒吧」「家具不合场所」 | 2d 换 → 2e | §6，加 furniture.md |
| **改构图 / 机位** | 来意点了物件、机位、站位 | 2c 或 2d → 2e | §4、§6 |
| **灯不对** | 来意「太暗」「过曝」「不像晚上」；`RENDER_WARN` | 2c（灯）→ 2e | §2 灯、§4 |
| **平面图改过了** | 来意带这句话，或带 planner 的改动清单 | 2f → 2e | §7、§6 |

对不上就先做 1a–1c 再定。

## 流程（三段式：查状态 → 完成任务 → 保存结果）

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 定位与取依据。

**1a. 定位 Spot 与它的 Scene**（Location 入参 = 该地点全部 Spot，逐个走下面的流程）：

```cypher
MATCH (l:Location)-[:part_of]->(sp:Spot {id: '<输入>'})
RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc,
       sp.id AS spot_id, sp.name AS spot_name, sp.description AS spot_desc, sp.dsl_path AS dsl_path LIMIT 1;
MATCH (l:Location)-[:part_of]->(sp:Spot {name: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, sp.id AS spot_id, sp.name AS spot_name, sp.dsl_path AS dsl_path LIMIT 5;
MATCH (l:Location)-[:part_of]->(sp:Spot) WHERE sp.name ENDS WITH '-<输入>' RETURN l.id AS loc_id, l.name AS loc_name, sp.id AS spot_id, sp.name AS spot_name LIMIT 10;
// Spot 下的 Scene（一行一个）
MATCH (sp:Spot {id: '<spot_id>'})-[:realizes]->(s:Scene)
OPTIONAL MATCH (s)-[:has_layer]->(ly:SceneLayer {layer_type:'background'})
RETURN s.id AS scene_id, s.name AS scene_name, s.status AS status, s.scene_type AS ctype,
       s.time_of_day AS tod, s.vibe AS vibe, s.deco AS deco, ly.status AS layer_status ORDER BY scene_id;
```

Spot 查不到就停下汇报——Spot 由 event-stager 建。**status 10 / 11 的图层不是你的事**（人审），你只会在「构图变了」时把它们置 -1。

**1b. 读交接**：`Location.description`、`Spot.description`（planner 补的，建模依据第一项）、每个 Scene 的 vibe / deco / time_of_day（空的就是 2b 要你写的）；平面图：

```bash
uv run python .claude/scripts/svg_plan.py <loc_id> --json -
```

拿到这个 Spot 房间的 bbox、门窗、层高、分区——它们是你的外壳与贴墙锚点。`--json` 的 z 是 −图纸 y，比对时取负。

**1c. 找脚本、读现状**：`dsl_path` 以 `.build.py` 结尾就用它；为空就按约定路径找磁盘 `07_场景美术/<loc_id>/<spot_id>/<spot_id>.build.py`。磁盘上已有的脚本必须复用——空间只建模一次。生成机上再跑一遍读数：

```bash
uv run python .claude/scripts/blend_run.py status --loc <loc_id>
```

一行一个机位：`gate=` 门禁结论、`render=` 参考图新旧、`layer=` 图层状态、`cover=` 家具占画幅、`empty=1` 房间太空。还没写过脚本时门禁是 `NOCHECK`。

### 2. 完成任务

新 Spot 从零建模的顺序：2a 写 Scene 字段 → 2b 定家具口径、建物件 → 2c 灯与相机 → 2e 读数自检 → 2d 太空就补。已有脚本的 Spot 只走改动涉及的那几步，但 2e 每次都要跑。

**2a. Scene 字段**（status 0 的占位、或字段为空的 Scene）：**先 Read [Scene.md](../../../schema/场景美术/Scene.md)**，字段全集与写法以该表为准。时段自 Event.start_time 推导（该机位挂的拍的时段）；vibe 写这个机位在这个时段的恒定味道；deco 写要给人看的大件与小物——点名的大件 2b 必建几何，小物只写字。构图、光影、配色不写字段。写陈设前看规程 §8 的三条：陈设里写人成图里就有人；写招牌字就有可读的字；时段和氛围句要一致。

**2b. 家具与物件**：接口、坐标、命名、摆放规矩全在规程 §2。先写一句家具口径（坐具是什么、台面是什么、主材主色——依据 Spot.description / Scene.vibe / 已有固定件），再按 [furniture.md](references/furniture.md) 选形制、[furnish.md](references/furnish.md) 配够量。只建不移动的固定大件；可移动小物写进 Scene.deco。复用已有脚本时只追加，物件没有新证据不动。

**2c. 灯与相机**：`K.camera(...)` 一个 Scene 一个，`viewpoint` / `pos` / `look_at` / `fov` / `note`（站在哪、看什么）；`K.lights(...)` 每个 Scene 一组，`tod` 用图上 `Scene.time_of_day`。参考区间见规程 §4，越界的项是 WARN，由你看图裁。眼高跟着主角走：要给人看的是床、沙发这类矮家具，用坐姿或躺姿，或把俯仰加到 13° 上下。室内对话机位自门口斜看，视场 50–60。

**2d. 补家具 / 换家具**：`CHECK_ 画内` 行的「家具占画幅」带「空」字，或驳回说房间空 → 按 [furnish.md](references/furnish.md)：读三个数，定家具口径，照标准配置挑 12–16 件，一条命令跑完，读到 22% 以上就停。驳回说家具不对、不像这个场所 → 按 [furniture.md](references/furniture.md) 换：位置不动，只换部件与材质。

**2e. 读数自检**（写 / 改后必跑，至多 3 轮）：

```bash
uv run python .claude/scripts/blend_run.py build,check,render --loc <loc_id> --scene <scene_id> [--scene …]
uv run python .claude/scripts/blend_run.py all --loc <loc_id>            # 首次建模：全部机位都渲染
```

六步细则在规程 §6：先读数、读数过了才看图；`CHECK_DONE FAIL 0`、`CHECK_LOC` 出房挡门为空、`近处大件` 为空、`坐具桌台` 名字合场所；图先看 `preview.png`。对每个机位写一句「过 / 改」的依据。仍不过的机位挂起，逐个列进汇报。

**2f. 平面图改后对齐**：按规程 §7——先看 `CHECK_LOC`，贴墙件跟墙走，再判家具挡门洞 / 放不下 / 门外窗外变了三类，最后机位对着 Scene 的陈设重定站位、灯跟着房间走。

**主审**（交互式）：把 `plan_cams.png`、`section_L*.png`、`preview.png` 与要出图机位的 `render.png` 交给用户看——构图、机位、立绘三槽是否安全、要给人看的东西在不在对话框和立绘后面。用户点头才进段 3。主审意见（「右边太挤」「视平线低了」）转成脚本改动，重建后再看。无人值守自己看完图、没有 FAIL 就往下。

### 3. 保存结果

**写图纪律**：多条语句用 `;` 分隔、`--multi` 单事务执行——只靠换行分隔时只有首条生效；写后读回核对。

#### Scene 写入（沿用占位的 id；字段按 Scene.md）

status 0 的占位 Scene **用它自己的 id**，不生成新雪花——建新 id 等于重复一个 Scene、占位永远留 0。只有「用户点名加机位」而图上没有占位时才新建（新雪花）。

```cypher
// 占位 Scene：MERGE 锚它的既有 id，只写字段
MATCH (s:Scene {id: '<scene_id>'})
SET s.name = '<Location名-区域[-时段后缀]>', s.scene_type = 'dialogue', s.time_of_day = '...',
    s.vibe = '...', s.deco = '...';
// 新建 Scene（仅用户点名加机位、无占位时）：创建即 status 0，等 2e 过了再写 1
MERGE (s:Scene {id: '<snowflake_id>'}) ON CREATE SET s.status = 0;
MATCH (sp:Spot {id: '<spot_id>'}), (s:Scene {id: '<snowflake_id>'})
MERGE (sp)-[r:realizes]->(s) ON CREATE SET r.sync = false;
MATCH (s:Scene {id: '<snowflake_id>'}) SET s.name = '...', s.scene_type = '...', s.time_of_day = '...', s.vibe = '...', s.deco = '...';
```

#### status=11：只写读数过的机位

```cypher
// 读数过了的 Scene（2e 里给了「过」的）：写 1；挂起的留 0，推进器下轮还会派回来
MATCH (s:Scene) WHERE s.id IN ['<scene_id>', '<scene_id>'] SET s.status = 11;
```

#### Spot 登记 dsl_path

```cypher
MATCH (sp:Spot {id: '<spot_id>'})
SET sp.dsl_path = '07_场景美术/<loc_id>/<spot_id>/<spot_id>.build.py', sp.status = 11;   // Spot 写了 dsl_path 即到位
```

Scene 节点不持有 `dsl_path`。

#### 构图变了就作废

改了脚本的物件、门窗或相机（只改灯不算），段 3 一并做：受影响机位——这个 Spot 下的全部 Scene，加上画面里看得到这里的别的机位——图上 `SceneLayer.status` 是 10 或 11 的背景图层置 -1，汇报里点名。重出图由 scene-layer-designer 做，人重新审。

- **别的机位怎么找**：改前把工作目录的 `check.json` 留一份，改后逐个机位比 `info.items` 里的物件名，变了的都算。
- 图批没批只看图上的 status，没有别的记录——漏了这一步，图上不会自己知道。

```cypher
MATCH (s:Scene)-[:has_layer]->(sl:SceneLayer {layer_type: 'background'})
WHERE s.id IN ['<scene_id>', …] AND (sl.status = 10 OR sl.status = 11)
SET sl.status = -1;
```

#### 验收

- 脚本：`blend_run.py check` 没有 FAIL；`CHECK_LOC` 里没有出房、挡着门洞的物件；脚本里的每个相机与图上 Scene 一一对应；源 Spot 的 `dsl_path` 已登记且以 `.build.py` 结尾。
- Scene：每个新建 Scene 恰好 1 条 realizes 入边；读数过的 `status=11`，挂起的 `status=0`；vibe / deco / time_of_day 非空。
- 3 轮自检修不好的机位逐个挂起，列进汇报。

**汇报写清四样**：复用与新建了哪些 Scene（status=11）、哪些机位挂起及原因、每个机位的读数结论（过，或挂起及问题、试过什么）、作废了哪些图层；布局不对的意见回给 scene-planner 的也要点名。

## 参考

- [references/build.md](references/build.md) — 脚本接口与规矩、开放大场景、读数表、命令、自检循环、平面图改后对齐、经验、用户已裁定、术语
- [references/furnish.md](references/furnish.md) — 房间太空：判定、怎么做才快、摆放套路、按场所的标准配置
- [references/furniture.md](references/furniture.md) — 家具口径怎么定、按场所的默认、名字与部件怎么写、自检
- [场景美术 Schema](../../../schema/场景美术/) — Spot / Scene 节点字段、realizes / has_layer 边
- 场景美术风格（Asset 的 `00_init/美术风格.md`） — 只为认调子；提示词不归这里

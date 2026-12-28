---
name: scene-designer
description: |
  维护一个地点的空间事实，把 Scene 写到 status=1：画 Location 的平面图（svg，布局真源），写 Spot 脚本（原生 bpy 经 scene_kit 登记——近场物件、灯、每个 Scene 一个相机），读数自检，房间太空就补常规家具，桌椅板凳的形制与材质跟场所的氛围走。出图归 scene-layer-designer，本 skill 不出图。
  在需要给某地点画平面图或建模、给已有地点追加机位、消化 status 为 0 / -1 的 Scene 占位、房间太空要补家具（轻审驳回说「空」「东西少」，或读数把「家具占画幅」判空）、家具不合这个场所要换（轻审说「椅子不对」「不像酒吧」，或出图前被拦回）、按主审或驳回意见改机位与构图、平面图改过之后对齐脚本时使用。用户只说「这间屋太空」「机位不对」「酒吧里不该是木头椅子」「给某某画个平面图」也是它，不用非得提「场景设计」。事件归组（把事件归到机位、建 Spot）不归这里，归 event-stager。入参是 Location 或 Spot 的 id / 名，后面可以跟一句来意或驳回意见；scene-design agent 与 Harness 推进器按它派发。
argument-hint: <location_id 或 Location 名（兼容 spot_id/spot 名），可跟一句来意或驳回意见>
arguments:
  - location
allowed-tools: Read, Bash, Write, Edit, AskUserQuestion
---

# 场景设计（Scene · Location 粒度入口）

为一个 Location 维护空间事实，把 Scene 写到 `status=1`。

- **空间事实有两层真源**：Location 的平面图管布局——楼层、房间、门窗，只在这里写一次；Spot 脚本管这个 Spot 的近场物件、灯和相机。
- **Scene 是 Spot 脚本里的一个相机**。图上的 Scene 节点只放叙事文字：时段、氛围、陈设。
- **本 skill 是唯一写入点**，写三样：平面图与脚本、Scene 的内容与 status、Spot 的 `dsl_path`。**不建 Spot、不写 `anchored_at`**——事件归组与 Spot / Scene 占位的创建归 event-stager（交互式与无人值守同）。
- **所有地点都走这条链**：没有别的建模方式。
- **出图不归这里**：渲染、提示词、图生图由 scene-layer-designer 做。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| location | Location 节点 ID 或 Location 名；也接 spot ID / spot 名（全名 `八楼出租屋-卧室`、短名 `卧室`，经 part_of 找到所属 Location）。后面可以跟一句来意或驳回意见（原话），有就照它分诊 | 必传 |

## 先分诊：这次是哪件事

来的活不一样，走的路不一样。对上号之后只读要用的那几节规程；对不上就先做 1a–1c 再定。

| 这次来干什么 | 怎么认出来 | 段 1 查什么 | 段 2 走哪几步 | 段 3 写什么 | 规程先读 |
|---|---|---|---|---|---|
| **新地点建模** | `07_场景美术/<loc>/` 下没有平面图；Scene 是 status 0 的占位，或者还没建 | 1a–1d | 2b → 2c → 2d → 2e → 2f | Scene、`dsl_path` | §1–§7 |
| **已有地点加机位** | 脚本在；新 Scene 是占位（0 / -1）或这次新建 | 1a–1c、1e | 2b → 2c → 2d → 2e | Scene | §3、§5–§7 |
| **补家具** | 入参是 spot；读数 `empty=1`；或驳回意见说房间空、东西少 | 1c、1e | 2f | 受影响图层置 -1 | §3、§6、§7，加 furnish.md |
| **换家具** | 主审或驳回意见说家具不对、不像这个场所（「椅子不对」「这不是酒吧该有的凳子」）；入参带一句「家具不合场所」；画内家具的名字放到哪个场所都一样（椅子、木靠背椅） | 1c、1e | 2d 换家具 → 2e | 受影响图层置 -1 | §3、§7，加 furniture.md |
| **改构图** | 主审或驳回意见点了物件、机位 | 1c、1e | 2c 或 2d 改 → 2e | 受影响图层置 -1 | §3、§5、§7 |
| **平面图改过了** | 入参带这句话 | 1d、1e | 2d 对齐脚本 → 2e | 受影响图层置 -1 | §8、§7 |

两种跑法，只差三处：

| | 交互式 | 无人值守 |
|---|---|---|
| 怎么认 | 用户直呼，或会话另一端有人 | Harness 推进器以无头会话拉起，系统提示词注明「无人值守」 |
| 新建 Location（1f） | 照做（与调用方确认） | 跳过，写进汇报 |
| 主审 | 诊断图交给用户看，点头才进段 3 | 跳过：自己看完图、没有 FAIL 就往下 |
| 读数自检、补家具、换家具、写图 | 一样 | 一样 |

两种跑法都不归组事件、不建 Spot：事件归组与 Spot / Scene 占位的创建归 `event-stager`，这里只消化已经存在的 Scene 占位（交互式用户点名「加机位」时可为既有 Spot 新建 Scene，见 2b）。

## 流程（三段式：查状态 → 完成任务 → 保存结果）

规程是 [references/blend-build-v2.md](references/blend-build-v2.md)：怎么画（§2）、怎么写脚本（§3）、读数（§5）、命令（§6）、自检循环（§7），开头有目录。

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 定位与取决策依据。

**1a. 定位 Location**（按优先级依次试，命中即止；spot 入参先解析成所属 Location）。入参先拆开：第一个空格前是 Location / Spot 的 id 或名（下文的 `<输入>`），后面跟的来意或驳回意见拿去分诊，不进查询：

```cypher
// ① 按 Location ID
MATCH (l:Location {id: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 1;
// ② 按 Location 名
MATCH (l:Location {name: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 5;
// ③ spot 入参兜底：按 spot ID / 全名 / 短名后缀定位 spot，经 part_of 取所属 Location（短名可能重名，都列出来）
MATCH (l:Location)-[:part_of]->(sp:Spot {id: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 1;
MATCH (l:Location)-[:part_of]->(sp:Spot {name: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 5;
MATCH (l:Location)-[:part_of]->(sp:Spot) WHERE sp.name ENDS WITH '-<输入>'
RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 10;
```

**1b. 图上的既有结构**：

```cypher
// ① 既有 Spot 与 Scene：一行一个 Scene（没有 Scene 的 Spot 也占一行，scene 各列为 null）
MATCH (l:Location {id: '<loc_id>'})-[:part_of]->(sp:Spot)
OPTIONAL MATCH (sp)-[:realizes]->(s:Scene)
RETURN sp.id AS spot_id, sp.name AS spot_name, sp.description AS spot_desc, sp.dsl_path AS dsl_path,
       s.id AS scene_id, s.name AS scene_name, s.status AS scene_status, s.time_of_day AS tod,
       s.vibe AS vibe, s.deco AS deco
ORDER BY spot_id, scene_id LIMIT 200;

// ② 各 Scene 挂了哪些拍（需求上下文：这个机位为谁而设；只读，不据此归组或改挂）
MATCH (l:Location {id: '<loc_id>'})-[:part_of]->(sp:Spot)-[:realizes]->(s:Scene)
OPTIONAL MATCH (sub:SubEvent)-[a:anchored_at]->(s)
WITH s, collect(sub.title) AS subs, collect(a.detail) AS details
RETURN s.name AS scene, subs, [d IN details WHERE d IS NOT NULL | d] AS details
ORDER BY scene LIMIT 200;
```

**1c. 找脚本**：1b① 的 `dsl_path` 以 `.build.py` 结尾就用它；为空就按约定路径找磁盘 `07_场景美术/<loc_id>/<spot_id>/<spot_id>.build.py`（目录名与文件名都是节点 id）。磁盘上已有的脚本必须复用——空间只建模一次。

**1d. 找平面图**：`ls 07_场景美术/<loc_id>/`。`<loc_id>.svg` 是布局真源：往里加区域、门窗可以，已有房间的布局没有新证据不动。

**1e. 读现状**（Blender 侧，图上没有）：

```bash
D:/python/python.exe .claude/scripts/blend_run.py status --loc <loc_id>
```

一行一个机位：`gate=` 门禁结论、`render=` 参考图新旧、`layer=` 图层状态、`cover=` 家具占画幅、`empty=1` 房间太空。还没写过脚本的地点门禁是 `NOCHECK`；地点下面一个 Scene 都没有时这条命令直接退出，照常往下走。

**1f. Location 不存在时**：与调用方确认后只新建 Location，不连带建 Spot——Spot 由 event-stager 建占位。无人值守时不新建，写进汇报。

```cypher
MERGE (l:Location {name: '<Location名>'})
  ON CREATE SET l.id = '<snowflake>', l.description = '...';
```

### 2. 完成任务

新地点从零建模的顺序：2b 给 Scene 补字段 → 2c 定机位 → 2d 画平面图、写脚本 → 2e 读数自检 → 2f 太空就补家具 → 段 3 写图。已有脚本的地点只走其中改动涉及的那几步，但 2e 每次都要跑。

**2a. 事件归组：不在本 skill。** 入参地点下若有未归组 / 未细化的事件，只在汇报里列出并指向 event-design（event-stager 拆拍时建 Spot / Scene 占位并锚 `anchored_at`），不归组、不建 Spot、不改挂。平面图上「有事件、没 Spot」的房间画成占位房间（W06，预期态）。

**2b. Scene 复用 / 新建 / 补全**（按每个 Spot 决定）：

- **已有 Scene 覆盖了需求与时间窗** → 复用（幂等）。看 Scene 的版本语义（时段、氛围）是否覆盖需求，不为已有覆盖重复建 Scene。
- **status 0 的占位** → 字段照下面的依据写全。**status -1** → 重新生成并覆盖，不因字段已有值而跳过。
- **Spot 下有 Scene 占位（stager 建的）** → 消化它：Spot 提供空间语义，Scene 只补视觉维度。
- **Spot 没有 Scene** → 不建，记「暂不出图」；哪个事件用到由 stager 建占位。交互式用户点名「给这个 spot 加机位」时才新建 Scene realize 之（同一物理空间的叙事细分优先同 Spot 多 Scene；拆 zone Spot 意味着新物理空间、新脚本，确有必要才拆——拆 zone 归 stager 建占位）。
- **整点 zone 有 Scene 占位** → 消化整点 Scene（name = Location 名）。
- **时间窗版本**（更新设备前 / 后、有赛 / 空场）→ 同一 Spot 下多个 Scene，版本语义写在 Scene 名与字段里，不另建 Spot。

对要写字段的 Scene，**先 Read [Scene.md](../../../00_init/Schema/场景美术/Scene.md)**：字段全集、类型与写法以该表为准，不凭记忆写。时段自 Event.start_time 推导。

- **构图、光影、配色不写字段**：构图由相机数值保证（2c），光影由脚本的灯承载，配色归美术风格.md。
- **调性 / 陈设类字段各管什么**，以 [场景美术 Schema](../../../00_init/Schema/场景美术/) 字段表的说明列为准，撰写总则见 [Schema总览.md](../../../00_init/Schema总览.md)。
- **写陈设前看规程 §9 的三条经验**：陈设里写人，成图里就有人；写招牌字，成图里就有可读的字；时段和氛围句要一致。

**2c. 机位决策**（新建 Scene 时显式决定）：为每个新建 Scene 在 Spot 脚本里定一个相机——`viewpoint`（站 / 坐 / 躺）、`pos`、`look_at`、`fov`、`note`（站在哪、看什么）。机位即构图：「机位后退、家具沿墙、中下部留空」由相机数值保证。参考区间见规程 §5，越界的项是 WARN 读数，由你看图裁。

- **眼高跟着主角走**：要给人看的是床、沙发这类贴地的矮家具，用坐姿或躺姿，或者把俯仰加到 13° 上下，否则它们整个落在对话框后面。
- **室内对话机位**自门口斜看，视场 50–60。
- 机位落在平面图上的位置看 `plan_cams.png`，构图看总览 `preview.png`。

**2d. 画平面图、写 Spot 脚本**

> 画法在规程 §2，接口在 §3，写之前读。墙、地板、天花、门扇由平面图生成，不手摆。

- **两层真源**：`07_场景美术/<loc_id>/<loc_id>.svg` 管布局，多个楼层并排画在同一张图里；`07_场景美术/<loc_id>/<spot_id>/<spot_id>.build.py` 管这个 Spot 的近场物件、楼梯、剪影卡与每个 Scene 的灯和相机。
- **首个 Spot 建模时一并画平面图**，之后往里加区域、门窗。室外场地与开放场景的画法见规程 §2。画完或挪完房间跑一次 `D:/python/python.exe .claude/scripts/svg_plan.py <loc_id> --fit-viewbox`；解析报警除 W06 外清零才算画完（W06 列的是占位房间）。
- **开放大场景**（江边、桥上、山顶、场馆外）：按规程 §3 末尾那一节做——机位朝开阔的方向看，栏杆透空、让落差露出来，水面、对岸楼群、桥塔、货船这些远景都建成有名字的登记件，氛围与陈设写画面和尺度；剪影卡只给天色和雾。
- **复用已有脚本**：只追加新 Scene 的灯与相机；物件没有新的事件证据不动。
- **新写脚本**：建模依据 = Spot.description、Location.description、Scene.deco 里登记的陈设、同 Location 已有脚本。证据不足的物件不建几何，写进 Scene.deco；只建不移动的固定大件，可移动小物与杂物堆的表现写进 Scene.deco。
- **家具跟氛围走、配够量**：桌椅板凳的形制、材质、颜色按这个场所定——动笔前先写一句家具口径，物件名写到形制和材质（「铁脚皮面椅」「电竞椅」，不写「椅子」「木靠背椅」），名字原样进提示词，写错了重出多少次图都一样。按场所的默认、怎么落到部件上见 [references/furniture.md](references/furniture.md)；怎么拼见规程 §3；固定件按房间大小配够，补什么见 [references/furnish.md](references/furnish.md)。**换家具**时位置不动，只换部件与材质，家具占画幅基本不变，换完照常走 2e。
- **平面图改过之后**（房间放大、挪位置、补门窗）：脚本里的物件、灯、相机不会自己跟上，也没有东西会自动报。锚点是平面图，不为迁就脚本改图。重跑 `build,check,plan,section`，先看 `CHECK_LOC`，再按规程 §8 对齐。
- **Scene 就是相机加一组灯**：`K.camera(...)` 一个 Scene 一个相机，来自 2c；`K.lights(...)` 每个 Scene 一组，`tod` 用图上 `Scene.time_of_day`。
- **文字归图**：叙事文字只写图上的 Scene 节点，字段以 Schema 字段表为准，表外不加；平面图和脚本只存空间事实。

**2e. 读数自检**（写 / 改后必跑，至多 3 轮）

```bash
# 一轮一条命令：组装、读数、只渲染要看的机位。小地点十秒上下。不带 i2i 步，不花钱
D:/python/python.exe .claude/scripts/blend_run.py build,check,render --loc <loc_id> --scene <scene_id> [--scene …]
D:/python/python.exe .claude/scripts/blend_run.py plan,section --loc <loc_id>   # 平面图叠机位、剖面图：要看时再出
D:/python/python.exe .claude/scripts/blend_run.py all --loc <loc_id>            # 首次建模：全部机位都渲染，另出提示词
```

blend 与诊断图在工作目录 `.tmp/scene-bg/<loc_id>/`，每次运行重画，不入库。

每轮**先读数，读数过了才看图**。六步的细则在规程 §7，这里是顺序：

1. `CHECK_DONE … FAIL 0`。FAIL 是执行类的错（相机跑不出来、没相机、渲染尺寸），必须修。
2. `CHECK_LOC`：出房、挡门必须是空的。
3. 每个机位的 `CHECK_ 物件` 行：`近处大件` 是空的；`悬空` 里只剩挂墙挂顶的东西。`CHECK_ 画内 … 家具占画幅X% 空`：带「空」字的是房间太空，走 2f。
4. 新写了或换了家具的那一轮，扫一眼 `CHECK_ 坐具桌台` 行：有放到哪个场所都一样的名字、名字或材质跟这个场所打架的，按 [references/furniture.md](references/furniture.md) 换。
5. 其余 WARN 里该动手的：对话线、立绘安全区、相机出房或藏在门扇里、参考图过暗过曝、平面图改后脚本对不上。
6. 图只看要出图的机位：先看工作目录的 `preview.png`，要看得细再看 `render.png`，怀疑机位站错了才看 `plan_cams.png`。

对每个机位写一句「过 / 改」的依据。布局归 svg，物件、灯、相机归 Spot 脚本；一个地点的相机共享几何，改完对全部相机重跑。**一轮做对**：把这一轮读数里的问题一次改完再重跑——慢的是每轮的读和想，不是命令。至多 3 轮，仍不过的机位挂起，逐个列进汇报（机位、问题、试过什么）。

**2f. 房间太空：补常规家具**。`CHECK_ 画内` 行的 `家具占画幅` 带「空」字（20 m² 以上的室内，不到 22%），或轻审驳回说房间空、东西少：调机位、改提示词都没用——参考图没变，重出还是空的。对路的修法是给 Spot 脚本补常规家具，照 [references/furnish.md](references/furnish.md) 做：读三个数，先定家具口径，照标准配置挑 12–16 件，按摆放套路一次写完，一条命令跑完，读到 22% 以上就停（至多 3 轮，每轮十秒上下）。这种活主会话直接做，不派子代理——它冷启动读规程、读任务，一个房间近 20 分钟。

**主审**（交互式）：把工作目录里的 `plan_cams.png`、`section_L*.png`、`preview.png` 与要出图的机位的 `render.png` 交给用户看——布局对不对、构图、机位、立绘三槽是否安全、要给人看的东西在不在对话框和立绘的后面。用户点头才进段 3。主审意见（「右边太挤」「卧室该在门厅左边」「视平线低了」）转成 svg 或脚本改动，重建后再看。

### 3. 保存结果

级联：realizes / anchored_at 的 sync 恒 false，Location、Spot 的属性变更不作废 Scene。Scene 是 SceneLayer 的 has_layer（sync=true）上游，Scene 属性被编辑时图层照常重置。

**写图纪律**：多条语句用 `;` 分隔、`--multi` 单事务执行——只靠换行分隔时只有首条生效，退出码还是 0；写后读回核对。

#### Spot 不由本 skill 建

Spot 节点与 `part_of`、`anchored_at` 归 event-stager（占位随拆拍建好）。本 skill 对 Spot 只写一个字段：`dsl_path`（见下）。画平面图时房间 `data-spot` 填 stager 建的 Spot id；还没 Spot 的房间画成占位房间，不建节点。

#### Scene 写入（MERGE 节点 + realizes 边，status=1）

字段名以 [Scene.md](../../../00_init/Schema/场景美术/Scene.md) 为准，SET 清单对照该表生成，表外不写。

```cypher
MERGE (s:Scene {id: '<snowflake_id>'})
  ON CREATE SET s.status = 0;
MATCH (sp:Spot {id: '<spot_id>'}), (s:Scene {id: '<snowflake_id>'})
MERGE (sp)-[r:realizes]->(s) ON CREATE SET r.sync = false;
MATCH (s:Scene {id: '<snowflake_id>'})
SET s.name = '<Location名-区域>',
    s.scene_type = '...', s.time_of_day = '...',
    s.vibe = '...', s.deco = '...',
    s.status = 1;
// Spot 登记 dsl_path：指向 Spot 的脚本，以 .build.py 结尾走 Blender 链；目录名与文件名都是节点 id
MATCH (sp:Spot {id: '<spot_id>'})
SET sp.dsl_path = '07_场景美术/<loc_id>/<spot_id>/<spot_id>.build.py';
```

- 新建 Scene 创建即 `status = 1`（已完成，无审批）。
- realizes 重建时先清后建（幂等：先 DELETE 本 Spot 到该 Scene 的 realizes，再 MERGE）。Scene 节点不删，层链由 scene-layer-designer 管理。
- Scene 节点不持有 `dsl_path`。

#### 构图变了就作废

改了已有脚本的物件、门窗或相机，或改了平面图里这个 Spot 的房间，段 3 一并做：受影响的 Scene——这个 Spot 下的全部 Scene，加上画面里看得到这里的别的机位——图上 `SceneLayer.status` 是 10 或 11 的背景图层置 -1，汇报里点名。重出图由 scene-layer-designer 做，人重新审。

- **别的机位怎么找**：改前把工作目录的 `check.json` 留一份，改后逐个机位比 `info.items` 里的物件名，变了的都算。
- **只改灯不算**：已批的不动，成图要不要重出由人定。
- 图批没批只看图上的 status，没有别的记录——漏了这一步，图上不会自己知道。

```cypher
// 构图变了：受影响机位的图层作废重做（待审的与已批的都置 -1，逐个点名写）
MATCH (s:Scene {id: '<scene_id>'})-[:has_layer]->(sl:SceneLayer {layer_type: 'background'})
WHERE sl.status = 10 OR sl.status = 11
SET sl.status = -1;
```

#### 验收

- Spot：本 Location 下每个 Spot 要么已登记 `dsl_path`（建模过），要么在汇报里列「暂不出图」；未归组 / 未细化的事件（若有）只列出并指向 event-design，不归组。
- Scene：每个新建 Scene 恰好 1 条 realizes 入边；realize 整点 zone 的 Scene 是整点 Scene（name = Location 名）。
- 脚本：`blend_run.py check` 没有 FAIL；`CHECK_LOC` 里没有出房、挡着门洞的物件；脚本里的每个相机与图上 Scene 一一对应；源 Spot 的 `dsl_path` 已登记且以 `.build.py` 结尾。
- 3 轮自检修不好的机位逐个挂起，列进汇报。

汇报写清四样：复用与新建了哪些 Scene（status=1）、哪些 zone 暂不出图、每个机位的读数结论（过，或挂起及原因）、要交给 event-design 的未归组事件（若有）；作废了哪些图层也点名。

## 参考文档

- [平面图与登记层速查 v2](references/blend-build-v2.md) — 整条链、svg 画法、`scene_kit` 接口、开放大场景的机位与远景、外壳规则、读数表、命令、自检循环、用户已裁定、术语。开头有目录，按分诊表读那几节
- [房间太空：补常规家具](references/furnish.md) — 判定、怎么做才快、摆放套路、按场所的标准配置
- [家具：形制、材质、颜色跟氛围走](references/furniture.md) — 家具口径怎么定、按场所的默认、名字与部件怎么写、自检
- [场景美术 Schema](../../../00_init/Schema/场景美术/) — Location / Spot / Scene 节点字段、anchored_at / part_of / realizes 边、scene_type 与所需图层
- [剧情 Schema](../../../00_init/Schema/剧情/) — Event 节点、occurs_at / involved 边
- [场景美术风格](../../../00_init/美术风格.md) — 渲染与色彩基调、提示词硬约束（风格收尾串）

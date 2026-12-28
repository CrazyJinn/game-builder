---
name: scene-layer-designer
description: |
  推进 SceneLayer 图节点（场景背景图）：渲染参考图 → 脚本拼提示词 → 以参考图图生图 → 成图自查 → 写 status=10 待审。走 Blender 链，渲染、提示词、出图都由 `.claude/scripts/blend_run.py` 做，本 skill 只跑驱动、读读数、看成图、写图。
  在需要给某个机位出背景图、推进或重做 SceneLayer 节点（没有图层节点，或 status 为 0 / -1），以及背景图在 dashboard 被驳回、因构图变了被作废而要重出时使用——用户说「出背景图」「重出这张背景」「这个场景缺图」也是它。本 skill 不改平面图与 Spot 脚本、不审批：房间太空、家具不合场所、门禁 FAIL 都回去找 scene-designer。由 scene-design agent 编排触发（通常一次一个机位），也可用户直触。
argument-hint: <scene_id>
arguments:
  - scene_id
allowed-tools: Read, Bash, Write, Edit
---

# 场景图层（SceneLayer）

为一个 Scene 出背景图，把它的 background 图层写到 `status=10`（待审）。图层组合由 Scene.scene_type 决定。

本 skill 是 SceneLayer status 的唯一写入点。Blender 链上渲染、提示词、出图都由 `.claude/scripts/blend_run.py` 做——提示词由脚本拼，不经 LLM；出图那一步它调 `infra-image-generator` 的脚本。

**本 skill 不改平面图，也不改 Spot 脚本。** 脚本是空间事实的真源：脚本报错、没相机、渲染尺寸不对、房间太空、家具不合场所，都回去找 scene-designer。读数怎么读、自检循环怎么做，见 [scene-designer 的规程](../scene-designer/references/blend-build-v2.md) §5、§7。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| scene_id | 场景节点 ID（图上 `n.id`，hexid 形态） | 必传 |

## 先看图层在哪个状态

| 图层现状 | 怎么办 |
|---|---|
| 没有图层节点，或 status 0 | 生成 |
| status -1：被驳回，或构图变了被 scene-designer 作废 | 重新生成并覆盖。旧产物必须盖掉：不因文件已存在而跳过，也不读旧 prompt、旧图 |
| status 10 / 11 | 待审或已批。这个机位不该被派到这里，驱动也不让重出已批的图。停下汇报 |
| 派你来的人带了驳回意见，说的是房间空、东西少 | 不是出图的活，按前置门的 `empty=1` 办 |
| 派你来的人带了驳回意见，说的是家具不对（椅子、桌子的种类或材质不是这个场所该有的） | 也是脚本的活，重出没用：按 2.1 出图前那一眼办 |

## 流程（三段式：查状态 → 完成任务 → 保存结果）

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查上游 Location / Scene 与已有图层：

```cypher
MATCH (l:Location)-[:part_of]->(sp:Spot)-[:realizes]->(s:Scene {id: '<scene_id>'})
OPTIONAL MATCH (s)-[:has_layer]->(sl:SceneLayer)
WITH l, sp, s, collect(sl) AS layers
RETURN l, sp, s, layers;
```

- **前驱校验**：`s.status >= 1`，Scene 已由 scene-designer 设计；否则停下，提示先推进场景设计。
- **所需图层**：按 scene_type 查映射表，以 [场景美术/边.md](../../../00_init/Schema/场景美术/边.md)「scene_type 与所需图层」为准。当前只实现 `background`：命中 floor / decor / mask 时在汇报里说明并跳过，不生成产物、不建节点。
- **目标图层**：对比所需图层与已有图层，按上面的状态表定起点；缺的 layer_type 生成新 snowflake id：
  ```bash
  python "${CLAUDE_SKILL_DIR}/../../scripts/snowflake_base62.py" -n <缺几个> -q
  ```
- 记下 `l.id` / `sp.id` / `s.id`：产物路径段用它们，图上 `n.id` 就是 hexid；name 仅展示，目录不锚 name。
- **分流看源 Spot 的 `sp.dsl_path`**（Scene 节点不持有它）：以 `.build.py` 结尾走 Blender 链，是下文的主流程；为空走模式 A——没建模的 Spot 的回退面，见 [references/mode-a.md](references/mode-a.md)。

Spot 的 name / kind / description 是空间语义来源；Scene 的 vibe / deco / time_of_day 由 `blend_run.py` 自己查图取用，不用手传。

#### 前置门（Blender 链，出图前必跑）

```bash
D:/python/python.exe ${CLAUDE_SKILL_DIR}/../../scripts/blend_run.py status --loc <l.id>
```

在输出里找本机位那一行 `STATUS <scene_id> <名> gate=… render=… layer=… spot=<sp.id>`：

| 字段 | 取值 | 怎么办 |
|---|---|---|
| `empty` | `1` | 房间太空：20 m² 以上的室内，参考图里家具占画幅不到 22%，出图也填不满。**停下，返回 `ENRICH_NEEDED <sp.id>`**——由 scene-design agent 先派 scene-designer 补常规家具，再回来出图。不改脚本、不出图、不写图 |
| `gate` | `FAIL` | 执行类的错挡住这个机位（相机跑不出来、脚本里没相机、渲染尺寸不对）。停下，把它的 `CHECK_ FAIL` 行原样写进汇报，回去找 scene-designer 修脚本。WARN 不挡出图，由 scene-designer 看图裁 |
| `gate` | `NOCHECK` | 还没跑过门禁，或 `render` 是 `missing` / `stale`：先跑 2.1 的 `all` |
| `layer` | `10` / `11` | 待审或已批。这个机位不该被派到，驱动也不让重出（见 2.3）。图批没批只看这个 status |

Windows 上用 `D:/python/python.exe`：PATH 上的 `python` 是 Dashboard 的虚拟环境，没有 requests、numpy、PIL。别的系统用带这几样的 `python3`。

### 2. 完成任务

#### 2.1 渲染与提示词

```bash
D:/python/python.exe ${CLAUDE_SKILL_DIR}/../../scripts/blend_run.py all --loc <l.id> --scene <s.id>     # build → check → plan → section → render（只渲染本机位）→ prompt，不花钱
```

组装、读数、平面图叠机位、剖面图、渲染、提示词一次跑完。产物目录是 `07_场景美术/<l.id>/<sp.id>/<s.id>/background/`，诊断图与总览在工作目录 `.tmp/scene-bg/<l.id>/`。读输出：

- `CHECK_DONE … FAIL 0`：继续。有 FAIL 时挑出本机位的 `CHECK_ FAIL` 行——是本机位就停下汇报，不是本机位的不影响。WARN 不挡出图。
- `RENDER_WARN … 参考图过暗 / 过曝`：这个机位的参考图给图生图留不下结构，回去找 scene-designer 加灯或压灯。本 skill 不改脚本。
- `RENDER_ERROR`：这个机位没有相机，回去找 scene-designer。
- `CHECK_ 画内 … 家具占画幅X% 空`：带「空」字的是房间太空（前置门的 `empty=1`），按那一行办，不出图。室外机位另有 `CHECK_ 外观件 画内N [外墙, 屋檐, …]`，提示词里会点名它们，建筑才读得出来；门脸是贴片的地点这一行是空的或只有雨棚，照常出。
- 同地点别的机位已有图（10 / 11）而 `render=stale`：不要重渲它们——重渲会让那些机位的参考图和已出的成图对不上。`all` 带 `--scene <s.id>`，只渲染本机位。
- `PROMPT_OK <s.id>`：提示词已落 `prompt.md`。`PROMPT_SKIP` 说明这个图层已是 10 / 11（那张图审过或待审），本 skill 不会被派到这种状态；遇到了就停下汇报。
- **出图前扫一眼 `CHECK_ 坐具桌台` 行**（上面 `all` 的输出里，点名画内的坐具与桌台；没有这一行就跳过）：名字放到哪个场所都一样（椅子、木靠背椅），或者名字、材质明显不是这个场所会有的（酒馆里的「木靠背椅[原木]」）。这是脚本里写错的，色块对照原样带着它，出图模型照着画，出图改不了。**停下，返回 `STYLE_NEEDED <sp.id>`**——由 scene-design agent 先派 scene-designer 换家具，再回来出图；不出图、不写图。这个场所该有什么样的家具对照 [furniture.md](../scene-designer/references/furniture.md)；拿不准的照常出，写进汇报。

#### 2.2 主审（交互式直呼时）

把工作目录里的总览 `preview.png`（叠了界面区）与这个机位的 `render.png` 交给用户看——构图、机位、立绘三槽是否安全、要给人看的东西在不在对话框和立绘的后面。**用户点头才出图**。主审意见（「右边太挤」「视平线低了」）属于平面图或空间脚本，转回 scene-designer 改，本 skill 不改脚本。

无人值守（推进器运行内）时跳过主审，没有 FAIL 就出图。

#### 2.3 出图（付费，只有这一步花钱）

交互式直呼：用户看过参考图点头之后才出。无人值守：推进器运行内的出图自动出，不加付费闸。

```bash
D:/python/python.exe ${CLAUDE_SKILL_DIR}/../../scripts/blend_run.py i2i --loc <l.id> --scene <s.id> --yes
```

以 `render.png` 为参考、`prompt.md` 为提示词出成图 `background.png`。出图只走这一条命令（它内部调 `infra-image-generator` 的 `ofoxai_api.py`，一张参考图、1536×1024），不绕过它手调接口。读输出：

- `I2I_OK`：成图落盘，进 2.4。
- `I2I_PLAN`：没有真出图——不带 `--yes` 是 dry-run，或环境变量 `SCENE_BG_NO_I2I=1` 关着出图。不写图、不建节点，汇报「出图被挡住（dry-run）」。
- `I2I_SKIP`：图层已批准（11），驱动不让重出。停下汇报，自己不加 `--force`。
- `I2I_ERROR`：出图失败。不写图，由调用方决定重试还是报告。

**成图是原地覆盖的。** 图层已是已批准（11）的机位不要重出：那等于换掉人批过的图。图层待审（10）的机位重出之后，在汇报里点名重出了哪些机位，请轻审的人刷新页面再看——dashboard 的图片地址带文件改动时间并缓存一年，页面加载之后才被覆盖的图不会更新，人照着旧图点批准，批准却落在磁盘上的新图上。

#### 2.4 成图自查

出图后先自查，再进段 3。每张成图对着 `render.png` 看四样：

1. 大件还在参考图的位置上，是那一种家具。
2. 夜景仍是夜。
3. 图上没有文字。
4. 立绘三槽带里没有多出大件。三槽带是画面横向 10–90% 的左、中、右三槽，位置见工作目录里总览图上叠的界面区；dashboard 的节点卡与审阅页上，成图和参考图都叠着界面区，轻审看的就是那个。

构图漂了、家具画错了种类的，写进汇报交轻审裁，不自行重出——每重出一张都花钱。家具本身不合这个场所（酒馆里一把木头餐椅）是脚本里就写错的：写进汇报，注明要回 scene-designer 换家具，重出多少次都一样。机位多的时候（十张以上）核对可以交子代理，一次只开一个；标准写成文件给它，标出来的和它拿不准的自己复核后再定，子代理的结论会连带它的误判一起报回来。

有两样会照常出现，不算出图失败：

- 陈设行里写了游人、顾客的机位，成图里有人群，风格收尾串里的「无角色」压不住。
- 模型会自己补远景与地面材质，陈设点到而参考图里没有的大件会自己长出来。

提示词里的软装句是让出图模型按场所补小件：室内补在空墙、地面、天花上（挂画、踢脚线、地毯、灯具、绿植）；室外机位补在地面、水面、天空上，并把只有轮廓的远景（对岸楼群、山影）画细，越远越淡。成图里多出这些是预期的。它补了高大的物件，把参考图里空着的通道填上了，或者把一公里外的对岸画得近在眼前，才算问题，写进汇报。

### 3. 保存结果（校验产物 → 写图 → 读回）

**先读字段表**：Read [SceneLayer.md](../../../00_init/Schema/场景美术/SceneLayer.md)，字段全集以该表为准，不凭记忆写。

**先校验产物**：`background.png` 在、能打开、1536×1024。不在或打不开就不写图——图与文件系统不能漂移：

```bash
D:/python/python.exe -c "from PIL import Image; im = Image.open(r'07_场景美术/<l.id>/<sp.id>/<s.id>/background/background.png'); print(im.size)"
```

`prompt.md` 与 `background.png` 都在 `07_场景美术/<l.id>/<sp.id>/<s.id>/background/`，同层配对。对每个 background 图层一次性写入（节点不存在则兜底创建）：

```cypher
// 兜底建节点 + 边（ON CREATE 仅初始化，不覆盖已推进的 status）
MERGE (sl:SceneLayer {id: '<layer_id>'})
  ON CREATE SET sl.status = 0, sl.layer_type = 'background';
MATCH (s:Scene {id: '<scene_id>'}), (sl:SceneLayer {id: '<layer_id>'})
MERGE (s)-[r:has_layer]->(sl) SET r.sync = true;
// 写产物 + 推进 status
MATCH (sl:SceneLayer {id: '<layer_id>'})
SET sl.name = '<scene_name>-背景',   // ← SET 字段清单以 00_init/Schema/场景美术/SceneLayer.md 字段表为准，表外不加
    sl.prompt_path = '<PROMPT_PATH>',
    sl.image_path  = '<IMAGE_PATH>',
    sl.status = 10;                      // 图片完成即待审（直写，不经 submit）
```

- status 固定写 `10`（待审，等 dashboard 审批）。SceneLayer 是终端节点，无下游。
- 批准只看图上的 status。之后有人改了这个机位的构图（物件、门窗、相机），由 scene-designer 把它置 -1 重出；只改灯不算。
- 一次写多个图层：已有图层一条 `MATCH … SET`，没有节点的三条（建节点、连 `has_layer` 边、写字段）。语句之间用 `;` 分隔，`--multi` 单事务执行——只靠换行分隔时只有首条生效，退出码还是 0。路径与名字从图上的 Scene 取，不手抄。写后读回，核对条数等于这次出图的机位数。驱动 `i2i` 自己不写图。

## 参考文档

- [scene-designer 的规程](../scene-designer/references/blend-build-v2.md) — 整条链、命令、读数表、自检循环与术语（开头有目录）
- [家具：形制、材质、颜色跟氛围走](../scene-designer/references/furniture.md) — 出图前核对色块对照里的家具合不合这个场所
- [模式 A：没建模的 Spot](references/mode-a.md) — 源 Spot 的 `dsl_path` 为空时的自由文本链
- [场景美术 Schema](../../../00_init/Schema/场景美术/) — Scene / SceneLayer 字段、挂 Spot 的 dsl_path 契约、scene_type 与所需图层
- 图片生成：[infra-image-generator](../infra-image-generator/SKILL.md)（经 `blend_run.py i2i` 调用）
- id 锚定与 hexid：[snowflake_base62.py](../../../.claude/scripts/snowflake_base62.py)（`-x` 转换）+ [Schema总览](../../../00_init/Schema总览.md) 的 ID 规则节

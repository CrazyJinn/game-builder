---
name: char-illus-designer
description: |
  推进 IllusDesign 图节点（着装立绘设计图：提示词组装 + 图生图 + 产物写入，每组 (DesignSheet, CostumeStyle) 一个），
  并给这套着装建锚点占位（平静站姿立绘节点 static=1，立绘视频的首帧；本 skill 只建占位，不出锚点图）。
  传 char_id（可加 design_sheet）推进该角色的设计图（status∈{0,-1} 的出图并置 10；10 / 11 的不动），
  保存结果之后给每套着装 ensure 锚点占位；设计图重出的把锚点一起 reset。
  每套着装 1 张付费出图（立绘设计图）；锚点图归 char-stand-designer 出。在需要生成立绘设计图、或 IllusDesign 节点 status∈{0,-1} 需推进时使用。
argument-hint: <char_id> [design_sheet]
arguments:
  - char_id: 角色 ID（snowflake Base62）
  - design_sheet: 指定 DesignSheet 节点 ID，只推进该版本；多版本形象角色建议总传（控出图成本、占位认领也需要）
allowed-tools: Read, Bash, Write, Edit
---

> **status=-1 = 作废重做**：当 IllusDesign 被 sync 级联重置为 `status=-1` 时，即使 `prompt_path`/`image_path` 已存在，也**必须重新生成并覆盖**。`-1` 与 `0` 都视为"需生成"起点；`-1` 明确表示有旧产物要覆盖，**禁止因文件已存在而跳过**。

# 立绘设计图（IllusDesign）+ 锚点占位

角色穿着特定着装的三视图设计图，由 DesignSheet（外貌基础）和 CostumeStyle（着装方案）共同决定。每个 (DesignSheet, CostumeStyle) 组合**可以**一个 IllusDesign——多版本设计图角色同着装可并存多版本 IllusDesign（如剪发前后各一），产物按所属设计图版本（ds_id）分目录隔离。**多版本角色的裸组合（无节点、无占位可认领）不兜底新建**——按需物化，需求一律经 event-stager 占位通道（建议 JSON 确认门）表达；仅已有节点/占位可认领的组合推进。

**锚点占位**是本 skill 对锚点唯一要做的事：每套着装一张「角色穿这套衣服、正面、安静看着镜头」的自然站姿全身立绘（立绘视频的首帧；站姿按角色性格写），它是图里的一个**普通立绘节点**——`(:StandingIllustration {variant_label:'平静', static:1})`，挂在 `IllusDesign ─expands_to→` 下。本 skill 在「保存结果」步之后用 `standing_anchor.py ensure` 把它建出来（通用调性与档位字段写进节点、伴生 motion.md 缺失时补写默认内容——出图组装时会按角色重写站姿），**不出锚点图**——出图和别的立绘一样归 `char-stand-designer`（站姿按 char-prompt-assembler 模板「锚点分支」组装），人在 dashboard 批准。设计图被重做（status 0 / -1 再出图）时锚点要跟着重出：出设计图之前先 `reset` 把锚点置 -1。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| char_id | 角色 ID（snowflake Base62） | 必传 |
| design_sheet | 指定 DesignSheet 节点 ID——只推进该版本的 (DS, Costume) 组合，**控出图成本**（多版本角色建议总传；「占位认领」判定也要用） | 全部版本 |

## 怎么跑脚本

本 skill 的检查脚本是项目根的 `standing_anchor.py`（锚点占位的建立 / 登记与合格判据，和检查锚点的 `char-stand-video` 共用一份）。它要 numpy、Pillow、opencv，本机 Git Bash 下裸 `python` 会解析到 Dashboard 的虚拟环境——用系统 Python 的隔离模式，在**项目根**执行：

```bash
PY=D:/python/python.exe; A="${CLAUDE_SKILL_DIR}/../../scripts/standing_anchor.py"
$PY -I "$A" check --illus '<IllusDesign id[,id…]>' [--json]     # 只读：锚点状态
$PY -I "$A" ensure --illus '<IllusDesign id[,id…]>'             # 写图：建锚点占位 / 补固定姿势（幂等）
$PY -I "$A" reset --illus '<IllusDesign id[,id…]>'              # 写图：把锚点置 -1（设计图重出前用）
```

## 流程：推进设计图（`<char_id> [design_sheet]`）

三段式：查状态 → 完成任务 → 保存结果；保存结果之后补锚点占位（占位写图，不花钱）。

> 本 skill 是 IllusDesign 的 status 唯一写入点；提示词与图片由子 skill 纯产出，本 skill 在「保存结果」步统一写入图。对每套装扮（CostumeStyle）各推进一个 IllusDesign。

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查询前驱 + 各 (DesignSheet, CostumeStyle) 组对应的 IllusDesign 是否已存在（传了 design_sheet 则在 ds 匹配后加 `WHERE ds.id = '<design_sheet>'` 过滤出图范围）：

```cypher
MATCH (ch:Character {id: '<char_id>'})
MATCH (ch)-[:has_appearance]->(ap:AppearanceStyle)-[:produces]->(ds:DesignSheet)
MATCH (ch)-[:has_costume]->(cos:CostumeStyle)
OPTIONAL MATCH (ds)-[:produces]->(illus:IllusDesign)<-[:outfit_for]-(cos)
RETURN ch, ap, ds, cos, illus
```

再加一条查 **stager 建的着装占位**（只有着装边、没有设计图版本边——上面那条查询看不见它们，直接再建会出重复节点）：

```cypher
MATCH (ch:Character {id: '<char_id>'})-[:has_costume]->(cos:CostumeStyle)-[:outfit_for]->(ph:IllusDesign)
WHERE NOT (:DesignSheet)-[:produces]->(ph) AND ph.status = 0 AND ph.image_path IS NULL
RETURN cos.id AS cos, collect(DISTINCT ph.id) AS phs LIMIT 50
```

- **前驱校验按组做**：某一组 `ds.status ≠ 11`（DesignSheet 未批准）或 `cos.status ≠ 1`（着装没做完，常见的是 status=0 的着装占位）时，**这一组跳过并在汇报里说明**，其余组照常推进。不要因为一组不满足就整轮停——同一个角色常常既有还没做的着装占位、又有已经批准只差锚点图的着装。
- **目标节点判定（每组）**：`illus_id` 非空 → `ILLUS_ID = illus_id`，按 status 决定推进起点。为空 → **先看占位认领**（见下），认领不到才生成新 snowflake id 作为 `ILLUS_ID` 新建。
- **占位认领**：这个着装（cos）恰有一个占位时：
  - 传了 `design_sheet` → 只在本组 ds 就是它时认领（`ILLUS_ID = phs[0]`）；同 cos 的其他 ds 组跳过并说明「已归版本 X」。
  - 没传 → **按出场时间自动选版**（2026-12-06 起，不再要人拍板；2026-12-11 起 active_from 为 datetime 字符串，与事件时间直接比较，无位次换算）：已批准（11）的设计图版本恰一个就直接认领它；多于一个时先查这个占位的**出场时间**（引用它的演出节拍的父事件最早 start_time），在已批准版本里取「`active_from` 为空（首版恒生效）或 ≤ 出场时间」中 `active_from` 最大的一版认领，汇报写明选了哪版与依据；已批准版本为零 → 本组跳过（先出设计图）；全部版本的 active_from 都晚于出场时间 → 取 `active_from` 最小（最早）的一版并在汇报标注：

    ```cypher
    // 出场时间：引用该占位的演出节拍，其父事件的最早 start_time（未入节事件同样适用）
    MATCH (ev:Event)-[:refines]->(:SubEvent)-[:appears_as]->(:IllusDesign {id:'<占位id>'})
    RETURN min(ev.start_time) AS t LIMIT 1
    ```
  - 占位多于一个 → 这个着装的各组都跳过并报告（重复占位要人工处理）。
  - 认领不需要改「保存结果」的语句——那条 MERGE 会自然给占位补上 `produces` 边；保存后读回它恰有一条设计图入边。
- 记录 `ds.image_path`（图生图参考图——**该版本设计图**，短发等形象特征随参考图自动进入）与 `cos.id`（产物路径各段用第 1 步查回的 hexid）。
- **锚点状态**：对已有 IllusDesign 节点的组跑 `$PY -I "$A" check --illus '<这些组的 ILLUS_ID，逗号分隔>' --json`，连同上面的 status 定每组做什么：

| IllusDesign | 锚点节点 | 设计图 | 锚点占位（ensure / reset 只写图节点，不花钱） |
|---|---|---|---|
| 还没有节点（也没占位可认领）；**单版本角色**（DS =1） | — | 出 → 新建节点、写 10 | 保存结果后 `ensure` 建占位 |
| 还没有节点（也没占位可认领）；**多版本角色**（DS ≥2，即 `has_appearance→produces→DesignSheet` 计数 >1） | — | **不新建**——裸组合无法判定版本归属，归入汇报「跳过（多版本裸组合，待占位）」，需求走 event-stager 占位通道 | — |
| 0 / -1（含认领的占位） | 任意 | 出（覆盖）→ 写 10 | 出设计图之前先 `reset`（锚点置 -1，旧图作废）→ 保存后 `ensure` |
| 10（待审）/ 11（已批准） | 10 / 11 | 不动 | 不动 |
| 10 / 11 | 无占位 / 待出图 / 待重出，且这套着装**没有立绘视频** | 不动 | 保存结果后 `ensure`（占位 / 补固定姿势；已出过图被驳回的由 `char-stand-designer` 重出） |
| 10 / 11 | 待出图 / 待重出，且这套着装**已有立绘视频** | 不动 | 不动，只在汇报里列出（那些视频从旧锚点出发，换锚点起点就不一致了；确实要换：先把视频节点 `graph.py redo` 置回 -1，再重出锚点图） |
| 10 / 11 | 不合格 / 异常 | 不动 | 只报告（异常 = 一套着装下多个 static=1，要人工合并） |

向用户说明这一轮出几张设计图（每张是付费出图）。锚点占位不花钱。

### 2. 完成任务

**先读字段表**：Read [IllusDesign.md](../../../00_init/Schema/角色美术/IllusDesign.md)——字段全集以该表为准，不凭记忆写字段。

对每组 (ds, cos) 推进：

#### 组装提示词

使用 Skill 工具调用 `char-prompt-assembler`，参数 `IllusDesign '<data_json>'`：

```json
{
  "costume": { "tags": {"vibe":"...","garment":"...","footwear":"...","accessory_type":"..."} },
  "character": { "id":"<char_id>", "name":"<char_name>" },
  "node": { "id":"<ILLUS_ID>" },
  "output_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/prompt.md"
}
```

在 data 中声明 `output_path = 06_角色美术/<char_id>/<ds_id>/<cos_id>/prompt.md`（hexid 目录段——目录=图链路径 `Character→DS→Costume`，多版本天然隔离；各 id 段查图得）；char-prompt-assembler 写入该路径并返回 `PROMPT_PATH`。

#### 生成图片

使用 Skill 工具调用 `infra-image-generator`，参数 `<PROMPT_PATH> <OUTPUT_PATH> <ds_image>`（图生图，以**该版本** DesignSheet 图片为参考）：

`OUTPUT_PATH = 06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘设计图.png`（hexid 目录段同上）。infra-image-generator 返回路径 `IMAGE_PATH`。

### 3. 保存结果（MERGE 兜底 + 写产物 + 推进 status + 锚点占位）

**显示缩放推算（display_scale）**：立绘按身高缩放显示（1.0=占满立绘层满高）。推算公式与缺失值写法以 [IllusDesign.md](../../../00_init/Schema/角色美术/IllusDesign.md) 字段表 display_scale 说明列为准（height_cm/200 四舍五入 4 位；缺失写 null，按满高显示）。身高为空（AppearanceStyle `height_cm` 没填）的着装在汇报里逐套点名——游戏里会按满高显示，提醒去 dashboard 给 AppearanceStyle 填 `height_cm`。

对每组一次性写入（节点不存在则兜底创建；认领的占位就是在这里被补上 `produces` 边的）：

```cypher
MERGE (illus:IllusDesign {id: '<ILLUS_ID>'})
  ON CREATE SET illus.status = 0;
MATCH (ds:DesignSheet {id: '<ds_id>'}), (illus:IllusDesign {id: '<ILLUS_ID>'})
MERGE (ds)-[r:produces]->(illus) SET r.sync = true;
MATCH (cos:CostumeStyle {id: '<cos_id>'}), (illus:IllusDesign {id: '<ILLUS_ID>'})
MERGE (cos)-[r:outfit_for]->(illus) SET r.sync = true;
MATCH (illus:IllusDesign {id: '<ILLUS_ID>'})
SET illus.prompt_path = '<PROMPT_PATH>',
    illus.image_path  = '<IMAGE_PATH>',
    illus.<其余字段> = '...',  // ← 按 Schema 字段表逐字段（如 display_scale = round(height_cm/200,4)，缺失 null）；缺一不可、表外不加
    illus.status = 10;                         // 图片完成即待审（直写，不经 submit）
```

**status 写入**：固定 `10`（待审，等待 dashboard 审批）。

**写完之后（本批全部组）**：

1. 按第 1 步判定表需要建占位 / 补姿势的组：
   ```bash
   $PY -I "$A" ensure --illus '<这些组的 ILLUS_ID，逗号分隔>'
   ```
   幂等：已就绪的跳过。读回核对它的输出（「读回核对 N 套：全部就绪」）。
2. 设计图是重出（0 / -1）的组，在出设计图**之前**（第 2 步开头）就要先跑：
   ```bash
   $PY -I "$A" reset --illus '<这些组的 ILLUS_ID，逗号分隔>'
   ```
   锚点被置 -1 后，`char-stand-designer` 下次推进它时按「作废重做」重新出图并交 dashboard 审。
3. 认领占位的组：读回 `MATCH (:DesignSheet)-[:produces]->(i:IllusDesign {id:'<ILLUS_ID>'}) RETURN count(*)` 必须是 1。
4. 读回本批每组的 `display_scale`：上游 `height_cm` 有值而它为 null 的（漏写了），立即按同公式补写——`MATCH (il:IllusDesign {id:'<ILLUS_ID>'}) SET il.display_scale = round(<height_cm>/200, 4)`——再读回一次；身高本来就为空的保持 null。

汇报必须逐组交代：设计图的 status、`display_scale` 的取值（身高为空的写 null、按满高显示，逐套点名）、锚点占位的状态（新建 / 已在 / 因已有立绘视频而未动 / reset 待重出）、多版本角色跳过的裸组合逐组列出（着装名 × 未建版本——若某跳过组合确实该建，正路是 stager 占位或 dashboard 人工，不是本 skill）。

## 要点

- **锚点占位只建节点不出图**：图由 `char-stand-designer` 出（站姿按 char-prompt-assembler 模板「锚点分支」按角色组装）、dashboard 批准。判据与状态在项目根 `.claude/scripts/standing_anchor.py`。
- 多版本设计图的角色，**只有已有节点/占位可认领的组合**各一个 IllusDesign、各一个锚点占位，目录按 ds 分开，不会串；裸组合不兜底新建（需求经 stager 占位通道），汇报逐组列跳过。
- 设计图被重出（status 0 / -1 再出图）时锚点必须跟着重出，出设计图之前先 `reset`。
- stager 建的着装占位（`appears_as` 被剧情引用的那个）要认领消化，不要再建重复节点——判定见第 1 步。
- 多版本设计图角色的占位归属按出场时间自动选版（见第 1 步「占位认领」），不停下问人。

## 参考文档

- 提示词组装：[char-prompt-assembler](../char-prompt-assembler/SKILL.md) 模式B（IllusDesign）
- 图片生成：[infra-image-generator](../infra-image-generator/SKILL.md)
- 锚点的出图与审批：[char-stand-designer](../char-stand-designer/SKILL.md)（「锚点立绘（static=1）」一节）
- 下游：锚点是 [char-stand-video](../char-stand-video/SKILL.md) 的首帧，那个 skill 只检查锚点、不出锚点

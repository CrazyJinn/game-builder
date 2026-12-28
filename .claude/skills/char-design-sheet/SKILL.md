---
name: char-design-sheet
description: |
  推进 DesignSheet 图节点（角色设计图：提示词组装 + 图生图 + 产物写入）。
  双模式：常规（首版/重做，参考真人照片）与增量（`<char_id> <base_ds_id> <口述改动>`，剧情永久外貌变更如剪发时新增版本，不改写旧版）。
  在需要生成角色设计图、或 DesignSheet 节点 status∈{0,-1} 需推进时使用。
argument-hint: <char_id> [base_ds_id] [口述改动]
arguments:
  - char_id
  - base_ds_id
  - notes
allowed-tools: Read, Bash, Write, Edit
---

> **status=-1 = 作废重做**：当 DesignSheet 被 sync 级联重置为 `status=-1` 时，即使 `prompt_path`/`image_path` 已存在，也**必须重新生成并覆盖**。`-1` 与 `0` 都视为"需生成"起点；`-1` 明确表示有旧产物要覆盖，**禁止因文件已存在而跳过**。

# 设计图（DesignSheet）

每角色每版本一个 DesignSheet 节点。**首版/常规重做**以用户参考照片**图生图**（Mode A——参考照片是外貌基准，AppearanceStyle 里**有值**的字段作用户的手工覆盖项压过照片，没值的维度随照片）；**增量版本**（剧情永久外貌变更，如 sec02 剪发）以参考版设计图为底**图生图**（DesignSheetDelta 模式）——仅变更口述内容，保持同人物脸部一致，不改写旧版（旧链下游零作废）。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| char_id | 角色 ID（snowflake） | 必传 |
| base_ds_id | 参考版 DesignSheet 节点 ID（增量模式必传；缺省 = 常规模式） | — |
| notes | 口述改动（增量模式必传，引号包裹）。须含：变更描述（如「清爽利落的黑色短发，发丝干净有型」）+ 生效点（`ch<NN>/sec<MM>`） | — |

## 模式判定

- **无 base_ds_id → 常规模式**：推进该角色已有 DesignSheet（status ∈ {-1,0} 逐个重做/生成），或首版不存在时新建（参考图图生图 Mode A）。
- **有 base_ds_id + notes → 增量模式**：从参考版图生图新增版本节点（新版本=新 ds_id 目录，天然隔离零覆盖）。口述缺生效点 → **停止并询问，禁止猜**。

## 流程（三段式：查状态 → 完成任务 → 保存结果）

> 本 skill 是 status 的唯一写入点；提示词与图片由子 skill（char-prompt-assembler / infra-image-generator）纯产出，本 skill 在「保存结果」步统一写入图。

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查询前驱 + 全部已有 DesignSheet：

```cypher
MATCH (ch:Character {id: '<char_id>'})-[:has_appearance]->(app:AppearanceStyle)
OPTIONAL MATCH (app)-[:produces]->(ds:DesignSheet)
RETURN ch, app, ds
```

- **前驱校验**：`app.status >= 1`（外貌节点已建档即可——它的字段默认除身高外全空，这是预期态：长相由参考照片决定；**禁止替用户补写任何外貌字段**），否则停止并提示先推进概念设计。
- **常规模式目标判定**：多版本时对每个 `ds.status ∈ {-1, 0}` 的版本逐个推进（`1` 已有提示词、`10` 待审不可推进、`11` 已完成跳过）；全部版本皆无且无任何 DS → 新建首版（生成新 snowflake id 作 `DESIGN_ID`）。
- **增量模式前置校验**：`base_ds_id` 属于该角色（出现在上述结果中）∧ 参考版 `ds.status = 11` ∧ `image_path` 非空且文件存在——否则停止并报告。生成新 snowflake id 作 `DESIGN_ID`。
- 记录 `ch.id`（产物路径段用，hexid）、`ch.vibe`（人物调性，第 2 步组装 data 用）、`app.id`（保存步建 `produces` 边用）、整节点 `app`（外貌 tags + `height_cm`/`ethnicity`，常规模式第 2 步组装 data 用）。name 仅展示。**不取配色方向**——配色属造型/着装范畴，不进设计图提示词。

### 2. 完成任务

**先读字段表**：Read [DesignSheet.md](../../../00_init/Schema/角色美术/DesignSheet.md)——字段全集以该表为准，不凭记忆写字段。

#### 常规模式（首版/重做——参考图图生图）

按当前 status 单轮直推到图片完成（待审 10）。生成以**单张真人参考照片**为底图生图：外貌以照片为准，AppearanceStyle 里**有值**的字段作为手工覆盖项写入提示词（压过照片），没值的维度随照片。

**① 参考图探测（用户动作阻塞，同 BGM wav 归档模式）**：先查 `Character.ref_image_path` 属性（dashboard 上传时 SET），非空且文件在 → 直接用该路径；属性缺失时回落盘探测 `ls "06_角色美术/<char_id>/"`（hexid 目录），按 `参考图.png` > `参考图.jpg` > `参考图.jpeg` 优先级**精确匹配文件名**。两者皆无 → **停止并提示**：期望路径 `06_角色美术/<char_id>/参考图.jpg`（三种合法扩展名 png/jpg/jpeg 均可）、「经 dashboard 角色详情页上传（推荐，自动压缩与规范命名并写属性）或手动放入后重新触发本 skill」、**不回退文生图**；不写图、不写任何文件。status=-1 级联重做同受此约束（参考图被删同样阻塞，重传后重跑）。

**② 组装提示词**：Skill 工具调用 `char-prompt-assembler`，参数 `DesignSheet '<data_json>'`：

```json
{
  "appearance": { "tags": {"(只放有值的字段，全空时传 {})": "..."}, "height_cm": "可选 int" },
  "character": { "id":"<char_id>", "name":"<char_name>", "vibe":"<char_vibe>" },
  "base": { "image": "06_角色美术/<char_id>/参考图.<ext>", "summary": "真人参考照片（单张）" },
  "node": { "id":"<DESIGN_ID>" },
  "output_path": "06_角色美术/<char_id>/<ds_id>/prompt.md"
}
```

（`appearance` 数据取自第 1 步查询的 `app` 节点（纯结构化 tags + height_cm，无自由文本字段）：**只带有值的字段**——null、键不存在、空白串都算没值，不放进 data；除身高外通常全空，此时 `tags` 传 `{}`。字段值原样带入、不改写。重做多版本中某版（该版 `delta_notes` 非空）时：`output_path` 用该版 ds_id 段——见下方路径规则；优先级是 **该版 `delta_notes` 明说的那个外观点 > AppearanceStyle 有值字段 > 参考照片**——`delta_notes` 只顶替它明说的外观点（如剪发 → 顶替 `hair`），把它填到对应字段的位置，同一条目里没被它提到的方面照常（如 `delta_notes` 说摘眼镜、`marks` 是泪痣 → 两个都写）。）

**③ 生成图片**：Skill 工具调用 `infra-image-generator`，参数 `<PROMPT_PATH> <OUTPUT_PATH> <base.image>`（**图生图**，第三参 = 探测到的参考图路径）：`OUTPUT_PATH = 06_角色美术/<char_id>/<ds_id>/设计图.png`。dashboard 上传的参考图已完成压缩（EXIF 转正 + 长边 ≤1536 + JPEG），直接使用；手动放置的原图亦直传。

**出图被安全审核拒绝时**（400 `safety_violations`）：提示词里若带有 AppearanceStyle 的字段值，**不得改写这些值来过审**——改图上的值、或只在提示词里把它改写 / 弱化 / 删掉后重试，都算改写（字段值是用户的明确意图；OfoxAI 对「曼妙 / 御姐 / 性感」这类措辞带图会拒，dashboard 体态与年龄感的快捷选项里就有「曼妙」「丰腴」「御姐」）。把被拒的字段与提示词段落原样写进汇报、归「需用户决策」（无人值守下继续推进其余节点），由用户改字段后重跑；节点保持原 status、不写任何文件。与 AppearanceStyle 字段无关的拒答不在本条范围。

#### 增量模式（图生图新增版本）

**解析口述**（缺项停止询问，禁止猜）：
- 变更描述：notes 正文（图生图 prompt 变更段唯一来源）
- 版本标记名：`title`——简短标记（如「短发」「无眼镜」），供选版候选清单显示
- 生效点：形如 `ch01/sec02` → 查该节成员事件的最早 start_time 写入 `active_from`（datetime 字符串，如 `2024-06-03 09:00:00`；查询：`MATCH (ch:Chapter {chapter_no:1})-[:has_section]->(s:Section {section_no:2}) OPTIONAL MATCH (s)-[:includes]->(e:Event) RETURN min(e.start_time)`）
- 否定锚定 `negation`：对旧特征的显式否定，压制参考图惯性。旧特征的文字按序取：参考版自己也是增量版时取它 `delta_notes` 里该维度的描述 → AppearanceStyle 对应字段有值时取它 → 都没有（常态：外貌随参考照片）时只写从变更描述必然推出的对立面（「剪成极短发」→「不再是长发，无刘海」；「摘掉眼镜」→「不佩戴任何眼镜」），**不臆造照片里旧特征的具体样子**；推不出对立面就留空，提示词里否定锚定段整段省略。**只否定被变更的维度**，不得引入新否定

**组装提示词**：Skill 工具调用 `char-prompt-assembler`，参数 `DesignSheetDelta '<data_json>'`：

```json
{
  "base": { "image": "<参考版 image_path>", "summary": "参考版设计图（同人物）" },
  "delta": { "notes": "<口述变更描述>", "negation": "<否定锚定>" },
  "character": { "id":"<char_id>", "name":"<char_name>" },
  "node": { "id":"<DESIGN_ID>" },
  "output_path": "06_角色美术/<char_id>/<新ds_id>/prompt.md"
}
```

**生成图片**：Skill 工具调用 `infra-image-generator`，参数 `<PROMPT_PATH> <OUTPUT_PATH> <base_image>`（**图生图**，第三参 = 参考版设计图路径）：

`OUTPUT_PATH = 06_角色美术/<char_id>/<新ds_id>/设计图.png`（新 ds_id 用 snowflake_base62.py 生成）。

#### 路径规则（两模式通用）

- 统一路径：`06_角色美术/<char_id>/<ds_id>/prompt.md` 与 `设计图.png`（hexid 目录段——每版本独立 ds_id 目录，物理覆盖结构上不存在）。
- 路径段 id→hexid：`uv run python .claude/scripts/snowflake_base62.py -x <id1> <id2>`（或读图上已有 prompt_path 同目录推导）。

### 3. 保存结果（MERGE 兜底 + 写产物 + 推进 status）

一次性写入（节点不存在则兜底创建）：

```cypher
// 兜底建节点+边（ON CREATE 仅初始化，不覆盖已推进的 status）
MERGE (ds:DesignSheet {id: '<DESIGN_ID>'})
  ON CREATE SET ds.status = 0;
MATCH (app:AppearanceStyle {id: '<app_id>'}), (ds:DesignSheet {id: '<DESIGN_ID>'})
MERGE (app)-[r:produces]->(ds) SET r.sync = true;
// 写产物 + 推进 status（增量版本并写 delta_notes/active_from）
MATCH (ds:DesignSheet {id: '<DESIGN_ID>'})
SET ds.prompt_path = '<PROMPT_PATH>',
    ds.image_path  = '<IMAGE_PATH>',
    ds.delta_notes = '<增量模式：口述变更描述；常规模式：保持原值不动>',
    ds.title       = '<增量模式：版本标记名；常规模式：保持原值不动>',
    ds.active_from = '<增量模式：生效时间 datetime 字符串；常规模式：保持原值不动>',
    // ← 按 Schema 字段表核对：缺一不可、表外不加
    ds.status = 10;     // 图片完成即待审（直写，不经 submit）
```

**status 写入**：固定 `10`（待审，等待 dashboard 审批）。增量版本审批重点：与参考版并排比对——脸部/五官/体型/眼镜一致、**仅口述维度变化**。

## 汇报

写明：出图张数（每张一次付费出图）；本版生效的覆盖项——AppearanceStyle 有值的字段逐个列出、该版 `delta_notes`（如有），其余外貌随参考照片（全空写「外貌随参考照片」）；因参考图缺失或安全审核拒绝而停下的，写明原因与涉及的字段。

## 参考文档

- 提示词组装：[char-prompt-assembler](../char-prompt-assembler/SKILL.md) Mode A（首版/重做——参考图图生图）/ DesignSheetDelta（增量版）
- 图片生成：[infra-image-generator](../infra-image-generator/SKILL.md)

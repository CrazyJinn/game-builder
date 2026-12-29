---
name: char-concept-designer
description: |
  建 AppearanceStyle 图节点（只写名称与身高，其余外貌字段一律留空——长相由设计图的参考照片决定，字段是用户的手工覆盖项），并推进 LanguageStyle 图节点（语言风格的设计内容）。
  CostumeStyle 由 char-costume-designer 负责。在角色缺外貌节点、概念节点 status∈{0,-1} 需推进、或需要生成语言风格时使用。
argument-hint: <char_id>
arguments:
  - char_id
allowed-tools: Read, Bash, Write, Edit
---

> **status=-1 = 作废重做**：当 AppearanceStyle / LanguageStyle 被 sync 级联重置为 `status=-1` 时也必须推进，`-1` 与 `0` 都视为"需推进"起点。两者处置不同：
> - **LanguageStyle**：即使属性已有值（本 skill 无外部文件，"产物"即图节点属性），也**必须重新生成并覆盖**——`-1` 明确表示旧内容作废，禁止因属性已有值而跳过。
> - **AppearanceStyle**：没有可重做的内容——**只把 status 置回 1**。它的外貌字段是用户手工填的（见下），级联作废的是下游设计图，不是这些值；**禁止清空或改写任何已有字段值（含身高）**。

# 角色概念设计

建 AppearanceStyle（外貌）节点，生成并写入 LanguageStyle（语言风格）。

> **外貌不由本 skill 生成**（2026-12-06 用户裁定）：角色的长相由 DesignSheet 的真人参考照片决定（`char-design-sheet` 图生图）。AppearanceStyle 的字段是用户对照片的**手工覆盖项**——出设计图时，有值的字段压过照片，没值的维度随照片。所以本 skill 建节点时**除身高外一律留空**（不写该属性，也不写 null 占位），内容留给用户经 dashboard 编辑表单手工填。
>
> **身高是唯一例外**：照片给不出身高，而它决定立绘在游戏里的显示缩放（`IllusDesign.display_scale` = 身高 ÷ 200）。新建节点时按人设估一个值写入，用户可改。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| char_id | 角色节点 ID（snowflake Base62） | 必传 |

## 流程（三段式：查状态 → 完成任务 → 保存结果）

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查询角色 + 已有的 AppearanceStyle / LanguageStyle：

```cypher
MATCH (ch:Character {id: '<char_id>'})
OPTIONAL MATCH (ch)-[:has_appearance]->(app:AppearanceStyle)
OPTIONAL MATCH (ch)-[:has_voice_style]->(voice:LanguageStyle)
RETURN ch, app, voice
```

- **目标节点判定**：
  - `app` 为空 → 生成新 snowflake id 作为 `APP_ID`，本次将新建；若存在 → `APP_ID = app.id`，**节点上的字段一律不动**，只按 status 决定是否需要置回 1。
  - `voice` 为空 → 生成新 snowflake id 作为 `VOICE_ID`，本次将新建；若存在 → `VOICE_ID = voice.id`，按 status 决定起点（`-1`/`0` 需重做）。
- **角色类型判断**（只决定是否生成 LanguageStyle）：

  | 角色类型 | AppearanceStyle | LanguageStyle |
  |---------|----------------|---------------|
  | 主角(char) / NPC | 空节点 + 身高 | 生成 |
  | 怪物(enemy) | 空节点 + 身高 | 不生成 |

### 2. 完成任务

**先读字段表**：Read [数据字典 §LanguageStyle](../../../schema/角色/数据字典.md#languagestyle)——**字段全集、类型与写法纪律均以该文件为准（含节点级「写法纪律」节），不凭记忆写字段**；表中没有的字段一律不写。

**AppearanceStyle——只估身高**（仅本次新建节点时做；节点已存在就跳过，不估也不改）。取值顺序：

1. 人设里写明了身高（Character 属性、名下固有 Info `has_info`）→ 用它；
2. 只有年龄 → 按年龄与性别取常见值，未成年按年龄递减（如十岁左右 140）；
3. 都没有 → 取常用值：**男 175、女 165**（现有角色身高的众数，与 dashboard 身高快捷项同一档）；
4. 连性别都没有 → 身高留空，汇报里写明。

写整数（cm）。

**LanguageStyle**（怪物跳过）：按 [references/template-角色语言风格.md](references/template-角色语言风格.md) 生成，`speech_style` 的生成规范见 [数据字典 §LanguageStyle](../../../schema/角色/数据字典.md#languagestyle)。

### 3. 保存结果（MERGE 兜底 + 写内容 + status）

执行方式与段 1 一致：`${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py`；多语句块走 `--stdin --multi --json`（按 `;` 分割单事务顺序执行，写 cypher 规则见 [cypher_exec.py](../../scripts/cypher_exec.py) 顶部 docstring）。

**AppearanceStyle**——只建节点、写名称与身高，**不 SET 任何其他外貌字段**。

本次新建：

```cypher
MERGE (app:AppearanceStyle {id: '<APP_ID>'})
  ON CREATE SET app.status = 0;
MATCH (ch:Character {id: '<char_id>'}), (app:AppearanceStyle {id: '<APP_ID>'})
MERGE (ch)-[r:has_appearance]->(app) SET r.sync = true;
MATCH (app:AppearanceStyle {id: '<APP_ID>'})
SET app.name = '<角色名外貌特征>',
    app.height_cm = <估得的整数身高；估不出就删掉这一行>,
    app.status = 11;
```

节点已存在（任何 status，含 `-1` / `0`）——只动 status 这一个键：

```cypher
MATCH (app:AppearanceStyle {id: '<APP_ID>'})
SET app.status = 11;
```

**写后读回验证**：`MATCH (ch:Character {id:'<char_id>'})-[r:has_appearance]->(app:AppearanceStyle) RETURN app, r.sync AS sync`——恰一行（多于一行 = 同一角色有重复外貌节点：停止并报告，不擅自删）、`sync = true`、`app.status = 11`；新建的除 `id` / `name` / `status` / `height_cm` 外没有别的属性键（逐个核对，多出任何外貌字段都是写错了，`REMOVE` 掉再读回一次）；已有的属性与推进前一致。**外貌字段为空是预期态——不补、不填。**

**LanguageStyle**（怪物跳过）：MERGE 节点 + `has_voice_style` 边（sync=true）+ 按其 Schema 字段表 SET + `status = 11`。写后按 Schema 字段表逐字段读回，核对无缺漏、无表外字段。

**status 写入**：概念节点无审批，完成即 `status = 11`。

## 汇报

写明三件事：AppearanceStyle 是新建还是已有；身高的取值与依据（人设写明 / 按年龄性别估 / 取常用值 / 留空）；其余外貌字段全空、长相随参考照片。

## 参考文档

- [角色语言风格模板](references/template-角色语言风格.md)

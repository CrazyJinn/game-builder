---
name: chapter-structurer
description: |
  推进 Chapter 图节点的结构段：解析/创建 Chapter → 时间窗事件清单按叙事段落规划成节（Section 编排字段 + status=0 创建待定稿 + has_section/includes 边）。Chapter 无 status。
  在需要建立或重做章节结构时使用。章的叙事范围由调用方建章时给定（时间窗/事件范围）。
argument-hint: <chapter_id_or_title>
arguments:
  - chapter_id_or_title
allowed-tools: Read, Bash, Write
---

> **作废重做**：Chapter 无 status，重做由**用户显式重调本 skill** 触发（或 dashboard 重组章）。重做时即使 has_section/includes 边已存在，也**必须重新分节、重写全部 Section 编排字段并覆盖**。重做时先删除旧 has_section 边 + DETACH DELETE 旧 Section 节点**及其逐句行产物链**（LineAudio，分节可能变，旧行全部作废）再重建。禁止因产物已存在而跳过。

# 章节结构（Chapter 结构段 · 章无 status）

剧情创作流程的**第一段**（章级）。创建/补全 Chapter 节点的编排属性 + 把本章事件清单按叙事段落**规划成 K 个节**（每节建 `Section` 节点（编排字段 + `status=0` 创建待定稿——定稿审在下游：dialoguer 产出后置 10、dashboard 批准置 11）+ `has_section` 边，节内事件用 `includes` 边统合（order=事件 time 序）；Section 是编排容器 + 定稿态载体——script_path 由 dialoguer 写，逐句行由拆分建）。**Chapter 无 status**。**不创作对话**。

> 结构段只定 Scene 序 + 分节，不定分支拓扑（分支/结局拓扑由图 Choice/option 承载，tabletop-dialoguer 按事件跑团时核验——chapter-novelist 已软删 2026-11-20）。

## 参数

| 参数 | 说明 |
|------|------|
| chapter_id_or_title | Chapter 节点 ID（snowflake）或 title 或 chapter_no。首次创建时调用方需在 prompt 中提供 `title`/`chapter_no` 与本章叙事范围（时间窗或事件范围，用于定位候选 Scene），缺失则停止。 |

## 流程（三段式：查状态 → 完成任务 → 保存结果）

> 本 skill 是 Chapter 结构写入点 + Section 节点的创建点。不调子 skill、不产任何文件。

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查询。

#### 1a. 解析或创建 Chapter

```cypher
MATCH (ch:Chapter) WHERE ch.id='<input>' OR ch.title='<input>' OR ch.chapter_no=<input>
RETURN ch
LIMIT 1
```

- **已存在**：用其 `id`；本章叙事范围（时间窗/事件范围）由本次调用的入参给定。用户明示重做时进入重做流程（段 3 先清旧 has_section 边 + 删旧 Section 及其下游产物链）。
- **不存在**（首次创建）：需从调用方（用户直触本 skill；plot-design 不再编排本 skill）获取 `title`/`chapter_no` 与本章叙事范围（时间窗 `yyyy-MM-dd~yyyy-MM-dd` 或事件清单，用于定位候选 Scene）；缺失则停止并提示。生成新 id：
  ```bash
  python "${CLAUDE_SKILL_DIR}/../../scripts/snowflake_base62.py" -n 1 -q
  ```

#### 1b. 查候选 Scene + 前驱校验

从调用方给定的叙事范围定位候选事件与其 Scene（时间窗内事件 → occurs_at → Location ─part_of→ Spot ─realizes→ Scene；已细化事件可 `Event→refines→SubEvent→anchored_at→Scene` 直取机位；或事件清单直接沿边定位）：

```cypher
// 时间窗入参 <起>~<止>（yyyy-MM-dd）：窗内事件 → occurs_at → Location → Spot → realizes → Scene
MATCH (e:Event)-[:occurs_at]->(loc:Location)-[:part_of]->(sp:Spot)-[:realizes]->(s:Scene)
WHERE e.start_time >= '<起>' AND e.start_time < '<止次日>'
RETURN DISTINCT s, loc.name AS loc, count(e) AS evt_count, min(e.start_time) AS first_evt
ORDER BY first_evt LIMIT 50
```

> **前驱校验**：所选 Scene 的 `s.status` 必须为 `1`（已完成）。`s.status=0/-1` 表示场景未就绪，停止并提示先推进 `scene-designer`。

### 2. 完成任务（编排章节结构 + 分节规划）

#### 2a. 选 Scene + 排序 + 分节规划

据调用方给定的叙事范围，圈定本章事件清单（按 Event.start_time 时间序），**按叙事段落感把有序事件列表切成 K 个连续段，每段一节**——节 = 事件的有序组合。节的 Scene 序由节内事件的 `refines→SubEvent→anchored_at→Scene` 首现序推导（未细化事件提示先跑 `event-stager`；未场景化事件报缺口、提示 scene-design 消化 Scene 占位或先跑 `event-stager` 建占位）。
- 每节各字段按 [Section.md](../../../00_init/Schema/剧情/Section.md) 字段表定（含章内序号从 0 起——职责分工与撰写纪律见 [Schema总览.md](../../../00_init/Schema总览.md) 属性撰写总则）；节的时间坐标由成员事件时间承载，不另设时间字段。
- 分节依据是叙事段落感（一个情绪单元 / 一个叙事小目标），不是机械等分。**线性章节可只分 1 节**（K=1 合法）。
- 节是事件时间序的**连续切片**，不交错（节 A 含事件 t0–t5，节 B 含 t6–t10）。
- **块 id**：块 id = 所写机位的 scene_id（Scene 节点 id），无分配动作、无章内唯一性要求（跨节拍平冲突由 chapter-publisher 发布期加节序前缀解决）。

> 这一步确定「本章分几节、每节含哪些事件（includes+order）」。段级切分（块）是 novelist 的创作自由，structurer 不预设。分支拓扑由图 Choice/option 承载（novelist 结构推理时核验）。

### 3. 保存结果（MERGE 兜底 + 建 Section + 写 status）

`--multi` 单事务，节点先于边；重做时先删旧 Section 及其逐句行产物链（LineAudio）再重建：

```cypher
// 0.（重做时）删旧 Section 的产物链 + DETACH DELETE 旧 Section（连带清 has_section 边）
//    （分节可能变，旧产物全部作废；DETACH DELETE 只删 Section 本身，产物链须显式先删）
MATCH (ch:Chapter {id:'<chapter_id>'})-[:has_section]->(sec:Section)
OPTIONAL MATCH (sec)-[:produces*1]->(p)
DETACH DELETE p;
MATCH (ch:Chapter {id:'<chapter_id>'})-[:has_section]->(sec:Section) DETACH DELETE sec;

// 1. Chapter 编排属性（Chapter 无 status；章范围不落图）
MATCH (ch:Chapter {id:'<chapter_id>'})
SET ch.title = '<title>',
    ch.chapter_no = <chapter_no>;

// 2. 每节：MERGE Section（编排字段 + status=0 创建待定稿）+ has_section(sync=true)；节内每事件：includes(order,sync=false)
//    （对 K 个节循环；每个 sec_id 用 snowflake_base62.py 新生成）
MERGE (sec:Section {id:'<sec_id>'});
MATCH (sec:Section {id:'<sec_id>'})
SET sec.<字段> = '...', sec.<字段> = '...',   // ← 按字段表逐字段 SET（序号/标题等），缺一不可、表外不加；字段名以 00_init/Schema/剧情/Section.md 字段表为准
    sec.status = 0;    // 创建待定稿（定稿审在下游 dialoguer/dashboard）
MATCH (ch:Chapter {id:'<chapter_id>'}), (sec:Section {id:'<sec_id>'})
MERGE (ch)-[r:has_section]->(sec) SET r.sync = true;
//    节内每个事件（按 Event.start_time 字符串序，order 从 0 起）：
MATCH (sec:Section {id:'<sec_id>'}), (e:Event {id:'<event_id>'})
MERGE (sec)-[r:includes]->(e) SET r.order = <order>, r.sync = false;
```

> `has_section` 边 `sync=true`（组成关系：人改 Chapter 属性时级联重置 Section 及其逐句行→-1）；`includes` 边 `sync=false`（编排引用，不级联；防级联 BFS 穿 Event 中继）。Section 的 `status=0` 创建即写。

**status 写入**：Chapter 无 status。Section 创建即 `status=0`（编排就绪待定稿——定稿审在下游：dialoguer 产出置 `10` → dashboard 批准置 `11`）。结构段完成即可进入各节的跑团创作（`tabletop-dialoguer` 按事件产草稿）。

最后汇总：分节列表（section_no/title/所含事件+order 及各事件 anchored Scene）、K 个 Section（编排容器 + status=0）。**零文件产出**。

## 参考文档

- 剧情 Schema：[00_init/Schema/剧情/](../../../00_init/Schema/剧情/) — Chapter/Section（定稿态）/LineAudio/has_section/produces/includes 定义、status 流转
- 场景美术 Schema：[00_init/Schema/场景美术/](../../../00_init/Schema/场景美术/) — Scene 字段
- 下游：[tabletop-dialoguer](../tabletop-dialoguer/SKILL.md)（结构产出即可用，按节跑团产草稿；chapter-novelist 已软删，存量见 [chapter-novelist-mark-delete](../chapter-novelist-mark-delete/SKILL.md)）

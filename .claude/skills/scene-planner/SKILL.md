---
name: scene-planner
description: |
  维护一个地点的布局真源：画 / 改 Location 的平面图（`<loc>.svg`——楼层、房间、门窗、层高、开放场景分区、占位房间），做布局审查，给 Spot 补一句话 description。墙、地板、天花、门扇、建筑外观件由平面图在 build 步自动派生，本 skill 不写一行 bpy。
  不碰 Scene（字段、灯、相机归 scene-setter），不建 Spot、不写 anchored_at（归 event-stager），不出图。
  在需要给某地点画平面图、加房间 / 门窗 / 分区、放大或缩小房间、全量审阅布局、或平面图改过之后列出要交给 scene-setter 对齐的改动时使用。用户只说「给某某画个平面图」「这间房太小」「游乐园的图看不出哪是哪」也是它。入参是 Location 的 id / 名（兼容 spot 入参，经 part_of 解析成所属 Location）。
argument-hint: <location_id 或 Location 名（兼容 spot_id / spot 名），可跟一句来意>
arguments:
  - location
allowed-tools: Read, Bash, Write, Edit, AskUserQuestion
---

# 场景规划（Location 粒度入口 · 平面图真源）

为一个 Location 维护布局真源 `<loc>.svg`，把 Scene 写到 status=1 这件事不在这里。

- **布局只有这一个真源**：楼层、房间、门窗、层高、场地与分区只在 svg 里写一次。墙、地板、天花、门扇、建筑外观件是它的派生物，`blend_build.py` 在 build 步自动生成，没人手写墙的 bpy。
- **机位归 Spot，Scene 是机位的时段 / 版本变体（一组灯 + 视觉文字）**——两者都在 scene-setter 的 `<spot>.build.py` 里，本 skill 不碰 Scene、不写相机、不摆家具。
- **本 skill 写两样**：平面图、Spot 的 `description`（只补空值）。不建 Spot、不写 `anchored_at`（归 event-stager），不建 Location。
- **改了平面图，脚本不会自己跟上**：段 3 把动了什么列出来交给 scene-setter 对齐（§3）。

规程是 [references/plan.md](references/plan.md)：平面图怎么画（§2）、外壳是怎么来的（§3）、布局审查与改房间尺寸（§4）、命令（§5）、经验（§6）。开头有目录。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| location | Location 节点 ID 或名；也接 spot ID / 名（全名 `八楼出租屋-卧室`、短名 `卧室`，经 part_of 找到所属 Location）。后面可以跟一句来意（原话），有就照它分诊 | 必传 |

## 先分诊

| 这次来干什么 | 怎么认出来 | 段 2 走哪几步 | 规程先读 |
|---|---|---|---|
| **新地点首画** | `07_场景美术/<loc>/` 下没有 svg | 2a → 2b → 2c | §2、§3 |
| **加房间 / 门窗 / 分区** | 来意点名要加什么；或 stager 新建了 Spot 而 svg 里没那间 | 2b | §2 |
| **房间太大 / 太小** | 来意「太小」「太空」「不像这家店」 | 2d | §4 |
| **开放场景看不出布局** | 来意「哪是哪」「看不出」「园子」；svg 只有一块 open | 2b（分区） | §2「分区」、§4 |
| **全量审阅** | 来意「过一下平面图」「审一遍布局」 | 2a → 2d | §4、§6 |
| **平面图改过了** | 来意带这句话 | 2c | §3、§5 |

对不上就先做 1a–1c 再定。

## 流程（三段式：查状态 → 完成任务 → 保存结果）

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 定位与取依据。

**1a. 定位 Location**（按优先级依次试，命中即止；spot 入参先解析成所属 Location）：

```cypher
// ① 按 Location ID / 名
MATCH (l:Location {id: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 1;
MATCH (l:Location {name: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name, l.description AS loc_desc LIMIT 5;
// ② spot 入参兜底：经 part_of 取所属 Location（短名可能重名，都列出来）
MATCH (l:Location)-[:part_of]->(sp:Spot {id: '<输入>'}) RETURN l.id AS loc_id, l.name AS loc_name LIMIT 1;
MATCH (l:Location)-[:part_of]->(sp:Spot) WHERE sp.name ENDS WITH '-<输入>' RETURN l.id AS loc_id, l.name AS loc_name, sp.name AS spot LIMIT 10;
```

Location 查不到就停下汇报——建档归 event-ideator，本 skill 不新建 Location。`l.priority` 为 P3 时照做，但汇报里点名它是 P3、不进空间化生产链。

**1b. 既有 Spot**：

```cypher
MATCH (l:Location {id: '<loc_id>'})-[:part_of]->(sp:Spot)
OPTIONAL MATCH (sp)-[:realizes]->(s:Scene)
RETURN sp.id AS spot_id, sp.name AS spot_name, sp.description AS spot_desc, sp.dsl_path AS dsl_path,
       collect(s.name) AS scenes
ORDER BY spot_id LIMIT 200;
```

`description` 为空的 Spot 记下来，2c 补。有 `dsl_path` 的 Spot 已建模——它的房间在 svg 里的位置没有新证据不动。

**1c. 找平面图、解析**：`ls 07_场景美术/<loc_id>/`。有 `<loc_id>.svg` 就解析一遍（不进 Blender）：

```bash
uv run python .claude/scripts/svg_plan.py <loc_id> --json -
```

拿到房间表（kind / 归属 / bbox / 面积 / ground）、门窗、分区、报警、`view_box`。对账三样：文件 `viewBox` 与解析 `view_box` 一致（不一致 = 没 `--fit-viewbox`）、svg 的 `data-spot` 集合与 1b 的 Spot 集合（多出的 Spot 要画房间，多出的房间要问）、贴室内房间的 `open` 场地是否写了 `data-ground`。

**1d. 看现状（生成机上，可选）**：`blend_run.py build,plan,section --loc <loc_id>`——不需要任何 Spot 脚本就能跑，出平面图叠机位与每层剖面图。怀疑外壳叠错、门窗落错位、楼梯间没留洞时看这个；本机没有 Blender 就跳过，汇报注明「外壳未实看」。

### 2. 完成任务

**2a. 布局审查**（新地点首画、全量审阅时）：先定这个地点该长什么样——拉图上 Location `description`、Spot `description` / `name`、Scene `vibe`（「两层」「挑高」「临街」这类结构词是证据），再对 svg 逐房间核：位置、到最近房间的距离、门窗归属、尺寸是否合场所性质。判法与修法见规程 §4。

**2b. 画 / 改平面图**：写法、报警码、占位房间、开放场景分区全在规程 §2。几条总规矩：

- 单位米；向右 +x，**图面向上 +z**（离入口近的一边画在上面）。相邻两间留 0.2 m。
- 房间 `rect.room` 的 `id` 与 `data-spot` 写 Spot hexid；还没 Spot 的房间画成占位房间，**不挂 `data-spot`**（报 W06 是预期态，哪间被事件用到再由 event-stager 建 Spot）。
- 首画时把这类场所必然会有、叙事没提的房间一并画成占位（住宅的卧室、厨卫；餐饮的后厨、卫生间；场馆的卫生间、更衣室……）。
- 室外场地 `data-kind="open"`，要圈功能分区（广场 / 步道 / 设施 / 服务点……），含不打算刻画的占位分区；体块只给没人刻画的分区。
- 门默认闭合；机位正对的入口 / 通道口要通道就写 `data-open="1"`。
- **尺寸按场所性质各取**，不给所有房间套同一组长宽；居家小是对的，营业场所小不合理。

**2c. 补 Spot.description**：对 1b 里 `description` 为空的 Spot，按它在 svg 里的房间写一句「这是什么区域、含哪些角落」（`电脑桌前直播位，床靠里墙，门口一侧是厨房角`）。非空的不改——归它的生产链。视觉与剧情不写进 description（视觉归 Scene.vibe/deco，剧情归 anchored_at.detail）。

**2d. 改房间尺寸**（来意「太小 / 太空」）：只动 svg，不碰 `.build.py`。锚定规则、贴墙件后果、前后对比图的做法见规程 §4；改完 2e。

**2e. 列出要交给 scene-setter 的改动**（改了已有房间的布局时必做）：哪个房间挪了 / 变了多大、哪扇门窗新开 / 挪了 / 封了、哪块分区改了红线、楼梯间有没有动。这份清单进汇报，scene-setter 按它的 §8 对齐脚本（家具贴墙重排、相机站位、灯位、窗外天光片）。

**主审**（交互式）：把 `--styled-svg` 预览（或 dashboard 节点卡里的平面图）与生成机上的 `section_L*.png` 交给用户看——布局对不对、房间够不够大、门窗开在哪、分区圈得合不合理。用户点头才进段 3。无人值守自己看完图、没有报警就往下。

### 3. 保存结果

**平面图落盘** → `--fit-viewbox` → 再解析一遍：报警除 W06 外清零才算画完。

```bash
uv run python .claude/scripts/svg_plan.py <loc_id> --fit-viewbox
uv run python .claude/scripts/svg_plan.py <loc_id>            # 复核报警
```

**Spot 补 description**（只补空值，多条用 `;` 分隔、`--multi` 单事务，写后读回）：

```cypher
MATCH (sp:Spot {id: '<spot_id>'}) WHERE sp.description IS NULL OR sp.description = ''
SET sp.description = '<一句话：这是什么区域、含哪些角落>';
```

本 skill 对图只写这一个字段。不建 Spot、不建 Scene、不写 `anchored_at`、不改 `dsl_path`、不写 status。

**验收**：

- svg 存在、viewBox 已 fit、解析报警除 W06 外为零。
- svg 里挂 `data-spot` 的房间集合 = 图上该 Location 的 Spot 集合（多出的房间只能是占位房间）。
- 该 Location 下 Spot 的 `description` 不再为空。
- 已建模 Spot 的房间没有被无证据挪动；动了的话汇报里有交给 scene-setter 的清单。

**汇报写清**：地点、房间表（名 / 归属 / 尺寸 / 门窗）、改了什么、占位房间几间（W06 条数）、要交给 scene-setter 对齐的清单、P3 与未归组事件（若有，指向 event-design）、外壳是否实看。

## 参考

- [references/plan.md](references/plan.md) — 平面图画法与报警、外壳怎么来、布局审查与改尺寸、命令、经验、用户已裁定、术语
- [场景美术 Schema](../../../00_init/Schema/场景美术/) — Location / Spot 节点字段、part_of / realizes 边
- [场景美术风格](../../../00_init/美术风格.md) — 只为对设计初衷时认调子，本 skill 不写视觉

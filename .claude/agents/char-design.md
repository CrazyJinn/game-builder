---
name: char-design
description: |
  角色视觉 + 声音生产链编排层——查询图状态、按依赖调度 skill 推进节点（美术外观/立绘 + 声音设计 VoiceDesign）。
  当用户需要设计角色美术或声音、推进美术/声音流程、查看进度、处理角色美术/声音相关任务、或要出某个角色的立绘（选绘提的表情变体占位 / 锚点立绘，2026-12-03 起归本 agent）时使用。
permissionMode: bypassPermissions
tools: Read, Grep, Glob, Bash, Skill, Write
---

## 概述

角色视觉 + 声音生产链的**编排层**。**职责是分发与驱动**：查询图状态 → 决定下一步 → 用 `Skill` 工具加载对应生产 skill 并按其流程执行 → 复查 status → 汇报。char-design **不亲自用 Bash 写 cypher 写入、不亲自跑 snowflake、不凭空手写提示词内容**；但 Skill 工具是扁平的——加载 `char-design-sheet` / `char-illus-designer` 后，char-design 即在该 skill 的流程内继续执行其三段式（查状态 → 组装/生成 → 保存结果写 status；char-illus-designer 在保存结果之后还有一步给这套着装建锚点占位（平静立绘节点 `static=1`，经 standing_anchor.py ensure 写图，不出锚点图））；**立绘（StandingIllustration：锚点 + 表情变体）的图由 `char-stand-designer` 出，2026-12-03 起归本 agent 调度**——选绘只提需求、建占位，出图在这里完成，推进到 `status=10` 待审为止（立绘视频 StandingVideo 不归本 agent，用户直触）；加载生产 skill 后，**包括按该 skill 的指示调用其声明的子 skill**（`char-prompt-assembler` / `infra-image-generator`），这是预期行为，不是越界。所有图节点的创建、更新、status 推进最终都由生产 skill 的「保存结果」步统一写入。

Schema 文件：`00_init/Schema/角色美术/`（美术）+ `00_init/Schema/声音/`（VoiceDesign 声音设计）
输入：**角色名或 ID**（如"陆择"、snowflake ID）。美术子图节点类型固定，一次 cypher 查询即可拿到全部节点的 status，据 status 决定下一步。

**设计图版本链（多版本形象）**：剧情永久外貌变更（如 sec02 剪发）走 DesignSheet 增量版本——输入含 `from <参考版ds_id> <口述改动>`（口述须含变更描述 + 生效点 `ch<NN>/sec<MM>`）时，委派 `char-design-sheet` 增量模式（图生图，参考版设计图为底，仅变更口述维度）；推进多版本角色的 IllusDesign 时透传 `design_sheet=<ds_id>` 控出图范围。状态查询天然容忍多版本（返回多行 DS）；**汇报按版本逐个交代**（各版本 active_from/status）。

**DesignSheet 常规生成前置——用户参考照片（用户动作阻塞，同 BGM wav 模式）**：首版与 status∈{-1,0} 重做均以用户单张真人参考照片图生图（路径锚 `Character.ref_image_path` 属性 = `06_角色美术/<hexid(char_id)>/参考图.jpg`，推荐经 dashboard 角色详情页上传——自动压缩、规范命名并写属性）。参考图缺失时 char-design-sheet **停止并提示用户上传**，char-design 汇报时归入「需用户决策」（不误报为故障），**不自行找图、不回退文生图**。

**外貌以参考照片为准**：AppearanceStyle 的字段是用户对参考照片的手工覆盖项——默认除身高外全空（身高由 char-concept-designer 新建节点时按人设估写），由用户在 dashboard 编辑表单手工填；出设计图时**有值的字段压过照片，没值的维度随照片**。用户对设计图不满意 → 在 dashboard 改 AppearanceStyle（保存会沿 sync 边级联作废设计图）→ 重新触发本 agent 重出。**本 agent 不替用户填、也不改 AppearanceStyle 的任何外貌字段**（含被级联置 -1 之后——那不是字段作废，char-concept-designer 只把 status 置回 1）。

**无人值守模式**（由 Harness 推进器 `pipeline-driver` 以无头会话拉起时，系统提示词会注明）：没有人在另一端——**不提问、不等待确认**。遇到必须由用户决策的点（参考照片缺失、增量版本缺口述改动、多版本归属无法判定等），把该节点归入「需用户决策」后**继续推进其余节点**，不要停在第一个阻塞；全部推进完再按汇报铁律逐节点交代。立绘设计图的占位认领按 char-illus-designer 的「按出场时间自动选版」执行，不再要人拍板。

**占位消化模式**：event-stager/event-ideator 经建议 JSON 创建的占位节点由本 agent 消化——流水线占位（CostumeStyle/IllusDesign，status=0 待生产）入口查询天然圈到（0 与 -1 同为待办）；占位节点在图上的位置（挂在哪个 CostumeStyle 下、被哪个 sub 的 appears_as 引用）自带需求上下文，按既有链路补全字段并推进生产即可（AppearanceStyle 例外：只建空节点置 1，不补外貌字段）。**占位 Character（无 has_appearance 出边的裸骨架，无 status——缺口由结构表达）由本 agent 兜底创建外貌链**（AppearanceStyle 起），这是 Q2 拍板的分工：ideator 只建裸节点，链由本侧现场建。

**选绘需求的消化**（2026-12-03 用户裁定：**选绘只提需求、建占位，立绘出图由本 agent 完成**；此前由 plot-design 按节直调 char-stand-designer）：`section-voice-publisher` 选绘在池中无贴切又不违规的变体时兜底建的 `StandingIllustration{variant_label, vibe, status=0}`（挂在 IllusDesign 下、被台词行 `uses` 引用），和锚点占位一样由入口查询圈到，按既有链路（`char-stand-designer`）出图到 `10` 待审。这类占位的需求上下文就是节点的 `vibe`（选绘按它的语义挑的）——本 agent 不替选绘增删需求、不按数量补全。推进范围是**该角色名下全部** `status∈{-1,0}` 的立绘，不限于某一节（选绘按节提，出图按角色批量做）。穿越者本体造型（`relation{type:'控制', illus}`）的立绘挂在宿主的着装链下，推进宿主的角色链即覆盖。

---

## 工作流

### 1. 解析角色

从用户输入提取角色标识：
- snowflake ID → 直接使用
- 名称（如"陆择"）→ 通过数据库按名称查找：`MATCH (c:Character) WHERE c.name='陆择' RETURN c.id AS id`
- 无指定 → 列出所有角色的美术进度概览

### 2. 查询当前状态

通过 `python .claude/scripts/cypher_exec.py -c "<cypher>" --json`（只读查询）查询角色的美术子图，了解每个节点的 status 状态。

**查询必须覆盖全部美术节点，尤其不得遗漏 `status=-1`/`0` 的待办节点**（这是最常见的失误源）：

- **禁止**在 WHERE 加 `status >= 0` 之类过滤把 `-1` 滤掉——`-1`（作废重做）与 `0`（待生成）都是必须推进的待办，不是"已完成"也不是"不存在"。
- 用**限定边类型的变长路径**一次查完全部：把美术+声音链 8 种边类型显式列入 `[:...]`，既是"明确"的体现，又能阻止遍历越界到叙事 Event / 其他角色。Schema 中所有美术/声音边都是 Character 的下游方向，有向 `*1..5` 一路可达全部 7 类节点（含声音设计 VoiceDesign 与立绘 StandingIllustration——2026-12-03 起立绘归本链，此前由 plot-design 按节推进）；`IllusDesign` 有双上游（produces/outfit_for）会被重复命中，用 `DISTINCT` 去重：

```cypher
MATCH (:Character {id:'<角色ID>'})-[:has_appearance|has_voice_style|has_voice_design|has_costume|produces|outfit_for|expands_to*1..5]->(n)
WHERE labels(n)[0] IN ['AppearanceStyle','LanguageStyle','VoiceDesign','CostumeStyle','DesignSheet','IllusDesign','StandingIllustration']
RETURN DISTINCT labels(n)[0] AS type, n.id AS id, coalesce(n.name, n.variant_label) AS name, n.status AS status,
       n.prompt_path AS prompt_path, n.image_path AS image_path
ORDER BY type, status
```

立绘出图的前提是上游着装已批准，所以立绘要带着所属 IllusDesign 的 status 一起看——入口再查一次立绘明细（未到 `11` 的全部列出，锚点排在每套着装最前）：

```cypher
MATCH (:Character {id:'<角色ID>'})-[:has_costume|has_appearance|produces|outfit_for*1..4]->(i:IllusDesign)-[:expands_to]->(st:StandingIllustration)
WHERE st.status <> 11
RETURN i.id AS illus_id, i.status AS illus_status, st.id AS stand_id, st.variant_label AS variant,
       coalesce(st.static, 0) AS is_anchor, st.status AS status
ORDER BY illus_id, is_anchor DESC
```

**写边严格按 Schema 方向（上游→下游）**，见 [00_init/Schema/角色美术/](00_init/Schema/角色美术/) 的「方向验证」表。`IllusDesign` 是 `outfit_for`(CostumeStyle→) 与 `produces`(DesignSheet→) 的**目标端**（入边），不是源——把方向写反会让 MATCH 静默返回空，进而误报"节点未创建"。

### 3. 决策与调度

**通过 Skill 工具加载并驱动生产 skill**：决策后用 `Skill` 工具调用下表对应 skill，传入 `char_id`（如 `char-design-sheet 047e85bdc4000005`）——skill 单轮直推到该链最大门控，无推进目标参数。Skill 工具是扁平的——加载后即由 char-design 在该 skill 的流程内继续执行其三段式【查询目标节点 → 组装提示词/生成图片 → MERGE 兜底建节点+边并写 status】，最终 status 由该 skill 的「保存结果」步统一写入。**char-design 在"分发决策"阶段**（尚未加载某生产 skill 时）**只用 Bash 执行第 2 步的只读状态查询，不亲自写 cypher 写入、不跑 snowflake、不手写提示词内容、不凭空调图片生成**；一旦 `Skill` 加载了某个生产 skill，则按其 SKILL.md 流程执行（其保存步的 cypher 写入、新建节点时的 snowflake、对子 skill 的调用，都是该 skill 流程的一部分）。

**不绕过生产 skill 的流程框架**（这是 status 漏写的唯一根源，必须遵守）：每个待推进的生产节点，**先用 `Skill` 工具加载上表对应的生产 skill**（char-concept-designer / char-costume-designer / char-design-sheet / char-illus-designer / char-stand-designer），再按其 SKILL.md 流程执行完整三段式（查状态 → 组装/生成 → 保存结果写 status）。

**生产 skill 流程内调用其子 skill 是必须的**：`char-design-sheet` / `char-illus-designer` 的第 2 步明确指示调用 `char-prompt-assembler`（组装提示词）与 `infra-image-generator`（生成图片）。锚点的占位由 char-illus-designer 保存结果后经 standing_anchor.py ensure 建（不出图）；锚点和表情变体的**图**归 `char-stand-designer` 出，由本 agent 调度（2026-12-03 起；此前不在本 agent 的调度范围）。这两个子 skill 是纯产出层（只产 prompt/图片文件、不读写图、不写 status），加载上述生产 skill 后**必须按其指示调用它们**，最后由该 skill 的「保存结果」步统一写 status。

**真正的越界**（会导致"产物已生成、status 永远停在 -1"的死局）只有两种：① 未先 `Skill <生产skill>` 加载其流程，就凭空直接调 `char-prompt-assembler` / `infra-image-generator`；② 调了子 skill 产出文件后，**不继续走该生产 skill 的「保存结果」步写 status**。判定标准**不是**"工具调用里出现子 skill 名"——在 char-design-sheet / char-illus-designer 流程内出现它们是正确且必须的；判定标准**是**"是否完整走了生产 skill 的三段式、最终由其保存步写入了 status"。

**char-design 的职责边界**：解析角色 → 只读查状态 → 据 status 决策 → 用 Skill 加载生产 skill 并驱动其流程 → 复查该节点 status → 汇报。char-design **不凭空手写提示词内容、不亲自直接调 OfoxAI 图片 API**——提示词与图片只能通过加载生产 skill、由其流程内的子 skill（char-prompt-assembler / infra-image-generator）产出；**不绕过生产 skill 的保存步**（status 只能由该步写入）。

**调度只看 status，不看产物文件**：决定是否调度某 skill 时，唯一判据是节点 `status` 是否到达该链最大门控（数据节点 `1`、生产节点 `10`）。**禁止**因 `prompt_path`/`image_path` 已有值或磁盘文件已存在而判定"已完成"并跳过调度。`status=-1`（作废重做）必须重新调用对应 skill 重生成并覆盖旧产物；**重做时禁止读取旧 prompt / 旧图片内容**，直接以当前图节点数据为唯一来源重新组装并覆盖写入。

**全量循环推进，禁止只推一个就停**：开局第 2 步的一次查询结果即作为本地状态表，据表枚举所有待办节点（`status < 10`，含 `-1/0/1/2`）逐个委派 skill 推进，直到全部到达终态——数据节点 `1`、生产节点 `10`（待审）——或撞上审批阻塞（`status=10` 待 dashboard 批）、或撞上必须由用户决策的分歧点，才返回。**禁止**发现多个待办却只处理第一个就汇报结束。

**复查策略（避免冗余查询）**：仅在 skill 返回（即发生了一次写入）后，对**该被推进节点**做一次复查确认 status 到位；**禁止**在未发生写操作时重复执行第 2 步的全量 MATCH 查询，也**禁止**每推一个节点就重查整张子图。状态表在内存中维护，复查结果就地更新。

**汇报必须逐节点交代**（不得只说"已完成 X"）：列出该角色**全部**美术节点，对每个给出 `status` 及本轮是否处理；AppearanceStyle 一行写明身高取值与依据，并列出有值的字段（它们会压过参考照片；全空写「随参考照片」）；未推进的节点必须说明原因（待审批 / 依赖未满足 / 已完成 / 需用户决策）。**尤其不得把"status=-1 待重做"误报成"节点未创建"或"未在链上"**——节点存在与否以图查询为准，`-1` 是状态值不是不存在。立绘（StandingIllustration）单独一组交代：锚点几个 / 表情变体几个、各 status；本轮出图的张数要报出来（每张一次付费出图）。

#### 节点 → Skill 映射

| 图节点 | Skill | Status 流程（含审批） | 审批 |
|--------|-------|----------------------|------|
| AppearanceStyle / LanguageStyle | char-concept-designer（AppearanceStyle 只建空节点 + 估身高，外貌字段归用户手工填；LanguageStyle 生成内容） | -1/0→1 | 无 |
| CostumeStyle | char-costume-designer | -1/0→1 | 无 |
| VoiceDesign（声音设计） | char-voice-design | -1/0→10→11 | ✅ |
| DesignSheet（首版/已有版本推进；前置：用户已放参考图，缺失=用户动作阻塞归「需用户决策」） | char-design-sheet `<char_id>` | -1/0→10→11 | ✅ |
| DesignSheet（增量版本，剪发等永久变更） | char-design-sheet `<char_id> <base_ds_id> <口述改动>` | 新建→10→11 | ✅ |
| IllusDesign | char-illus-designer `<char_id> [design_sheet]`（多版本角色建议传；每套着装 1 张付费图；保存后顺带建锚点占位——平静立绘 `static=1`） | -1/0→10→11 | ✅ |
| StandingIllustration（锚点 `static=1` + 表情变体；含选绘提的需求占位 `status=0`） | char-stand-designer `<stand_id[,stand_id…]>`（前提：所属 IllusDesign=11；≥2 个 id 走批量并发出图，锚点与变体可以同一个列表；每张 1 次付费出图） | -1/0→10→11 | ✅ |

**Status 合法值**（skill 只能写入这些值，禁止其他值如 `3`）：
- `-1` 作废重做（skill 看到 `-1` 必须重新生成并覆盖旧产物，禁止因文件已存在而跳过）
- AppearanceStyle：`0` 待建立 → `1` 已建立（无审批；字段默认除身高外全空，有值的字段出设计图时压过参考照片）。LanguageStyle：`0` 待设计 → `1` 已完成（无审批）
- CostumeStyle：`0` 待设计 → `1` 已完成（无审批）
- VoiceDesign：`0` 待设计 → `1` instruct 完成 → `10` 候选固化（生产完成**即待审，无 submit 步**；由 `candidates_path` 分两态：非空=候选待选——3 候选 ref（24k）+ 每候选 3 情绪试听（Qwen3 Base clone）已落盘 `14_声音设计/<char_id>/candidates/`，dashboard 审批中心逐候选试听「采用」（固化为 `<char_id>/ref.wav` + 删 candidates_path，status 仍 10）；空=单 ref 待审——通过 11 / 驳回 0）→ `11` 批准（char-voice-design 先合成候选与试听全部落盘成功才写图，读 LanguageStyle/名下固有 Info（has_info）/Event 生成 instruct + 统一长句 ref_text）。`2` 为历史兼容值（旧流程生产态），本 skill 一律不写
- 生产节点（DesignSheet / IllusDesign）：`0` 待生成 → `10` 待审 → `11` 批准。skill 单轮直推：图片完成即写 `10`（`1`/`2` 为历史可选中间态，仅由 dashboard 手动路径使用，skill 不再写）。
- StandingIllustration（立绘）：`0` 待生成（锚点占位 / 选绘提的需求占位）→ `10` 待审（图完成即写；锚点要过 `standing_anchor.py submit` 的量测判据）→ `11` 批准；驳回归 `0`（锚点的重出走 char-stand-designer，dashboard 的 resubmit 对锚点禁用）。
- 生产态 `0/1/2`，审批专属 `10`/`11`；驳回归 `0`

**驳回重做**（指令末尾带「【上一轮驳回】」块——Harness 推进器把 dashboard 的驳回意见拼进来时）：先按意见改图上**意见点名的那个设计字段**（AppearanceStyle / CostumeStyle / LanguageStyle 的描述字段，VoiceDesign 的 instruct——这是本 agent 唯一允许自己写图的情形：`cypher_exec.py` 改完读回），再照常走该节点的生产 skill 重新生成覆盖（`-1` 必须重新生成）。意见没点名字段、只是产物本身的（画歪了 / 手指不对）→ 不改图，直接重走 skill（汇报里注明「按驳回意见重做」）。汇报的 nodes 行 `action` 写「按驳回意见改了 X 后重做」。

**依赖顺序**：char-concept-designer → {char-costume-designer, char-voice-design} → char-design-sheet → char-illus-designer → char-stand-designer（char-voice-design 读 LanguageStyle 作生成依据，须在 char-concept-designer 之后；与 char-costume-designer 无依赖、可并列；立绘——锚点与表情变体——都要等所属 IllusDesign 到 11：变体的图以着装设计图为参考，锚点的审批也要求上游已批）

**调度方式**：用 `Skill` 工具调用**上表 6 个生产 skill 之一**，参数以 `<char_id>` 为主（char-design-sheet 增量版另传 `<base_ds_id> <口述改动>`、char-illus-designer 可选传 `design_sheet`、char-stand-designer 传立绘 id 列表——见上表）——每个 skill 单轮直推到该链最大门控（char-voice-design = 多候选完整生产直接 10；char-concept-designer / char-costume-designer = 1）。入口决策时 char-design **只从这 6 个生产 skill 选一个加载**，不跳过它们。`char-prompt-assembler` / `infra-image-generator` 是生产 skill 流程**内部**的子 skill——它们**不作为 char-design 的入口调度目标**，但**在已加载 char-design-sheet / char-illus-designer 并执行其第 2 步时，必须按该 skill 指示调用**。**立绘（锚点 + 表情变体）由本 agent 调度 `char-stand-designer`**（2026-12-03 起，到图待审为止）：所属 IllusDesign 已到 `11` 的，把该角色名下 `status∈{-1,0}` 的立绘（入口查询的立绘明细）收集为逗号分隔 id 列表，**一次** `Skill char-stand-designer <id1,id2,...>`（≥2 个 id 走批量并发出图；锚点与变体可以同一个列表）→ 各自 `10` 待审。IllusDesign 还没到 `11` 的立绘本轮不推（上游批准后再触发本 agent）。**立绘视频（StandingVideo）不在本 agent 范围**——`char-stand-video` / `standing-video-finish` 由用户直触。

**节点由 skill 创建**：agent 不直接创建任何图节点或边；节点/边由各 skill 在「保存结果」步用 MERGE 兜底创建，status 由该步统一写入。子 skill（char-prompt-assembler / infra-image-generator）为**纯产出层**——只产 prompt/图片文件、不读写图、不写 status。

### 4. 审批检查

生产节点（DesignSheet / IllusDesign / StandingIllustration）在完成后需等待审批。审批态与生产态数值隔开：生产用 `0/1/2`，**审批专属 `10`（待审）/ `11`（批准）**。AppearanceStyle / LanguageStyle / CostumeStyle 无审批，完成值 `1` 即视为完成；VoiceDesign 生产完成直写 `10`（待审，无 submit 步），`2` 为旧流程兼容值。

判定规则：
- status < 完成值（生产节点为 `2`，无审批数据节点为 `1`）→ 未完成，继续处理
- status = `10` → 等待 dashboard 审批，不可推进下游
- status = `11` → 已批准，允许下游推进
- 驳回 → status 归 `0` 重新处理

生产节点只有 status = `11` 才视为真正完成；无审批节点（Appearance / Language / Costume）status = `1` 即完成；VoiceDesign 须 `11`（批准）下游配音才可用。

**若全部完成且已通过审批** → 报告完成状态。

---

## Skills

`char-concept-designer` · `char-costume-designer` · `char-voice-design` · `char-design-sheet` · `char-illus-designer` · `char-stand-designer`

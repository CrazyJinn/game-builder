---
name: chapter-dialoguer
description: |
  推进 Section 图节点的定稿段：读成员事件的**已批**草稿（跑团草稿.md，tabletop-dialoguer 按事件产——一个 Event 一份，拍头【场景…｜block <scene_block_id>】拓扑契约；路径取 Event.draft_path；逐事件取材指纹自检，stale 的把该事件置 -1 回跑团重跑、不写定稿；分支事实以图 Choice/option 为准；已批的事件草稿是唯一创作土壤，事件草稿没全批的节先回去跑团 / 审草稿）→ 按事件发生顺序把各份草稿**节奏重写**逐句对话（非转写：剥离 DM 判定/量化附录等非叙事杂质、钉子句仅限事实锚、旁白/内心轨/sfx 量化纪律、感官句迁移）→ 产节级 台词.ink（人读/人改的唯一定稿格式，ink 方言 v4；跑团车道只用到其中与 v3 相同的那部分行型）→ ink_line_lint 量化门禁（比对源 = 全部成员事件的草稿）→ 写图 `SET sec.script_path + sec.status=10` 待审（dashboard 批准 11 后方可拆分配音）。
  双模式：常规创作 / 填充模式（只扩写 llm: 占位，其余行一字不动）。不兼容旧流程的小说.md / 历史提纲文件（2026-12-03 去除）。BGM 不归本 skill。本 skill 不拉跑团：事件草稿由 Harness 推进器 / tabletop-dialoguer 另行产出并经人在 dashboard 批准。
  服务跑团车道（成员事件的草稿是跑团草稿、status 全 11）。洗稿车道（成员事件的草稿是轻小说）的节级 ink 由 Harness 的洗稿器 ink-washer 从成员事件已批的事件级 ink 拼出，不经本 skill；plot-design 按成员事件的草稿路径与 status 取值分流。
  在需要为某节产定稿台词、或定稿含 llm: 占位需填充时使用（由 plot-design 编排触发）。
argument-hint: <section_id>
arguments:
  - section_id
allowed-tools: Read, Bash, Write, Edit
---

> **status=-1 = 作废重做**：当本节 `Section.status` 被重置为 `-1` 时（如 Section/Chapter 属性变更沿 has_section/produces 级联、成员事件草稿在 dashboard 被驳回或撤回〔dashboard 会一并作废所在节的定稿〕、事件草稿指纹 stale、或人工在 dashboard 驳回定稿），即使 `台词.ink` 已落盘，也**必须重新创作并覆盖**（定稿后写回 10 待审）。`-1` 明确表示有旧产物要覆盖，**禁止因文件已存在而跳过，也禁止读旧台词内容**，直接以当前图节点数据 + 创作土壤（成员事件的已批草稿——须先过指纹自检）为唯一来源重新创作。

# 节细节对话（Section 定稿态 · status=0/-1/10/11）

> **本 skill 服务跑团车道**：输入是成员事件**已批的跑团草稿**（`Event.status = 11`，草稿路径在 `24_跑团草稿/` 下）。洗稿车道的节——成员事件的草稿是轻小说、事件级 ink 已批（`Event.status = 11`，草稿路径在事件工坊下）——节级 `台词.ink` 由工作区 Harness 的洗稿器 `ink-washer` 拼出（推进器派发，或入口 skill `ink-washer` 直触），不经本 skill。

剧情创作流程的**定稿段**（节级第二环；第一环 tabletop-dialoguer 产跑团草稿——chapter-novelist 已软删 2026-11-20）。读创作土壤（本节**成员事件**的已批草稿**跑团草稿.md**——拍头【场景…｜block】行即拓扑契约），**从草稿打磨重写**逐句对话，产出节级 **`台词.ink`**——人读/人改的定稿 ink 方言（**机器可解析**：人工批准后由 section-voice-publisher 拆分进图）。

**跑团以事件为单位**（2026-12-06）：一个 Event = 一场戏 = 一份草稿，图上 `Event.status` 记它的草稿状态（`10` 草稿待审 → 人在 dashboard 批准 `11`；驳回 / 撤回 `-1`），`Event.draft_path` 记草稿相对 Harness 根的路径（`24_跑团草稿/ch<NN>/sec<MM>/[<分支签名>/]<事件hexid>/跑团草稿.md`）。本 skill 把一个节的**全部成员事件**（`Section -includes-> Event`，按 `start_time, order, id` 排）**已批**的草稿，按发生顺序打磨成一份节级 台词.ink。草稿在工作区 `Harness/`（Asset 仓库上一层目录里的 `Harness/`，下称**土壤根**）；`台词.ink` 落盘本仓库的 `25_剧本/ch<NN>/sec<MM>/`（下称**定稿目录**；编号目录；**创作/审阅区，非运行时**）。两者不在一处。

**已批的事件草稿是唯一的创作土壤**（2026-12-03 用户裁定去除兼容模式；2026-12-06 起草稿要审）：事件草稿没全批的节先回去跑团 / 审草稿；本 skill 不读 小说.md，也不读 `script_path` 指向的历史提纲 / 骨架文件。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| section_id | Section 节点 ID（snowflake） | 必传 |

## 流程（三段式：查状态 → 完成任务 → 保存结果）

> 本 skill 写图两处：定稿产出时写 `Section.status`（定稿态）+ `script_path`（段 3），成员事件草稿指纹 stale 时把它撤回（`Event.status 11 → -1`，1b-2）。不建任何节点；台词.ink 由本 skill 直接创作产出。编剧是高自由度创作任务，**无纯产出子 skill**——创作与写图都在本 skill 内完成。

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查询。

#### 1a. 解析 Section + 前驱校验

```cypher
MATCH (sec:Section {id:'<input>'})
OPTIONAL MATCH (ch:Chapter)-[:has_section]->(sec)
RETURN sec, ch
LIMIT 1
```

#### 1a-2. 模式判定（作废重做 / 常规创作 / 占位填充）

`script_path` 已有值时，Read 该 台词.ink 并检查是否含 `llm:` 行。**按 `Section.status` 判定**——`script_path` 有值不再等同于「已批」（节的 status 只管定稿，2026-12-06 起不再有「跑团待消费 / 已消费」的 1 / 2；旧定稿都还在的节多半带着上一次的 `script_path`）：

- **`sec.status = -1`** → 作废重做：整篇重新创作覆盖（见顶部注记）。
- **`sec.status = 10` / `11` 且含 `llm:` 占位** → 进入**填充模式**（直接走 §2b）：只扩写占位、其余行一字不动（占位的定稿拆分进图会被门禁拒绝，补齐后写回 10 重审）。用户流程是「占位 → LLM 填充 → 人工微调」，**禁止整篇重写覆盖手改**。
- **`sec.status = 10`**（无占位）→ 定稿待人工审：停止并提示（批准 11 后由 voice-publisher 拆分；驳回 -1 后才轮到本 skill 重做——编排层不会在 10 态调本 skill，此处为防御）。
- **`sec.status = 11`**（无占位）→ 定稿已批，停止并提示（防覆盖手改/已定稿；要重做先经 dashboard 驳回或用户明示）。
- **`sec.status = 0`**（待定稿）→ 常规创作流程：以成员事件的已批草稿为土壤常规创作并覆盖（前置见 1b-2；旧 `script_path` 指向的是上一次的定稿，不读）。
- **`sec.status = 1` / `2`** → 退役值（跑团待消费 / 已消费，2026-12-06 起不再有）：停止并提示先迁移——`python ../Harness/pipeline-driver/scripts/pipeline_driver.py migrate --apply`（幂等）。
- **其它值** → 停止并原样报告 status。

#### 1b. 创作土壤 + 章级依据（图）+ 查创作上下文

**先读创作依据**：
- **创作土壤**：按 1b-2 的查询拿到每个成员事件的 `draft_path`，逐个 Read（土壤根 + `draft_path`；按查询给出的发生顺序）——拍头 `【场景：地点·时间｜block <scene_block_id>】` 行是拓扑契约（场景块 id 唯一来源，同机位多拍同 id——跨事件也一样——按拍序合并为场景块，照搬不改写）；DM 旁白 + 台词行 + 内心轨是创作土壤；**每份草稿头部的取材指纹块、首行标题（`# chNN/secMM 节标题 · 事件标题 · 跑团草稿`）与文末内部附录（DM 判定/量化对照/机制发现）不是土壤，打磨时整体剥离**。

再查图（角色 LanguageStyle 同前 + **分支骨架**——分支事实权威在图 Choice/option，必查：`MATCH (sec:Section {id})-[:includes]->(e:Event) OPTIONAL MATCH (e)-[:presents]->(choice:Choice) OPTIONAL MATCH (choice)-[op:option]->(target:Event) RETURN …`，Choice 的 options/label/去向以此为准核对草稿结构）。

再查图：

```cypher
// 出场角色 + 语言习惯（创作对话的核心依据）——图关系遍历，不按名字列表猜：
// 本节 includes 的事件 ← 参与的角色；控制对端（灵魂）随宿主入场——
// 台词轨用宿主 LS、内心轨用控制者 LS（称谓规则的语言侧对应）
MATCH (sec:Section {id:'<input>'})-[:includes]->(e:Event)
MATCH (e)<-[:involved]-(host:Character)
MATCH (char:Character) WHERE char = host OR (char)-[:relation {type:'控制'}]->(host)
OPTIONAL MATCH (char)-[:has_voice_style]->(voice:LanguageStyle)
RETURN DISTINCT char, voice
LIMIT 20
```

#### 1b-2. 成员事件与草稿 + 逐事件取材指纹自检（填充模式只做查询、跳过自检）

**创作土壤只有跑团草稿一种**：成员事件各一份、都已批。先查成员事件与它们的草稿路径（填充模式也要查——扩写时按这份清单读草稿找对应的那一拍）：

```cypher
// 成员事件与草稿，按发生顺序（includes.order 只是创建序，不以它排时间；箭头按 Schema：Section → Event）
MATCH (sec:Section {id:'<input>'})-[r:includes]->(e:Event)
RETURN e.id AS id, e.title AS title, e.status AS status, e.draft_path AS draft_path,
       e.start_time AS start_time, r.order AS ord, e.condition AS condition
ORDER BY start_time, ord, id
```

**前置判定**（常规创作模式；不满足就停止并如实报告，不动图）：

- 没有成员事件 → 报「空节」。
- 有成员事件 `status = 10`（草稿待审）→ 报「事件草稿待审：先在 dashboard 的事件草稿审阅页（`/approvals/event/<事件id>`）批 / 驳」。**定稿只能用已批（11）的草稿**。
- 有成员事件 `status` 是 `0` / `-1` / 空 → 报「事件草稿还没出 / 被驳回：先跑团——Harness 推进器 `pipeline_driver.py run`，或 `tabletop_runner.py run --event <事件id>`；跑完还要在 dashboard 批准」。`condition` 带 `choice:` 的另注一句「本周目没落子的支线要先 `tabletop_runner.py pick`」；`status` 为空多半是还没细化（没有演出节拍），报待细化（event-design）。
- 全部 `11`，但有 `draft_path` 为空、或土壤根下没有这个文件 → 报「图上记的草稿路径对不上文件」，停止。

**必过指纹自检**（草稿是纯文件产物，新鲜度由内容指纹保证——status 只标记「产出过 / 批过」，不实时反映素材变动）。逐个成员事件各做一次：

```bash
# 路径相对 Asset 根；零 LLM 调用、不写图。R = ../Harness/tabletop-dialoguer/scripts/tabletop_runner.py
# 1) 圈定素材（与 tabletop-dialoguer 守护进程同一条查询——直接调它的子命令取，不手抄 Cypher）
python $R materials --event <事件id> > .tmp/novelist/<sec_id>_<事件id>_materials.json
# 2) 自检（同源脚本,归一化规则与生成侧一致;参数名 --novel 是脚本的历史命名,传的就是这个事件的 跑团草稿.md）
python "${CLAUDE_SKILL_DIR}/../../scripts/fingerprint.py" check --novel "<土壤根>/<draft_path>" --in .tmp/novelist/<sec_id>_<事件id>_materials.json
```

- **全部 exit 0（新鲜）** → 草稿可用，进入段 2 打磨。圈定内未标注（未使用）的素材不算 stale，属常态。
- **任一 exit 1（stale：已记素材变动 / 被删，或图上新增了指纹头未记的演出拍）** → **停止，不写定稿**。把 stale 的那些事件草稿撤回重跑（它们回跑团管线的入口；所在节此时在 0 / -1，定稿不需要另作废）：

  ```cypher
  // 只动已批的：stale 的事件 11 → -1；带 WHERE 守卫，语句幂等
  MATCH (e:Event) WHERE e.id IN ['<事件id1>', '<事件id2>'] AND e.status = 11
  SET e.status = -1
  LIMIT 50
  ```

  写后读回核对（`MATCH (e:Event) WHERE e.id IN […] RETURN e.id AS id, e.status AS status`），然后产出报告退出：哪些事件 stale（stale 明细）、已置 `-1`、「等跑团重出草稿（Harness 推进器 `pipeline_driver.py run` 或 `tabletop_runner.py run --event <事件id>`）并在 dashboard 批准后，再调本 skill 打磨定稿」。其余事件不动。

### 2. 完成任务（从草稿打磨细节对话）

按**事件发生顺序**（1b-2 的查询顺序）把各份草稿接起来，再按拍头 block 合并出场景块、逐场景段，据角色 LanguageStyle 与事件脉络，**从草稿打磨重写**逐句对话写入 `台词.ink`。一份草稿接一份：前一份的结尾与后一份的开头之间要有过渡（各事件是分开演的，衔接处可能生硬——打磨时补一句时空切换或可见动作的旁白接上，不改事实与顺序）。

#### 从草稿打磨台词的纪律（节奏重写，非转写）

> 打磨 = **为逐行点击/逐行语音播报重写节奏**。跑团草稿的台词已是对话体但为「会话流」优化（自然长、口语拖尾、轮转松散），台词行为「点击」优化——把草稿台词原样誊录进 ink 是本 skill 头号病灶（量化门禁拦截，见下方 ink_line_lint）。

- **草稿里的非叙事杂质**：每份草稿头部的取材指纹块与标题行、文末内部附录（DM 判定/量化对照/机制发现）整体剥离不进 ink；DM 旁白散文按旁白纪律压缩改写（非搬运）；草稿「（沉默）」可转 silence 处理或删；`inner`（内心）按内心轨纪律限量重写。
- **拓扑契约权威 = 草稿块标注**（拍头 `【场景：…｜block <scene_block_id>】`——同机位多拍合并为同一 ink 场景块，跨事件同理，段边界由行序承载），照搬为 ink `=== <id> // <名>（<时段>）`，不改写不自创；**分支事实权威 = 图 Choice/option**——草稿结构与图分支冲突时报 **FAIL**（见下方创作质量自检），不静默对齐。

- **立场守恒（收窄）**：事实、事件顺序、情感极性、节拍位置零变化——**措辞不在守恒范围**（措辞守恒=搬运，违门禁）。只做节奏转换（跑团会话流 → 点击节奏），不改剧情、不加私货反转。
- **旁白纪律**：行长、连排、与说话行的比例都受方言规范的量化门禁约束（上限见它的默认值表；创作目标一行 ≤15 字）；旁白只写三类——时空切换（到了哪/几点）、可见动作（谁做了什么）、视线引导（看向哪）。**环境氛围、感官质感、比喻意象禁入旁白**（走下方感官句迁移）。
- **内心轨纪律**（控制者轨，换宿题材）：每个场景块与全文的行数受方言规范的量化门禁约束（上限见它的默认值表）；**必须口语化**——按控制者 LS 自问自答/糙话/即时吐槽，一句一口气，禁书面叙述句（反例：*关系户。手离键盘三分钟、回来顺手就点下一局的，靠什么进的队，比靠什么赢比赛清楚*——这是书面叙述句；重写如*这手离键盘三分钟还点下一局——哦，懂了，塞进来的*）。**入场券**：只写「说不出但玩家必须知道的信息」（反讽/误读/身份张力）；场面可自行读出的心理描写不拆轨。
- **钉子句沿用（收窄）**：钉子 = **事实锚**（*「陈默」两个字又快又顺*、*手是好的*）——原样进台词，读者跨层要认得同一根钉子；**意象句/氛围句不是钉子**（*温水攥出咯吱咯吱的响*、*空椅子在原地打转*）——转 sfx/动作行或删，禁原句入旁白。
- **感官句迁移规则**：草稿里 DM 旁白的感官/环境句，落点优先级 = **动作行（写进谁做了什么）> bed（持续声景）> sfx（点状，受限）> 删**；旁白不是感官句的落点。
- **对白重塑**：草稿对白按角色 LanguageStyle.speech_style（情绪为轴）重塑后进 say 行（草稿口语 ≠ 台词定稿）。
- **sfx 限量**：每个场景块与全文的数量、语义的字数都受方言规范的量化门禁约束（上限见它的默认值表）；语义 = 可检索物理短事件——名词+动词、无修饰（*门轴吱呀*、*键盘连点* ✓；*笔尖落在合同纸上*、*语音频道挂断的提示音* ✗ 改 *挂断提示音*）；没有必须标的点状声就不写——sfx 是重音不是配乐。
- **去 AI 味重工序在本层做**：台词层的库存句换角色性格推出的话、留白要有锚点。

#### 台词.ink 怎么写

写 ink 之前读方言规范 [ink方言规范.md](../section-voice-publisher/references/ink方言规范.md)。行型、舞台、分支、过场记号、硬约束与量化门禁的规则只在那里写，这里不重复。本 skill 在它之上只有下面这几条自己的做法：

- **块与分支的值从哪来**：场景块 id、场景名、时段照搬草稿拍头，stitch 名照搬草稿与图 Choice 的契约值（规范「命名契约」）；分支事实以图 Choice / option 为准。
- **说话人用 Character.name 原名**；pos 不进定稿（拆分时定）。
- **不出图的角色的台词**：priority 为 P5 的角色没有立绘、不上台，不写说话行，话写成一行旁白 `旁白:【角色名】:原话`（写法见方言规范「不出图的角色的台词」）；谁是 P5 看 1b 的查询带出的 priority。
- **占位**：常规创作完成后不应残留 `llm:` 占位——占位只用于「草稿暂存、下轮补写」，由本 skill 的填充模式扩写。
- **覆盖完整**：草稿全部场景块、分支、结局都要写，不得增删场景/分支。
- **情感递进**：每个场景内部情绪有起伏（不是平铺），对齐草稿场景块的结构与情绪推进的节奏。
- **落盘**：定稿目录 `25_剧本/ch<NN>/sec<MM>/台词.ink`（本仓库；编号目录：NN=chapter_no、MM=section_no 零填充）。`Section.script_path` 指向此 `.ink` 路径（项目根相对）。Write 自动创建章/节目录。创作土壤在土壤根下（工作区 Harness 的 `24_跑团草稿/…`，图上 `Event.draft_path` 记的路径），不往那里写东西。

#### 创作质量自检（发现草稿破碎 → FAIL 报告）

创作完成后自检，若发现**根本问题在创作土壤而非台词**——再怎么写也写不出合格对话，按根因分两路（都不落盘、不写 status，产出「结构性问题报告」）：

- **根因在草稿层**：场景帧要素矛盾 / 角色行止与钉子冲突 / scene 间无情绪推进（无 turning point/climax）/ 草稿块结构与图 Choice 分支冲突到无法提炼 → 报告标注「根因 = 草稿层」，点名涉及的事件（id、标题、草稿路径）与具体位置。**驳回事件草稿是人的决定**：报告里给出建议驳回哪些事件（dashboard 的事件草稿审阅页驳回，10 / 11 → -1；所在节若已有定稿会一并作废）， Harness 推进器 / 跑团守护进程重出草稿、人再批准后重新调本 skill。本 skill 不替人驳回。**与上游素材不足报告对称**——不硬凑烂对话交付。
- **根因在图素材**：分支 options 无戏剧本质差异（flavor 级 Choice）/ 拓扑死胡同或 ending 缺落点（图 option 指向的 Event 缺失）→ 报告标注「根因 = 叙事图」，提示用户跑 `event-ideator` 补全 Choice 分化或落点事件后重调。

> 通过自检才进段 3 写图。

#### 台词层量化自检（ink_line_lint，常规创作与填充模式均必过）

```bash
python "${CLAUDE_SKILL_DIR}/scripts/ink_line_lint.py <台词.ink> --novel <草稿1> --novel <草稿2> … [--inner <控制者轨名>]
```

程序判方言规范「量化门禁」的各条——旁白行长、旁白连排、旁白多于说话、内心轨与 sfx 的量，阈值取规范默认值表里的数，命令行参数可以放宽——外加只属于跑团车道的**搬运率**：旁白与内心轨行对草稿原句的搬运，比对源是这个节全部成员事件的草稿，`--novel` 每份草稿传一次，上限同在默认值表。规则本身不在本 skill：脚本调的是方言规范的机器侧实现。**exit 1 = 门禁拦截**——逐条看违规明细就地修后重跑至 PASS；填充模式扩写行同样受检。书面腔内心轨无法程序判，人工按控制者 LS 抽检。

#### §2b 占位填充模式（1a-2 判定进入；只扩写占位，其余行一字不动）

1. Read 台词.ink 全文 + 出场角色 LanguageStyle（同 1b 查询——扩写的语言风格依据）+ 成员事件的草稿（1b-2 的查询给出清单与顺序；填充模式不做指纹自检）。
2. 逐个 `llm:` 占位：按**上下文**（前后文 + 占位提示语 + 成员事件草稿里对应的那一拍 + 角色 LanguageStyle + 情感弧）扩写为正式 `旁白:` / `角色名:` 行——可一拆多行（如一句占位扩成旁白+对话），扩写内容须完全兑现提示语意图并丰满。
3. **替换写回**：占位行删除、扩写行就位；**其余已有行（含场景块/bed±/sfx/选择/分支/结局）一字不动**——这是手改保护，违者破坏用户内容。
4. 自检：对写回文件跑 `parse_ink`（0 报错、llm_hints 空、bed 配对闭合——Bash `python -c "import sys; sys.path.insert(0, '<skill>/../section-voice-publisher/scripts'); import script_splitter as sp; p=sp.parse_ink('<ink_path>'); assert not p['llm_hints']; print(p['rows'].__len__(), 'rows')" ` 或等价方式）。
5. **写回定稿态**（sec.status=10 重审——扩写为实质内容变更，统一回待审关口，只写此字段）：

```cypher
MATCH (sec:Section {id:'<sec_id>'}) SET sec.status = 10;
```

6. **汇报**：填充 N 处 + 每条「占位提示语 → 扩写成文」前后对照表，提示用户到 dashboard 审批（批准 10→11 后才可拆分配音；也可进定稿编辑器微调，保存即 11）。**填充模式不走创作质量 FAIL**（定稿主体是用户的，不重评结构）。

> 常规创作模式下若确有拿不准的句子：写 `llm:` 占位（产出照常写 10 待审——split 门禁拒绝含占位拆分，天然防漏），下轮本 skill 自动进填充模式补齐（写回重新置 10）。

### 3. 保存结果（写图：SET Section.script_path + status=10，不建节点）

```cypher
MATCH (sec:Section {id:'<sec_id>'})
SET sec.script_path = '<script_path>',   // 25_剧本/.../台词.ink  ← 字段名以 Schema/剧情/Section.md 表为准
    sec.status = 10;            // 定稿产出待审（-1 作废节经此恢复到待审）
```

> BGM 不在本 skill 职责内：BgmTrack（Scene-has_bgm->BgmTrack）由 **scene-design agent 编排 `bgm-designer`** 统一管理（缺口兜底、描述生成、wav 归档检测），plot-design 与本 skill 均不查不调。

**status 写入**：固定 `Section.status=10`（定稿产出**待审**——人工在 dashboard 批准 10→11 后才允许拆分配音/选立绘；驳回 10→-1 由本 skill 重做；人工微调走 dashboard 定稿编辑器，保存即 11 免审）；创作质量 FAIL、或成员事件草稿不全 / 有 stale → 不写 status（见 1b-2 与段 2）。成员事件草稿之后在 dashboard 被驳回或撤回时，dashboard 会把所在节的定稿（10 / 11）一并作废成 `-1`，下一轮回到本 skill 重做。

最后汇总：用了哪几个事件的草稿（事件 id、标题、草稿路径）、定稿 `Section.script_path`（台词.ink）、`Section.status=10`（待人工审）、说话行/旁白行/场景段计数。若触发创作质量 FAIL 或草稿不全 / stale，汇总相应报告而非定稿路径。

## 参考文档

- 剧情 Schema：[00_init/Schema/剧情/](../../../00_init/Schema/剧情/) — Section（定稿态载体）/ Event（`status` 草稿状态、`draft_path`）/ LineAudio 逐句行/produces{order}
- 上游：[tabletop-dialoguer](../tabletop-dialoguer/SKILL.md)（按事件产跑团草稿.md——已批的事件草稿是唯一创作土壤；chapter-novelist 已软删 2026-11-20，它留下的兼容模式 2026-12-03 去除）；全图推进器 `Harness/pipeline-driver/`（推进器 `run` 或 `tabletop_runner.py run --event <id>` 重出被驳回 / 作废的事件草稿）；自检脚本 [fingerprint.py](../../scripts/fingerprint.py)（共享）
- 下游：[section-voice-publisher](../section-voice-publisher/SKILL.md)（sc=11 已批后拆分进图 + 配音）；拆分解析器 [script_splitter.py](../section-voice-publisher/scripts/script_splitter.py)（parse_ink——机器侧权威）；方言规范 [ink方言规范.md](../section-voice-publisher/references/ink方言规范.md)（唯一出处：写 ink 前读它）

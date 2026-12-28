---
name: section-voice-publisher
description: |
  把单节已批定稿（Section.status=11 的 台词.ink）拆分进图、逐句选立绘并克隆 TTS 语音：script_splitter 拆分对齐（幂等）→ LLM 逐句判 emotion/clone_mode/tts_text 变体 + 选立绘（portrait_binder 候选池与建边，缺变体兜底建 status=0 占位——选绘只提需求，出图归 char-design）→ Qwen3 Base Voice Clone 逐句克隆（env/.venv-qwen）→ 行级写回 status=10 待审。
  母带唯一权威 = 行属性 master_path（15_声音/<ch>/<block>/<行_hexid>.wav）；不拷运行时副本（发布归 chapter-publisher）。
  在单节定稿已批、需要拆分/选绘/配音或重配被驳回/已改句时使用（由 plot-design 单节聚焦触发）。
argument-hint: <section_id>
arguments:
  - section_id
allowed-tools: Read, Bash, Write, Edit
---

# 节级拆分进图 + 配音发布（Section 定稿态 → 逐句 LineAudio → 行级 TTS）

把**单节已批准定稿**（`Section.status=11` 已批 的 `台词.ink`）先**拆分对齐进图**（逐句 LineAudio 节点 + `Section-[:produces {order}]->LineAudio`），再对图中 say 行按需克隆 TTS 语音，行级结果写回图节点属性：
按本节出场角色 `VoiceDesign`，用 [voice_clone_runner.py](scripts/voice_clone_runner.py) ensure-ref 出/复用 ref_audio → 同脚本 `publish` 逐句 clone（Qwen3 Base Voice Clone，输入 tts_text 变体承载情绪，均 env/.venv-qwen）→ 母带落图行 `master_path`（`15_声音/<ch_hexid>/<block_hexid>/`，jobs 已带路径），再用 [voice_bundler.py](scripts/voice_bundler.py) `bind-graph` 给每个（重）生成行写节点属性（`status=10` 待审）。**不拷运行时副本**：dashboard 逐句审批试听直接读母带 `15_声音/`；`99_game/assets/voices|sfx` 只由 chapter-publisher 发布时按 `status=11` 收录（`voice_bundler.py publish`），未批音频不进成品目录。

> **拆分幂等**（script_splitter.py 对齐算法）：台词.ink 与图行按签名（op+who+text）difflib 对齐——未变行原样保留（级联 -1 的未变 say 行且 wav 在 → 恢复 10，**resubmit 微调回路下未变行连 status 都不动**，已批 11 保持）；text 变化行沿用节点置 0（voice key 不变覆盖 wav）；定稿新增行建新节点（order 取上下句中点，**单句插入不丢任何行**）；定稿删除行 DETACH DELETE。order 中点耗尽时全节重排（order 不进 voice key，安全）。
> **行身份 = 节点雪花 id**（voice key = hexid(它)，永不复用）——md 插入/删除/移动行不改变其他行的 key，旧 wav 不成孤儿。

## 参数

| 参数 | 说明 |
|------|------|
| section_id | Section 节点 ID（snowflake）。查 Section 定稿态 + 所属 Chapter（算 stem）+ 逐句行 |

## 前置条件

- 本节 `Section.status=11`（定稿已批：dialoguer 产出置 10、dashboard 批准置 11）；`-1` 作废态先重走 chapter-dialoguer 定稿；`10` 待审态等 dashboard 人工批准（含 `llm:` 占位的由 chapter-dialoguer 填充模式补齐后再审）；`0` 未定稿先走定稿链——成员事件的草稿由 Harness 推进器 / tabletop-dialoguer 另行产出、人在 dashboard 批准（`Event.status=11`）后，chapter-dialoguer 才打磨定稿。否则停止并按态提示。
- 须已组章（母带目录的章段依赖章；章无 status 起组章即结构就绪）。自由节（无所属章）不可拆分配音，先在 dashboard 组章。
- 本节出场角色的 `VoiceDesign.status=11`（声音已批）。未就绪（无 VoiceDesign 或 status≠11）角色**警告跳过**（该角色 say 行保持 status=0 待配，运行时静默不播），提示先经 `char-design` 跑 `char-voice-design` 并审批，不阻断其他角色配音。

## 流程

### 1. 查 Section 产物链 + 所属 Chapter + 本节角色 VoiceDesign

```cypher
// (1) Section 定稿态 + 所属 Chapter（算 stem）
MATCH (ch:Chapter)-[:has_section]->(sec:Section {id:'<section_id>'})
RETURN sec, ch;
```

- `sec.status≠11` → 停止（先定稿审）。
- 出场角色 = 图行 distinct `who`（首拆图无行时读 `台词.ink` 的说话行 `who` 集合），其 VoiceDesign 沿图关系查（出场角色 → 在本节场景发生的事件中 involved）：

```cypher
// (2) 本节出场角色 VoiceDesign——图关系遍历，不按名字列表猜
MATCH (sec:Section {id:'<section_id>'})-[:includes]->(e:Event)
MATCH (e)<-[:involved]-(c:Character)
OPTIONAL MATCH (c)-[:has_voice_design]->(v:VoiceDesign)
RETURN DISTINCT c, v;
```

- `v.status≠11` 的角色警告跳过（不写进 profiles）。
- **章目录段**：`hexid(Chapter.id)`（16 位小写 hex，tasks-from-graph 已在 jobs 里带 `master_path` 全路径，无需自算——章 title 改名零漂移）。

### 2. 拆分对齐进图（幂等——每次配音前必跑）

```bash
python "${CLAUDE_SKILL_DIR}/scripts/script_splitter.py" split \
  --section '<section_id>' \
  --report '.tmp/split-<stem>-sec<MM>.json'
```

- 前置：Section.status=11（脚本自校验）。解析失败（md 格式违例）→ 脚本报**行号+原文**，就地修 md 后重跑（**不要**绕过拆分直接配音）。
- 读报告：`created/updated/deleted/restored/reordered` 计数与 warnings（Scene 缺失等）。**首次拆分** = 全部 created；**微调重拆** = 仅 updated（被改句）；**级联重拆** = restored（恢复 10）+ 0（重配）。
- 报告 warnings 里的 Scene 缺失 → 提示用户先跑 scene-designer 建场景（stages 边缺不阻塞配音）。

### 2b. （已并入 portrait_binder）选绘候选与建边

> 演出层（立绘选择）在配音判断期完成：候选池查询与新变体兜底建、uses 边建立全部由 [portrait_binder.py](scripts/portrait_binder.py) 承担（3a 的 `candidates` + 3c 的 `apply`），本 skill **不手写选绘 cypher**。

### 3. 算 tasks（挑行 → LLM 判 emotion + 产 tts_text 变体 → 写 tasks JSON）

#### 3a. 挑行算任务（图查 say 行 status=0）

```bash
python "${CLAUDE_SKILL_DIR}/scripts/voice_bundler.py" tasks-from-graph \
  --section '<section_id>' \
  -o '.tmp/voice-tasks-<stem>-sec<MM>.json'
```

`tasks-from-graph`：图查 `say 且 status∈{0,-1}` 的行（待配/被驳回/stale 拆分时已归一为 0；-1=拆分恢复判定之外的作废行）→ 按 produces.order 遍历切块推导 scene_block_id → 产出 `{char: [{key, text, scene_id, node_id, clone_mode}]}`——**不含 emotion/tts_text**（下一步做）；`clone_mode` 透传图上现值（上轮 bind 终值或人工在 dashboard 改的值）作 3b 判别初值，null=从未判过（缺省 icl）。key = `<char>-<stem>-<scene_block_id>-<节点id>`。`--nodes <id,...>` 可只挑指定行（dashboard 重生成 deeplink 用）。

挑行后紧接着产**选绘候选池**（3b 的 LLM 读它做选绘判断）：

```bash
python "${CLAUDE_SKILL_DIR}/scripts/portrait_binder.py" candidates \
  --section '<section_id>' \
  -o '.tmp/portrait-candidates-<stem>-sec<MM>.json'
```

`candidates`：对待判 say 行按 (scene_block, who) 查候选立绘——沿 `Section→includes→Event→refines→SubEvent→anchored_at→Scene(块名)` 的事件 `→appears_as→IllusDesign` **直读形象**（版本判定已物化到写边时，读路径零推理、不做 active_from 过滤）再 `→expands_to` 列**已有变体**（含未出图 status<11 的，附 variant_label/status/vibe）。候选里的「平静」（`static=1`）是这套着装的中性站姿锚点、立绘视频的首帧——可以像别的变体一样正常选；新变体不要起名「平静」撞它。**控制者穿透**：who 在本块无 appears_as 授权且存在 `(who)-[:relation {type:'控制', illus}]->(host)` 出边时，直接取边上的 `illus`（穿越者本体造型锚）——穿越者内心独白镜头配穿越者本体立绘，不要求块内授权（穿透记入 warnings）；`chars[who].design_sheet` 带生效版本 `{id, notes}`（notes=形象改动描述，3b 新变体 vibe 须与其对齐）。`lines` 带每行 `current_stand`（现 uses 目标——重配句参考上轮选绘，语义同 clone_mode 初值），以及 `prev_stands` / `next_stands`（同角色在本场景块里前后各两句的 stand，旧到新；`stand: null` = 那一句也待判、还没定——已批但不在本次待判里的行也列）。`chars[who]` 另带额度与冷却适用性：`priority / cap / used / pool / budget_left / cooldown_applies`（含义见 3b 第 4 点的「冷却」「额度」）。候选里缺 vibe 的进 warnings（没有 vibe 判不了贴切与否）。报 `0 行待判` 时**跳过选绘**（3b 不判 stand、3c 跳过）。warnings 里的「无着装 IllusDesign」= 该角色着装链未建**或新形象版本的 IllusDesign 未建**（需 char-illus-designer 传 design_sheet 补），apply 无法为其建边——汇报并继续其他角色。

#### 3b. LLM 逐句判别 emotion + clone_mode + 产 tts_text 变体 + 选立绘（本 skill 的核心判断步骤）

**读本节 `台词.ink` 全文**（对话上下文）+ **选绘候选池** `portrait-candidates-<stem>-sec<MM>.json`（3a 产出），对 tasks 里的每个任务句做四件事：

1. **判别 emotion**（12 词表选一）：`平静` / `高兴` / `悲伤` / `愤怒` / `震惊` / `无奈` / `调侃` / `温柔` / `冷漠` / `紧张` / `恐惧` / `坚定`。判别依据：该句台词文本 + 前后对话语境 + 该角色在此刻的情绪走向。
2. **产 tts_text 配音变体**：在台词原文基础上做**仅标点/停顿级修饰**——按情绪加省略号（迟疑/喃喃）、叹号（惊讶/愤怒）、问号强化、破折号拖音、逗号停顿；**禁止增删改任何汉字**（运行时字幕显示原文 text，变体发声必须与字幕字面一致——加字会音字不符出戏）。原文已足够口语化时 `tts_text` 等于原文。强烈语气诉求（语气词/引导词，如「哼」「咦」「你说」）不写在变体里，而是建议作者写进台词.ink 原文（text 层改动走 stale 自动重配，字幕同步）。驳回句重配时变体保持原文级（标点至多微调），靠**同文本重采样**的韵律随机性换演绎——仍不满意说明是 ref 音色问题，回 char-voice-design 层调 instruct。
3. **判别 clone_mode**（演绎通道，二选一，缺省 `icl`）：
   - `icl`（ICL）：ref codec + ref_text 进 prompt，ref 韵律迁移——音色最稳；但**平静 ref 的韵律会压制文本语气信号**，迟疑/强情绪句演绎乏力。
   - `xvec`（仅说话人向量）：丢 ref 韵律，**文本语义完全主导语气演绎**；音色无损失（变体 C 实验验证），官方注明克隆相似度可能略降。
   - 判别依据：**迟疑/结巴/喃喃（省略号密集）、强情绪起伏（惊呼/崩溃/嘶喊/狂喜）、句内情绪反差大的句子 → `xvec`；平稳叙述、信息交付、日常应答 → `icl`**。emotion 词表与 clone_mode **不做固定映射**——同为「震惊」，轻讶短句 icl 足够、长嘶喊才需要 xvec；综合文本形态（标点密度/句长/情绪强度）与上下文判定。
   - tasks 项透传的 clone_mode 是**初值**：人工在 dashboard 改过的非缺省值视为意志表达，**除非与语境明显矛盾否则保留**；重配句参考上一轮模式——上轮 icl 被驳回/作废的非平静句优先改判 xvec（反之亦然）。

4. **选立绘（stand）**：为 tasks 里**每个**任务句选一张立绘，每句都写（`台词.ink` 演出层已与台词分离，选绘在此判定）。`uses` 边的含义是**这句台词期间角色所处的姿态**——立绘已是视频，运行时换了 stand 才播、没换就保持；所以默认相邻两句换视频，不换要有理由：
   - **按 vibe 的语义判贴切，不按标签字面**：候选池每个变体的 `vibe` 是它「表达什么」的唯一描述（情绪基调、强度、神态、身体张力）；`variant_label` 只是 2~4 字的显示名，字面相近不等于意思相近。逐个读候选的 vibe，与这句台词的氛围、强度、神态对照（判别依据：该句台词文本 + 前后对话语境 + 该角色在此刻的情绪走向），选语义最贴的；拿不准标签的意思时以 vibe 为准。**情绪贴切优先**——不为凑「不重复」选情绪不对的变体。已有变体：`"stand": "<stand_id>"`；候选含 status<11（未出图）的也可选——不阻塞配音。**选绘只提需求、建占位**（2026-12-03 用户裁定）：新变体建到 `status=0` 就完事，出图由 `char-design` 按角色完成（plot-design 不出立绘的图）。
   - **冷却**：同一角色在同一个场景块里，一个 stand 用过之后要隔两句别的 stand 才能再用（X、Y、X 违规；X、Y、Z、X 合规）。候选池每行的 `prev_stands` / `next_stands` 是同角色在本块里前后两句已定的 stand（包括不在本次待判里的），都要避开。换场景块、分支落点重新起算。`cooldown_applies` 为 false 的角色（P3 / P4 这类小池子且没有额度）不受冷却约束，直接选最贴切的。
   - **凑不出就提新变体**：池里没有贴切又不违规的 → `"stand": {"variant_label": "<简短词，字数/词性以 Schema 为准>", "vibe": "<该变体调性一句话：情绪强度/神态/身体张力——写法纪律见 [StandingIllustration.md](../../../00_init/Schema/角色美术/StandingIllustration.md)>"}`。提之前先逐个对照同着装已有变体的 vibe：语义上已经被覆盖的（同一情绪、同一强度、同一类神态）复用已有的，不另提；新变体的 vibe 要与已有变体在语义上区分得开（情绪不同，或同情绪但强度 / 神态 / 身体张力明显不同）——**同一情绪的不同动作或强度可以提，靠换情绪凑数不行**。新变体要落在该角色的剩余额度 `budget_left` 内。variant_label 避免与候选池已有标签重复（apply 会按标签去重复用已有节点）。**候选池带 `design_sheet.notes`（形象版本改动描述）时，vibe 的发型/形象细节必须与之对齐**——剪发后角色不得写「长发拂动」「拨弄刘海遮眼」等旧形象神态。
   - **确实无解就声明**：受冷却约束、又凑不出、额度也用完的，给该行写 `"repeat_ok": true`——与同角色上一句相邻的重复，运行时保持不动；隔句的重复会重播。两种都进报告，只在确实无解时写（没构成重复的 `repeat_ok` 会被忽略并记 warning）。**hide 后同 stand 再出场也要声明**：hide 不入图，选绘看到的是相邻重复；运行时槽空过，实际会重播。
   - **额度**：每套着装的表情变体数上限（不含平静锚点），按角色 priority 分档——P0 15 / P1 10 / P2 7 / P3 2 / P4 1，未评级按 P2（表见 [Character.md](../../../00_init/Schema/角色美术/Character.md)）。上限只在兜底建新变体时校验，不是要补到的数量。
   - 重配句（单句重配）先看 `prev_stands`：上轮的 stand（`current_stand`）还在冷却窗口内就不能沿用；不在窗口内、氛围也没变的可以沿用。
   - 旁白/narrate 行不选（tasks 只含 say 行）。**任何任务句不得缺 stand 字段**（3c 的 apply 会拒绝整个 tasks）。

**编辑 tasks JSON**（Edit 工具改第 3a 产出的文件）给每个任务项写入 `"emotion": "<词表项>"`、`"tts_text": "<变体>"`、`"stand": "<stand_id 或 {variant_label, vibe}>"`，xvec 句另写 `"clone_mode": "xvec"`（icl 句可省略，bind-graph 归一化缺省 icl），确实无解的重复句写 `"repeat_ok": true`。emotion 仅作图标注与 dashboard 筛选展示（Qwen Base clone 无 instruct 通道，不参与合成参数）；**情绪表达由 tts_text 变体承载，演绎通道由 clone_mode 承载，立绘选择由 uses 边承载**；缺 tts_text 回落原文。

> 重生成（被驳回/stale）句也要重判重写——驳回往往因为语气不对（**选绘同理**：氛围变了 stand 也要重判）。

### 3c. 应用选绘（确定性建边）

```bash
python "${CLAUDE_SKILL_DIR}/scripts/portrait_binder.py" apply \
  --section '<section_id>' \
  --tasks '.tmp/voice-tasks-<stem>-sec<MM>.json'
```

`apply`（先全量校验后单事务写图）：读 tasks 每项的 `stand` 字段 → ①新变体兜底建（同 IllusDesign 下同 variant_label 已有则**复用**不重建；否则 `StandingIllustration{variant_label, vibe, status=0}` + `expands_to`）②该行旧 uses 边 DELETE 后 `MERGE (l)-[u:uses]->(st) SET u.sync=false`（幂等替换，**不动 status/voice_key**——重选立绘不重配音）。

写图之前另有两道校验（冷却与额度），不过就整批拒绝、**未写图**：

- **冷却**：把图上现有的 `uses` 与本批选择合成完整序列检查——同角色在同一个场景块里，stand 用过要隔两句别的才能再用。违规的行必须自己带 `"repeat_ok": true`；单句重配把相邻行弄违规的也算，错归到本批那一行。不受冷却约束的角色（`cooldown` 报告的 `exempt` 清单）跳过。
- **额度**：建新变体不能把该着装的表情变体数顶过角色 priority 的上限（按标签复用已有节点的不占额度；同批新建的累加着数）。

- 读报告：`lines_bound`（应 = 本轮任务句数）/ `new_variants`（新变体清单——进段 7 汇报；它们是 `status=0` 的需求占位，之后由 `char-design` 按角色出图，plot-design 不出立绘的图）/ `reused_variants` / `repeats_declared` 与 `repeats`（已声明的重复：角色、行、stand、`adjacent` 相邻 / `separated` 隔句）/ `cooldown`（受约束与豁免的角色清单）/ `warnings`（跨着装引用、缺 vibe、多余的 repeat_ok 等，非阻断）。
- **校验失败**（缺 stand / stand_id 不存在 / 行不属于本节 / 冷却违规未声明 / 超出额度）→ 报告逐条列出坏项（冷却的会指出与哪一行、哪个 stand 重复）且**未写图**，回 3b 改 tasks 后重跑 apply（无图副作用）。**整节首轮选绘报冷却违规是预期内的**——一次把整节排开不容易，按清单回改再跑。
- 3a 报 `0 行待判` 时本步跳过（无新判断，已建边保持）。

### 4. 构造单节 profiles.json

把第 1 步查到的就绪角色 VoiceDesign（`instruct/ref_text/ref_audio_path` 三字段）写成 `.tmp/voice-profiles-<stem>-sec<MM>.json`，格式 `{char: {instruct, ref_text, ref_audio_path}}`。

### 5. 批量克隆 wav（单 venv）

> 两步同 venv `env/.venv-qwen`（Python 3.14 + Qwen3-TTS）——项目唯一声音链 venv，重建依赖清单见 `15_声音/requirements/qwen.txt`。

#### 5a. Qwen VoiceDesign ensure-ref（env/.venv-qwen）

```bash
env/.venv-qwen/Scripts/python.exe "${CLAUDE_SKILL_DIR}/scripts/voice_clone_runner.py" ensure-ref \
  --profiles '.tmp/voice-profiles-<stem>-sec<MM>.json'
```

`ref_audio_path` 文件存在则复用，否则 Qwen VoiceDesign 合成（`14_声音设计/<char_id>/ref.wav`，24kHz）。正常情况下 ref_audio 已由 char-voice-design 在设计阶段合成，此处多为 [reuse]。

#### 5b. Qwen3 Base Voice Clone 逐句合成（env/.venv-qwen，输入 tts_text 变体承载情绪）

```bash
env/.venv-qwen/Scripts/python.exe "${CLAUDE_SKILL_DIR}/scripts/voice_clone_runner.py" publish \
  '.tmp/voice-tasks-<stem>-sec<MM>.json' \
  --profiles '.tmp/voice-profiles-<stem>-sec<MM>.json'
```

母带落 task.master_path（24kHz 原生；路径唯一权威，不从 key 解析，无输出目录参数）。

逐句 try/except：单句失败记入 failed 列表（退出码 1 + stderr 逐条列出）——**失败句不 bind**（保持待配下轮重挑），成功句正常。汇报必须包含 failed 清单。`clone_mode=xvec` 的句子用仅说话人向量 prompt（每角色按模式懒构建，同角色 icl/xvec 可混排，全 icl 节零额外开销）。

### 6. 行级结果写回图节点（bind-graph）

```bash
python "${CLAUDE_SKILL_DIR}/scripts/voice_bundler.py" bind-graph \
  --tasks '.tmp/voice-tasks-<stem>-sec<MM>.json' \
  --keys '<成功句的 key 逗号列表，失败句排除>'
```

`bind-graph`（单事务）：给每个成功行节点写 `voice_key / emotion / tts_text / clone_mode=归一化终值（=本句实际合成模式，下轮重配的判别初值）/ attempts=旧+1 / text_sha1=sha1(原文) / status=10`（配完待审，dashboard 逐句音频审）。5b 无失败时省略 `--keys`（默认全部）。

### 6b. 收尾清理（bind-graph 之后必做）

```bash
rm -f '.tmp/split-<stem>-sec<MM>.json' '.tmp/voice-profiles-<stem>-sec<MM>.json' \
      '.tmp/portrait-candidates-<stem>-sec<MM>.json' '.tmp/voice-tasks-<stem>-sec<MM>*.json'
```

本轮四个中间文件（拆分报告 / profiles / 选绘候选池 / tasks，含 retry 轮变体）用后即删——`.tmp/` 是生产链临时区（gitignored），不留跨轮残留。

> **不碰** manifest.voices / chapter_packs.voices：章 JSON 还没合并，此时写入会污染或残缺。这两处由 chapter-publisher 合并完成后统一补（读合并后章 JSON 推导，覆盖式写入）。

### 7. 汇报与审批去向

status=10 的行进 dashboard 审批中心「逐句音频审」（按节分组）：每 say 行一张卡（原文/变体对照 + 判别 emotion 徽章 + wav 试听 + 单句通过=11/驳回=0），**节级「通过」gate = 该节全部行 status=11**。单句驳回 → 行 status=0 + 卡片下方「重生成」deeplink 唤起 plot-design 单节聚焦重跑本 skill（`--nodes <被驳回行id>` 只重做该句）。整节驳回 → 该节 say 行全置 0（重配，台词不变）。

## 重做与对齐

- **行身份不漂移**：voice key = hexid(LineAudio 节点雪花 id)——台词.ink 插入/删除/移动行不会使其他行的 key 失效，旧 wav 不成孤儿。台词被改的行在重拆时判 stale 置 0 自动重配；人工微调走 dashboard「重新提交审批」（仅 sc→10，**不动行节点**），重批后重拆只重做被改句，未变句审批结果原样保留。
- **status=-1 级联**：Section/上游被 sync 级联 → 该节全部行 -1。重跑本 skill：拆分对齐把「text_sha1 匹配且 wav 在」的行恢复 10（音频复用不重配），其余置 0 重配；若 Section.status 本身 -1，先经 dialoguer 重做定稿升 11，再重跑本 skill。
- **批量强制重做（演绎质量迁移等）置 0 不置 -1**：-1 会被拆分对齐的恢复机制判定「wav 在即复用旧音频」恢复 10，重配不发生；置 0 才是「待配重做，覆盖母带」的归一入口（挑行 status∈{0,-1} 均可挑中，但 -1 行先经拆分恢复分诊）。

## 汇报

列出：节 script_path、stem、拆分对齐统计（created/updated/deleted/restored/reordered）、本轮挑行统计（待配 N 句，复用保持 M 句）、**选绘统计（建边 N 句 / 新变体 M 清单，按角色汇总张数 / 复用 K——新变体是 status=0 的需求占位：选绘只提需求，出图由 `char-design` 按角色完成，汇报里点名哪些角色有待出的立绘 / 声明重复几处、按角色分相邻与隔句——某个角色声明得多就是它的池子不够）**、各角色产出 wav 数（`{char: N}`）与**通道分布（icl N / xvec M）**、跳过的角色（无 VoiceDesign 或未就绪）、**failed 清单（char/key/错误）**、bind 的行数、行级 status=10 计数。提示用户去 dashboard 审批中心做逐句音频审。

## 参考文档

- 拆分对齐：[script_splitter.py](scripts/script_splitter.py)（parse_ink/align/split——台词.ink↔图行对齐与 order 中点的唯一实现）
- 台词.ink 方言规范：[references/ink方言规范.md](references/ink方言规范.md)——方言规则的唯一出处，行型、写法、分支、舞台、过场记号与量化门禁只在这里写；[ink_parser.py](scripts/ink_parser.py) 与 [ink_line_rules.py](scripts/ink_line_rules.py) 是它的机器侧实现，改规则改规范、再同步实现
- 选绘建边：[portrait_binder.py](scripts/portrait_binder.py)（candidates/apply——候选池与 `LineAudio-[:uses]->StandingIllustration` 边的唯一实现）
- 挑行与绑定：[voice_bundler.py](scripts/voice_bundler.py)（make_voice_key / tasks-from-graph --nodes / bind-graph）
- 基线音色设计：[char-voice-design](../char-voice-design/SKILL.md)（VoiceDesign 生成）
- 合并衔接：[chapter-publisher](../chapter-publisher/SKILL.md)（voice_key 随图投影进章 JSON + 补 manifest/chapter_packs）
- 声音 Schema：[00_init/Schema/声音/](../../../00_init/Schema/声音/)（含 BgmTrack）

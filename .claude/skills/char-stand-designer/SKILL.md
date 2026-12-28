---
name: char-stand-designer
description: |
  推进 StandingIllustration 图节点（立绘变体 + 锚点立绘 static=1：提示词组装 + 透明 PNG 图生图 + 校验 + 产物写入）。
  入参 stand_id 单个或逗号分隔列表（批量=同批缺口出图并发）。表情变体的需求占位由 section-voice-publisher 选绘兜底建（选绘只提需求），与锚点占位（每套着装一张平静站姿、立绘视频首帧，由 char-illus-designer / event-stager 建）一起，由 char-design 按角色调度本 skill 出图（2026-12-03 起；此前由 plot-design 按 uses 引用触发）、dashboard 批准。本 skill 逐个交付生成，不做角色级批量备货、不按数量补全。
argument-hint: <stand_id[,stand_id,...]>
arguments:
  - stand_id: 单个或逗号分隔多个立绘变体 ID（含锚点立绘）；多个时走批量模式
allowed-tools: Read, Bash, Write, Edit
---

> **status=-1 = 作废重做**：当 StandingIllustration 被 sync 级联重置为 `status=-1` 时，即使 `prompt_path`/`image_path` 已存在，也**必须重新生成并覆盖**。`-1` 与 `0` 都视为"需生成"起点；`-1` 明确表示有旧产物要覆盖，**禁止因文件已存在而跳过**。

# 立绘变体（StandingIllustration）

从 IllusDesign 拓展出不同表情、动作的单张立绘，表情和动作参考 LanguageStyle 生成。

**按需变体模式**（stand_id，单个或逗号分隔列表）：只推进指定的 StandingIllustration（通常由 `section-voice-publisher` 配音判断期选绘兜底建的 `status=0` 需求占位——选绘只提需求，经 `char-design` 按角色推进）。**变体需求来自剧本**——选绘 LLM 在配音判断期为 say 行按台词氛围选立绘，判定池中无贴切变体时兜底建缺口（节点带 `vibe` 变体调性）；本 skill 逐个交付生成，**不做角色级批量备货、不按角色优先级（P0/P1/P2）补全数量**，避免为未被剧情引用的变体浪费出图 API。角色 priority 的变体额度（表见 [Character.md](../../../00_init/Schema/角色美术/Character.md)）是上限、不是要补到的数量。

- **单变体**（1 个 id）：走下方三段式（子 skill 链：char-prompt-assembler → infra-image-generator → 校验 → 写图）。
- **批量模式**（≥2 个 id）：出图是 OfoxAI 纯 IO 等待（单张 30s~10min），串行会把整条编排链堵死——**prompt 组装仍由 LLM 逐个做（创作判断不可并发），出图/校验/写图交给 [scripts/stand_batch.py](scripts/stand_batch.py) 线程池并发**（默认 3 并发，单张超时 15min，透明不合格自动重试 2 次，先产物后写图铁律在每个 worker 内保持），见下方「批量模式流程」。

## 锚点立绘（static=1）

`static=1` 的立绘是这套着装的**锚点**——角色正面、按性格写的自然站姿全身像，立绘视频的首帧（`char-stand-video` 用它当第一帧；把它自己的 id 传给本 skill 出图、给 char-stand-video 就是首尾帧相同的一段 idle 视频）。占位由 `char-illus-designer` / `event-stager` 建，通用调性（`vibe`）已写在节点上；姿势由组装步按模板「锚点分支」写成立绘 md + 伴生 motion.md 的 `end_pose`（2026-12-02 起按角色写，不再是固定原文；六字段已退役）。它走和普通变体**完全相同**的三段式 / 批量模式，只有四处不同：

1. **站姿按角色写、骨架固定**：`vibe` 原样取节点上的值放进 char-prompt-assembler 的 data（组装时不把它抄进主体句），并把 `ch.vibe` 作为 `character.vibe` 一并传进去；md 与 motion.md 的 `end_pose` 按模板「锚点分支」的三个槽位写（手位 / 重心与下肢 / 头部与神态），代词按 `ch.gender` 填（缺了先跑 `standing_anchor.py ensure --illus '<illus_id>'` 补齐节点字段再组）；节点已有 motion.md 的 `transition` / `motion_tier` 沿用。槽位里提到的口袋、帽绳、袖口必须是这套着装里确实有的。
2. **提示词不预生成**：占位节点上没有提示词文件（`prompt_path` 为空）——和普通变体一样，出图时由 char-prompt-assembler 按节点上的固定值组装；status=-1 重出时同样重新组装覆盖。
3. **路径用 id**：`立绘/<stand_id>.md|.png|.motion.md`（2026-12-01 起节点 id 即 hexid，三份产物同名同目录）。
4. **写图前多一道机器判据**：透明校验过了还不够——锚点还要过 `standing_anchor.py submit` 的量测判据（1024×1536、人物占画高 ≥92%、透明、找得到眼睛、与同着装已批准立绘的取景一致、不偏绿）。**单变体模式**：生成 + 透明校验通过后，跑 `python -I "${CLAUDE_SKILL_DIR}/../../scripts/standing_anchor.py" submit --illus '<illus_id>'` 代替手写保存步的 Cypher——判据过了它会写 `prompt_path` / `image_path` 并置 `status=10`，不过会打印问题并拒绝写图；按问题重出（最多 2 次），仍不过停下报告。**批量模式**：任务清单里给锚点任务加 `"static": 1`，`stand_batch.py` 会自动多过这道判据（不过按透明不合格同样重试）。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| stand_id | 单个立绘变体 ID，或逗号分隔多个（≥2 走批量模式） | 必传 |

## 流程（三段式：查状态 → 完成任务 → 保存结果）

> 本 skill 是表情变体与锚点的 status 唯一写入点（`status=10`；锚点经 `submit` 写、判据由代码保证）；提示词与图片由子 skill 纯产出，本 skill 在「保存结果」步统一写入图。

### 1. 查询目标节点状态

通过 `${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py` 查询。

```cypher
MATCH (stand:StandingIllustration {id:'<stand_id>'})
MATCH (illus:IllusDesign)-[:expands_to]->(stand)
MATCH (ds:DesignSheet)-[:produces]->(illus)
MATCH (ch:Character)-[:has_appearance]->(:AppearanceStyle)-[:produces]->(ds)
OPTIONAL MATCH (illus)<-[:outfit_for]-(cos:CostumeStyle)
RETURN ch, illus, cos, stand
```

- **前驱校验**：`illus.status = 11`（IllusDesign 已批准），否则停止并提示上游未就绪（IllusDesign 归 `char-design` 链：推进该角色的 char-design 会先出上游、再回到本 skill；用户直触本 skill 时，先跑 char-design 把上游推到 11）。
- **节点已存在**（由 `section-voice-publisher` 的选绘 apply 或 A′-6 重建建为 `status=0`，`vibe` 已含变体调性）：直接按 status 决定推进起点。`variant_label` 已在节点上；`ch.gender` 缺失（非 男/女）→ 停下报告（motion.md 英文代词没法定，先在 dashboard 补）。
- 本 skill **只处理这一个 stand**，不枚举其他变体、不补全数量。

> 查不到（stand_id 不存在 / 缺上游 `expands_to` 或角色 `has_voice_style`）→ 报告并停止。
> 立绘表情/动作取语言风格的路径：stand←expands_to←IllusDesign←produces←DesignSheet←produces←AppearanceStyle←has_appearance←Character→has_voice_style→LanguageStyle。

### 2. 完成任务

**先读字段表**：Read [StandingIllustration.md](../../../00_init/Schema/角色美术/StandingIllustration.md)——字段全集以该表为准，不凭记忆写字段。

推进这一个变体：

#### 组装提示词

使用 Skill 工具调用 `char-prompt-assembler`，参数 `StandingIllustration '<data_json>'`：

```json
{
  "stand": { "vibe":"<stand.vibe——变体调性，出图的首要依据>", "variant_label":"<stand.variant_label>", "static": <stand.static 或 0> },
  "character": { "id":"<char_id>", "name":"<char_name>", "gender":"<ch.gender 男|女>", "vibe":"<ch.vibe，可选：角色调性；锚点分支的站姿按它定调>" },
  "node": { "id":"<stand_id>" },
  "output_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.md",
  "motion_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.motion.md"
}
```

char-prompt-assembler 一次组装**两份产出**（目录=图链路径，文件名=本节点 id，hexid 目录段多版本形象天然隔离）并返回两个路径：立绘 md → `PROMPT_PATH`、伴生动作规格 → `MOTION_PATH`。组装后立即校验动作规格：

```bash
python -I "${CLAUDE_SKILL_DIR}/../../scripts/motion_spec.py" --check '<MOTION_PATH>'
```

（校验不过就修 motion.md 重校，过了才进生成图片步。）

#### 生成图片

使用 Skill 工具调用 `infra-image-generator`，参数 `<PROMPT_PATH> <OUTPUT_PATH> <illus_image> --background transparent --output-format png`（图生图，以 IllusDesign 图片为参考）：

> **透明参数必传**：仅靠 prompt 英文透明措辞连续 3 次返回 RGB（服务端行为已变）；措辞 + `--background transparent --output-format png` 同时在场才稳定直出 RGBA。

`OUTPUT_PATH = 06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.png`（hexid 目录段同上；文件名=本节点 id——运行时立绘键 = hexid(stand_id) 与此同源）。infra-image-generator 返回路径 `IMAGE_PATH`。生成后必须过下方「透明校验」，通过才进入保存结果步。

#### 透明校验（生成后、写图前——先产物后写图铁律的校验步）

立绘要求模型直出透明 PNG（prompt 画风段固化英文透明措辞）。生成产物**必须先过透明校验**才进入保存结果步——不透明产物禁止写图：

```bash
python "${CLAUDE_SKILL_DIR}/scripts/check_transparency.py" '<IMAGE_PATH>'
```

判据：**alpha=0 像素占比 > 1%**（gpt-image 系主体 alpha≈253，不能用 alpha<255 判定）。

- **退出码 0** → 校验通过，进入「保存结果」步。
- **退出码 1**（无 alpha 通道，或 alpha=0 占比不足——OfoxAI 偶发忽略透明措辞返回 RGB）→ **不写 image_path、不写 status**：
  1. Read 检查 prompt 文件画风段是否含固化透明行 `fully transparent background with alpha channel, no background elements`，并确认本次调用带了 `--background transparent --output-format png`（模板漂移或漏传参数是最常见原因；措辞与参数须同时在场）；
  2. 修正后重调 infra-image-generator 覆盖重生成，最多重试 2 次；
  3. 仍失败 → 停止并报告，节点保持原 status（0/-1）待人工处理。
- **退出码 2**（文件不存在）→ 报告并停止。

### 3. 保存结果（MERGE 兜底 + 写产物 + 推进 status）

一次性写入（节点通常已存在，MERGE 幂等）：

```cypher
MERGE (stand:StandingIllustration {id: '<stand_id>'})
SET stand.variant_label = '<variant_label>',
    stand.orientation = '<front|three-quarter|side|back>',
    stand.motion_tier = '<S|M|L>',
    stand.frames = <39|73|90>;
    // ← 增量 SET（节点已建好含 vibe）；三值取自 motion.md、frames 由 motion_spec 按 (motion_tier, moving_hold) 派生；字段名以 Schema 为准，表外不加
MATCH (illus:IllusDesign {id: '<illus_id>'}), (stand:StandingIllustration {id: '<stand_id>'})
MERGE (illus)-[r:expands_to]->(stand) SET r.sync = true;
MATCH (stand:StandingIllustration {id: '<stand_id>'})
SET stand.prompt_path = '<PROMPT_PATH>',
    stand.image_path  = '<IMAGE_PATH>',
    stand.status = 10;                      // 图片完成即待审（直写，不经 submit）
```

**status 写入**：固定 `10`（待审）。StandingIllustration 是终端节点，无下游。**锚点（static=1）例外**：保存结果不用上面的 Cypher，改跑 `standing_anchor.py submit --illus '<illus_id>'`（见「锚点立绘」一节第 4 条）——判据过了它写同样的字段和 status=10，不过不写图。

## 批量模式流程（≥2 个 stand_id 时替代第 2~3 步的串行子 skill 链）

1. **批量查状态**：第 1 步的查询把 `id:'<stand_id>'` 换成 `stand.id IN ['<id1>','<id2>',...]`，一次取回全部（含各自 illus/voice/cos/ds 上游）。前驱校验同单变体：`illus.status≠11` 的**剔除并在汇报中报警跳过**，不阻塞其余。
2. **逐个组装两份产出（LLM 创作，串行但秒级）**：对每个可推变体，按单变体流程组装立绘 md + motion.md（Write 到各自 `06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/` 下），每个都过一遍 motion_spec --check。
3. **构造任务清单** Write 到 `.tmp/stand-batch-<stem>-sec<MM>.json`：

   ```json
   [{"stand_id": "...", "variant_label": "...",
     "prompt_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.md",
     "motion_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.motion.md",
     "output_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.png",
     "ref_image": "<illus_image>",
     "illus_id": "..."}]
   ```

   锚点立绘的任务加 `"static": 1`（脚本对它们多过一道锚点量测判据，见「锚点立绘」一节）。

4. **并发出图+校验+写图（一条命令，长耗时建议后台跑）**：

   ```bash
   python "${CLAUDE_SKILL_DIR}/scripts/stand_batch.py" \
     --tasks '.tmp/stand-batch-<stem>-sec<MM>.json' [--workers 3]
   ```

   stand_batch.py 内部：ThreadPoolExecutor 并发，每个 worker = motion_spec 校验 → ofoxai 出图（prompt 走 stdin、`--background transparent`、900s 超时）→ `check_transparency` 判定 → 通过才经 cypher_exec 写三字段/边/产物/`status=10`；校验或透明不合格自动覆盖重出（默认重试 2 次），失败项**不写图**保持原 status。
5. **读报告复查**：stdout 末行 JSON 的 `done/failed`——failed 项按 stage 处置（`preflight`=prompt/ref 路径错回 2 修正重跑；`generate`/`transparency`=OfoxAI 偶发，单独重跑该 stand 的单变体模式；`write_graph`=查 cypher 报错）。收尾 `rm -f '.tmp/stand-batch-<stem>-sec<MM>.json'`。

## 参考文档

- 提示词组装：[char-prompt-assembler](../char-prompt-assembler/SKILL.md) 模式C（StandingIllustration）
- 图片生成：[infra-image-generator](../infra-image-generator/SKILL.md)
- 触发方：[char-design](../../agents/char-design.md) agent（按角色推进：入口查询圈到 `status∈{-1,0}` 的锚点与表情变体，传 stand_id 列表；2026-12-03 起归它，此前是 plot-design 按 uses 边引用触发）。用户也可直触（dashboard 立绘节点的「🚀 生产」直调本 skill）

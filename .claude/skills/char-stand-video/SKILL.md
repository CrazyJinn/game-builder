---
name: char-stand-video
description: |
  推进 StandingVideo 图节点（立绘视频：以该着装的锚点立绘为首帧、立绘本身为末帧，用本机 ComfyUI + MiniMax H3 做首尾帧视频生成 → 原片自检 → 产物写入），流程到 status=10（待审）为止。
  入参是立绘 id、视频 id 或节 id（给节 id 时沿 uses 展开成该节的立绘），只推进立绘 status=11 的视频节点，节点不存在时兜底建。
  只给 P0 / P1 角色的立绘出（未评级按 P2）：角色不出的立绘摘出清单，不建视频节点、不生成；已有的视频不受影响。
  在需要给已批准的立绘出「锚点 → 立绘」的视频、重做被级联作废或在 dashboard 被驳回的立绘视频，或用户提到立绘视频、立绘动画、首尾帧视频、给某一节出视频的**生成**时使用（调度方待定，目前用户直触）。
  不负责审批之后的抠像与进游戏——那是 standing-video-finish；也不出锚点图——锚点（平静立绘 static=1）的占位由 char-illus-designer / event-stager 建、图由 char-stand-designer 出，本 skill 只做前置检查。
argument-hint: <stand_id|video_id|section_id[,stand_id|video_id|section_id,...]>
arguments:
  - ids: 立绘 id / 视频 id / 节 id，逗号分隔；给节 id 时沿 uses 展开为该节用到的立绘
allowed-tools: Read, Bash, Write, Edit
---

> **status=-1 = 作废重做**：当 StandingVideo 被立绘的变更级联成 `status=-1`，或在 dashboard 被人驳回（10 → -1）时，即使产物文件还在，也要**重新生成并覆盖**。`-1` 与 `0` 都视为「待生成」；禁止因为产物已存在而跳过。判定只看 status，不看文件。

# 立绘视频（StandingVideo）：生成

一张立绘的一段视频：**第 0 帧是该着装的锚点立绘（正面、安静地看着镜头），末帧是这张立绘本身**。游戏里立绘区播的就是这组帧——台词换到这张立绘时角色从锚点过渡到这张的表情，播完停在末帧上；后面几句仍选它时保持不动、不重播（2026-12-03 用户裁定）。

一条视频分两段做，**以人审批为界**，本 skill 只做前一段：

```
char-stand-video（本 skill）   对齐首尾帧 → 生成 → 原片自检 → 落盘 → StandingVideo.status = 10
dashboard（人工）               看绿底原视频：批准 10 → 11，驳回 10 → -1
standing-video-finish           抠像 → 成品帧 → 装进正式游戏
```

本 skill 交出去的是**绿底原片**和一张复查表。视频模型不出透明通道，原片是绿底的；抠像是批准之后的事——人没批的视频不该花后处理的功夫，而且批准的就是原片本身。

**两头都是模型出的帧，不做任何替换**（用户 2026-11-29 裁定）：不回贴、不把首尾帧换成给定的锚点图 / 立绘图，游戏里播完也不换成真立绘或静态立绘。模型会把首尾帧重画一遍（实测末帧与立绘的颜色平均差约 6–10 / 255、外形约 1% 的像素不同），这个差距只量出来给复查，帧本身不动。

**产物目录里没有任何记录文件，也没有端点图**（用户 2026-11-30 裁定）：没有 `run.json`、没有 `report.json`，节点目录里只有 `prompt.md` 与 `video.mp4`。指标是派生数据，复查时由 `review.py` 拿原片或成品帧**现算**；「当前版是哪一版」看原片目录下唯一的那个子目录；重出一律删旧、不留底；每次提交默认随机 seed。

每个「角色 × 着装」（IllusDesign）只有一张锚点，所以同一着装下所有视频的起点一致。锚点是图里的**普通立绘节点**：`(:StandingIllustration {variant_label:'平静', static:1})`，挂在 `IllusDesign ─expands_to→` 下——占位由 `char-illus-designer`（出设计图时）/ `event-stager`（建着装占位时）建，图由 `char-stand-designer` 出、人在 dashboard 批准（10→11）。**本 skill 不出任何图**：开跑之前只检查每套着装的锚点节点是不是已批准且文件合格，不是的着装这次跳过，并告诉用户怎么补。视频是图里的 `StandingVideo` 节点，上游是 `StandingIllustration ─produces→`，立绘批准（`status=11`）之后才推进——立绘还会被重做的视频没有意义。锚点也一样：**锚点节点必须是 11** 才拿它当首帧。

| 步 | 做什么 | 脚本 | 要人吗 |
|---|---|---|---|
| 1 | 查状态：哪些立绘要做、视频节点在不在；角色不是 P0 / P1 的立绘摘出清单 | `graph.py show` | — |
| 2 | 前置检查：每套着装的锚点在不在、合不合格；量已批准立绘、写着装档案 | `anchor.py check` | 着装档案的英文描述要人补；锚点不合格的着装这次跳过 |
| 3 | 建视频节点：没有的兜底建 | `graph.py create` | 首次对一批立绘做时要告诉用户新增几个节点 |
| 4 | 提示词 → 生成 → 复查 | `gen_prompts.py` / `batch_run.py` / `review.py` | 动作规格读立绘组装的 motion.md；后台跑，帧数按节点 frames（约 6–7 分钟/39 帧）；标红的直接重出（种子每次随机）；动作不是逐帧在变（空转帧标红）的批跑自己换种子重出 |
| 5 | 交给人审批 | — | 用户去 dashboard 看绿底视频批 / 驳 |

**流程到 status=10 为止**。写图只有两处：第 3 步兜底建节点（`status=0`），第 4 步每段完成后保存结果（`status=10`）。生成失败不写 status。

## 参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| ids | 立绘 id（StandingIllustration）、视频 id（StandingVideo）或节 id（Section），逗号分隔 | 必传 |

## 怎么跑脚本

所有命令在**项目根**执行（`cypher_exec.py` 从当前目录向上找 `settings.json`），解释器用系统 Python 的隔离模式——本机 Git Bash 下裸 `python` 会解析到 Dashboard 的虚拟环境，缺 numpy、opencv、neo4j：

```bash
PY=D:/python/python.exe; S="${CLAUDE_SKILL_DIR}/scripts"
$PY -I "$S/graph.py" show --ids <ids> --plan .cache/char-stand-video/plan.json
```

工作区固定在 `.cache/char-stand-video/`（与 `standing-video-finish` 共用）：`plan.json`（清单）、`outfits/`（着装档案，每套只剩 outfit 一句）、`work/logs/`（每段的运行日志）、`work/endpoints/`（首尾帧合成图的散件）、`work/out/`（原片自检的中间产物）、**`work/nodes/<视频 hexid>/`（节点目录：`raw/<运行名>/` 是原片，`endpoints/` 是必留的端点三件套）**。正式的产物在视频节点的目录里（见「产物」），**原片和端点图是中间产物，只在工作区**。

这个工作区**不在 `.tmp/` 下**（2026-11-30 用户裁定）：里面有要跨会话长期留着的东西（还没装进游戏的原片、必留的端点图、手写的着装档案、安装报告），`.tmp/` 是用后即删的临时区，放那里会被当成垃圾清掉。`.cache/` 已在 `.gitignore` 里；别的 skill 的临时文件照旧放 `.tmp/`。

收尾时只删 `work/comfy_out/` 和 ComfyUI `input/char-stand-video/` 下的副本，其余留着。**`work/nodes/` 下的东西不能删**：原片是批准之后的抠像、重抠、复查要用的，端点三件套是复查和安装要用的；原片由下游 `standing-video-finish` 在装进游戏并验收之后用 `finish.py clean` 清理（只清 `raw/`，`endpoints/` 留着）。

## 流程（三段式：查状态 → 完成任务 → 保存结果）

> 本 skill 是 StandingVideo 的 status 唯一写入点（兜底建节点 0、生成完成 10）；`frames_path` 由下游 `standing-video-finish` 在抠像之后写。视频由本地模型纯产出，本 skill 在第 4 步末尾统一写图。本 skill 不出图：立绘与锚点都归 `char-stand-designer`。

### 0. 起服务、自检

生成靠本机 ComfyUI。先读 [references/环境与接口.md](references/环境与接口.md) 把服务起起来（后台命令，约 1 分钟就绪），然后自检：

```bash
$PY -I "$S/batch_run.py" check
```

它核对服务、模型、ffmpeg、服务端队列、上次中断留下的 `STOP_BATCH`、磁盘余量、画布在不在 MiniMax H3 的训练域内。有 FAIL 就先处理，别带着问题提交。

### 1. 查询目标节点状态

**先读字段表**：Read [StandingVideo.md](../../../00_init/Schema/角色美术/StandingVideo.md) 与 [边.md](../../../00_init/Schema/角色美术/边.md) 的 `produces`——字段全集以表为准。

```bash
$PY -I "$S/graph.py" show --ids <ids> --plan .cache/char-stand-video/plan.json
```

脚本自己做这几件事（Cypher 都在 `graph.py` 里）：给的是节 id 就沿 `Section ─produces→ LineAudio ─uses→ StandingIllustration` 展开成立绘，给的是视频 id 就定位到它的立绘；一次查询取回每张立绘的着装链（IllusDesign / DesignSheet / Character）、姿势字段和它已有的视频节点；打印清单并写出 `plan.json`。之后的脚本都读这份清单。

拿到清单后判定：

- **角色等级门**：立绘动画只给 P0 / P1 的角色出，未评级按 P2。`show` 把不出的立绘摘出清单，记在清单的 `excluded` 键，并按角色汇总打印。被摘掉的段原样转述（哪个角色、几段），**不绕过、不改它的 status**；清单被摘光就到这里，汇报后停。要让某个角色也出动画，先把它的 priority 改成 P0 / P1——用项目根的 `cypher_exec.py` 直接 SET：
  ```bash
  python .claude/scripts/cypher_exec.py -c "MATCH (c:Character {id:'<角色id>'}) SET c.priority = 'P1'"
  ```
  **不要走 dashboard 的节点编辑卡**：Character 的美术链出边都是 `sync=true`，看板编辑带级联，会把整条美术链作废。改完重跑第 1 步。
- **前驱校验**：立绘 `status = 11` 才做。`-1` / `0` / `10` 的立绘会被重做，现在出的视频会作废——跳过并在汇报里说明。
- **已有视频节点**：只看它的 status——`0` / `-1` 生成并覆盖旧产物（被驳回的重出，上一版直接删、不留底）；`10` 可以重做；`11` 跳过（用户明确要重做时先 `graph.py redo --ids <视频id>` 置回 `-1`；`redo` 只对 P0 / P1 角色的视频执行）。批跑脚本自己也会按图里此刻的 status 再判一遍（见 4.2 的「续跑与重出」）。
- 清单里报「挂了多个 StandingVideo」时不要动手，交给用户。

### 2. 前置检查：锚点与着装档案（只检查，不出图）

```bash
$PY -I "$S/anchor.py" check --plan .cache/char-stand-video/plan.json --drop-bad
```

它对清单里的每套着装做三件事：检查锚点节点是不是「已批准（11）且文件合格」（状态以节点为准，档案里记 `anchor_state` 快照）；量该着装**全部已批准**立绘的「眼到脚底」距离（判举手立绘要用，锚点自己不算进样本）；写出着装档案 `outfits/<IllusDesign hexid>.json`（键色、去溢色开关、举手判定的样本）。锚点的度量与合格判据在项目根的 `.claude/scripts/standing_anchor.py`，和出锚点图的 `char-stand-designer` 共用一份——那边说合格的，这里一定合格。

**锚点不是「已批准且合格」的着装这次做不了**：`--drop-bad` 会把这些着装的段从清单里摘掉（摘掉的记录在清单旁边的 `plan_dropped.json`），并按状态打印命令——锚点还在待审（10）的，告诉用户先去 dashboard 批准；还没出图的，给出 `char-stand-designer <锚点立绘 id,…>`。把命令原样告诉用户——不要自己出锚点图（付费出图，由用户决定什么时候补）。补好（并批准）之后重跑第 1 步重新出清单。退出码 1 只在清单被摘光时出现（没什么可做）；清单里还有段时是 0。

**着装档案里的英文描述要人补**（`outfits/<hexid>.json` 的 `profile`：`description` 人物与背景、`anchor_pose` 锚点姿势、`fabric` 衣物、`subject` she/he）。提示词里每套着装共用这一段；照着原画写，别照着 CostumeStyle 的字段猜。`check` 会报缺哪几项。想看各套着装的锚点长什么样，拼一张总览图：

```bash
$PY -I "$S/anchor.py" sheet --plan .cache/char-stand-video/plan.json
```

键色、举手立绘的判定、对齐口径的细节见 [references/素材与对齐.md](references/素材与对齐.md)。

### 3. 建视频节点

清单里有立绘还没有视频节点（「视频节点」一列是「无」）时兜底建。这是写图库，第一次对一批立绘做时先告诉用户会新增几个节点，再跑：

```bash
$PY -I "$S/graph.py" create --plan .cache/char-stand-video/plan.json
```

每张立绘建一个 `StandingVideo {status: 0}` 和一条 `produces {sync: true}` 边（单事务，建完读回核对，并更新清单里的产物目录）。排在锚点检查之后：锚点不合格的着装已经被摘出清单，不会给它们建出一批做不了的视频节点。角色不是 P0 / P1 的立绘同样不建：清单里已经摘掉；清单是 `show` 之后才改过 priority 的，这里再筛一遍。

向用户展示清单（几张立绘、几套着装、哪些跳过、新增了几个节点），然后再往下。

### 4. 完成任务

#### 4.1 提示词（动作规格来自立绘组装）

2026-12-01 双提示词方案起，提示词里的创作内容（末帧姿势 / 中间过程 / 档位）**在立绘组装时就产出了**——伴生文件 `立绘/<id>.motion.md`，本 skill 只校验与拼装（`gen_prompts.py` 读 motion.md + 着装档案 outfit 句 + 图节点三字段渲染）。若某段缺 motion.md（老清单 / 节点是旧流程建的），停下来让 `char-stand-designer` 补组装，不在本 skill 里现写。

先用 `--dry-run --print` 把全部提示词打出来看一遍，⚠ 给用户确认后再写文件：

```bash
$PY -I "$S/gen_prompts.py" --plan .cache/char-stand-video/plan.json --dry-run --print
$PY -I "$S/gen_prompts.py" --plan .cache/char-stand-video/plan.json
```

后者把每段的提示词写进 `<产物目录>/prompt.md`（所以要先做完第 3 步的建节点）。模板结构、各段怎么写、经验与反例见 [references/提示词写法.md](references/提示词写法.md)。

第一次用这套流程、或换了模型版本时，先只跑一段给用户看（`--only <立绘键>`），确认末帧模式靠得住再批量。

#### 4.2 生成

```bash
$PY -I "$S/batch_run.py" run --plan .cache/char-stand-video/plan.json [--only <立绘键,…>] [--no-graph --anchor <临时锚点>]
```

**放后台跑**，输出写文件，别接管道（一段 39 帧的耗时见 [references/环境与接口.md](references/环境与接口.md) 的耗时表；一批几十段要几小时）。每一段脚本自动做：

1. 首尾帧对齐合成（`align_endpoints.py`）：锚点缩放到与立绘等高、同一脚底线、眼位同一竖线——**量测与对齐在立绘原画画幅 1024×1536 里做**，合成完再整张缩到 768×1152、上方垫 192 像素的键色余量，得到 **768×1344 的生成画布**（贴 MiniMax H3 的训练域；`--sigma` / `--top-pad` 可改）；拷进 ComfyUI `input/` 并校验一致。
2. 按这一段的帧数拼提示词。
3. `h3_run.py`：本地预检节点定义 → 提交（**种子每次随机**）→ 每 2 秒轮询、盯内存看门狗 → 成功后自动做**原片自检**（`key_frames.py --raw-only`：把无损帧编码成绿底 `mp4`、在原片上把指标量一遍、出原片拼图）。
4. 产物落盘（见「产物」）：视频节点的目录里只放 `prompt.md`、`video.mp4`；原片与端点图进工作区的节点目录 `work/nodes/<视频 hexid>/`（`raw/<运行名>/` 是原片，`endpoints/` 是必留的三件套）。**这里不抠像**。**重出时上一版一律直接删**（成品帧、原片、端点图、预览；不留底、不记作废来源）。
5. 保存结果（见下）。写图失败时日志里会给出补写图的命令：节点是 -1 的段重跑批跑会**重新生成**，只想补写图就照那条命令手工跑。
6. 末 3 帧平均帧间差仍大于 4 → 再出一版 73 帧的，采用长的那版，短的那版删掉。
7. 动作不是逐帧在变（原片自检的空转帧标红，见下）→ 换种子重出，最多 2 次（`--step-retry N` 改次数，`--no-step-retry` 关掉）；仍没好的保留这一版，批跑结束时用 `!!` 单独报出来。

**「卡」是模型按种子随机出的毛病，换种子重出，不抽帧——但重出是抽签。** 模型偶尔每隔一两帧才换一个姿势（存量 122 段里 20 段），24 帧/秒里有一半是重复姿势，看着像 12 帧/秒。它与 VAE / 步数 / 片长 / 模式无关，**每段有自己的出现率**（2026-12-07 实测，把那 20 段重出了 62 次）：没出过的段很少出；出过的段里 8 段第 1 次重出就好、2 段第 2 次、4 段第 3 次、2 段第 4 次、1 段第 5 次，伊芙·语塞、林梦·嫌弃、林梦·得意 8 次都没好。所以默认的 2 次重出对多数段够用；仍标红的可以加大次数再试一轮（`--only <键> --force --step-retry N`），**连着 4 次以上都卡的段别再烧显卡**，如实报告、交用户定。加长到 124 帧的那一次（2026-12-06）是连续的，但只有一次样本，且要 27 分钟、动作摊到 3 秒。原片自检顺手把它判出来（`metrics.stepping`）：运动段里空转帧 ≥ 3 帧且占三成以上，或隔帧比 ≥ 0.60。去掉空转帧不会让姿势变多，所以不要抽帧。显式给 `--seed`（复现某一段）时批跑不自动重出。

**续跑与重出**（脚本自己判，依据只有图里此刻的 status——批跑开始时会重新读图，不信可能已经过期的 `plan.json`；同时按图里此刻的 priority 再过一遍角色等级门，试做模式与 `--end-only` 同样受管）：

| 节点 status | 盘上已有同一运行名的完整产物时 |
|---|---|
| 11（已批准） | 不做。批准过的视频不覆盖，要重做先 `graph.py redo` |
| 10（待审） | 跳过（续跑：这一版已经交上去了） |
| 0 / 没有 status | 不重新生成，只补写图（上一次落盘成功但写图没成） |
| -1（被驳回 / 作废） | 照常重新生成并覆盖；上一版直接删，不留底 |

所以**被驳回的段重跑同一条命令就会重出**，不用加参数——种子每次都是随机的，重出必然和上一版不同。`--retry N` 只是给运行名加 `_rN` 后缀（想区分第几次重出时用）；`--force` 是盘上已有同名完整产物也重做。想**复现**某一段（排查问题）才用 `--only <立绘键> --seed N`，`--seed` 只能配合恰好一个立绘键。重出之后第 0 帧如果与上一版逐像素相同，复查表会记一条提示——那说明种子没换，按 bug 处理。

**可中断续跑**：重跑同一条命令即可。中断后 `work/logs/STOP_BATCH` 会留在那里——处理完原因（多半是内存）要删掉它，否则批跑一开就停。批跑和监控循环会不断向系统登记「需要保持运行」（本机 4 小时无操作会自动睡眠），所以几小时的批次不需要另起看护进程。

**批跑期间不要去 dashboard 批同一批里正在生成的段**：脚本在动节点目录之前会再查一次 status，已是 11 就不覆盖（原片留在工作区）；但那毕竟是个几秒的窗口。

批跑自己也会拦：着装档案里记着锚点不合格（`anchor_ok` 不是真）的段直接失败、不提交生成，免得忘了带 `--drop-bad` 时把十几分钟的生成花在一个没有合格首帧的段上。

`--no-graph --anchor <某张立绘>` 是技术验证模式：不写图、产物放 `work/test/`（角色等级门照样管，要试跑就用 P0 / P1 角色的立绘），用一张现成的正面立绘临时代替锚点，用来先确认「首尾帧模式靠不靠得住」。**两个参数必须同时给**——`--anchor` 不带 `--no-graph` 会被拒绝（验证产物写进图就绕过了 dashboard 审批）。这个模式豁免锚点检查，但着装档案还是要先跑一次第 2 步的 `anchor.py check`（不带 `--drop-bad`）写出来，英文描述照样要补。

**仅尾帧模式**（2026-12-03 用户裁定）：`batch_run.py run --end-only <立绘键,…>`（`gen_prompts.py --end-only` 同名参数配套）——点名段**不给锚点首帧**，唯一参考图是末帧立绘，模型自由开场、逐步落到立绘姿势；锚点检查（anchor_ok / 锚点节点 status）对点名段全部跳过。`endpoints/` 对这些段只有两件：`last_rgba.png` + `align.json`（`align.json` 里 `video_mode: end_only`，产物完整性校验按它放宽）。下游 `standing-video-finish` 安装只读 `last_rgba.png`，不受影响。**仅尾帧 = 文生视频＋尾帧的组合，不在 H3 官方三模式（首帧 / 首尾帧 / 文生视频）的训练分布内**——第一次用先单段试跑确认质量再批量。

#### 4.3 复查

```bash
$PY -I "$S/review.py" --plan .cache/char-stand-video/plan.json
```

打印指标表（每段一行：末帧与立绘的差距、首帧残余错位、脚底漂移、末 3 帧差、提示）并拼总览图 `.cache/char-stand-video/review.png`。**数字是现算的**，不读任何记录文件：有成品帧就用成品帧，没有就用原片做近似抠像（与原片自检同一套公式），两头都没有的段报「没法复查」。表里标「原片自检，色差为估计值」——几何量（外接框、交并比、脚底线、帧间差、错位）与抠像之后完全相等，只有色差因为不做去溢色而是估计的（误差约 ±2）。三档：**红**（末帧与立绘不够像 / 残余错位 > 1.5 px / 贴到画布边 / 途中脚底比首尾两头低 20 px 以上 / 动作不是逐帧在变——表里多一列「空转帧」）；**看**（结尾还在动、举手口径、色差估计离门槛不到 2 级等）要人判断；**OK**。带 px 的门槛按画布宽缩放：这里写的 1.5 px / 20 px 是 1024×1664 画布上的数，新出的 768×1344 段是它的 0.75 倍（存量段照旧）。每段要读几十张图、算几秒到十几秒，默认多进程并行（`--jobs N` 调整）。

指标只是初筛，**要看图**：每段 `work/nodes/<视频 hexid>/raw/<运行名>/sheet_raw.png`（绿底逐帧拼图）与 `.cache/char-stand-video/review.png`。看的是：首帧是锚点姿势、末帧是立绘姿势；中间是一条自然的运动路径，没有涂抹、重影、多手；不说话、脸不崩；大小位置不变、脚不离地；背景纯色无阴影。

不满意的段：重出（`batch_run.py run … --only <键>`，种子每次随机，不用换种子），新产物落盘并重新写图，上一版被删掉。**标红的段在交给用户之前就重出**——人是要带着复查表去 dashboard 批的。**因空转帧标红的段批跑已经自动重出过（最多 2 次）**：仍标红说明重出这么多次都没好，节点已是待审（10），重跑会被当续跑跳过——要再试就加 `--force`，如实告诉用户重出了几次。经验（2026-12-07）：再试一轮（`--only <键> --force --step-retry 4`）值得，第 4、5 次才好的各有 1–2 段；连着 4 次以上都卡的，多半每次都会卡，交给用户定。要不要改档位/朝向去 dashboard 改立绘节点字段（会级联重出其视频）。指标含义与门槛见 [references/后处理与指标.md](references/后处理与指标.md)。

### 5. 保存结果（MERGE 兜底 + 写产物 + 推进 status）

批跑在每一段产物落盘之后自动执行（脚本 `batch_run.py` 调 `graph.py save`，先核对这一版的产物齐——节点目录里有 `prompt.md`、`video.mp4`；工作区的节点目录下有必留的端点三件套 `endpoints/`；原片目录下恰好一个带帧的子目录、里面有端点五件和原片自检报告 `raw_check.json`——才写图）：

```cypher
MATCH (st:StandingIllustration {id: '<stand_id>'}), (v:StandingVideo {id: '<video_id>'})
MERGE (st)-[r:produces]->(v) SET r.sync = true;
MATCH (v:StandingVideo {id: '<video_id>'})
SET v.prompt_path = '<产物目录>/prompt.md',
    v.video_path  = '<产物目录>/video.mp4',
    v.frames_path = null,
    v.status = 10;
```

路径是项目根相对路径，产物目录是 `06_角色美术/<char_hexid>/<ds_hexid>/<costume_hexid>/立绘视频/<video_hexid>`（目录树 = 图链路径的 hexid 段）。两条语句以 `;` 分隔、单事务、写后读回核对。`frames_path` 显式置空：这一版还没抠像，上一版的成品帧已经删掉，图里不能再指着它。**status 写入**：固定 `10`（待审）。StandingVideo 是终端节点，无下游。

### 6. 交给人审批

审批在 **dashboard**（用户 2026-11-29 裁定：看绿底视频批）。生成完、复查表里没有该重出的段之后，向用户汇报并请他们去批：

- 入口：dashboard 总览页的待审队列（类型 `StandingVideo`，显示「角色 变体 StandingVideo」）→ 点进去跳到生产看板对应节点，右栏直接播绿底 `video.mp4`，下面是「批准（10→11）/ 驳回（10→-1，作废重出）」。整页审阅器是 `/approvals/image/<视频id>`。
- 批准之后跑下游 skill `standing-video-finish`（抠像 → 装进正式游戏）。
- 驳回的段是 `status = -1`：重跑本 skill（见 4.2 的续跑与重出）就会重出；如果它已经装进游戏，下游 skill 跑一次会把它下架。

`graph.py approve --ids <视频id,…>` 只作 dashboard 起不来时的备用（用户看过 `video.mp4` 并**明确点名**之后才执行；它只动点名且处于 10 的节点，没有 dashboard 的审计流水）。

## 产物

生成本 skill 交出去时，一个视频节点的东西分两处：

```
视频节点的目录（06_角色美术/<char>/<ds>/<costume>/立绘视频/<视频 hexid>/）
├─ prompt.md        提示词全文（入库）
└─ video.mp4        绿底原视频，给人看的可播放副本——dashboard 审批看的就是它（不入库）

工作区（.cache/char-stand-video/work/nodes/<视频 hexid>/）——原片和端点图是中间产物，不在这里就没有了
├─ endpoints/       必留的三件套：原片清理之后还留着
│  ├─ first_rgba.png / last_rgba.png   首尾帧的透明底合成图：复查量还原度的尺子、安装取参照图，都是它
│  └─ align.json                       对齐口径、缩放、眼位、外接框、余量
└─ raw/<运行名>/     恒只有一个子目录 = 当前版
   ├─ f_00001_.png …                   模型直出的无损帧（768×1344，键色底），母版只读
   ├─ <运行名>.mp4                      原视频
   ├─ endpoints/                        五件：三件套 + 喂给模型的键色底 first.png / last.png
   ├─ sheet_raw.png                     原片逐帧拼图
   └─ raw_check.json                    原片自检报告
```

- **没有任何记录文件**：没有 `run.json`、没有 `report.json`。「当前版是哪一版」= 原片目录下唯一的那个子目录；指标要用时由 `review.py` 现算。
- **节点目录里没有端点图**（2026-11-30 用户裁定：端点图也一并挪进工作区）。三件套有两份，都在工作区的节点目录里、内容相同：`endpoints/` 那份**必留**（下游 `finish.py clean` 只清 `raw/`，复查量还原度、安装取参照图读它），原片旁那份跟着原片走（自检出对比图、抠像读它，原片清理时一起删）。
- 批准之后 `standing-video-finish` 会往节点目录里加 `frames/`（透明底成品帧）和三张抠像后的预览，并在装进游戏、验收之后清掉工作区里的原片（`raw/`；`endpoints/` 留着）。
- 原片、端点图和成品帧不入 git，只存在于做出它们的这台机器上；工作区被清掉之后只能重新生成（种子随机，不能复现旧版），不能重抠——已装的段连重装也不行（安装要读 `endpoints/last_rgba.png`）。
- 2026-11-30 之前生成的存量段还是 1024×1664 的画布，重出时才换成新画布。

## 边界

- **不出任何图**：立绘与锚点图都归 `char-stand-designer`（锚点的占位由 `char-illus-designer` / `event-stager` 建）。本 skill 对锚点只做前置检查。
- 不做角色级批量备货：只处理点名范围内的、剧本实际用到的立绘。
- **只给 P0 / P1 角色出**（未评级按 P2）：门只管生成。已有的视频不受影响——已批的照常由 `standing-video-finish` 进游戏，待审的照常人审；不出视频的角色，它 status 为 0 / -1 的视频不再重出。`graph.py redo` 对这些视频拒绝执行：置回 -1 只会留下永不重出的段，还会让它从游戏里下架。
- **不审批、不抠像、不进游戏**：审批在 dashboard，抠像与进游戏归 `standing-video-finish`。重做抠像（抠像算法变了）也归它（`finish.py run --rekey`，不用重新生成、不用重新审批）。
- 锚点是节点（status 走 0→10→11），但换锚点不会自动作废该着装下的旧视频（ StandingVideo 的首帧在产物里已经锁死）：要重出视频时手动 `graph.py redo`。所以已有立绘视频的着装不自动重出锚点（`standing_anchor.py check` 会把它们单列，只报告）。
- 不做游戏内的实拍验证；用户要求自动化实拍时再另写代码。

## 参考文档

- 一段视频从生成到进游戏的全程、产物目录每一项是什么、游戏用哪部分：[references/流程与产物.md](references/流程与产物.md)
- 起停服务、接口、耗时与内存：[references/环境与接口.md](references/环境与接口.md)
- 锚点的前置检查、键色、两种对齐口径：[references/素材与对齐.md](references/素材与对齐.md)
- FL2VA 提示词的结构与写法：[references/提示词写法.md](references/提示词写法.md)
- 原片自检、指标与门槛：[references/后处理与指标.md](references/后处理与指标.md)
- 踩过的坑：[references/踩坑.md](references/踩坑.md)
- 下游：[standing-video-finish](../standing-video-finish/SKILL.md)（抠像 → 装进正式游戏；抠像算法与运行时在它的 references 里）
- 上游：[char-illus-designer](../char-illus-designer/SKILL.md)（立绘设计图 + 锚点占位）、[char-stand-designer](../char-stand-designer/SKILL.md)（立绘变体与锚点图）、项目根的 `.claude/scripts/standing_anchor.py`（锚点状态与判据）

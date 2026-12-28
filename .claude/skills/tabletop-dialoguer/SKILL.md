---
name: tabletop-dialoguer
description: |
  跑团式台词草稿生成的入口（脚本驱动，2026-11-24 起原邮箱协议下线）：拉起工作区 Harness/tabletop-dialoguer/ 下的独立守护进程——裁判逻辑在代码里，角色出演与 DM 判定都是脚本发出的无状态 LLM 调用，状态全在 journal，任何一步崩溃都能断点续跑。本仓库里只有这一份入口说明，实现、配置、设计规则都在 Harness。
  跑团以事件为单位（2026-12-06）：一个 Event = 一次 run = 一份草稿 跑团草稿.md（拍头【场景：地点·时间｜block <scene_block_id>】行 + 头部取材指纹），落盘工作区 Harness/24_跑团草稿/<节位次>/[<分支签名>/]<事件hexid>/（未入节在 自由节/sec00/），交人在 dashboard 审（Event.status 10→11），批准后供 chapter-dialoguer 给所在的节定稿；图写入仅一处 = 落盘草稿后置 Event.status 0 / -1 → 10 并记 draft_path。Section 的 status 不再承载跑团状态（只管定稿 0→10→11）。
  在需要为某个已细化的 Event（status 0 / -1）产台词草稿、查看跑团进度、请求中止、或上线前自检时使用。全图推进通常走 Harness 的 pipeline-driver（它调同一个守护进程）；本 skill 是单个事件的直触入口。
argument-hint: <event_id>
arguments:
  - event_id
allowed-tools: Read, Bash
---

# 跑团守护进程（tabletop-dialoguer）

> **不要自己演。** 跑团由脚本执行。本 skill 的职责只有三件：拉起命令、读它返回的 JSON、如实汇报。
> **实现不在本仓库。** 工具在工作区的 `Harness/tabletop-dialoguer/`，自成一体、不依赖本仓库。设计规则与判例见那边的
> `references/规则与判例.md`，配置与运维见 `references/运维.md`，给 agent 的完整说明见那边的 `SKILL.md`。

## 0. 入场与完成置位

**单位是事件**（2026-12-06）：一个 Event = 一场戏 = 一次 run = 一份草稿。节（Section）的 `status` 不再承载跑团状态，只管定稿（`0 → 10 → 11`）。

- **入场**（正式）：事件已细化（有 SubEvent）且 `Event.status` 是 `0`（待跑团）或 `-1`（作废重跑）。带 `choice:` 分支条件的还要本周目已落子。脚本自己校验，不满足就拒绝入场并如实报告，不改图。
- **拒绝入场**（出口 `refused_status`，看 `reason`）：`not_refined` 还没细化（交 event-stager）；`branch_unresolved` 分支没落子（等人 `pick`）；`status=10` / `status=11` 草稿在待审 / 已批（不是这个 run 写的）；`status=None` 未入管线。
- **完成**：草稿落盘后置 `status = 10` 并写 `draft_path`、读回验证——这是工具唯一的图写入，由脚本执行，语句带 `WHERE e.status = 0 OR e.status = -1`。
- **已发布的事件**：草稿在待审（10）或已批（11）时再跑是幂等的，不重跑。批准在 dashboard 的事件草稿审阅页（`/approvals/event/<id>`）。
- **驳回之后**：人在 dashboard 驳回草稿（10→-1）或撤回已批的（11→-1），下一次运行自动重开新 run 重出稿、覆盖旧草稿，不用 `--fresh`。
- **没发生的事件**：世界状态断言（`condition` 是 `knows:`）不成立时跳过（出口 `skipped`），不产草稿、不碰图。
- **中途失败**：status 不变，下次运行从 journal 断点续跑。
- **批量入口**：`consume` 逐个串行消费全部待跑团的事件（已细化、status 0 / -1、本周目分支激活），入节的按（章、节、时间）排。

## 1. 怎么跑

```bash
# 在 Harness 根下执行。入口脚本：tabletop-dialoguer/scripts/tabletop_runner.py（环境变量 TABLETOP_RUNNER 可覆盖）
R="${TABLETOP_RUNNER:-tabletop-dialoguer/scripts/tabletop_runner.py}"

uv run python $R status                                   # 待跑团的事件清单（状态、草稿在不在）与守护进程进度
uv run python $R run --event <event_id> --dry-run         # 干跑：零 LLM 调用，当场出结果
uv run python $R run --event <event_id>                   # 正式跑这一个事件：等最多 9 分钟，超时后守护进程继续在后台跑
uv run python $R run --event <event_id> --fresh --detach  # 丢弃旧 run 从头跑，派生后立即返回
uv run python $R consume                                  # 全部待跑团的事件，派生守护进程后立即返回
uv run python $R status --event <event_id> --wait-min 9   # 等到这个事件出结果
uv run python $R abort --event <event_id> | --all         # 请求在当前这一步之后停下
uv run python $R pick <choice_id> <option_n>              # 周目里落子（选项序 = label 字典序的 1 基序号）
uv run python $R doctor [--event <event_id>] [--ping]     # 上线前自检；--ping 另发一次最小请求验证端点、协议与 key
uv run python $R materials --event <event_id> > <文件>.json   # 只输出该事件的素材圈定（Q5）JSON 数组，给 chapter-dialoguer 的指纹自检当 --in；零 LLM 调用、不写图
```

- **配置**：工具读 Harness 根的 `settings.json`（与 Asset、Dashboard 各自在仓库根放一份的惯例一致；`--settings <路径>` / 环境变量 `TABLETOP_SETTINGS` 可以另指一份）。草稿默认写 Harness 根下的 `24_跑团草稿/`，不用配（`tabletop.draft_root` 可改）。
- stdout 只有一个 JSON 对象，原样转述即可；人读日志在工具状态仓的 `daemon.log`。
- 退出码：0 完成（含跳过）/ 2 用法或配置 / 3 图库不可达 / 4 已有守护进程在跑 / 5 拒绝入场·阻断缺口·门禁失败 / 6 中止 / 7 预算用尽。
- 同一时刻只有一个守护进程。拿到退出码 4 时不要重试拉起，改用 `status` 汇报进度。
- `--section` 只用于彩排与 A/B 对照（必须带 `--rehearse` 或 `--dry-run`），正式模式不认：正式跑团用 `--event`。节作用域彩排可以加 `--max-events N` 只排前 N 个事件，结果的 `detail` 与草稿标题会写明不是整个节。

## 2. 读结果

| 出口 | 含义 | 该做什么 |
|---|---|---|
| `published` | 草稿已落盘，`Event.status` 已置 10、`draft_path` 已写 | 汇报路径（结果的 `draft_path`），请人在 dashboard 审这份草稿 |
| `skipped` | 事件没发生（`condition_false`：世界状态断言不成立） | 汇报，不改图 |
| `gap_blocked` | 结构缺口：拍无机位、在场为空、角色名非法 | 汇报 `gaps.blocking`，指向设计端（event-stager）。全程不花 LLM 调用 |
| `gate_blocked` | 指纹邻检门禁违规且策略为 `fail` | 汇报 `gate` 明细 |
| `budget_exhausted` | 调用数或墙钟到上限 | 墙钟到了不用管，下次自动续跑；调用数到了要先调大 `max_calls_per_event` |
| `aborted` | 见 `reason` | 模型侧原因（鉴权、配置、限流、格式）修好配置即可，下次自动续跑 |
| `refused_status` | 见 `reason`（第 0 节） | 按表处理，不改图 |
| `rehearsed` / `dry_run` | 彩排 / 干跑 | 读工具状态仓里的产物 |

结果的 `event_id`、`draft_path`（相对草稿根）、`recall_of`（这次取了哪些事件的草稿当前情）一并转述。

`gaps.non_blocking` 是上报但照常演的缺口，已写进草稿附录，一并转述。其中新增一类**前情**（阶段 `recall`，2026-12-06）：`recall_missing` = 同一节里前面的事件还没跑 / 草稿被驳回，这一稿是没接上前情写的（待审的草稿照常当前情）；`recall_ambiguous_alternatives` = 前面的事件是某个还没落子的选择的去向，不进前情。

## 3. 行为准则

- **不等待过久**：agent 工具单次调用有超时上限。`run` 默认只等 9 分钟；返回时 `running` 仍为真就汇报「跑团后台进行中」并退出，下次再推进。需要跟进度用 `status --event <id> --wait-min 9`。
- **不手工介入演出**：不手改工具状态仓里的 journal、场景帧或调用留档，不替脚本拼 prompt。要调措辞改工具的 `prompts/*.md`，要调上限改它的配置 `tabletop` 节。
- **缺口不现场补**：图料不足一律报缺口（设计端补 Cognition / 机位 / 拆 sub），不在跑团侧打补丁。错误前移到设计期是设计意图。
- **自由发挥**：角色跳过某条事实项或即兴换了演法是正常的，不算故障（用户裁决 2026-11-25）。不希望某件事被演出来，由图数据显式声明。
- **素材变动**：续跑前与置位前各比对一次图快照，变了就重开。`stale_at_publish` 属正常出口，重跑即可。
- **`status=10` 之后**：草稿交人在 dashboard 审；批准之后才可供所在的节定稿（chapter-dialoguer）。本 skill 不连推，也不替人批。

## 4. 与本仓库的四处约定

- **草稿路径**：工作区 `Harness/24_跑团草稿/ch<NN>/sec<MM>/[<分支签名>/]<事件hexid>/跑团草稿.md`（未入节的事件在 `Harness/24_跑团草稿/自由节/sec00/[<分支签名>/]<事件hexid>/`）——产出物归 Harness，已批的事件草稿是 chapter-dialoguer 的唯一创作土壤；图上 `Event.draft_path` 记的就是这个相对 Harness 根的路径。`台词.ink` 不在那里，仍由 chapter-dialoguer 写在本仓库的 `25_剧本/`。拍头 `【场景：…｜block <scene_block_id>】` 行是拓扑契约，文末内部附录由 chapter-dialoguer 剥离。
- **节的 status 只管定稿**：`0 待定稿 → 10 定稿待审 → 11 已批`，`-1` 作废。定稿的前置是成员事件（按 `start_time, order, id` 排）的草稿全部已批（11）；事件草稿被驳回或撤回时，所在的节若在 10 / 11 会一并作废（dashboard 的事件审阅页做这件事）。
- **取材指纹同源**：本仓库的 `.claude/scripts/fingerprint.py` 与工具里的 `scripts/fingerprint.py` 是同一份代码的两份拷贝，**必须保持字节一致**——改了任何一边都要同步另一边。指纹的位次是所在的节：同一节里的事件共用一个位次，邻检与新鲜度只在不同的位次之间比较。
- **状态仓不在本仓库**：在 `Harness/tabletop-dialoguer/.tmp/tabletop/`，一次 run 一个目录（`<事件 hexid>/journal.jsonl`）。本仓库的 `.tmp/` 里没有跑团的东西。

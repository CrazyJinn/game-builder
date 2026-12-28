---
name: ink-washer
description: |
  洗稿器的入口说明（实现是工作区 Harness/ink-washer/ 下的独立工具，不依赖本仓库），两段：洗事件——把一个事件的轻小说或修订稿（Event.status = 1 / 2）按图上的骨架洗成事件级 台词.ink
  （Harness 的 26_事件工坊/ink/<事件hexid>.ink，Event.status 1 / 2 → 10，人在 dashboard 事件页审）；拼节——把一个节成员事件已批（Event.status = 11）的事件级 ink 拼成节级 台词.ink
  （一份装下全部分支：零 LLM 拼装 + 模型受控润色，改动逐条报告；硬门禁通过才写到本仓库的 25_剧本/ch<NN>/sec<MM>/台词.ink，Section.status 0 / -1 置 10，
  人在 dashboard 定稿查看页审；有的选项 / 支线还没有已批的事件级 ink 时是裁剪预览，节上记 branch_pruned，不能正式发布）。
  通常由 Harness 推进器派发或 dashboard 事件页「洗 ink」/ 看板「拼节」按钮直触；本 skill 供 plot-design 在用户直呼推进时兜底调用。
  **agent 只拉起命令并转述 JSON，不自己写 ink**。在需要把某个事件洗成 ink、把某一节拼成台词、看哪些节能拼、或洗稿器报错时使用。
argument-hint: <event_id | section_id>
arguments:
  - event_id
  - section_id
allowed-tools: Read, Bash
---

# 洗稿器（ink-washer）

> **不要自己写 ink。** ink 由 Harness 的洗稿器按骨架调模型洗出来、过硬门禁才落盘。本 skill 的职责只有三件：拉起命令、读它返回的 JSON、如实汇报。
> 它是工作区里与本仓库并列的独立工具：说明见 `../Harness/ink-washer/README.md`（相对本仓库根）。

## 0. 入场

- **洗事件的单位是事件**：轻小说已交（`Event.status = 1`）或修订稿待重洗（`2`），事件已入节且所在的节已组章。挂条件的支线事件照常洗。
- **拼节的单位是节**，不分周目：节在待定稿（`0` / `-1`）且已组章，不挂条件的成员事件的事件级 ink 全部已批（`Event.status = 11`）、信封新鲜。
  挂条件的支线没有已批 ink 的先不写（裁剪预览）；成员全是支线的节至少要有一个已批，否则拒绝。
- 拒绝入场、门禁没过、让路各是什么意思、该做什么：见 Harness 的 `ink-washer/SKILL.md`。常见的五种——
  `novel_missing`（轻小说没到齐：回 dashboard 事件页出信封 / 交稿）、`envelope_stale`（信封过期——图在出信封之后变过：只指路，
  到 dashboard 事件页点「出信封」按新图重出、对照新信封核对轻小说，不要替人重出）、`novel_unconfirmed`（信封重出过、轻小说没重新交稿：
  只指路，人核对后重新交稿——原稿可用就事件页「原稿重新交稿」）、`branch_incomplete`（分支还没齐：一个选择的所有去向都没有已批的事件级 ink，
  或成员全是支线而一个都没批——写稿、洗 ink、批准之后重拼）、
  `gate_blocked`（洗了几遍仍有硬门禁问题，没有落盘：把留档目录给用户，不要自己改 ink 去凑门禁）。

## 1. 怎么跑

```bash
# 在本仓库根执行；python ≥ 3.10，图访问需 neo4j driver（Harness 下的脚本用 D:/python/python.exe）
R=../Harness/ink-washer/scripts/ink_runner.py

python $R status                                 # 节的清单：轻小说到了几个、事件 ink 批了几个、能不能拼
python $R wash --event <event_id> [--dry-run]     # 洗事件：轻小说 → 事件级 ink，Event 1 → 10 待审（--dry-run 产物只落状态仓）
python $R wash --events-ready                     # 图上轻小说已交、修订稿待重洗的事件挨个洗
python $R assemble --section <section_id> [--full-branches] [--no-polish] [--dry-run]   # 拼节：就绪的节 → 节级 ink，Section 0 / -1 → 10
python $R check --event <event_id>                # 对事件级 ink 跑门禁（零 LLM）
python $R check --section <section_id>            # 对节级 ink 跑门禁（零 LLM）
python $R relay --event <event_id> [--dry-run]   # 转写待审的事件级 ink：P5 角色的说话行改成代述行 `旁白:【角色名】:原话`（零 LLM、不写图）
```

- stdout 只有一个 JSON 对象，原样转述；过程日志走 stderr。一次洗稿通常一两分钟（调模型，可能重试几遍）。
- 退出码：0 完成（含 dry_run）/ 2 用法或配置 / 3 图库不可达 / 5 拒绝入场 / 6 门禁没过或写图后读回不对 / 7 已有洗稿在跑、限流或网络错误。
- **同一时刻只有一个洗稿在跑**；它占 1 路大模型额度（与编排会话共用套餐）。拿到 7 不要重试，等它结束。

## 2. 读结果

| 字段 | 含义 | 该做什么 |
|---|---|---|
| `outcome=published` | 洗事件：事件级 ink 已落盘、`Event.status` 已是 10——提醒到 dashboard 事件页批准或驳回。拼节：`script_path`、`events`、`targets`（每个选项怎么接的）、`pruned` 与 `branch_pruned`（裁掉了哪些选项 / 支线——裁剪预览不能正式发布，说清楚）、`changes`（增 / 改 / 删计数）、`changes_report`——**改动报告逐条转述给用户**，提醒到定稿查看页对照「润色改动」批准或驳回 |
| `outcome=dry_run` | 试洗 / 试拼，产物在 `ink_path`（洗稿器状态仓） | 把路径给用户过目；满意再真做 |
| `outcome=gate_blocked` | 洗了 `attempts` 遍仍有硬门禁问题，没有落盘、没有写图 | 逐条转述 `errors`，把 `run_dir` 给用户（里面有每一版的 ink、门禁结果、骨架与请求留档） |
| `outcome=refused` | 入场被拒 | 按 `reason` 指路（见上），原样转述 `detail` |
| `outcome=busy` / `error` | 已有洗稿在跑 / 配置、图库、模型端点问题 | 转述 `error`；`reason=status_changed` 是 ink 已落盘但图上没写成（洗的这一会儿里节的状态变了） |

## 3. 行为准则

- **不手写、不手改 ink 来过门禁**：硬门禁拦下的是结构问题，要么让洗稿器再洗一遍，要么是骨架 / 轻小说的问题（报给用户）。
- **不改图**：事件 / 节的状态、script_path、branch_pruned 只由洗稿器写。批准、驳回在 dashboard。
- **重做的前提**：事件在 `10` / `11` 时 `wash --event` 拒绝、节在 `10` / `11` 时 `assemble` 拒绝——要重做先由人在 dashboard 驳回 / 撤回。
- **通常不用本 skill**：轻小说已交、修订稿待重洗的事件与就绪的节都由 Harness 推进器派发（或 dashboard 事件页「洗 ink」/ 看板「拼节」按钮）。plot-design 只在用户直呼推进一个就绪的节时，调它兜底拼节。

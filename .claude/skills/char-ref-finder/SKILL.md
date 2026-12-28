---
name: char-ref-finder
description: |
  为角色节点自动取材最多 10 张真人参考照片候选（面相与气质梯度多样性铺开），经逐张 vision 目检筛选后落盘 `Asset/.cache/ref-image-candidates/<char_hexid>/` 并生成 `candidates.json` 与 `审阅单.md`，供用户在 Dashboard「🖼 参考图…」弹窗预览并一键选用。
  零图写入、不放正式 `参考图.jpg`、不改 `Character.ref_image_path`。
  在用户说「补参考」「找参考图」「参考图候选」「给<角色>找参考照」或角色缺参考图导致 DesignSheet 阻塞时使用。
argument-hint: <char_name_or_id>
arguments:
  - char
allowed-tools: Read, Bash, Write
---

# 角色参考图自动取材（char-ref-finder）

参考图不是 mood board，也不是姿态/场景参考，而是 `char-design-sheet` 首版三视图**图生图的单张真人外貌基准照片**（`06_角色美术/<char_hexid>/参考图.jpg`）。照片服装会被换成基础压缩衣、场景与姿态无关；`AppearanceStyle` 有值的字段压过照片，没值的维度随照片。本 skill 为用户铺开 10 张高质量候选（**面相与气质梯度铺开**：不同演员优先，同一演员取不同年代/发型/妆造的场面作补充），疏通参考图缺失阻塞。

> **红线**：本 skill **零图数据库写入**、**不触碰 `06_角色美术/<char_hexid>/参考图.jpg`**。启用参考图必须由用户在 Dashboard 生产看板点击「🖼 参考图…」弹窗两段确认完成。

---

## 流程（四步：只读查图 → Naver 新闻照取池 → 逐张目检 → 固化交付）

> 解释器按执行机选择：Windows 用 `D:/python/python.exe`，Linux/macOS 用仓库可用的 `python3`（需 PIL）。

### 1. 只读查 Character（取 `id / name / vibe` + `has_info` 固有 Info）

通过 `D:/python/python.exe .claude/scripts/cypher_exec.py`（在 `Asset/` 根下执行）只读查询角色基础信息与固有 Info（按 Schema，职业/家世/身份事实不进 `vibe`，必须顺带查 `has_info` 才不会漏掉关键气质线索）：

```cypher
MATCH (c:Character)
WHERE c.id = '<入参>' OR c.name = '<入参>'
OPTIONAL MATCH (c)-[:has_info]->(i:Info)
WITH c, collect(i.title) AS infos
RETURN c.id AS id, c.name AS name, c.vibe AS vibe, c.ref_image_path AS ref_image_path, infos
LIMIT 5
```

- 从 `name + vibe + infos` 提炼弱约束：性别、年龄段印象、社会身份/阶层感与气质基调。
- **性别无法推出时停止询问**：若仅凭 `name + vibe + infos` 无法可靠判断性别，先问用户一句再继续，禁止硬猜。
- 若 `ref_image_path` 非空，明确告知用户该角色已有参考图，本次**只产出候选与审阅单、不动现有 `ref_image_path` 与正式 `参考图.jpg`**。

### 2. Naver 影视演员新闻照取池（唯一取材源头，目标终选 4~7 张，先拉 20~30 张备选）

候选全部来自**影视演员新闻照**（新闻照天然是定妆/通稿受控布光，平光率高、面部干净，最利图生图转绘）。先抓待检池到 `Asset/.tmp/ref-finder/<char_hexid>/pool/`（脚本自动校验短边 ≥ 600px 与 SHA1 去重）：

- **选角**：凭你对演艺人员的知识，为角色 `name + vibe + 固有 Info` 的气质配 2~3 位真实演员（选角无需检索确认，直接进词）。先沿**年龄段印象、社会身份/阶层感、气质基调**三条轴映射到演员类型（话少务实中年男 → 宋康昊/陈建斌一类国民大叔脸；明亮活泼年轻女 → 朴宝英/杨紫一类明亮系），再落到具体人：一位最贴的主力，加 1~2 位同类型但面相有差异的梯度位——候选要铺开面相梯度，单押一位演员凑不出多样性。
- 取该演员的**韩文写法**（华人演员用中文名），拼三件套检索词：`<人名> 배우`、`<人名> 근황`、`<人名> 인터뷰`（可补 `<人名> 이벤트`、`<人名> 영화` 补量），执行：
  ```bash
  D:/python/python.exe .claude/skills/char-ref-finder/scripts/fetch_candidates.py news \
    --char-id <char_id> \
    --queries "<词1>" "<词2>" "<词3>" \
    --limit 30
  ```
- 每页直链约 4~17 条，量不足换检索词补拉一轮（不同词补不同场面：배우=活动定妆、근황=近况通稿、인터뷰=画报棚拍平光最多）。**网络慢时要小批量（1~2 词 × limit 10）后台跑**，中途杀进程会丢暂存池记录。
- 媒体水印（News1/gettyimages 等）、台标与照片背景**无需关心、无需备注**——画图模型会自行去除，不作为筛选项（但话筒等物体**遮挡面部**仍按硬标准 2 淘汰）。
- **族裔不筛**：中国角色可用韩/日演员对标气质，选中即定样。

> **禁止 AI 生成底图**：生成底图配额为 0，图生图基准必须为真人实拍质感。

### 3. 逐张 Vision 目检与多样性筛选

**禁止只看标题/alt/搜索摘要定案**（搜索摘要常撒谎）。必须用 `Read` 工具逐张打开 `Asset/.tmp/ref-finder/<char_hexid>/pool/*.jpg` 亲眼目检：

- **6 条硬标准（任一不符直接淘汰）**：
  1. **单人入镜**：无他人入镜，无明显前景遮挡物叠加。
  2. **面部清晰可提取**：五官不糊、不逆光过暗、无墨镜/口罩/手部遮脸、刘海不盖眼。
  3. **正面或微侧（≤45°）**：三视图需要正脸基准；纯背影/纯侧面/过度仰俯拍不合格。
  4. **体型可读**：全身最佳，至少大半身（能看出肩宽、头身比、体态）；仅大头/肩部以上特写淘汰。
  5. **真实实拍、平光面部干净**：短边 ≥ 600px（脚本已兜底），彩色实拍照片（淘汰黑白照与明显 AI 生成图）；优先柔和/平光棚拍/通稿，淘汰强顶侧光与重法令纹/抬头纹/眼袋粗糙肌理的纪实硬照——年龄感以发型/气质/穿搭呈现而非皮肤纹理，中老年角色也选显年轻的中年面孔（防图生图把写实纹路描成密集黑线，与赛璐璐画风割裂）。
  6. **妆造与五官宜动画化**：妆造朴素可剥离（避开浓角色妆、特效妆、年代剧盘发）；五官分布宜接动画公式（眼占比不过小、鼻嘴线条简洁）、脸型轮廓柔和。
- **软标准（vibe 弱约束）**：性别、年龄段印象、气质基调与 `name + vibe` 不冲突即可，不强求精确命中。
- **明确不筛**：场景（无关）、服装（会被换成压缩衣）、姿态（无关）、族裔精确性（选中即定样）。
- **多样性优先（铺开梯度）**：
  - 用户最终只挑 1 张脸，候选要铺开面相、发型、气质梯度：**不同面孔优先**——不同演员各选；同一演员取不同年代/发型/妆造的场面（活动照与画报棚拍）作补充梯度。
  - 交叉比对全部入选照片的面孔，**同一造型**（同场活动、同发型同妆造）若出现多次只保留最佳 1 张。
- **凑不满的预案**：首轮淘汰后不足目标时换检索词再补拉一轮；若仍不足，**交付实有数量**并在 `shortfall` 说明缺口维度，绝不硬凑不合格图。

### 4. 固化落盘与汇报

1. 将选出的至多 10 张（按推荐度从高到低排序）写成暂存选片清单 `Asset/.tmp/ref-finder/<char_hexid>/selection.json`：
   ```json
   {
     "query_note": "从 name+vibe+固有 Info 提炼的弱约束与实际使用的检索词",
     "shortfall": "",
     "items": [
       {
         "pool_id": "nv_01",
         "model_hint": "金智媛·活动长直发",
         "readability": "正面清晰、无遮挡、大半身站姿体型清楚",
         "vibe_fit": "气质相符点；若有小冲突一并写明",
         "rating": 5,
         "note": "一句话推荐理由"
       }
     ]
   }
   ```
   - **`pool_id` 必须是看过那张图的编号**：一次并行 `Read` 多张图时，返回顺序不保证与调用顺序一致——按「第几个结果」记 pool_id 会张冠李戴，且不报错。拿不准就单独 `Read` 那一张确认。
   - **续改单张**：要沿用上一批定稿里的某张，条目加 `"reuse": true`（按 `pool_id` 从上一批 `candidates.json` 取图）；只给要换的图重新抓图。暂存池清空后重新抓图的编号接着上一批排、不重号。
2. 执行固化命令（写入 `01.jpg`~`NN.jpg`、生成 `candidates.json` 与 `审阅单.md`，并清理 `.tmp/ref-finder/<char_hexid>/`；先全部写好再整体替换，中途失败不动上一批）：
   ```bash
   D:/python/python.exe .claude/skills/char-ref-finder/scripts/fetch_candidates.py finalize \
     --char-id <char_id> \
     --char-name "<char_name>" \
     --spec .tmp/ref-finder/<char_hexid>/selection.json
   ```
3. **拼对比图自查（汇报前必做）**：用 Pillow 把 `01.jpg`~`NN.jpg` 缩成带文件名标签的宫格对比图（放 `Asset/.tmp/`，看完即删），`Read` 这一张图，逐格核对「文件 ↔ 评语 ↔ 推荐度」对得上。对不上就改清单重新 finalize（沿用的标 `reuse`，不要重抓整池；注意 selection.json 在暂存目录里，finalize 后会被清掉，要改就得重写）。
4. **向用户汇报**：
   - 简要交代候选数量（新闻照入池几张、终选几张）、多样性铺开核对情况（不同演员/不同场面）、缺口说明（如有）；
   - 贴出审阅单表格摘要（文件名、渠道、可读性、vibe 贴合点、推荐度）；
   - 指明存放目录 `Asset/.cache/ref-image-candidates/<char_hexid>/`，并指引用户：在 Dashboard 生产看板（`http://localhost:8502/board?tab=char&sel=<char_id>`）点击该角色的 `Character` 或 `AppearanceStyle` 节点 → 点击「🖼 参考图…」弹窗即可看大图并一键选用（剩余候选自动留档备胎）。
   - 若用户都不满意，根据用户否决理由（如太老/太年轻/气质不对）换检索词重跑一轮。

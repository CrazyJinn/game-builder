---
name: char-prompt-assembler
description: |
  从调用方传入的节点数据（设计元素 tags + 自由文本）组装图片生成提示词，派生为 prompt 文件并返回其路径。
  四种模式（均为图生图，模式语义见正文各节）：DesignSheet / DesignSheetDelta / IllusDesign / StandingIllustration。
  纯产出层：不读写图数据库、不写 status，所有数据由调用方通过 data 参数提供。
  在需要为美术节点组装提示词或被其他 skill 调用时使用。
argument-hint: <mode> <data_json>
arguments:
  - mode
  - data
allowed-tools: Read, Bash, Write, Edit
---

> **纯产出层**：本 skill 只负责组装 prompt 文件并**返回文件路径**，**不读写图数据库、不写 status**。节点 `prompt_path` 字段与 `status` 由调用方（生产 skill）在「保存结果」步统一写入。`status=-1`（作废重做）时调用方会再次调用本 skill 覆盖旧 prompt 文件——本 skill 每次被调用都重新组装并覆盖。

# 提示词组装

从调用方传入的**设计元素 tags + 自由文本**组装图片生成提示词，派生为 **prompt 文件**并返回文件路径。不读写图数据库——所有数据由调用方通过 `data` 参数传入。

## 核心转换：tags → 自然语言

数据节点的可枚举维度以**标签**形式存储。组装时将每个标签展开为**自然语言描述句**，与自由文本字段一起，按 reference 模板的 markdown 结构组织成完整 prompt。

**复合字段**（以 Schema 字段表「合成组合」标注为准，如 eye/hair/garment）的值已是**合成组合描述**（如 `琥珀色上挑眼`、`深棕色大波浪长发`、`棉衬衫`），直接作为该维度的自然语言使用，无需再展开子维度。

- 标签 `hair_color=黑;挑染银` → "黑色长发，发丝间挑染银色"
- 标签 `garment="棉白衬衫"` → "白色棉质衬衫"

## 编写原则

- **标签展开为完整描述句**：转为自然语言（写"黑色长发"而非"hair_color:黑"）
- **主体 → 细节 → 风格**：先写主体，再补细节，画风放末尾——适用于 A-delta/B/C；**模式 A 例外**：段序固定「参考图任务 → 画风 → 补充特征」（勿调换——参考照片写实感渗透是本模式首要失败模式，渲染框架须先于属性细节建立）
- **中文提示词**，按 reference 模板的 markdown 结构（标题/编号）组织
- **只提取不创作**：内容来自 data 参数（tags + 自由文本）和 `00_init/美术风格.md`，不臆造
- **去重不矛盾**：同维度的信息只在 tags 中表达一次（服装款式/颜色/材质统一在 `garment` 标签），避免提示词出现重复或矛盾描述
- **体态气质只用正向措辞，禁止负面体态词（含否定式）**：prompt 中不得出现「驼背 / 佝偻 / 含胸 / 塌腰」等负面体态字样——**否定句式也不行**（「不驼背佝偻」会把该体态词喂给模型、反而画出该姿态）。上游 delta_notes 若含此类否定句，组装时**丢弃该句**，用正向词替代表达（如「站姿挺拔舒展，肩背舒展打开，眼神坚定从容」）

## 输出流程（四种模式通用）

1. 解析 data，提取 tags（分号分隔串，需 split）、自由文本字段、`node.id`，以及调用方声明的 `output_path`
2. 从 `00_init/美术风格.md` 读取全局风格参数（线条、上色、色调等）；**背景按该文件「角色图片背景」节分模式处理——模式 A/B 画风段背景行固定声明不透明纯色背景（白色），模式 C 在画风段固化英文透明措辞（见模式 C 与立绘模板）**；**分辨率按当前模式从该文件的对应条目动态提取后写入 prompt 画风段（ASCII `x` 分隔，勿引入中文乘号 `×`）**——模式 A/B 取「设计图 / 立绘设计图」分辨率，模式 C 取「立绘」分辨率
3. 按模式规则组装 markdown prompt（见下方各模式 + reference 模板的维度结构）
4. 用 **Write 工具**写 prompt 文件到调用方在 data 中声明的 `output_path`（不经 shell，markdown 无损；目录不存在时 Write 自动创建）。**路径由调用方决定，assembler 透传，不自行拼接；各模式均要求调用方在 `data` 中提供 `output_path`**
5. **返回 prompt 文件路径**给调用方（由调用方写入节点 `prompt_path` 字段）

> prompt 文件路径由调用方在 `output_path` 入参中声明，assembler 透传使用；每个节点的路径唯一性由调用方保证。

## 模式A：DesignSheet（参考图图生图）

为三视图设计稿组装提示词——以调用方传入的**单张真人参考照片**为外貌基准图生图；`appearance` 是用户对照片的**手工覆盖项**：**有值的字段压过照片，没值的维度随照片**（逐字段判定，不要求全量——通常只有身高）。聚焦角色外貌，不涉及衣着——角色统一穿着深色基础衣物（黑色长袖压缩上衣与深色全长压缩裤，措辞为固定值，勿改回贴身/背心/短裤类），**赤足光脚、双足裸露**（参考照片的鞋履会渗透进转绘图，足部状态显式锚定为光脚），与肤色形成高对比。详细维度映射见 [references/template-设计图提示词.md](references/template-设计图提示词.md)。

**data 参数结构**：
```json
{
  "appearance": {
    "tags": {"(只放有值的字段，全空时传 {}；可用键：shape_language / age_impression / body_type / skin_tone / ethnicity / hair / eye / lip_shape / marks)": "..."},
    "height_cm":"(可选 int)"
  },
  "character": {"id":"<char_id>","name":"...","vibe":"...(人物调性，无则空)"},
  "base": {"image":"06_角色美术/<char_id>/参考图.<png|jpg|jpeg>","summary":"真人参考照片（单张，路径=Character.ref_image_path 属性或 hexid 目录探测）"},
  "node": {"id":"<designsheet_node_id>"},
  "output_path": "06_角色美术/<char_id>/<ds_id>/prompt.md"
}
```

组装（**段序固定勿调换**）：**参考图任务段**（措辞为固定值：一张真人参考照片为外貌依据、转绘为动画风格、照片仅作外貌参照外貌细节以下方补充特征为准、不得保留照片质感/真实皮肤纹理/摄影光影）→ **画风段**（从 `00_init/美术风格.md` 动态提取六条；背景行固定声明**不透明纯色背景**白色，无渐变、无纹理、无场景元素——设计图产物非透明；分辨率取「设计图 / 立绘设计图」条目动态提取，ASCII `x` 分隔；**色调行的发色 / 瞳色 / 肤色逐项看 `hair` / `eye` / `skin_tone` 有没有值：有值的项写「按下方补充特征」、没值的项写「按参考照片提取」，统一以「提纯为干净的固有色」收尾**）→ **补充特征段**（七条结构固定、**每条只写有值的字段**：①体型与身形比例 ← height_cm / body_type / shape_language / age_impression ②面部与五官 ← ethnicity / eye / lip_shape / skin_tone ③发型 ← hair ④基础衣物（固定措辞，含赤足光脚）⑤特殊标记 ← marks ⑥气质神态 ← Character.vibe（人物调性单一事实源）⑦姿态固定句「静态站姿，双手自然垂于身侧，无交叠、叉腰、持物等动作」。**没值的字段不编、不猜照片内容**——所在条目里没值的部分写一句「以参考照片为基准」，整条都没值时该条只写这一句（各条的固定写法见模板）；没值的维度禁止自行写「无…」类否定句。**字段值原样带入**：它们是用户手工填的明确意图（含「去除参考照片上的…」这类否定式），不改写、不弱化、不丢弃。**配色不进设计图提示词**——配色逻辑属造型/着装范畴，设计图聚焦外貌，配色渗透会污染底衣外貌基准；**段首锚定句「以下补充特征与参考照片不一致时，一律以补充特征为准」是固定值，勿改写**——没值的维度写的是「随照片」，与照片不冲突，这句对每一条都成立；各维度正文**正向陈述**属性，禁止**自行**添加「不采用照片中的XX、改为XX」式否定——那会把照片特征喂给模型，反而画出该特征）。图面要求**无描述性文字**（无标签/注记/说明文字），三视图可附 3 宫格特写（面部、手部等，见模板三视图规则）。

## 模式A-delta：DesignSheetDelta（图生图增量版）

为**设计图增量版本**组装提示词——以参考版设计图为底图，仅变更口述维度（剧情永久外貌变更如剪发）。详细维度结构与增量纪律见 [references/template-设计图增量提示词.md](references/template-设计图增量提示词.md)。

**data 参数结构**：
```json
{
  "base": { "image": "06_角色美术/<char_id>/<base_ds_id>/设计图.png", "summary": "参考版设计图（同人物）" },
  "delta": { "notes": "<口述改动原文>", "negation": "<对参考图旧特征的显式否定（只否定被变更维度）>" },
  "character": {"id":"<char_id>","name":"..."},
  "node": {"id":"<新designsheet_node_id>"},
  "output_path": "06_角色美术/<char_id>/<新ds_id>/prompt.md"
}
```

组装（按模板四段顺序）：**同一人物开篇**（「与参考图为同一人物的角色设计图，全身三视图」）→ **保持段**（面部五官/体型肤色/特殊标记/黑色长袖压缩上衣+深色全长压缩裤底衣+赤足/静态姿态构图均与参考图完全一致不变）→ **变更段**（仅 `delta.notes` 展开为具体视觉描述句，唯一变更来源，禁止顺手改未口述项）→ **否定锚定段**（`delta.negation` 原样写入，压制参考图惯性）→ 画风段（同模式 A：三视图、无描述性文字、不透明纯色白背景、分辨率动态提取）。底衣措辞沿用模式 A 固定安全值。

## 模式B：IllusDesign（图生图）

为着装适配立绘设计图组装提示词。聚焦着装描述，不重复角色外貌（图生图以 DesignSheet 为参考底图，外貌已在底图）。详细维度映射见 [references/template-着装提示词.md](references/template-着装提示词.md)。

**data 参数结构**：
```json
{
  "costume": {
    "tags": {"vibe":"...","garment":"...","footwear":"...","accessory_type":"..."},
    "notes": "...(可选)"
  },
  "character": {"id":"<char_id>","name":"..."},
  "node": {"id":"<illusdesign_node_id>"},
  "output_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/prompt.md"
}
```

组装：从 `costume.tags` 展开着装（vibe 调性定调 / 材质+颜色+类型 / 鞋 / 配饰）为自然语言，画风放末尾。开头声明与画风段**不写背景内容**，画风段背景行固定声明**不透明纯色背景**（白色，产物非透明，禁止任何透明措辞）；图面要求**无描述性文字**，三视图可附 3 宫格特写；**画风段分辨率取美术风格.md 的「设计图 / 立绘设计图」条目（动态提取，不硬编码数值，ASCII `x` 分隔）。**

## 模式C：StandingIllustration（图生图，一次出两份）

为立绘表情变体组装**两份产出**：立绘 md（中文）+ 伴生动作规格 motion.md（朝向/档位/英文动作文本）。2026-12-01 双提示词方案：立绘是「动作完成后的那一帧」也是台词期间长时保持的姿态——**姿势必须落定**。详细规则见 [references/template-立绘提示词.md](references/template-立绘提示词.md)。

**data 参数结构**：
```json
{
  "stand": {"vibe":"...(自由文本:该变体的调性，出图的首要依据)", "variant_label":"...", "static": 0},
  "character": {"id":"<char_id>","name":"...","gender":"男|女","vibe":"...(可选：角色调性；锚点分支的站姿按它定调)"},
  "node": {"id":"<standing_node_id>"},
  "output_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.md",
  "motion_path": "06_角色美术/<char_id>/<ds_id>/<cos_id>/立绘/<stand_id>.motion.md"
}
```

组装（两份产出，同一语义源，一次完成；`gender` 决定 motion.md 英文里的 she/he）：

1. **立绘 md**：章节结构固定 `## 主体`（含朝向）→ `### 表情`（眼睛/眉毛/嘴巴/头部）→ `### 动作与姿态`（手部/下肢/情绪参考）→ `## 画风`（分辨率取美术风格.md「立绘」条目动态提取）→ 固定透明背景行（原样写入一字不改）：`**背景**：主体完整居中，fully transparent background with alpha channel, no background elements, no cast shadow on background`。**姿势段按落定态写**（编写要点见模板：手势已到位、不写「正要/快要」、不朝镜头、嘴部静态口型、幅度上限=可保持）。朝向在主体段写明，并从枚举取值（front / three-quarter / side / back）写进 motion.md 的 `orientation`，两处必须一致。
2. **motion.md**：`orientation` / `motion_tier`（S 小情绪单部位 / M 中等 2~3 部位 / L 强情绪或举手大跨步）/ `end_pose`（末帧姿势英文，姿势段的直接派生、朝向显式）/ `transition`（锚点姿势→末帧：表情先变→头/上身→手到位→收在末帧，2~4 个先后小变化一句写完，不写时间词）/ `moving_hold`（可选，仅 L 档：到达末帧后的眨眼/呼吸微动）。**帧数不写**（消费方按档位派生）。写完自查：`uv run python -I .claude/scripts/motion_spec.py --check <motion_path>`（校验不过不落图；调用方 `char-stand-designer` 的 preflight 会再校验一次）。
3. **锚点分支**（`static=1`）：**站姿按角色性格写，骨架与硬约束固定**（规则、手位取值表与完整示例见模板「锚点分支」）——三个槽位（手位 / 重心与下肢 / 头部与神态）依据 `character.vibe`、五维、这套着装里确实有的东西来填；节点上的 `vibe` 只是通用调性，不原样抄进主体句。motion.md 的 `orientation: front`、`end_pose` = 站姿的英文直译，`motion_tier` / `transition` 沿用节点已有 motion.md 的值（没有就用模板的默认 idle 句，`M` 档）；无 `moving_hold`。
4. **手持物品与交互禁令**（沿旧）：参考图已有的手持物品不丢失不改变不新增；不描述手持物本身；手部仅限自体姿态；vibe 里的交互情节只领会情绪不转化为动作。
5. 透明触发需措辞与 API 参数双在场——调用方生成时须同时传 `--background transparent`（png 已由 infra-image-generator 全局强制）。

返回 **两个路径**（`output_path` 与 `motion_path`）给调用方，由调用方随 `status=10` 一并写图（三字段 + 路径）。

## 参考文档

- [设计图提示词模板](references/template-设计图提示词.md) — 维度结构与编写要点（模式A）
- [设计图增量提示词模板](references/template-设计图增量提示词.md) — 保持/变更/否定锚定结构与增量纪律（模式A-delta）
- [着装提示词模板](references/template-着装提示词.md) — 维度结构与编写要点（模式B）
- [立绘提示词模板](references/template-立绘提示词.md) — 表情+动作要素与变体规则（模式C）

> 模板文件的**维度结构**有效，但数据源以本文件各模式的 data 结构（tags + 自由文本）为准。

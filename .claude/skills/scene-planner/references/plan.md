# 平面图规程（scene-planner）

> 适用于所有地点。解析与外壳算法在 [.claude/scripts/svg_plan.py](../../../../.claude/scripts/svg_plan.py)，零件进 Blender 在 `scene_kit.build_shell`（由 `blend_build.py` 自动调）；驱动是 `blend_run.py`。本文件是 scene-planner 要用的全部：画法、报警、外壳怎么来、布局审查、命令、经验、裁定、术语。

| 节 | 讲什么 | 什么时候读 |
|---|---|---|
| 1 | 文件放在哪 | 找文件 |
| 2 | 平面图怎么画、报警码 | 画图、改布局 |
| 3 | 外壳是怎么来的 | 想知道哪些东西不用手摆、改图后谁受影响 |
| 4 | 布局审查与改房间尺寸 | 首画、全量审阅、「太小 / 太空」 |
| 5 | 命令、stdout 标记 | 跑命令 |
| 6 | 经验与已知缺口 | 动手前后翻一遍 |
| 7 | 用户已裁定 | 想问用户之前 |
| 8 | 术语 | 遇到不认识的词 |

## 1. 文件放在哪

产物目录 `07_场景美术/<loc>/`。目录名与文件名都是节点 id，图上 `n.id` 就是 hexid。

| 文件 | 管什么 | 入库 |
|---|---|---|
| `<loc>.svg` | 平面图，布局真源：楼层、房间、区域名、门窗、Spot 归属 | 是 |
| `<spot>/<spot>.build.py` | Spot 脚本（scene-setter 的）：近场物件、楼梯、剪影卡、每个 Scene 的灯与相机 | 是 |
| `<spot>/<scene>/background/*` | 机位产物（scene-layer-designer 的） | prompt 与成图是，参考图否 |

工作目录 `.tmp/scene-bg/<loc>/`（不入库，随时可删）里的 `<loc>.blend`、`<loc>.scenes.json`、`check.json`、`plan_cams.png`、`section_L<层>.png`、`preview.png` 都是 build 步重画的派生物。planner 只看 `section_L*.png` 和 `plan_cams.png`。

Spot 的 `dsl_path` 登记 Spot 脚本路径，以 `.build.py` 结尾 = 已建模；平面图和 Location 由它所在目录推导。**文件落盘 ≠ 图上有节点**：dashboard 与出图链只读图（`Location-[:part_of]->Spot-[:realizes]->Scene`），不扫磁盘——svg 里画了房间、图上没 Spot，看板看不到，不是 bug；Spot 由 event-stager 建。

## 2. 平面图怎么画

**首个 Spot 建模时画**，不随 Location 建档出草图（占位 Location 只是个名字，没有空间事实可画）。画的时候圈出已有 Spot 的房间，并把这类场所必然会有、叙事没提的房间一并画成占位（住宅的卧室、厨房、卫生间；餐饮的后厨、卫生间；场馆的卫生间、更衣室……）。占位房间不挂 `data-spot`，报 W06 就是待物化清单，哪间被事件用到再由 event-stager 建 Spot。

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 34 9">
  <g id="plan">                                                    <!-- 手写层，单位米 -->
    <g class="floor" data-level="1" data-height="3.0" transform="translate(0.5,0.5)">
      <rect id="<spot_hexid>" class="room" data-spot="<spot_hexid>" data-height="3.0" x="0" y="0" width="6" height="8"/>
      <text class="label" x="3" y="4">客厅</text>
      <rect id="<spot_hexid>" class="room" data-spot="<spot_hexid>" x="6.2" y="0" width="5.8" height="8"/>
      <text class="label" x="9" y="4">门厅</text>
      <rect class="room stair" data-kind="stair" x="12.2" y="5" width="3" height="3"/>
      <text class="label" x="13.7" y="6.5">楼梯间</text>
      <line class="door" x1="6" y1="3" x2="6" y2="4"/>             <!-- 顺着墙画，落在两间之间的缝里 -->
      <line class="window" x1="1" y1="0" x2="3" y2="0" data-sill="0.9"/>
    </g>
    <g class="floor" data-level="2" data-height="2.8" transform="translate(16.5,0.5)">
      <rect class="room" data-spot="<spot_hexid>" x="0" y="0" width="12" height="8"/>
      <text class="label" x="6" y="4">卧室</text>
      <rect class="room stair" data-kind="stair" x="12.2" y="5" width="3" height="3"/>   <!-- 与一层楼梯间对位 -->
      <line class="door" x1="12" y1="6" x2="12" y2="7"/>           <!-- 通楼梯间 -->
    </g>
  </g>
  <g id="overlay"/>                                                <!-- 生成层，重建时覆盖，不手写 -->
</svg>
```

| 写什么 | 怎么写 |
|---|---|
| 一层 | `<g class="floor" data-level="1…" data-height="层高" transform="translate(x, y)">`。各层在图上并排摆开；房间坐标写在本层自己的坐标系里，不含 translate，所以上下层直接对位 |
| 房间 / 区域 | `rect.room` 或 `polygon.room`，**室内净范围**，只能横平竖直。`id` 写 Spot hexid（外壳零件用它命名），`data-spot` 是归属，`data-name` 或落在房间里的 `text.label` 是区域名 |
| 区域类型 | `data-kind`：`room`（默认）/ `stair` 楼梯间 / `corridor` 走廊 / `open` 室外场地（只有地面，四周各宽出 40 m） |
| 层高 | 楼层写 `data-height`；某间不同再写房间自己的 `data-height` |
| 颜色 | `data-wall` / `data-floor` / `data-ceiling`，值是 `#rrggbb` 或 `#rrggbb:材质词`。材质词只影响渲染的粗糙度，目前不进提示词 |
| 室外场地 | `data-kind="open"` 的区域只有地面，四周各宽出 40 m；`data-ground` 是地面相对本层地面的高度（可为负）。贴着室内房间的场地要写 `data-ground="-0.02"`，否则地面与室内地板同高、重叠闪烁 |
| 分区（开放场景） | 室外场地里的功能区域：`rect.zone` / `polygon.zone` / `circle.zone`（圆写 `cx cy r`）/ `polyline.zone`（轨道，写 `points`）。`data-name` 区域名、`data-type` 类型（下表）、`data-spot` = 归哪个 Spot 的脚本刻画（不写 = 只占位、不刻画）、`data-h` 体块高度、`data-floor` 地面色。**体块只给没人刻画的分区**：归 Spot 刻画的分区写了 `data-h` 也不出体块，只铺地面色。分区必须落在场地红线内；有体块的分区之间不能相压，平的分区可以被压 |
| 分区类型 | 平的：`plaza` 广场 / `path` 步道 / `lawn` 草坪绿化 / `parking` 停车场 / `water` 水面 / `track` 轨道。有体块：`building` 建筑 / `booth` 售卖亭 / `service` 服务设施 / `gate` 闸机·出入口 / `ride` 游乐设施（不归 Spot 刻画的这五类没写 `data-h` 按 3 m 出体块并报警） |
| 门扇 | 门默认闭合，每扇门放一扇门扇；`data-panel` 写它的 `#rrggbb:材质词`（默认木门） |
| 门 | `line.door`，**顺着墙画**，落在两间之间的缝里或外墙线上。高 2.1，`data-height` 可改。**门默认闭合**，门外是房间、室外场地还是什么都没有都一样；要通道（不放门扇）写 `data-open="1"` |
| 窗 | `line.window`，同上。窗台 `data-sill`（默认 0.9），窗高 `data-height`（默认 1.3） |
| 楼梯间 | 上下两层各画一个、位置对齐：上层不铺地板（留洞），下层不铺天花；楼梯本身在 Spot 脚本里建 |

- 图纸上向右是 +x，**图面向上是 +z**。单位米。
- 相邻两间之间留 0.2 m（墙厚 0.1，各出一面）；不是 0.2 会报警。
- 单层地点可以不写 `floor` 分组（按 1 层处理，会有一条提醒）。
- 开放大场景的对岸、远山画不进场地红线：平面图只圈场地和近处的分区，远景归 Spot 脚本建成有名字的物件。

**报警**（`svg_plan.py` 只报告，不拦；build 时以 `BUILD_PLAN WARN` 打出来）：

| 码 | 意义 |
|---|---|
| W01 | 房间重叠 |
| W02 / W03 / W04 / W05 | 门不在墙上 / 上层开门通向室外 / 窗不在墙上 / 窗在内墙上 |
| W06 / W07 / W08 | 房间没归属 Spot（占位房间，预期态）/ Spot 没有房间（跑 check 时按图上的 Spot 对）/ Spot 跨楼层 |
| W09 / W10 | 楼层在图上叠在一起 / 楼层号不是 1…N |
| W11 / W12 / W13 / W14 | 不支持的 transform / 形状 / 数字或颜色写错 / 没有 floor 分组或标签不在房间里 |
| W16 / W17 / W18 / W19 | 外景没有敞开区域 / 墙不横平竖直 / 门窗不与墙平行 / 墙缝不是 0.2 |
| W20 / W21 / W22 | 分区超出场地红线（或没有场地可放）/ 有体块的分区相压或压在房间上 / 分区的 `data-spot` 在图上没有对应区域 |

画完或挪完房间跑一次 `--fit-viewbox`，否则浏览器打开只看到左上角一小块。

**画图的坑**：门斜着跨墙缝画（如 `(6,3)→(6.2,4)`）会报 W02/W18——画成 `(6,3)→(6,4)`；楼梯间上下两层各画一个且位置对齐。**改报警规则前先问这条警是否只对室内成立**——把室外场地挪到房子旁边后，原本合理的窗 / 墙缝规则会把它误判成内墙。

## 3. 外壳是怎么来的

没人手写墙。`blend_build.py --loc` 先按 svg 出外壳，再依次跑 Spot 脚本：

```
<loc>.svg ──svg_plan.shell_parts──▶ 零件（轴对齐长方体）──scene_kit.build_shell──▶ 进 blend 的 shell collection
```

- 房间的多边形是室内净范围，墙贴在外面、厚 0.1 m，从地板之下立到层高；门窗处按洞分段，不用布尔。
- 每间自己的地板（厚 0.1，顶面在楼层地面高度）和天花。下面还有楼层的房间，天花整体下移 0.11 m。
- 楼梯间：上层不铺地板，下层不铺天花；楼梯本身由 Spot 脚本建。
- 门：默认闭合放门扇，居中在门洞里；`data-open` 的是通道。门的两边都是室内时门洞脚下补一条地面。
- 分区：铺一层地面色（比场地地面高 0.02 m）；出了体块的出方盒，圆出圆柱；折线不出东西。
- 建筑外观件：贴在露在外面的墙上的外墙外皮、屋面板、窗的玻璃面与框、门外是建筑外面的门的门前平台与雨棚——只给室外机位看。颜色是默认值，平面图上改不了；要坡屋顶、材质分区、门廊，由 Spot 脚本自己建。

**对 planner 的含义**：你在 svg 上改的每一样——房间挪位、变大、门窗开关、层高、分区红线——都会改变这些派生物，而 Spot 脚本里的家具、灯、相机坐标是绝对的，不会跟着走。所以改完布局必须把改动清单交给 scene-setter（它按自己的规程对齐脚本：贴墙件跟墙走、相机重新站位、灯补、窗外天光片挪）。

## 4. 布局审查与改房间尺寸

### 全量审阅（首画 / 「过一下平面图」）

对每张 svg 跑 `svg_plan.py <loc> --json -`，打印房间（kind / 归属 / bbox / 面积 / ground）、门窗坐标、报警数、`view_box`；再对账三样——文件 `viewBox` 与解析 `view_box` 是否一致、svg `data-spot` 集合与图上该 Location 的 Spot 集合是否相同、贴着室内房间的 `open` 场地是否都写了 `data-ground`。纯室外地点看 `zones` 是否为 0（空图，见 §2「分区」）。Spot 名与 Location 名重复（`火锅店-火锅店`）是 Schema 规定的整点 zone 命名，不是问题。

**该修的**：两间室内房间的墙缝不是 0.2；名字是门口 / 门外 / 前坪之类的室外场地和它服务的房间之间隔着空地（应贴到 0.2）；门窗伸出墙角；同一面外墙的两个房间错位几厘米。

**不该修的**：同一地点下两块各自独立取景的室外场地相隔上百米（地面各向外延 40 m，挨近就重叠闪烁，分开是有意的）；入户门外是没建模的街道，门是闭合门扇。

**平移一个房间要连着走三样**：svg 里的矩形、只挨着它的门窗（两边都有房间的内门不动）、交给 scene-setter 的清单里写明这个 Spot 脚本的物件 / 相机 / 灯位要整体平移多少。

### 对照设计初衷

尺寸对了不等于符合初衷。拉图上的描述逐地点对：Location `description`（一句话定位，含「两层」「独栋」「临街」这类结构词）、Spot `description`（这个区域是什么、含哪些角落）、Scene `vibe`（「挑高」「空旷」「狭小」是高度与面积的证据）。

- 描述说「两层」而 svg 只有 1 层 = 不符；拆层牵涉楼梯间、哪层归哪些房间，出草案等拍板。
- vibe 写「挑高」而 `data-height` 是普通层高 = 不符，改一个属性即可。
- Location 描述点名的分区 svg 里没有 = 缺，没 Spot 的室内房间同样先问。
- 门窗名与所在房间不符不一定是错名：先看 Spot 描述（厨房角就在门厅，窗叫「厨房小窗」是对的）。

### 改房间尺寸（只动 svg，不碰 `.build.py`）

- **深度：推入口墙**（图纸上方，z+），带家具 / 窗的远墙不动，门线随墙走（`y1=y2=新入口边−0.05`）。这样现有贴墙件与窗后天光片不脱节；相机仍站原位，离门从 0.3 m 变 2 m，**画面暂不变**——在汇报里写明要等 scene-setter 把机位退回门口才真正变深。矩形写法固定为 `y = 远墙 − height`（别沿用旧的 y 再改 height——远墙跟着挪了，墙上的窗留在原地报 W04）。
- **宽度**：相机居中的两侧对称扩；相机偏一侧的往对侧扩；挨着邻室的墙不动。侧墙上挂着东西（货架 / 临街窗 / 卡座）时优先往另一侧扩；非要推这面墙，窗随墙平移、窗两端必须仍落在该墙跨度内。
- **室外场地跟着让位**：保持与房子 0.2 缝，不与新房间重叠（W01）。
- **尺寸按场所性质各取**：整店 / 场馆拉大（火锅店 13×9、书店 14×9、训练馆 16×10 一类），小店取中（10×7.5 一类），酒馆 / 服装店这种本来就紧凑的少拉一点，门厅这类过渡区可以宽而浅。用户给过的尺寸口径只是下限，不是模板；居家按用户给的数。
- 相邻房间拼同一门面时对齐入口墙（宁可少 1 m 深），两间远墙拉齐。

**做法**：先把 svg 拷到 scratch 的 `before/`，改完跑 `--fit-viewbox --png` 出 `after/`，用 before/after 拼一张对比图随汇报给用户；拍板后对准仓库落盘，再 `--json` 复核报警。用 ElementTree 改 svg 的两个坑：写回时用改过的 root，别重新 parse 再序列化（改动全丢且不报错）；先 `ET.register_namespace("", svg 命名空间)`，否则整份变成 `ns0:` 前缀。文本定点替换属性比 ET 回写干净——ET 会把全文件的自闭合风格改掉、diff 翻倍。

## 5. 命令

在 game-builder 根下跑，以 `uv run python` 起头（仓根环境带 requests、numpy、PIL）。

```bash
uv run python .claude/scripts/svg_plan.py <loc_hexid 或 x.svg>            # 解析 + 报警 + 平面预览（不依赖 Blender）
uv run python .claude/scripts/svg_plan.py <loc_hexid> --fit-viewbox       # viewBox 改成刚好包住全部内容；画完 / 挪完房间跑一次
uv run python .claude/scripts/svg_plan.py <loc_hexid> --styled-svg -      # 给人看的整图：房间填色、门窗着色、区域名与尺寸；--here <spot_hexid> 红框那间房
uv run python .claude/scripts/svg_plan.py <loc_hexid> --json -            # 结构化结果（房间 bbox / 门窗 / 报警 / view_box）
uv run python .claude/scripts/blend_run.py build,plan,section --loc <loc_hexid>   # 生成机：外壳 + 平面图叠机位 + 剖面图，不需要 Spot 脚本
```

- **对仓库里的 svg 跑 `svg_plan.py` 必须显式 `--png` 指到 scratch**：缺省写 `<x>.png`，会落进 `07_场景美术/`。
- **`--json` 的坐标是平面 (x, z)，不是图纸 y**：`rooms[].bbox` 的 z = −图纸 y，入口在 +z = 图纸上方；与脚本坐标比对时先把 z 取负。
- stdout 里 `BUILD_PLAN <loc> 楼层 N 房间 N 分区 N 门窗 N 零件 N 报警 N 外观件 N`、`BUILD_PLAN WARN <码>` 是给你读的；`PLAN_SKIP <loc> 没有 <svg>.svg` = 还没画。
- 看图不读原图：原图只有 rect / line 与 `data-*`，没有样式，直接打开是一堆黑块。走 `--styled-svg` 或 dashboard 场景页签的节点卡（Location / Spot 卡红框所在房间）。
- Blender 里脚本抛异常退出码仍是 0，驱动靠 `--python-exit-code`；别的工具拉起 Blender 跑脚本也要带。

## 6. 这条链上的经验

- **不进 Blender 的单测只能验结构，验不了几何。** 新加的几何第一次必须在真 Blender 里对着剖面图核一遍。
- **只报不拦的检查也要先校准。** 误报和漏报一样贵；贴墙的家具要留容差。
- **平面图一改，脚本就过期。** 对齐归 scene-setter，但清单要你列。
- **朝 +y 偏是往左看。** 图纸 y 向下那一侧在机位的左手边。给江面、桥塔定左右时先想清楚。
- **核几何的图不要光照。** 剖面图平光、只描轮廓；光照只留给要送去出图的参考图。
- **门脸是贴片搭的地点**（星耀电竞基地、网咖的门口）有 Spot 脚本自己搭的门面墙，真外墙外移之后整组留在室内——改这些地点的外墙时在清单里点名。
- **开放场景不能只画一块空地**：只画 `open` 矩形的室外地点，布局全留在 Spot 脚本物件坐标里，dashboard 上读不出「园子里哪是哪」。先扩红线到脚本物件实际所在，再按「平的铺底、体块在上」圈分区，已刻画的挂 `data-spot`、占位的不挂。
- **可看的图上文字别压线**：标签放线的一侧，竖线左右放、横线上下放；文字加白色描边兜底。
- **一次性批量改文件的脚本，失败的运行往往已经落了一半**（写文件在断言之前）。重跑前先读回每个目标的现状，只补剩下的步骤。
- **「只验」路径一个字节都不能写真源**：任何从旧数据重生成的路径都会把手改的布局冲掉，且当场不报错。

**已知缺口**：建筑外观件颜色是默认值、坡屋顶 / 外墙材质分区 / 门廊平面图表达不了（要就由 Spot 脚本建）；占位房间没有脚本、灯和家具，门关着就不会在邻室画面里露出黑洞；读数的画面百分比按 3:2 算，桌面端非 3:2 时偏松；材质词目前只影响粗糙度、不进提示词，墙面质感实际由图生图按场所猜。

## 7. 用户已裁定（不要再问）

- 平面图在首个 Spot 建模时画，**不随 Location 建档出草图**。
- 占位房间不挂 `data-spot`，W06 是预期态；哪间被事件用到再由 event-stager 建 Spot。
- 体块只给没人刻画的分区；门默认闭合；坐标保持绝对坐标，不迁成相对房间。
- 外立面：外壳之外补建筑外观件、室外机位的提示词点名建筑、相机加高视点档。
- 室内太空：补常规家具、提示词加软装句，**房间尺寸不动**（scene-setter 的活）。
- 长江大桥是斜拉桥，桥面至少六车道。
- 开放大场景的布局靠分区圈出来，远景归 Spot 脚本建成有名字的登记件。
- 尺寸按场所性质各取：居家 / 私密房间小是对的，营业场所小不合理。
- 人工只在图片评审时参与：无 GUI 环节、无手改 blend、无编辑器回写。

## 8. 术语

| 词 | 意义 |
|---|---|
| 平面图 | `<loc>.svg`，布局真源：楼层、房间、门窗、场地与分区，布局只在这里写一次 |
| 外壳 | 由平面图生成的墙、地板、天花、门扇、分区地面与体块；室内机位看的就是它 |
| 建筑外观件 | 外壳之外由平面图推出、只给室外机位渲染的外墙外皮、屋面板、窗的玻璃与框、门外的平台与雨棚 |
| 占位房间 | 平面图上圈出、这类场所必然会有而叙事没提的房间；不挂 `data-spot`，报 W06 |
| 敞开外壳 | 室外场地的「房间」：只有一块地面，没有墙与天花 |
| 分区 | 室外场地里的功能区域，平的铺地面色、有体块的出方盒 / 圆柱 |
| 机位 | 相机的站位与朝向，归 Spot；在 Spot 脚本里 |
| Scene | 一个机位的时段 / 版本变体：一组灯 + 视觉文字（vibe / deco / time_of_day）；脚本里每个 Scene 一个相机对象 |
| 产物目录 / 工作目录 | `07_场景美术/<loc>/` / `.tmp/scene-bg/<loc>/`（派生物，每次运行重画） |
| 剖面图 | `section_L<层>.png`，每层一张俯视剖面，平光不投影，核外壳、家具落位、门洞与门扇 |

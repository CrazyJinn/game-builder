## 空间细分（Spot）

> 字段全集以本表为准；skill 写入前 Read 本节，不凭记忆写字段。

最小粒度：地点内的子空间。按空间证据创建（或复用既有）：Location 上挂载的事件呈现子空间证据时细分出 zone，并把事件细化出的 sub 以 `anchored_at` 直挂到该 Spot realize 的 Scene（机位）——归组与拍机位一步完成（既有 spot 够用则只归组不新建）；叙事期 Event 只挂 `occurs_at → Location`。

| 字段 | 中文 | 类型 | 必填 | 说明 |
|------|------|------|------|------|
| id | 编号 | string | 是 | snowflake Base62 |
| name | 名称 | string | 是 | **一律 `<Location名>-<区域>`**：如「八楼出租屋-电脑桌区」；整点建模区域段=Location 名（如「服装店-服装店」）。人读展示用——**不锚定目录**（目录锚 spot_id，改名零漂移） |
| kind | 类型 | enum | 是 | `zone`（细分区域）——Spot 只有 zone 一种 kind；存量 default Spot（服装店/灵魂夹缝/林梦家-未细分）保留为历史形态，不迁移不再建 |
| description | 描述 | string | 否 | 一句空间描述（这是什么区域，如「地铁车厢内部」）；视觉与剧情不写 |
| dsl_path | DSL 路径 | string | 否 | `07_场景美术/<location_id>/<spot_id>/<spot_id>.build.py`（hexid 段；该 spot 的空间脚本相对路径，文件名=本节点 id）。**挂靠单元 = Spot（建模单元，通常即物理房间）**：同一物理空间的叙事细分优先吸收为同 Spot 多 Scene（同一脚本里多一个相机），确需拆 zone Spot（≈新物理空间）时才产新文件。**以 `.build.py` 结尾 = 该 spot 已建模**——脚本是这个 Spot 的空间事实真源（近场物件、每个 Scene 的灯与相机；所在地点的布局在上一级的 `<location_id>.svg` 平面图里），其 realizes 的全部 Scene 出图走 Blender 链（渲染参考图 → 脚本拼提示词 → 图生图）；为空走自由文本组装（回退面） |
| status | 流程状态 | int | 否 | 0 / 11；11 = 已建模（dsl_path 已写） |

> Spot 不参与审批流水线（status 只有占位 `0` 与已建模 `11`——待细化缺口由结构表达：有 name/kind 无 realizes 出边即占位骨架）。**Spot 由 event-stager 随拆拍建占位**（事件缺 sub 锚定的机位就建 Spot + Scene 占位并对用户整体拍板，交互式与无人值守同）；scene-designer 不建 Spot、不写 anchored_at，只消化这里建好的占位（补 description、画进平面图、写脚本、登记 dsl_path）。整点需求由短名=Location 名的整点 zone 承载。
> zone Spot 与同名 Scene 不冲突（label 不同且 realizes 边显式连接）。

---

# 模式 A：没建模的 Spot

场景背景出图默认走 Blender 链。源 Spot 的 `dsl_path` 为空时没有脚本可渲染，退回自由文本链：提示词由 `scene-prompt-assembler` 从 Scene 字段与美术风格.md 组装，图由 `infra-image-generator` 文生图，没有参考图。

这条链上的读数、门禁、前置门都用不上。成图什么样全看 Scene 的字段写得好不好，轻审时更要紧。

## 流程

1. 用 Skill 工具调用 `scene-prompt-assembler`，参数 `background '<data_json>'`：

   ```json
   {
     "scene": {
       "id": "<scene_id>",
       "scene_type": "<scene_type>", "name": "<scene_name>",
       "time_of_day": "...", "vibe": "...",
       "deco": "..."
     },
     "location": {"name": "<loc_name>"},
     "node": {"id": "<layer_id>"},
     "output_path": "07_场景美术/<l.id>/<sp.id>/<s.id>/background/prompt.md"
   }
   ```

   scene 字段的值从段 1 查询到的 Scene 节点属性读取。在 data 里声明 `output_path`；scene-prompt-assembler 写入该路径并返回 `PROMPT_PATH`。

2. 用 Skill 工具调用 `infra-image-generator`，参数 `<PROMPT_PATH> <OUTPUT_PATH>`（文生图，无参考图），返回 `IMAGE_PATH`。

3. 回到 [SKILL.md](../SKILL.md) 的段 3：校验产物、写图、读回。

## 成图自查

没有参考图，[SKILL.md](../SKILL.md) 2.4 里「对着 `render.png` 比」的那一条做不了。其余三条照看：夜景仍是夜、图上没有文字、立绘三槽带里没有多出大件。

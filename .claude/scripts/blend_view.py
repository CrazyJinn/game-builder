# -*- coding: utf-8 -*-
"""blend_view.py —— 在 Blender 界面里按某一个 Scene 看 3D：只留这组灯和它的物件变体，相机视图 + 渲染着色。

blend 里各 Scene 共存，灯与变体物件是叠在一起的，直接打开会看到所有灯同时亮、新旧显示器重叠。
经 blend_run.py view 拉起，不用手点：
    uv run python .claude/scripts/blend_run.py view --loc <hexid> --scene <hexid>
"""
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blend_rules import cli_arg  # noqa: E402


def main():
    sid, selftest = cli_arg("--scene"), cli_arg("--selftest")
    scene = bpy.context.scene
    excluded = 0
    for lc in bpy.context.view_layer.layer_collection.children:      # 别的 Scene 的灯组整组排除
        if lc.name.startswith("lights_") and lc.name != "lights_" + sid:
            lc.exclude = True
            excluded += 1
    hidden = 0
    for ob in bpy.data.objects:                                       # 不属于这个 Scene 的物件变体
        if ob.get("scenes") and sid not in list(ob["scenes"]):
            ob.hide_viewport = True
            hidden += 1
    col = bpy.data.collections["lights_" + sid]
    bg = next(n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs["Color"].default_value, bg.inputs["Strength"].default_value = (*col["world_color"], 1.0), col["world_strength"]
    for mat in bpy.data.materials:                                    # 发光体强度 = 物件 glow × 这组灯的 emission_boost
        n = mat.node_tree.nodes.get("boost") if mat.node_tree else None
        if n:
            n.outputs[0].default_value = col["emission_boost"]
    scene.camera = bpy.data.objects["cam_" + sid]
    views = 0
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                sp = area.spaces.active
                sp.shading.type, sp.region_3d.view_perspective = "RENDERED", "CAMERA"
                views += 1
    print(f"VIEW_READY {sid} 排除灯组 {excluded} 隐藏变体 {hidden} 视口 {views}")
    if selftest:                                                      # 自检：落状态后退出，不留在界面上
        import json

        with open(selftest, "w", encoding="utf-8") as f:
            json.dump({"sid": sid, "excluded": excluded, "hidden": hidden, "views": views}, f)
        bpy.ops.wm.quit_blender()


main()

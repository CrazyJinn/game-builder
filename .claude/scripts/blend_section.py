# -*- coding: utf-8 -*-
"""blend_section.py —— 俯视剖面图：每层一张，对着平面图核外壳、家具落位、门洞与门扇。

在 Blender 内运行（经 blend_run.py 拉起）：
    blender -b <loc>.blend --python blend_section.py -- --loc <hexid> [--root <数据根>] [--work <工作目录>]
产物 <工作目录>/section_L<层>.png，不入库。

- 平光、不投影、不描窝洞，只描物件轮廓：这是核几何的图，光照和阴影只会盖住房间轮廓和家具落位。
- 室内层把切面高度（SECTION_CUT）以上的东西藏掉（天花、吊灯、上一层），看到的是墙线、门洞、门扇、家具顶面；
  室外层不切。
- 图的方向同平面图：向右是 +x，图纸 y 向下（离入口近的一边在上）。
"""
import json
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from blend_rules import SECTION_CUT, cli_arg, default_root, work_dir  # noqa: E402


def flip_v(path):
    """把一张 PNG 上下翻过来另存回原路径：Blender 俯视是 y 朝上，翻过来才和平面图同向（读写方式同 blend_render.contact_sheet）。"""
    img = bpy.data.images.load(str(path))
    w, h = img.size
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    out = bpy.data.images.new("section_flip", w, h, alpha=False)
    out.pixels.foreach_set(px.reshape(h, w, 4)[::-1].ravel())
    out.filepath_raw, out.file_format = str(path), "PNG"
    out.save()
    bpy.data.images.remove(out)
    bpy.data.images.remove(img)


def main():
    loc = cli_arg("--loc")
    if not loc:
        raise SystemExit("需要 --loc <hexid>")
    root = Path(cli_arg("--root") or default_root()).resolve()
    work = Path(cli_arg("--work") or work_dir(loc, root)).resolve()
    work.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    rooms = list(json.loads(scene["plan"])["rooms"].values())
    facades = [o for o in bpy.data.objects if o.type == "MESH" and o.get("facade")]
    for ob in facades:                                            # 建筑外观件贴在墙外、盖在顶上，不画：从名单里拿掉之外还要藏起来
        ob.hide_render = True                                     # （下面的循环只给名单里的物件设 hide_render，不藏就会盖住整栋楼）
    mesh = [o for o in bpy.data.objects if o.type == "MESH" and not o.get("facade")]
    boxes = {}
    for ob in mesh:                                              # 世界系包围盒：(x0, x1, y0, y1, z0, z1)
        pts = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
        boxes[ob.name] = (min(p.x for p in pts), max(p.x for p in pts), min(p.y for p in pts), max(p.y for p in pts),
                          min(p.z for p in pts), max(p.z for p in pts))

    scene.render.engine = "BLENDER_WORKBENCH"
    sh = scene.display.shading
    sh.light, sh.color_type, sh.background_type, sh.background_color = "FLAT", "OBJECT", "VIEWPORT", (1, 1, 1)
    sh.show_cavity, sh.show_shadows, sh.show_object_outline = False, False, True
    scene.render.resolution_percentage, scene.render.film_transparent = 100, False
    scene.render.image_settings.media_type, scene.render.image_settings.file_format = "IMAGE", "PNG"
    cam = bpy.data.objects.new("section_cam", bpy.data.cameras.new("section_cam"))
    scene.collection.objects.link(cam)
    cam.data.type, cam.data.clip_start, cam.data.clip_end = "ORTHO", 0.1, 1000.0
    scene.camera = cam
    levels = sorted({r["level"] for r in rooms})
    for i, lv in enumerate(levels):
        rs = [r for r in rooms if r["level"] == lv]
        base = min(r["base"] for r in rs)
        cut = base + SECTION_CUT if any(not r.get("open") for r in rs) else None
        for ob in mesh:                                          # 切面以上的、以及下面各层的，都不画
            b = boxes[ob.name]
            ob.hide_render = (cut is not None and b[4] >= cut) or (i > 0 and b[5] <= base - 0.05)
        xs = [x for r in rs for x, _ in r["poly"]]                # 场景属性 plan 里的 poly 已经是世界坐标 (x, y)
        ys = [y for r in rs for _, y in r["poly"]]
        x0, x1, y0, y1 = min(xs) - 1, max(xs) + 1, min(ys) - 1, max(ys) + 1
        w_m, h_m = x1 - x0, y1 - y0                              # 画幅跟着场地的长宽比走，整块都装得下
        if w_m >= h_m:
            scene.render.resolution_x = 1536
            scene.render.resolution_y = max(640, min(1536, round(1536 * h_m / w_m / 2) * 2))
            cam.data.ortho_scale = w_m * 1.04
        else:
            scene.render.resolution_x = max(640, min(1536, round(1536 * w_m / h_m / 2) * 2))
            scene.render.resolution_y = 1536
            cam.data.ortho_scale = h_m * 1.04
        cam.location, cam.rotation_euler = ((x0 + x1) / 2, (y0 + y1) / 2, base + 300.0), (0.0, 0.0, 0.0)
        out = work / f"section_L{lv}.png"
        scene.render.filepath = str(out)
        bpy.ops.render.render(write_still=True)
        flip_v(out)
        print(f"SECTION_OK {out} 切面高度 {'无' if cut is None else f'{cut - base:g} m'}")


main()

# -*- coding: utf-8 -*-
"""blend_render.py —— EEVEE 中性渲染：每个 Scene 一张 render.png（i2i 用），另出一张总览 preview.png（自检与主审看）。

在 Blender 内运行（经 blend_run.py 拉起）：
    blender -b <loc>.blend --python blend_render.py -- --loc <hexid> --scene <hexid> [--scene …] [--root <数据根>] [--work <工作目录>]
按相机切换：只留该 Scene 的 lights_<hexid> 与它声明的物件变体，world 取这组灯的环境光
（Blender 的 world 是场景级，室内外同在一个 blend 里必须这样做）。
建筑外观件（物件属性 facade）只给相机在室外场地上的机位渲染。
产物 <数据根>/<loc>/<spot>/<scene>/background/render.png，外加总览 <工作目录>/preview.png（这次渲染的机位各叠上界面区，拼在一起）。
参考图不入库；界面区不单独落盘，dashboard 页面上叠（blend_rules.slot_svg）。
"""
import json
import sys
import time
from pathlib import Path

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blend_rules import RENDER_DARK, RENDER_OVER, cli_arg, cli_scenes, default_root, hex_lin, slot_shapes, work_dir  # noqa: E402

_ROOMS = None                                                      # 场景属性 plan 里的房间（cam 的 room 是不是室外场地）


def _lin(h):
    return np.array(hex_lin(h)[:3], dtype=np.float32)


def overlay(a, w, h):
    """在渲染图的像素数组上叠立绘三槽与对话框（形状表在 blend_rules.slot_shapes）。数组的低行是画幅底部。"""
    colors = {"39d0ff": _lin("39d0ff"), "ff4fd8": _lin("ff4fd8")}
    for x0, y0, x1, y1, color, alpha in slot_shapes(w, h):
        sl = a[h - y1:h - y0, x0:x1, :3]
        sl[:] = sl * (1 - alpha) + colors[color] * alpha
    return a


def stats(path: Path):
    """渲染图的曝光概况：亮度均值（按图上存的 8 位值算，不做伽马展开）、纯白（削顶）与死黑占比。返回 (一行文字, 亮度均值, 过曝占比 %)。"""
    img = bpy.data.images.load(str(path))
    px = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    rgb = px.reshape(-1, 4)[:, :3]
    lum = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    mean, over = float(lum.mean()), float((rgb.max(axis=1) > 0.99).mean() * 100)
    return f"亮度均值 {mean:.3f} 过曝 {over:.1f}% 死黑 {(lum < 0.005).mean() * 100:.1f}%", mean, over


def render(scene, sid, out_loc: Path):
    """渲染一个机位的参考图，返回它的路径；相机不在返回 None。out_loc = <数据根>/<loc>。"""
    cam = bpy.data.objects.get("cam_" + sid)
    if cam is None:
        print(f"RENDER_ERROR {sid} 找不到相机 cam_{sid}")
        return None
    global _ROOMS
    if _ROOMS is None:                                            # 建筑外观件只给室外机位看：室内机位的参考图不变
        _ROOMS = json.loads(scene["plan"])["rooms"] if scene.get("plan") else {}
    outdoor = bool(_ROOMS.get(cam.get("room") or "", {}).get("open"))
    for ob in bpy.data.objects:
        if ob.get("facade"):
            ob.hide_render = not outdoor
        elif ob.get("scenes"):
            ob.hide_render = sid not in list(ob["scenes"])
    for col in bpy.data.collections:
        if col.name.startswith("lights_"):
            col.hide_render = col.name != "lights_" + sid
    lc = bpy.data.collections["lights_" + sid]
    bg = next(n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs["Color"].default_value, bg.inputs["Strength"].default_value = (*lc["world_color"], 1.0), lc["world_strength"]
    for mat in bpy.data.materials:                      # 发光体强度 = 物件 glow × 这组灯的 emission_boost
        n = mat.node_tree.nodes.get("boost") if mat.node_tree else None
        if n:
            n.outputs[0].default_value = lc["emission_boost"]
    scene.camera = cam
    ims = scene.render.image_settings
    ims.media_type, ims.file_format, ims.color_mode, ims.color_depth = "IMAGE", "PNG", "RGB", "8"
    out = out_loc / cam["spot_id"] / sid / "background"          # <loc>/<spot>/<scene>/background
    out.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(out / "render.png")
    t = time.time()
    bpy.ops.render.render(write_still=True)
    text, mean, over = stats(out / "render.png")
    print(f"RENDER_OK {sid} {out / 'render.png'} {time.time() - t:.1f}s {text}")
    if mean < RENDER_DARK:                           # 参考图是给图生图当底图的：太黑就没有结构可依
        print(f"RENDER_WARN {sid} 参考图过暗（亮度均值 {mean:.3f} < {RENDER_DARK:g}）：加灯或提环境光")
    elif over > RENDER_OVER:
        print(f"RENDER_WARN {sid} 参考图过曝（{over:.1f}% 的像素纯白，门槛 {RENDER_OVER:g}%）：压灯或降环境光")
    return out / "render.png"


def contact_sheet(paths, dst: Path, cols=3):
    """这次渲染的参考图各叠上界面区，拼成一张总览图（半分辨率），一眼看全。"""
    tiles = []
    for p in paths:
        img = bpy.data.images.load(str(p))
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        bpy.data.images.remove(img)
        tiles.append(overlay(px.reshape(h, w, 4), w, h)[::2, ::2])       # 数组低行是画幅底部，直接按行拼
    if not tiles:
        return
    th, tw = tiles[0].shape[:2]
    rows = []
    for i in range(0, len(tiles), cols):
        row = tiles[i:i + cols]
        rows.append(np.concatenate(row + [np.zeros((th, tw, 4), dtype=np.float32)] * (cols - len(row)), axis=1))
    sheet = np.concatenate(rows, axis=0)
    out = bpy.data.images.new("contact_sheet", sheet.shape[1], sheet.shape[0], alpha=False)
    out.pixels.foreach_set(sheet.ravel())
    out.filepath_raw, out.file_format = str(dst), "PNG"
    out.save()
    bpy.data.images.remove(out)
    print(f"RENDER_SHEET {dst}")


def main():
    sids = cli_scenes()
    if not sids:
        print("RENDER_ERROR 需要 --scene <hexid>")
        sys.exit(1)
    scene = bpy.context.scene
    loc = cli_arg("--loc")
    root = Path(cli_arg("--root") or default_root()).resolve()
    work = Path(cli_arg("--work") or work_dir(loc, root)).resolve()
    paths = [p for p in (render(scene, s, root / loc) for s in sids) if p]
    work.mkdir(parents=True, exist_ok=True)
    contact_sheet(paths, work / "preview.png")
    print(f"RENDER_DONE {len(sids)} {'ok' if len(paths) == len(sids) else 'has_error'}")


main()

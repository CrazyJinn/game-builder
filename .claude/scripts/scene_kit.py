# -*- coding: utf-8 -*-
"""scene_kit —— 登记层：平面图出外壳；agent 写原生 bpy 建几何，经这里登记进提示词与读数。

在 Blender 内运行：blend_build.py 调 build_shell / finish；Spot 脚本用 spot / camera / lights / register。

坐标（米）
  - Blender 世界坐标就是平面图坐标：x 向右、y 是图纸的 y（向下）、z 是高度；某层的地面高度 = 下面各层 data-height 之和。
  - kit 接口里的 pos / look_at / 灯位写成 (x, 离地高度, 图纸 y)，离地高度从本层地面起算。
    自己用 bpy 建的物件直接用世界坐标；Spot.z(h) 给出“离地 h 米”的世界 z。
  - 物件自己的坐标（box / cylinder / sphere 的输出、mesh 的输入）：x 右、y 同图纸 y、z 高；rot 是绕竖直轴的角度，
    0 时物件面朝图纸上方（离入口近的一边）。

外壳
  - 房间的多边形是室内净范围，墙贴在外面（厚 WALL_T）；两间之间留 2 × 墙厚。
  - 楼梯间上层留洞、下层不封顶，楼梯本身由 Spot 脚本建；门默认闭合放一扇门扇，平面图上写了 data-open 的才是通道。
  - 零件算法在 svg_plan.shell_parts（纯 Python，有单测），这里只把它们变成盒子。
  - 建筑外观件（svg_plan.facade_parts：外墙外皮、屋面板、窗的玻璃框台、门外的平台雨棚）带物件属性 facade，
    只在室外机位渲染：室内机位的参考图不变。

命名与属性（blend_check / blend_render 两边共用）
  - 集合 shell / spot_<spot> / lights_<scene>；相机 cam_<scene>；物件 <spot>_<id>。
  - 物件、相机、灯组上的自定义属性是 check 与 render 读的全部信息。

单测（假 bpy，只验结构，不代替 Blender 实跑）：uv run python -m pytest .claude/scripts/test_scene_kit.py -q
"""
import json
import math
import os
import re
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import svg_plan  # noqa: E402
from blend_rules import (CLIP_FAR, CLIP_FAR_OPEN, CLIP_NEAR, CLIP_NEAR_OPEN, AMB_K, LIGHT_K, MATERIALS, RES, TODS,  # noqa: E402
                         VIEWPOINTS, family, hex_lin)

__all__ = ["build_shell", "finish", "spot", "camera", "lights", "register", "box", "cylinder", "sphere"]

_PLAN, _OPENINGS = None, []


# ── 建物件与材质的底层 ──
def _rot_euler(rot):
    """物件自己的 rot（绕竖直轴的角度，或三轴 (rx, ry, rz)，先 x 后 y 再 z）→ Blender 的欧拉角。"""
    if isinstance(rot, (tuple, list)):
        rx, ry, rz = (math.radians(v) for v in rot)
        return (rx, -rz, ry)
    return (0.0, 0.0, math.radians(rot))


def _col(name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(col)
    return col


def _material(fam):
    """一个词族一份材质；Base Color 接 Object Info → Color，发光体色与强度也取物件色。"""
    name = "mat_" + fam
    mat = bpy.data.materials.get(name)
    if mat:
        return mat
    mat = bpy.data.materials.new(name)
    nt = mat.node_tree
    info = nt.nodes.new("ShaderNodeObjectInfo")
    out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    if fam == "发光":
        em = nt.nodes.new("ShaderNodeEmission")
        boost = nt.nodes.new("ShaderNodeValue")
        boost.name, boost.label, boost.outputs[0].default_value = "boost", "boost", 1.0
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        nt.links.new(info.outputs["Color"], em.inputs["Color"])
        nt.links.new(info.outputs["Alpha"], mul.inputs[0])
        nt.links.new(boost.outputs[0], mul.inputs[1])
        nt.links.new(mul.outputs[0], em.inputs["Strength"])
        nt.links.new(em.outputs[0], out.inputs["Surface"])
    else:
        bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        metal, rough, extra = MATERIALS[fam]
        bsdf.inputs["Metallic"].default_value = metal
        bsdf.inputs["Roughness"].default_value = rough
        for k, v in extra.items():
            if k in bsdf.inputs:
                bsdf.inputs[k].default_value = v
        nt.links.new(info.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def _box_data(sx, sy, sz):
    """物件自己的全尺寸 (x 宽, y 高, z 深) → (verts, faces)，法线朝外，中心在原点。"""
    hx, hy, hz = sx / 2, sy / 2, sz / 2
    v = [(x, y, z) for z in (-hz, hz) for y in (-hy, hy) for x in (-hx, hx)]
    f = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    return [(x, z_, y) for x, y, z_ in v], f      # Blender：x、y=进深、z=高


def _cyl_data(dia, h, seg=32):
    r = dia / 2
    v = [(r * math.cos(2 * math.pi * i / seg), r * math.sin(2 * math.pi * i / seg), z)
         for z in (0.0, h) for i in range(seg)]
    f = [tuple(reversed(range(seg))), tuple(range(seg, 2 * seg))]
    f += [(i, (i + 1) % seg, seg + (i + 1) % seg, seg + i) for i in range(seg)]
    return v, f


def _sphere_data(dia, seg=24, rings=12):
    """球心在原点：两个极点加中间各圈，面法线朝外。"""
    r = dia / 2
    v = [(0.0, 0.0, r)]
    v += [(r * math.sin(math.pi * j / rings) * math.cos(2 * math.pi * i / seg),
           r * math.sin(math.pi * j / rings) * math.sin(2 * math.pi * i / seg),
           r * math.cos(math.pi * j / rings)) for j in range(1, rings) for i in range(seg)]
    v.append((0.0, 0.0, -r))
    top, bottom = 0, len(v) - 1

    def ring(j, i):
        return 1 + (j - 1) * seg + i % seg

    f = [(top, ring(1, i), ring(1, i + 1)) for i in range(seg)]
    f += [(ring(j, i), ring(j + 1, i), ring(j + 1, i + 1), ring(j, i + 1)) for j in range(1, rings - 1) for i in range(seg)]
    f += [(bottom, ring(rings - 1, i + 1), ring(rings - 1, i)) for i in range(seg)]
    return v, f


def _obj(col, name, verts, faces, loc, color, material, kind, rot=0.0, scenes=None, glow=1.0, smooth=False):
    fam = family(material) or "默认"
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    if smooth:
        for p in me.polygons:
            p.use_smooth = len(p.vertices) == 4
    me.materials.append(_material(fam))
    ob = bpy.data.objects.new(name, me)
    col.objects.link(ob)
    ob.location = loc
    ob.rotation_euler = _rot_euler(rot)
    ob.color = hex_lin(color, glow)
    ob["kind"] = kind
    ob["material"] = material or ""
    ob["mat_family"] = fam
    if scenes:
        ob["scenes"] = sorted(set(scenes))
    return ob


def scene_setup():
    """中性渲染设置（渲染图是底图不是成品）。"""
    s = bpy.context.scene
    s.render.engine = "BLENDER_EEVEE"
    s.render.resolution_x, s.render.resolution_y = RES
    s.render.resolution_percentage = 100
    s.render.use_motion_blur = False
    s.render.film_transparent = False
    s.view_settings.view_transform, s.view_settings.look = "Standard", "None"
    s.view_settings.exposure, s.view_settings.gamma = 0.0, 1.0
    for k, v in (("taa_render_samples", 64), ("use_raytracing", False), ("use_fast_gi", False),
                 ("shadow_ray_count", 4), ("shadow_step_count", 8)):
        if hasattr(s.eevee, k):
            setattr(s.eevee, k, v)
    if s.world is None:
        s.world = bpy.data.worlds.new("World")


def build_shell(src):
    """解析平面图（hexid 或 svg 路径）并生成外壳；plan 的报警原样打出来（BUILD_PLAN WARN），不拦。"""
    global _PLAN, _OPENINGS
    scene_setup()
    plan = svg_plan.load(src)
    parts, _OPENINGS = svg_plan.shell_parts(plan)
    col = _col("shell")
    for p in parts:
        if p.get("shape") == "cylinder":                          # 圆分区：圆柱体块 / 圆形地面色
            v, f = _cyl_data(2 * p["r"], p["z1"] - p["z0"])
            at = Vector((p["cx"], p["cy"], p["z0"]))             # _cyl_data 的原点在底面：放在零件的底面上，不是中心
        else:
            v, f = _box_data(p["x1"] - p["x0"], p["z1"] - p["z0"], p["y1"] - p["y0"])
            at = Vector(((p["x0"] + p["x1"]) / 2, (p["y0"] + p["y1"]) / 2, (p["z0"] + p["z1"]) / 2))
        ob = _obj(col, p["name"], v, f, at, p["color"], p["mat"], "shell")
        ob["level"], ob["room"] = p["level"], p["room"]
    facades = {}
    for p in svg_plan.facade_parts(plan, _OPENINGS):             # 建筑外观件：同名的长方体并成一件
        facades.setdefault(p["name"], []).append(p)
    for name, ps in facades.items():
        _facade(col, name, ps)
    _PLAN = plan
    for w in plan.warnings:
        print(f"BUILD_PLAN WARN {w}")
    print(f"BUILD_PLAN {plan.loc} 楼层 {len(plan.floors)} 房间 {len(plan.rooms)} 分区 {len(plan.zones)} 门窗 {len(plan.openings)} "
          f"零件 {len(parts)} 报警 {len(plan.warnings)} 外观件 {len(facades)}")
    return plan


def _facade(col, name, ps):
    """几个世界系长方体并成一件外观件（窗框与竖梃是一件）：物件带 facade 小类与给色块对照用的名字，带上画投影框要的包围盒。
    外观件只在室外机位渲染（blend_render / blend_check 按它切换），室内机位的参考图不变。"""
    boxes = [(p["x0"], p["x1"], p["y0"], p["y1"], p["z0"], p["z1"]) for p in ps]
    at = Vector((sum(b[0] + b[1] for b in boxes) / (2 * len(boxes)), sum(b[2] + b[3] for b in boxes) / (2 * len(boxes)),
                 sum(b[4] + b[5] for b in boxes) / (2 * len(boxes))))
    v, f = [], []
    for x0, x1, y0, y1, z0, z1 in boxes:
        bv, bf = _box_data(x1 - x0, z1 - z0, y1 - y0)
        n, ox, oy, oz = len(v), (x0 + x1) / 2 - at.x, (y0 + y1) / 2 - at.y, (z0 + z1) / 2 - at.z
        v += [(x + ox, y + oy, z + oz) for x, y, z in bv]
        f += [tuple(n + i for i in face) for face in bf]
    p = ps[0]
    ob = _obj(col, name, v, f, at, p["color"], p["mat"], "shell")
    ob["level"], ob["room"], ob["facade"], ob["pname"] = p["level"], p["room"], p["facade"], p["pname"]
    _fit(ob, [tuple(q) for q in ob.bound_box])
    return ob


def finish():
    """把房间、开口、Spot 归属写进场景属性 plan，给 check 读；所有 build 脚本跑完后调一次。"""
    if _PLAN is None:
        raise RuntimeError("finish 之前要先 build_shell")
    rooms = {r.key: dict(key=r.key, name=r.name, level=r.level, base=_PLAN.floor(r.level).base, height=r.height,
                         open=(r.kind == "open"), kind=r.kind, spot=r.spot, size=[r.bbox[1] - r.bbox[0], r.bbox[3] - r.bbox[2]],
                         poly=[[x, -z] for x, z in r.poly], entry=None, rot_z=0)
             for r in _PLAN.rooms}
    bpy.context.scene["plan"] = json.dumps(dict(rooms=rooms, openings=_OPENINGS,
                                               spot_rooms={r.spot: r.key for r in _PLAN.rooms if r.spot},
                                               zones=[dict(key=z.key, name=z.name, type=z.type, h=z.h, spot=z.spot, shape=z.shape,
                                                           poly=[[x, -zz] for x, zz in z.poly]) for z in _PLAN.zones]),
                                    ensure_ascii=False)


class Spot:
    """一个 Spot：所在房间与楼层由平面图的 data-spot 决定（room 给了就按房间 key 找）。"""

    def __init__(self, hexid, room=None):
        if _PLAN is None:
            raise RuntimeError("spot 之前要先 build_shell")
        hit = [r for r in _PLAN.rooms if (r.key == room if room else r.spot == hexid)]
        if not hit:
            raise ValueError(f"Spot {hexid} 不在平面图里：给它的房间写 data-spot" if not room else f"平面图里没有房间 {room}")
        self.hexid, self.room = hexid, hit[0]
        self.base = _PLAN.floor(self.room.level).base
        self.col = _col("spot_" + hexid)

    def z(self, h):
        """离地 h 米的世界 z。"""
        return self.base + h

    def w(self, p):
        """(x, 离地高度, 图纸 y) → Blender 世界坐标。"""
        return Vector((p[0], p[2], self.base + p[1]))

    def local(self, p):
        """(x, 离地高度, 图纸 y) → 脚本系 (x, y, z)，z 朝入口 = −图纸 y；check 读这个。"""
        return [float(p[0]), float(p[1]), float(-p[2])]

    def _put(self, ob, oid, name, pts, scenes):
        _fit(ob, pts)
        ob["pid"], ob["pname"], ob["spot_id"] = oid, name, self.hexid
        if scenes:
            ob["scenes"] = sorted(set(scenes))
        return ob

    def mesh(self, oid, name, verts, faces, pos=(0, 0, 0), rot=0.0, color="#808080", material=None, scenes=None, glow=1.0,
             kind="prop", smooth=False):
        """自建网格：verts / faces 用 box / cylinder / sphere 的口径；原点落在 pos。kind="far" 是剪影卡。"""
        if kind not in ("prop", "far"):
            raise ValueError(f"mesh {oid}：kind 只能是 prop 或 far")
        ob = _obj(self.col, f"{self.hexid}_{oid}", verts, faces, self.w(pos), color, material, kind, rot, scenes, glow,
                  smooth=smooth)
        return self._put(ob, oid, name, verts, scenes)

    def bevel(self, oid, width=0.02, segments=2):
        """给已建的物件加倒角修改器。"""
        m = bpy.data.objects[f"{self.hexid}_{oid}"].modifiers.new("bevel", "BEVEL")
        m.width, m.segments, m.limit_method = width, segments, "ANGLE"


def spot(hexid, room=None):
    return Spot(hexid, room)


def _fit(ob, pts):
    """物件自己的包围盒 → check 读的 dims（x, 高, 深）、z0（盒底）、lcenter（盒中心的水平偏移）。"""
    xs, ys, zs = zip(*[(float(p[0]), float(p[1]), float(p[2])) for p in pts])
    ob["dims"] = [max(xs) - min(xs), max(zs) - min(zs), max(ys) - min(ys)]
    ob["z0"] = min(zs)
    ob["lcenter"] = [(max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, 0.0]
    ob["srot"] = math.degrees(ob.rotation_euler[2])


def register(ob, name, oid=None, spot_id=None, material=None, color=None, scenes=None, glow=1.0, kind="prop"):
    """登记一个自己建好的网格：改名、归到 Spot 集合、写属性。一个 Scene 的可见变体、颜色、材质都在这里给。

    bpy 的基础体（bpy.ops.mesh.primitive_*_add）落在场景当前的集合里，不在 Spot 的集合里，所以要给 spot_id。
    给了 material 或 color 就套词族材质（Base Color 接物件色）；都不给就保留物件自己的材质。
    一件家具由几个网格拼成时，每个网格都登记，name 相同。
    """
    sid = spot_id or next((c.name[5:] for c in ob.users_collection if c.name.startswith("spot_")), None)
    if not sid:
        raise ValueError(f"{ob.name}：不在 spot_<hexid> 集合里，register 时给 spot_id")
    if kind not in ("prop", "far"):
        raise ValueError(f"register {ob.name}：kind 只能是 prop 或 far")
    col = _col("spot_" + sid)
    for c in list(ob.users_collection):
        if c is not col:
            c.objects.unlink(ob)
    if col.objects.get(ob.name) is None:         # Blender 的集合只认按名字查：`ob in col.objects` 抛 TypeError，假 bpy 里看不出来
        col.objects.link(ob)
    oid = oid or ob.name
    ob.name = f"{sid}_{oid}"
    fam = family(material) or "默认"
    if (material or color) and hasattr(ob.data, "materials"):
        ob.data.materials.clear()
        ob.data.materials.append(_material(fam))
    if color:
        ob.color = hex_lin(color, glow)
    _fit(ob, [tuple(p) for p in ob.bound_box])
    ob["kind"], ob["pid"], ob["pname"], ob["spot_id"] = kind, oid, name, sid
    ob["material"], ob["mat_family"] = material or "", fam
    if scenes:
        ob["scenes"] = sorted(set(scenes))
    return ob


def camera(spot_id, scene_hexid, name, pos, look_at, fov=60, viewpoint="standing", note=""):
    """一个 Scene 一个相机。pos / look_at = (x, 离地高度, 图纸 y)；fov 是竖直视场。
    viewpoint 的档位在 blend_rules.VIEWPOINTS；high（高视点）只给室外场地上的机位用，站得高才越得过院墙、看到院子。
    相机在室外场地上时远裁剪面放到 CLIP_FAR_OPEN：开放大场景的对岸、远山摆在真实距离上也画得出来。"""
    S = spot(spot_id)
    if viewpoint not in VIEWPOINTS:
        raise ValueError(f"camera {scene_hexid}：viewpoint 须为 {tuple(VIEWPOINTS)} 之一")
    cam = bpy.data.cameras.new("cam_" + scene_hexid)
    cam.sensor_fit, cam.angle_y = "VERTICAL", math.radians(fov)
    outdoors = S.room.kind == "open"                        # 室外场地上的机位要看得见一公里外的对岸与远山
    cam.clip_start, cam.clip_end = (CLIP_NEAR_OPEN, CLIP_FAR_OPEN) if outdoors else (CLIP_NEAR, CLIP_FAR)
    cam.dof.use_dof = False
    ob = bpy.data.objects.new("cam_" + scene_hexid, cam)
    S.col.objects.link(ob)
    p, q = S.w(pos), S.w(look_at)
    ob.location = p
    ob.rotation_euler = (q - p).to_track_quat("-Z", "Y").to_euler()
    ob["kind"], ob["scene_id"], ob["scene_name"], ob["spot_id"] = "cam", scene_hexid, name, spot_id
    ob["viewpoint"], ob["eye_height"], ob["zone"], ob["note"] = viewpoint, float(pos[1]), "free", note
    ob["fov"], ob["lpos"], ob["look_at"] = float(fov), S.local(pos), S.local(look_at)
    ob["room"], ob["level"] = S.room.key, S.room.level
    return ob


def lights(spot_id, scene_hexid, tod="夜晚", points=(), ambient=("#3a4450", 0.3), emission_boost=1.0):
    """每个 Scene 一个 lights_<hexid> 集合；points 每项 (pos, 颜色, intensity)，pos = (x, 离地高度, 图纸 y)。"""
    if tod not in TODS:
        raise ValueError(f"lights {scene_hexid}：tod 须为 {TODS} 之一，与图 Scene.time_of_day 一致")
    S = spot(spot_id)
    col = _col("lights_" + scene_hexid)
    col["tod"], col["scene_id"] = tod, scene_hexid
    col["world_color"] = hex_lin(ambient[0])[:3]
    col["world_strength"] = ambient[1] * AMB_K
    col["emission_boost"] = float(emission_boost)
    for i, item in enumerate(points):
        pos, color, inten = item[:3]
        li = bpy.data.lights.new(f"light_{scene_hexid}_{i}", "POINT")
        li.energy, li.color, li.shadow_soft_size = inten * LIGHT_K, hex_lin(color)[:3], 0.08
        ob = bpy.data.objects.new(li.name, li)
        col.objects.link(ob)
        ob.location = S.w(pos)
        ob["kind"] = "light"


# ── 物件自己的坐标里的基础形状：给 mesh 用 ──
def box(w, h, d):
    """(x 宽, 高, y 深)，中心在原点。"""
    return _box_data(w, h, d)


def cylinder(dia, h, seg=32):
    """底面在原点，沿 z 向上。"""
    return _cyl_data(dia, h, seg)


def sphere(dia, seg=24, rings=12):
    """球心在原点。"""
    return _sphere_data(dia, seg, rings)

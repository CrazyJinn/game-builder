# -*- coding: utf-8 -*-
"""blend_check.py —— 读数与报警：无头载入 blend，全部相机一次跑完；每相机一段读数 + 报警。

在 Blender 内运行（经 blend_run.py 拉起）：
    blender -b <loc>.blend --python blend_check.py -- --loc <hexid> [--root <数据根>] [--work <工作目录>]
读工作目录里的 <loc>.scenes.json（图上 Scene 的 time_of_day 等）与场景属性 plan（房间与开口），写 <工作目录>/check.json。

合法性由 agent 看渲染图判断（上限 3 轮自修），这里只报不拦：
    FAIL  只有执行类的错：相机跑不出来、Scene 没有相机、产物尺寸不对。
    WARN  相机姿态、立绘安全区、近处大件、物件出房 / 悬空 / 穿到上层、灯与材质……是给 agent 和主审的线索，不挡出图。
          悬空按「件」判：同名的部件挨着才算一件，各算各的；底面落在别的物件里（叠放、嵌在货架层板里）算被托着。
    CHECK_LOC 行  全量物件的出房 / 悬空 / 穿到上层 / 挡着门洞：不看相机，相机背后、隔壁房间的错位也查得到。
    CHECK_ 坐具桌台 行  画内的坐具与桌台：名字、材质词、件数——给 scene-designer 扫一眼家具合不合这个场所；只点名，合不合由看的人判。
    CHECK_ 远景 行  室外机位画内的剪影卡：它们不进色块对照，点名提醒——要人认出来的远景建成有名字的物件。
读数看多远：室内机位只看 60 m 内（blend_rules.FAR）；室外场地上的机位看到 FAR_OPEN，一公里外的对岸、远山也进读数、进色块对照。
stdout 里 CHECK_ 开头的行给 agent 读。全部相机一次跑完，因为相机共享几何：挪一件家具影响所有机位。
数值都在 blend_rules。
"""
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blend_rules import (  # noqa: E402
    COVER_EMPTY, DIALOG_TOP, DOOR_BLOCK_N, DOOR_BLOCK_U, DOOR_BLOCK_Z, FAR, FAR_OPEN, FOV_RANGE, GRID, HORIZON, LOW_HEIGHT, MIN_AREA,
    NEAR_BIG,
    NEAR_BIG_ROOM, PITCH_MAX, PIECE_GAP, PORTRAIT_DEPTH, PORTRAIT_X, RES, ROOM_TOL, SLOT_DEPTH_MAX, SLOT_XY, SUPPORT_GAP,
    YAW_MAX, ZONES, Cam, cli_arg, dialogue_hits, default_root, framing, horizon_pct, is_seating, point_in_poly, seating_line,
    seating_summary, visible, work_dir,
)
from svg_plan import boundary_dist  # noqa: E402


def in_room(x, y, poly):
    """点在房间里：贴着墙也算（容差 ROOM_TOL）。"""
    return point_in_poly((x, y), poly) or boundary_dist((x, y), poly) <= ROOM_TOL


def supported(scene, dg, boxes, ob, bottom, z_lo):
    """离地的物件底下有没有别的东西托着。先看它的底面中心往下一点是不是落在别的物件身体里——叠放、嵌在货架层板里、
    坐在地毯上再压着东西都算；不在，再从底面下方一小段往上打一条射线，打到别的东西的顶面就是有人托。
    射线停在底面下方 5 mm，打不到物件自己，所以不用把它藏起来——藏起来再刷新场景会弄乱后面物件的位置矩阵。返回托着的东西的名字，没有就 None。"""
    cxb, cyb = sum(p.x for p in bottom) / 4, sum(p.y for p in bottom) / 4
    probe = (cxb, cyb, z_lo - 0.005)
    for o, b in boxes.items():
        if o is not ob and b[0] <= probe[0] <= b[1] and b[2] <= probe[1] <= b[3] and b[4] <= probe[2] <= b[5]:
            return o.get("pname") or o.name
    hit = scene.ray_cast(dg, Vector((cxb, cyb, z_lo - SUPPORT_GAP - 0.01)), Vector((0, 0, 1)), distance=SUPPORT_GAP + 0.005)
    return (hit[4].get("pname") or hit[4].name) if hit[0] else None


def piece_group(boxes, names):
    """物件 → 它所属的「件」。「整件家具有一个部件落地就不算悬空」按件并：同名的部件在水平面上挨着
    （包围盒间距不超过 PIECE_GAP）才是同一件，两把一样的椅子各算各的。boxes：物件名 → 世界包围盒；names：物件名 → 物件名（pname）。
    返回 (物件名 → 件的键, 件的键 → 物件名)。"""
    by_name = {}
    for n, b in boxes.items():
        by_name.setdefault(names[n], {})[n] = b
    key_of, label = {}, {}

    def near(a, b):
        return not (b[1] < a[0] - PIECE_GAP or a[1] < b[0] - PIECE_GAP or b[3] < a[2] - PIECE_GAP or a[3] < b[2] - PIECE_GAP)

    for name, group in by_name.items():
        parent = {n: n for n in group}

        def find(n):
            while parent[n] != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        members = sorted(group)
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if near(group[a], group[b]):
                    parent[find(a)] = find(b)
        roots = {}
        for n in members:
            roots.setdefault(find(n), []).append(n)
        ordered = sorted(roots.values(), key=lambda ms: ms[0])
        for ms in ordered:
            for n in ms:
                key_of[n] = (name, ordered[0][0]) if len(ordered) == 1 else (name, ms[0])
                label[key_of[n]] = name
    return key_of, label


def floating_names(rests, label, only=None):
    """悬空的件写进报警，同名并成一项：全悬空写「顶灯×16」，有的悬空有的不悬空写「落地窗帘（1/2）」。
    only 给了就只算这些件（画内的）。"""
    total, bad = {}, {}
    for k, ok in rests.items():
        if only is not None and k not in only:
            continue
        total[label[k]] = total.get(label[k], 0) + 1
        if not ok:
            bad[label[k]] = bad.get(label[k], 0) + 1
    out = []
    for name in sorted(bad):
        n = bad[name]
        out.append(name if n == 1 and total[name] == 1 else (f"{name}×{n}" if n == total[name] else f"{name}（{n}/{total[name]}）"))
    return out


def door_zones(plan):
    """每扇门的门洞（世界坐标）：沿墙的 u 范围、法向的 n 范围（两间之间的两面墙合成一条）、高度；是不是通道。"""
    zones = {}
    for o in plan["openings"]:
        if o["kind"] != "door":
            continue
        z = zones.setdefault(o["id"], dict(name=o.get("name") or "门", axis=o["axis"], u0=o["u0"], u1=o["u1"],
                                           n0=o["n0"], n1=o["n1"], y0=o["y0"], y1=o["y1"]))
        z["n0"], z["n1"] = min(z["n0"], o["n0"]), max(z["n1"], o["n1"])
    return list(zones.values())


def blocks_door(box, d):
    """物件的包围盒是不是占了门洞：沿墙压进门洞超过 DOOR_BLOCK_U，法向落在门洞两侧 DOOR_BLOCK_N 之内，
    并且高过门槛（DOOR_BLOCK_Z）——门口的台阶、地垫不算挡门。"""
    u0, u1, n0, n1 = (box[0], box[1], box[2], box[3]) if d["axis"] == "x" else (box[2], box[3], box[0], box[1])
    return (min(u1, d["u1"]) - max(u0, d["u0"]) > DOOR_BLOCK_U
            and min(n1, d["n1"] + DOOR_BLOCK_N) - max(n0, d["n0"] - DOOR_BLOCK_N) > 0
            and min(box[5], d["y1"] - 0.05) - max(box[4], d["y0"] + DOOR_BLOCK_Z) > 0)


def check_location(scene, dg, props, plan, cams):
    """全量物件与房间、门洞的关系，不看相机：相机背后、隔壁房间的错位也查得到。每个地点跑一次。
    stands：各件家具站在地板上还是被托着，各相机共用——rests：件的键 → 落地或被托着（整件家具有一个部件落地就算）；
    key_of：物件名 → 件的键；label：件的键 → 写进报警的名字；
    out / through / blocking：出房、穿到上层的物件名，挡着门洞的「物件 → 门」；
    cam_door：scene_id → 藏着相机的门扇（相机在门扇里，拍出来是一整块门板）。"""
    rooms, spot_rooms = plan["rooms"], plan.get("spot_rooms") or {}
    ob_of, boxes, names = {}, {}, {}
    for ob in props:
        if ob["kind"] == "prop":
            pts = corners(ob)
            ob_of[ob.name] = ob
            boxes[ob.name] = (min(p.x for p in pts), max(p.x for p in pts), min(p.y for p in pts), max(p.y for p in pts),
                              min(p.z for p in pts), max(p.z for p in pts))
            names[ob.name] = ob["pname"]
    key_of, label = piece_group(boxes, names)
    rests, out, through, blocking = {}, [], [], []
    size = {}                                                     # 每件的整体尺寸 (x 宽, y 深, 高)：近处大件按整件判，不按部件
    for n, b in boxes.items():
        s = size.setdefault(key_of[n], [b[0], b[1], b[2], b[3], b[4], b[5]])
        s[:] = [min(s[0], b[0]), max(s[1], b[1]), min(s[2], b[2]), max(s[3], b[3]), min(s[4], b[4]), max(s[5], b[5])]
    doors = door_zones(plan)
    box_of = {ob_of[n]: b for n, b in boxes.items()}
    for name, box in boxes.items():
        ob = ob_of[name]                                             # 分两行写：并成一行时四角会拿上一个物件的算
        pts = corners(ob)
        pr = rooms.get(spot_rooms.get(ob.get("spot_id", "")))
        if pr and pr.get("poly") and not pr.get("open"):            # 外景的红线不是墙，远景本来就在红线外，不查
            base, poly = pr.get("base", 0.0), pr["poly"]
            if any(not in_room(p.x, p.y, poly) for p in pts[:4]):
                out.append(ob["pname"])
            elif box[5] > base + pr["height"] + 0.05:
                through.append(ob["pname"])
            else:
                sup = "floor" if box[4] <= base + 0.02 else supported(scene, dg, box_of, ob, pts[:4], box[4])
                key = key_of[name]
                rests[key] = rests.get(key, False) or sup == "floor" or (bool(sup) and sup != ob["pname"])
        blocking += [f"{ob['pname']} 挡着「{d['name']}」" for d in doors if blocks_door(box, d)]
    cam_door = {}
    for c in cams:
        p = c.matrix_world.translation
        for d in doors:
            u, n = (p.x, p.y) if d["axis"] == "x" else (p.y, p.x)
            if d["u0"] - 0.05 <= u <= d["u1"] + 0.05 and abs(n - (d["n0"] + d["n1"]) / 2) < 0.05 and d["y0"] <= p.z <= d["y1"]:
                cam_door[c["scene_id"]] = d["name"]
    return dict(stands=dict(rests=rests, key_of=key_of, label=label,
                             size={k: (s[1] - s[0], s[3] - s[2], s[5] - s[4]) for k, s in size.items()}),
                out=sorted(set(out)), through=sorted(set(through)),
                floating=floating_names(rests, label), blocking=sorted(set(blocking)), cam_door=cam_door)


def corners(ob):
    """物件世界系包围盒 8 角（按物件自己的整矩阵转）；前 4 角是盒底。"""
    dx, dh, dy = ob["dims"]
    c = ob.get("lcenter", [0.0, 0.0, 0.0])
    z0 = ob["z0"]
    m = ob.matrix_world
    return [m @ Vector((c[0] + sx * dx / 2, c[1] + sy * dy / 2, z)) for z in (z0, z0 + dh) for sy in (-1, 1) for sx in (-1, 1)]


def near_dist(ob, pos):
    """相机到物件包围盒的最近距离（m）。"""
    dx, dh, dy = ob["dims"]
    c = ob.get("lcenter", [0.0, 0.0, 0.0])
    li = ob.matrix_world.inverted() @ Vector(pos)
    d2 = math.hypot(max(abs(li.x - c[0]) - dx / 2, 0.0), max(abs(li.y - c[1]) - dy / 2, 0.0))
    return math.hypot(d2, max(ob["z0"] - li.z, 0.0, li.z - (ob["z0"] + dh)))


def visible_frac(scene, dg, cam, ob, bbox):
    """包围盒盖住的画幅里，有多大比例的像素真是这个物件：视锥里的物件还可能被墙或大件挡住。
    射线打到相机的远限为止：室外机位是 FAR_OPEN，一公里外的对岸也量得到。"""
    x, y, w, h = bbox
    hits = 0
    origin = Vector(cam.pos)
    for i in range(GRID):
        for j in range(GRID):
            xp, yp = x + (i + 0.5) * w / GRID, y + (j + 0.5) * h / GRID
            hit = scene.ray_cast(dg, origin, Vector(cam.ray_dir(min(max(xp, 0.0), 100.0), min(max(yp, 0.0), 100.0))),
                                 distance=cam.far)
            hits += bool(hit[0]) and hit[4] == ob
    return hits / (GRID * GRID)


def op_center(o):
    u, n, y = (o["u0"] + o["u1"]) / 2, (o["n0"] + o["n1"]) / 2, (o["y0"] + o["y1"]) / 2
    return Vector((u, n, y)) if o["axis"] == "x" else Vector((n, u, y))


def op_corners(o):
    """开口四角（取通道法向范围的中点面）。"""
    n = (o["n0"] + o["n1"]) / 2
    return [Vector((u, n, y)) if o["axis"] == "x" else Vector((n, u, y))
            for u in (o["u0"], o["u1"]) for y in (o["y0"], o["y1"])]


def _seg_dist(p, e):
    (ax, ay), (bx, by) = e
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / l2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def wall_yaw(poly, p, fwd):
    """相机前向与「背后那面墙」朝向的夹角（度）：离哪面墙最近就当背对它，0 = 垂直于墙往里看。"""
    edges = list(zip(poly, poly[1:] + poly[:1]))
    (ax, ay), (bx, by) = min(edges, key=lambda e: _seg_dist(p, e))
    nx, ny = ay - by, bx - ax                                   # 两个候选法线里取指向房间中心的那个
    cx, cy = sum(q[0] for q in poly) / len(poly), sum(q[1] for q in poly) / len(poly)
    if (cx - ax) * nx + (cy - ay) * ny < 0:
        nx, ny = -nx, -ny
    n = math.hypot(nx, ny) or 1.0
    return math.degrees(math.acos(max(-1.0, min(1.0, (fwd[0] * nx + fwd[1] * ny) / n))))


def check_scene(scene, cam_ob, props, plan, fact, viewpoints, stands, facades=()):
    """一个相机的读数与报警。stands 是 check_location 给的（各件家具落地还是被托着、物件属于哪一件）；
    facades 是建筑外观件，只给室外机位传：投影成 info.facade，给色块对照当线索，不进 items。"""
    sid = cam_ob["scene_id"]
    pos = cam_ob.matrix_world.translation
    q = cam_ob.matrix_world.to_quaternion()
    f = (q @ Vector((0, 0, -1))).normalized()
    r = f.cross(Vector((0, 0, 1))).normalized()
    cam = Cam(pos, f, r, r.cross(f), math.degrees(cam_ob.data.angle_y))
    warns, info, items = [], {}, []
    x, y, z = cam_ob["lpos"]
    pitch = -math.degrees(math.asin(max(-1.0, min(1.0, cam.f[2]))))      # 俯角为正
    horizon = horizon_pct(pitch, cam.fov)
    half_h = cam.half_h
    dg = bpy.context.evaluated_depsgraph_get()
    origin = Vector(cam.pos)

    # ── 相机 ──
    vp = cam_ob.get("viewpoint")
    if vp not in viewpoints:
        warns.append(f"相机 viewpoint 缺省或非法：{vp!r}")
    elif not viewpoints[vp][1] <= y <= viewpoints[vp][2]:
        warns.append(f"相机 眼高 {y:.2f} 越出 {vp} 档 {viewpoints[vp][1]}–{viewpoints[vp][2]}m")
    if pitch < -0.05 or pitch > PITCH_MAX:
        warns.append(f"相机 俯仰 {pitch:.1f}° 越出 0…-{PITCH_MAX:.0f}°")
    if not HORIZON[0] <= horizon <= HORIZON[1]:
        warns.append(f"相机 视平线 {horizon:.1f}% 越出 {HORIZON[0]:.0f}–{HORIZON[1]:.0f}%")
    if not FOV_RANGE[0] <= cam.fov <= FOV_RANGE[1]:
        warns.append(f"相机 fov {cam.fov:.0f} 越出 {FOV_RANGE[0]:.0f}–{FOV_RANGE[1]:.0f}")
    zone = cam_ob.get("zone")
    info.update(pitch=round(pitch, 1), horizon=round(horizon, 1), fov=round(cam.fov, 1), viewpoint=vp, zone=zone,
                eye=round(y, 2), level=cam_ob.get("level", 0), room=cam_ob.get("room") or "",
                cam_xy=[round(pos.x, 3), round(pos.y, 3)], fwd=[round(cam.f[0], 4), round(cam.f[1], 4)])

    # ── 房间类：敞开外壳（外景）没有墙，不查 ──
    room = plan["rooms"].get(cam_ob.get("room") or "")
    open_shell = bool(room and room.get("open"))
    ops = [o for o in plan["openings"] if room and not open_shell and o["room"] == room["key"]]
    info["open"] = open_shell
    cam.far = FAR_OPEN if open_shell else FAR                       # 室外机位：一公里外的对岸、远山也进读数、进色块对照
    if vp == "high" and not open_shell:
        warns.append("高视点只给室外场地上的机位用：室内要看全屋，加大俯仰或换站位")
    if open_shell and room.get("poly"):                           # 外景：相机要在场地里；有分区时还要站在某个分区里
        if not in_room(pos.x, pos.y, room["poly"]):
            warns.append(f"相机出场地 世界({pos.x:.2f}, {pos.y:.2f})")
        zones = [z for z in plan.get("zones") or [] if z.get("shape") != "polyline"]
        if zones:
            hit = [z["name"] for z in zones if in_room(pos.x, pos.y, z["poly"])]
            info["zone_name"] = hit[0] if hit else None
            if not hit:
                warns.append("相机不在任何分区里（平面图上圈一块，或把机位挪进就近的分区）")
    if room and not open_shell:
        h, base, poly = room["height"], room.get("base", 0.0), room.get("poly")
        if poly and room.get("kind"):                               # 平面图的房间：任意横平竖直的形状
            if not in_room(pos.x, pos.y, poly):
                warns.append(f"相机出房 世界({pos.x:.2f}, {pos.y:.2f})")
            if not 0 <= y <= h + 0.05:
                warns.append(f"相机 眼高 {y:.2f}m 越出房间 0–{h:.2f}m")
            yaw = wall_yaw(poly, (pos.x, pos.y), (cam.f[0], cam.f[1]))
            o_h = Vector((pos.x, pos.y, pos.z))
            hit = scene.ray_cast(dg, o_h, Vector((cam.f[0], cam.f[1], 0.0)), distance=FAR)
            info["sight"] = round(math.dist(hit[1], o_h), 2) if hit[0] else None
            if zone not in ZONES:
                warns.append(f"zone 非约定值：{zone}")
        if abs(yaw) > YAW_MAX and not cam_ob.get("note"):
            warns.append(f"偏航 {yaw:.1f}° > {YAW_MAX}° 且无 note")
        info["focus_w"] = round(2 * math.dist(cam_ob["lpos"], cam_ob["look_at"]) * cam.thv * cam.aspect, 2)
        info["yaw"] = round(yaw, 1)
        info["openings"] = [dict(id=o["id"], kind=o["kind"], name=o.get("name") or ("门" if o["kind"] == "door" else "窗"),
                                 angle=round(cam.angle(op_center(o)), 1),
                                 bbox=None if cam.culled(op_corners(o)) else cam.bbox(op_corners(o))) for o in ops]
        info["half_hfov"] = round(half_h, 1)

    # ── 物件：投影 bbox、立绘安全区、立绘平面、近处大件、与房间的关系 ──
    in_frame, hidden, plane_hit, r_hits = 0, [], [], {}
    far_cards = []                                                 # 画内的剪影卡：它们不进色块对照，室外机位要点名
    out_room, through, seen = [], [], set()
    near_big = {}                                                 # 件 → 离机位多远；一件只报一次
    seat_parts = []                                               # 画内的坐具与桌台：(名字, 材质词, 件的键, 露出面积)
    spacious = bool(room and room.get("size") and room["size"][0] * room["size"][1] >= NEAR_BIG_ROOM)   # 20 m² 以上才算大房间
    check_near_big = bool(spacious and not open_shell)
    spot_rooms = plan.get("spot_rooms") or {}
    for ob in props:
        pts = corners(ob)
        if cam.culled(pts):
            continue
        bbox = cam.bbox(pts)
        frac = visible_frac(scene, dg, cam, ob, bbox)
        if frac <= 0:
            hidden.append(ob["pid"])
            continue
        in_frame += 1
        it = dict(id=ob["pid"], name=ob["pname"], kind=ob["kind"], bbox=bbox,
                  depth=round(math.dist(ob.matrix_world.translation, cam.pos), 2),
                  area=round(frac * bbox[2] * bbox[3] / 100, 2))     # 真露出来的面积，占画幅的百分比
        items.append(it)
        if ob["kind"] == "far":
            far_cards.append(ob["pname"])
            continue
        if ob["kind"] == "prop":
            seen.add(stands["key_of"][ob.name])
            if is_seating(ob["pname"]):
                seat_parts.append((ob["pname"], ob["material"], stands["key_of"][ob.name], it["area"]))
            key = stands["key_of"][ob.name]
            w, d, h = stands["size"][key]                         # 近处大件按整件家具的尺寸判：广角会放大它，占掉立绘站的地方
            d_near = near_dist(ob, cam.pos)
            if (check_near_big and d_near < NEAR_BIG[0] and h >= NEAR_BIG[1] and min(w, d) > NEAR_BIG[2]
                    and bbox[0] < PORTRAIT_X[1] and bbox[0] + bbox[2] > PORTRAIT_X[0]):
                near_big[key] = min(d_near, near_big.get(key, d_near))
        pr = plan["rooms"].get(spot_rooms.get(ob.get("spot_id", ""))) if ob["kind"] == "prop" else None
        if pr and not pr.get("open") and pr.get("poly"):
            base, poly, z_lo, z_hi = pr.get("base", 0.0), pr["poly"], min(p.z for p in pts), max(p.z for p in pts)
            if any(not in_room(p.x, p.y, poly) for p in pts[:4]):
                out_room.append(ob["pname"])
            elif z_hi > base + pr["height"] + 0.05:
                through.append(ob["pname"])
        if ob["kind"] != "prop" or ob["dims"][1] < LOW_HEIGHT:
            continue
        if near_dist(ob, cam.pos) < PORTRAIT_DEPTH and it["bbox"][0] < PORTRAIT_X[1] and it["bbox"][0] + it["bbox"][2] > PORTRAIT_X[0]:
            plane_hit.append(it["id"])
        rs = framing(it)
        if rs:
            r_hits[it["id"]] = rs
    floating = floating_names(stands["rests"], stands["label"], only=seen)   # 画内的家具里，整件既不落地、也没被别的物件托着的
    seat_list = seating_summary(seat_parts)
    near_big = sorted(f"{stands['label'][k]}({d:.1f}m)" for k, d in near_big.items())
    if plane_hit:
        warns.append(f"立绘平面 近于{PORTRAIT_DEPTH}m 的物件落在槽带：{plane_hit}")
    if near_big:
        warns.append(f"近处大件（不到 {NEAR_BIG[0]:g} m、高过 {NEAR_BIG[1]:g} m，占立绘槽）：{near_big}")
    if r_hits:                                            # 构图取舍：主审和 agent 看渲染图裁
        warns.append("立绘安全区 " + "；".join(f"{k} {'/'.join(v)}" for k, v in r_hits.items()))
    behind = dialogue_hits(items)
    if behind:                                            # 游戏里被对话框盖住：换眼高或加大俯仰
        warns.append(f"对话线 整个在对话框后面：{behind}")
    for tag, names in (("物件出房", out_room), ("物件悬空", floating), ("物件穿到上层", through)):
        if names:
            warns.append(f"{tag}：{sorted(set(names))}")
    info.update(in_frame=in_frame, occluded=len(hidden), out_of_frame=len(props) - in_frame - len(hidden), items=items,
                cover=round(sum(it["area"] for it in items if it["kind"] == "prop"), 1),        # 家具占画幅：不到 COVER_EMPTY 就是空
                out_room=sorted(set(out_room)), floating=floating, near_big=near_big, through=sorted(set(through)), seating=seat_list,
                dialog_overlap=sorted({it["name"] for it in items if it["kind"] == "prop" and it["area"] >= MIN_AREA
                                       and it["bbox"][1] + it["bbox"][3] > DIALOG_TOP}))
    # 房间太空：调机位、重出都填不满，要补常规家具。小房间里的家具本来就近，不判；人已批准的图不再报
    if open_shell and far_cards:
        info["far_cards"] = sorted(set(far_cards))
    info["empty"] = bool(spacious and not open_shell and info["cover"] < COVER_EMPTY and (fact or {}).get("layer_status") != 11)
    if info["empty"]:
        warns.append(f"房间太空：家具占画幅 {info['cover']:.1f}%，不到 {COVER_EMPTY:g}%——参考图里只有几样家具和大片空墙空地，"
                     "按 scene-designer 的 furnish.md 给 Spot 脚本补常规家具")

    # ── 射线：槽后深、穿开口视线（敞开外壳不查，一望无际是正常的）──
    slots = {k: scene.ray_cast(dg, origin, Vector(cam.ray_dir(*xy)), distance=FAR) for k, xy in SLOT_XY.items()}
    depth = {k: round(math.dist(hit[1], cam.pos), 2) if hit[0] else None for k, hit in slots.items()}
    info["slot_depth"] = depth
    if not open_shell:
        if any(v is None for v in depth.values()):
            warns.append(f"槽射线落空：{depth}")
        elif max(depth.values()) - min(depth.values()) > SLOT_DEPTH_MAX:
            warns.append(f"槽后深差 {max(depth.values()) - min(depth.values()):.1f}m > {SLOT_DEPTH_MAX}m：{depth}")
        for o in ops:
            c = op_center(o)
            if abs(cam.angle(c)) <= half_h and not scene.ray_cast(dg, origin, (c - pos).normalized(), distance=FAR)[0]:
                warns.append(f"穿开口视线落到无几何空间：{o['id']}")

    # ── 灯与材质 ──
    col = bpy.data.collections.get("lights_" + sid)
    tod = col.get("tod") if col else None
    if col is None:
        warns.append("没有 lights collection")
    elif fact and fact.get("tod") and fact["tod"] != tod:
        warns.append(f"文字-灯光不一致：脚本 tod={tod} 图 time_of_day={fact['tod']}")
    if tod == "夜晚" and col and any(o.data.type == "SUN" for o in col.objects if o.type == "LIGHT"):
        warns.append("tod=夜晚 却有 SUN")
    info["tod"] = tod
    unmapped = sorted({ob["material"] for ob in props if ob["material"] and ob["mat_family"] == "默认"})
    if unmapped:
        warns.append(f"未映射材质：{unmapped}")

    if open_shell and facades:
        info["facade"] = facade_items(scene, cam, facades, cam.pos)
    return dict(scene_id=sid, name=cam_ob.get("scene_name", ""), spot_id=cam_ob.get("spot_id", ""), tod=tod,
                status="WARN" if warns else "PASS", fails=[], warns=warns, info=info)


def facade_items(scene, cam, facades, pos):
    """室外机位画内的建筑外观件：名字、投影框、深度、露出面积，给色块对照当线索。
    这之前外观件一直是藏着的：槽射线、物件的遮挡判定会打到它，读数就变了。这里才放出来，量完再藏回去。"""
    for ob in facades:
        ob.hide_set(False)
    bpy.context.view_layer.update()
    dg, out = bpy.context.evaluated_depsgraph_get(), []
    try:
        for ob in facades:
            pts = corners(ob)
            if cam.culled(pts):
                continue
            bbox = cam.bbox(pts)
            frac = visible_frac(scene, dg, cam, ob, bbox)
            if frac > 0:
                out.append(dict(id=ob.name, name=ob["pname"], kind="facade", level=ob.get("level", 1), bbox=bbox,
                                depth=round(math.dist(ob.matrix_world.translation, pos), 2),
                                area=round(frac * bbox[2] * bbox[3] / 100, 2)))
    finally:
        for ob in facades:
            ob.hide_set(True)
        bpy.context.view_layer.update()
    return out


def main():
    loc = cli_arg("--loc")
    root = Path(cli_arg("--root") or default_root()).resolve()
    from blend_rules import VIEWPOINTS

    scene = bpy.context.scene
    plan = json.loads(scene["plan"])
    facts = json.loads((Path(cli_arg("--work") or work_dir(loc, root)) / f"{loc}.scenes.json")
                       .read_text(encoding="utf-8"))
    props = [o for o in bpy.data.objects if o.get("kind") in ("prop", "far")]
    facs = [o for o in bpy.data.objects if o.get("facade")]      # 建筑外观件：只给室外机位的色块对照当线索，不进读数
    for ob in facs:
        ob.hide_set(True)
    cams = sorted((o for o in bpy.data.objects if o.get("kind") == "cam"), key=lambda o: o["scene_id"])
    bpy.context.view_layer.update()
    location = check_location(scene, bpy.context.evaluated_depsgraph_get(), props, plan, cams)   # 全量物件，不看相机
    stands = location.pop("stands")
    res = []
    for cam in cams:
        sid = cam["scene_id"]
        outdoor = bool(plan["rooms"].get(cam.get("room") or "", {}).get("open"))
        try:
            for ob in props:
                ob.hide_set(not visible(ob.get("scenes"), sid))
            bpy.context.view_layer.update()                      # 外观件先藏着过完上面的读数，室外机位在 check_scene 末尾才放出来
            r = check_scene(scene, cam, [o for o in props if visible(o.get("scenes"), sid)], plan, facts.get(sid), VIEWPOINTS,
                            stands, facs if outdoor else ())
            if sid in location["cam_door"]:                       # 相机在门扇里：拍出来是一整块门板
                r["warns"].append(f"相机在门扇里：门「{location['cam_door'][sid]}」")
                r["status"] = "WARN"
        except Exception as e:                                  # 单相机出错不拖垮整批；这是执行类的错，挡这个 Scene
            import traceback
            r = dict(scene_id=sid, status="FAIL", fails=[f"{type(e).__name__}: {e}"], warns=[], info={},
                     traceback=traceback.format_exc())
        finally:
            for ob in props:
                ob.hide_set(False)
            for ob in facs:
                ob.hide_set(True)
        res.append(r)
    def cam_key(r):                                  # 同一个机位：同一个 Spot、同样的相机参数（昼夜两个 Scene 各有一个相机）
        i = r.get("info") or {}
        return (r.get("spot_id"), tuple(i.get("cam_xy") or ()), tuple(i.get("fwd") or ()), i.get("pitch"), i.get("fov"))

    approved = {cam_key(r) for r in res if (facts.get(r["scene_id"]) or {}).get("layer_status") == 11}
    for r in res:                                   # 同一个机位的另一个时段已批准：人接受了这个布局，不再报房间太空
        if (r.get("info") or {}).get("empty") and cam_key(r) in approved:
            r["info"]["empty"] = False
            r["warns"] = [w for w in r["warns"] if not w.startswith("房间太空")]
            if not r["warns"]:
                r["status"] = "PASS"
    for r in res:
        i = r["info"]
        print(f"CHECK_SCENE {r['scene_id']} {r.get('name', '')} → {r['status']}")
        if r.get("traceback"):
            print(f"CHECK_ERROR {r['scene_id']} {r['fails'][0]} @ {r['traceback'].strip().splitlines()[-3].strip()}")
        if i:
            print(f"CHECK_ 相机 {i.get('viewpoint')} 眼高{i.get('eye', 0):.2f} 俯仰-{i.get('pitch', 0):.1f}° "
                  f"视平线{i.get('horizon', 0):.1f}% 站位{i.get('zone')} 偏航{i.get('yaw', 0)}° fov{i.get('fov', 0):.0f} "
                  f"槽深{i.get('slot_depth')}{' 外景' if i.get('open') else ''}")
            ops_s = ", ".join(f"{o['name']}{o['angle']:+.0f}°" for o in i.get("openings") or [])
            print(f"CHECK_ 画内 {i.get('in_frame')} 被遮挡 {i.get('occluded')} 画外 {i.get('out_of_frame')} "
                  f"家具占画幅{i.get('cover', 0):.1f}%{' 空' if i.get('empty') else ''} 开口 [{ops_s}] tod={i.get('tod')}")
            if i.get("facade"):
                names_f = sorted({f['name'] for f in i['facade']})
                print(f"CHECK_ 外观件 画内{len(i['facade'])} [{', '.join(names_f)}]")
            if i.get("far_cards"):
                print(f"CHECK_ 远景 画内的剪影卡不进色块对照 [{'、'.join(i['far_cards'])}]：要人认出来的远景建成有名字的物件")
            print(f"CHECK_ 物件 出房{i.get('out_room')} 悬空{i.get('floating')} 穿到上层{i.get('through')} "
                  f"近处大件{i.get('near_big')} 对话框区{i.get('dialog_overlap')}")
            seat_s = seating_line(i.get("seating"))                  # 画内没有坐具与桌台（室外机位）就不打这一行
            if seat_s:
                print(f"CHECK_ 坐具桌台 {seat_s}")
        for f_ in r["fails"]:
            print(f"CHECK_ FAIL {f_}")
        for w_ in r["warns"]:
            print(f"CHECK_ WARN {w_}")
    for sid in sorted(set(facts) - {c["scene_id"] for c in cams}):        # 图上有、脚本里没建相机的 Scene
        res.append(dict(scene_id=sid, name=facts[sid].get("scene_name", ""), spot_id=facts[sid].get("spot_id", ""),
                        status="FAIL", fails=["没有相机：Spot 脚本里没写 camera"], warns=[], info={}))
        print(f"CHECK_SCENE {sid} {facts[sid].get('scene_name', '')} → FAIL")
        print(f"CHECK_ FAIL 没有相机 cam_{sid}")
    size = (scene.render.resolution_x, scene.render.resolution_y)
    if size != RES:                                                        # 产物尺寸是硬要求
        for r in res:
            r["status"], r["fails"] = "FAIL", r["fails"] + [f"渲染尺寸 {size} 不是 {RES}"]
        print(f"CHECK_ FAIL 渲染尺寸 {size} 不是 {RES}")
    out = dict(loc=loc, scenes=res, location=location)
    path = Path(cli_arg("--work") or work_dir(loc, root)) / "check.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    n = {s: sum(r["status"] == s for r in res) for s in ("PASS", "WARN", "FAIL")}
    print(f"CHECK_DONE 相机 {len(res)} PASS {n['PASS']} WARN {n['WARN']} FAIL {n['FAIL']}")
    print(f"CHECK_LOC 全量物件 出房{location['out']} 悬空{location['floating']} 穿到上层{location['through']} "
          f"挡门{location['blocking']}")                  # 不看相机：相机背后、隔壁房间的错位


main()

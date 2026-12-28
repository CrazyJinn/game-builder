"""test_svg_plan.py — svg_plan.py 单测（纯逻辑，不进 Blender、不连图库）。

覆盖：两层平面图的解析（楼层、层高、地面高度、房间、区域名、坐标翻转）、干净平面图零报警、
各类报警（重叠、门窗离墙、上层开门通向室外、归属、Spot 跨楼层、楼层在图上叠在一起、不支持的
transform 与形状、隐式单层、外景缺敞开区域）、平面 PNG 与视锥叠加、命令行入口。
在 game-builder 根下跑：uv run python -m pytest .claude/scripts/test_svg_plan.py -q
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import svg_plan as P  # noqa: E402


def _svg(body, floors=True):
    inner = body if floors else f'<g id="plan">{body}</g>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 26 9">{inner}</svg>'


F1 = '''
  <g id="plan">
    <g class="floor" data-level="1" data-height="3.0" transform="translate(0.5,0.5)">
      <rect class="room" data-spot="S1" data-height="3.0" x="0" y="0" width="6" height="8"/>
      <text class="label" x="3" y="4">客厅</text>
      <rect class="room" data-spot="S2" x="6.2" y="0" width="5.8" height="8"/>
      <text class="label" x="9" y="4">门厅</text>
      <rect class="room stair" data-kind="stair" x="12.2" y="5" width="3" height="3"/>
      <text class="label" x="13.7" y="6.5">楼梯间</text>
      <line class="door" x1="6" y1="3" x2="6" y2="4"/>
      <line class="window" x1="1" y1="0" x2="3" y2="0" data-sill="0.9"/>
    </g>
    <g class="floor" data-level="2" data-height="2.8" transform="translate(16.5,0.5)">
      <rect class="room" data-spot="S3" x="0" y="0" width="12" height="8"/>
      <text class="label" x="6" y="4">卧室</text>
      <rect class="room stair" data-kind="stair" x="12.2" y="5" width="3" height="3"/>
      <line class="door" x1="12" y1="6" x2="12" y2="7"/>
    </g>
  </g>
  <g id="overlay"><polygon points="0,0 1,0 1,1"/></g>'''


def _load(tmp_path, svg, **kw):
    p = tmp_path / "loc.svg"
    p.write_text(svg, encoding="utf-8")
    return P.load(p, **kw)


def _has(plan, code):
    return [w for w in plan.warnings if w.startswith(code)]


# ── 解析 ──
def test_two_floor_parse(tmp_path):
    plan = _load(tmp_path, _svg(F1))
    assert [f.level for f in plan.floors] == [1, 2]
    assert [f.height for f in plan.floors] == [3.0, 2.8]
    assert [f.base for f in plan.floors] == [0.0, 3.0]              # 二层地面 = 一层层高
    assert [(r.name, r.level, r.kind) for r in plan.rooms] == [
        ("客厅", 1, "room"), ("门厅", 1, "room"), ("楼梯间", 1, "stair"), ("卧室", 2, "room"), ("楼梯间", 2, "stair")]
    assert [r.spot for r in plan.rooms if r.spot] == ["S1", "S2", "S3"]
    assert sorted(plan.rooms[0].poly) == sorted([(0, 0), (6, 0), (6, -8), (0, -8)])   # 图纸 y 向下 → z 取负
    assert plan.rooms[0].height == 3.0 and plan.rooms[3].height == 2.8                # 没写 data-height 取楼层的
    assert [(o.kind, o.level) for o in plan.openings] == [("door", 1), ("window", 1), ("door", 2)]
    assert plan.openings[1].sill == 0.9 and plan.openings[1].a == (1, 0) and plan.openings[1].b == (3, 0)
    assert not plan.warnings                                          # 干净的平面图零报警


def test_clean_plan_reports_nothing(tmp_path):
    assert _load(tmp_path, _svg(F1)).warnings == []


def test_sheet_coordinates_follow_translate(tmp_path):
    plan = _load(tmp_path, _svg(F1))
    assert plan.to_sheet(0, 0, 1) == (0.5, 0.5)
    assert plan.to_sheet(0, 0, 2) == (16.5, 0.5)
    assert plan.to_sheet(0, -8, 2) == (16.5, 8.5)                     # z=-8 在图上 y=8


def test_labels_pick_smallest_room(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="10" height="10"/>
      <rect class="room" data-spot="B" x="1" y="1" width="2" height="2" data-name="内间"/>
      <text x="2" y="2">飘窗</text></g>'''
    plan = _load(tmp_path, _svg(body))
    assert set(r.name for r in plan.rooms) == {"飘窗", "房间"}
    assert next(r for r in plan.rooms if r.spot == "A").name == "房间"
    assert len(_has(plan, "W01")) == 1                               # 嵌套本身就是重叠，照报


# ── 报警 ──
def test_overlap_warns(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" data-spot="B" x="5" y="0" width="6" height="8"/></g>'''
    w = _has(_load(tmp_path, _svg(body)), "W01")
    assert len(w) == 1 and "「房间」与「房间」" in w[0]


def test_touching_rooms_do_not_warn(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" data-spot="B" x="6.2" y="0" width="5.8" height="8"/></g>'''
    assert not _has(_load(tmp_path, _svg(body)), "W01")


def test_door_off_wall_warns(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <line class="door" x1="1" y1="1" x2="1" y2="2"/></g>'''
    w = _has(_load(tmp_path, _svg(body)), "W02")
    assert len(w) == 1 and "1F" in w[0]


def test_upper_floor_door_to_outside_warns(tmp_path):
    body = '''<g class="floor" data-level="1"><rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/></g>
      <g class="floor" data-level="2" transform="translate(10,0)">
        <rect class="room" data-spot="B" x="0" y="0" width="6" height="8"/>
        <line class="door" x1="0" y1="3" x2="0" y2="4"/></g>'''
    plan = _load(tmp_path, _svg(body))
    assert len(_has(plan, "W03")) == 1
    assert not _has(plan, "W02")


def test_ground_floor_entry_door_is_fine(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <line class="door" x1="2" y1="8" x2="3" y2="8" data-name="入口"/></g>'''
    assert not _has(_load(tmp_path, _svg(body)), "W02") and not _has(_load(tmp_path, _svg(body)), "W03")


def test_window_rules(tmp_path):
    floating = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <line class="window" x1="1" y1="1" x2="2" y2="1"/></g>'''
    inner = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" data-spot="B" x="6.2" y="0" width="5.8" height="8"/>
      <line class="window" x1="6" y1="3" x2="6.2" y2="4"/></g>'''
    assert len(_has(_load(tmp_path, _svg(floating)), "W04")) == 1
    assert len(_has(_load(tmp_path, _svg(inner)), "W05")) == 1


def test_spot_rules(tmp_path):
    plan = _load(tmp_path, _svg(F1), spots={"S1": "客厅", "S9": "阳台"})
    assert [w for w in _has(plan, "W07") if "S9" in w and "阳台" in w]
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" x="6.2" y="0" width="5.8" height="8"/><text x="9" y="4">储物间</text></g>'''
    w = _has(_load(tmp_path, _svg(body)), "W06")
    assert len(w) == 1 and "储物间" in w[0]
    across = '''<g class="floor" data-level="1"><rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/></g>
      <g class="floor" data-level="2" transform="translate(10,0)"><rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/></g>'''
    assert len(_has(_load(tmp_path, _svg(across)), "W08")) == 1


def test_floors_overlapping_on_sheet_warns(tmp_path):
    body = F1.replace('translate(16.5,0.5)', 'translate(3,0.5)')
    assert len(_has(_load(tmp_path, _svg(body)), "W09")) == 1


def test_level_numbers_warn(tmp_path):
    body = F1.replace('data-level="1"', 'data-level="2"')
    assert len(_has(_load(tmp_path, _svg(body)), "W10")) == 1


def test_unsupported_transform_and_shape_warn(tmp_path):
    body = '''<g class="floor" data-level="1" transform="rotate(10)">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <circle class="room" data-spot="B" cx="9" cy="4" r="2"/>
      <rect class="room" data-spot="C" x="8" y="0" width="4" height="8" data-height="abc"/></g>'''
    plan = _load(tmp_path, _svg(body))
    assert len(_has(plan, "W11")) == 1
    assert len(_has(plan, "W12")) == 1
    assert len(_has(plan, "W13")) == 1
    assert plan.floor(1).tx == 0.0 and plan.floor(1).ty == 0.0   # 不支持的 transform 被忽略
    assert next(r for r in plan.rooms if r.spot == "C").height == 2.6


def test_implicit_single_floor(tmp_path):
    body = '<rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/><text x="3" y="4">卧室</text>'
    plan = _load(tmp_path, _svg(body, floors=False))
    assert [f.level for f in plan.floors] == [1] and plan.floors[0].height == 2.6
    assert [r.name for r in plan.rooms] == ["卧室"]
    assert len(_has(plan, "W14")) == 1


def test_label_outside_room_warns(tmp_path):
    body = '<g class="floor" data-level="1"><rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/><text x="9" y="4">阳台</text></g>'
    plan = _load(tmp_path, _svg(body))
    assert len(_has(plan, "W14")) == 1 and plan.rooms[0].name == "房间"


def test_open_shell(tmp_path):
    closed = '''<g class="floor" data-level="1"><rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/></g>'''
    opened = closed.replace('</g>', '<polygon class="room open" data-kind="open" data-spot="B" points="8,0 20,0 20,8 8,8"/></g>')
    assert len(_has(_load(tmp_path, _svg(closed), open_shell=True), "W16")) == 1
    assert not _has(_load(tmp_path, _svg(opened), open_shell=True), "W16")
    plan = _load(tmp_path, _svg(opened))
    assert sorted(r.kind for r in plan.rooms) == ["open", "room"]
    assert sorted(plan.rooms[1].poly) == sorted([(8, 0), (20, 0), (20, -8), (8, -8)])   # 顶点集合对即可，方向被归一成逆时针
    assert plan.rooms[1].area == 96.0


def test_data_kind_outside_enum_warns(tmp_path):
    body = '<g class="floor" data-level="1"><rect class="room" data-spot="A" data-kind="balcony" x="0" y="0" width="6" height="8"/></g>'
    plan = _load(tmp_path, _svg(body))
    assert len(_has(plan, "W13")) == 1 and plan.rooms[0].kind == "room"


def test_overlap_depth_geometry():
    assert P.overlap_depth(P.rect_poly(0, 2, 0, 2), P.rect_poly(2, 4, 0, 2)) == 0.0        # 贴着
    assert abs(P.overlap_depth(P.rect_poly(0, 2, 0, 2), P.rect_poly(1, 3, 0, 2)) - 1.0) < 1e-9
    assert P.overlap_depth(P.rect_poly(0, 2, 0, 2), P.rect_poly(5, 6, 5, 6)) == 0.0          # 分开
    assert P.point_in((1, 1), P.rect_poly(0, 2, 0, 2)) and not P.point_in((3, 3), P.rect_poly(0, 2, 0, 2))
    assert abs(P.boundary_dist((1, 0.2), P.rect_poly(0, 2, 0, 2)) - 0.2) < 1e-9


# ── 预览与入口 ──
def test_draw_plan_png(tmp_path):
    pytest.importorskip("PIL")
    plan = _load(tmp_path, _svg(F1))
    out = tmp_path / "sub" / "plan.png"
    cameras = [{"level": 1, "name": "客厅-白天", "pos": (0.8, -7.0), "rot": 20.0, "fov": 60.0},
               {"level": 2, "name": "卧室", "pos": (0.8, -7.0), "rot": 0.0, "fov": 50.0}]
    footprints = [{"level": 1, "name": "沙发", "poly": [(3, -3), (5, -3), (5, -4), (3, -4)]}]
    assert P.draw_plan(plan, out, scale=40, cameras=cameras, footprints=footprints, font_path=P.find_font()) == out
    from PIL import Image
    im = Image.open(out)
    assert out.exists() and im.size[0] > 800 and im.size[1] > 300        # 两层并排，宽明显大于高
    colors = {c for _, c in im.convert("RGB").getcolors(1 << 24)}
    assert (200, 40, 40) in colors and (176, 106, 44) in colors         # 机位红点与家具轮廓都画上了
    assert (242, 228, 182) in colors                                     # 视锥叠在房间底色上
    with pytest.raises(KeyError):
        plan.to_sheet(0, 0, 3)


def test_main_cli(tmp_path, capsys, monkeypatch):
    pytest.importorskip("PIL")
    svg = tmp_path / "loc.svg"
    svg.write_text(_svg(F1), encoding="utf-8")
    js = tmp_path / "plan.json"
    assert P.main([str(svg), "--png", str(tmp_path / "p.png"), "--json", str(js)]) == 0
    out = capsys.readouterr().out
    assert "PLAN_OK loc 楼层 2 房间 5 分区 0 门窗 3" in out and "WARN" not in out
    assert (tmp_path / "p.png").exists() and js.exists()
    assert '"base": 3.0' in js.read_text(encoding="utf-8")
    assert P.main([]) == 2


def test_loc_id_resolves_to_convention_path():
    assert P.svg_path("04f5d8ae3e800001").parts[-3:] == ("07_场景美术", "04f5d8ae3e800001", "04f5d8ae3e800001.svg")


def test_blend_run_plan_step(tmp_path, capsys):
    """blend_run：check.json 里的相机 → 平面图的机位（朝向从世界前向换算）；svg + check.json → plan_cams.png。"""
    pytest.importorskip("PIL")
    import blend_run
    scenes = [
        {"scene_id": "a", "name": "客厅-白天", "info": {"level": 1, "cam_xy": [0.8, 7.0], "fwd": [0.0, -1.0], "fov": 60.0}},   # 朝图纸上方
        {"scene_id": "b", "name": "卧室-清晨", "info": {"level": 2, "cam_xy": [0.8, 7.0], "fwd": [1.0, 0.0], "fov": 50.0}},    # 朝右
        {"scene_id": "c", "name": "坏数据", "info": {"level": 1}},
    ]
    cams = blend_run.plan_cameras(scenes)
    assert [round(c["rot"]) for c in cams] == [0, 90] and cams[1]["pos"] == (0.8, -7.0)      # 0 = 朝 +z（图纸上方）
    assert (cams[1]["level"], cams[1]["name"], cams[1]["fov"]) == (2, "卧室-清晨", 50.0)
    root = tmp_path / "07_场景美术"
    (root / "loc").mkdir(parents=True)
    (root / "loc" / "loc.svg").write_text(_svg(F1), encoding="utf-8")
    work = root.parent / ".tmp" / "scene-bg" / "loc"
    work.mkdir(parents=True)
    (work / "check.json").write_text(json.dumps({"scenes": scenes}, ensure_ascii=False), encoding="utf-8")   # 读数在工作目录
    out = blend_run.draw_plan_cams("loc", root)
    assert out == root.parent / ".tmp" / "scene-bg" / "loc" / "plan_cams.png" and out.is_file()      # 诊断图落在工作目录
    assert not (root / "loc" / "plan_cams.png").exists()
    assert f"PLAN_OK {out} 机位 2" in capsys.readouterr().out
    assert blend_run.draw_plan_cams("none", root) is None and "PLAN_SKIP" in capsys.readouterr().out


# ── 新报警 ──
def test_slanted_wall_and_diagonal_opening_warn(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" data-spot="B" x="6.2" y="0" width="6" height="8"/>
      <line class="door" x1="6" y1="3" x2="6.2" y2="4"/>
      <rect class="room" data-spot="D" x="12.6" y="0" width="6" height="8"/>
      <polygon class="room" data-spot="E" points="20,0 24,0 23,4 20,4"/></g>'''
    plan = _load(tmp_path, _svg(body))
    assert len(_has(plan, "W17")) == 1                      # 斜墙
    assert len(_has(plan, "W18")) == 1                      # 门斜着画
    assert len(_has(plan, "W19")) == 1                      # 墙缝 0.4 不是 0.2
    assert not _has(plan, "W02")
    with pytest.raises(ValueError):
        P.shell_parts(plan)


def test_decor_colors(tmp_path):
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8" data-floor="#B9B2A8:原木" data-wall="grey"/></g>'''
    plan = _load(tmp_path, _svg(body))
    assert plan.rooms[0].floor == ("#b9b2a8", "原木") and plan.rooms[0].wall == P.WALL_SPEC
    assert len(_has(plan, "W13")) == 1


# ── 外壳 ──
def _shell(plan):
    return P.shell_parts(plan)


def _box_of(parts, name):
    hit = [p for p in parts if p["name"] == name]
    assert len(hit) == 1, name
    p = hit[0]
    return tuple(round(v, 6) for v in (p["x0"], p["x1"], p["y0"], p["y1"], p["z0"], p["z1"]))


def test_rect_decompose_l_shape():
    l = [(0, 0), (4, 0), (4, 2), (2, 2), (2, 4), (0, 4)]
    assert set(P.rect_decompose(l)) == {(0, 2, 0, 4), (2, 4, 0, 2)}
    assert P.rectilinear(l) and not P.rectilinear([(0, 0), (4, 0), (3, 4), (0, 4)])


def test_shell_floors_ceilings_stacking(tmp_path):
    parts, _ = _shell(_load(tmp_path, _svg(F1)))
    assert _box_of(parts, "shell_S1_floor_0") == (0, 6, 0, 8, -0.1, 0)             # 客厅地板：图纸坐标，顶面在 0
    assert _box_of(parts, "shell_S3_floor_0") == (0, 12, 0, 8, 2.9, 3.0)           # 二层卧室：地面 = 一层层高
    assert _box_of(parts, "shell_S1_ceiling_0") == (-0.1, 6.1, -0.1, 8.1, 2.79, 2.89)   # 一层天花让开二层地板的底面
    assert _box_of(parts, "shell_S3_ceiling_0") == (-0.1, 12.1, -0.1, 8.1, 5.8, 5.9)    # 顶层天花盖住墙顶
    s1, s2 = (next(r for r in _load(tmp_path, _svg(F1)).rooms if r.name == "楼梯间" and r.level == lv) for lv in (1, 2))
    kinds = lambda key: {p["kind"] for p in parts if p["room"] == key}
    assert kinds(s1.key) == {"floor", "wall"} and kinds(s2.key) == {"ceiling", "wall"}   # 楼梯间：上层留洞、下层不封顶
    assert all(p["x0"] < p["x1"] and p["y0"] < p["y1"] and p["z0"] < p["z1"] for p in parts)


def test_shell_walls_with_holes(tmp_path):
    plan = _load(tmp_path, _svg(F1))
    parts, ops = _shell(plan)
    assert _box_of(parts, "shell_S1_w1_1") == (6.0, 6.1, 3, 4, 2.1, 3.0)          # 门洞上方
    assert _box_of(parts, "shell_S1_w2_1") == (1, 3, -0.1, 0.0, -0.1, 0.9)       # 窗下
    assert _box_of(parts, "shell_S1_w2_2") == (1, 3, -0.1, 0.0, 2.2, 3.0)        # 窗上
    assert _box_of(parts, "shell_S1_w0_0") == (-0.1, 6.1, 8.0, 8.1, -0.1, 3.0)   # 整面墙伸到地板之下
    living = next(r for r in plan.rooms if r.name == "客厅")
    for p in (p for p in parts if p["kind"] == "wall" and p["room"] == "S1"):
        cx, cy = (p["x0"] + p["x1"]) / 2, (p["y0"] + p["y1"]) / 2
        assert abs(P.boundary_dist((cx, -cy), living.poly) - 0.05) < 1e-6 and not P.point_in((cx, -cy), living.poly)
    door = [o for o in ops if o["kind"] == "door" and o["level"] == 1]
    assert sorted(o["room"] for o in door) == ["S1", "S2"] and all((o["y0"], o["y1"]) == (0.0, 2.1) for o in door)
    assert _box_of(parts, "door_L1O1") == (6.08, 6.12, 3, 4, 0, 2.1)               # 门默认闭合：门扇居中在两间之间的门洞里
    assert _box_of(parts, "shell_door_L1O1_threshold_0") == (6.0, 6.2, 3, 4, -0.1, 0)  # 门洞脚下补一条地面：两面墙的占位谁的地面都不盖
    assert next(p for p in parts if p["name"] == "shell_door_L1O1_threshold_0")["room"] == "S1"


def test_shell_openings_heights_follow_floor(tmp_path):
    plan = _load(tmp_path, _svg(F1))
    _, ops = _shell(plan)
    win = [o for o in ops if o["kind"] == "window"][0]
    assert (win["y0"], win["y1"], win["u0"], win["u1"]) == (0.9, 2.2, 1, 3)
    up = [o for o in ops if o["level"] == 2 and o["kind"] == "door"]
    assert {(o["y0"], o["y1"]) for o in up} == {(3.0, 5.1)}                       # 二层的门从二层地面起算


def test_shell_door_panel_and_threshold(tmp_path):
    entry = '''<g class="floor" data-level="1"><rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <line class="door" x1="2" y1="8" x2="3" y2="8" data-name="入口"/></g>'''
    parts, _ = _shell(_load(tmp_path, _svg(entry)))
    assert _box_of(parts, "door_L1O1") == (2, 3, 8.03, 8.07, 0, 2.1)               # 只通向室外：闭合门扇
    assert _box_of(parts, "shell_door_L1O1_threshold_0") == (2, 3, 8.0, 8.1, -0.1, 0)  # 门扇脚下也要有地面（墙的占位上）
    wide = F1.replace('width="6" height="8"/>', 'width="5.8" height="8"/>', 1)     # 客厅窄 0.2 → 墙缝 0.4
    parts, _ = _shell(_load(tmp_path, _svg(wide)))
    thr = [p for p in parts if p["kind"] == "threshold" and p["level"] == 1]       # 一层这扇门：墙缝 0.4，整条补齐（二层那扇另算）
    assert len(thr) == 1 and _box_of(parts, thr[0]["name"]) == (5.8, 6.2, 3, 4, -0.1, 0) and thr[0]["room"] == "S1"


def test_shell_open_ground(tmp_path):
    body = '<g class="floor" data-level="1"><polygon class="room open" data-kind="open" data-spot="B" points="8,0 20,0 20,8 8,8"/></g>'
    parts, _ = _shell(_load(tmp_path, _svg(body)))
    p = [p for p in parts if p["kind"] == "ground"]
    assert len(parts) == 1 and _box_of(parts, "shell_B_ground") == (8 - 40, 20 + 40, -40, 8 + 40, -0.1, 0)


def test_shell_door_is_closed_unless_data_open(tmp_path):
    """门默认闭合：门外是室内、是室外场地、什么都没有，都放一扇门扇；写了 data-open 才是通道。"""
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <line class="door" x1="2" y1="8" x2="3" y2="8"/>
      <polygon class="room open" data-kind="open" data-spot="B" points="0,9.5 6,9.5 6,14 0,14"/></g>'''
    parts, ops = _shell(_load(tmp_path, _svg(body)))
    assert len([p for p in parts if p["kind"] == "door"]) == 1 and len([p for p in parts if p["kind"] == "ground"]) == 1
    assert ops[0]["open"] is False
    opened = _load(tmp_path, _svg(body.replace('<line class="door" ', '<line class="door" data-open="1" ')))
    parts, ops = _shell(opened)
    assert not [p for p in parts if p["kind"] == "door"] and ops[0]["open"] is True      # 通道：不放门扇
    alone = body.split('<polygon')[0] + "</g>"
    parts, _ = _shell(_load(tmp_path, _svg(alone)))
    assert _box_of(parts, "door_L1O1") == (2, 3, 8.03, 8.07, 0, 2.1)
    iron = alone.replace('<line class="door" ', '<line class="door" data-panel="#7c8794:金属" ')
    parts, _ = _shell(_load(tmp_path, _svg(iron)))
    assert [p for p in parts if p["kind"] == "door"][0]["color"] == "#7c8794"          # data-panel 只管门扇的颜色材质
    both = _load(tmp_path, _svg(iron.replace('data-panel="#7c8794:金属" ', 'data-panel="#7c8794:金属" data-open="1" ')))
    parts, _ = _shell(both)
    assert not [p for p in parts if p["kind"] == "door"] and any(w.startswith("W13") and "data-open" in w for w in both.warnings)


def test_shell_l_shaped_room(tmp_path):
    body = '<g class="floor" data-level="1"><polygon class="room" data-spot="A" points="0,0 4,0 4,2 2,2 2,4 0,4"/></g>'
    parts, _ = _shell(_load(tmp_path, _svg(body)))
    fl = sorted((p["x0"], p["x1"], p["y0"], p["y1"]) for p in parts if p["kind"] == "floor")
    assert fl == [(0, 2, 0, 4), (2, 4, 0, 2)]
    assert len([p for p in parts if p["kind"] == "wall"]) == 6


def test_styled_svg_view_box_and_json(tmp_path):
    plan = _load(tmp_path, _svg(F1))
    s = P.styled_svg(plan, here="S2")
    assert s.count("<polygon") == len(plan.rooms) == 5
    assert 'class="room here"' in s                               # data-spot=S2 的房间红框
    assert 'class="room stair"' in s
    assert s.count('<line class="door"') == 2 and s.count('<line class="window"') == 1
    assert s.count("2F · 层高 2.8 m") == 1 and "1F · 层高 3 m" in s  # 多层：每层左上写层号
    assert "<script" not in s and "<style>" in s                   # 自带样式、不带脚本
    vb = P.view_box(plan)
    assert vb[0] <= 0.5 and vb[1] <= 0.5 and vb[0] + vb[2] >= 29.5 and vb[1] + vb[3] >= 8.5   # 留 1 m 边包住全部
    assert plan.to_json()["view_box"] == list(vb) and len(plan.to_json()["rooms"][0]["bbox"]) == 4
    p = tmp_path / "loc.svg"
    vb2 = P.fit_view_box(p, plan)                                 # 只动 viewBox，别处一字不碰
    t = p.read_text(encoding="utf-8")
    assert f'viewBox="{vb2}"' in t and "overlay" in t
    assert P.fit_view_box(p, plan) == vb2 and p.read_text(encoding="utf-8") == t


def test_cli_json_and_styled_to_stdout(tmp_path, capsys):
    p = tmp_path / "loc.svg"
    p.write_text(_svg(F1), encoding="utf-8")
    assert P.main([str(p), "--json", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["rooms"][0]["key"] == "S1"   # stdout 只有 JSON
    assert P.main([str(p), "--styled-svg", "-", "--here", "S3"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("<svg") and out.rstrip().endswith("</svg>") and 'class="room here"' in out


# ── 分区（开放场景：场地 + 分区）──
Z1 = '''
  <g id="plan">
    <g class="floor" data-level="1" data-height="6">
      <rect id="site" class="room open" data-kind="open" data-spot="P1" data-name="游乐园" x="0" y="0" width="40" height="40"/>
      <rect id="z_plaza" class="zone" data-type="plaza" data-name="入园广场" x="2" y="2" width="20" height="10"/>
      <circle id="z_ride" class="zone" data-type="ride" data-name="旋转木马" data-h="3.6" data-spot="P1" cx="10" cy="25" r="4"/>
      <rect id="z_booth" class="zone" data-type="booth" data-name="售票亭" x="30" y="30" width="5" height="4"/>
      <rect id="z_out" class="zone" data-type="parking" data-name="停车场" x="38" y="2" width="6" height="6"/>
      <polyline id="z_track" class="zone" data-type="track" data-name="过山车轨道" points="2,38 38,38 38,30 2,30 2,38"/>
      <rect id="z_gate" class="zone" data-type="gate" data-name="入园闸机" data-h="1.2" x="24" y="0.2" width="8" height="0.8"/>
    </g>
  </g>'''

Z1_CLEAN = (Z1.replace(' x="38" y="2" width="6" height="6"', ' x="30" y="2" width="6" height="6"')
               .replace('data-name="售票亭" x', 'data-name="售票亭" data-h="3.2" x'))


def test_zones_parse_and_lint(tmp_path):
    plan = _load(tmp_path, _svg(Z1), open_shell=True)
    assert len(plan.zones) == 6 and plan.zones[1].shape == "circle" and len(plan.zones[1].poly) == P.CIRCLE_SEG
    z = {x.name: x for x in plan.zones}
    assert z["旋转木马"].center == (10, -25) and z["旋转木马"].h == 3.6 and z["旋转木马"].spot == "P1"      # 图纸 y 翻成地面 z；归场地的 Spot 刻画
    assert not z["旋转木马"].mass                                                               # 归 Spot 刻画的分区不出体块，哪怕写了 data-h
    assert z["入园广场"].h is None and z["入园广场"].floor == P.ZONE_SPEC["plaza"] and z["过山车轨道"].area == 0
    assert z["售票亭"].h == 3.0 and z["售票亭"].mass and any(w.startswith("W13") and "售票亭" in w for w in plan.warnings)   # 只占位的：有体块的类型没写 data-h
    assert any(w.startswith("W20") and "停车场" in w for w in plan.warnings)                            # 出红线
    assert not _has(plan, "W21") and not _has(plan, "W22") and not _has(plan, "W16")
    names = [x["name"] for x in plan.to_json()["zones"]]
    mass = [x["mass"] for x in plan.to_json()["zones"]]
    assert names == ["入园广场", "旋转木马", "售票亭", "停车场", "过山车轨道", "入园闸机"] and mass == [False, False, True, False, False, True]
    assert plan.zones[5].type == "gate" and plan.zones[5].h == 1.2
    clean = _load(tmp_path, _svg(Z1_CLEAN), open_shell=True)
    assert not clean.warnings, clean.warnings


def test_zones_overlap_spot_clash_no_site(tmp_path):
    p = _load(tmp_path, _svg(Z1_CLEAN.replace('cx="10" cy="25" r="4"', 'cx="31" cy="31" r="4"').replace('data-h="3.6" data-spot="P1"', 'data-h="3.6"')))
    assert any(w.startswith("W21") and "旋转木马" in w and "售票亭" in w for w in p.warnings)   # 两块体块相压
    p = _load(tmp_path, _svg(Z1_CLEAN.replace('data-name="售票亭" data-h="3.2"', 'data-name="售票亭" data-spot="NOPE" data-h="3.2"')))
    assert any(w.startswith("W22") and "NOPE" in w for w in p.warnings)                     # 归属写了一个图上没有的 Spot
    p = _load(tmp_path, _svg('<g id="plan"><rect class="zone" data-type="plaza" data-name="广场" x="0" y="0" width="5" height="5"/></g>',
                             floors=False))
    assert any(w.startswith("W20") and "没有场地" in w for w in p.warnings)
    p = _load(tmp_path, _svg(Z1_CLEAN.replace('data-type="track" data-name="过山车轨道" points', 'data-type="plaza" data-name="过山车轨道" points')
                             .replace('<circle id="z_ride" class="zone" data-type="ride"', '<ellipse id="z_ride" class="zone" data-type="ride"')))
    assert len(p.zones) == 5 and any(w.startswith("W12") for w in p.warnings) and any("polyline" in w for w in p.warnings)


def test_zone_parts_styled_png(tmp_path):
    import re
    plan = _load(tmp_path, _svg(Z1_CLEAN))
    parts, _ = P.shell_parts(plan)
    by = {p["name"]: p for p in parts}
    g, ride, booth = by["zone_z_plaza_0"], by["zone_z_ride"], by["zone_z_booth_0"]
    assert g["kind"] == "zone_ground" and abs(g["z1"] - g["z0"] - P.ZONE_T) < 1e-9 and (g["y0"], g["y1"]) == (2.0, 12.0)                            # Blender y = 图纸 y
    assert ride["kind"] == "zone_ground" and ride["shape"] == "cylinder" and (ride["r"], ride["cx"], ride["cy"]) == (4, 10, 25)
    assert abs(ride["z1"] - ride["z0"] - P.ZONE_T) < 1e-9                                  # 归 Spot 刻画：只铺地面色，不出体块
    assert booth["kind"] == "zone_mass" and booth["z1"] == 3.2 and booth["room"] == "site"
    assert not any(n.startswith("zone_z_track") for n in by)
    plain = _load(tmp_path, _svg(Z1_CLEAN.replace('data-h="3.6" data-spot="P1"', 'data-h="3.6"')))
    mass = {p["name"]: p for p in P.shell_parts(plain)[0]}["zone_z_ride"]
    assert mass["kind"] == "zone_mass" and (mass["z0"], mass["z1"]) == (0.0, 3.6)           # 没人刻画的圆分区才出圆柱体块
    s = P.styled_svg(plan)
    assert 'class="zone plaza"' in s and 'class="zone ride spot"' in s and 'class="zone booth mass"' in s
    assert '<polyline class="track"' in s and "图例" in s
    assert "游乐园</text>" in s and "⌀ 8 m" in s and "20 × 10 m" in s and "6 × 6 m" in s and "· 高 3.6 m" not in s
    assert "⌀ 8 m · 高 3.6 m" in P.styled_svg(plain)                                        # 体块的高度写在尺寸行里
    assert 'class="zone ride spot here"' in P.styled_svg(plan, here="P1")              # 场地的 Spot 卡：归它刻画的分区都红框
    assert 'style="font-size:0.50px;text-anchor:middle" x="28.000" y="0.000">入园闸机' in s   # 细长横条：名字放到形状上方
    assert '<text class="zt" x="18.094" y="36.539">过山车轨道</text>' in s        # 轨道名：最长段旁、朝内侧偏开，不压线
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', s).group(1).split()]
    assert vb[2] == pytest.approx(P.view_box(plan)[2] + P.LEGEND_W)                     # 图例栏在场地右侧，不压任何东西
    assert '<g class="legend">' not in P.styled_svg(_load(tmp_path, _svg(F1)))            # 没有分区就没有图例
    out = tmp_path / "z.png"
    P.draw_plan(plan, str(out))
    assert out.exists()


# ── 建筑外观件 ──
def _facade(plan):
    return P.facade_parts(plan, P.shell_parts(plan)[1])


def _union(parts, name):
    """同名长方体的整体包围盒（一件外观件由几个长方体组成）。"""
    hit = [p for p in parts if p["name"] == name]
    assert hit, name
    return tuple(round(f(p[k] for p in hit), 6) for f, k in
                 ((min, "x0"), (max, "x1"), (min, "y0"), (max, "y1"), (min, "z0"), (max, "z1")))


def test_facade_walls_only_on_the_outside(tmp_path):
    """外墙外皮贴在露在建筑外面的墙上、带着门窗洞；两间之间的墙不出；屋面板只铺在最高一层。"""
    parts = _facade(_load(tmp_path, _svg(F1)))
    assert {p["kind"] for p in parts} == {"facade"} and all(p["mat"] and p["pname"] for p in parts)
    wall = [p for p in parts if p["facade"] == "wall"]
    assert {p["name"] for p in wall} == {"facade_wall_L1", "facade_wall_L2"} and {p["pname"] for p in wall} == {"外墙"}
    assert _union(parts, "facade_wall_L1") == (-0.12, 15.32, -0.12, 8.12, -0.1, 3.0)       # 一层：客厅、门厅、楼梯间一圈
    east = lambda p, x: p["level"] == 1 and p["x0"] < x + 0.02 and p["x1"] > x                     # 压在这面南北走向的墙上
    assert not [p for p in wall if east(p, 6.1) and p["y0"] >= -0.001 and p["y1"] <= 8.001]         # 客厅与门厅之间不出
    assert not [p for p in wall if east(p, 12.1) and p["y0"] >= 4.999 and p["y1"] <= 8.001]         # 门厅与楼梯间之间不出
    assert [p for p in wall if east(p, 12.1) and p["y0"] >= -0.001 and p["y1"] <= 5.001]            # 门厅东墙露在外面的那半截照样出
    assert not [p for p in wall if p["level"] == 1 and p["y1"] <= 0 and p["x0"] <= 1 and p["x1"] >= 3
                and p["z0"] < 0.9 < p["z1"]]                                              # 窗洞处留空
    assert all(p["x0"] < p["x1"] and p["y0"] < p["y1"] and p["z0"] < p["z1"] for p in parts)
    roof = _union(parts, "facade_roof")
    assert roof[:4] == (-0.35, 15.55, -0.35, 8.35) and roof[4] > 5.9                        # 二层天花之上，四周外挑
    assert all(p["level"] == 2 and p["pname"] == "屋檐" for p in parts if p["facade"] == "roof")


def test_facade_window_and_door_fittings(tmp_path):
    body = '''<g class="floor" data-level="1" data-height="3">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <line class="door" x1="2" y1="8" x2="3" y2="8" data-name="入口"/>
      <line class="window" x1="6" y1="2" x2="6" y2="5" data-name="侧窗" data-sill="1" data-height="1.5"/>
      <line class="window" x1="4" y1="8" x2="5" y2="8" data-sill="0.8"/></g>'''
    parts = _facade(_load(tmp_path, _svg(body)))
    names = {p["name"] for p in parts}
    assert {n for n in names if not n.startswith("facade_wall")} == {
        "facade_roof", "facade_stoop_L1O1p", "facade_canopy_L1O1p",                                   # 门：只在外面那一侧
        "facade_glass_L1O2", "facade_frame_L1O2", "facade_sill_L1O2", "facade_glass_L1O3", "facade_frame_L1O3",
        "facade_sill_L1O3"}
    assert _union(parts, "facade_stoop_L1O1p") == (1.75, 3.25, 8.1, 9.0, -0.14, 0)          # 门外平台：顶面与门槛齐
    assert _union(parts, "facade_canopy_L1O1p") == (1.6, 3.4, 8.1, 9.2, 2.41, 2.49)         # 雨棚：门洞上方 0.31 m
    assert _union(parts, "facade_glass_L1O2") == (6.03, 6.07, 2, 5, 1.0, 2.5)               # 侧窗：玻璃面在墙厚中间
    assert _union(parts, "facade_frame_L1O2") == (5.985, 6.115, 2, 5, 1.0, 2.5)
    mullions = sorted((round(p["y0"], 6), round(p["y1"], 6)) for p in parts if p["name"] == "facade_frame_L1O2"
                      and abs(p["y1"] - p["y0"] - 0.05) < 1e-6)
    assert mullions == [(2.975, 3.025), (3.975, 4.025)]                                      # 3 m 宽的窗：两根竖梃
    assert _union(parts, "facade_sill_L1O2") == (5.92, 6.18, 1.94, 5.06, 0.95, 1.0)               # 窗台：比墙厚两侧各挑 0.08
    assert {p["pname"] for p in parts if p["name"].endswith(("L1O2", "L1O3")) and "wall" not in p["name"]} == {"侧窗", "窗"}
    assert not [p for p in parts if p["name"] == "facade_frame_L1O3" and abs(p["y1"] - p["y0"] - 0.05) < 1e-6]   # 1 m 宽的窗没有竖梃


def test_facade_skips_openings_inside_the_building(tmp_path):
    """两间之间的门窗不出玻璃、窗台、平台与雨棚。"""
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" data-spot="B" x="6.2" y="0" width="6" height="8"/>
      <line class="window" x1="6" y1="2" x2="6.2" y2="5"/>
      <line class="door" x1="6" y1="5.5" x2="6.2" y2="6.5"/></g>'''
    parts = _facade(_load(tmp_path, _svg(body)))
    assert {p["facade"] for p in parts} == {"wall", "roof"}
    assert _union(parts, "facade_wall_L1") == (-0.12, 12.32, -0.12, 8.12, -0.1, 2.6)


def test_facade_wall_of_a_partly_buried_side(tmp_path):
    """一面墙只有半截挨着别的房间：露出来的那半截照常出外皮。"""
    body = '''<g class="floor" data-level="1">
      <rect class="room" data-spot="A" x="0" y="0" width="6" height="8"/>
      <rect class="room" data-spot="B" x="6.2" y="0" width="3" height="4"/></g>'''
    parts = _facade(_load(tmp_path, _svg(body)))
    east = [p for p in parts if p["facade"] == "wall" and abs(p["x0"] - 6.1) < 1e-6 and abs(p["x1"] - 6.12) < 1e-6]
    assert sorted((p["y0"], p["y1"]) for p in east) == [(4.0, 8.1)]

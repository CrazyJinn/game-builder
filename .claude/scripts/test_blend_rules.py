"""test_blend_rules.py — blend_rules.py 单测（纯逻辑，不进 Blender、不连图库）。

覆盖：材质词族匹配、带洞墙的分段、九宫格、投影与视锥剔除、对话线、色块对照、坐具与桌台的读数行、界面区的形状与叠加图、
文件放在哪。
"""

from __future__ import annotations

import math
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blend_rules as R  # noqa: E402


# ── 材质 ──
def test_family_longest_first():
    assert R.family("") == "默认"
    assert R.family(None) == "默认"
    assert R.family("不锈钢") == "金属"
    assert R.family("镜面玻璃") == "镜面"          # 长词优先，不被「玻璃」抢走
    assert R.family("玻璃屏") == "玻璃"
    assert R.family("金属镀铬") == "镀铬"
    assert R.family("原木茅草") == "原木"
    assert R.family("亚克力灯板") == "塑"
    assert R.family("花岗岩") == "石"
    assert R.family("陶盆绿植") == "瓷"
    assert R.family("芦苇") == "毯"
    assert R.family("不存在的材质") is None
    assert all(fam in R.MATERIALS for fam in dict(R._WORDS).values())


# ── 墙与房间 ──
def test_wall_segments_no_opening():
    assert R.wall_segments(0.0, 4.0, 2.6, []) == [(0.0, 4.0, 0.0, 2.6)]


def test_wall_segments_door_and_window():
    door = [(1.0, 1.9, 0.0, 1.95)]
    assert R.wall_segments(0.0, 4.0, 2.6, door) == [(0.0, 1.0, 0.0, 2.6), (1.0, 1.9, 1.95, 2.6), (1.9, 4.0, 0.0, 2.6)]
    window = [(1.0, 2.2, 0.9, 2.1)]
    assert R.wall_segments(0.0, 4.0, 2.6, window) == [
        (0.0, 1.0, 0.0, 2.6), (1.0, 2.2, 0.0, 0.9), (1.0, 2.2, 2.1, 2.6), (2.2, 4.0, 0.0, 2.6)]


def test_wall_segments_sorted_clipped_and_area_kept():
    ops = [(2.5, 3.2, 0.9, 2.1), (0.4, 1.4, 0.0, 2.0), (3.8, 5.0, 0.9, 2.1)]   # 乱序、最后一个伸出墙外
    segs = R.wall_segments(0.0, 4.0, 2.6, ops)
    assert segs == [(0.0, 0.4, 0.0, 2.6), (0.4, 1.4, 2.0, 2.6), (1.4, 2.5, 0.0, 2.6), (2.5, 3.2, 0.0, 0.9),
                    (2.5, 3.2, 2.1, 2.6), (3.2, 3.8, 0.0, 2.6), (3.8, 4.0, 0.0, 0.9), (3.8, 4.0, 2.1, 2.6)]
    wall = sum((b - a) * (z1 - z0) for a, b, z0, z1 in segs)
    holes = sum((min(b, 4.0) - a) * (y1 - y0) for a, b, y0, y1 in ops)
    assert wall + holes == pytest.approx(4.0 * 2.6)


# ── 九宫格与色块对照 ──
def test_pos_word():
    assert R.pos_word([0, 0, 10, 10]) == "左上"
    assert R.pos_word([45, 45, 10, 10]) == "中中"
    assert R.pos_word([90, 90, 10, 10]) == "右下"
    assert R.pos_word([28, 0, 10, 10]) == "左上" and R.pos_word([29, 0, 10, 10]) == "中上"


def test_mapping_line_filters_and_dedups():
    res = {"info": {"items": [
        {"kind": "prop", "name": "椅子", "bbox": [50, 60, 10, 10], "area": 3.0},
        {"kind": "prop", "name": "椅子", "bbox": [52, 64, 6, 6], "area": 1.0},      # 同名只写一次
        {"kind": "prop", "name": "门缝里的柜子", "bbox": [80, 60, 2, 2], "area": 0.1},   # 露出太少，不列
        {"kind": "far", "name": "深夜窗外", "bbox": [0, 0, 40, 40], "area": 9.0},   # 剪影卡不列
        {"kind": "prop", "name": "单人床", "bbox": [5, 70, 20, 20], "area": 4.0},
    ], "openings": [{"name": "卧室旧窗", "bbox": [20, 20, 30, 30]}, {"name": "画外的门", "bbox": None}]}}
    line = R.mapping_line(res)
    assert line.startswith("参考图是色块布局图，各色块是什么（位置按画面方向）：")
    assert "左下：单人床" in line and "中中：卧室旧窗、椅子" in line and "中下：椅子" in line
    assert "柜子" not in line and "窗外" not in line and "画外的门" not in line
    assert R.mapping_line({"info": {}}) == ""


def test_mapping_line_lists_facade_of_outdoor_cameras():
    """室外机位：进画面的建筑外观件也进色块对照，后面跟一句建筑的概况。"""
    facade = [{"name": "外墙", "bbox": [20, 30, 60, 40], "area": 30.0, "level": 1},
              {"name": "屋檐", "bbox": [30, 5, 40, 8], "area": 5.0, "level": 2},
              {"name": "起居厅窗", "bbox": [40, 20, 10, 12], "area": 2.0, "level": 2},
              {"name": "被树挡住的窗", "bbox": [70, 20, 10, 12], "area": 0.0, "level": 2},      # 整个被前景挡住：不列
              {"name": "画外的外墙", "bbox": None, "level": 1}]
    res = {"info": {"items": [{"kind": "prop", "name": "门柱", "bbox": [80, 60, 10, 10], "area": 3.0}], "openings": [],
                    "facade": facade}}
    line = R.mapping_line(res)
    assert "中上：屋檐、起居厅窗；中中：外墙；右中：门柱。" in line
    assert "挡住" not in line and "画外" not in line
    assert line.endswith("参考图里的外墙、屋檐和窗是这栋 2 层建筑的外立面，平屋顶。\n")
    single = {"info": {"items": [], "facade": facade[:1]}}
    assert R.mapping_line(single) == "参考图是色块布局图，各色块是什么（位置按画面方向）：中中：外墙。\n" \
        "参考图里的外墙、屋檐和窗是这栋单层建筑的外立面，平屋顶。\n"
    assert "外立面" not in R.mapping_line({"info": {"items": [{"kind": "prop", "name": "床", "bbox": [40, 50, 10, 10], "area": 3.0}]}})


def test_high_viewpoint_band():
    """高视点是第四档，比站姿高。"""
    assert R.VIEWPOINTS["standing"][2] < R.VIEWPOINTS["high"][1] <= 3.0 <= R.VIEWPOINTS["high"][2]


# ── 投影（Blender 系：x、y、z 向上；朝 -y 看时右手边是 -x）──
def test_cam_look_basis_and_bbox():
    cam = R.Cam.look((0, 3, 1.6), (0, 0, 1.6), 60)
    assert cam.f == (0, -1, 0) and cam.r == (-1, 0, 0) and cam.u == (0, 0, 1)
    assert cam.basis((0, 0, 1.6)) == (3, 0, 0)
    assert cam.bbox([(0, 0, 1.6)]) == [50, 50, 0, 0]
    right = cam.bbox([(-1, 0, 1.6)])
    assert right[0] > 50 and right[0] + right[2] <= 100
    up = cam.bbox([(0, 0, 2.6)])
    assert up[1] < 50                                        # y 从顶往下量
    quad = [(dx, 0, 1.6 + dz) for dx in (-1, 1) for dz in (-1, 1)]      # 3 m 外 2 × 2 的立面
    assert cam.bbox(quad) == [31, 21, 38, 58]
    assert cam.bbox(corners_of((0, 0, 1.6), (2, 2, 2))) == [21, 7, 58, 87]   # 立方体：近处的角撑大投影框
    assert cam.ray_dir(50, 50) == pytest.approx(cam.f)
    assert sum(a * b for a, b in zip(cam.ray_dir(100, 50), cam.r)) > 0
    assert sum(a * b for a, b in zip(cam.ray_dir(50, 0), cam.u)) > 0
    assert cam.angle((-2, 0, 1.6)) == pytest.approx(math.degrees(math.atan2(2, 3)))
    assert cam.angle((2, 0, 1.6)) < 0
    assert cam.half_h == pytest.approx(math.degrees(math.atan(cam.thh)))


def test_cam_culled():
    cam = R.Cam.look((0, 3, 1.6), (0, 0, 1.6), 60)

    def cube(c, s=0.2):
        return corners_of(c, (2 * s, 2 * s, 2 * s))

    assert not cam.culled(cube((0, 0, 1.6)))
    assert cam.culled(cube((0, 6, 1.6)))                     # 相机身后
    assert cam.culled(cube((0, -100, 1.6)))                  # 远于 FAR
    assert cam.culled(cube((60, 0, 1.6))) and cam.culled(cube((0, 0, 60))) and cam.culled(cube((0, -60, 1.6)))
    assert cam.bbox(cube((0, 3, 1.6))) == [0, 0, 100, 100]   # 跨到相机身后按整幅算


def test_cam_far_limit_opens_for_outdoor_cameras():
    """视锥的远限：缺省 60 m，一公里外的对岸整体算画外；室外机位把远限放到 FAR_OPEN，对岸进得了读数、进色块对照。"""
    cam = R.Cam.look((0, 0, 1.6), (0, -1, 1.6), 60)
    bank = corners_of((0, -1300, 50), (600, 40, 160))
    assert cam.far == R.FAR and cam.culled(bank)
    cam.far = R.FAR_OPEN
    assert not cam.culled(bank) and cam.culled(corners_of((0, -5000, 50), (40, 40, 160)))
    assert R.Cam.look((0, 0, 1.6), (0, -1, 1.6), 60, far=R.FAR_OPEN).far == R.FAR_OPEN
    assert R.CLIP_FAR_OPEN >= R.FAR_OPEN and R.CLIP_NEAR < R.CLIP_NEAR_OPEN < 1.0 and R.CLIP_FAR > R.FAR


def corners_of(c, s):
    return [(c[0] + dx * s[0] / 2, c[1] + dy * s[1] / 2, c[2] + dz * s[2] / 2)
            for dx in (-1, 1) for dy in (-1, 1) for dz in (-1, 1)]


def test_horizon_and_pitch_max():
    assert R.horizon_pct(0, 60) == pytest.approx(50)
    assert R.pitch_max(50) == pytest.approx(15)             # 视场 50° 时俯仰的上限起作用
    assert R.horizon_pct(R.pitch_max(40), 40) == pytest.approx(20)   # 视场 40° 时视平线的下限起作用
    assert R.pitch_max(40) < 15 == R.pitch_max(75)          # 视场再宽，俯仰也至多 15°
    assert R.horizon_pct(R.pitch_max(75), 75) >= 20


# ── 对话线 ──
def test_behind_dialogue():
    assert R.behind_dialogue([10, 77, 20, 20])
    assert not R.behind_dialogue([10, 76, 20, 20])
    assert not R.behind_dialogue([10, 70, 20, 20])


def test_dialogue_hits_merges_same_name_parts():
    items = [
        {"kind": "prop", "name": "电竞椅", "bbox": [40, 60, 10, 14], "area": 2.0},      # 靠背露在对话线以上
        {"kind": "prop", "name": "电竞椅", "bbox": [42, 80, 6, 15], "area": 1.0},      # 底座在对话框后面
        {"kind": "prop", "name": "床头小板凳", "bbox": [56, 79, 10, 20], "area": 1.0},
        {"kind": "prop", "name": "门缝里的柜子", "bbox": [80, 80, 2, 2], "area": 0.1},  # 不进提示词
        {"kind": "far", "name": "深夜窗外", "bbox": [0, 80, 40, 20], "area": 5.0},
    ]
    assert R.dialogue_hits(items) == ["床头小板凳"]


# ── 坐具与桌台的读数行 ──
def test_seating_summary_merges_same_name_parts():
    """同名的部件并成一样：材质词去重、件数按件的键数、露出面积相加；露出面积大的在前，一样大按名字。"""
    parts = [
        ("铁脚皮面椅", "皮革", ("铁脚皮面椅", "a"), 2.0),        # 第一把：座面
        ("铁脚皮面椅", "皮革", ("铁脚皮面椅", "a"), 1.0),        # 第一把：靠背
        ("铁脚皮面椅", "金属", ("铁脚皮面椅", "a"), 0.4),        # 第一把：腿
        ("铁脚皮面椅", "皮革", ("铁脚皮面椅", "b"), 2.0),        # 第二把（另一件）
        ("吧台高脚凳", "皮革", ("吧台高脚凳", "c"), 3.0),
        ("床头小板凳", "", ("床头小板凳", "d"), 3.0),            # 没写材质词
    ]
    assert R.seating_summary(parts) == [
        {"name": "铁脚皮面椅", "materials": ["皮革", "金属"], "count": 2, "area": 5.4},
        {"name": "吧台高脚凳", "materials": ["皮革"], "count": 1, "area": 3.0},
        {"name": "床头小板凳", "materials": ["未写材质"], "count": 1, "area": 3.0},
    ]
    assert R.seating_summary([]) == []


def test_seating_line_names_materials_and_count():
    """「CHECK_ 坐具桌台」行：每样一项，名字带材质词与件数；顺序照汇总给的；没有就不打。"""
    seating = R.seating_summary([("铁脚皮面椅", "皮革", ("铁脚皮面椅", "a"), 2.0), ("铁脚皮面椅", "金属", ("铁脚皮面椅", "a"), 0.4),
                                 ("吧台高脚凳", "皮革", ("吧台高脚凳", "c"), 1.0)])
    assert R.seating_line(seating) == "铁脚皮面椅[皮革/金属]×1 吧台高脚凳[皮革]×1"
    assert R.seating_line([]) == "" and R.seating_line(None) == ""


def test_seating_words_pick_seating_and_tables_only():
    """点名范围：椅子、凳子、桌子、茶几、沙发、卡座、吧台、前台这些算；名字里只有「台」字的台灯、台阶、窗台不算，
    带着这些词却是挂在上面的东西的也不算：吧台吊灯、邻桌排烟罩、吧台酒架。"""
    assert all(R.is_seating(n) for n in ("电竞椅", "木靠背椅", "红塑料方凳", "散台圆桌", "茶几", "卡座沙发", "吧台台体", "理发椅一",
                                         "收银台", "镜台连桌", "邻桌木椅", "四人桌木椅", "窗边卡座"))
    assert not any(R.is_seating(n) for n in ("台灯", "台阶", "窗台", "酒架灯带", "床头柜", "窗帘", "插座", "舞台", "吧台吊灯",
                                             "邻桌排烟罩", "卡座排烟罩", "吧台酒架", "餐桌价目牌"))


# ── 界面区 ──
def test_slot_shapes_1536():
    s = R.slot_shapes(1536, 1024)
    t = 3
    assert s[-2] == (0, 784, 1536, 1024, "ff4fd8", 0.22)                 # 对话框盖住底部 240 px
    assert s[-1] == (0, 784 - t, 1536, 784 + t, "ff4fd8", 0.85)
    cyan = [r for r in s if r[4] == "39d0ff"]
    thick = [r for r in cyan if r[2] - r[0] == 2 * t]                    # 中位大小立绘的竖线：三槽各两条
    assert len(cyan) == 18 and len(thick) == 6
    xs = sorted(r[0] + t for r in thick)
    assert xs[0] == 154 and xs[-1] == 1382                               # 左槽左缘在画宽 10%，右槽右缘在 90%
    assert xs[2] + 372 == xs[3]                                          # 中槽居中
    assert all(r[1] == 293 and r[3] == 784 for r in thick)               # 顶边 293，侧边画到对话框顶边为止
    assert all(0 <= r[0] <= r[2] <= 1536 and 0 <= r[1] <= r[3] <= 1024 for r in s)
    thin = [r for r in cyan if r[2] - r[0] == 2]
    assert len(thin) == 6 and all(r[1] == 262 for r in thin)             # 偏大的立绘顶边更高


def test_slot_shapes_scales_with_width():
    s = R.slot_shapes(768, 512)
    assert s[-2] == (0, 392, 768, 512, "ff4fd8", 0.22)
    assert s[-1][2] == 768 and all(0 <= r[3] <= 512 for r in s)


# ── 界面区的叠加图 ──
def test_slot_svg_follows_slot_shapes():
    """dashboard 页面上叠的那张图：形状只出自 slot_shapes，画幅 1536×1024，一段里没有换行与脚本。"""
    svg = R.slot_svg()
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1536 1024" preserveAspectRatio="none" ')
    assert svg.count("<rect ") == len(R.slot_shapes(1536, 1024)) == 20          # 两种大小的立绘各三槽、每槽三条线，加对话框两条
    assert svg.endswith('fill-opacity="0.85"/></svg>') and "\n" not in svg
    assert all(t not in svg for t in ("<script", "javascript:", "<image", "<text"))
    p = subprocess.run([sys.executable, R.__file__, "--slot-svg"], capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0 and p.stdout.strip() == svg                        # dashboard 用子进程取的就是这一段


# ── 文件放在哪 ──
def test_work_dir_sits_beside_the_data_root(tmp_path):
    """工作目录在数据根的上一级下的 .tmp/scene-bg：正式跑是 <项目根>/.tmp/scene-bg/<loc>，试跑跟着数据根走、不碰正式的。"""
    assert R.work_root() == R.default_root().parent / ".tmp" / "scene-bg"
    assert R.work_dir("abc") == R.asset_root() / ".tmp" / "scene-bg" / "abc"
    trial = (tmp_path / "trial" / "07_场景美术").resolve()
    assert R.work_dir("abc", trial) == trial.parent / ".tmp" / "scene-bg" / "abc"
    assert R.check_path("abc", trial) == trial.parent / ".tmp" / "scene-bg" / "abc" / "check.json"   # 读数也在工作目录

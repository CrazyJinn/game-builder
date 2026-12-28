# -*- coding: utf-8 -*-
"""svg_plan —— Location 平面图（<loc>.svg）的解析、报警与预览。

<loc>.svg 是布局的真源：房间、门窗、楼层只在这里写一次，3D 外壳由解析结果生成。纯标准库；预览 PNG 需要 PIL。

手写层（#plan，单位米；图面向上是 +z、向右是 +x，同脚本的地面系）：
  g.floor[data-level, data-height, transform="translate(x, y)"]   一层；各层在图上并排摆开，
                                                                   房间坐标写在本层自己的坐标系里（不含 translate）
    rect.room | polygon.room [data-spot, data-height, data-kind=room|stair|open|corridor]
    text.label                                                  区域名；落点在哪个房间里就归哪个房间
    line.door | line.window [data-sill, data-height, data-name]   门窗，贴在墙上。门默认闭合，放一扇门扇（data-panel 写它的颜色材质）；
      [data-panel, data-open]                                      写了 data-open 的门是通道，不放门扇
    rect.zone | polygon.zone | circle.zone | polyline.zone       分区：室外场地里的功能区域（广场、步道、草坪、售卖亭、游乐设施…），
      [data-name, data-type, data-spot, data-h, data-floor]        见 ZONE_TYPES；data-spot = 这个分区归哪个 Spot 的脚本刻画，
                                                                   不写 = 只占位、不刻画；写了 data-h、并且不归 Spot 刻画的出体块
生成层（#overlay）由脚本重建时覆盖，解析时忽略。
进 3D 时按层叠起来：某层的地面高度 = 下面各层 data-height 之和。分区铺一层地面色，出了体块的出方盒 / 圆柱。

报警只报告、不拦截（lint 的返回值只是字符串清单）。

命令行：`svg_plan.py <loc_hexid 或 svg> [--fit-viewbox] [--json <文件>] [--png <文件>]`——解析并打印报警；--fit-viewbox 把
viewBox 改成刚好包住全部内容；预览图带了 --png 才画（不带 --png 不落盘）。单测：uv run python -m pytest .claude/scripts/test_svg_plan.py -q
"""
from __future__ import annotations

import glob
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from blend_rules import (  # noqa: E402
    DATA_DIRNAME, OPEN_APRON, WALL_T, asset_root, point_in_poly, wall_segments,
)

TOL = 0.30            # 门窗离墙的容差（m）：两间之间的墙缝加墙厚
EPS = 0.01            # 贴着不算重叠的阈值（m）
KINDS = ("room", "stair", "open", "corridor")
KIND_NAMES = {"room": "房间", "stair": "楼梯间", "open": "外景", "corridor": "走廊"}
WALL_SPEC, FLOOR_SPEC, CEIL_SPEC = ("#d8d6d0", "漆"), ("#8a8078", "默认"), ("#e2e0da", "漆")   # (颜色, 材质词)
DOOR_SPEC = ("#6a5a48", "木")      # 闭合门扇的默认（颜色, 材质词）；门默认闭合，写了 data-open 才是通道
CEIL_DROP = 0.01      # 下面还有楼层的房间，天花往下让出的量（m）：不和上层地板的底面打架

# ── 建筑外观件（只给室外机位看）──
FACADE_SKIN = 0.02      # 外墙外皮的厚度（m）
FACADE_EAVE = 0.25      # 屋面板四周挑出墙外皮的距离（m）
FACADE_PROBE = 0.5      # 判定一面墙的外面是不是建筑外面：沿墙每隔这么远取一点（m）
FACADE_SPEC = ("#e6e0d4", "漆")        # 外墙
ROOF_SPEC = ("#57534e", "金属")        # 屋面
FRAME_SPEC = ("#3a3a3c", "金属")       # 窗框
GLASS_SPEC = ("#a9c4d2", "玻璃")       # 窗玻璃
SILL_SPEC = ("#cfcbc2", "石")          # 窗台
STOOP_SPEC = ("#c9c4ba", "石")         # 门外的平台
CANOPY_SPEC = ("#4b4844", "金属")      # 门上的雨棚

# ── 分区（室外场地里的功能区域）──
ZONE_TYPES = ("plaza", "path", "lawn", "parking", "water", "building", "booth", "service", "gate", "ride", "track")
ZONE_NAMES = {"plaza": "广场", "path": "步道", "lawn": "草坪绿化", "parking": "停车场", "water": "水面", "building": "建筑",
              "booth": "售卖亭", "service": "服务设施", "gate": "闸机/出入口", "ride": "游乐设施", "track": "轨道"}
MASS_TYPES = ("building", "booth", "service", "gate", "ride")      # 这些类型不归 Spot 刻画时默认出体块（高度取 data-h，不写按 3 m）
ZONE_FILL = {"plaza": "#efe9dc", "path": "#e3d6bd", "lawn": "#cfe3c4", "parking": "#dcdfe3", "water": "#b9d4e6",
             "building": "#c9b8a8", "booth": "#f4c98a", "service": "#b8d0e6", "gate": "#e6a23c", "ride": "#f0b4c8"}
ZONE_SPEC = {"plaza": ("#c8bca4", "混凝土"), "path": ("#c8bca4", "混凝土"), "lawn": ("#7f8f6f", "草"), "parking": ("#9a9a96", "混凝土"),
             "water": ("#5f8fb0", "水"), "building": ("#d8d6d0", "漆"), "booth": ("#e9dcb8", "布"), "service": ("#cfd8e0", "漆"),
             "gate": ("#d9b25a", "金属"), "ride": ("#e8b7c8", "金属"), "track": ("#c95450", "金属")}     # 进 3D 的默认 (颜色, 材质词)，data-floor 可改
ZONE_T = 0.02         # 平的分区比场地地面高出的量（m）
CIRCLE_SEG = 24


# ── 数据 ──
@dataclass
class Room:
    key: str
    name: str
    level: int
    kind: str
    spot: str | None
    height: float
    poly: list[tuple[float, float]]          # 本层地面系 (x, z)，米，逆时针
    wall: tuple = WALL_SPEC                   # (颜色, 材质词)
    floor: tuple = FLOOR_SPEC
    ceiling: tuple = CEIL_SPEC
    ground: float | None = None               # 室外场地的地面高度（相对本层地面），米

    @property
    def bbox(self):
        xs = [p[0] for p in self.poly]
        zs = [p[1] for p in self.poly]
        return min(xs), max(xs), min(zs), max(zs)

    @property
    def area(self):
        return abs(_area(self.poly))


@dataclass
class Opening:
    key: str
    kind: str                                  # door | window
    name: str
    level: int
    a: tuple[float, float]
    b: tuple[float, float]
    sill: float | None = None
    height: float = 1.3                        # 门 2.1、窗 1.3，除非写 data-height
    panel: tuple | None = None                 # 闭合门扇的 (颜色, 材质词)，不给用默认的木门
    open: bool = False                         # 门写了 data-open：通道，不放门扇


@dataclass
class Zone:
    key: str
    name: str
    type: str                                  # ZONE_TYPES 之一
    level: int
    poly: list[tuple[float, float]]            # 本层地面系 (x, z)，米；圆已离散成多边形，折线按顶点顺序
    spot: str | None = None
    h: float | None = None                     # 平面图上写的体块高度（m）；出不出体块看 mass
    floor: tuple = ("#c8bca4", "混凝土")
    shape: str = "rect"                        # rect | polygon | circle | polyline
    center: tuple = (0.0, 0.0)                 # 圆心（地面系），圆用
    r: float = 0.0

    @property
    def mass(self):
        """出不出体块：写了高度、并且没有 Spot 脚本刻画它。归 Spot 刻画的分区细节在脚本里，再出个体块会把细节盖住。"""
        return self.h is not None and not self.spot

    @property
    def bbox(self):
        xs = [p[0] for p in self.poly]
        zs = [p[1] for p in self.poly]
        return min(xs), max(xs), min(zs), max(zs)

    @property
    def area(self):
        return 0.0 if self.shape == "polyline" else abs(_area(self.poly))


@dataclass
class Floor:
    key: str
    level: int
    height: float
    tx: float
    ty: float
    base: float = 0.0                          # 地面高度（m），解析后回填


@dataclass
class Plan:
    loc: str
    path: Path
    floors: list[Floor] = field(default_factory=list)
    rooms: list[Room] = field(default_factory=list)
    zones: list[Zone] = field(default_factory=list)
    openings: list[Opening] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def floor(self, level):
        for f in self.floors:
            if f.level == level:
                return f
        raise KeyError(f"没有 {level} 层")

    def to_sheet(self, x, z, level):
        """本层地面系 (x, z) → 图纸坐标（米，y 向下）。"""
        f = self.floor(level)
        return x + f.tx, -z + f.ty

    def to_json(self):
        return {
            "loc": self.loc, "warnings": self.warnings, "view_box": list(view_box(self)),
            "floors": [{**f.__dict__} for f in self.floors],
            "rooms": [{**r.__dict__, "poly": [list(p) for p in r.poly], "wall": list(r.wall), "floor": list(r.floor),
                       "ceiling": list(r.ceiling), "base": self.floor(r.level).base, "bbox": list(r.bbox)} for r in self.rooms],
            "openings": [{**o.__dict__, "a": list(o.a), "b": list(o.b), "panel": list(o.panel) if o.panel else None}
                         for o in self.openings],
            "zones": [{**z.__dict__, "poly": [list(p) for p in z.poly], "floor": list(z.floor), "center": list(z.center),
                       "bbox": list(z.bbox), "area": round(z.area, 2), "type_name": ZONE_NAMES.get(z.type, z.type),
                       "mass": z.mass} for z in self.zones],
        }


def view_box(plan, margin=1.0):
    """图纸坐标系的 viewBox (x, y, w, h)：包住所有楼层与门窗，四周留 margin 米。浏览器直接打开 svg 时看到的就是它。"""
    xs, ys = [], []
    for r in plan.rooms:
        x0, x1, z0, z1 = r.bbox
        a, b = plan.to_sheet(x0, z1, r.level), plan.to_sheet(x1, z0, r.level)
        xs += [a[0], b[0]]
        ys += [a[1], b[1]]
    for op in plan.openings:
        for p in (op.a, op.b):
            s = plan.to_sheet(p[0], p[1], op.level)
            xs.append(s[0])
            ys.append(s[1])
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    return (x0 - margin, y0 - margin, x1 - x0 + 2 * margin, y1 - y0 + 2 * margin)


def _opening_label(plan, op, level, x1, y1, x2, y2, rooms, fs=0.28):
    """门窗名标签的位置（图纸坐标，文字居中点 + 基线）。线两侧各试一个位置：竖线左右放、横线上下放，
    取文字框完整落在一间房里（或完整落在所有房子外）的那侧——墙线、门线就不从字中间穿过；两侧都不行用第一侧。"""
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    nx, ny = y1 - y2, x2 - x1
    norm = (nx * nx + ny * ny) ** 0.5 or 1.0
    nx, ny = nx / norm, ny / norm
    w, h = fs * len(op.name) + 0.1, fs + 0.08                 # 文字框：宽按字数估，高 = 字高 + 基线下伸
    cands = []
    if abs(nx) >= abs(ny):                                    # 竖线：左右两侧，离线心 半字高 + 门线半宽
        off = 0.06 + 0.04 + w / 2
        cands = [(mx + off, my + 0.1), (mx - off, my + 0.1)]
    else:                                                     # 横线：下侧 / 上侧
        cands = [(mx, my + 0.06 + 0.04 + h), (mx, my - 0.06 - 0.04 - 0.04)]
    polys = [[plan.to_sheet(*p, level) for p in r.poly] for r in rooms]
    for cx, base in cands:
        pts = [(cx - w / 2, base - fs), (cx + w / 2, base - fs), (cx - w / 2, base + 0.04), (cx + w / 2, base + 0.04),
               (cx, base - fs / 2)]
        inside = [sum(point_in_poly(p, poly) for p in pts) for poly in polys]
        if any(n == len(pts) for n in inside) or not any(inside):
            return cx, base
    return cands[0]


def styled_svg(plan, here=None, margin=1.0):
    """把解析结果重新画成一张人能直接看的独立 svg（不依赖外部样式，浏览器 / dashboard / git 预览里都能开）：
    房间按类型填色、粗线描墙，门棕线、窗蓝线，区域名 + 尺寸标在房间里，每层左上写层号与层高；鼠标悬停给全名。
    here = Spot 的 hexid，对应房间红框高亮。坐标单位仍是米。"""
    from html import escape

    def pt(x, z, level):
        return "%.3f %.3f" % plan.to_sheet(x, z, level)

    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="%s">' % " ".join(f"{v:.3f}".rstrip("0").rstrip(".") or "0" for v in view_box(plan, margin)),
           "  <style>",
           "    .room{fill:#f6f3ec;stroke:#2b2b2b;stroke-width:.05}",
           "    .room.open{fill:#dfeadb}.room.stair{fill:#e9e2f5}.room.corridor{fill:#f1ede4}",
           "    .room.here{stroke:#c0392b;stroke-width:.14}",
           "    .zone{stroke:#6b6b6b;stroke-width:.06}.zone.mass{stroke:#4a4a4a;stroke-width:.1}"
           ".zone.spot{stroke:#7a3b3b;stroke-width:.16}.zone.here{stroke:#c0392b;stroke-width:.16}",
           "    .track{fill:none;stroke:#c95450;stroke-width:.5;stroke-linejoin:round;stroke-linecap:round}",
           "    .door{stroke:#8a5a2b;stroke-width:.12;stroke-linecap:butt}.window{stroke:#2f8fd0;stroke-width:.12}",
           '    text{font-family:"Noto Sans CJK SC","Microsoft YaHei","PingFang SC","WenQuanYi Micro Hei",sans-serif;fill:#111;text-anchor:middle}',
           "    .lbl{font-size:.42px}.dim{font-size:.3px;fill:#444}.op{font-size:.28px;fill:#333}",
           "    .zl{font-size:.9px}.zd{font-size:.6px;fill:#444}.zt{font-size:.7px;fill:#7a2626}",
           "    .ft{font-size:.5px;fill:#333;text-anchor:start}.lg{font-size:.75px;text-anchor:start;fill:#222}",
           "    text{paint-order:stroke;stroke:#fff;stroke-width:.07;stroke-linejoin:round}",   # 字底下垫一圈白，压线也读得清
           "  </style>"]
    if plan.zones:                                               # 图例放场地右侧，不压任何东西
        out[0] = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="%s">' % _fmt_viewbox(plan, margin)
    for f in plan.floors:
        rooms = [r for r in plan.rooms if r.level == f.level]
        zs = [z for z in plan.zones if z.level == f.level]
        if not rooms:
            continue
        x0 = min(r.bbox[0] for r in rooms)
        top = min(plan.to_sheet(r.bbox[0], r.bbox[3], f.level)[1] for r in rooms)
        out.append(f'  <g class="floor" data-level="{f.level}">')
        if len(plan.floors) > 1 or f.base:
            base = f"，地面 {f.base:+g} m" if f.base else ""
            out.append(f'    <text class="ft" x="{pt(x0, 0, f.level).split()[0]}" y="{top - 0.4:.3f}">{f.level}F · 层高 {f.height:g} m{base}</text>')
        for r in sorted(rooms, key=lambda r: r.kind != "open"):       # 室外场地先铺底，房子画在分区之上
            cls = "room" + ("" if r.kind == "room" else " " + r.kind) + (" here" if here and r.spot == here else "")
            info = f"层高 {r.height:g} m" + (f"，地面 {r.ground:+g} m" if r.ground is not None else "")
            out.append(f'    <polygon class="{cls}" points="{" ".join(pt(*p, f.level) for p in r.poly)}">'
                       f'<title>{escape(r.name)} · {escape(info)}</title></polygon>')
            cx, cy = plan.to_sheet((r.bbox[0] + r.bbox[1]) / 2, (r.bbox[2] + r.bbox[3]) / 2, f.level)
            w, d = r.bbox[1] - r.bbox[0], r.bbox[3] - r.bbox[2]
            small = min(w, d) < 1.6
            if r.kind == "open" and zs:                             # 场地名写在左上角，中间留给分区
                out.append(f'    <text class="ft" x="{plan.to_sheet(r.bbox[0], 0, f.level)[0] + 0.3:.3f}" y="{top + 0.5:.3f}">{escape(r.name)}</text>')
                continue
            out.append(f'    <text class="lbl" x="{cx:.3f}" y="{cy - (0.05 if small else 0.12):.3f}">{escape(r.name)}</text>')
            if not small:
                out.append(f'    <text class="dim" x="{cx:.3f}" y="{cy + 0.38:.3f}">{w:g} × {d:g} m · 层高 {r.height:g} m'
                           + (f' · 地面 {r.ground:+g} m' if r.ground is not None else "") + "</text>")
        blockers = []                                              # 体块分区（图纸坐标）：平的分区的文字要避开它们
        for z in zs:
            if z.mass and z.shape != "polyline":
                a, b = plan.to_sheet(z.bbox[0], z.bbox[3], f.level), plan.to_sheet(z.bbox[1], z.bbox[2], f.level)
                blockers.append((a[0], a[1], b[0], b[1]))
        placed = []
        for z in sorted(zs, key=lambda z: (z.mass, z.key)):     # 平的分区在下，体块在上
            cls = "zone " + z.type + (" mass" if z.mass else "") + (" spot" if z.spot else "") + \
                  (" here" if here and z.spot and z.spot == here else "")
            info = f"{ZONE_NAMES[z.type]} · " + ("有体块，高 %g m" % z.h if z.mass else "平的") + (" · 归 Spot 脚本刻画" if z.spot else " · 只占位")
            if z.shape == "polyline":
                out.append(f'    <polyline class="track" points="{" ".join(pt(*p, f.level) for p in z.poly)}">'
                           f'<title>{escape(z.name)} · {escape(info)}</title></polyline>')
                lx, ly = _track_label(plan, z, f.level)
                out.append(f'    <text class="zt" x="{lx:.3f}" y="{ly:.3f}">{escape(z.name)}</text>')
                continue
            out.append(f'    <polygon class="{cls}" points="{" ".join(pt(*p, f.level) for p in z.poly)}" style="fill:{ZONE_FILL[z.type]}">'
                       f'<title>{escape(z.name)} · {escape(info)}</title></polygon>')
            lab = zone_label(plan, z, f.level, blockers + placed)             # 已放好的标签也算挡板：两块步道交叉时名字不叠
            placed.append(lab["box"])
            out.append(f'    <text class="zl" style="font-size:{lab["fs"]:.2f}px;text-anchor:{lab["anchor"]}" x="{lab["x"]:.3f}" y="{lab["y"]:.3f}">'
                       f'{escape(z.name)}</text>')
            if lab["dim"]:
                out.append(f'    <text class="zd" style="font-size:{lab["fs"] * 0.67:.2f}px;text-anchor:{lab["anchor"]}" x="{lab["x"]:.3f}" '
                           f'y="{lab["y"] + lab["fs"] * 0.67 + 0.15:.3f}">{lab["dim"]}</text>')
        for op in plan.openings:
            if op.level != f.level:
                continue
            if op.kind == "window":
                desc = f"窗 · 高 {op.height:g} m，窗台 {op.sill if op.sill is not None else 0:g} m"
            elif op.open:
                desc = f"通道 · 高 {op.height:g} m，无门扇"
            else:
                desc = f"门 · 高 {op.height:g} m，闭合" + ("" if op.panel else "（默认木门扇）")
            (x1, y1), (x2, y2) = plan.to_sheet(op.a[0], op.a[1], f.level), plan.to_sheet(op.b[0], op.b[1], f.level)
            lx, ly = _opening_label(plan, op, f.level, x1, y1, x2, y2, rooms)
            out.append(f'    <line class="{op.kind}" x1="{x1:.3f}" y1="{y1:.3f}" x2="{x2:.3f}" y2="{y2:.3f}">'
                       f'<title>{escape(op.name)} · {escape(desc)}</title></line>')
            # 名称标签放线的一侧：两侧各试一个位置，取文字框完整落在一间房里（或完整落在所有房子外）的那侧，
            # 不让墙线或门线从字中间穿过；竖线左右放，横线上下放
            out.append(f'    <text class="op" x="{lx:.3f}" y="{ly:.3f}">{escape(op.name)}</text>')
        out.append("  </g>")
    if plan.zones:
        out += _legend(plan)
    out.append("</svg>")
    return "\n".join(out) + "\n"


LEGEND_W = 14.0      # 图例栏宽度（米，图纸单位）


def zone_label(plan, z, level, blockers=(), fs_max=0.9):
    """分区文字的位置与字号（图纸坐标）：名字一行，尺寸一行（放得下才给）。
    细长条（闸机、摩天轮薄片）：竖着长就把名字放左侧右对齐，否则放形状上方。其余先试正中，被体块分区挡住就试下沿、上沿等。
    返回 dict(x, y=名字基线, fs=名字字号, anchor, dim=尺寸行文字或 None)。"""
    x0, x1, z0, z1 = z.bbox
    sx0, sy0 = plan.to_sheet(x0, z1, level)
    sx1, sy1 = plan.to_sheet(x1, z0, level)
    w, h = sx1 - sx0, sy1 - sy0
    cx, cy = (sx0 + sx1) / 2, (sy0 + sy1) / 2
    if min(w, h) < 1.5:
        if h >= w:                                                # 竖长条：名字放左侧或右侧（哪边不压体块放哪边），基线对齐中点
            for x, anchor in ((sx0 - 0.2, "end"), (sx1 + 0.2, "start")):
                box = (x - len(z.name) * 0.5 - 0.1, cy - 0.3, x + len(z.name) * 0.5 + 0.1, cy + 0.3)
                if not any(box[0] < b[2] and box[2] > b[0] and box[1] < b[3] and box[3] > b[1] for b in blockers):
                    return dict(x=x, y=cy + 0.17, fs=0.5, anchor=anchor, dim=None, box=(x - len(z.name) * 0.5 - 0.1, cy - 0.3, x + len(z.name) * 0.5 + 0.1, cy + 0.3))
            x = sx0 - 0.2
            return dict(x=x, y=cy + 0.17, fs=0.5, anchor="end", dim=None, box=(x - len(z.name) * 0.5 - 0.1, cy - 0.3, x + len(z.name) * 0.5 + 0.1, cy + 0.3))
        return dict(x=cx, y=sy0 - 0.2, fs=0.5, anchor="middle", dim=None, box=(cx - len(z.name) * 0.25 - 0.1, sy0 - 0.7, cx + len(z.name) * 0.25 + 0.1, sy0))
    fs = max(0.3, min(fs_max, (w - 0.4) / max(1, len(z.name)), h - 0.6))
    size = (f"⌀ {2 * z.r:g} m" if z.shape == "circle" else f"{w:g} × {h:g} m") + (f" · 高 {z.h:g} m" if z.mass else "")
    fs_d = fs * 0.67
    show_dim = h >= 2.2
    if show_dim:                                                  # 尺寸行放不下就整体缩一点字；再放不下就不给尺寸行
        fit = (w - 0.3) / (len(size) * 0.67)
        if fit < fs:
            fs, show_dim = (fit, True) if fit >= 0.45 else (fs, False)
        fs_d = fs * 0.67
    gap = fs_d + 0.15
    bh = fs + 0.1 + (gap if show_dim else 0)
    bw = max(len(z.name) * fs, len(size) * fs_d if show_dim else 0) + 0.2
    cands = [(cx, cy), (cx, sy1 - bh / 2 - 0.25), (cx, sy0 + bh / 2 + 0.25),
             (sx0 + bw / 2 + 0.25, sy1 - bh / 2 - 0.25), (sx1 - bw / 2 - 0.25, sy1 - bh / 2 - 0.25)]
    for x, y in cands:
        box = (x - bw / 2, y - bh / 2, x + bw / 2, y + bh / 2)
        hit = any(box[0] < b[2] + 0.15 and box[2] > b[0] - 0.15 and box[1] < b[3] + 0.15 and box[3] > b[1] - 0.15 for b in blockers)
        if box[0] >= sx0 - 0.1 and box[2] <= sx1 + 0.1 and not hit:
            return dict(x=x, y=y - (gap / 2 if show_dim else 0) + fs / 3, fs=fs, anchor="middle", dim=size if show_dim else None,
                        box=(x - bw / 2, y - bh / 2, x + bw / 2, y + bh / 2))
    x, y = cands[0]
    return dict(x=x, y=y + fs / 3, fs=fs, anchor="middle", dim=size if show_dim else None,
                box=(x - bw / 2, y - bh / 2, x + bw / 2, y + bh / 2))


def _track_label(plan, z, level, fs=0.7):
    """轨道（折线）的名字：放在最长那段的旁边，朝折线围着的内侧偏开，不压线。"""
    pts = [plan.to_sheet(*p, level) for p in z.poly]
    segs = list(zip(pts, pts[1:]))
    a, b = max(segs, key=lambda s: math.dist(*s))
    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    c = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    dx, dy = c[0] - m[0], c[1] - m[1]
    n = math.hypot(dx, dy) or 1.0
    off = len(z.name) * fs / 2 + 0.8
    return m[0] + dx / n * off, m[1] + dy / n * off + fs / 3


def _legend_vb(plan, margin):
    """有分区时 viewBox 右侧多留一栏给图例（图例比场地高时把画布也拉高）：(viewBox, 图例栏左上角 x, y0)。"""
    vb = view_box(plan, margin)
    rows = len({z.type for z in plan.zones}) + 2
    h = max(vb[3], 1.3 + rows * 0.95 + 1.3)
    return (vb[0], vb[1], vb[2] + LEGEND_W, h), vb[0] + vb[2] + 0.8, vb[1]


def _fmt_viewbox(plan, margin=1.0):
    (x, y, w, h), _, _ = _legend_vb(plan, margin)
    return " ".join(f"{v:.3f}".rstrip("0").rstrip(".") or "0" for v in (x, y, w, h))


def _legend(plan):
    """分区图例：图里出现过的类型各一行，再加「粗红边 = 有 Spot」两行说明与一段 10 m 比例尺。"""
    from html import escape
    _, lx, ly = _legend_vb(plan, 1.0)
    types = [t for t in ZONE_TYPES if any(z.type == t for z in plan.zones)]
    rows = [(ZONE_NAMES[t], ZONE_FILL[t] if t != "track" else None,
             "有体块" if any(z.type == t and z.mass for z in plan.zones) else "平的") for t in types]
    rows += [("粗红边 = 归 Spot 脚本刻画", None, "spot"), ("其余分区只占位、不刻画", None, None)]
    h = 1.3 + len(rows) * 0.95 + 1.3
    out = [f'  <g class="legend"><rect x="{lx - 0.4:.3f}" y="{ly:.3f}" width="{LEGEND_W - 0.4:.3f}" height="{h:.3f}" fill="#fff" '
           f'fill-opacity=".92" stroke="#999" stroke-width=".06"/>',
           f'    <text class="lg" x="{lx:.3f}" y="{ly + 0.8:.3f}">图例（1 单位 = 1 m）</text>']
    for i, (name, fill, tag) in enumerate(rows):
        y = ly + 1.7 + i * 0.95
        if tag == "spot":
            out.append(f'    <rect x="{lx:.3f}" y="{y - 0.5:.3f}" width="1.1" height="0.7" fill="#fff" stroke="#7a3b3b" stroke-width=".16"/>')
        elif fill is None and tag is not None:
            out.append(f'    <line x1="{lx:.3f}" y1="{y - 0.15:.3f}" x2="{lx + 1.1:.3f}" y2="{y - 0.15:.3f}" stroke="#c95450" stroke-width=".5"/>')
        elif fill is not None:
            out.append(f'    <rect x="{lx:.3f}" y="{y - 0.5:.3f}" width="1.1" height="0.7" fill="{fill}" stroke="#6b6b6b" stroke-width=".06"/>')
        suffix = "" if tag in ("spot", None) or fill is None else f"（{tag}）"
        out.append(f'    <text class="lg" x="{lx + 1.5:.3f}" y="{y:.3f}">{escape(name)}{suffix}</text>')
    y = ly + 1.7 + len(rows) * 0.95 + 0.5                                           # 比例尺：10 m
    out.append(f'    <line x1="{lx:.3f}" y1="{y:.3f}" x2="{lx + 10:.3f}" y2="{y:.3f}" stroke="#222" stroke-width=".08"/>')
    for k in range(11):
        out.append(f'    <line x1="{lx + k:.3f}" y1="{y - 0.2:.3f}" x2="{lx + k:.3f}" y2="{y + (0.2 if k % 5 == 0 else 0.1):.3f}" stroke="#222" stroke-width=".06"/>')
    out.append(f'    <text class="lg" x="{lx + 10.6:.3f}" y="{y + 0.25:.3f}">10 m</text>')
    out.append("  </g>")
    return out


def fit_view_box(path, plan):
    """把 svg 的 viewBox 改成刚好包住全部内容的范围（只动这一个属性，别的一个字节不碰）。"""
    vb = " ".join(f"{v:.3f}".rstrip("0").rstrip(".") or "0" for v in view_box(plan))
    text = Path(path).read_text(encoding="utf-8")
    if re.search(r'\sviewBox="[^"]*"', text[:text.index(">")]):
        new = re.sub(r'viewBox="[^"]*"', f'viewBox="{vb}"', text, count=1)
    else:
        new = re.sub(r"<svg\b", f'<svg viewBox="{vb}"', text, count=1)
    if new != text:
        Path(path).write_text(new, encoding="utf-8")
    return vb


# ── 几何 ──
def _area(poly):
    return 0.5 * sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
                     for i in range(len(poly)))


def _ccw(poly):
    return poly if _area(poly) >= 0 else poly[::-1]


def _pt_seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def boundary_dist(p, poly):
    """点到多边形边界的距离。"""
    return min(_pt_seg_dist(p, poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def point_in(p, poly):
    return point_in_poly(p, poly)


def overlap_depth(a, b):
    """两个凸多边形的重叠深度（分离轴）；贴着（≤ EPS）返回 0。凹多边形按顶点集粗判。"""
    depth = float("inf")
    for poly in (a, b):
        for i in range(len(poly)):
            (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
            nx, ny = y1 - y2, x2 - x1
            n = math.hypot(nx, ny)
            if n == 0:
                continue
            nx, ny = nx / n, ny / n
            pa = [nx * x + ny * y for x, y in a]
            pb = [nx * x + ny * y for x, y in b]
            ov = min(max(pa), max(pb)) - max(min(pa), min(pb))
            if ov <= EPS:
                return 0.0
            depth = min(depth, ov)
    return 0.0 if depth == float("inf") else depth


def rect_poly(x0, x1, z0, z1):
    return [(x0, z0), (x1, z0), (x1, z1), (x0, z1)]


def rect_decompose(poly):
    """横平竖直的多边形 → 竖切成的一排矩形 [(x0, x1, z0, z1)]，地板与天花按它铺。"""
    xs = sorted(set(round(p[0], 6) for p in poly))
    out = []
    for xa, xb in zip(xs, xs[1:]):
        xm = (xa + xb) / 2
        zs = sorted(p[1] + (q[1] - p[1]) * (xm - p[0]) / (q[0] - p[0])
                    for p, q in zip(poly, poly[1:] + poly[:1]) if (p[0] - xm) * (q[0] - xm) < 0)
        for z0, z1 in zip(zs[::2], zs[1::2]):
            if xb - xa > EPS and z1 - z0 > EPS:
                out.append((xa, xb, z0, z1))
    return out


def rectilinear(poly):
    """每条边都平行于 x 轴或 z 轴。"""
    return all(abs(p[0] - q[0]) < EPS or abs(p[1] - q[1]) < EPS for p, q in zip(poly, poly[1:] + poly[:1]))


# ── 解析 ──
def _local(el):
    return el.tag.rsplit("}", 1)[-1]


def _classes(el):
    return set((el.get("class") or "").split())


def _f(el, attr, default, warn, ctx):
    raw = el.get(attr)
    if raw is None or not raw.strip():
        return default
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)", raw)
    if not m:
        warn(f"W13 {ctx}：{attr}={raw!r} 不是数字，按 {default} 处理")
        return default
    return float(m.group(1))


def _flag(el, attr):
    """开关型的 data-* 属性：写了、并且不是 0 / false / no，才算开。"""
    return (el.get(attr) or "").strip().lower() not in ("", "0", "false", "no")


def _decor(el, attr, default, warn, ctx):
    """data-wall / data-floor / data-ceiling："#rrggbb" 或 "#rrggbb:材质词"。"""
    raw = el.get(attr)
    if not raw:
        return default
    color, _, mat = raw.partition(":")
    if not re.match(r"^#[0-9a-fA-F]{6}$", color.strip()):
        warn(f"W13 {ctx}：{attr}={raw!r} 要写成 #rrggbb 或 #rrggbb:材质词，按默认处理")
        return default
    return color.strip().lower(), (mat.strip() or default[1])


def _parse_transform(el, warn, ctx):
    raw = (el.get("transform") or "").strip()
    if not raw:
        return 0.0, 0.0
    m = re.match(r"^translate\(\s*(-?[\d.]+)\s*(?:[,\s]\s*(-?[\d.]+)\s*)?\)$", raw)
    if m:
        return float(m.group(1)), float(m.group(2) or 0.0)
    warn(f"W11 {ctx}：只支持 translate，{raw!r} 被忽略")
    return 0.0, 0.0


def _shape_poly(el):
    """rect / polygon → 图纸坐标（本层、未翻转）；不支持的形状返回 None。"""
    tag = _local(el)
    if tag == "rect":
        x, y = _f(el, "x", 0.0, lambda *_: None, ""), _f(el, "y", 0.0, lambda *_: None, "")
        w, h = _f(el, "width", 0.0, lambda *_: None, ""), _f(el, "height", 0.0, lambda *_: None, "")
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    if tag == "polygon":
        nums = re.findall(r"-?\d+(?:\.\d+)?", el.get("points") or "")
        if len(nums) < 6 or len(nums) % 2:
            return None
        return [(float(nums[i]), float(nums[i + 1])) for i in range(0, len(nums), 2)]
    return None


def _to_plan(poly):
    """图纸坐标（y 向下）→ 地面系 (x, z)，z = -y。"""
    return _ccw([(x, -y) for x, y in poly])


def svg_path(loc):
    """按约定路径找平面图：<项目根>/07_场景美术/<loc>/<loc>.svg。"""
    return asset_root() / DATA_DIRNAME / loc / f"{loc}.svg"


def _zone(el, floor, warn, n):
    """class="zone" 的元素 → Zone。rect / polygon / circle 是占地，polyline 是线状分区（轨道）；data-type 不认识按 plaza 处理。"""
    tag = _local(el)
    ctx = f"{floor.level}F id={el.get('id')}"
    shape, center, r = None, (0.0, 0.0), 0.0
    if tag == "circle":
        cx, cy = _f(el, "cx", 0.0, warn, ctx), _f(el, "cy", 0.0, warn, ctx)
        r = _f(el, "r", 0.0, warn, ctx)
        if r <= 0:
            warn(f"W13 {ctx}：圆的 r={el.get('r')!r} 不是正数，忽略这个分区")
            return None
        shape, center = "circle", (cx, -cy)
        raw = [(cx + r * math.cos(2 * math.pi * i / CIRCLE_SEG), cy + r * math.sin(2 * math.pi * i / CIRCLE_SEG)) for i in range(CIRCLE_SEG)]
        poly = _to_plan(raw)
    elif tag == "polyline":
        nums = re.findall(r"-?\d+(?:\.\d+)?", el.get("points") or "")
        if len(nums) < 4 or len(nums) % 2:
            warn(f"W13 {ctx}：polyline 的 points={el.get('points')!r} 要是偶数个坐标，忽略这个分区")
            return None
        shape = "polyline"
        poly = [(float(nums[i]), -float(nums[i + 1])) for i in range(0, len(nums), 2)]
    else:
        raw = _shape_poly(el)
        if raw is None:
            warn(f"W12 {ctx}：分区不支持 {_local(el)} 形状")
            return None
        shape = "rect" if tag == "rect" else "polygon"
        poly = _to_plan(raw)
        if len(poly) > 2:
            x0, x1, z0, z1 = min(p[0] for p in poly), max(p[0] for p in poly), min(p[1] for p in poly), max(p[1] for p in poly)
            center = ((x0 + x1) / 2, (z0 + z1) / 2)
    typ = el.get("data-type") or "plaza"
    if typ not in ZONE_TYPES:
        warn(f"W13 {ctx}：data-type={typ!r} 不在 {ZONE_TYPES} 里，按 plaza 处理")
        typ = "plaza"
    if shape == "polyline" and typ != "track":
        warn(f"W13 {ctx}：polyline 分区的 data-type 应该是 track，现在是 {typ!r}")
    if shape != "polyline" and typ == "track":
        warn(f"W13 {ctx}：轨道（track）要用 polyline 画")
    h = _f(el, "data-h", None, warn, ctx)
    spot = el.get("data-spot") or None
    if h is None and typ in MASS_TYPES and not spot:               # 归 Spot 刻画的分区不出体块，不用补高度
        h = 3.0
        warn(f"W13 {ctx}：「{el.get('data-name') or ZONE_NAMES[typ]}」是有体块的类型，没写 data-h，按 {h:g} m 出体块")
    if h is not None and (shape == "polyline" or h <= 0):
        warn(f"W13 {ctx}：data-h={el.get('data-h')!r} 不是正数（折线也不能有体块），按平的分区处理")
        h = None
    spec = _decor(el, "data-floor", ZONE_SPEC[typ], warn, ctx)
    return Zone(key=el.get("id") or f"L{floor.level}Z{n}", name=el.get("data-name") or ZONE_NAMES[typ], type=typ, level=floor.level,
                poly=poly, spot=spot, h=h, floor=spec, shape=shape, center=center, r=r)


def load(src, spots=None, open_shell=False):
    """解析平面图并报警。

    spots：这个 Location 在图上的 Spot（id → 名），给了就查「Spot 没有房间」。
    open_shell：外景地点，查「没有敞开区域」。
    src：svg 路径或 Location 的 hexid。
    """
    path = Path(src)
    if path.suffix != ".svg":
        path = svg_path(str(src))
    plan = Plan(loc=path.stem, path=path)
    warn = plan.warnings.append
    root = ET.fromstring(path.read_text(encoding="utf-8"))

    plan_el = next((e for e in root.iter() if _local(e) == "g" and e.get("id") == "plan"), None)
    if plan_el is None:
        plan_el = root
    overlay = next((e for e in root.iter() if _local(e) == "g" and e.get("id") == "overlay"), None)

    floor_els = [c for c in plan_el.iter() if _local(c) == "g" and "floor" in _classes(c)]
    groups = []
    if floor_els:
        for g in floor_els:
            level = int(_f(g, "data-level", 1, warn, "floor"))
            height = _f(g, "data-height", 2.6, warn, f"{level}F")
            tx, ty = _parse_transform(g, warn, f"{level}F")
            key = g.get("id") or f"L{level}"
            groups.append((Floor(key=key, level=level, height=height, tx=tx, ty=ty), [g]))
    else:
        warn("W14 没有 floor 分组，按单层（1 层）处理")
        groups.append((Floor(key="L1", level=1, height=2.6, tx=0.0, ty=0.0), [c for c in plan_el if c is not overlay]))
    plan.floors = sorted((f for f, _ in groups), key=lambda f: f.level)
    base = 0.0
    for f in plan.floors:
        f.base, base = base, base + f.height
    levels = [f.level for f in plan.floors]
    if len(set(levels)) != len(levels) or levels != list(range(1, len(levels) + 1)):
        warn(f"W10 楼层号应为 1…N 且不重复，现在是 {levels}")

    # 房间
    labels = []
    for floor, els in groups:
        n = 0
        for g in els:
            for el in g.iter():
                if overlay is not None and any(a is overlay for a in _ancestors(el, root)):
                    continue
                cls = _classes(el)
                if "room" not in cls:
                    continue
                raw = _shape_poly(el)
                if raw is None:
                    warn(f"W12 {floor.level}F：不支持的形状 {_local(el)} id={el.get('id')}")
                    continue
                n += 1
                kind = "room"
                if el.get("data-kind") is not None:
                    if el.get("data-kind") in KINDS:
                        kind = el.get("data-kind")
                    else:
                        warn(f"W13 {floor.level}F id={el.get('id')}：data-kind={el.get('data-kind')!r} 不在 {KINDS} 里，按 room 处理")
                else:
                    tokens = [k for k in cls if k in KINDS and k != "room"]
                    kind = tokens[0] if tokens else "room"
                spot = el.get("data-spot") or None
                ctx = f"{floor.level}F id={el.get('id')}"
                plan.rooms.append(Room(
                    key=el.get("id") or spot or f"L{floor.level}R{n}", name=el.get("data-name") or KIND_NAMES[kind],
                    level=floor.level, kind=kind, spot=spot,
                    height=_f(el, "data-height", floor.height, warn, ctx), poly=_to_plan(raw),
                    wall=_decor(el, "data-wall", WALL_SPEC, warn, ctx), floor=_decor(el, "data-floor", FLOOR_SPEC, warn, ctx),
                    ceiling=_decor(el, "data-ceiling", CEIL_SPEC, warn, ctx),
                    ground=_f(el, "data-ground", None, warn, ctx)))
            for el in g.iter():
                if _local(el) == "text" and not (overlay is not None and any(a is overlay for a in _ancestors(el, root))):
                    labels.append((floor.level, "".join(el.itertext()).strip(),
                                   (_f(el, "x", 0.0, warn, "text"), _f(el, "y", 0.0, warn, "text"))))
    # 分区：室外场地里的功能区域（矩形 / 多边形 / 圆 / 折线）
    n = 0
    for floor, els in groups:
        for g in els:
            for el in g.iter():
                if overlay is not None and any(a is overlay for a in _ancestors(el, root)):
                    continue
                if "zone" not in _classes(el):
                    continue
                n += 1
                z = _zone(el, floor, warn, n)
                if z is not None:
                    plan.zones.append(z)
    for level, text, (x, y) in labels:
        if not text:
            continue
        p = (x, -y)
        hit = [r for r in plan.rooms if r.level == level and point_in(p, r.poly)]
        hit += [z for z in plan.zones if z.level == level and z.shape != "polyline" and point_in(p, z.poly)]
        if not hit:
            warn(f"W14 文字标签「{text}」不在 {level}F 的任何房间里")
            continue
        min(hit, key=lambda r: r.area).name = text

    # 门窗
    for floor, els in groups:
        n = 0
        for g in els:
            for el in g.iter():
                if _local(el) != "line":
                    continue
                cls = _classes(el)
                kind = "door" if "door" in cls else "window" if "window" in cls else None
                if kind is None:
                    continue
                n += 1
                plan.openings.append(Opening(
                    key=el.get("id") or f"L{floor.level}O{n}", kind=kind,
                    name=el.get("data-name") or ("门" if kind == "door" else "窗"), level=floor.level,
                    a=(_f(el, "x1", 0.0, warn, kind), -_f(el, "y1", 0.0, warn, kind)),
                    b=(_f(el, "x2", 0.0, warn, kind), -_f(el, "y2", 0.0, warn, kind)),
                    sill=_f(el, "data-sill", 0.9, warn, kind) if kind == "window" else None,
                    height=_f(el, "data-height", 2.1 if kind == "door" else 1.3, warn, kind),
                    panel=_decor(el, "data-panel", DOOR_SPEC, warn, kind) if el.get("data-panel") else None,
                    open=_flag(el, "data-open")))

    lint(plan, spots=spots, open_shell=open_shell)
    return plan


def _ancestors(el, root):
    """el 的祖先链（ElementTree 没有父指针，建一次索引）。"""
    stack = {}
    for p in root.iter():
        for c in p:
            stack[id(c)] = p
    out, cur = [], el
    while id(cur) in stack:
        cur = stack[id(cur)]
        out.append(cur)
    return out


def lint(plan, spots=None, open_shell=False):
    """报警（只报告）：重叠、门窗离墙、归属、楼层。返回 plan.warnings。"""
    warn = plan.warnings.append
    for i, a in enumerate(plan.rooms):
        for b in plan.rooms[i + 1:]:
            if a.level == b.level and overlap_depth(a.poly, b.poly) > 0:
                warn(f"W01 {a.level}F 房间重叠：「{a.name}」与「{b.name}」")
    for op in plan.openings:
        attached = [r for r in _attached(plan, op) if op.kind == "door" or r.kind != "open"]   # 窗外是室外场地不算内墙
        if op.kind == "door":
            if not attached:
                warn(f"W02 {op.level}F 门不在墙上：「{op.name}」{op.a}–{op.b}")
            elif len(attached) == 1 and op.level > 1:
                warn(f"W03 {op.level}F 上层开门通向室外：「{op.name}」（只挨着「{attached[0].name}」）")
        else:
            if not attached:
                warn(f"W04 {op.level}F 窗不在墙上：「{op.name}」{op.a}–{op.b}")
            elif len(attached) > 1:
                warn(f"W05 {op.level}F 窗在内墙上：「{op.name}」两侧是 " + "、".join(f"「{r.name}」" for r in attached))
    for r in plan.rooms:
        if r.kind == "room" and not r.spot:
            warn(f"W06 {r.level}F 房间没归属 Spot：「{r.name}」（data-spot）")
        if r.height <= 0:
            warn(f"W13 {r.level}F「{r.name}」层高 {r.height} 不是正数")
    by_spot = {}
    for r in plan.rooms:
        if r.spot:
            by_spot.setdefault(r.spot, set()).add(r.level)
    # 分区：出场地、体块相压、抢 Spot
    sites = [r for r in plan.rooms if r.kind == "open"]
    for z in plan.zones:
        mine = [s for s in sites if s.level == z.level]
        if not mine:
            warn(f"W20 {z.level}F 分区「{z.name}」没有场地可放：缺 data-kind=\"open\" 的室外场地")
        elif any(not any(point_in_poly(p, s.poly) or boundary_dist(p, s.poly) <= 0.05 for s in mine) for p in z.poly):
            warn(f"W20 {z.level}F 分区「{z.name}」超出场地红线")
        if z.spot:
            by_spot.setdefault(z.spot, set()).add(z.level)
    for op in plan.openings:
        if op.kind == "door" and op.open and op.panel:
            warn(f"W13 {op.level}F 门「{op.name}」既写了 data-open 又写了 data-panel：按通道处理，不放门扇")
    mass = [z for z in plan.zones if z.mass]
    for i, a in enumerate(mass):
        for b in mass[i + 1:]:
            if a.level == b.level and overlap_depth(a.poly, b.poly) > 0:
                warn(f"W21 {a.level}F 有体块的分区占地重叠：「{a.name}」与「{b.name}」")
        for b in plan.rooms:
            if b.level == a.level and b.kind != "open" and overlap_depth(a.poly, b.poly) > 0:
                warn(f"W21 {a.level}F 分区「{a.name}」压在房间「{b.name}」上")
        if a.shape in ("rect", "polygon") and not rectilinear(a.poly):
            warn(f"W13 {a.level}F 分区「{a.name}」有体块但占地不是横平竖直的，按外接矩形出体块")
    known = {r.spot for r in plan.rooms if r.spot}
    for z in plan.zones:
        if z.spot and z.spot not in known:
            warn(f"W22 {z.level}F 分区「{z.name}」的 data-spot={z.spot} 在平面图里没有对应的房间或场地")
    for spot, lv in sorted(by_spot.items()):
        if len(lv) > 1:
            warn(f"W08 Spot 跨楼层：{spot}（{'、'.join(f'{x}F' for x in sorted(lv))}）")
    if spots:
        for sid, name in spots.items():
            if sid not in by_spot:
                warn(f"W07 Spot 没有房间：{name}（{sid}）")
    boxes = {}
    for r in plan.rooms:
        x0, x1, z0, z1 = r.bbox
        f = plan.floor(r.level)
        sx0, sy0 = plan.to_sheet(x0, z1, r.level)
        sx1, sy1 = plan.to_sheet(x1, z0, r.level)
        b = boxes.setdefault(r.level, [sx0, sy0, sx1, sy1])
        boxes[r.level] = [min(b[0], sx0), min(b[1], sy0), max(b[2], sx1), max(b[3], sy1)]
    lv = sorted(boxes)
    for i, a in enumerate(lv):
        for b in lv[i + 1:]:
            ba, bb = boxes[a], boxes[b]
            if overlap_depth(rect_poly(*[ba[0], ba[2], ba[1], ba[3]]), rect_poly(*[bb[0], bb[2], bb[1], bb[3]])) > 0:
                warn(f"W09 楼层在图上叠在一起：{a}F 与 {b}F（改 translate 让它们并排）")
    if open_shell and not any(r.kind == "open" for r in plan.rooms):
        warn("W16 外景地点没有 data-kind=\"open\" 的敞开区域")
    for r in plan.rooms:
        if r.kind != "open" and not rectilinear(r.poly):
            warn(f"W17 {r.level}F「{r.name}」的墙不是横平竖直的：外壳只支持矩形和横平竖直的多边形")
    for op in plan.openings:
        hit = _attached(plan, op)
        if hit and all(_off_wall(r, op) > 0.1 for r in hit):
            warn(f"W18 {op.level}F「{op.name}」不与墙平行：门窗线段要顺着墙画")
    for i, a in enumerate(plan.rooms):
        for b in plan.rooms[i + 1:]:
            if a.kind == "open" or b.kind == "open":
                continue                                          # 室外场地与房子之间是空地，多远都行
            g = _gap(a, b)
            if g is not None and g < 1.0 and abs(g - 2 * WALL_T) > 0.05:
                warn(f"W19 墙缝不是 {2 * WALL_T:g}m：「{a.name}」与「{b.name}」之间 {g:.2f}m（墙厚 {WALL_T:g}m，两间各出一面）")
    return plan.warnings


def _attached(plan, op):
    """门窗挨着的房间：两端点和中点都落在房间边界 TOL 之内。"""
    mid = ((op.a[0] + op.b[0]) / 2, (op.a[1] + op.b[1]) / 2)
    return [r for r in plan.rooms if r.level == op.level
            and max(boundary_dist(op.a, r.poly), boundary_dist(op.b, r.poly), boundary_dist(mid, r.poly)) <= TOL]


def _off_wall(room, op):
    """门窗线段与它最近那条墙的夹角正弦（0 = 平行）。"""
    mid = ((op.a[0] + op.b[0]) / 2, (op.a[1] + op.b[1]) / 2)
    edges = list(zip(room.poly, room.poly[1:] + room.poly[:1]))
    (x1, z1), (x2, z2) = min(edges, key=lambda e: _pt_seg_dist(mid, e[0], e[1]))
    el, op_len = math.hypot(x2 - x1, z2 - z1), math.hypot(op.b[0] - op.a[0], op.b[1] - op.a[1])
    if el < EPS or op_len < EPS:
        return 1.0
    return abs(((x2 - x1) * (op.b[1] - op.a[1]) - (z2 - z1) * (op.b[0] - op.a[0])) / (el * op_len))


def _gap(a, b):
    """并排两间之间的空隙（m）；重叠或斜错着返回 None。"""
    ax0, ax1, az0, az1 = a.bbox
    bx0, bx1, bz0, bz1 = b.bbox
    gx, gz = max(bx0 - ax1, ax0 - bx1), max(bz0 - az1, az0 - bz1)
    if gx > EPS and gz <= EPS:
        return gx
    return gz if gz > EPS and gx <= EPS else None


# ── 外壳：平面图 → 零件 ──
def _part(name, kind, room, x0, x1, y0, y1, z0, z1, spec):
    return dict(name=name, kind=kind, level=room.level, room=room.key, x0=min(x0, x1), x1=max(x0, x1),
                y0=min(y0, y1), y1=max(y0, y1), z0=min(z0, z1), z1=max(z0, z1), color=spec[0], mat=spec[1])


def _box(name, kind, room, axis, u0, u1, n0, n1, z0, z1, spec):
    """沿墙的盒子：axis = x 表示墙沿 x 走向，u 是 x、n 是 y；否则反过来。"""
    return _part(name, kind, room, u0, u1, n0, n1, z0, z1, spec) if axis == "x" \
        else _part(name, kind, room, n0, n1, u0, u1, z0, z1, spec)


def shell_parts(plan, wall_t=WALL_T, apron=OPEN_APRON):
    """平面图 → 外壳零件（纯数据，Blender 地面系：x 右、y = 图纸 y、z 是离地高度里的绝对高度）。

    每个零件是一个轴对齐的长方体 dict(name, kind, level, room, x0, x1, y0, y1, z0, z1, color, mat)。
    kind：floor 地板 / ceiling 天花 / wall 墙 / ground 外景地面 / door 闭合门扇 / threshold 门下补的地面 /
          zone_ground 分区地面色 / zone_mass 分区体块（圆分区的 shape="cylinder"，带 cx / cy / r，没有 x0…y1）。
    房间的多边形是室内净范围，墙贴在外面；两间之间留 2 × 墙厚，各出一面。
    返回 (零件, 开口记录)；开口记录同总平面脚本的口径（axis / u / n / y 都是绝对坐标），给 check 读。
    楼梯间：上层不铺地板（留洞），下层不铺天花；楼梯本身由 Spot 脚本建。
    门洞脚下：两边的墙的占位上谁的地面都没有，室内门补一块 threshold（门外是室外场地的不补，场地地面盖着）。
    """
    t = wall_t
    parts, openings, slabs = [], [], {}
    lo, hi = min(f.level for f in plan.floors), max(f.level for f in plan.floors)
    for r in plan.rooms:
        if r.kind != "open" and not rectilinear(r.poly):
            raise ValueError(f"{r.level}F「{r.name}」的墙不是横平竖直的：外壳只支持矩形和横平竖直的多边形")
        base = plan.floor(r.level).base
        x0, x1, z0, z1 = r.bbox
        if r.kind == "open":
            gy = base + (r.ground or 0.0)                    # 室外场地的地面可以比楼层地面高或低
            parts.append(_part(f"shell_{r.key}_ground", "ground", r, x0 - apron, x1 + apron, -z1 - apron, -z0 + apron,
                               gy - t, gy, r.floor))
            continue
        rects = rect_decompose(r.poly)
        if not (r.kind == "stair" and r.level > lo):
            for i, (xa, xb, za, zb) in enumerate(rects):
                parts.append(_part(f"shell_{r.key}_floor_{i}", "floor", r, xa, xb, -zb, -za, base - t, base, r.floor))
        if not (r.kind == "stair" and r.level < hi):
            top = base + r.height
            zc = (top - 2 * t - CEIL_DROP, top - t - CEIL_DROP) if r.level < hi else (top, top + t)
            for i, (xa, xb, za, zb) in enumerate(rects):
                parts.append(_part(f"shell_{r.key}_ceiling_{i}", "ceiling", r, xa - t, xb + t, -zb - t, -za + t, zc[0], zc[1],
                                   r.ceiling))
        pts = [(x, -z) for x, z in r.poly]                  # Blender 地面系；原本逆时针，翻 y 后是顺时针
        for i in range(len(pts)):
            (ax, ay), (bx, by) = pts[i], pts[(i + 1) % len(pts)]
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            if length < EPS:
                continue
            nx, ny = -dy / length, dx / length              # 顺时针多边形：外法线在走向的左手边
            along_x = abs(dx) >= abs(dy)
            if along_x:
                axis, u0, u1, n_at, sgn = "x", min(ax, bx) - t, max(ax, bx) + t, ay, (1.0 if ny > 0 else -1.0)
            else:
                axis, u0, u1, n_at, sgn = "y", min(ay, by) - t, max(ay, by) + t, ax, (1.0 if nx > 0 else -1.0)
            n0, n1 = sorted((n_at, n_at + sgn * t))
            holes = []
            for op in plan.openings:
                if op.level != r.level:
                    continue
                a, b = (op.a[0], -op.a[1]), (op.b[0], -op.b[1])
                if along_x:
                    if abs(a[1] - ay) > TOL or abs(b[1] - ay) > TOL or abs(b[0] - a[0]) < abs(b[1] - a[1]):
                        continue
                    hu0, hu1 = max(min(a[0], b[0]), u0 + t), min(max(a[0], b[0]), u1 - t)
                else:
                    if abs(a[0] - ax) > TOL or abs(b[0] - ax) > TOL or abs(b[1] - a[1]) < abs(b[0] - a[0]):
                        continue
                    hu0, hu1 = max(min(a[1], b[1]), u0 + t), min(max(a[1], b[1]), u1 - t)
                if hu1 - hu0 < 0.05:
                    continue
                y0 = (op.sill or 0.0) if op.kind == "window" else 0.0
                holes.append((hu0, hu1, y0, y0 + op.height, op))
            for j, (sa, sb, sz0, sz1) in enumerate(wall_segments(u0, u1, r.height, [(h[0], h[1], h[2], h[3]) for h in holes])):
                parts.append(_box(f"shell_{r.key}_w{i}_{j}", "wall", r, axis, sa, sb, n0, n1,
                                  base + (sz0 if sz0 > 1e-6 else -t), base + sz1, r.wall))   # 从地面起的墙伸到地板之下
            for hu0, hu1, y0, y1, op in holes:
                openings.append(dict(id=op.key, kind=op.kind, axis=axis, u0=hu0, u1=hu1, n0=n0, n1=n1, y0=base + y0,
                                     y1=base + y1, room=r.key, side=None, name=op.name, level=r.level, open=op.open))
                slabs.setdefault(op.key, []).append((r, axis, hu0, hu1, n0, n1))
    # 分区：平的铺一层地面色（比场地地面高 ZONE_T），出了体块的出方盒 / 圆柱；折线（轨道）不出东西。
    # 归 Spot 刻画的分区不出体块（细节在脚本里，体块会把它盖住）。
    from types import SimpleNamespace
    for z in plan.zones:
        if z.shape == "polyline":
            continue
        base = plan.floor(z.level).base
        site = next((r for r in plan.rooms if r.kind == "open" and r.level == z.level and point_in_poly(z.center, r.poly)), None)
        gy = base + ((site.ground if site and site.ground is not None else 0.0))
        owner = site or SimpleNamespace(key=f"L{z.level}", level=z.level)
        x0, x1, z0, z1 = z.bbox
        top = gy + (z.h if z.mass else ZONE_T)
        if z.shape == "circle":
            parts.append(dict(name=f"zone_{z.key}", kind="zone_mass" if z.mass else "zone_ground", shape="cylinder", r=z.r,
                              cx=z.center[0], cy=-z.center[1], z0=gy, z1=top, level=z.level, room=owner.key, color=z.floor[0], mat=z.floor[1]))
            continue
        rects = rect_decompose(z.poly) if rectilinear(z.poly) and len(z.poly) > 4 else [(x0, x1, z0, z1)]
        for i, (xa, xb, za, zb) in enumerate(rects):
            parts.append(_part(f"zone_{z.key}_{i}", "zone_mass" if z.mass else "zone_ground", owner, xa, xb, -zb, -za, gy, top, z.floor))
    for op in plan.openings:
        got = sorted(slabs.get(op.key, []), key=lambda s: s[4])
        if op.kind != "door" or not got:
            continue
        base = plan.floor(op.level).base
        r, axis, u0, u1 = got[0][:4]
        if not op.open:                                            # 门默认闭合：一扇门扇（颜色材质取 data-panel，默认木门），居中在两面墙的门洞里
            nm = (got[0][4] + got[-1][5]) / 2
            parts.append(_box(f"door_{op.key}", "door", r, axis, u0, u1, nm - 0.02, nm + 0.02, base, base + op.height,
                              op.panel or DOOR_SPEC))
        indoor = len(got) > 1 or not any(r.kind == "open" and r.level == op.level for r in plan.rooms)
        if indoor:                                                 # 门的两边都是室内：墙的占位谁的地面都不盖，门洞脚下要补一块地面
            if all(e[1:4] == (axis, u0, u1) for e in got):        # 各面的墙对得上：从第一面墙的内沿到最后一面墙的外沿补一整条
                parts.append(_box(f"shell_door_{op.key}_threshold_0", "threshold", r, axis, u0, u1, got[0][4], got[-1][5],
                                  base - t, base, r.floor))
            else:                                                 # 两面的墙没对齐：各补各的墙脚
                parts += [_box(f"shell_door_{op.key}_threshold_{k}", "threshold", e[0], e[1], e[2], e[3], e[4], e[5],
                               base - t, base, e[0].floor) for k, e in enumerate(got)]
    return parts, openings


# -*- coding: utf-8 -*-
# ── 建筑外观件：平面图 → 只给室外机位看的外立面 ──
def _fpart(name, sub, room, x0, x1, y0, y1, z0, z1, spec, pname):
    return dict(name=name, kind="facade", facade=sub, level=room.level, room=room.key, x0=min(x0, x1), x1=max(x0, x1),
                y0=min(y0, y1), y1=max(y0, y1), z0=min(z0, z1), z1=max(z0, z1), color=spec[0], mat=spec[1], pname=pname)


def _near_room(rooms, x, y, level, margin):
    """地面系的这个点是不是落在某个房间的墙里：离本层哪个房间都不超过 margin 才算外面。"""
    return any(r.level == level and r.bbox[0] - margin <= x <= r.bbox[1] + margin
               and -r.bbox[3] - margin <= y <= -r.bbox[2] + margin for r in rooms)


def _holes_on(plan, r, along_x, n_at, u_lo, u_hi):
    """房间 r 这一面墙上（地面系：沿墙坐标范围 u_lo…u_hi、墙线在 n_at）的门窗洞：(沿墙起止, 离地起止)。"""
    holes = []
    for op in plan.openings:
        if op.level != r.level:
            continue
        a, b = (op.a[0], -op.a[1]), (op.b[0], -op.b[1])
        if along_x:
            if abs(a[1] - n_at) > TOL or abs(b[1] - n_at) > TOL or abs(b[0] - a[0]) < abs(b[1] - a[1]):
                continue
            hu0, hu1 = max(min(a[0], b[0]), u_lo), min(max(a[0], b[0]), u_hi)
        else:
            if abs(a[0] - n_at) > TOL or abs(b[0] - n_at) > TOL or abs(b[1] - a[1]) < abs(b[0] - a[0]):
                continue
            hu0, hu1 = max(min(a[1], b[1]), u_lo), min(max(a[1], b[1]), u_hi)
        if hu1 - hu0 < 0.05:
            continue
        y0 = (op.sill or 0.0) if op.kind == "window" else 0.0
        holes.append((hu0, hu1, y0, y0 + op.height))
    return holes


def facade_parts(plan, openings, wall_t=WALL_T):
    """建筑外观件（纯数据，同 shell_parts 的长方体 dict；kind 一律是 facade，facade 是小类）。

    外壳是给室内机位设计的：墙、地板、天花、门扇。站在室外看，它只是一块带洞的墙板——没有屋檐，窗只是墙上的洞，
    外墙与内墙同色。这里补上从平面图能直接推出来的外观件，全部贴在墙的外侧、窗洞里和顶层天花之上：
        wall    外墙外皮：贴在露在建筑外面的墙段上，带着门窗洞；两间之间、紧挨着别的房间的墙不出。一层一件
        roof    屋面板：铺在最高一层房间的天花之上，四周挑出 FACADE_EAVE。一件
        glass / frame / sill    窗：玻璃面、框与竖梃、窗台。只给外面是建筑外面的窗
        stoop / canopy          门：外面是建筑外面的门，门外一块平台、门上一块雨棚
    同名的长方体属于同一件（窗框与竖梃是一件）。平面图上没有立面信息，颜色材质用默认值。
    openings 是 shell_parts 的第二个返回值。
    """
    t, skin, parts = wall_t, FACADE_SKIN, []
    closed = [r for r in plan.rooms if r.kind != "open"]
    for r in closed:                                               # 外墙外皮
        base = plan.floor(r.level).base
        pts = [(x, -z) for x, z in r.poly]                          # 地面系
        for i in range(len(pts)):
            (ax, ay), (bx, by) = pts[i], pts[(i + 1) % len(pts)]
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            if length < EPS:
                continue
            ux, uy, nx, ny = dx / length, dy / length, -dy / length, dx / length   # 沿墙方向、外法线，同 shell_parts
            along_x = abs(dx) >= abs(dy)
            n_at, sgn = (ay, 1.0 if ny > 0 else -1.0) if along_x else (ax, 1.0 if nx > 0 else -1.0)
            u = (lambda s: ax + ux * s) if along_x else (lambda s: ay + uy * s)   # 沿边走到 s 米处的沿墙坐标
            holes = _holes_on(plan, r, along_x, n_at, min(u(0.0), u(length)), max(u(0.0), u(length)))
            others = [o for o in closed if o is not r]
            n_seg = max(1, math.ceil(length / FACADE_PROBE))
            step, runs, start = length / n_seg, [], None           # 露在建筑外面的一段段墙：沿边的起止
            for k in range(n_seg):
                mid = (k + 0.5) * step
                free = not _near_room(others, ax + ux * mid + nx * (t + 0.06), ay + uy * mid + ny * (t + 0.06), r.level, t + 0.02)
                if free and start is None:
                    start = k * step
                if not free and start is not None:
                    runs.append((start, k * step))
                    start = None
            if start is not None:
                runs.append((start, length))
            for s0, s1 in runs:
                s0 -= t if s0 < EPS else 0.0                       # 到了转角就跟着墙包过去 t
                s1 += t if length - s1 < EPS else 0.0
                ua, ub = sorted((u(s0), u(s1)))
                for sa, sb, sz0, sz1 in wall_segments(ua, ub, r.height, holes):
                    nn = sorted((n_at + sgn * t, n_at + sgn * (t + skin)))
                    xx, yy = ((sa, sb), nn) if along_x else (nn, (sa, sb))
                    parts.append(_fpart(f"facade_wall_L{r.level}", "wall", r, xx[0], xx[1], yy[0], yy[1],
                                        base + (sz0 if sz0 > 1e-6 else -t), base + sz1, FACADE_SPEC, "外墙"))
    hi = max(f.level for f in plan.floors)
    for k, r in enumerate(closed):                                  # 屋面板：最高一层，每块矩形外挑，相邻的错开 2 mm 不打架
        if r.level != hi:
            continue
        top = plan.floor(r.level).base + r.height + t
        for xa, xb, za, zb in rect_decompose(r.poly):
            e = t + FACADE_EAVE
            parts.append(_fpart("facade_roof", "roof", r, xa - e, xb + e, -zb - e, -za + e, top + 0.002 * k,
                                top + 0.06 + 0.002 * k, ROOF_SPEC, "屋檐"))
    for o in openings:                                              # 窗与门：只管外面是建筑外面的那一面墙
        r = next((c for c in closed if c.key == o["room"]), None)
        if r is None:
            continue
        u0, u1, n0, n1, z0, z1, ax = o["u0"], o["u1"], o["n0"], o["n1"], o["y0"], o["y1"], o["axis"] == "x"
        uc, nc, zc = (u0 + u1) / 2, (n0 + n1) / 2, (z0 + z1) / 2
        outs = []                                                   # 墙的哪一面是建筑外面
        for s in (-1, 1):
            pu, pn = uc, (n0 if s < 0 else n1) + s * 0.3
            if not _near_room(closed, *((pu, pn) if ax else (pn, pu)), o["level"], t + 0.02):
                outs.append(s)
        if not outs:
            continue

        def put(name, sub, spec, pname, du, dz, dn, cu, cz, cn):    # 沿墙的板：du 沿墙长、dz 高、dn 厚
            uu, nn = (cu - du / 2, cu + du / 2), tuple(sorted((cn - dn / 2, cn + dn / 2)))
            parts.append(_fpart(name, sub, r, *((uu + nn) if ax else (nn + uu)), cz - dz / 2, cz + dz / 2, spec, pname))

        if o["kind"] == "window":
            name, du, dz = o.get("name") or "窗", u1 - u0, z1 - z0
            put(f"facade_glass_{o['id']}", "glass", GLASS_SPEC, name, du, dz, 0.04, uc, zc, nc)
            f, fd, n_m = 0.07, (n1 - n0) + 0.03, round(du / 1.1) - 1
            put(f"facade_frame_{o['id']}", "frame", FRAME_SPEC, name, du, f, fd, uc, z1 - f / 2, nc)
            put(f"facade_frame_{o['id']}", "frame", FRAME_SPEC, name, du, f, fd, uc, z0 + f / 2, nc)
            put(f"facade_frame_{o['id']}", "frame", FRAME_SPEC, name, f, dz, fd, u0 + f / 2, zc, nc)
            put(f"facade_frame_{o['id']}", "frame", FRAME_SPEC, name, f, dz, fd, u1 - f / 2, zc, nc)
            for m in range(max(0, n_m)):
                put(f"facade_frame_{o['id']}", "frame", FRAME_SPEC, name, 0.05, dz, fd, u0 + du * (m + 1) / (n_m + 1), zc, nc)
            put(f"facade_sill_{o['id']}", "sill", SILL_SPEC, name, du + 0.12, 0.05, (n1 - n0) + 0.16, uc, z0 - 0.025, nc)
        else:
            for s in outs:
                edge, tag = (n0 if s < 0 else n1), ("m" if s < 0 else "p")
                put(f"facade_stoop_{o['id']}{tag}", "stoop", STOOP_SPEC, "门前平台", u1 - u0 + 0.5, 0.14, 0.9, uc, z0 - 0.07,
                    edge + s * 0.45)
                put(f"facade_canopy_{o['id']}{tag}", "canopy", CANOPY_SPEC, "雨棚", u1 - u0 + 0.8, 0.08, 1.1, uc, z1 + 0.35,
                    edge + s * 0.55)
    return parts


# ── 预览 ──
def find_font():
    """能写中文的字体；找不到返回 None（标签画不出来，房间照画）。"""
    env = os.environ.get("PLAN_FONT")
    if env and os.path.exists(env):
        return env
    names = re.compile(r"cjk|wqy|sourcehan|droid|noto.*(sc|cjk)|msyh|simhei|pingfang|uming", re.I)

    def _font_files(root):
        return (f for f in glob.glob(root + "/**/*", recursive=True)
                if f.lower().endswith((".ttf", ".otf", ".ttc")))

    for root in ("/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"), os.path.expanduser("~/.local/share/fonts")):
        for f in sorted(_font_files(root)):
            if names.search(os.path.basename(f)):
                return f
    for f in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "/System/Library/Fonts/PingFang.ttc"):
        if os.path.exists(f):
            return f
    return None


def draw_plan(plan, out, scale=60, cameras=(), footprints=(), font_path=None):
    """平面预览 PNG：各楼层并排。

    cameras：dict(level, name, pos=(x, z), rot=朝向角（度，0 面朝 +z）, fov=竖直视场) —— 画视锥。
    footprints：dict(level, name, poly=[(x, z), …]) —— 画轮廓。
    """
    from PIL import Image, ImageDraw, ImageFont

    font_path = font_path or find_font()

    def font(px):
        try:
            return ImageFont.truetype(font_path, px) if font_path else ImageFont.load_default(size=px)
        except Exception:
            return ImageFont.load_default()

    margin, pad = 0.6, 24
    boxes = []
    for r in plan.rooms:
        x0, x1, z0, z1 = r.bbox
        a = plan.to_sheet(x0, z1, r.level)
        b = plan.to_sheet(x1, z0, r.level)
        boxes.append((a[0] - margin, a[1] - margin, b[0] + margin, b[1] + margin))
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    W, H = int(math.ceil((x1 - x0) * scale)) + pad * 2, int(math.ceil((y1 - y0) * scale)) + pad * 2 + int(scale * 0.5)
    legend = [f"{ZONE_NAMES[t]}{'（有体块）' if any(z.type == t and z.mass for z in plan.zones) else ''}"
              for t in ZONE_TYPES if any(z.type == t for z in plan.zones)]
    legend += ["粗深边 = 有体块的分区（只占位）；归 Spot 刻画的分区不出体块，细节在脚本里"]
    if legend and not plan.zones:
        legend = []
    H += int(scale * 0.8) * len(legend) + (int(scale * 0.4) if legend else 0)

    def px(x, y):
        return pad + (x - x0) * scale, pad + (y - y0) * scale

    img = Image.new("RGB", (W, H), "white")
    dr, f_label, f_title = ImageDraw.Draw(img), font(max(12, int(scale * 0.26))), font(max(14, int(scale * 0.34)))
    f_dim = font(max(11, int(scale * 0.2)))
    fill = {"room": "#f6f3ec", "corridor": "#eef1f6", "stair": "#efe4d3", "open": "#e6f2e2"}
    for r in plan.rooms:
        pts = [px(*plan.to_sheet(x, z, r.level)) for x, z in r.poly]
        dr.polygon(pts, fill=fill.get(r.kind, "#f6f3ec"), outline="#2b2b2b", width=max(2, int(scale * 0.05)))
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        if font_path and not (r.kind == "open" and any(z.level == r.level for z in plan.zones)):
            dr.text((cx, cy), r.name, fill="#111", font=f_label, anchor="mm")
    blockers = []
    for z in plan.zones:
        if z.mass and z.shape != "polyline":
            a, b = px(*plan.to_sheet(z.bbox[0], z.bbox[3], z.level)), px(*plan.to_sheet(z.bbox[1], z.bbox[2], z.level))
            blockers.append((min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))
    placed = []
    for z in sorted(plan.zones, key=lambda z: (z.mass, z.key)):
        pts = [px(*plan.to_sheet(x, z_, z.level)) for x, z_ in z.poly]
        edge = "#4a4a4a" if z.mass else "#6b6b6b"
        if z.shape == "polyline":
            dr.line(pts, fill="#c95450", width=max(6, int(scale * 0.3)), joint="curve")
            if font_path:
                lx, ly = px(*_track_label(plan, z, z.level))
                dr.text((lx, ly), z.name, fill="#7a2626", font=f_dim, anchor="mm")
            continue
        dr.polygon(pts, fill=ZONE_FILL[z.type], outline=edge, width=max(2, int(scale * (0.1 if z.mass else 0.06))))
        if font_path:
            lab = zone_label(plan, z, z.level, blockers + placed)
            placed.append(lab["box"])
            fpx = max(11, int(lab["fs"] * scale))
            lx, ly = px(lab["x"], lab["y"])
            anchor = {"end": "rs", "middle": "ms"}[lab["anchor"]]                 # 基线对齐：s = baseline
            dr.text((lx, ly), z.name, fill="#111", font=font(fpx), anchor=anchor)
            if lab["dim"]:
                dr.text((lx, ly + int((lab["fs"] * 0.67 + 0.15) * scale)), lab["dim"], fill="#444", font=font(max(10, int(lab["fs"] * 0.67 * scale))),
                        anchor=anchor)
    for op in plan.openings:
        a, b = px(*plan.to_sheet(*op.a, op.level)), px(*plan.to_sheet(*op.b, op.level))
        dr.line([a, b], fill="#8a5a2b" if op.kind == "door" else "#2f8fd0", width=max(3, int(scale * 0.12)))
    for f in plan.floors:
        rs = [r for r in plan.rooms if r.level == f.level]
        if not rs:
            continue
        left = min(plan.to_sheet(r.bbox[0], 0, f.level)[0] for r in rs)
        top = min(plan.to_sheet(0, r.bbox[3], f.level)[1] for r in rs)
        if font_path:
            dr.text(px(left, top - margin / 2), f"{f.level}F · 层高 {f.height:g} m", fill="#333", font=f_title, anchor="lb")

    if cameras or footprints:
        lay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(lay)
        for fp in footprints:
            pts = [px(*plan.to_sheet(x, z, fp["level"])) for x, z in fp["poly"]]
            ld.polygon(pts, fill=(176, 106, 44, 60), outline=(176, 106, 44, 255), width=2)
        for c in cameras:
            x, z = c["pos"]
            rot, fov, length = math.radians(c.get("rot", 0.0)), math.radians(c.get("fov", 60.0)), 4.0
            half = math.atan(math.tan(fov / 2) * 1.5)
            tip = plan.to_sheet(x, z, c["level"])
            cone = [px(*tip)]
            for sgn in (1, -1):
                a = rot + sgn * half
                dx, dz = math.sin(a) * length, math.cos(a) * length
                cone.append(px(*plan.to_sheet(x + dx, z + dz, c["level"])))
            ld.polygon(cone, fill=(230, 190, 40, 70), outline=(200, 140, 20, 255))
            ld.ellipse([px(*tip)[0] - 5, px(*tip)[1] - 5, px(*tip)[0] + 5, px(*tip)[1] + 5], fill=(200, 40, 40, 255))
            if font_path:
                ld.text((px(*tip)[0], px(*tip)[1] - 10), c["name"], fill=(120, 20, 20, 255), font=f_label, anchor="mb")
        img = Image.alpha_composite(img.convert("RGBA"), lay).convert("RGB")
    if legend:
        y = int(math.ceil((y1 - y0) * scale)) + pad * 2 + int(scale * 0.3)
        for i, text in enumerate(legend):
            yy = y + i * int(scale * 0.8)
            t = next((k for k in ZONE_TYPES if text.startswith(ZONE_NAMES[k])), None)
            if t and t != "track":
                dr.rectangle([pad, yy + 2, pad + int(scale * 0.6), yy + int(scale * 0.6)], fill=ZONE_FILL[t], outline="#6b6b6b")
            elif t:
                dr.line([pad, yy + int(scale * 0.3), pad + int(scale * 0.6), yy + int(scale * 0.3)], fill="#c95450", width=6)
            dr.text((pad + int(scale * 0.8), yy + int(scale * 0.3)), text, fill="#222", font=f_title, anchor="lm")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    src = a[0]

    def val(flag):
        return next((a[i + 1] for i, x in enumerate(a) if x == flag and i + 1 < len(a)), None)

    out, js = val("--png"), val("--json")
    plan = load(src, open_shell="--open" in a)
    if js == "-":                                             # 只把结构化结果打到 stdout（dashboard 读图用）
        print(json.dumps(plan.to_json(), ensure_ascii=False))
        return 0
    if "--styled-svg" in a:                                   # 只把可看的独立 svg 打到 stdout（dashboard 节点卡用）
        print(styled_svg(plan, here=val("--here")), end="")
        return 0
    print(f"PLAN_OK {plan.loc} 楼层 {len(plan.floors)} 房间 {len(plan.rooms)} 分区 {len(plan.zones)} 门窗 {len(plan.openings)}")
    for w in plan.warnings:
        print("WARN", w)
    if js:
        Path(js).parent.mkdir(parents=True, exist_ok=True)
        Path(js).write_text(json.dumps(plan.to_json(), ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON", js)
    if "--fit-viewbox" in a and plan.path.is_file():
        print("VIEWBOX", fit_view_box(plan.path, plan))
    if "--png" in a:                                             # 预览图按需出：平时只解析与报警，平面图看 dashboard 的节点卡或 plan_cams.png
        try:
            out = out or plan.path.with_suffix(".png")
            draw_plan(plan, out)
            print("PNG", out)
        except ImportError:
            print("PNG_SKIP 没有 PIL")
    return 0


if __name__ == "__main__":
    sys.exit(main())

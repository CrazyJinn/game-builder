# -*- coding: utf-8 -*-
"""blend_rules —— 场景背景出图链里不碰 bpy 的规则与算法。

常量（相机契约、立绘安全区、界面区）、材质词族、投影、带洞墙的分段、提示词的色块对照、对话线、
界面区的形状、文件放在哪。scene_kit / blend_check / blend_render（Blender 内）与 blend_run / prompt_i2i
（系统 Python）都从这里取：门禁、渲染、提示词三步读的是同一份数值。纯标准库。
单测：python -m pytest .claude/scripts/test_blend_rules.py -q
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # game-builder 根
from gamebuilder import paths as _gb  # noqa: E402

# ── 路径约定 ──
DATA_DIRNAME = "07_场景美术"                 # 数据根：平面图、Spot 脚本与各 Scene 的产物（Asset 根相对，入库的在 git 里）
WORK_DIRNAME = ".tmp/scene-bg"               # 工作根：每次运行都会重画的中间物与诊断图（不入库，随时可以整个删掉）


def asset_root():
    """Asset 项目根（settings.json 的 asset_root，见 gamebuilder/paths.py）。"""
    return _gb.asset_root()


def default_root():
    """数据根：<Asset 根>/07_场景美术。试跑时用 --out / --root 指到别处。"""
    return asset_root() / DATA_DIRNAME


def work_root(root=None):
    """工作根：数据根的上一级下的 .tmp/scene-bg。数据根是 <项目根>/07_场景美术 时，工作根就是 <项目根>/.tmp/scene-bg；
    试跑把数据根指到别处，工作根跟着落在它的上一级，试跑的东西不碰正式的。"""
    return Path(root or default_root()).resolve().parent / WORK_DIRNAME


def work_dir(loc, root=None):
    """一个地点的工作目录 <工作根>/<loc>/：blend、图上文字事实的导出、读数（check.json）、诊断图（机位图、剖面图、渲染总览）都在这里。"""
    return work_root(root) / loc


def check_path(loc, root=None):
    """读数文件 <工作目录>/check.json：check 步写，拼提示词、画机位图、查现状读。"""
    return work_dir(loc, root) / "check.json"


def cli_arg(name, default=None):
    """Blender 的 `--` 之后、或系统 Python 的 sys.argv 里的一个参数值。"""
    a = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else default


def cli_scenes():
    """`--scene` 给的全部机位。"""
    a = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    return [a[i + 1] for i, x in enumerate(a) if x == "--scene" and i + 1 < len(a)]

ASPECT = 1.5                                   # 1536 × 1024
RES = (1536, 1024)
WALL_T = 0.10                                  # 墙厚（m）
LIGHT_K = 40.0                                 # 灯功率（瓦）= intensity × K
AMB_K = 2.5                                    # 环境光强度 = strength × K
OPEN_APRON = 40.0                              # 敞开外壳的地面比房间范围四周各宽出多少（m）

# 站位三档（典型眼高, 下限, 上限），米。high 是高视点：只给室外场地上的机位用，站得高才越得过院墙、看得到院子
VIEWPOINTS = {"standing": (1.55, 1.40, 1.70), "seated": (1.15, 1.00, 1.30), "lying": (0.8, 0.50, 1.00),
              "high": (3.0, 2.4, 3.6)}
TODS = ("清晨", "白天", "黄昏", "夜晚")

# 相机契约（规程 blend-build-v2 第 5 节）
PITCH_MAX, HORIZON, YAW_MAX = 15.0, (20.0, 52.0), 20.0
FOV_RANGE, SLOT_DEPTH_MAX = (20.0, 120.0), 3.0
ZONES = ("entry", "reverse", "free")            # 相机的 zone 属性只认这三个值；登记层建的相机一律 free
ROOM_TOL = 0.05                                   # 物件、相机贴墙的容差（m）：大件贴墙布置，底角正压在房间边界上不算出房
SUPPORT_GAP = 0.05                                # 离地的物件算「有东西托着」：托着的东西顶面离它的底面最多差这么多（m）
PIECE_GAP = 0.5                                   # 同名的部件在水平面上相隔不超过这么远才算同一件家具（m）：各算各的悬空
NEAR_BIG = (3.5, 1.2, 0.5)                        # 近处大件：整件家具离机位不到 3.5 m、高过 1.2 m、水平两个方向都超过 0.5 m——广角会放大它，占掉立绘槽
COVER_EMPTY = 22.0                               # 家具占画幅不到这个百分比算房间太空（20 m² 以上的室内，室外不判）：轻审驳回的图在 13–21%，已批的几乎都在 22% 以上
NEAR_BIG_ROOM = 20.0                              # 房间不到这么多平方米不查近处大件：小房间里的家具必然离机位近；室外场地也不查
SEATING_WORDS = ("椅", "凳", "桌", "几", "沙发", "卡座", "吧台", "前台", "收银台", "镜台")   # 「CHECK_ 坐具桌台」行点名哪些登记件：名字里带这些词的是坐具与桌台
SEATING_NOT = ("灯", "罩", "架", "柜", "帘", "牌", "画", "杆", "钩")                        # 带着上面的词却不是坐具与桌台的：吧台吊灯、邻桌排烟罩、吧台酒架
DOOR_BLOCK_U, DOOR_BLOCK_N = 0.15, 0.30           # 算「物件挡着门洞」：沿墙压进门洞超过这么多（m），并且离门洞两侧不到这么多（m）
DOOR_BLOCK_Z = 0.30                               # 物件要高过门槛这么多（m）才算挡门：门口的台阶、地垫不算
SECTION_CUT = 1.5                                 # 俯视剖面图的切面高度（离地板，m）：比门矮，门洞看得见；比人高，家具顶面留得住
RENDER_DARK, RENDER_OVER = 0.06, 35.0             # 参考图亮度报警：亮度均值（图上存的 8 位值）低于它算过暗，纯白像素占比（%）高于它算过曝

# 立绘安全区 R1 / R2 / R3（规程 blend-build-v2 第 5 节）；级别 WARN，构图取舍归看图的人
PORTRAIT_X, PORTRAIT_DEPTH = (10, 90), 1.7     # 立绘三槽带（% 画宽）、立绘平面深度
FOOT_Y, OVERLAP_MAX, IMG_H_MIN = 65, 8, 18     # R1
NEAR_R1, NEAR_R2, AREA_MAX = 7.0, 4.0, 20.0    # R1 深度、R2 / R3 深度、R2 面积
CENTER_IMG_H, LOW_HEIGHT = 20.0, 0.35          # R3 像高、低矮面物件豁免高度

SLOT_XY = {"L": (22, 70), "C": (50, 70), "R": (78, 70)}   # 三槽的取样点：各槽中心、脚的上方
GRID = 10                                      # 可见面积判定：每个画内物件的投影框里打 GRID × GRID 条射线
NEAR, FAR = 0.05, 60.0                   # 视锥的近、远（m）：室内读数只看 60 m 内的物件
FAR_OPEN = 4000.0                        # 室外机位的远（m）：开放大场景的对岸、远山在一公里外，也要进读数、进色块对照
CLIP_NEAR, CLIP_FAR = 0.05, 300.0        # 相机的近、远裁剪面（m）
CLIP_NEAR_OPEN, CLIP_FAR_OPEN = 0.2, 4000.0   # 室外场地上的机位的裁剪面：看得见对岸；近面抬一点，远处的前后两面不打架

# 界面区：照 99_game 的 PortraitLayer.gd、DialogueBox.gd，单位是设计画幅 1536×1024 的逻辑像素
PORTRAIT_INSET, PORTRAIT_DROP = 0.10, 150      # 左槽左缘、右槽右缘各距画边 10%；立绘脚下沉到画面底边之下 150 px
DIALOG_H = 240                                 # 对话框高，贴画面底边
PORTRAIT_BOXES = ((372, 293), (441, 262))      # 一张立绘的（显示宽, 顶边）：现有立绘的中位数、四分之三分位
DIALOG_TOP = 100.0 * (RES[1] - DIALOG_H) / RES[1]      # 对话线：画面高度的 76.6%，y 从顶往下量

# ── 材质：词族与匹配 ──
# 词族 → Principled 参数：(metallic, roughness, 其他输入)。“发光”单独走 Emission。
MATERIALS = {
    "金属": (1.0, 0.35, {}), "镀铬": (1.0, 0.08, {}), "镜面": (1.0, 0.02, {}),
    "玻璃": (0.0, 0.05, {"Transmission Weight": 1.0, "IOR": 1.45}),
    "原木": (0.0, 0.65, {}), "木": (0.0, 0.6, {}),
    "皮革": (0.0, 0.5, {}),
    "布": (0.0, 0.9, {"Specular IOR Level": 0.2}), "毯": (0.0, 1.0, {"Specular IOR Level": 0.1}),
    "瓷": (0.0, 0.15, {}), "石": (0.0, 0.8, {}),
    "混凝土": (0.0, 0.95, {}), "沥青": (0.0, 0.9, {}),
    "漆": (0.0, 0.4, {}), "塑": (0.0, 0.45, {}),
    "发光": None,
    "默认": (0.0, 0.7, {}),
}
# 材质词 → 词族，长词优先的子串匹配
_WORDS = sorted({
    "不锈钢": "金属", "混凝土": "混凝土", "花岗岩": "石", "亚克力": "塑",
    "镀铬": "镀铬", "镜面": "镜面", "金属": "金属", "玻璃": "玻璃", "原木": "原木", "皮革": "皮革",
    "布艺": "布", "瓷砖": "瓷", "水泥": "混凝土", "沥青": "沥青", "发光": "发光", "芦苇": "毯",
    "木": "木", "布": "布", "毯": "毯", "绒": "毯", "瓷": "瓷", "陶": "瓷", "石": "石", "漆": "漆", "塑": "塑",
}.items(), key=lambda kv: -len(kv[0]))


def family(word):
    """材质词 → 词族；未命中返回 None（check 报未映射材质）。"""
    if not word:
        return "默认"
    for w, fam in _WORDS:
        if w in word:
            return fam
    return None


def _s2l(c):
    c /= 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_lin(h, a=1.0):
    """#rrggbb（sRGB）→ 线性 RGBA。"""
    h = h.lstrip("#")
    return (_s2l(int(h[0:2], 16)), _s2l(int(h[2:4], 16)), _s2l(int(h[4:6], 16)), a)


def wall_segments(u0, u1, height, openings):
    """带洞的墙 = 开口之间的整段 + 开口下方 / 上方的条，不用布尔。

    墙的走向范围 [u0, u1]、墙高 height；openings 每项 (u0, u1, y0, y1)。返回 [(a, b, z0, z1)]。
    """
    cur, segs = u0, []
    for o in sorted(openings, key=lambda o: o[0]):
        a, b = max(o[0], u0), min(o[1], u1)
        if a > cur + 1e-6:
            segs.append((cur, a, 0.0, height))
        if o[2] > 1e-6:
            segs.append((a, b, 0.0, o[2]))
        if o[3] < height - 1e-6:
            segs.append((a, b, o[3], height))
        cur = max(cur, b)
    if cur < u1 - 1e-6:
        segs.append((cur, u1, 0.0, height))
    return segs


def point_in_poly(p, poly):
    """点是否在多边形里（射线法；poly = [(x, y), …]，凸凹都行）。"""
    inside = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


# ── 投影：相机基与画幅 ──
def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    n = math.sqrt(_dot(a, a))
    return (a[0] / n, a[1] / n, a[2] / n)


class Cam:
    """相机基：位置 pos、前向 f、右 r、上 u（都是三元组），竖直视场 fov。画幅百分比 y 从顶往下量。"""

    def __init__(self, pos, f, r, u, fov, aspect=ASPECT, far=FAR):
        """far 是视锥的远限（m）：整体在它之外的物件算画外。室外机位给 FAR_OPEN。"""
        self.pos, self.f, self.r, self.u = tuple(pos), tuple(f), tuple(r), tuple(u)
        self.fov, self.aspect, self.far = fov, aspect, far
        self.thv = math.tan(math.radians(fov) / 2)
        self.thh = self.thv * aspect

    @classmethod
    def look(cls, pos, look_at, fov, aspect=ASPECT, far=FAR):
        """从站位与注视点建相机基（同 Blender 的 to_track_quat('-Z', 'Y')）。"""
        f = _norm(_sub(look_at, pos))
        r = _norm(_cross(f, (0.0, 0.0, 1.0)))
        return cls(pos, f, r, _cross(r, f), fov, aspect, far)

    @property
    def half_h(self):
        """水平半视场（度）。"""
        return math.degrees(math.atan(self.thh))

    def basis(self, p):
        """点 → (前向深度, 右向, 上向)。"""
        d = _sub(tuple(p), self.pos)
        return _dot(d, self.f), _dot(d, self.r), _dot(d, self.u)

    def culled(self, pts):
        """全部角点都在视锥外。"""
        cs = [self.basis(p) for p in pts]
        return (all(z <= NEAR for z, _, _ in cs) or all(z >= self.far for z, _, _ in cs)
                or all(x - z * self.thh >= 0 for z, x, _ in cs) or all(x + z * self.thh <= 0 for z, x, _ in cs)
                or all(y - z * self.thv >= 0 for z, _, y in cs) or all(y + z * self.thv <= 0 for z, _, y in cs))

    def bbox(self, pts):
        """画幅百分比 [x, y, w, h]，y 向下；跨到相机身后的物件按整幅算。"""
        cs = [self.basis(p) for p in pts]
        if any(z <= NEAR for z, _, _ in cs):
            return [0, 0, 100, 100]
        pp = [(0.5 + x / (2 * z * self.thh), 0.5 - y / (2 * z * self.thv)) for z, x, y in cs]
        xs, ys = [p[0] for p in pp], [p[1] for p in pp]
        x0, x1, y0, y1 = max(0.0, min(xs)), min(1.0, max(xs)), max(0.0, min(ys)), min(1.0, max(ys))
        return [round(x0 * 100), round(y0 * 100), round((x1 - x0) * 100), round((y1 - y0) * 100)]

    def angle(self, p):
        """水平方向偏离前向的角度（度，右为正）；p = (x, y, z)。"""
        z, x, _ = self.basis((p[0], p[1], self.pos[2]))
        return math.degrees(math.atan2(x, z))

    def ray_dir(self, xp, yp):
        """画幅点（%，y 向下）→ 世界方向。"""
        a, b = (xp / 100 - 0.5) * 2 * self.thh, (0.5 - yp / 100) * 2 * self.thv
        return _norm(tuple(self.f[i] + self.r[i] * a + self.u[i] * b for i in range(3)))


def visible(scenes, sid):
    """物件声明的 scenes 变体里有没有这个 Scene；没声明的对全部 Scene 可见。"""
    return not scenes or sid in list(scenes)


def framing(it):
    """立绘安全区 R1 / R2 / R3，返回违规原因。it = {bbox, depth}。"""
    x, y, w, h = it["bbox"]
    d, bottom, cx = it["depth"], y + h, x + w / 2
    overlap = max(0, min(x + w, PORTRAIT_X[1]) - max(x, PORTRAIT_X[0]))
    rs = []
    if d < NEAR_R1 and bottom > FOOT_Y and overlap > OVERLAP_MAX and h > IMG_H_MIN:
        rs.append(f"R1脚区(底{bottom:.0f}% 叠{overlap:.0f}% 深{d}m 像高{h:.0f}%)")
    if d < NEAR_R2 and w * h / 100.0 > AREA_MAX and 15 < cx < 85 and bottom > 45:
        rs.append(f"R2大块({w * h / 100.0:.0f}%)")
    if d < NEAR_R2 and 32 < cx < 68 and h > CENTER_IMG_H and bottom > 45:
        rs.append(f"R3中央大件(像高{h:.0f}% 深{d}m)")
    return rs


def horizon_pct(pitch, fov, aspect=ASPECT):
    """视平线在画面高度的百分之几（从顶边往下量）；pitch 是俯角，度。"""
    return 100.0 * (0.5 - 0.5 * math.tan(math.radians(pitch)) / math.tan(math.radians(fov) / 2))


def pitch_max(fov, aspect=ASPECT):
    """契约内的最大俯角：俯仰至多 15°，且视平线不低于下限。"""
    p = math.degrees(math.atan((0.5 - HORIZON[0] / 100.0) * 2 * math.tan(math.radians(fov) / 2)))
    return max(0.0, min(PITCH_MAX, p))


# ── 提示词的色块对照与对话线 ──
MIN_AREA = 0.25                                 # 实际露出的面积不到画幅 0.25% 的不列（门缝里的一条边不算画内有它）
X3, Y3 = ("左", "中", "右"), ("上", "中", "下")


def third(v):
    """百分比 → 九宫格的下标 0 / 1 / 2。"""
    return min(2, max(0, int(v / 100 * 3)))


def pos_word(bbox):
    """包围盒中心落在画面九宫格的哪一格（y 从顶往下）。"""
    x, y, w, h = bbox
    return X3[third(x + w / 2)] + Y3[third(y + h / 2)]


def prompt_entries(res):
    """要交给出图模型的东西：(bbox, 名称, 露出面积)。物件按实际露出的面积过滤，左→右；加上在画内的门窗；
    室外机位再加上进画面的建筑外观件（外墙、屋檐、窗、门前平台、雨棚）。"""
    info = res.get("info", {})
    out = [(it["bbox"], it["name"], it.get("area", 0)) for it in info.get("items", [])
           if it["kind"] == "prop" and it.get("area", 0) >= MIN_AREA]
    out += [(o["bbox"], o["name"], 100.0) for o in info.get("openings", []) if o.get("bbox")]
    out += [(f["bbox"], f["name"], f.get("area", 0)) for f in info.get("facade") or []
            if f.get("bbox") and f.get("area", 0) >= MIN_AREA]
    return sorted(out, key=lambda e: (e[0][0], e[0][1]))


def facade_note(res):
    """室外机位的色块对照后面的一句：告诉出图模型那块灰白是什么。画面里没有外观件就不写。"""
    fac = [f for f in res.get("info", {}).get("facade") or [] if f.get("bbox")]
    if not fac:
        return ""
    n = max(f.get("level", 1) for f in fac)
    return f"参考图里的外墙、屋檐和窗是这栋{'单层' if n == 1 else f' {n} 层'}建筑的外立面，平屋顶。\n"


def mapping_line(res):
    """色块对照，按九宫格归并：左下：单人床、床头小板凳；中下：旧电脑桌…… 外景机位后面跟一句建筑的概况。"""
    cells = {}
    for bbox, name, _ in prompt_entries(res):
        cell = cells.setdefault(pos_word(bbox), [])
        if name not in cell:
            cell.append(name)
    parts = [f"{p}：{'、'.join(cells[p])}" for p in sorted(cells, key=lambda p: (X3.index(p[0]), Y3.index(p[1])))]
    return f"参考图是色块布局图，各色块是什么（位置按画面方向）：{'；'.join(parts)}。\n" + facade_note(res) if parts else ""


def behind_dialogue(bbox):
    """投影框是不是整个在对话线以下（游戏里被对话框盖住）。"""
    return bbox[1] >= DIALOG_TOP


def dialogue_hits(items):
    """进提示词的物件里，整个落在对话框后面的名字。组合家具的几个部件同名，有一件露在对话线以上就不算。"""
    seen = {}
    for it in items:
        if it["kind"] != "prop" or it.get("area", 0) < MIN_AREA:
            continue
        seen[it["name"]] = seen.get(it["name"], True) and behind_dialogue(it["bbox"])
    return sorted(name for name, hit in seen.items() if hit)


def is_seating(name):
    """名字是不是坐具与桌台（进「CHECK_ 坐具桌台」行）：名字里带椅子、桌子这类词，并且不是灯、罩、架、柜这类挂在上面的东西。"""
    return any(w in name for w in SEATING_WORDS) and not name.endswith(SEATING_NOT)


def seating_summary(parts):
    """画内的坐具与桌台汇总成读数（check.json 的 info.seating）。parts 每项 (名字, 材质词, 件的键, 露出面积)；
    同名并成一样：材质词去重、件数按件的键数、露出面积相加；露出面积大的在前，一样大按名字。"""
    agg = {}
    for name, mat, key, area in parts:
        s = agg.setdefault(name, [set(), set(), 0.0])
        s[0].add(mat or "未写材质")
        s[1].add(key)
        s[2] += area
    return [dict(name=n, materials=sorted(m), count=len(k), area=round(a, 1)) for n, (m, k, a) in
            sorted(agg.items(), key=lambda kv: (-kv[1][2], kv[0]))]


def seating_line(seating):
    """「CHECK_ 坐具桌台」行的正文：画内的坐具与桌台每样一项——名字[材质词]×件数，露出面积大的在前；没有就返回空串。
    给 scene-designer 扫一眼家具合不合这个场所（规程 blend-build-v2 第 7 节）：这里只点名，合不合由看的人判。"""
    return " ".join(f"{s['name']}[{'/'.join(s['materials'])}]×{s['count']}" for s in seating or [])


# ── 界面区 ──
def slot_shapes(w, h):
    """界面区的形状表：立绘三槽（粗线 = 中位大小，细线 = 偏大）与对话框。

    返回 [(x0, y0, x1, y1, 颜色, 不透明度)]，都是实心矩形，像素坐标、顶左为原点；按顺序画，后面的压前面的。
    渲染总览在内存里按它叠界面区；dashboard 页面上叠在参考图与成图上的那张图也由它出（slot_svg）。
    """
    k = w / float(RES[0])
    t = max(2, round(w / 500))
    dy = h - int(round(DIALOG_H * k))                        # 对话框顶边
    out = []
    for (sw, top), thick, alpha in ((PORTRAIT_BOXES[1], 1, 0.4), (PORTRAIT_BOXES[0], t, 0.85)):
        yt = int(round(top * k))
        for x0 in (PORTRAIT_INSET * RES[0], (RES[0] - sw) / 2.0, RES[0] - sw - PORTRAIT_INSET * RES[0]):
            xl, xr = int(round(x0 * k)), int(round((x0 + sw) * k))
            for x in (xl, xr):                               # 侧边画到对话框顶边为止，再往下被对话框盖住
                out.append((x - thick, yt, x + thick, dy, "39d0ff", alpha))
            out.append((xl, yt - thick, xr, yt + thick, "39d0ff", alpha))
    out.append((0, dy, w, h, "ff4fd8", 0.22))
    out.append((0, dy - t, w, dy + t, "ff4fd8", 0.85))
    return out


def slot_svg(w=RES[0], h=RES[1]):
    """界面区的叠加图（一段 svg）：画幅是 w × h，铺在参考图或成图上按比例缩放就对得上。
    dashboard 节点卡与审阅页叠界面区用这一份，形状只出自 slot_shapes。"""
    rects = "".join(f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="#{c}" fill-opacity="{a}"/>'
                    for x0, y0, x1, y1, c, a in slot_shapes(w, h))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" preserveAspectRatio="none" '
            f'aria-hidden="true" focusable="false">{rects}</svg>')


if __name__ == "__main__":
    if sys.argv[1:] != ["--slot-svg"]:
        sys.exit("用法：python blend_rules.py --slot-svg    # 打印界面区的叠加图（svg），dashboard 用")
    print(slot_svg())

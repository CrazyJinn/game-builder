# 把立绘视频装进游戏（正式场景直接生效）：成品帧归一化到游戏里静态立绘的坐标 + 拼雪碧图 + 改清单。
# 属于 skill standing-video-finish（批准之后的那半程）；一般不直接调，由同目录的 finish.py 编排（抠像 → 写图 → 调本脚本）。
#
# 关键：动画帧必须归一化到游戏里立绘的坐标，否则大小位置和正常游戏对不上。静态立绘在这里只当定位基准：
#   游戏里的静态立绘（99_game/assets/portraits/<键>.png）不是原画：发布前由 99_game/tools/process_portrait.py 处理过——
#   人物前景（alpha > 127）缩放到正好 1200 像素高，垂直贴顶贴底裁掉上下空白，水平以双眼为中心左右对称取窗口。
#   运行时再把这张图拉到槽位高度显示。这里从「末帧那张立绘贴在生成画布底部」的透明合成图快照（endpoints/last_rgba.png，
#   对齐首尾帧时存的，在工作区的节点目录下）算出同一个缩放比和裁剪位置（水平锚直接用游戏里那张静态立绘的左缘反推），
#   对动画的每一帧做同样的变换：
#     - 基准是末帧那张立绘，所以动画落在游戏里的位置就是这张静态立绘原来的位置（同一个角色有动画、没动画的变体切换时不会跳）；
#     - 画布 = 静态立绘的窗口 + 四周余量，窗口按内容开（2026-11-30 用户裁定）：左右在锚点或动作伸出静态窗口时加宽，
#       上沿取静态窗口顶与「整段人物最高点 − 6 px」里较高的那个——生成时垫在头顶的空白余量不整段带进游戏；
#     - 画布相对静态立绘「四边各多出多少」（左、上、右、下）写进清单条目的 "pad"，运行时按槽位换算；
#     - 雪碧图的每一格都是成品帧本身，末帧那一格也是模型出的那一帧，不换成静态立绘
#       （2026-11-29 用户裁定：真立绘、静态立绘都不需要换上去）。
#   清单条目带 "from_anchor": true——运行时按「锚点 → 立绘」的语义播：槽里换成这个键时从上一张画面淡入到第 0 帧，一路播到末帧就停在
#   这一帧上；同一个键的下一句不动（2026-12-03 用户裁定：同键保持、换键才播）。条目恒为单组——一段立绘只有一段视频。
#
# 用法（从项目根跑）：
#   python -I install.py --plan <plan.json> [--only <立绘键,…>] [--dry-run] [--max-side 4096] [--fade 0.15]
# 装哪些：清单里视频节点已批准（status=11）且**已抠像**的段。已批准但还没抠像的跳过并提示（先抠像：finish.py run）；
#   待审（10）的不装——先审批、后进游戏（用户 2026-11-29 裁定「只放行 11 的」）。
# 摘哪些：游戏清单里挂着的立绘视频条目，视频节点已经不是 11 的（被驳回或级联作废的 -1、待审 10、立绘节点没了）会被摘掉、
#   雪碧图删掉——不管它在不在这次的清单里（清单是一批一段的，摘除不能只盯着当前这一份）。所以驳回之后重跑一次，那段就从游戏里下去。
#   归一化用的参照图 endpoints/last_rgba.png 不在视频节点的目录里，在工作区的节点目录下（2026-11-30 用户裁定：端点图一并挪进
#   .cache/char-stand-video/）；工作区被清掉之后已装的段重装不了（「找不到端点合成图」），只能重新生成。
#   立绘节点确实不在图里才按「立绘没了」摘；只是上游链断了的不动，交给用户。
# 一段出问题不拖累别的段：每一段单独兜异常，跳过 / 失败的段在末尾汇总，退出码 1。雪碧图先写临时目录、全部成功才顶替旧文件。
import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import sys

import cv2
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
# 公共模块（common / graph：路径、hexid、Cypher）在上游 skill char-stand-video 里，两个 skill 共用一份，依赖方向只有「本 skill → 上游」
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "char-stand-video", "scripts")))
import common  # noqa: E402
import graph  # noqa: E402

SHEET_REL = "assets/portraits_anim/"
MARGIN = 6          # 窗口往加宽那侧多留的像素（alpha > 127 的范围之外给抗锯齿边缘留余地）


def frames_sig(frames_dir):
    """成品帧的指纹：各帧文件名、大小、修改时间的 sha256（取前 16 位）。装进游戏时记进安装报告，
    之后拿它判断「游戏里装的是不是现在这一版成品帧」——重做过抠像、指纹变了就要重装。
    不算内容哈希：39 帧上百 MB，逐帧读太慢；帧文件只会被抠像整体替换，不会被单独改动。"""
    h = hashlib.sha256()
    for p in common.frame_files(frames_dir):
        st = os.stat(p)
        h.update(("%s|%d|%d\n" % (os.path.basename(p), st.st_size, st.st_mtime_ns)).encode("utf-8"))
    return h.hexdigest()[:16]


def norm_params(ref, static):
    """从「立绘原画贴在生成画布底部的透明合成图」和游戏里那张静态立绘，算出「画布坐标 → 静态立绘画布坐标」的变换。
    复刻 process_portrait.normalize_head 的前半段（不跑人脸检测，水平锚用静态立绘的左缘反推）。"""
    alpha = ref[..., 3]
    ys, xs = np.nonzero(alpha > 127)
    if len(xs) == 0:
        raise SystemExit("立绘合成图没有不透明像素")
    person_h = float(ys.max() - ys.min())
    s = common.DEFAULTS["person_h"] / person_h
    H, W = alpha.shape
    new_w, new_h = max(1, int(round(W * s))), max(1, int(round(H * s)))
    interp = cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR
    scaled = cv2.resize(ref, (new_w, new_h), interpolation=interp)
    a2 = scaled[..., 3]
    ys2, xs2 = np.nonzero(a2 > 127)
    bot, lf = int(ys2.max()), int(xs2.min())
    sxs = np.nonzero(static[..., 3] > 127)[1]
    if not len(sxs):
        raise SystemExit("静态立绘没有不透明像素")
    x0 = lf - int(sxs.min())                  # 缩放后图像第 lf 列 = 静态图第 0 列
    h_s, w_s = static.shape[:2]
    top = bot - h_s + 1                       # 窗口按脚底对齐（静态立绘是人物贴顶贴底的，脚底是着地基准）
    return {"s": s, "new_w": new_w, "new_h": new_h, "interp": interp, "top": top, "bot": bot, "x0": x0, "w_s": w_s, "h_s": h_s}


def scaled_pm(frame, p):
    """一帧缩放到归一化尺度。在预乘 alpha 空间里重采样（透明像素里存的 RGB 不会渗进边缘），返回 float32 预乘图。"""
    return cv2.resize(common.to_pm(frame), (p["new_w"], p["new_h"]), interpolation=p["interp"])


def crop_pad(img, r0, r1, c0, c1):
    """按 [r0, r1) × [c0, c1) 取窗口，越界部分补 0。"""
    out = np.zeros((r1 - r0, c1 - c0) + img.shape[2:], img.dtype)
    rr0, rr1 = max(r0, 0), min(r1, img.shape[0])
    cc0, cc1 = max(c0, 0), min(c1, img.shape[1])
    if rr1 > rr0 and cc1 > cc0:
        out[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0] = img[rr0:rr1, cc0:cc1]
    return out


def normalize_clip(frames_dir, static_path, ref):
    """把一段动画的所有帧变换到游戏里静态立绘的坐标。返回 (cells, info)。
    frames_dir 里是画布尺寸的成品帧（上方是生成时留的头顶余量，透明）。
    尺度与静态窗口的位置由 ref 算出：末帧那张立绘贴在生成画布底部的透明合成图快照（endpoints/last_rgba.png，
    工作区节点目录下必留的三件套之一）。
    缩放后的帧就是动画画布，窗口按内容开：左右从静态窗口两侧按各帧实际伸出的范围加宽；上沿取静态窗口顶与人物最高点 − MARGIN
    里较高的那个（头顶的空白余量不整段带进游戏）；下沿到脚底（脚底以下的空白裁掉）。加宽的那侧多留 MARGIN。"""
    files = common.frame_files(frames_dir)
    if not files:
        raise SystemExit("在 %s 下没找到 f_*.png" % frames_dir)
    static = common.imread_rgba(static_path)
    if ref.shape[:2] != common.imread_rgba(files[0]).shape[:2]:
        raise SystemExit("成品帧与端点合成图（endpoints/last_rgba.png）尺寸不一致——成品帧和端点图不是同一版、同一画布")
    p = norm_params(ref, static)
    x0, x1 = p["x0"], p["x0"] + p["w_s"] - 1
    top, bot = p["top"], p["top"] + p["h_s"] - 1
    pm = [scaled_pm(common.imread_rgba(f), p) for f in files]
    lf_min, rt_max, top_min, bot_max = 10 ** 9, -1, 10 ** 9, -1
    for sc in pm:
        ys, xs = np.nonzero(sc[..., 3] > 127.0 / 255.0)
        if not len(xs):
            continue
        lf_min, rt_max = min(lf_min, int(xs.min())), max(rt_max, int(xs.max()))
        top_min, bot_max = min(top_min, int(ys.min())), max(bot_max, int(ys.max()))
    c0, c1 = min(x0, lf_min - MARGIN), max(x1, rt_max + MARGIN)
    # 画布上沿按内容定（2026-11-30 用户裁定）：取「静态立绘窗口的顶」与「整段人物最高点再往上 MARGIN」里较高的那个。
    # 生成时垫在头顶上方的空白（192 px，折回游戏坐标约 200 px）不整段带进游戏——它只是给抬头留的余量，没人抬头就是透明的，
    # 带进去白白撑高贴图。以前上沿恒在整帧的第 0 行，头顶余量翻倍之后每段贴图反而会变高。横向早就这么做了（左右按内容加宽）。
    r0, r1 = min(top, top_min - MARGIN), max(bot + 1, bot_max + 1 + MARGIN)
    pad = [x0 - c0, top - r0, c1 - x1, (r1 - 1) - bot]
    # 每一格都是成品帧本身，末帧那一格也是模型出的那一帧（不换成静态立绘）：游戏里播完就停在末帧上，全程没有切换
    cells = [common.from_pm(crop_pad(sc, r0, r1, c0, c1 + 1)) for sc in pm]
    # 核对：用同一变换处理立绘合成图本身，和游戏里那张比几何是否一致——
    # 外接框四边（人物最高/最低/最左/最右）与实心范围的交并比。不比逐像素颜色：成品帧是带着头顶余量做预乘缩放的，
    # 游戏静态图是不带余量的原画直接缩放，两者重采样的相位差不到一个像素，高对比细线两侧的半透明像素会差出几十级，
    # 但位置没有偏（23 张实测：外接框四边最多差 1 行，任何整数平移都不能让两者更接近）。
    again = common.from_pm(crop_pad(scaled_pm(ref, p), top, bot + 1, x0, x1 + 1))
    sa, ss = again[..., 3] > 127, static[..., 3] > 127
    ya, xa = np.nonzero(sa)
    ys, xs = np.nonzero(ss)
    if not len(xa) or not len(xs):
        raise SystemExit("立绘合成图或静态立绘经变换后没有不透明像素")
    box_a = [int(ya.min()), int(ya.max()), int(xa.min()), int(xa.max())]
    box_s = [int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())]
    iou = float((sa & ss).sum()) / max(float((sa | ss).sum()), 1.0)
    solid = (again[..., 3] >= 250) & (static[..., 3] >= 250)
    sd = np.abs(again[..., :3].astype(np.int16) - static[..., :3].astype(np.int16))[solid]
    check = {"box_mine": box_a, "box_static": box_s, "box_diff": [a - b for a, b in zip(box_a, box_s)],
             "iou": round(iou, 4), "solid_mean_diff": round(float(sd.mean()), 3) if sd.size else None,
             "solid_max_diff": int(sd.max()) if sd.size else None}
    # 几何闸门两道：外接框差 ≤1px（几何对准，主判据）+ alpha 交并比下限（防装错图）。
    # IoU 下限 0.97（2026-12-03 由 0.99 放宽）：两条重采样管线（process_portrait vs 这里的
    # norm_params）对同一张原画的边缘 matte 有 ~0.4–1.8% 的固有噪声，框差为 0 的段也会
    # 卡在 0.982–0.991——真实错装（错误原画/错位）IoU 会远低于 0.97，闸门依然有效。
    check["ok"] = bool(max(abs(v) for v in check["box_diff"]) <= 1 and iou >= 0.97)
    info = {"s": round(p["s"], 4), "static_wh": [p["w_s"], p["h_s"]], "canvas_wh": [c1 - c0 + 1, r1 - r0], "pad": pad,
            "frames": len(files),
            "content_bbox": [lf_min - c0, top_min - r0, rt_max - c0, bot_max - r0],      # 整段不透明范围在画布里的位置
            "head_margin_px": int(top_min - r0),          # 整段人物最高点离画布上沿多少（按内容裁之后恒 ≥ MARGIN）
            "head_gap_px": int(top_min),                  # 整段人物最高点离「生成画布的上沿」多少（游戏坐标）：越小越可能被生成画布裁到
            "feet_below_canvas_px": int(max(0, bot_max - bot)),
            "check_last_vs_static": check}
    return cells, info


def build_sheets(cells, out_path, max_side):
    """把 cells 拼成一张或多张雪碧图（每张不超过 max_side 见方）。返回 parts 列表（含 _ 开头的内部字段）。"""
    ch, cw = cells[0].shape[:2]
    cols = max(1, max_side // cw)
    rows = max(1, max_side // ch)
    per = cols * rows
    parts = []
    for s, start in enumerate(range(0, len(cells), per)):
        chunk = cells[start:start + per]
        c_s = min(cols, -(-len(chunk) // rows))
        path = out_path if s == 0 else re.sub(r"\.png$", "_%d.png" % (s + 1), out_path)
        sheet = np.zeros((ch * rows, cw * c_s, 4), np.uint8)
        for i, cell in enumerate(chunk):
            r, c = divmod(i, c_s)
            sheet[r * ch:(r + 1) * ch, c * cw:(c + 1) * cw] = cell
        Image.fromarray(sheet, "RGBA").save(path, compress_level=6)
        parts.append({"sheet": SHEET_REL + os.path.basename(path), "cols": c_s, "rows": rows, "frames": len(chunk),
                      "_file": path, "_size": os.path.getsize(path), "_px": [sheet.shape[1], sheet.shape[0]]})
    return parts


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="把已批准并已抠像的立绘视频装进游戏（正式场景直接生效）")
    ap.add_argument("--plan", required=True, help="清单 plan.json（finish.py 写的；立绘键 → 视频节点 / 产物目录）")
    ap.add_argument("--only", default=None, help="只处理这些立绘键（逗号分隔）")
    ap.add_argument("--max-side", type=int, default=4096, help="每张雪碧图的最长边上限（像素）")
    ap.add_argument("--fade", type=float, default=common.DEFAULTS["fade"], help="每段从当前画面淡入到第 0 帧的秒数")
    ap.add_argument("--dry-run", action="store_true", help="只打印会装什么、会摘掉什么，不改任何文件")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)
    game = os.path.join(root, "99_game")
    manifest_path = os.path.join(game, "data", "portrait_anims.json")
    sheet_dir = os.path.join(game, "assets", "portraits_anim")

    plan = common.load_json(args.plan)
    if not plan:
        raise SystemExit("读不到清单 %s" % args.plan)
    manifest = common.load_json(manifest_path)
    if manifest is None:
        raise SystemExit("找不到清单 %s" % manifest_path)
    actions = manifest.setdefault("actions", {})
    report_path = os.path.join(common.work_dir(root), "install_report.json")
    report = common.load_json(report_path, {}) or {}
    only = set(x.strip().lower() for x in args.only.split(",")) if args.only else None
    # 清单可能过时：从图里重取一遍视频节点的状态。查两批——
    #   这次清单里的段（要装的）；
    #   游戏清单里已经装着、但不在这次清单里的立绘视频条目（只查状态：被驳回 / 作废的要摘掉，其余不动）。
    plan_clips, plan_anoms = graph.fetch_clips([c["stand"] for c in plan["clips"]], {}, root)
    anom_of = {a["stand"]: a["why"] for a in plan_anoms}
    plan_keys = {c["key"] for c in plan_clips}
    others = [k for k, e in actions.items() if isinstance(e, dict) and bool(e.get("from_anchor")) and k not in plan_keys]
    more, _ = graph.fetch_clips([common.from_hexid(k) for k in others], {}, root) if others else ([], [])
    jobs, stale, not_ready = [], [], []
    for c in plan_clips + more:
        in_plan = c["key"] in plan_keys
        if only and c["key"].lower() not in only:
            continue
        e = actions.get(c["key"])
        is_fl = isinstance(e, dict) and bool(e.get("from_anchor"))
        if c["v_status"] != 11:
            # 这个键的视频还没批准（待审 10）、或已被驳回 / 级联作废（-1）、或还没生成：不装。
            # 游戏里如果还挂着它的立绘视频条目，就摘掉——所以被驳回的段，重跑一次安装就下去了
            if is_fl:
                stale.append(c)
            continue
        if in_plan and c["out_dir"]:
            if c["stand"] in anom_of:
                not_ready.append((c, "图结构异常：%s" % anom_of[c["stand"]]))
            else:
                jobs.append(c)
    # 清单里有、但图里查不到的立绘（被删了，或上游链断了）
    found = {c["key"] for c in plan_clips}
    for c in plan["clips"]:
        if c["key"] not in found and (not only or c["key"].lower() in only):
            not_ready.append((c, "图里查不到它的上游链（IllusDesign / DesignSheet / Character）"))
    # 清单里挂着、但这次查不到的条目：立绘节点或视频节点确实不在图里了才摘（「查不到」不等于「没了」——上游链断了
    # fetch_clips 也取不回；摘除会删雪碧图，先单独确认）。只是上游链断的不动，报出来。
    gone = [k for k in others if k not in {c["key"] for c in more}]
    if gone:
        ids = [common.from_hexid(k) for k in gone]
        nv = {r["id"]: r["n"] for r in common.cypher(
            "MATCH (st:StandingIllustration) WHERE st.id IN [%s] "
            "OPTIONAL MATCH (st)-[:produces]->(v:StandingVideo) RETURN st.id AS id, count(v) AS n LIMIT 200"
            % ", ".join(common.q(i) for i in ids), root)}
        for k in gone:
            sid = common.from_hexid(k)
            if only and k.lower() not in only:
                continue
            if sid not in nv:
                stale.append({"key": k, "who": "（立绘已不在图里）", "variant": "", "v_status": None})
            elif nv[sid] == 0:
                stale.append({"key": k, "who": "（视频节点已不在图里）", "variant": "", "v_status": None})
            else:
                print("!! %s 的立绘和视频节点都还在图里，但上游链断了（查不到角色 / 着装）——不摘游戏里的条目，先修图" % k)
    skipped = ["%s %s（%s）" % (c["who"], c["variant"], common.STATUS_TEXT.get(c["v_status"], "没有视频节点"))
               for c in plan_clips if c["v_status"] != 11 and (not only or c["key"].lower() in only)]
    if skipped:
        print("视频节点未到 11、不装: %s" % "；".join(skipped))
    if stale:
        print("%s要从游戏里摘掉的立绘视频条目（视频节点已不是已批准状态）: %s" % (
            "[演练] " if args.dry_run else "",
            "；".join("%s %s（%s，%s）" % (c["who"], c["variant"], c["key"], common.STATUS_TEXT.get(c["v_status"], "没有节点"))
                      for c in stale)))
        if not args.dry_run:
            for c in stale:
                actions.pop(c["key"], None)
                report.pop(c["key"], None)
                for old in glob.glob(os.path.join(sheet_dir, "%s_vid*.png*" % c["key"])):
                    os.remove(old)
    if not jobs:
        if not stale:
            print("没有可装的段（清单里没有「已批准且已抠像」的视频）")
            return 0
        if args.dry_run:
            print("[演练] 真正安装时会把上面 %d 个条目从游戏里摘掉；演练不改任何文件" % len(stale))
            return 0
        with open(manifest_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
            f.write("\n")
        common.save_json(report_path, report)
        print("清单已更新: %s（这次只摘掉了 %d 个条目）" % (manifest_path, len(stale)))
        return 0
    print("只装已批准（status=11）并已抠像的，正式场景直接生效；被驳回的段重跑一次安装就从游戏里下去")
    print("帧归一化到游戏里静态立绘的坐标（人物高 1200，与 process_portrait.py 一致），基准 = 末帧；每张雪碧图不超过 %d 像素"
          % args.max_side)
    total_px, total_mb, n_sheets, n_done = 0, 0.0, 0, 0
    for c in jobs:
        key, od = c["key"], common.abs_path(root, c["out_dir"])
        tag = "%s %s（%s）" % (c["who"], c["variant"], key)
        try:
            static_path = common.abs_path(root, c["static"])
            if not os.path.exists(static_path):
                not_ready.append((c, "游戏里找不到静态立绘 %s（所在章还没发布？）" % c["static"]))
                continue
            frames_dir = os.path.join(od, "frames")
            if not common.frame_files(frames_dir):
                not_ready.append((c, "已批准但还没抠像（frames/ 是空的）——先 finish.py run 抠像"))
                continue
            # 参照图 = 末帧那张立绘贴在生成画布底部的透明合成图快照（对齐首尾帧时存的 endpoints/last_rgba.png），
            # 尺度与静态窗口的位置都从它量。它在工作区的节点目录下（必留的三件套里，common.endpoints_dir），
            # 不在视频节点的目录里；原片清理之后照样留着，所以照样能重装。
            # 以前是拿立绘原画 + 头顶余量在这里重拼：画布一换尺寸就对不上成品帧的形状，
            # 而且立绘原画在生成之后被重做过的话，会悄悄按新原画去摆旧视频。快照才是「这段视频当初对齐时用的那张图」。
            ep = common.endpoints_dir(od, c.get("video_hexid") or key, None, root)
            ref_path = os.path.join(ep, "last_rgba.png")
            if not os.path.exists(ref_path):
                not_ready.append((c, "找不到端点合成图 endpoints/last_rgba.png（工作区节点目录下必留的三件套之一：%s）——缺了只能重新生成" % ep))
                continue
            ref = common.imread_rgba(ref_path)
            align = common.load_json_safe(os.path.join(ep, "align.json"), {}) or {}
            cells, info = normalize_clip(frames_dir, static_path, ref)
            l, t, r, b = info["pad"]
            chk = info["check_last_vs_static"]
            if not chk["ok"]:
                not_ready.append((c, "用同一变换处理立绘原画，几何上与游戏里的静态立绘对不上（外接框差 %s、交并比 %s）"
                                   "——游戏里的静态立绘不是由当前原画发布的？重新发布所在章后再装" % (chk["box_diff"], chk["iou"])))
                continue
            if args.dry_run:
                print("[演练] %s：%d 帧；缩放比 %.4f；静态立绘 %dx%d → 画布 %dx%d（左 %d / 上 %d / 右 %d / 下 %d）；"
                      "画布上沿在整段人物最高点上方 %d px（人物最高点离生成画布上沿 %d px）；对齐口径 %s；清单里这个键现在是 %s" % (
                          tag, info["frames"], info["s"], info["static_wh"][0], info["static_wh"][1],
                          info["canvas_wh"][0], info["canvas_wh"][1], l, t, r, b, info["head_margin_px"], info["head_gap_px"],
                          align.get("mode"), "有条目（将被替换）" if key in actions else "没有条目"))
                continue
            # 雪碧图先写进临时目录，全部写成功再顶替旧文件：中途出错不会留下「清单指着、文件已删」的半成品
            tmp_dir = os.path.join(sheet_dir, "_tmp_%s" % key)
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir)
            os.makedirs(tmp_dir)
            try:
                parts = build_sheets(cells, os.path.join(tmp_dir, "%s_vid.png" % key), args.max_side)
                for old in glob.glob(os.path.join(sheet_dir, "%s_vid*.png*" % key)):
                    os.remove(old)              # 这次张数可能更少，不清会留下不再被引用的文件
                for fn in sorted(os.listdir(tmp_dir)):
                    os.replace(os.path.join(tmp_dir, fn), os.path.join(sheet_dir, fn))
            finally:
                if os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir)
            clean = [{k: v for k, v in p.items() if not k.startswith("_")} for p in parts]
            entry = clean[0] if len(clean) == 1 else {"sheets": clean}
            entry.update({"fps": float(common.DEFAULTS["fps"]), "hold_last": True, "from_anchor": True, "fade": args.fade})
            if any(v != 0 for v in (l, t, r, b)):
                entry["pad"] = [l, t, r, b]
            actions[key] = entry
            report[key] = {"who": c["who"], "variant": c["variant"], "video": c["video"], "out_dir": c["out_dir"],
                           "frames": info["frames"], "pad": [l, t, r, b], "canvas_wh": info["canvas_wh"],
                           "static_wh": info["static_wh"], "content_bbox": info["content_bbox"],
                           "head_gap_px": info["head_gap_px"],       # 整段人物最高点离生成画布上沿多少（游戏坐标）
                           "frames_sig": frames_sig(frames_dir),
                           "installed": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            n_done += 1
            n_sheets += len(parts)
            total_mb += sum(p["_size"] for p in parts) / 2 ** 20
            total_px += sum(p["_px"][0] * p["_px"][1] for p in parts)
            print("%s：%d 帧 → %d 张雪碧图 | 缩放比 %.4f | 静态立绘 %dx%d → 画布 %dx%d | pad 左 %d / 上 %d / 右 %d / 下 %d | "
                  "人物最高点离生成画布上沿 %d px | 口径 %s" % (
                      tag, info["frames"], len(parts), info["s"], info["static_wh"][0], info["static_wh"][1],
                      info["canvas_wh"][0], info["canvas_wh"][1], l, t, r, b, info["head_gap_px"], align.get("mode")))
        except SystemExit as exc:               # normalize_clip 里的硬性检查（尺寸不一致、没有不透明像素）
            not_ready.append((c, str(exc)))
        except Exception as exc:                # noqa: BLE001  一段出错不拖累别的段
            not_ready.append((c, "%s: %s" % (type(exc).__name__, exc)))
    if not_ready:
        print("\n没装的 %d 段（其余照装）：" % len(not_ready))
        for c, why in not_ready:
            print("  !! %s %s（%s）：%s" % (c.get("who", ""), c.get("variant", ""), c.get("key", ""), why))
    if args.dry_run:
        return 0
    if n_done or stale:
        with open(manifest_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
            f.write("\n")
        common.save_json(report_path, report)
    if n_done:
        print("清单已更新: %s（顶层 scale = %s）；这次装了 %d 段、%d 张雪碧图共 %.1f MB，显存里未压缩约 %.0f MB"
              % (manifest_path, manifest.get("scale"), n_done, n_sheets, total_mb, total_px * 4 / 2 ** 20))
        print("下一步：雪碧图是新文件，要让 Godot 导入一次（先关编辑器），再跑 verify_install.py 验证：")
        print('  "%s" --headless --import --path 99_game' % common.DEFAULTS["godot"])
        print("  python -I verify_install.py")
    return 1 if not_ready else 0


if __name__ == "__main__":
    sys.exit(main())

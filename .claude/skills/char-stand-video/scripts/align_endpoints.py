"""首尾帧对齐合成：把锚点立绘（首帧）和表情立绘（末帧）合成到同一张生成画布上。

为什么要对齐：视频模型拿两张各自独立的图，只有当两张图里的人物是同一尺度、站在同一条脚线上、
眼睛在同一条竖线上时，它补出来的中间帧才不会让人物忽大忽小、左右漂移。

口径（与游戏里静态立绘的归一化一致，见 99_game/tools/process_portrait.py normalize_head）：
  末帧 = 表情立绘原画原样放在画布底部（上方垫 top_pad 像素键色）。游戏里这张立绘就是「人物外接框缩到 1200 高、
         贴顶贴底、以双眼为中心取窗」显示的，所以成品末帧经过同一个变换就是它在游戏里的位置。
  首帧 = 锚点缩放 k 倍后，脚底线与末帧对齐，双眼中心的 x 与末帧对齐（末帧的眼位从游戏里那张静态立绘反推）。
         k 的两种取法：
           bbox  外接框等高（锚点人物高 = 立绘人物高）。所有视频的第 0 帧里锚点的纵向位置和尺度因此完全一致。
           eye   「眼中心到脚底」等长。用于举手的立绘——它的外接框不是头到脚（手举过头顶），按外接框等高会让
                 锚点偏大、片中人物缩小约 7%。auto 时由「立绘的眼到脚底距离 / 同着装已批准变体的中位数 < raised_ratio」判定。
  两种口径下，双眼中心的 x 都用同一个值，所以同一段视频里锚点与立绘的眼位重合。

用法（从项目根跑）：
  python -I align_endpoints.py --anchor <锚点.png> --stand <立绘原画.png> --static <99_game/assets/portraits/<键>.png>
         --out <端点目录> --run <运行名> [--outfit <着装档案.json>] [--mode auto|bbox|eye]
         [--comfy-input <ComfyUI/input 目录>] [--size 1024x1536] [--sigma 0.75] [--top-pad 192] [--bg 00FF00] [--soft 48,160]
产物（都在 --out 下，都是生成画布的尺寸）：first.png / last.png（键色底，喂给模型）、first_rgba.png / last_rgba.png（透明底，
抠像后量首尾帧还原度、出对比图用）、align.json（口径、缩放、眼位、外接框、余量）。给了 --comfy-input 就把两张键色底图拷进去并校验一致。

画幅（2026-11-30 用户裁定 D9）：--size 是立绘原画的画幅（1024×1536），**量测与对齐全部在这个坐标系里做，一步不改**——
k 是比值，YuNet 在 1024 宽的脸上更稳，着装档案里的中位数也是在这个画幅上量的。合成完再把整张图按 --sigma 缩到生成画幅
（0.75 → 768×1152，贴 MiniMax H3 的训练域：短边 768、长边 ≤ 1344），最后在上方垫 --top-pad 的键色余量 → 768×1344。
所以 align.json 里的像素字段（外接框、眼位、脚底、余量）都是源画幅坐标，换算成生成画布坐标乘 sigma；
只有 canvas / top_pad 是生成画布坐标。"""
import argparse
import json
import os
import shutil
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402


def stand_frame(x_rgba, static, person_h):
    """末帧一侧的量：人物外接框、游戏归一化的缩放比、从静态立绘反推的双眼中心 x（画布坐标，未垫头顶余量）。"""
    bb = common.bbox_alpha(x_rgba)
    if bb is None:
        raise SystemExit("立绘原画没有不透明像素")
    top, bot, lf, rt = bb
    hx = float(bot - top)
    s = person_h / hx                                   # 与 norm_params 同式：1200 / 人物外接框高
    H, W = x_rgba.shape[:2]
    nw, nh = max(1, int(round(W * s))), max(1, int(round(H * s)))
    scaled = cv2.resize(x_rgba, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    ys2, xs2 = np.nonzero(scaled[..., 3] > 127)
    sxs = np.nonzero(static[..., 3] > 127)[1]
    if not len(sxs) or not len(xs2):
        raise SystemExit("静态立绘或缩放后的立绘没有不透明像素")
    x0 = int(xs2.min()) - int(sxs.min())                # 静态图第 0 列 = 缩放后图像第 x0 列
    w_s = static.shape[1]
    cx_scaled = x0 + (w_s - 1) / 2.0                    # 静态图以双眼中心为中心取窗 → 窗口中线就是眼位
    return {"bbox": [top, bot, lf, rt], "person_h": hx, "s": s, "x0": x0, "static_w": w_s,
            "eye_x": cx_scaled / s, "feet_y": bot}


def build(args, root):
    W, H = common.parse_size(args.size)          # 立绘原画画幅：量测与对齐都在这个坐标系里
    sigma = float(args.sigma)                    # 源画幅 → 生成画幅的缩放
    W2, H2 = int(round(W * sigma)), int(round(H * sigma))
    pad = args.top_pad                           # 生成画布上方垫的键色余量（生成画布坐标）
    if W2 % 32 or (H2 + pad) % 32:
        raise SystemExit("生成画布 %dx%d 的宽高不是 32 的倍数（模型节点要求）" % (W2, H2 + pad))
    bg = common.parse_hex(args.bg)
    lo, hi = (int(v) for v in args.soft.split(","))
    if args.end_only and args.anchor:
        raise SystemExit("--end-only 与 --anchor 不能同用：仅尾帧模式不给锚点首帧")
    x_path, s_path = (common.abs_path(root, p) for p in (args.stand, args.static))
    X, S = common.imread_rgba(x_path), common.imread_rgba(s_path)
    A = None
    a_path = None
    if not args.end_only:
        if not args.anchor:
            raise SystemExit("缺 --anchor（仅尾帧模式请显式给 --end-only）")
        a_path = common.abs_path(root, args.anchor)
        A = common.imread_rgba(a_path)
    if X.shape[:2] != (H, W):
        raise SystemExit("立绘原画是 %s，与画幅 %s 不一致" % (X.shape[1::-1], (W, H)))
    if A is not None and A.shape[:2] != (H, W):
        raise SystemExit("锚点是 %s，与画幅 %s 不一致（锚点要和立绘同一取景）" % (A.shape[1::-1], (W, H)))

    sf = stand_frame(X, S, common.DEFAULTS["person_h"])
    yunet = common.abs_path(root, "99_game/tools/face_detection_yunet.onnx")
    eyes_x = common.detect_eyes(X, yunet)
    eyes_a = ba = a_top = a_bot = ha = None
    if not args.end_only:
        eyes_a = common.detect_eyes(A, yunet)
        if not eyes_a:
            raise SystemExit("锚点上检测不到眼睛——锚点应是正面脸，重出")
        ba = common.bbox_alpha(A)
        a_top, a_bot, a_lf, a_rt = ba
        ha = float(a_bot - a_top)

    outfit = common.load_json(args.outfit, {}) or {} if args.outfit else {}
    var = outfit.get("variants", {})
    median, n = var.get("median"), var.get("n", 0)
    ratio = None
    if eyes_x is not None:
        ratio = (sf["feet_y"] - eyes_x["cy"]) * common.DEFAULTS["person_h"] / sf["person_h"] / median if median else None
    if args.end_only:
        mode, why = "end_only", "仅尾帧模式：不给锚点首帧（2026-12-03 用户裁定）"
    elif args.mode == "auto":
        if ratio is not None and n >= 3:
            mode = "eye" if ratio < common.DEFAULTS["raised_ratio"] else "bbox"
            why = "眼到脚底 %.1f / 同着装中位数 %.1f = %.3f%s" % (
                ratio * median, median, ratio, "，判为举手立绘" if mode == "eye" else "")
        else:
            mode = "bbox"
            why = "没有同着装样本（不足 3 个）或立绘上检测不到眼睛，按外接框等高"
    else:
        mode = args.mode
        why = "命令行指定"
    if mode == "eye" and eyes_x is None:
        mode, why = "bbox", "举手立绘上检测不到眼睛，退回外接框等高（标红：需人看）"

    k = tx = ty = a1 = b1 = margins = None
    if not args.end_only:
        if mode == "bbox":
            k = sf["person_h"] / ha
        else:
            k = (sf["feet_y"] - eyes_x["cy"]) / float(a_bot - eyes_a["cy"])
        tx = sf["eye_x"] - eyes_a["cx"] * k
        ty = sf["feet_y"] - a_bot * k
        # 在预乘 alpha 空间里一次做「缩放 k + 平移」：透明像素里存的 RGB 不会渗进边缘
        m = np.float32([[k, 0.0, tx], [0.0, k, ty]])
        a1 = common.from_pm(cv2.warpAffine(common.to_pm(A), m, (W, H), flags=cv2.INTER_LINEAR,
                                          borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0)))
        b1 = common.bbox_alpha(a1)
        if b1 is None:
            raise SystemExit("锚点缩放平移后跑出画布了")
        margins = {"left": b1[2], "right": W - 1 - b1[3], "top": b1[0], "bottom": H - 1 - b1[1]}
        if min(margins.values()) < 2:
            raise SystemExit("锚点贴到画布边了（余量 %s），先查锚点或立绘" % margins)

    def shrink(rgba):
        """源画幅 → 生成画幅。在预乘 alpha 空间里做面积平均缩小：透明像素里存的 RGB 不会渗进边缘。"""
        if sigma == 1.0:
            return rgba
        return common.from_pm(cv2.resize(common.to_pm(rgba), (W2, H2), interpolation=cv2.INTER_AREA))

    def to_canvas(rgba):
        c = np.zeros((H2 + pad, W2, 4), np.uint8)
        c[pad:] = rgba
        return c

    def on_key(rgba, use_soft):
        # 软阈值在源分辨率的 alpha 上做（阈值是按原画的光晕标定的）；先在源分辨率合成到键色底上，再整张缩小——
        # 「与纯色底合成」和「面积平均」都是线性运算，先后次序不影响结果
        a = common.soft_alpha(rgba[..., 3], lo, hi) if use_soft else rgba[..., 3]
        comp = common.over(rgba, a, bg)
        if sigma != 1.0:
            comp = cv2.resize(comp, (W2, H2), interpolation=cv2.INTER_AREA)
        out = np.empty((H2 + pad, W2, 3), np.uint8)
        out[:] = bg
        out[pad:] = comp
        return out

    out = common.abs_path(root, args.out) if not os.path.isabs(args.out) else args.out
    os.makedirs(out, exist_ok=True)
    if not args.end_only:
        common.imwrite(os.path.join(out, "first.png"), on_key(a1, not args.no_soft))
    common.imwrite(os.path.join(out, "last.png"), on_key(X, not args.no_soft))
    if not args.end_only:
        common.imwrite(os.path.join(out, "first_rgba.png"), to_canvas(shrink(a1)))
    common.imwrite(os.path.join(out, "last_rgba.png"), to_canvas(shrink(X)))

    eyes1 = common.detect_eyes(a1, yunet) if a1 is not None else None
    info = {
        "run": args.run, "canvas": [W2, H2 + pad], "top_pad": pad, "sigma": sigma,
        "source_size": [W, H], "coords": "source_px",     # 下面带像素的单位字段都是源画幅坐标（乘 sigma 得生成画布坐标）
        "key_color": args.bg,
        "video_mode": "end_only" if args.end_only else "first_last",
        "anchor": common.rel(root, a_path) if a_path else None,
        "stand": common.rel(root, x_path), "static": common.rel(root, s_path),
        "mode": mode, "mode_reason": why, "ratio": round(ratio, 4) if ratio is not None else None,
        "outfit_median": median, "outfit_n": n, "k": round(float(k), 5) if k is not None else None,
        "stand_bbox": sf["bbox"], "stand_person_h": round(sf["person_h"], 1), "game_scale": round(sf["s"], 5),
        "anchor_bbox_raw": list(ba) if ba else None, "anchor_bbox": list(b1) if b1 else None,
        "anchor_person_h": round(float(b1[1] - b1[0]), 1) if b1 else None,
        "anchor_margins": margins,
        "eye_x": round(sf["eye_x"], 2),
        "eye_x_yunet_stand": round(eyes_x["cx"], 2) if eyes_x else None,
        "eye_y_stand": round(eyes_x["cy"], 2) if eyes_x else None,
        "eye_y_anchor": round(eyes_a["cy"] * k + ty, 2) if eyes_a is not None else None,
        "eye_y_anchor_measured": round(eyes1["cy"], 2) if eyes1 else None,
        "feet_y": sf["feet_y"],
    }
    common.save_json(os.path.join(out, "align.json"), info)
    print("画布：立绘原画 %dx%d × σ=%g → %dx%d，上方垫 %d → 生成画布 %dx%d" % (W, H, sigma, W2, H2, pad, W2, H2 + pad))
    if args.end_only:
        print("模式 %s（%s）" % (mode, why))
        print("立绘：人物高 %.0f，外接框 %s，脚底 y=%d" % (sf["person_h"], sf["bbox"], sf["feet_y"]))
    else:
        print("对齐口径 %s（%s）；锚点缩放 %.4f，平移 (%.2f, %.2f)" % (mode, why, k, tx, ty))
        print("立绘：人物高 %.0f，外接框 %s，眼位 x=%.2f（YuNet %s），脚底 y=%d" % (
            sf["person_h"], sf["bbox"], sf["eye_x"],
            ("%.2f，差 %.2f px" % (eyes_x["cx"], eyes_x["cx"] - sf["eye_x"])) if eyes_x else "未检出", sf["feet_y"]))
        print("锚点：合成后人物高 %.0f，外接框 %s，离画布边 左 %d / 右 %d / 上 %d / 下 %d，眼位 (%.2f, %.2f)" % (
            info["anchor_person_h"], list(b1), margins["left"], margins["right"], margins["top"], margins["bottom"],
            sf["eye_x"], info["eye_y_anchor"]))
        if eyes1 is not None and abs(eyes1["cy"] - info["eye_y_anchor"]) > 3:
            print("注意：合成后锚点上量到的眼位 y=%.2f，与按比例推算的 %.2f 差 %.2f px" % (eyes1["cy"], info["eye_y_anchor"], eyes1["cy"] - info["eye_y_anchor"]))
    print("产物:", out)
    if args.comfy_input:
        sub = os.path.join(args.comfy_input, "char-stand-video", args.run)
        os.makedirs(sub, exist_ok=True)
        names = ("last.png",) if args.end_only else ("first.png", "last.png")
        for name in names:
            shutil.copyfile(os.path.join(out, name), os.path.join(sub, name))
            if common.sha256(os.path.join(out, name)) != common.sha256(os.path.join(sub, name)):
                raise SystemExit("拷进 ComfyUI input 后校验不一致: %s" % name)
        rel_last = "char-stand-video/%s/last.png" % args.run
        if args.end_only:
            print("已拷进 ComfyUI input 并校验: %s（仅尾帧）" % rel_last)
            info["comfy_last"] = rel_last
        else:
            rel_first = "char-stand-video/%s/first.png" % args.run
            print("已拷进 ComfyUI input 并校验: %s | %s" % (rel_first, rel_last))
            info["comfy_first"], info["comfy_last"] = rel_first, rel_last
        common.save_json(os.path.join(out, "align.json"), info)
    return info


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="首尾帧对齐合成（--end-only 时只合成末帧）")
    ap.add_argument("--anchor", default=None, help="锚点立绘（透明底，项目根相对或绝对）；仅尾帧模式不给")
    ap.add_argument("--end-only", action="store_true",
                    help="仅尾帧模式（2026-12-03 用户裁定）：只合成末帧立绘，不给锚点首帧——模型自由开场")
    ap.add_argument("--stand", required=True, help="表情立绘原画（透明底）")
    ap.add_argument("--static", required=True, help="游戏里这张立绘的静态图 99_game/assets/portraits/<键>.png")
    ap.add_argument("--out", required=True, help="端点目录")
    ap.add_argument("--run", required=True, help="运行名（拷进 ComfyUI 时用作子目录名）")
    ap.add_argument("--outfit", default=None, help="着装档案 JSON（anchor.py check 产出），auto 判举手要用")
    ap.add_argument("--mode", default="auto", choices=("auto", "bbox", "eye"))
    ap.add_argument("--comfy-input", default=os.path.join(common.DEFAULTS["comfy_root"], "input"),
                    help="ComfyUI/input 目录；两张键色底图会拷进去（--no-comfy-copy 不拷）")
    ap.add_argument("--no-comfy-copy", action="store_true", help="只在本机合成，不拷进 ComfyUI input")
    ap.add_argument("--size", default=common.DEFAULTS["stand_size"], help="立绘原画画幅（量测与对齐在这个坐标系里做）")
    ap.add_argument("--sigma", type=float, default=common.DEFAULTS["sigma"],
                    help="原画画幅 → 生成画幅的缩放（默认 %g → 768×1152；给 1.0 就是原尺寸）" % common.DEFAULTS["sigma"])
    ap.add_argument("--top-pad", type=int, default=common.DEFAULTS["top_pad"], help="生成画布上方垫的键色余量（生成画布坐标）")
    ap.add_argument("--bg", default=common.DEFAULTS["bg"])
    ap.add_argument("--soft", default=common.DEFAULTS["soft"])
    ap.add_argument("--no-soft", action="store_true")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)
    if args.no_comfy_copy:
        args.comfy_input = None
    build(args, root)
    return 0


if __name__ == "__main__":
    sys.exit(main())

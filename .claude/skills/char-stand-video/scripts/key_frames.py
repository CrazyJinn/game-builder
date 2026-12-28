# 对一段 H3 生成的键色底帧做后处理。两种模式，同一套指标（metrics.measure）：
#
#   抠像（默认，批准之后由 standing-video-finish 调）：
#     原片 → ffmpeg 抠像 → 成品帧（透明底）→ 指标 → 预览图。抠像出来的帧就是成品帧，原样进视频节点的 frames/——
#     不做回贴、不替换首尾帧（2026-11-29 用户裁定：这一步不需要）。
#   原片自检（--raw-only，生成之后由 h3_run.py 自动调）：
#     原片 → 编码绿底 mp4 → numpy 近似抠像**只算指标不存帧** → 原片拼图。目的是让人在 dashboard 批准之前
#     就能看到复查表（末帧像不像立绘、人物有没有整体漂、结尾还在不在动、动作是不是逐帧在变），
#     并保住「结尾还在动 → 加长重出」「动作不是逐帧在变（空转帧）→ 换种子重出」这两条规则（都在 batch_run.py 里）。
#     近似抠像与 ffmpeg 滤镜链是同一组公式，alpha 逐像素一致；差别只在颜色（不做去溢色），色差是估计值。
#
# raw 帧是无损母版，只读不动；其余产物写到 raw/<运行名>/<运行名>.mp4 和 <out>/<运行名>/。不改任何游戏文件。
# 报告只写进工作区的 <out>/<运行名>/report.json（批跑落盘时拷一份放在原片旁，叫 raw_check.json）——它是中间产物，
# 视频节点的目录里不存任何记录文件；复查表（review.py）是按需拿原片或成品帧现算的，调的是同一个 metrics.measure。
# 模型会把喂给它的首尾帧重画一遍：直出的第 0 帧、末帧与给定的锚点、立绘不是同一张图（实测 23 段末帧与立绘的颜色平均差约 6–10 / 255、
# 外形约 1% 的像素不同）。这里只把这个差距量出来供复查，帧本身不动。
#
# 用法: python -I key_frames.py --raw <raw/<运行名>> --out <out 目录> --name <运行名> [--raw-only]
#        [--first <喂给模型的首帧.png>] [--last <喂给模型的末帧.png>]
#        [--ref-first <首帧透明合成图>] [--ref-last <末帧透明合成图>] [--no-despill] [--ffmpeg <ffmpeg.exe>]
#        [--fps 24] [--cols 6] [--cell 256] [--lo 0.2] [--hi 0.8] [--amin 0.35] [--no-mp4] [--bg #6f7680]
# 产物: raw/<运行名>/<运行名>.mp4（绿底原视频；--no-mp4 不编码）
#       抠像:  out/<运行名>/frames/f_00001_.png …（透明底，成品帧）| sheet_raw.png | sheet.png | heads.png | preview.gif
#                      | compare.png（给了参照图时）| report.json（stage = keyed）
#       自检:  out/<运行名>/sheet_raw.png | report.json（stage = raw）
#
# 抠像全部在 ffmpeg 里做，用逐像素表达式滤镜 geq 实现「多余绿」色键，再用 despill 兜底：
#   判据      「多余绿」= 绿通道 − max(红, 蓝)。背景约 245；人物无论深色、白色还是肤色都接近 0 甚至为负。
#             像素 = 覆盖度 a × 人物色 + (1 − a) × 背景色 时，多余绿 = a × 人物色的多余绿 + (1 − a) × 245，
#             所以覆盖度 cov = (245 − 多余绿) / 245 对各种颜色都约等于 a。alpha = clip((cov − lo) / (hi − lo))。
#             不用 chromakey（转 YUV 抽掉一半色度、3×3 邻域求平均，细线稿边缘被抹宽）也不用 colorkey（RGB 距离因颜色而异，
#             肤色边缘过于不透明，指尖留一圈黄绿）。
#   第一遍 geq 只算透明度；第二遍按透明度把背景色从像素里除掉（只改透明度不改颜色会留绿边）：
#             人物色 = (像素 − (1 − a) × 背景色) / max(a, amin)。两遍都必须显式写出透明通道：geq 不给 a 表达式时会把 alpha 清零。
#   despill   压掉不透明像素里残余的绿（mix=1：绿通道不超过红通道）。人物身上有绿大于红的颜色（绿/青色服装、绿眼睛）时要关掉。
import argparse
import datetime
import math
import os
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402
import metrics  # noqa: E402


def run(cmd):
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("命令失败（退出码 %d）: %s\n%s" % (r.returncode, " ".join(cmd[:3]), r.stderr[-2500:]))


def key_chain(bg, lo, hi, amin, despill=True):
    """ffmpeg 滤镜链：键色背景 → 透明底。bg 是实测的背景色（RGB）。
    键色主导通道（2026-11-30 蓝幕支线）：绿键量 G、蓝键量 B——哪个分量比其余两个高就量哪个；
    despill 类型跟着键色走（type=green / type=blue）。
    过渡带宽与键色在表达式里按 "%.6g" / "%.1f" 格式化——common.approx_key（numpy 近似抠像）必须用同样格式的数，
    否则恰好落在档位边界的像素会差 1 级。"""
    kr, kg, kb = (int(v) for v in bg)

    def unmix(ch, k):
        return ("clip((%(c)s(X,Y)-(1-alpha(X,Y)/255)*%(k)d)/max(alpha(X,Y)/255,%(amin)s),0,255)"
                % {"c": ch, "k": int(k), "amin": amin})
    if kg >= kb:        # 绿键（默认）
        kdelta = float(kg - max(kr, kb))       # 背景的「多余绿」
        cov = "((%(kd)s-(g(X,Y)-max(r(X,Y),b(X,Y))))/%(kd)s)" % {"kd": "%.1f" % kdelta}
        despill_type = "green"
    else:               # 蓝键（0000FF）
        kdelta = float(kb - max(kr, kg))       # 背景的「多余蓝」
        cov = "((%(kd)s-(b(X,Y)-max(r(X,Y),g(X,Y))))/%(kd)s)" % {"kd": "%.1f" % kdelta}
        despill_type = "blue"
    alpha = "255*clip((%(cov)s-%(lo)s)/%(w)s,0,1)" % {"cov": cov, "lo": lo, "w": "%.6g" % (hi - lo)}
    return ("format=rgba,"
            "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='%s',"
            "geq=r='%s':g='%s':b='%s':a='alpha(X,Y)',"
            "%sformat=rgba"
            % (alpha, unmix("r", kr), unmix("g", kg), unmix("b", kb),
               ("despill=type=%s:mix=1," % despill_type) if despill else ""))


def key_sequence(ffmpeg, raw, frames_dir, fps, bg, lo, hi, amin, despill=True):
    os.makedirs(frames_dir, exist_ok=True)
    run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-framerate", "%.6g" % fps, "-start_number", "1",
         "-i", os.path.join(raw, "f_%05d_.png"), "-vf", key_chain(bg, lo, hi, amin, despill), "-pix_fmt", "rgba",
         "-start_number", "1", os.path.join(frames_dir, "f_%05d_.png")])


def on_bg(rgba, color):
    im = Image.fromarray(rgba, "RGBA")
    bg = Image.new("RGBA", im.size, color + (255,))
    return Image.alpha_composite(bg, im).convert("RGB")


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="键色底帧的后处理：抠像（默认）或原片自检（--raw-only）")
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--raw-only", action="store_true",
                    help="原片自检：不抠像、不存成品帧；用 numpy 近似抠像把指标在绿底原片上量一遍（生成阶段用）")
    ap.add_argument("--first", default=None, help="喂给模型的首帧（键色底），逐帧表里量「离首帧多远」用")
    ap.add_argument("--last", default=None, help="喂给模型的末帧（键色底），逐帧表里量「离末帧多近」用")
    ap.add_argument("--ref-first", default=None, help="首帧的透明底合成图（画布同尺寸）；给了就量第 0 帧的还原度。只量不改帧")
    ap.add_argument("--ref-last", default=None, help="末帧的透明底合成图（画布同尺寸）；给了就量末帧的还原度、出对比图")
    ap.add_argument("--no-despill", action="store_true", help="不做去溢色（人物身上有绿色时用；只对抠像有效）")
    ap.add_argument("--no-mp4", action="store_true", help="不编码原视频")
    ap.add_argument("--ffmpeg", default=None)
    ap.add_argument("--fps", type=float, default=24.0)
    ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--cell", type=int, default=256)
    ap.add_argument("--lo", type=float, default=common.DEFAULTS["key_lo"], help="覆盖度低于它算全透明")
    ap.add_argument("--hi", type=float, default=common.DEFAULTS["key_hi"], help="覆盖度高于它算全不透明")
    ap.add_argument("--amin", type=float, default=common.DEFAULTS["key_amin"])
    ap.add_argument("--bg", default="#6f7680", help="预览图里垫在人物后面的底色")
    args = ap.parse_args()

    ffmpeg = common.ffmpeg_path(args.ffmpeg)
    if not os.path.isdir(args.raw):
        raise SystemExit("找不到 %s" % args.raw)
    raws = common.frame_files(args.raw)
    if not raws:
        raise SystemExit("在 %s 下没找到 f_*.png" % args.raw)
    n = len(raws)
    od = os.path.join(args.out, args.name)
    fdir = os.path.join(od, "frames")
    bgc = tuple(common.parse_hex(args.bg))

    raws_l = [common.imread_rgba(p)[..., :3] for p in raws]      # 每张原片只读一次
    first_rgb = raws_l[0]
    h, w = first_rgb.shape[:2]
    bg = metrics.detect_bg(first_rgb.astype(np.float32))

    mp4 = None
    if not args.no_mp4:
        mp4 = common.encode_mp4(ffmpeg, args.raw, args.name, args.fps)

    # 两端点的透明合成图：量首尾帧还原度的尺子（只量不改帧）
    ref_first = common.imread_rgba(args.ref_first) if args.ref_first else None
    ref_last = common.imread_rgba(args.ref_last) if args.ref_last else None
    for tag, ref in (("首帧", ref_first), ("末帧", ref_last)):
        if ref is not None and ref.shape[:2] != (h, w):
            raise SystemExit("%s的透明合成图是 %dx%d，与画布 %dx%d 不一致" % (tag, ref.shape[1], ref.shape[0], h, w))

    if args.raw_only:
        # 原片自检：每帧「近似抠像」得到透明度与反除背景色后的颜色，拼成一张带透明通道的图去走同一套指标；不落盘
        def pseudo(rgb):
            a8, rgb_u = common.approx_key(rgb, bg, args.lo, args.hi, args.amin)
            return np.concatenate([rgb_u, a8[..., None]], axis=-1)
        keyed_src = (pseudo(rgb) for rgb in raws_l)
    else:
        key_sequence(ffmpeg, args.raw, fdir, args.fps, bg, args.lo, args.hi, args.amin, not args.no_despill)
        keyed_files = common.frame_files(fdir)
        if len(keyed_files) != n:
            raise SystemExit("抠像后 %d 帧, 原帧 %d 帧, 对不上" % (len(keyed_files), n))
        keyed_src = keyed_files

    # 全部指标（逐帧表、运动范围、帧间差、首尾帧还原度、错位、提示）只在 metrics.measure 里算一遍；
    # 复查（review.py）现算用的是同一个函数，所以这里的数字之后还能原样重算出来
    m, keyed = metrics.measure(raws_l, keyed_src, args.first, args.last, ref_first, ref_last, keep_frames=True)
    info = m["frames_detail"]
    fid, shift, flags = m["fidelity"], m["shift"], m["flags"]

    metrics.contact_sheet(raws_l, os.path.join(od, "sheet_raw.png"), args.cols, args.cell, args.fps)

    if not args.raw_only:
        keyed_rgb = [np.asarray(on_bg(k, bgc)) for k in keyed]
        metrics.contact_sheet(keyed_rgb, os.path.join(od, "sheet.png"), args.cols, args.cell, args.fps)

        # 头部逐帧放大：取各帧不透明框的上部，横向按并集取，放大 2 倍
        bb = [r["bbox"] for r in info if r["bbox"]]
        head_box = None
        if bb:
            x0 = max(0, min(b[0] for b in bb)); x1 = min(w, max(b[2] for b in bb) + 1)
            y0 = max(0, min(b[1] for b in bb)); y1 = min(h, y0 + int(0.17 * h))
            hw, hh = (x1 - x0) * 2, (y1 - y0) * 2
            hcols = min(n, 6)
            hs = Image.new("RGB", (hcols * hw, -(-n // hcols) * hh), (255, 255, 255))
            for i, k in enumerate(keyed):
                im = Image.fromarray(k[y0:y1, x0:x1], "RGBA").resize((hw, hh), Image.BICUBIC)
                hs.paste(on_bg(np.asarray(im), bgc), ((i % hcols) * hw, (i // hcols) * hh))
            hs.save(os.path.join(od, "heads.png"))
            head_box = [x0, y0, x1, y1]

        # 动图：抠像后垫底色，缩到一半。GIF 延迟单位是 10 毫秒，按每帧应有的毫秒数取整；全部帧共用第 1 帧的调色板；
        # disposal=2（播下一帧前先清掉上一帧，否则透明处会残留上一帧）。
        frames = [Image.fromarray(f, "RGB").resize((w // 2, h // 2), Image.BICUBIC) for f in keyed_rgb]
        base = frames[0].quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
        others = [f.quantize(palette=base, dither=Image.Dither.FLOYDSTEINBERG) for f in frames[1:]]
        ms = 1000.0 / args.fps
        acc, delays = 0.0, []
        for i in range(n):
            delays.append(max(10, int(((i + 1) * ms - acc) / 10.0 + 0.5) * 10))
            acc += float(delays[-1])
        base.save(os.path.join(od, "preview.gif"), save_all=True, append_images=others, duration=delays,
                  loop=0, disposal=2, optimize=False)

    if not args.raw_only and (ref_first is not None or ref_last is not None):
        picks = ([("锚点图", np.asarray(on_bg(ref_first, bgc)))] if ref_first is not None else []) + \
                [("第 0 帧", keyed_rgb[0]), ("中间帧", keyed_rgb[n // 2]), ("末帧", keyed_rgb[-1])] + \
                ([("立绘图", np.asarray(on_bg(ref_last, bgc)))] if ref_last is not None else [])
        z = 0.45
        tw, th = int(w * z), int(h * z)
        cmp_im = Image.new("RGB", (len(picks) * (tw + 6), th + 26), (255, 255, 255))
        cd = ImageDraw.Draw(cmp_im)
        font = common.cjk_font(16)
        for j, (label, im) in enumerate(picks):
            cmp_im.paste(Image.fromarray(im, "RGB").resize((tw, th), Image.LANCZOS), (j * (tw + 6), 26))
            cd.text((j * (tw + 6) + 4, 4), label, fill=(0, 0, 0), font=font)
        cmp_im.save(os.path.join(od, "compare.png"))

    rep = {"stage": "raw" if args.raw_only else "keyed",
           "name": args.name, "frames": n, "fps": args.fps, "seconds": round(n / args.fps, 3), "size": [w, h],
           "raw_mp4": mp4, "key_color": bg.tolist(),
           "key_params": None if args.raw_only else {"lo": args.lo, "hi": args.hi, "amin": args.amin,
                                                     "despill": not args.no_despill},
           "head_box": head_box if not args.raw_only else None,
           "top_y_min_max": m["top_y_min_max"],
           "bottom_y_min_max": m["bottom_y_min_max"],
           "left_x_min_max": m["left_x_min_max"],
           "right_x_min_max": m["right_x_min_max"],
           "diff_prev_total": m["diff_prev_total"],
           "tail_mean": m["tail_mean"],
           "mid_sample": m.get("mid_sample"),     # 中段抽样（只报不判，阈值试点期看分布再定）
           "stepping": m.get("stepping"),         # 空转帧 / 隔帧比：动作是不是逐帧在变；标红的批跑会自动换种子重出（2026-12-07）
           "fidelity": fid, "shift": shift, "flags": flags, "frames_detail": info}
    if args.raw_only:
        rep["approx"] = {"method": "多余绿近似抠像（numpy，不存帧、不去溢色）", "lo": args.lo, "hi": args.hi, "amin": args.amin,
                         "note": "几何量（外接框、交并比、错位、帧间差）与抠像版一致；rgb_mean 是估计值，比抠像版略高"}
    else:
        rep["keyed"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    common.save_json(os.path.join(od, "report.json"), rep)
    what = "原片自检" if args.raw_only else "抠像"
    print("%s：%d 帧 %dx%d (%.2f 秒) -> %s" % (what, n, w, h, n / args.fps, od))
    print("原视频: %s" % (mp4 if mp4 else "没有编码"))
    print("键色 %s | 人物不透明框: 顶部 y %s, 底部 y %s (范围越小越稳) | 末 3 帧平均帧间差 %.2f"
          % (tuple(int(v) for v in bg), rep["top_y_min_max"], rep["bottom_y_min_max"], rep["tail_mean"]))
    st = m.get("stepping") or {}
    print("动作是否逐帧在变: %s%s" % (metrics.stepping_text(st), "  ← 标红：要换种子重出" if st.get("flagged") else ""))
    if fid["first"] is not None or fid["last"] is not None:
        print("首尾帧与给定端点图的差距（只量不改；只比实心部位的颜色与外形）%s: 第 0 帧 %s；末帧 %s"
              % ("的估计值" if args.raw_only else "", fid["first"], fid["last"]))
        print("整体错位: 末帧相对立绘 %.3f px，第 0 帧相对锚点 %.3f px，两者相差 %.3f px"
              % (math.hypot(*shift["last_dy_dx"]), math.hypot(*shift["first_dy_dx"]), shift["residual_px"]))
    for f in flags:
        print("注意:", f)
    return 0


if __name__ == "__main__":
    sys.exit(main())

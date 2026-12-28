# 复查：对清单里每一段**现算**指标（不读任何记录文件），列一张指标表、拼一张总览图，标出要人看的段。只读，不重新生成。
# 两个阶段都会用：生成之后（原片在，人带着这张表去 dashboard 批）；批准之后抠像完（standing-video-finish 再跑一遍，只提示不拦）。
#
# 用法（从项目根跑）：
#   python -I review.py --plan <plan.json> [--out <总览图.png>] [--json <review.json>] [--no-sheet] [--only <立绘键,…>] [--jobs N]
#
# 数据源（measure_clip）——指标是派生数据，原片或成品帧在就能重算，所以产物目录里不存报告：
#   - 有成品帧就用成品帧（准确值）；没有就用原片做近似抠像（估计值，与生成时的原片自检同一套公式）；两头都没有就没法复查。
#     原片在工作区 .cache/char-stand-video/（common.raw_dir），不在节点目录里。
#   - 原片在的时候，帧间差在原片 RGB 上算，数字与生成时的原片自检逐项相同。
#   - 原片清理过（装进游戏并验收之后，finish.py clean）的段，只能拿成品帧垫键色去算帧间差，是估算值——表里注明。
#   - 还原度的尺子是端点合成图的快照（first_rgba.png / last_rgba.png），不是锚点 / 立绘的源图；对齐口径读 align.json。
#     两样都在工作区的节点目录里（.cache/char-stand-video/work/nodes/<视频 hexid>/），各有一份：原片旁的 endpoints/（五件，
#     原片在才有）和节点目录下的 endpoints/（必留的三件套，原片清理之后还在）。
#   - 带 px 的门槛按这一段的画布宽缩放（metrics.thresholds，以 1024 宽为基准；宽就是人物的缩放比）：存量 1024×1664 的段门槛不变，
#     2026-11-30 之后新出的 768×1344 的段是 0.75 倍。表里写的 1.5 px / 20 px / 8 px 等都是 1024×1664 画布上的数。
# 判定（自动指标只做初筛，最后要人看预览）：
#   红  末帧与立绘不够像（末帧是游戏里停住的画面：颜色平均差 > 14 / 交并比 < 0.96 / 人物高度差 > 1.5% / 脚底线差 > 3 px）
#       / 首帧残余错位 > 1.5 px（人物整体漂了）/ 任一帧贴到画布边 / 途中脚底比首尾两头都低 20 px 以上
#       / 动作不是逐帧在变（运动段里空转帧 ≥ 3 帧且占三成以上，或隔帧比 ≥ 0.60；2026-12-07 加，表里多一列「空转帧」，
#         生成时批跑已为它自动换种子重出过，复查时仍标红 = 重出后没好，要人定）
#   看  结尾还在动（末 3 帧平均帧间差 > 4）/ 首帧残余错位 > 0.5 px / 头顶起伏大 / 内容离画布边不到 8 px / 途中腾空 > 6 px / 对齐口径是 eye（举手立绘）
#       / 原片自检阶段末帧色差离门槛不到 2 级（见 RAW_EST_TOL）
# 每段要读几十张 PNG、算十几秒，所以默认多进程并行（--jobs）。
import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402
import metrics  # noqa: E402

BG = (111, 118, 128)
# 末帧「够像立绘」的颜色平均差门槛，与抠像时的提示（metrics.endpoint_checks）同源；带 px 的门槛都从 metrics.thresholds 按画布高取
LAST_RGB = metrics.LAST_LIKE[0]
# 原片自检不去做溢色，末帧色差是估计值。去溢色只改绿通道（把超过阈值的绿压低），所以估计值与抠像版的差是单向来源的：
# 实测 23 段在 −1.8 ~ +0.3 之间。估计值可能比真值低近 2 级，离门槛不到这么多时不记 OK、记「看」。
RAW_EST_TOL = 2.0


def _font(size):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def clip_dirs(c, root):
    """一段的东西在哪：(节点目录, 工作区键, 当前版运行名, 原片旁的端点目录, 节点目录下的端点目录)。
    运行名可能为 None（原片目录下不是恰好一个带帧的子目录）。
    原片旁的端点目录里有五件（含键色底 first/last.png），原片在才有；节点目录下的 endpoints/ 是必留的三件套，原片清理之后还在。
    两处都在工作区（common.raw_endpoints_dir / common.endpoints_dir），不在节点目录里。"""
    od = common.abs_path(root, c["out_dir"]) if c.get("out_dir") else None
    node = c.get("video_hexid")
    run = common.current_run(od, node, root) if od else None
    ep_raw = common.raw_endpoints_dir(od, node, run, root) if run else None
    if ep_raw and not os.path.exists(os.path.join(ep_raw, "last_rgba.png")):
        ep_raw = None
    ep_node = common.endpoints_dir(od, node, None, root) if od else None
    if ep_node and not os.path.exists(os.path.join(ep_node, "last_rgba.png")):
        ep_node = None
    return od, node, run, ep_raw, ep_node


def measure_clip(c, root):
    """现算一段的指标。返回 metrics.measure() 的内容，外加 stage（raw / keyed / keyed_est）、run、canvas；没法复查返回 None。
    stage = raw        用原片做近似抠像量的（色差是估计值），人还没批准
           keyed       用成品帧量的，原片还在（帧间差在原片上算，全部是准确值）
           keyed_est   用成品帧量的，原片已经清理（帧间差拿成品帧垫键色估算）"""
    od, node, run, ep_raw, ep_node = clip_dirs(c, root)
    if not od:
        return None
    frames = common.frame_files(os.path.join(od, "frames"))
    raws = common.frame_files(common.raw_dir(od, node, run, root)) if run else []
    if not frames and not raws:
        return None
    ep = ep_raw or ep_node                            # 尺子（透明底参照）与对齐口径：原片旁那套优先，没有就用节点目录下的三件套

    def rgb_or_none(path):
        return common.imread_rgba(path)[..., :3] if path and os.path.exists(path) else None

    def rgba_or_none(path):
        return common.imread_rgba(path) if path and os.path.exists(path) else None

    ref_first = rgba_or_none(os.path.join(ep, "first_rgba.png")) if ep else None
    ref_last = rgba_or_none(os.path.join(ep, "last_rgba.png")) if ep else None
    if raws:
        rgb = [common.imread_rgba(p)[..., :3] for p in raws]              # 每张原片只读一次
        bg = metrics.detect_bg(rgb[0].astype(np.float32))
        if frames:
            keyed, stage = [common.imread_rgba(p) for p in frames], "keyed"
        else:
            keyed, stage = [], "raw"
            for r in rgb:
                a8, rgb_u = common.approx_key(r, bg, common.DEFAULTS["key_lo"], common.DEFAULTS["key_hi"], common.DEFAULTS["key_amin"])
                keyed.append(np.concatenate([rgb_u, a8[..., None]], axis=-1))
        first = rgb_or_none(os.path.join(ep_raw, "first.png")) if ep_raw else None     # 键色底只在原片旁
        last = rgb_or_none(os.path.join(ep_raw, "last.png")) if ep_raw else None
        m = metrics.measure(rgb, keyed, first, last, ref_first, ref_last)
    else:
        keyed = [common.imread_rgba(p) for p in frames]
        bg = common.parse_hex(common.DEFAULTS["bg"])
        rgb = [common.over(k, k[..., 3], bg) for k in keyed]              # 垫上键色，还原成「原片的样子」再去量帧间差
        stage = "keyed_est"
        m = metrics.measure(rgb, keyed, None, None, ref_first, ref_last)
    m["stage"], m["run"], m["canvas"] = stage, run, m["size"]
    return m


def _last_unlike(last, last_like):
    """末帧与立绘够不够像（颜色平均差 / 交并比 / 高度比 / 脚底线）。"""
    return (last.get("rgb_mean") is None or last["rgb_mean"] > last_like[0] or (last.get("iou") or 0) < last_like[1]
            or abs((last.get("h_ratio") or 0) - 1.0) > last_like[2] or abs(last.get("feet_dy") or 0) > last_like[3])


def judge(c, root):
    """返回 (级别, 指标 dict, 提示列表)。级别：none（没法复查）/ ok / look / red。
    带 px 的门槛按这一段的画布宽缩放（metrics.thresholds）：存量的 1024×1664 与新出的 768×1344 各按各的。"""
    m0 = measure_clip(c, root)
    if not m0:
        return "none", {}, []
    od, node, run, ep_raw, ep_node = clip_dirs(c, root)
    ep = ep_raw or ep_node
    fid = m0["fidelity"]
    first, last = fid.get("first") or {}, fid.get("last") or {}
    det = m0["frames_detail"]
    W, H = m0["canvas"]
    th = metrics.thresholds(W)
    align = (common.load_json_safe(os.path.join(ep, "align.json"), {}) or {}) if ep else {}
    m = {"run": run, "frames": m0["frames"], "stage": m0["stage"], "canvas": m0["canvas"],
         "mode": align.get("mode"), "ratio": align.get("ratio"),
         "last_rgb_mean": last.get("rgb_mean"), "last_iou": last.get("iou"), "last_h_ratio": last.get("h_ratio"),
         "last_feet_dy": last.get("feet_dy"),
         "first_rgb_mean": first.get("rgb_mean"), "first_iou": first.get("iou"),
         "residual": m0["shift"].get("residual_px"), "tail": m0["tail_mean"],
         "stepping": m0.get("stepping"),          # 空转帧 / 隔帧比（metrics.stepping）：动作是不是逐帧在变
         "bottom": m0["bottom_y_min_max"], "top": m0["top_y_min_max"],
         "edge": None, "flags": list(m0["flags"] or [])}
    bb = [d["bbox"] for d in det if d.get("bbox")]
    if bb and W and H:
        m["edge"] = {"top": min(b[1] for b in bb), "left": min(b[0] for b in bb), "right": W - 1 - max(b[2] for b in bb),
                     "bottom": H - 1 - max(b[3] for b in bb)}
    hints = list(m["flags"])
    red = False
    if (m["stepping"] or {}).get("flagged"):      # 动作不是逐帧在变：每隔一两帧才换姿势，看着卡（提示已在 flags 里）
        red = True
    if _last_unlike(last, th["last_like"]):
        red = True
        if not any("末帧" in h for h in hints):
            hints.append("末帧与立绘不够像（颜色平均差 %s、交并比 %s、高度比 %s、脚底差 %s px）" % (
                last.get("rgb_mean"), last.get("iou"), last.get("h_ratio"), last.get("feet_dy")))
    if (m["residual"] or 0) > th["residual_red"]:
        red = True
    if m["edge"] and min(m["edge"].values()) <= 0:
        hints.append("贴到画布边 %s" % m["edge"])
        red = True
    elif m["edge"] and min(m["edge"].values()) < th["edge"]:
        hints.append("内容离画布边最近只有 %d px（没贴边，但余量很小）" % min(m["edge"].values()))
    # 脚底：首帧（锚点站姿）和末帧（立绘自己的站姿）的脚底线本来就可能不同（踮脚、重心换边），
    # 所以只看「途中有没有超出两头确定的范围」：比两头都低 = 下沉（人物整体漂了，要重出）；比两头都高 = 腾空（小跳，看情况）。
    if m["edge"] is not None and len(det) >= 2 and det[0].get("bbox") and det[-1].get("bbox"):
        b0, bn = det[0]["bbox"][3], det[-1]["bbox"][3]
        sink = max(0, m["bottom"][1] - max(b0, bn))
        hop = max(0, min(b0, bn) - m["bottom"][0])
        m["feet_sink_px"], m["feet_hop_px"], m["feet_stance_diff_px"] = sink, hop, abs(b0 - bn)
        if sink > th["sink"]:
            hints.append("途中脚底比两头低 %d px" % sink)
            red = True
        if hop > th["hop"]:
            hints.append("途中腾空 %d px（小跳）" % hop)
        if abs(b0 - bn) > th["stance"]:
            hints.append("锚点与立绘的脚底线差 %d px（立绘自己的站姿）" % abs(b0 - bn))
    if (m["tail"] or 0) > common.DEFAULTS["tail_limit"]:        # 帧间差是每个像素的平均色差，不是空间量，不随画布缩放
        hints.append("结尾还在动 %.2f" % m["tail"])
    if (m["stage"] == "raw" and not red and last.get("rgb_mean") is not None
            and last["rgb_mean"] > LAST_RGB - RAW_EST_TOL):
        hints.append("末帧色差估计 %s，离门槛 %.0f 不到 %.0f（估计值不做去溢色，误差约 ±%.0f）" % (
            last["rgb_mean"], LAST_RGB, RAW_EST_TOL, RAW_EST_TOL))
    if th["residual_look"] < (m["residual"] or 0) <= th["residual_red"] and not any("首帧残余错位" in h or "错位相差" in h for h in hints):
        hints.append("首帧残余错位 %.2f px" % m["residual"])
    if m["top"] and m["top"][1] - m["top"][0] > th["head"] and not (
            m["edge"] is not None and len(det) >= 2 and det[0].get("bbox") and det[-1].get("bbox")
            and abs(det[0]["bbox"][1] - det[-1]["bbox"][1]) > th["head"]):
        hints.append("头顶起伏 %d px" % (m["top"][1] - m["top"][0]))
    if m["mode"] == "eye":
        hints.append("举手立绘，用的是眼到脚底等长")
    level = "red" if red else ("look" if hints else "ok")
    return level, m, hints


def _judge_one(arg):
    """子进程里跑：一段 → (级别, 指标, 提示)。出错也记成结果，别让一段的错中断整轮。"""
    c, root = arg
    try:
        return judge(c, root)
    except Exception as exc:  # noqa: BLE001
        return "error", {"error": repr(exc)}, []


def judge_many(clips, root, jobs=None):
    """对多段并行现算。每段要读几十张 PNG、算十几秒，几十段串行要等十来分钟。jobs=None 取 min(4, CPU 数)；给 1 就串行。"""
    jobs = jobs or min(4, os.cpu_count() or 1)
    if jobs <= 1 or len(clips) <= 1:
        return [_judge_one((c, root)) for c in clips]
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        return list(ex.map(_judge_one, [(c, root) for c in clips], chunksize=1))


def note(m):
    """不影响判定的标注：这一段的数字来自哪一步。原片自检（批准之前）的色差是估计值；原片已清理的段帧间差是估算值。"""
    if m.get("stage") == "raw":
        return "（原片自检，色差为估计值）"
    return "（原片已清理，帧间差为估算）" if m.get("stage") == "keyed_est" else ""


def mid_str(m):
    """中段抽样（调研记录 §2.3）的紧凑摘要。只报不判——不进 hints、不影响级别，阈值试点期看分布再定。"""
    mid = m.get("mid_sample")
    if not mid:
        return ""
    nears = [x["near"] for x in mid]
    worst = max(max(x["d_first"], x["d_last"]) for x in mid)
    return "中段%d帧 近首%d/近末%d 最大差%.2f（不判） " % (
        len(mid), nears.count("first"), nears.count("last"), worst)


def step_str(m):
    """复查表「空转帧」一列：空转帧数 / 运动段帧数（metrics.stepping；标红的原因在提示里）。"""
    st = m.get("stepping") or {}
    return "%d/%d" % (st.get("repeats", 0), st.get("window_frames", 0))


def sheet_row(c, level, m, hints, root, cw, font):
    """总览图的一行：左边写判定与提示，右边抽 6 帧。还没抠像的段用原片帧（键色底），照样能看出动作路径。"""
    W, H = m.get("canvas") or [1024, 1664]
    k, ch = 6, int(round(cw * H / float(W)))
    row = Image.new("RGB", (200 + k * cw, ch + 26), (255, 255, 255))
    d = ImageDraw.Draw(row)
    d.text((6, 4), "#%d %s %s  %s" % (m.get("_i", 0), c["who"], c["variant"], {"ok": "OK", "look": "要看", "red": "标红"}.get(level, level)),
           fill=(0, 0, 0), font=font)
    d.text((6, 24), "%s  %s 帧  %s" % (m.get("run"), m.get("frames"), mid_str(m)), fill=(90, 90, 90), font=font)
    d.text((6, 44), "；".join(hints)[:60], fill=(200, 30, 30) if level == "red" else (120, 90, 0), font=font)
    od, node, run, _, _ = clip_dirs(c, root)
    files = common.frame_files(os.path.join(od, "frames"))
    if not files and run:
        files = common.frame_files(common.raw_dir(od, node, run, root))
    n_f = len(files)
    for j in range(k):
        if not n_f:
            break
        idx = int(round(j * (n_f - 1) / (k - 1)))
        with Image.open(files[idx]) as im:
            fr = Image.alpha_composite(Image.new("RGBA", im.size, BG + (255,)), im.convert("RGBA")).convert("RGB")
            fr = fr.resize((cw, ch), Image.LANCZOS)
        row.paste(fr, (200 + j * cw, 4))
        d.text((200 + j * cw + 3, 6), "#%d" % idx, fill=(255, 255, 0), font=font)
    return row


def cmd_review(args, root):
    plan = common.load_json(args.plan)
    if not plan:
        raise SystemExit("读不到清单 %s" % args.plan)
    only = set(x.strip().lower() for x in args.only.split(",")) if args.only else None
    todo = [(i, c) for i, c in enumerate(plan["clips"], 1) if not only or c["key"].lower() in only]
    results = judge_many([c for _, c in todo], root, args.jobs) if todo else []
    rows = []
    head = "%-3s %-5s %-8s %-6s %-22s %-5s %-8s %-8s %-8s %-7s %-7s %-8s %-5s %s"
    print(head % ("#", "判定", "角色", "变体", "运行名", "帧", "末帧色差", "交并比", "残余px", "脚底漂", "末3帧", "空转帧", "口径", "提示"))
    for (i, c), (level, m, hints) in zip(todo, results):
        if level == "none":
            continue
        if level == "error":
            print(head % (i, "出错", c["who"], c["variant"], "-", "-", "-", "-", "-", "-", "-", "-", "", m.get("error", "")[:160]))
            rows.append((i, c, level, m, hints))
            continue
        m["_i"] = i
        rows.append((i, c, level, m, hints))
        print(head % (
            i, {"ok": "OK", "look": "看", "red": "红", "error": "出错"}.get(level, level), c["who"], c["variant"], m["run"], m["frames"],
            m["last_rgb_mean"], m["last_iou"], m["residual"],
            (m["bottom"][1] - m["bottom"][0]) if m["bottom"] else "-", m["tail"], step_str(m), m["mode"] or "",
            note(m) + mid_str(m) + "；".join(hints)))
    n = {"ok": 0, "look": 0, "red": 0, "error": 0}
    for _, _, level, _, _ in rows:
        n[level] = n.get(level, 0) + 1
    print("\n共 %d 段：OK %d，要看 %d，标红 %d%s" % (len(rows), n["ok"], n["look"], n["red"],
                                                   "，出错 %d" % n["error"] if n["error"] else ""))
    if args.json:
        common.save_json(args.json, {c["key"]: {"level": level, "metrics": m, "hints": hints, "who": c["who"], "variant": c["variant"],
                                                 "out_dir": c["out_dir"], "video": c["video"]} for _, c, level, m, hints in rows})
        print("明细:", args.json)
    if args.no_sheet or not rows:
        return 0
    cw, font = 200, _font(15)
    tiles = [sheet_row(c, level, m, hints, root, cw, font) for _, c, level, m, hints in rows]
    sheet = Image.new("RGB", (max(t.width for t in tiles), sum(t.height for t in tiles)), (255, 255, 255))
    y = 0
    for t in tiles:
        sheet.paste(t, (0, y))
        y += t.height
    out = args.out or os.path.join(common.work_dir(root), "review.png")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sheet.save(out)
    print("总览图:", out, sheet.size)
    return 1 if n["error"] else 0


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="立绘视频复查（按需现算，不读记录文件）")
    ap.add_argument("--plan", required=True, help="清单 plan.json（graph.py show 写的；standing-video-finish 会为自己的范围另写一份）")
    ap.add_argument("--only", default=None)
    ap.add_argument("--out", default=None, help="总览图路径，默认 .cache/char-stand-video/review.png")
    ap.add_argument("--json", default=None, help="把明细写成 JSON")
    ap.add_argument("--no-sheet", action="store_true")
    ap.add_argument("--jobs", type=int, default=None, help="并行进程数，默认 min(4, CPU 数)；给 1 就串行")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)
    return cmd_review(args, root)


if __name__ == "__main__":
    sys.exit(main())

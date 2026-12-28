"""指标：外接框、首尾帧还原度、整体错位、逐帧表——一段视频的全部指标都在 measure() 里算，只写这一份。

三处调用，同一套数字：
  - 原片自检（key_frames.py --raw-only，生成阶段在键色底原片上量，结果写进工作区的自检报告 raw_check.json）；
  - 抠像（key_frames.py，批准后在成品帧上量）；
  - 复查（review.py，按需现算，不读任何记录文件）。
产物目录里不存指标：指标是派生数据，原片或成品帧在就能重算。

这里的度量函数是从 key_frames.py / batch_run.py 原样搬来的，搬的时候拿 23 段的旧 report.json 逐项对过值。
以后要改公式，同样先对旧值再改（踩过一次：把「除以透明度」照抄进来，色差凭空多了一级）；
2026-11-30 把指标收进 measure()、复查改成现算时，又拿 97 段的旧报告逐项对过（逐帧表逐帧相同）。"""
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402

# 末帧「够像立绘」的门槛（颜色平均差 / 交并比 / 高度比偏差 / 脚底线差 px）。末帧是游戏里停住的画面，差太多说明这一段没落到立绘上。
# 只在这里定义一次：抠像时的提示（endpoint_checks）和复查表（review.py）用的是同一个门槛。
LAST_LIKE = (14.0, 0.96, 0.015, 3)
BASE_W = 1024          # 下面带 px 的门槛是在多宽的生成画布上标定的（2026-11-30 之前全是 1024×1664）


def thresholds(canvas_w=None):
    """一段画布对应的全部门槛。带 px 的按 canvas_w / BASE_W 缩放——画幅小了，同一段动作占的像素也少；
    无量纲的（颜色平均差、交并比、高度比）不动。不给 canvas_w 就是标定时的值。
    按宽而不按高算：画布宽就是人物的缩放比（2026-11-30 起生成画布 768×1344，宽是原来的 0.75）；
    画布高里还掺着头顶余量（128 → 192），1344 / 1664 = 0.81 并不是人物的比例。
    存量段还是 1024×1664，按各自的画布宽取门槛，新旧并存。"""
    k = 1.0 if not canvas_w else float(canvas_w) / BASE_W
    return {"last_like": LAST_LIKE[:3] + (LAST_LIKE[3] * k,),      # 末帧「够像立绘」
            "max_shift": 6.0 * k,          # 相位相关的峰离原点超过它就不可信
            "residual_red": 1.5 * k,       # 首帧残余错位超过它：人物整体漂了，要重出
            "residual_look": 0.5 * k,      # 超过它：要人看
            "edge": 8.0 * k,               # 内容离画布边不到它：余量很小
            "sink": 20.0 * k,              # 途中脚底比两头都低超过它：人物下沉，要重出
            "hop": 6.0 * k,                # 途中腾空超过它：小跳
            "stance": 6.0 * k,             # 锚点与立绘的脚底线差超过它：提示一下
            "head": 120.0 * k}             # 头顶起伏超过它：要人看


def bbox(a, thr=0.5):
    ys, xs = np.nonzero(a >= thr)
    if len(xs) == 0:
        return None
    return [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]


def _solid(rgba):
    """像素的颜色（0–1）。PNG 里存的就是非预乘的 RGBA，实心像素的颜色就是 RGB 本身，不要再除以透明度——
    除了会把手写透明像素的颜色放大，量出来的色差凭空多出一级。边缘的 alpha 两张图本来就不同，不进比较（见 fid）。"""
    return rgba[..., :3].astype(np.float32) / 255.0


def _box(mask):
    ys, xs = np.nonzero(mask)
    return (int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())) if len(xs) else None


def fid(cur, ref):
    """模型出的这一帧与端点合成图有多像：只比双方都实心的像素的颜色（三通道最大差，0–255），
    再比外形——实心范围的交并比、人物高度比、脚底线与左右中心。cur / ref 都是 uint8 RGBA。"""
    su, sr = cur[..., 3] > 127, ref[..., 3] > 127
    both = su & sr
    out = {"rgb_mean": None, "rgb_p99": None, "iou": None, "h_ratio": None, "feet_dy": None, "cx_dx": None}
    if both.any():
        d = np.abs(_solid(cur) - _solid(ref)).max(axis=-1)[both] * 255.0
        out["rgb_mean"], out["rgb_p99"] = round(float(d.mean()), 3), round(float(np.percentile(d, 99)), 1)
    union = su | sr
    if union.any():
        out["iou"] = round(float(both.sum()) / float(union.sum()), 4)
    bu, br = _box(su), _box(sr)
    if bu and br:
        hu, hr = bu[0] - bu[1], br[0] - br[1]
        out["h_ratio"] = round(hu / hr, 4) if hr else None
        out["feet_dy"] = bu[1] - br[1]
        out["cx_dx"] = round(((bu[2] + bu[3]) / 2.0) - ((br[2] + br[3]) / 2.0), 1)
    return out


def endpoint_checks(ref_first, ref_last, first, last, canvas_w=None):
    """首尾帧相对给定端点图的差距（只量不改）。返回 (fidelity, 错位, 提示)。
    fidelity: {"first": 第 0 帧 vs 锚点合成图, "last": 末帧 vs 立绘合成图, 或 None}
    错位:    两头的整体平移各是多少（相位相关，亚像素），以及两者之差——差得多说明人物在片中整体漂了，该重出。
    canvas_w: 这一段的画布宽，带 px 的门槛按它缩放（见 thresholds）；不给就是标定时的 1024。"""
    out, shift, flags = {"first": None, "last": None}, {"last_dy_dx": [0.0, 0.0], "first_dy_dx": [0.0, 0.0], "residual_px": 0.0}, []
    th = thresholds(canvas_w)
    last_like = th["last_like"]

    def off(ref, frame, label):
        if ref is None or frame.shape != ref.shape:
            return None
        dy, dx = common.phase_shift(common.luma_pm(common.to_pm(ref)), common.luma_pm(common.to_pm(frame)))
        if math.hypot(dy, dx) > th["max_shift"]:     # 相位相关只在两张图本来就几乎重合时可信
            flags.append("%s与端点图的相位相关峰离原点 %.1f px，不可信，按不错位处理" % (label, math.hypot(dy, dx)))
            return 0.0, 0.0
        return dy, dx
    o_last = off(ref_last, last, "末帧")
    o_first = off(ref_first, first, "第 0 帧")
    if o_last is not None:
        shift["last_dy_dx"] = [round(o_last[0], 3), round(o_last[1], 3)]
    if o_first is not None:
        shift["first_dy_dx"] = [round(o_first[0], 3), round(o_first[1], 3)]
        ry, rx = o_first[0] + (o_last[0] if o_last else 0.0), o_first[1] + (o_last[1] if o_last else 0.0)
        shift["residual_px"] = round(float(math.hypot(ry, rx)), 3)
        if shift["residual_px"] > th["residual_red"]:
            flags.append("首尾两帧相对各自端点图的错位相差 %.2f px：人物整体漂了 → 重出" % shift["residual_px"])
    if ref_first is not None and first.shape == ref_first.shape:
        out["first"] = fid(first, ref_first)
        if out["first"]["rgb_mean"] is not None and (out["first"]["rgb_mean"] > last_like[0] * 2 or (out["first"]["iou"] or 0) < 0.9):
            flags.append("第 0 帧与锚点合成图不够像（颜色平均差 %s、交并比 %s）" % (out["first"]["rgb_mean"], out["first"]["iou"]))
    if ref_last is not None and last.shape == ref_last.shape:
        f = out["last"] = fid(last, ref_last)
        bad = (f["rgb_mean"] is None or f["rgb_mean"] > last_like[0] or (f["iou"] or 0) < last_like[1]
               or abs((f["h_ratio"] or 0) - 1.0) > last_like[2] or abs(f["feet_dy"] or 0) > last_like[3])
        if bad:
            flags.append("末帧与立绘合成图不够像（颜色平均差 %s、交并比 %s、高度比 %s、脚底差 %s px；"
                         "门槛 %.0f / %.2f / ±%.1f%% / %g px）→ 重出" % (
                             f["rgb_mean"], f["iou"], f["h_ratio"], f["feet_dy"], last_like[0], last_like[1], last_like[2] * 100, last_like[3]))
    return out, shift, flags


def _rgb_f32(x):
    """首尾帧键色底 → float32 RGB。路径或 uint8 数组（RGB / RGBA）都行。"""
    if x is None:
        return None
    if isinstance(x, np.ndarray):
        return x[..., :3].astype(np.float32)
    return common.imread_rgba(x)[..., :3].astype(np.float32)


def detect_bg(rgb):
    """键色：第 1 帧四边像素的中位数（模型把 #00FF00 渲染成约 (1, 245, 0)，蓝幕同理，不要写死）。"""
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    return np.median(border, axis=0).round(0).astype(int)


def frame_metrics(raws, keyed, first=None, last=None):
    """逐帧指标。raws / keyed 是等长的可迭代对象，每给一对：原片 RGB（uint8 (H, W, 3)）与带透明通道的图
    （uint8 RGBA——抠像后的成品帧，或原片近似抠像的结果）。帧间差在原片 RGB 上算。
    帧间差只在「本帧或上一帧不是背景」的像素上算：不加这层掩码拿整帧算，差值会小一半，「结尾还在动」就看不出来。
    first / last 是喂给模型的首帧、末帧（键色底），路径或 uint8 数组都行，量「这一帧离首尾多远」用。
    返回 (raws 列表, keyed 列表, 逐帧记录列表)。"""
    first = _rgb_f32(first)
    last = _rgb_f32(last)
    raws_l, keyed_l, info = [], [], []
    prev = None
    for i, (pr, pk) in enumerate(zip(raws, keyed)):
        rgb = pr if isinstance(pr, np.ndarray) else common.imread_rgba(pr)[..., :3]
        k = pk if isinstance(pk, np.ndarray) else common.imread_rgba(pk)
        a = k[..., 3].astype(np.float32) / 255.0
        raws_l.append(rgb)
        keyed_l.append(k)
        rec = {"i": i, "bbox": bbox(a),
               "semi_pct": round(100.0 * ((a > 0.0) & (a < 1.0)).mean(), 2)}
        cur = rgb.astype(np.float32)
        if prev is not None:
            m = (a > 0.05) | (prev[1] > 0.05)
            rec["diff_prev"] = round(float(np.abs(cur - prev[0])[m].mean()) if m.any() else 0.0, 2)
        for tag, ref in (("first", first), ("last", last)):
            if ref is not None and ref.shape == cur.shape:
                mse = float(((cur - ref) ** 2).mean())
                rec["psnr_vs_%s" % tag] = round(10 * np.log10(255.0 ** 2 / max(mse, 1e-9)), 2)
        prev = (cur, a)
        info.append(rec)
    return raws_l, keyed_l, info


def ranges(info):
    """整段里人物最高点、最低点、左右边缘的活动范围（取各帧不透明框的并）。"""
    bb = [r["bbox"] for r in info if r["bbox"]]
    if not bb:
        return {"top_y_min_max": None, "bottom_y_min_max": None, "left_x_min_max": None, "right_x_min_max": None}
    return {"top_y_min_max": [min(b[1] for b in bb), max(b[1] for b in bb)],
            "bottom_y_min_max": [min(b[3] for b in bb), max(b[3] for b in bb)],
            "left_x_min_max": [min(b[0] for b in bb), max(b[0] for b in bb)],
            "right_x_min_max": [min(b[2] for b in bb), max(b[2] for b in bb)]}


def contact_sheet(images, path, cols, cell, fps):
    """逐帧拼图，每格标帧号与时间。images 是 RGB uint8 列表（全部同尺寸）。"""
    h, w = images[0].shape[:2]
    cw = cell
    ch = int(round(cw * h / w))
    rows = -(-len(images) // cols)
    im = Image.new("RGB", (cols * cw, rows * ch), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for i, fr in enumerate(images):
        x, y = (i % cols) * cw, (i // cols) * ch
        im.paste(Image.fromarray(fr, "RGB").resize((cw, ch), Image.BILINEAR), (x, y))
        d.rectangle([x + 2, y + 2, x + 46, y + 18], fill=(0, 0, 0))
        d.text((x + 5, y + 3), "#%d %.2fs" % (i, i / fps), fill=(255, 255, 255))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    im.save(path)


def hist_rgb(img_rgb, mask=None):
    """归一化的 3×32 bin 颜色直方图（拼成向量）。mask 为 bool 数组时只统计其中的像素。"""
    out = []
    for c in range(3):
        v = img_rgb[..., c].reshape(-1)
        if mask is not None:
            v = v[mask.reshape(-1)]
        h, _ = np.histogram(v, bins=32, range=(0.0, 256.0))
        s = h.sum()
        out.append(h / s if s else h.astype(float))
    return np.concatenate(out)


def mid_sample(raws_l, keyed_l, ref_first, ref_last, n=5):
    """中段抽样审查（调研记录 §2.3 拍板采纳）：原片中段等距抽 n 帧，在人物区域（keyed alpha 掩码）
    与首/末端点合成图比颜色直方图的平均绝对差（0 相同 → 1 完全不同），取较近一端。
    中段身份/服装漂移是端点指标的盲区（两端像、中间变）。阈值未标定——试点期只报不判，
    看过分布再定「看」线。返回 [{"i", "d_first", "d_last", "near"}, …] 或 None（缺端点/帧太少）。"""
    rf = ref_first if isinstance(ref_first, np.ndarray) else (common.imread_rgba(ref_first) if ref_first else None)
    rl = ref_last if isinstance(ref_last, np.ndarray) else (common.imread_rgba(ref_last) if ref_last else None)
    if rf is None or rl is None or len(raws_l) < 3:
        return None
    hf = hist_rgb(rf[..., :3], rf[..., 3] > 12)
    hl = hist_rgb(rl[..., :3], rl[..., 3] > 12)
    out = []
    idxs = [round((i + 1) * len(raws_l) / (n + 1)) for i in range(n)]
    for i in idxs:
        mask = keyed_l[i][..., 3] > 12
        if not mask.any() or keyed_l[i].shape[:2] != rf.shape[:2]:
            continue
        h = hist_rgb(raws_l[i], mask)
        d_first = round(float(np.abs(h - hf).mean()), 3)
        d_last = round(float(np.abs(h - hl).mean()), 3)
        out.append({"i": i, "d_first": d_first, "d_last": d_last,
                    "near": "first" if d_first <= d_last else "last"})
    return out or None


def stepping(info):
    """动作是不是逐帧在变：空转帧与隔帧比（2026-12-07 加）。只看逐帧表里的帧间差 diff_prev（人物像素上相邻两帧的平均色差，0–255）。

    为什么要有它：模型偶尔每隔一两帧才换一个姿势，中间那帧与前一帧是同一个姿势，看着像 12 帧/秒的顿挫。
    2026-12-06 查陆择·怔然就是这样，而当时的自检全过。它是按种子随机出现的，与 VAE / 步数 / 片长 / 首尾帧还是仅尾帧都无关，
    换种子重出是有效的办法（多数段重出一两次就逐帧在变），但每段有自己的出现率——出过的段每次重出约七成会再出（2026-12-07 实测 62 次，
    3 段 8 次都卡）——所以判出来直接重出，**不抽帧**：去掉空转帧不会让姿势变多。

    空转帧（相对着看，只数运动段）：
      运动段  首尾两个「帧间差 ≥ 整段最大变化 × step_window」的帧之间。每段片尾都有约半秒是停住的（到了底姿势不动），
              片头也常有一小段，那些是正常的，不能算。
      空转帧  运动段里，这一帧的变化 ≤ 左右邻居平均 × step_neighbor、且 < 最大变化 × step_max。
              没有「完全没差别」的帧（静止时帧间差的底噪就有 0.8–1.3），所以要相对邻居看。
    标红（两条任中一条；且整段最大变化 ≥ step_min_motion——几乎不动的段顿挫看不出来，不判）：
      空转帧 ≥ step_min_repeats 帧、占运动段 ≥ step_min_frac（运动段 ≥ step_min_window 帧）；
      或隔帧比 ≥ step_parity（帧间差按帧号奇偶分两组，大的一组占比；兜底抓「前半顺、后半才隔帧」的段）。
      隔帧比只认严格隔一帧，隔两三帧才动一下的不规则卡顿要靠空转帧（存量里多抓到 3 段）。
    门槛都在 common.DEFAULTS 里（step_*）。
    【实测，122 段】正常的段空转帧中位 0；没命中的段占比最高 22%（只有 2 帧），其余不到一成；命中的 35%–50%。

    返回 dict：max_diff / parity / window=[首, 尾] / window_frames / repeats / repeat_idx / repeat_frac / flagged / why
    （why ∈ repeats / parity / both；没有运动段时 window 为 None、window_frames 为 0）。"""
    out = {"max_diff": None, "parity": None, "window": None, "window_frames": 0, "repeats": 0, "repeat_idx": [],
           "repeat_frac": None, "flagged": False, "why": None}
    d = {r["i"]: r["diff_prev"] for r in info if r.get("i", 0) > 0 and r.get("diff_prev") is not None}
    if len(d) < 2:
        return out
    p = common.DEFAULTS
    order = sorted(d)
    mx, tot = float(max(d.values())), float(sum(d.values()))
    out["max_diff"] = round(mx, 2)
    even = sum(d[i] for i in order if i % 2 == 0)
    par = (max(even, tot - even) / tot) if tot > 0 else None           # 比较用未取整的值，报告里存三位小数
    out["parity"] = round(par, 3) if par is not None else None
    moves = mx >= p["step_min_motion"]
    if moves and par is not None and par >= p["step_parity"]:
        out.update({"flagged": True, "why": "parity"})
    big = [i for i in order if d[i] >= p["step_window"] * mx]
    if big:
        win = [i for i in order if big[0] <= i <= big[-1]]
        rep = []
        for i in win:
            nb = [d[j] for j in (i - 1, i + 1) if j in d]            # 运动段两头只有一侧邻居
            if nb and d[i] <= p["step_neighbor"] * (sum(nb) / float(len(nb))) and d[i] < p["step_max"] * mx:
                rep.append(i)
        frac = len(rep) / float(len(win))
        out.update({"window": [big[0], big[-1]], "window_frames": len(win), "repeats": len(rep), "repeat_idx": rep,
                    "repeat_frac": round(frac, 3)})
        if moves and len(win) >= p["step_min_window"] and len(rep) >= p["step_min_repeats"] and frac >= p["step_min_frac"]:
            out["flagged"] = True
            out["why"] = "both" if out["why"] == "parity" else "repeats"
    return out


def stepping_text(st):
    """空转帧的紧凑摘要（自检打印、批跑日志、复查表共用）：「空转帧 6/17（35%）、隔帧比 0.79」。"""
    st = st or {}
    par = "隔帧比 %.2f" % st["parity"] if st.get("parity") is not None else "隔帧比 —"
    if not st.get("window"):
        return "空转帧 0/0、" + par
    return "空转帧 %d/%d（%d%%）、%s" % (st["repeats"], st["window_frames"],
                                     int(round(100.0 * st["repeats"] / st["window_frames"])), par)


def stepping_flag(st):
    """标红时写进 flags 的那句。flags 会进自检报告、批跑日志和复查表的提示。"""
    how = "帧间差隔一帧大、隔一帧小" if st.get("why") == "parity" else "每隔一两帧才换姿势"
    return "动作不是逐帧在变（%s）：%s，看着卡 → 重出" % (stepping_text(st), how)


def measure(raws, keyed, first=None, last=None, ref_first=None, ref_last=None, keep_frames=False):
    """一段的指标。raws / keyed 等长，每给一对：
      raws   原片 RGB（uint8 (H, W, 3)）——帧间差与 psnr 在它上面算。原片已清理时可以是「成品帧垫了键色」的图，那样帧间差是估算；
      keyed  带透明通道的图（uint8 RGBA）——抠像后的成品帧，或原片近似抠像的结果。
    first / last      喂给模型的首尾帧（键色底），路径或数组；不给就不算逐帧的 psnr。
    ref_first / ref_last  两端点的透明合成图（uint8 RGBA 数组）；给了才量首尾帧还原度。
    keep_frames=True 时返回 (指标, 带透明通道的帧列表)——拼预览图要用；否则只返回指标。
    指标 dict 的同名项与 key_frames.py 的自检报告一致：
      frames / size / top_y_min_max / bottom_y_min_max / left_x_min_max / right_x_min_max /
      diff_prev_total / tail_mean / stepping / fidelity / shift / flags / frames_detail"""
    raws_l, keyed_l, info = frame_metrics(raws, keyed, first, last)
    frames = keyed_l
    n = len(frames)
    h, w = frames[0].shape[:2]
    fid, shift, flags = endpoint_checks(ref_first, ref_last, frames[0], frames[-1], canvas_w=w)   # 门槛按这一段的画布宽缩放
    step = stepping(info)                      # 空转帧 / 隔帧比：动作是不是逐帧在变（2026-12-07）
    if step["flagged"]:
        flags.append(stepping_flag(step))
    diffs = [r.get("diff_prev", 0.0) for r in info]
    out = {"frames": n, "size": [w, h]}
    out.update(ranges(info))
    out.update({"diff_prev_total": round(sum(diffs), 2),
                "tail_mean": round(float(np.mean(diffs[-3:])), 2) if len(diffs) >= 3 else 0.0,
                "stepping": step,
                "fidelity": fid, "shift": shift, "flags": flags, "frames_detail": info,
                "mid_sample": mid_sample(raws_l, keyed_l, ref_first, ref_last)})   # 中段抽样（只报不判，试点期看分布）
    return (out, frames) if keep_frames else out

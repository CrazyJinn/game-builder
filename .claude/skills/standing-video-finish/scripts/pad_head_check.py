# 只读核对「头顶余量」（skill standing-video-finish 的自动检查第 ④ 步，verify_install.py 调）：
# 读游戏里现在的雪碧图和清单，对每段立绘视频找出头抬得最高的那一帧，
# 量它在旧画布（高度 = 静态立绘，顶边在画布第 pad[1] 行）下会被裁掉多少，在现在的画布下离画布上沿还剩多少；
# 并出一张图：头最高的那一帧的头部，旧画布的顶边用红线标出，红线以上会被裁掉的部分涂红。
#
# 用法（从项目根跑）：
#   python -I pad_head_check.py [--report <install_report.json>] [--out <图.png>] [--only <立绘键,…>]
# 默认读 .cache/char-stand-video/install_report.json（install.py 写的），图写到 .cache/char-stand-video/pad_head_check.png。
import argparse
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
# 公共模块在上游 skill char-stand-video 里（两个 skill 共用工作区 .cache/char-stand-video/）
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "char-stand-video", "scripts")))
import common  # noqa: E402


def _font(size):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def frames_of(game, entry):
    frames = []
    for part in entry.get("sheets", [entry]):
        im = Image.open(os.path.join(game, part["sheet"])).convert("RGBA")
        cw, chh = im.width // int(part["cols"]), im.height // int(part["rows"])
        for i in range(int(part["frames"])):
            r, c = divmod(i, int(part["cols"]))
            frames.append(np.asarray(im.crop((c * cw, r * chh, (c + 1) * cw, (r + 1) * chh))))
    return frames


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="头顶余量核对")
    ap.add_argument("--report", default=None, help="install.py 写的安装报告（键 → 角色、pad、画布尺寸）")
    ap.add_argument("--out", default=None, help="输出图路径")
    ap.add_argument("--only", default=None, help="只查这些立绘键，逗号分隔")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)
    game = os.path.join(root, "99_game")
    report_path = args.report or os.path.join(common.work_dir(root), "install_report.json")
    report = common.load_json(report_path)
    manifest = common.load_json(os.path.join(game, "data", "portrait_anims.json"))
    if not report or not manifest:
        raise SystemExit("读不到安装报告 %s 或清单 portrait_anims.json" % report_path)
    only = set(x.strip() for x in args.only.split(",")) if args.only else None
    font, font_s = _font(17), _font(15)
    tiles, worst = [], None
    for key, info in report.items():
        entry = (manifest.get("actions") or {}).get(key)
        if entry is None or "pad" not in entry:
            print("%s（%s）: 清单里没有带 pad 的条目，跳过" % (info.get("variant", ""), key))
            continue
        if only and key not in only:
            continue
        frames = frames_of(game, entry)
        pl, pt, pr, pb = [int(v) for v in entry["pad"]]
        H, W = frames[0].shape[:2]
        tops = []
        for f in frames:
            ys, xs = np.nonzero(f[..., 3] > 127)
            tops.append((int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())))
        best = min(range(len(frames)), key=lambda i: tops[i][0])
        t_min = tops[best][0]
        crop_rows = max(0, pt - t_min)                      # 旧画布（高度 = 静态立绘）会裁掉的行数
        above = frames[best][t_min:pt, :, 3] > 127 if crop_rows else None
        n_px = int(above.sum()) if above is not None else 0
        name = "%s %s" % (info.get("who", ""), info.get("variant", ""))
        print("%s（%s）: 画布 %dx%d，pad 左 %d / 上 %d / 右 %d / 下 %d，%d 帧；头最高的是第 %d 帧：头顶在画布第 %d 行，"
              "旧画布的顶边在第 %d 行 → 旧画布会裁掉 %d 行（%d 个不透明像素）；现在的画布离上沿还剩 %d 行" % (
                  name, key, W, H, pl, pt, pr, pb, len(frames), best + 1, t_min, pt, crop_rows, n_px, t_min))
        print("    整段脚底 第 %d..%d 行；左右伸出 第 %d..%d 列（静态窗口 第 %d..%d 列）" % (
            min(t[1] for t in tops), max(t[1] for t in tops), min(t[2] for t in tops), max(t[3] for t in tops), pl, W - 1 - pr))
        if t_min < 0:
            print("    !! 头顶超出了画布上沿，会被裁")
        if worst is None or t_min < worst[0]:
            worst = (t_min, name)
        # 图：头部区域（从头顶上方 30 行到旧画布顶边下方 230 行），放大 2 倍；红线 = 旧画布顶边，其上方涂红
        f = frames[best]
        y0, y1 = max(0, t_min - 30), min(H, pt + 230)
        x0, x1 = max(0, tops[best][2] - 40), min(W, tops[best][3] + 40)
        a = f[y0:y1, x0:x1].astype(np.float32) / 255.0
        BG = np.array([111, 118, 128], np.float32) / 255.0
        rgb = a[..., :3] * a[..., 3:4] + BG * (1 - a[..., 3:4])
        Z = 2
        img = Image.fromarray((np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)).resize(((x1 - x0) * Z, (y1 - y0) * Z), Image.NEAREST).convert("RGB")
        if crop_rows:
            ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ImageDraw.Draw(ov).rectangle([0, (t_min - y0) * Z, img.width, (pt - y0) * Z], fill=(230, 40, 40, 110))
            img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
        d = ImageDraw.Draw(img)
        yy = (pt - y0) * Z
        d.line([0, yy, img.width, yy], fill=(255, 30, 30), width=3)
        d.text((6, max(0, yy - 24)), "旧画布顶边", fill=(255, 255, 255), font=font_s)
        if crop_rows:
            d.text((6, max(0, (t_min - y0) * Z - 24)), "旧画布会裁掉这部分", fill=(255, 255, 255), font=font_s)
        tile = Image.new("RGB", (max(img.width + 8, 420), img.height + 58), (40, 40, 44))
        tile.paste(img, (4, 26))
        d = ImageDraw.Draw(tile)
        d.text((6, 3), "%s（第 %d 帧，头最高）" % (name, best + 1), fill=(255, 255, 255), font=font)
        d.text((6, img.height + 30), "红色区域 %d 行，现在的画布完整保留" % crop_rows if crop_rows else "这一帧头顶没有超过静态立绘的顶边",
               fill=(230, 230, 230), font=font_s)
        tiles.append(tile)
    if tiles:
        cols = min(4, len(tiles))
        rows = -(-len(tiles) // cols)
        tw, th = max(t.width for t in tiles), max(t.height for t in tiles)
        sheet = Image.new("RGB", (cols * tw + 6 * (cols - 1), rows * th + 6 * (rows - 1)), (40, 40, 44))
        for i, t in enumerate(tiles):
            r, c = divmod(i, cols)
            sheet.paste(t, (c * (tw + 6), r * (th + 6)))
        out = args.out or os.path.join(common.work_dir(root), "pad_head_check.png")
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        sheet.save(out)
        print("图:", out, sheet.size)
    if worst and worst[0] < 0:
        print("结论: FAIL（%s 的头顶超出画布）" % worst[1])
        return 1
    print("结论: PASS" if tiles else "结论: 没有可查的段")
    return 0


if __name__ == "__main__":
    sys.exit(main())

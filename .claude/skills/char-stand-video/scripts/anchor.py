# 着装档案与锚点的前置检查（char-stand-video 用）。
#
# 锚点（每套着装一张正面平静站姿的立绘 static=1，所有立绘视频的首帧）是图里的普通立绘节点：
# 占位由 char-illus-designer / event-stager 建，图由 char-stand-designer 出、dashboard 批准——本 skill 只检查、不出图。
# 锚点的度量与合格判据在项目根的 .claude/scripts/standing_anchor.py（出锚点和检查锚点的共用一份）；
# 这里只做三件事：
#   1. 按着装把清单分组，检查每套着装的锚点节点是不是「已批准（11）且文件合格」（状态以节点为准，档案只是快照）；
#   2. 量该着装全部已批准立绘的「眼到脚底」距离，写着装档案 .cache/char-stand-video/outfits/<IllusDesign hexid>.json
#      （举手立绘的判定、键色、去溢色开关；profile 里的英文描述由人补，视频提示词要用）；
#   3. 锚点不是 11 的着装：打印对应命令（待审 → 先去 dashboard 批；其余 → char-stand-designer 出图），
#      或用 --drop-bad 把它们的段从清单里摘掉。
#
# 用法（从项目根跑）：
#   python -I anchor.py check --plan <plan.json> [--drop-bad] [--outfits <目录>]
#   python -I anchor.py sheet --plan <plan.json> [--out <图.png>]
# 退出码（check）：0 全部合格 / 1 有着装的锚点缺或不合格 / 2 读不到清单。
#   带了 --drop-bad：摘完清单里还有段 → 0（这些着装这次不做，不算错）；摘光了 → 1。
import argparse
import datetime
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402
import standing_anchor  # noqa: E402  在项目根的 .claude/scripts 里，common 已把那个目录放进 sys.path

PROFILE_TEMPLATE = {
    # 2026-12-01 双提示词方案：档案瘦到一句。subject/fabric/anchor_pose 删（代词由 Character.gender 派生、
    # 衣物声改模板常量、锚点姿势 = 该着装锚点自己 motion.md 的 end_pose，正式提示词不复述）；画风句归 00_init/美术风格.md；
    # 人物句首尾固定进模板，这里只留每套着装不同的「人物与衣物」。
    "outfit": "",            # 人物与衣物（英文，句中短语，不带首尾固定句与句号）：long dark brown hair tied in a high ponytail, wearing …
}


def check_outfit(clips, root, out_dir):
    """clips = 同一套着装的清单条目。返回着装档案 dict；锚点不是「已批准且合格」时档案里 anchor_ok=False。
    档案的键不要增减、写序不要动：profile / key / variants 被 gen_prompts.py、batch_run.py、align_endpoints.py、
    standing-video-finish 的 finish.py 按字段名读，anchor_ok / anchor_state 被 batch_run.py 当闸门用。
    锚点状态以节点为准（清单是第 1 步拍下的快照，节点是实时值——批跑开跑前还会再查一遍节点）。"""
    c0 = clips[0]
    hx = c0["illus_hexid"]
    prof_path = os.path.join(out_dir, hx + ".json")
    prof = common.load_json(prof_path, {}) or {}
    prof.update({"illus": c0["illus"], "illus_hexid": hx, "who": c0["who"], "char": c0["char"], "char_hexid": c0["char_hexid"],
                 "ds": c0["ds"], "ds_hexid": c0["ds_hexid"], "costume": c0["costume"],
                 "costume_hexid": c0["costume_hexid"], "costume_dir": c0["costume_dir"],
                 "anchor": c0.get("anchor"), "anchor_id": c0.get("anchor_id"), "anchor_status": c0.get("anchor_status"),
                 "anchor_md": None,
                 "illus_image": c0["illus_image"]})
    prof.setdefault("profile", dict(PROFILE_TEMPLATE))
    prof.setdefault("key", {"color": common.DEFAULTS["bg"], "no_despill": False})
    # 变体：量全部已批准的（不含锚点自己），算「眼到脚底 / 人物高」的中位数（判举手立绘用）与人物高中位数（查锚点取景用）
    variants, probs = standing_anchor.measure_variants(c0["illus"], root)
    prof["variants"] = variants
    info = {"illus": c0["illus"], "status": c0.get("illus_status"), "image_path": c0.get("illus_image"),
            "costume_dir": c0.get("costume_dir"), "who": c0.get("who"), "char": c0.get("char"),
            "costume": c0.get("costume"), "n_variants": variants.get("n"), "videos": 0,
            "anchor_id": c0.get("anchor_id"), "anchor_status": c0.get("anchor_status"),
            "anchor_image_path": (c0.get("anchor") or None),
            "design_exists": bool(c0.get("illus_image")) and os.path.exists(common.abs_path(root, c0["illus_image"])),
            "n_anchors": 1 if c0.get("anchor_id") else 0}
    st = standing_anchor.anchor_state_of(info, root, variants=variants)
    prof["anchor_state"] = st["state"]
    prof["anchor"] = st.get("anchor") or c0.get("anchor")
    prof["anchor_md"] = st.get("anchor_md")
    problems = list(probs)
    if st["state"] == "OK":
        am = st["measure"]
        # 每次按当前锚点的判据结果写（复位也在内）：旧锚点留下的 True 不能带给换过的新锚点
        prof["key"]["no_despill"] = bool(st.get("no_despill"))
        # 幕色跟着装走（judge_anchor 自动选，2026-11-30 蓝幕支线）：绿着装 → key.color 蓝键，
        # 垫底（align_endpoints --bg）、提示词（gen_prompts）、抠像（key_frames）全从 key.color 拿键色。
        prof["key"]["color"] = ("0000FF" if st.get("screen") == "blue" else common.DEFAULTS["bg"])
        prof["anchor_measure"], prof["anchor_problems"] = am, problems
        prof["anchor_ok"] = not problems
    else:
        prof["anchor_ok"] = False
        prof["anchor_problems"] = list(st.get("problems") or []) + problems
        if st.get("measure"):
            prof["anchor_measure"] = st["measure"]
    common.save_json(prof_path, prof)
    return prof


def cmd_check(args, root):
    root = common.project_root(args.root)
    plan = common.load_json(args.plan)
    if not plan:
        print("读不到清单 %s" % args.plan)
        return 2
    out_dir = args.outfits or os.path.join(common.work_dir(root), "outfits")
    groups = {}
    for c in plan["clips"]:
        groups.setdefault(c["illus_hexid"], []).append(c)
    bad = 0
    bad_outfits = []          # 这次做不了的着装：锚点不是「已批准且合格」
    for hx, clips in groups.items():
        prof = check_outfit(clips, root, out_dir)
        c0 = clips[0]
        v = prof["variants"]
        line = "%s %s（%s）  已批准变体 %d 个，眼到脚底中位数 %s；举手判定阈值 < %.1f" % (
            c0["who"], c0["costume_dir"], hx, v["n"], v["median"], (v["median"] or 0) * common.DEFAULTS["raised_ratio"])
        ok = bool(prof.get("anchor_ok"))
        print(("OK   " if ok else "缺/不合格 ") + line)
        if prof.get("anchor_measure"):
            am = prof["anchor_measure"]
            scr = prof.get("key", {}).get("color", "")
            keypct = am["blue_key_pct"] if scr.upper() == "0000FF" else am["green_key_pct"]
            print("       锚点 %s：人物高 %d，眼位在人物高的 %.1f%% 处，透明 %.1f%%，%s幕键冲突 %.2f%%" % (
                prof["anchor"], am["person_h"], 100.0 * am["eye_rel_y"], am["transparent_pct"],
                "蓝" if scr.upper() == "0000FF" else "绿", keypct))
        for p in prof.get("anchor_problems", []):
            print("       - " + p)
            bad += 1
        pr = prof.get("profile", {})
        missing = [k for k in ("outfit",) if not pr.get(k)]
        if missing:
            print("       - 着装档案还缺英文描述，要人补：%s（%s）" % (", ".join(missing), os.path.join(out_dir, hx + ".json")))
        raised = [x["variant"] for x in v["items"] if v["median"] and x["norm_eye_to_feet"] is not None
                  and x["norm_eye_to_feet"] < v["median"] * common.DEFAULTS["raised_ratio"]]
        if raised:
            print("       判为举手（外接框不是头到脚）的立绘：%s" % "、".join(raised))
        if not ok:
            bad_outfits.append((c0, prof))
    print("\n着装档案目录: %s" % out_dir)
    if not bad_outfits:
        return 0
    ids = [c0["illus"] for c0, _ in bad_outfits]
    stand_ids = [c0.get("anchor_id") for c0, _ in bad_outfits if c0.get("anchor_id")]
    waiting = [c0["illus"] for c0, prof in bad_outfits if prof.get("anchor_state") == "待审"]
    print("\n这 %d 套着装的锚点不是「已批准且合格」，现在做不了它们的段：" % len(bad_outfits))
    if waiting:
        print("  待审批（先去 dashboard 批准，10→11）：IllusDesign %s" % ",".join(waiting))
    todo = [c0 for c0, prof in bad_outfits if prof.get("anchor_state") != "待审"]
    if todo:
        if stand_ids:
            print("  出锚点图（付费）：char-stand-designer %s" % ",".join(
                c0.get("anchor_id") for c0 in todo if c0.get("anchor_id")))
        no_anchor_node = [c0["illus"] for c0, prof in bad_outfits
                          if prof.get("anchor_state") == "无占位"]
        if no_anchor_node:
            print("  其中还没有锚点节点的先建占位：standing_anchor.py ensure --illus %s" % ",".join(no_anchor_node))
    if not args.drop_bad:
        print("  其余着装要继续做，重跑本命令时加 --drop-bad（把这些着装的段从清单里摘掉）")
        return 1
    bad_hex = {c0["illus_hexid"] for c0, _ in bad_outfits}
    keep = [c for c in plan["clips"] if c.get("illus_hexid") not in bad_hex]
    dropped = [c for c in plan["clips"] if c.get("illus_hexid") in bad_hex]
    dropped_path = os.path.join(os.path.dirname(os.path.abspath(args.plan)), "plan_dropped.json")
    common.save_json(dropped_path, {
        "dropped_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "why": "锚点不是已批准且合格",
        "fix": ("standing_anchor.py ensure --illus " + ",".join(ids) + "；char-stand-designer "
                + ",".join(c0.get("anchor_id") for c0, _ in bad_outfits if c0.get("anchor_id"))),
        "outfits": [{"illus": c0["illus"], "who": c0["who"], "costume_dir": c0["costume_dir"],
                     "anchor_problems": prof.get("anchor_problems", [])} for c0, prof in bad_outfits],
        "clips": [{k: c.get(k) for k in ("stand", "key", "who", "variant", "video")} for c in dropped]})
    plan["clips"] = keep
    common.save_json(args.plan, plan)
    print("已从清单里摘掉这 %d 套着装的 %d 段；清单现在是 %d 段，摘掉的记录在 %s" % (
        len(bad_outfits), len(dropped), len(keep), dropped_path))
    return 1 if not keep else 0


def _font(size):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def cmd_sheet(args, root):
    root = common.project_root(args.root)
    plan = common.load_json(args.plan)
    groups = {}
    for c in plan["clips"]:
        groups.setdefault(c["illus_hexid"], []).append(c)
    H = 900
    tiles = []
    font = _font(18)
    for hx, clips in groups.items():
        c0 = clips[0]
        im = Image.new("RGBA", (420, H + 60), (111, 118, 128, 255))
        d = ImageDraw.Draw(im)
        d.text((10, 8), "%s  %s" % (c0["who"], hx), fill=(255, 255, 255), font=font)
        d.text((10, 32), "立绘 %d 个" % len(clips), fill=(230, 230, 230), font=font)
        if c0["anchor"] and os.path.exists(common.abs_path(root, c0["anchor"])):
            a = Image.open(common.abs_path(root, c0["anchor"])).convert("RGBA")
            a = a.resize((int(a.width * H / a.height), H), Image.LANCZOS)
            im.alpha_composite(a, ((420 - a.width) // 2, 60))
        else:
            d.text((10, H // 2), "缺锚点", fill=(255, 120, 120), font=font)
        tiles.append(im)
    if not tiles:
        print("清单里没有着装")
        return 0
    sheet = Image.new("RGBA", (sum(t.width for t in tiles) + 8 * (len(tiles) - 1), H + 60), (40, 40, 44, 255))
    x = 0
    for t in tiles:
        sheet.alpha_composite(t, (x, 0))
        x += t.width + 8
    out = args.out or os.path.join(common.work_dir(root), "anchors_overview.png")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sheet.convert("RGB").save(out)
    print("总览图:", out, sheet.size)
    return 0


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="着装档案与锚点的前置检查（只检查，不出图）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="查每套着装的锚点、写着装档案")
    p.add_argument("--plan", required=True)
    p.add_argument("--outfits", default=None, help="着装档案目录，默认 .cache/char-stand-video/outfits")
    p.add_argument("--drop-bad", action="store_true",
                   help="把锚点缺或不合格的着装的段从清单里摘掉（清单原地重写，摘掉的记录写同目录 plan_dropped.json）")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("sheet", help="把各套着装的锚点拼成一张总览图，给人看")
    p.add_argument("--plan", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_sheet)
    args = ap.parse_args()
    return args.fn(args, root=None)


if __name__ == "__main__":
    sys.exit(main())

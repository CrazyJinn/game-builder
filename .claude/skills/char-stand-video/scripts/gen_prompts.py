# 按 FL2VA 模板 v2 给每段立绘视频拼提示词，写进各自视频节点的产物目录（prompt.md）。
#
# 2026-12-01 双提示词方案：动作规格不再来自 motions.tsv（已退役），而是立绘组装时产出的伴生文件
# 立绘/<id>.motion.md（orientation / motion_tier / end_pose / transition / moving_hold?），
# 帧数由 motion_spec 按 (motion_tier, 有无 moving_hold) 派生、硬用图节点 frames 值。
# 着装档案只留每套着装不同的 outfit 一句（人物与衣物）+ 机器判定的 key.color；
# 人物句首尾 / 画风句是全局固定文本（画风句取 00_init/美术风格.md 的英文画风行）；
# 锚点姿势与末帧姿势全文都不进正式提示词（引用式锚定，2026-12-02 A/B 看片拍板）。
# 本脚本只做拼装和检查，不创作。校验不过（禁词 / 朝向矛盾 / 缺性别 / 缺档案）不落盘。
#
# 用法（从项目根跑）：
#   python -I gen_prompts.py --plan <plan.json> [--outfits <目录>] [--only <键,…>] [--dry-run] [--print]
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402

common._use_project_scripts()          # 把项目根 .claude/scripts 放进 sys.path（motion_spec 在那里）
import motion_spec  # noqa: E402       伴生动作规格的解析/校验/禁词（唯一口径）

DEFAULT_STYLE = "a clean lineart flat-color cel-shaded anime illustration with hard-edged two-tone shading"

ALIGN = ("How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark "
         "of the target video; Picture 2 (from Shot 1) aligns with the {sec}-second mark of the target video.")
BODY = ("integrated_multimodal_description: [Shot 1] 2D-animated, {style}, drawn in exactly the style of <Picture 1>. "
        "A full-body character sprite of {outfit} standing in the frame from head to toe against a perfectly flat, "
        "uniform, solid chroma-key {bgname} background. "
        "{She} starts in exactly the pose of <Picture 1>: {anchor_pose}. "
        "The camera holds a static shot for the entire video: no zoom, no pan, no movement of any kind. The character keeps "
        "exactly the same size and the same position in the frame, and {her} feet stay on the same spot. "
        "{transition} Step by step {she} comes to rest in exactly the pose of <Picture 2>: {end_pose}{hold} "
        "{Her} head, {her} expression and the way {her} body turns all move freely and naturally. {She} does not speak. "
        "The same single character throughout, {her} face and outfit unchanged from Picture 1 to Picture 2. "
        "The background stays the same flat solid {bgname} from the first frame to the last, with no shadow, no floor, no "
        "gradient and no vignette.")
SOUND = "overall_soundscape: Quiet room tone with the soft rustle of {her} clothing as {she} moves. {She} says nothing."
MUSIC = "non_diegetic_music: N/A"

# 仅尾帧模式（2026-12-03 用户裁定）：不给锚点首帧，唯一参考图就是末帧立绘——模型自由开场，落到立绘姿势。
# 开场句把人物的尺寸/位置锚到 <Picture 1>（唯一的参考图），避免没有首帧参照时人物变大变小或走进走出。
ALIGN_END_ONLY = ("How the reference picture aligns with the target video — Picture 1 (from Shot 1) aligns with the "
                  "{sec}-second mark of the target video.")
BODY_END_ONLY = ("integrated_multimodal_description: [Shot 1] 2D-animated, {style}, drawn in exactly the style of <Picture 1>. "
                 "A full-body character sprite of {outfit} standing in the frame from head to toe against a perfectly flat, "
                 "uniform, solid chroma-key {bgname} background. "
                 "The video opens with {her} already standing fully in the frame in a natural, relaxed standing pose, at the "
                 "same size and in the same position as in <Picture 1>. "
                 "The camera holds a static shot for the entire video: no zoom, no pan, no movement of any kind. The character keeps "
                 "exactly the same size and the same position in the frame, and {her} feet stay on the same spot. "
                 "{transition} Step by step {she} lands on the exact pose, spacing, and composition established by <Picture 1>.{hold} "
                 "{Her} head, {her} expression and the way {her} body turns all move freely and naturally. {She} does not speak. "
                 "The same single character throughout, {her} face and outfit unchanged from the first frame to the last. "
                 "The background stays the same flat solid {bgname} from the first frame to the last, with no shadow, no floor, no "
                 "gradient and no vignette.")

# 正式模板 = 引用式锚定（2026-12-02 用户看 A/B 对比拍板：B 臂胜）——端点只引用不复述：
# 锚点姿势全文与 end_pose 全文不进提示词，运动路径（transition）是主体。
# 旧 A 臂（模板 v2 全文复述端点）保留为对照开关（--arm-a）：锚点姿势句取该着装锚点自己 motion.md 的
# end_pose（anchor_pose_text）——锚点站姿 2026-12-02 起按角色写，不再是一句通用常量。
BODY_REF = ("integrated_multimodal_description: [Shot 1] 2D-animated, {style}, drawn in exactly the style of <Picture 1>. "
            "A full-body character sprite of {outfit} standing in the frame from head to toe against a perfectly flat, "
            "uniform, solid chroma-key {bgname} background. "
            "{She} starts in exactly the pose of <Picture 1>, standing calmly facing the camera. "
            "The camera holds a static shot for the entire video: no zoom, no pan, no movement of any kind. The character keeps "
            "exactly the same size and the same position in the frame, and {her} feet stay on the same spot. "
            "{transition} Step by step {she} lands on the exact pose, spacing, and composition established by <Picture 2>.{hold} "
            "{Her} head, {her} expression and the way {her} body turns all move freely and naturally. {She} does not speak. "
            "The same single character throughout, {her} face and outfit unchanged from Picture 1 to Picture 2. "
            "The background stays the same flat solid {bgname} from the first frame to the last, with no shadow, no floor, no "
            "gradient and no vignette.")


def seconds_str(frames, fps=24.0):
    s = frames / fps
    return "%.2f" % (int(s * 100 + 0.5) / 100.0)      # 39/24 = 1.625 → 1.63（别让浮点舍成 1.62）


def pronouns_from(gender):
    """Character.gender → 代词表。男 he/his、女 she/her；缺失/其它 → None（调用方报错，不回退——
    缺省回退 she 曾把男性角色的提示词整段写错代词）。"""
    g = (gender or "").strip()
    if g == "男":
        return {"she": "he", "She": "He", "her": "his", "Her": "His"}
    if g == "女":
        return {"she": "she", "She": "She", "her": "her", "Her": "Her"}
    return None


def anchor_pose_text(c, root):
    """A 臂要复述的锚点姿势英文句：该着装锚点自己 motion.md 的 end_pose（与锚点图同一次组装产出）。
    读不到（清单里没有锚点路径 / motion.md 不在 / 没有 end_pose）返回 None——调用方报错，不回退到通用句。"""
    p = c.get("anchor")
    if not p:
        return None
    ap = common.abs_path(root, os.path.splitext(p)[0] + ".motion.md")
    if not os.path.exists(ap):
        return None
    try:
        return " ".join((motion_spec.load(ap).get("end_pose") or "").split()) or None
    except motion_spec.MotionSpecError:
        return None


def style_en(root):
    """从 <数据根>/00_init/美术风格.md 提取英文画风句（art_style.style_en，唯一口径）；取不到回落默认。"""
    import art_style  # noqa: PLC0415  —— .claude/scripts 已在 sys.path（common._use_project_scripts）
    p = os.path.join(common.project_root(root), "00_init", "美术风格.md")
    try:
        s = art_style.style_en(open(p, encoding="utf-8").read())
    except OSError:
        return DEFAULT_STYLE
    return s or DEFAULT_STYLE


def bgname_of(key_color):
    bg = common.parse_hex(key_color)
    return ("green" if (bg[1] > 180 and bg[0] < 90 and bg[2] < 90)
            else "blue" if (bg[2] > 180 and bg[0] < 90 and bg[1] < 90)
            else "chroma-key %s" % key_color)


def sent(s):
    """去首尾空白，句末没有标点就补句号——几段文字首尾相接拼成一段，漏了标点两句会粘在一起。"""
    s = " ".join(str(s or "").split())
    return s if s.endswith((".", "!", "?")) else s + "."


def clause(s):
    """独立成句的规格文本（transition / end_pose）：在 sent() 之上把首字母大写——motion.md 里习惯小写开头
    （`her eyes light up…`），直接拼进提示词会跟在前一句的句号后面成了小写起句。moving_hold 是从句，不走这里。"""
    s = sent(s)
    return s[0].upper() + s[1:] if s else s


def build(clip, prof, spec, frames, key_color, anchor_ref=True, anchor_pose=None, end_only=False):
    """拼一份完整提示词。clip = 清单条目（gender）；prof = 着装档案（profile.outfit + key）；
    spec = motion_spec 解析并校验过的动作规格；frames = 最终帧数（L+hold=90）。
    end_only=True 走仅尾帧模板（2026-12-03 用户裁定：不给锚点首帧，唯一参考图是末帧立绘）；
    否则 anchor_ref=True（默认）走引用式锚定（端点只引用不复述，2026-12-02 拍板）；
    anchor_ref=False 是对照用的 A 臂（全文复述端点），必须传 anchor_pose = 该着装锚点的 end_pose
    （anchor_pose_text 的结果），缺了直接报错。"""
    if end_only and (not anchor_ref or anchor_pose):
        raise ValueError("end_only 与 A 臂（anchor_ref=False / anchor_pose）不能同用")
    if not anchor_ref and not (anchor_pose or "").strip():
        raise ValueError("A 臂（anchor_ref=False）要复述锚点姿势，必须传该着装锚点 motion.md 的 end_pose")
    pr = pronouns_from(clip.get("gender"))
    outfit = (prof.get("profile") or {}).get("outfit") or ""
    outfit = " ".join(outfit.split()).rstrip(".,")          # 句中插入，不带句号/逗号尾巴
    hold = ""
    if (spec.get("motion_tier") == "L" and (spec.get("moving_hold") or "").strip()):
        hold = " For about one second %s holds this pose, %s." % (pr["she"], sent(spec["moving_hold"]))
    fill = dict(pr)
    fill.update({
        "sec": seconds_str(frames),
        "style": prof.get("style_en") or style_en(None),
        "outfit": outfit,
        "anchor_pose": anchor_pose,
        "bgname": bgname_of(key_color),
        "transition": clause(spec["transition"]),
        "end_pose": clause(spec["end_pose"]),
        "hold": hold,
    })
    if end_only:
        align, body = ALIGN_END_ONLY, BODY_END_ONLY
    else:
        align, body = ALIGN, (BODY_REF if anchor_ref else BODY)
    return align.format(**fill) + "\n\n" + body.format(**fill) + "\n\n" + SOUND.format(**fill) + "\n\n" + MUSIC + "\n"


def final_text_problems(text):
    """对拼好的完整文本做最终复检：motion_spec 禁词。时间词的两处豁免——对齐声明的「…-second mark」
    是官方句式；保持尾巴句的「one second」是模板自己的固定句。其余出现即违规。"""
    low = text.lower().replace("  ", " ")
    hits = []
    for w in motion_spec.BANNED:
        if w not in low:
            continue
        if w in ("second", "seconds"):
            probe = low.replace("-second mark", " ").replace("one second", " ")
            if w not in probe:
                continue
        hits.append(w)
    return hits


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="按 FL2VA 模板 v2 拼立绘视频提示词（动作规格来自 motion.md）")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--outfits", default=None, help="着装档案目录，默认 .cache/char-stand-video/outfits")
    ap.add_argument("--only", default=None, help="只处理这些立绘键（逗号分隔）")
    ap.add_argument("--frames", type=int, default=None, help="节点 frames 缺失时的兜底帧数（正常不该用到）")
    ap.add_argument("--arm-a", action="store_true",
                    help="用旧 A 臂模板（端点全文复述）渲染；默认是引用式锚定（2026-12-02 拍板的正式模板）")
    ap.add_argument("--end-only", default=None,
                    help="这些立绘键用仅尾帧模板渲染（逗号分隔；2026-12-03 用户裁定，不给锚点首帧）")
    ap.add_argument("--dry-run", action="store_true", help="只检查和打印，不写文件")
    ap.add_argument("--print", action="store_true", help="把每份提示词全文打出来")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)
    plan = common.load_json(args.plan)
    if not plan:
        raise SystemExit("读不到清单 %s" % args.plan)
    outfits_dir = args.outfits or os.path.join(common.work_dir(root), "outfits")
    only = set(x.strip().lower() for x in args.only.split(",")) if args.only else None
    end_only = set(x.strip().lower() for x in args.end_only.split(",")) if args.end_only else set()
    if end_only and args.arm_a:
        raise SystemExit("--end-only 与 --arm-a 不能同用")
    problems, written = [], 0
    for c in plan["clips"]:
        key = c["key"].lower()
        if only and key not in only:
            continue
        if c["status"] != 11:
            continue
        tag = "%s %s（%s）" % (c["who"], c["variant"], key)
        # 1) 动作规格：清单里的 motion_path（老清单没有就从着装目录推导）
        mp = c.get("motion_path") or (
            "%s/立绘/%s.motion.md" % (c["costume_dir"], c["stand"]) if c.get("costume_dir") else None)
        if not mp or not os.path.exists(common.abs_path(root, mp)):
            problems.append("%s：缺动作规格 %s（立绘组装的两份产出之一，先补组装）" % (tag, mp))
            continue
        try:
            spec = motion_spec.load(common.abs_path(root, mp))
            errs, _w = motion_spec.validate(spec)
        except motion_spec.MotionSpecError as e:
            problems.append("%s：motion.md 解析失败 %s" % (tag, e))
            continue
        if errs:
            problems.append("%s：motion.md 校验不过 %s" % (tag, "；".join(errs)))
            continue
        # 2) 帧数：硬用图节点值；缺失才回落并告警
        frames = c.get("frames")
        if not frames:
            frames = args.frames or motion_spec.frames_of(spec)
            problems.append("%s：图节点没有 frames，兜底 %d（应在立绘出图时写入）" % (tag, frames))
        # 3) 着装档案（outfit 一句 + key.color）
        prof = common.load_json(os.path.join(outfits_dir, c["illus_hexid"] + ".json"))
        if not prof:
            problems.append("%s：缺着装档案 %s.json（先跑 anchor.py check --plan）" % (tag, c["illus_hexid"]))
            continue
        outfit = " ".join(((prof.get("profile") or {}).get("outfit") or "").split())
        if not outfit:
            problems.append("%s：着装档案 %s.json 缺 profile.outfit（人物与衣物一句）" % (tag, c["illus_hexid"]))
            continue
        if pronouns_from(c.get("gender")) is None:
            problems.append("%s：Character.gender 缺失（不是 男/女），代词没法定——先补 gender" % tag)
            continue
        key_color = prof.get("key", {}).get("color", common.DEFAULTS["bg"])
        c_end_only = key in end_only
        anchor_pose = None
        if args.arm_a:
            anchor_pose = anchor_pose_text(c, root)
            if not anchor_pose:
                problems.append("%s：A 臂要复述锚点姿势，但读不到这套着装锚点 motion.md 的 end_pose（%s）"
                                % (tag, c.get("anchor")))
                continue
        text = build(c, {"profile": {"outfit": outfit}, "key": prof.get("key") or {}, "style_en": style_en(root)},
                     spec, frames, key_color, anchor_ref=not args.arm_a, anchor_pose=anchor_pose,
                     end_only=c_end_only)
        hit = final_text_problems(text)
        if hit:
            problems.append("%s：提示词含不该出现的词 %s" % (tag, hit))
            continue
        print("%-28s %d 帧 %s 秒，%d 字符" % (tag, frames, seconds_str(frames), len(text)))
        if args.print:
            print("-" * 100)
            print(text)
            print("-" * 100)
        if not args.dry_run:
            if not c.get("out_dir"):
                problems.append("%s：清单里没有产物目录（视频节点还没建？先跑 graph.py create / show）" % tag)
                continue
            dst = common.abs_path(root, c["out_dir"] + "/prompt.md")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            written += 1
    for p in problems:
        print("!! " + p)
    if not args.dry_run:
        print("已写 %d 份提示词" % written)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

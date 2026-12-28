# 立绘视频的后半程（skill standing-video-finish 的编排）：已批准（status=11）的立绘视频 → 抠像 → 写 frames_path → 装进正式游戏；
# 顺带把游戏里已经不再有效的立绘视频条目摘掉。不生成视频（归 char-stand-video），不审批（归 dashboard）。
#
# 用法（从项目根跑；解释器用系统 Python 的隔离模式）：
#   python -I finish.py show [--ids <视频id|立绘id|节id,…>] [--rekey] [--reinstall] [--json <路径>]     只读：列出范围内每一段的判定
#   python -I finish.py run  [--ids …] [--rekey] [--reinstall] [--no-graph] [--dry-run]
#     --ids        范围：视频 id / 立绘 id / 节 id，逗号分隔。不给 = 图里全部立绘视频（∪ 游戏清单里已装的条目）
#     --rekey      已抠像的也重做抠像（抠像算法或去溢色设置变了）。原片没变、批准过的是绿底视频，所以不用重新审批，status 保持 11
#     --reinstall  已装进游戏的也重装（不重新抠像）——换机器后雪碧图缺失、安装报告丢了的时候用
#     --no-graph   试做：拷一份到工作区里抠，不写图、不进游戏
#     --dry-run    只打印判定，不抠像、不改任何文件
#   python -I finish.py clean [--ids …] [--apply]     安装验收之后清原片：只清已装进游戏且成品帧没变过的段，默认演练
#
# 原片和端点图都在工作区 .cache/char-stand-video/ 的节点目录下（work/nodes/<视频 hexid>/），不在节点目录里；节点目录里只有
# prompt.md、video.mp4 与抠像之后的 frames/（和三张预览）。工作区节点目录下两样：
#   raw/         原片（raw/<运行名>/）。必须活到抠像、装进游戏并验收之后，唯一的清理入口是 clean；
#   endpoints/   必留的三件套（透明底参照 ×2 + align.json）。复查量还原度、安装取参照图都靠它，原片清理之后还留着，clean 不清它。
#
# 每一段的判定（看的是**文件**，不是图里的 frames_path——那只是本 skill 写出去的结果，可能没写上）：
#   11、未抠像          抠像 → 写 frames_path → 复查 → 装进游戏
#   11、已抠像、未装    装进游戏（上次装到一半失败 / 换机器缺雪碧图 / 重做过抠像）
#   11、已抠像、已装    已完成，跳过
#   不是 11、在清单里   从游戏里摘掉、雪碧图删掉（驳回 / 级联作废之后靠这一步下架）
#   不是 11、不在清单   不动
#   异常（立绘不是 11、要抠像却没有原片）  跳过并报告
# 「已抠像」= frames/ 里有帧，且第 1 帧是带透明通道的 PNG（内容自证：成品帧是透明底，原片是不透明的键色底）。
#            原片还在的时候顺带对一下帧数，那只是流程内检查。  「已装」= 清单有该条目 ∧ 安装报告里记的帧指纹与现在的 frames/ 一致 ∧ 雪碧图都在。
# 产物目录里没有任何记录文件（2026-11-30）：「当前版是哪一版」看原片目录下唯一的那个子目录，指标要的话由 review.py 现算。
# 复查标红的段照装（内容指标在生成阶段就算过，人带着复查表去批的；批准了就装），只在汇报里放在最前面提示。
import argparse
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
UP = os.path.normpath(os.path.join(HERE, "..", "..", "char-stand-video", "scripts"))   # 上游 skill 的脚本目录（common / graph / key_frames / review 都在那里）
sys.path.insert(0, UP)
sys.path.insert(0, HERE)
import common  # noqa: E402
import graph  # noqa: E402
import review  # noqa: E402
from batch_run import call_logged, store_endpoints, store_keep_endpoints  # noqa: E402
from install import frames_sig  # noqa: E402

PY = [sys.executable, "-I"]
PREVIEWS = ("preview.gif", "sheet.png", "compare.png")
VERDICT_TEXT = {"key": "抠像后装", "install": "待装", "done": "已完成", "prune": "摘掉", "skip": "不动", "anomaly": "异常"}


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def load_json(path, default=None):
    """读 JSON：文件在但不是合法 JSON（写到一半被打断、被手改坏）按「没有」处理，不让整轮崩掉。"""
    return common.load_json_safe(path, default)


def scope_clips(args, root):
    """范围内的全部视频（graph.fetch_clips 的条目形态）。给了 ids 就按 ids 归到立绘；不给 = 图里全部 StandingVideo。"""
    anomalies = []
    if args.ids:
        ids = [x.strip() for x in args.ids.split(",") if x.strip()]
        stands, source = graph.resolve_ids(ids, root)
        anomalies += [{"stand": i, "why": "图里查不到这个 id（%s）" % (s.get("unknown") or "不是立绘 / 视频 / 节")}
                      for i, s in source.items() if "unknown" in s]
    else:
        stands = [r["id"] for r in common.cypher(
            "MATCH (st:StandingIllustration)-[:produces]->(v:StandingVideo) RETURN st.id AS id ORDER BY id LIMIT 2000", root)]
    clips = []
    for i in range(0, len(stands), 200):              # fetch_clips 一条查询带 200 个 id 的 OR 链
        cs, an = graph.fetch_clips(stands[i:i + 200], {}, root)
        clips += cs
        anomalies += an
    return clips, anomalies


def keyed_state(od, node=None, root=None):
    """成品帧在不在、是不是抠像出来的帧、和原片对不对得上。返回状态 dict（run / raw / frames / keyed / why）。
    「已抠像」的判据是内容自证（2026-11-30 用户裁定，不再看记录文件）：frames/ 里有帧，且第 1 帧是带透明通道的 PNG
    （成品帧是透明底，原片是不透明的键色底）。原片还在的时候顺带对一下帧数——那只是流程内检查，不是判据；
    原片清理过（装进游戏并验收之后）的段只剩成品帧，照样算已抠像。"""
    run = common.current_run(od, node, root)
    n_raw = len(common.frame_files(common.raw_dir(od, node, run, root))) if run else 0
    files = common.frame_files(os.path.join(od, "frames"))
    n_f = len(files)
    has_alpha = bool(files) and common.first_frame_transparent(files[0])
    ok = has_alpha and (n_raw == 0 or n_f == n_raw)
    if ok:
        why = ""
    elif n_f == 0:
        why = "已批准、未抠像"
    elif not has_alpha:
        why = "frames/ 里有 %d 帧，但第 1 帧不是带透明通道的 PNG（不是抠像出来的帧）" % n_f
    else:
        why = "帧数对不上：成品帧 %d、原片 %d" % (n_f, n_raw)
    return {"run": run, "raw": n_raw, "frames": n_f, "keyed": ok, "why": why}


def installed_state(c, ctx):
    """游戏里装的是不是现在这一版成品帧。返回 (是否已装, 没装的原因)。"""
    key, root = c["key"], ctx["root"]
    e = ctx["actions"].get(key)
    if not (isinstance(e, dict) and e.get("from_anchor")):
        return False, "清单里没有条目"
    for part in e.get("sheets") or [e]:
        if not os.path.exists(common.abs_path(root, "99_game/" + str(part.get("sheet", "")))):
            return False, "清单里有条目，但雪碧图 %s 不在（换机器 / 被清过）" % part.get("sheet")
    rec = ctx["inst_report"].get(key)
    if not isinstance(rec, dict):
        return False, "清单里有条目，但安装报告里没有这一段（工作区里的安装报告被清过？）"
    if "frames_sig" not in rec:
        return False, "安装报告是旧版的，没记成品帧指纹——重装一次就能确认游戏里是现在这一版"
    if rec.get("frames_sig") != frames_sig(os.path.join(common.abs_path(root, c["out_dir"]), "frames")):
        return False, "成品帧在装进游戏之后变过（重做过抠像）"
    return True, ""


def classify(c, st, ctx):
    """一段该怎么处理。返回 (判定, 说明)。"""
    args = ctx["args"]
    vs = c.get("v_status")
    in_manifest = isinstance(ctx["actions"].get(c["key"]), dict) and bool(ctx["actions"][c["key"]].get("from_anchor"))
    if vs == 11:
        if c.get("status") != 11:
            return "anomaly", "立绘不是已批准状态（%s）——视频批准了但立绘还会重做，不装" % common.STATUS_TEXT.get(c["status"], c["status"])
        if args.rekey and not st["raw"]:
            return "anomaly", "原片已经清理（装进游戏并验收之后清掉的），没法重做抠像——要重做只能重新生成、重新审批"
        if args.rekey:
            return "key", "重做抠像（--rekey）"
        if not st["keyed"]:
            if not st["raw"]:
                # 要抠像却没有原片：工作区被清过、换了机器，或者原片目录下不止一个子目录（不变量被破坏，见 common.current_run）
                return "anomaly", "原片不在盘上（原片目录下没有恰好一个带帧的子目录）——只能重新生成，再审批"
            return "key", st["why"]
        ok, why = installed_state(c, ctx)
        if args.reinstall:
            return "install", "重装（--reinstall）" if ok else why
        return ("done", "") if ok else ("install", why)
    if in_manifest:
        return "prune", "视频节点是「%s」，游戏里还挂着它的条目" % common.STATUS_TEXT.get(vs, "没有节点")
    return "skip", "视频节点是「%s」" % common.STATUS_TEXT.get(vs, str(vs))


def survey(args, root):
    """范围内的每一段：取状态、判定。返回 (rows, anomalies, ctx)；rows = [(clip, state, 判定, 说明)]。"""
    game = os.path.join(root, "99_game")
    manifest = common.load_json(os.path.join(game, "data", "portrait_anims.json")) or {}
    rep = load_json(os.path.join(common.work_dir(root), "install_report.json"))
    ctx = {"root": root, "args": args, "actions": manifest.get("actions") or {},
           "inst_report": (rep or {}) if isinstance(rep, dict) else {}}
    clips, anomalies = scope_clips(args, root)
    rows = []
    for c in clips:
        if not c.get("out_dir"):
            rows.append((c, None, "anomaly", "查不到产物目录（视频节点没写路径，或上游链断了）"))
            continue
        st = keyed_state(common.abs_path(root, c["out_dir"]), c.get("video_hexid") or c["key"], root)
        rows.append((c, st) + classify(c, st, ctx))
    if not args.ids:
        # 游戏清单里挂着、却没进范围的条目：范围是「全部有视频的立绘」，所以它们要么立绘 / 视频节点已被删（安装脚本会摘），
        # 要么上游链断了（fetch_clips 取不回；不动，报出来）
        known = {c["stand"] for c in clips}
        extra = sorted({common.from_hexid(k) for k, e in ctx["actions"].items()
                        if isinstance(e, dict) and e.get("from_anchor") and common.from_hexid(k) not in known})
        if extra:
            nv = {r["id"]: r["n"] for r in common.cypher(
                "MATCH (st:StandingIllustration) WHERE st.id IN [%s] "
                "OPTIONAL MATCH (st)-[:produces]->(v:StandingVideo) RETURN st.id AS id, count(v) AS n LIMIT 200"
                % ", ".join(common.q(i) for i in extra), root)}
            anomalies += [{"stand": i, "why": ("游戏清单里还挂着这个立绘的立绘视频条目，但图里已经没有视频节点——安装时摘掉"
                                               if nv.get(i, 0) == 0 else
                                               "游戏清单里还挂着这个立绘的立绘视频条目，但上游链断了（查不到角色 / 着装）——不摘，先修图")}
                          for i in extra]
    return rows, anomalies, ctx


def print_table(rows, anomalies):
    print("%-3s %-8s %-6s %-10s %-16s %-4s %-22s %s" % ("#", "判定", "角色", "变体", "立绘键", "帧", "运行名", "说明"))
    for i, (c, st, verdict, why) in enumerate(rows, 1):
        print("%-3s %-8s %-6s %-10s %-16s %-4s %-22s %s" % (
            i, VERDICT_TEXT[verdict], c["who"], c["variant"], c["key"], (st or {}).get("frames", "-"),
            (st or {}).get("run", "-") if st else "-", why))
    for a in anomalies:
        print("!! %s: %s" % (a["stand"], a["why"]))
    n = {}
    for _, _, verdict, _ in rows:
        n[verdict] = n.get(verdict, 0) + 1
    print("\n共 %d 段：%s" % (len(rows), "，".join(
        "%s %d" % (VERDICT_TEXT[k], n[k]) for k in ("key", "install", "done", "prune", "skip", "anomaly") if n.get(k)) or "无"))


def resolve_despill(c, outfits):
    """去溢色开关：看着装档案的 key.no_despill（生成时就是从它取的）；档案里没有就默认开。返回 bool（True = 不做去溢色）。
    档案可以由 anchor.py check 从锚点图重新量出来——档案丢了、而这套着装身上有绿 / 青色时，先重建档案再抠，别带着默认值硬抠。"""
    prof = load_json(os.path.join(outfits, c["illus_hexid"] + ".json")) or {}
    v = (prof.get("key") or {}).get("no_despill")
    if v is None:
        log("  %s %s：着装档案里没有 key.no_despill（%s）——去溢色按默认开；这套着装身上有绿 / 青色时，先跑 anchor.py check 重建档案再抠"
            % (c["who"], c["variant"], os.path.join(outfits, c["illus_hexid"] + ".json")))
    return bool(v)


def adopt_keyed(od, post):
    """抠像之后的落盘：换上新的成品帧，拷三张预览。原片不动；正式目录里不写任何记录文件（指标要的话由 review.py 现算）。
    换下来的上一版成品帧直接删（2026-11-30 用户裁定 D4：不留底）。为了中途出错不留半成品：新帧先挪进 frames.new，
    旧的改名让位，新的换名顶上，最后才删旧的；换名失败就把旧的挪回去。"""
    od = os.path.abspath(od)
    frames_dir, new_dir = os.path.join(od, "frames"), os.path.join(od, "frames.new")
    shutil.rmtree(new_dir, ignore_errors=True)
    shutil.move(os.path.join(post, "frames"), new_dir)
    old_dir = None
    if os.path.isdir(frames_dir):
        old_dir = frames_dir + ".old"
        shutil.rmtree(old_dir, ignore_errors=True)
        os.rename(frames_dir, old_dir)
    try:
        os.rename(new_dir, frames_dir)
    except BaseException:
        if old_dir and not os.path.isdir(frames_dir):
            os.rename(old_dir, frames_dir)          # 换名没成：把旧帧挪回去，别留下「一帧都没有」的节点目录
        raise
    if old_dir:
        shutil.rmtree(old_dir, ignore_errors=True)
    for f in PREVIEWS:
        shutil.copyfile(os.path.join(post, f), os.path.join(od, f))
    for f in ("run.json", "report.json"):              # 2026-11-30 之前的产物里遗留的记录文件：正式目录里不该有
        if os.path.exists(os.path.join(od, f)):
            os.remove(os.path.join(od, f))


def key_one(c, ctx):
    """对一段抠像。返回 {"status": done / fail, …}。"""
    root, work, args, outfits = ctx["root"], ctx["work"], ctx["args"], ctx["outfits"]
    key = c["key"]
    node = c.get("video_hexid") or key
    tag = "%s %s（%s）" % (c["who"], c["variant"], key)
    src_dir = common.abs_path(root, c["out_dir"])
    od = src_dir
    if args.no_graph:                              # 试做：把正式目录拷一份到工作区里做，不碰节点目录（会被替换的成品帧也一起拷，落盘路径才和真做时一样）；
        #                                          # 原片本来就在工作区，只读它
        od = os.path.join(work, "test_finish", key)
        if os.path.isdir(od):
            shutil.rmtree(od)
        shutil.copytree(src_dir, od, ignore=shutil.ignore_patterns(*PREVIEWS))
    run = common.current_run(src_dir, node, root)
    raw_dir = common.raw_dir(src_dir, node, run, root) if run else None      # 原片在工作区 .cache/char-stand-video/（common.raw_dir），不在节点目录里
    raws = common.frame_files(raw_dir) if raw_dir else []
    if not raws:
        return {"status": "fail", "why": "原片目录（%s）下不是恰好一个带帧的子目录，找不到要抠的原片"
                % common.raw_base(src_dir, node, root)}, None
    ep = common.raw_endpoints_dir(src_dir, node, run, root)                  # 五件：键色底 + 透明底参照 + 对齐记录
    end_only = common.endpoint_set_for(src_dir, node, root) == ("last_rgba.png", "align.json")
    need = ("last.png", "last_rgba.png", "align.json") if end_only else common.ENDPOINT_FILES
    if not all(os.path.exists(os.path.join(ep, f)) for f in need):
        # 早期生成的段：端点图只在工作区的散件里（align_endpoints 的输出目录），补存到原片旁，三件套补进节点目录
        src = os.path.join(work, "endpoints", c["video_hexid"] or key, run)
        if all(os.path.exists(os.path.join(src, f)) for f in need):
            store_endpoints(src, raw_dir)
            store_keep_endpoints(src, src_dir, node, root)
        else:
            return {"status": "fail", "why": "找不到端点图（原片旁的 endpoints/ 和工作区散件里都没有），量不了首尾帧还原度"}, None
    no_despill = resolve_despill(c, outfits)
    post = os.path.join(work, "out", run)
    if os.path.isdir(post):
        shutil.rmtree(post)
    klog = os.path.join(work, "logs", run + ".key.log")
    cmd = PY + [os.path.join(UP, "key_frames.py"), "--raw", raw_dir, "--out", os.path.join(work, "out"), "--name", run,
                "--no-mp4",                             # 原片目录里的 mp4 是母版，不重新编码
                "--last", os.path.join(ep, "last.png"), "--ref-last", os.path.join(ep, "last_rgba.png")]
    if not end_only:                                    # 仅尾帧段（2026-12-03 裁定）没有锚点首帧，不传 first，跳过首帧还原度
        cmd += ["--first", os.path.join(ep, "first.png"), "--ref-first", os.path.join(ep, "first_rgba.png")]
    if no_despill:
        cmd.append("--no-despill")
    log("%s 抠像：%d 帧，去溢色%s" % (tag, len(raws), "关" if no_despill else "开"))
    if call_logged(cmd, klog, root) != 0 or not os.path.exists(os.path.join(post, "report.json")):
        return {"status": "fail", "why": "抠像出错", "log": klog}, None
    if len(common.frame_files(os.path.join(post, "frames"))) != len(raws):
        return {"status": "fail", "why": "抠像后帧数对不上", "log": klog}, None
    adopt_keyed(od, post)
    report = load_json(os.path.join(post, "report.json"), {}) or {}      # 工作区里的自检报告，只用来打日志
    fid = report.get("fidelity") or {}
    log("完成 %s：末帧与立绘的差距 %s；%s" % (
        tag, (fid.get("last") or {}).get("rgb_mean"),
        "首帧还原度不适用（仅尾帧）" if end_only else "首帧残余错位 %s px" % (report.get("shift") or {}).get("residual_px")))
    for f in report.get("flags") or []:
        log("  注意 %s：%s" % (tag, f))
    return {"status": "done", "run": run, "frames": len(raws), "out_dir": od}, None


def write_frames_path(c, ctx, klog):
    """保存结果：抠像完成、成品帧在盘上之后才写 frames_path（status 不动）。
    graph.py frames 里会再核一遍：节点是 11、frames/ 帧数等于原片。写后它自己读回。"""
    if call_logged(PY + [os.path.join(UP, "graph.py"), "frames", "--video", c["video"], "--out-dir", c["out_dir"]],
                   klog, ctx["root"]) != 0:
        raise RuntimeError("写 frames_path 没成功（见 %s）" % klog)


def cmd_finish(args, root):
    work = args.work or os.path.join(common.work_dir(root), "work")
    rows, anomalies, ctx = survey(args, root)
    ctx.update({"work": work, "outfits": args.outfits or os.path.join(common.work_dir(root), "outfits")})
    if args.json:
        common.save_json(args.json, {"scope": args.ids, "rows": [
            {"key": c["key"], "who": c["who"], "variant": c["variant"], "video": c["video"], "v_status": c.get("v_status"),
             "verdict": verdict, "why": why, "state": st, "out_dir": c.get("out_dir")} for c, st, verdict, why in rows],
            "anomalies": anomalies})
    n = {}
    for _, _, verdict, _ in rows:
        n[verdict] = n.get(verdict, 0) + 1
    if args.cmd == "show" or args.dry_run:
        print("%s范围内 %d 段" % ("[演练] " if args.dry_run else "", len(rows)))
        print_table(rows, anomalies)
        if args.dry_run and (n.get("key") or n.get("install") or n.get("prune")):
            print("[演练] 真正执行时会：抠像 %d 段、装 %d 段、从游戏里摘掉 %d 个条目；演练不抠像、不改任何文件" % (
                n.get("key", 0), n.get("key", 0) + n.get("install", 0), n.get("prune", 0)))
        return 0

    os.makedirs(os.path.join(work, "logs"), exist_ok=True)
    failures, reds, looks, keyed_now, to_install = [], [], [], [], []
    n_fixed = 0
    flog = os.path.join(work, "logs", "finish.log")

    def fix_path(c):
        """成品帧已经抠好、图里的 frames_path 却是空的或对不上（上次写图没成）：只补写图，不重抠。成功返回 True。"""
        nonlocal n_fixed
        if c.get("v_frames") == c["out_dir"] + "/frames":
            return True
        try:
            write_frames_path(c, ctx, flog)
            n_fixed += 1
            return True
        except RuntimeError as exc:
            failures.append("%s %s（%s）：%s" % (c["who"], c["variant"], c["key"], exc))
            return False

    for c, st, verdict, why in rows:
        tag = "%s %s（%s）" % (c["who"], c["variant"], c["key"])
        if verdict == "anomaly":
            failures.append("%s：%s" % (tag, why))
        elif verdict == "key":
            r, _ = key_one(c, ctx)
            if r["status"] != "done":
                failures.append("%s：抠像失败——%s%s" % (tag, r["why"], ("（见 " + r["log"] + "）") if r.get("log") else ""))
                continue
            keyed_now.append(c)
            if not args.no_graph and fix_path(c):
                to_install.append(c)
        elif verdict == "install":
            if fix_path(c):
                to_install.append(c)
        elif verdict == "done":
            fix_path(c)
    if n_fixed:
        log("补写了 %d 个节点的 frames_path（成品帧早在盘上，只是图里没写上）" % n_fixed)

    # 复查：这一轮抠过像的段（只提示不拦；内容指标在生成阶段就算过，人带着复查表批的）。指标是现算的，每段十几秒，所以并行
    if keyed_now and not args.no_graph:
        for c, (level, m, hints) in zip(keyed_now, review.judge_many(keyed_now, root)):
            tag = "%s %s（%s）" % (c["who"], c["variant"], c["key"])
            if level == "red":
                reds.append("%s：%s" % (tag, "；".join(hints)))
            elif hints:
                looks.append("%s：%s" % (tag, "；".join(hints)))

    rc, ran_install = 0, False
    prune_rows = [c for c, _, v, _ in rows if v == "prune"]
    if (to_install or prune_rows) and not args.no_graph:
        plan = {"scope": args.ids or "全部", "written_by": "standing-video-finish/finish.py", "clips": to_install + prune_rows}
        plan_path = os.path.join(common.work_dir(root), "finish_plan.json")
        common.save_json(plan_path, plan)
        log("装进游戏：%d 段；安装脚本顺带把游戏里已不再有效的立绘视频条目摘掉（这次 %d 个）" % (len(to_install), len(prune_rows)))
        ilog = os.path.join(work, "logs", "finish_install.log")
        rc = call_logged(PY + [os.path.join(HERE, "install.py"), "--plan", plan_path], ilog, root)
        ran_install = True
        if rc != 0:
            failures.append("安装有没装成的段（见 %s）" % ilog)

    print("\n== 汇总 ==")
    print("抠像 %d 段，补写 frames_path %d 个，送装 %d 段%s" % (
        len(keyed_now), n_fixed, len(to_install), "（试做，没有真装）" if args.no_graph else ""))
    print("已完成跳过 %d 段，不动 %d 段，异常 %d 段" % (n.get("done", 0), n.get("skip", 0), n.get("anomaly", 0)))
    if n.get("prune"):
        print("游戏清单里已不再有效的 %d 个条目：%s" % (
            n["prune"], "安装脚本已把它们从游戏里摘掉" if ran_install else "这次没有跑安装，还没摘（不带 --no-graph 再跑一次）"))
    if reds:
        print("\n!! 复查标红 %d 段（照装了——它们是批准过的；要下架就去 dashboard 驳回，再跑一次本 skill）：" % len(reds))
        for x in reds:
            print("  · " + x)
    if looks:
        print("\n复查要看 %d 段（不影响安装）：" % len(looks))
        for x in looks:
            print("  · " + x)
    if failures:
        print("\n没做成的 %d 项：" % len(failures))
        for x in failures:
            print("  · " + x)
        rc = 1
    if to_install and not args.no_graph:
        print("\n下一步：让 Godot 导入新雪碧图并跑自动检查（先关 Godot 编辑器；都是 headless，不开窗口）：")
        print('  "%s" --headless --import --path 99_game' % common.DEFAULTS["godot"])
        print('  "%s" -I "%s"' % (sys.executable, os.path.join(HERE, "verify_install.py")))
    return 1 if rc else 0


def dir_size(d):
    return sum(os.path.getsize(os.path.join(b, f)) for b, _, fs in os.walk(d) for f in fs)


def purge_raw(od, node, root):
    """清掉一个视频节点的原片目录（工作区节点目录下的 raw/ 整个：原片帧、原视频、原片旁的端点五件、原片拼图、自检报告）。
    同一节点目录下的必留三件套 endpoints/ 不动——原片清掉之后，复查量还原度、重装取参照图还靠它。
    只给 cmd_clean 调（原片唯一的清理入口）。原片目录不在时什么都不做。"""
    base = common.raw_base(od, node, root)
    if os.path.isdir(base):
        shutil.rmtree(base, ignore_errors=True)


def cmd_clean(args, root):
    """安装验收之后清原片——原片唯一的清理入口（2026-11-30 用户裁定 D8）。
    只清「已批准 ∧ 已抠像 ∧ 已装进游戏且成品帧指纹与现在一致」的段的原片目录（raw/）：成品帧在正式目录里，游戏里能播，
    原片已经没有用处。同一节点目录下的必留三件套（endpoints/）留着。待审的、没装成的、要重抠的一律不动。
    默认只演练，--apply 才真删。清掉之后这些段不能再重抠，要重做只能重新生成、重新审批。"""
    rows, anomalies, ctx = survey(args, root)
    todo = [(c, st) for c, st, verdict, why in rows if verdict == "done" and st["raw"]]
    already = sum(1 for c, st, verdict, why in rows if verdict == "done" and not st["raw"])
    print("%s范围内 %d 段：已装进游戏且原片还在的 %d 段%s；原片已经清过的 %d 段；其余 %d 段不动" % (
        "[演练] " if not args.apply else "", len(rows), len(todo), "会被清" if args.apply else "会被清（演练，没删）", already,
        len(rows) - len(todo) - already))
    freed = 0
    for c, st in sorted(todo, key=lambda x: x[0]["key"]):
        d = common.raw_base(common.abs_path(root, c["out_dir"]), c["video_hexid"], root)
        size = dir_size(d) if os.path.isdir(d) else 0
        freed += size
        print("  %s %s（%s）  原片 %s  %.0f MB" % (c["who"], c["variant"], c["key"], st["run"], size / 2 ** 20))
    for a in anomalies:
        print("!! %s: %s" % (a["stand"], a["why"]))
    if not args.apply:
        print("演练：没删任何东西，合计 %.2f GB。确认之后加 --apply（只清原片目录 raw/，必留的端点三件套 endpoints/ 留着）" % (freed / 2 ** 30))
        return 0
    for c, st in todo:
        purge_raw(common.abs_path(root, c["out_dir"]), c["video_hexid"], root)
    after = [c for c, st in todo if os.path.isdir(common.raw_base(common.abs_path(root, c["out_dir"]), c["video_hexid"], root))]
    print("清了 %d 段的原片，释放 %.2f GB%s。这些段以后不能重抠，要重做只能重新生成、重新审批" % (
        len(todo) - len(after), freed / 2 ** 30, "（%d 段没删干净，见上）" % len(after) if after else ""))
    return 1 if after else 0


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="已批准立绘视频的后半程：抠像 → 写 frames_path → 装进正式游戏（skill standing-video-finish）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, h in (("show", "只读：列出范围内每一段的判定"), ("run", "抠像、写图、装进游戏、摘掉失效条目")):
        p = sub.add_parser(name, help=h)
        p.add_argument("--ids", default=None, help="视频 id / 立绘 id / 节 id，逗号分隔；不给 = 全部立绘视频")
        p.add_argument("--rekey", action="store_true", help="已抠像的也重做抠像（不用重新审批）")
        p.add_argument("--reinstall", action="store_true", help="已装进游戏的也重装")
        p.add_argument("--no-graph", action="store_true", help="试做：拷一份到工作区里抠，不写图、不进游戏")
        p.add_argument("--dry-run", action="store_true", help="只打印判定，不抠像、不改任何文件")
        p.add_argument("--json", default=None, help="（show）把判定写成 JSON")
        p.add_argument("--outfits", default=None, help="着装档案目录，默认 .cache/char-stand-video/outfits")
        p.add_argument("--work", default=None, help="工作目录，默认 .cache/char-stand-video/work")
        p.add_argument("--root", default=None)
        p.set_defaults(fn=cmd_finish)
    p = sub.add_parser("clean", help="安装验收之后清原片（只清已装进游戏且成品帧没变过的段；默认演练）")
    p.add_argument("--ids", default=None, help="视频 id / 立绘 id / 节 id，逗号分隔；不给 = 全部立绘视频")
    p.add_argument("--apply", action="store_true", help="真删；不带就只列出会清哪些")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_clean, rekey=False, reinstall=False)
    args = ap.parse_args()
    root = common.project_root(args.root)
    return args.fn(args, root)


if __name__ == "__main__":
    sys.exit(main())

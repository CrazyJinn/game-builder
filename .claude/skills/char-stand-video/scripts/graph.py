"""立绘视频的全部图读写（char-stand-video 与 standing-video-finish 共用）：查状态（含按节 / 按视频展开）、兜底建 StandingVideo 节点、
生成后保存结果、抠像后写 frames_path、审批 / 重做（备用）、全量清单、核对。

Cypher 只在这个文件里出现，字段名以 schema/角色/数据字典.md 与 边.md 为准。

用法（都从 game-builder 根跑）：
  python -I graph.py show    --ids <立绘id|节id|视频id,...> [--plan <plan.json 路径>]   只读：列出要做的立绘与它们的视频节点；
                                                                                          角色不是 P0 / P1 的立绘摘出清单，记在 plan 的 excluded 键
  python -I graph.py create  --plan <plan.json>                                      给已批准且没有视频节点的立绘建节点（status=0）；角色不是 P0 / P1 的不建
  python -I graph.py save    --stand <立绘id> --video <视频id> --out-dir <产物目录>     生成后的保存结果：写 prompt_path / video_path + status=10，
                                                                                          frames_path 置空（先核对文件都在；节点已是 11 时拒写）
  python -I graph.py frames  --video <视频id> --out-dir <产物目录>                    抠像后的保存结果：只写 frames_path，status 不动（须为 11）
  python -I graph.py list    [--json]                                                 全部 StandingVideo 对应的立绘 id（新 skill 不带 ids 时的全量范围）
  python -I graph.py approve --ids <视频id,...>                                       待审(10) → 批准(11)：备用，常规审批在 dashboard
  python -I graph.py redo    --ids <视频id,...>                                       置回 -1 作废重做（只对 P0 / P1 角色的视频执行）
  python -I graph.py verify                                                             核对边数、sync、一立绘一视频、status 分布
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import standing_anchor  # noqa: E402  common 已把项目根的 .claude/scripts 放进 sys.path

STAND_FIELDS = ()   # 2026-12-01 双提示词方案：六字段退役，动作规格在伴生 motion.md，档位在 orientation/motion_tier/frames

ANCHOR_STATE_TEXT = {11: "已批准", 10: "待审", 0: "待出图", -1: "待重出"}

# 角色等级门：立绘动画只给这两个等级的角色出，未评级按 P2。门只管「生成」——已批准的照常由
# standing-video-finish 抠像进游戏，待审的照常人审；fetch_clips 只带 prio 字段、不过滤（下游也要取到任何等级的段）
from pathlib import Path as _P

sys.path.insert(0, str(_P(__file__).resolve().parents[4]))            # game-builder 根：gamebuilder
from gamebuilder import schema as _schema  # noqa: E402

VIDEO_PRIORITIES = _schema.video_priorities()      # 角色/约定.md priority 表「立绘动画 = 出」；推进器 pd_rules / dashboard hints 同一来源
GATE_TEXT = "立绘动画只给 P0 / P1 的角色出，未评级按 P2"
GATE_FIX = ("要给别的角色出，先把它的 priority 改成 P0 / P1——用项目根的 cypher_exec.py 直接 SET，"
            "不要走 dashboard 的节点编辑卡（会级联作废整条美术链）")
EXCLUDED_FIELDS = ("stand", "key", "who", "variant", "prio", "video", "v_status")   # 排除记录留在 plan 里的字段


def video_allowed(prio):
    """这个角色等级的立绘能不能出视频。None（未评级 / 查不到）不合格。"""
    return prio in VIDEO_PRIORITIES


def gate_reason(c):
    """这一段为什么不生成。清单是改动前出的（clip 没有 prio 键）时提示重跑 show。"""
    if "prio" not in c:
        return "清单是旧的，没有角色优先级，重跑 graph.py show"
    return "角色优先级 %s，%s" % (c.get("prio") or "未评级", GATE_TEXT)


def gate_clips(clips):
    """按角色等级把清单分成两组：(保留的 clip, 排除记录的摘要)。摘要的 prio 在旧清单上写「旧清单」，和逐行的跳过原因对得上。"""
    keep = [c for c in clips if video_allowed(c.get("prio"))]
    out = []
    for c in clips:
        if video_allowed(c.get("prio")):
            continue
        e = {k: c.get(k) for k in EXCLUDED_FIELDS}
        if "prio" not in c:
            e["prio"] = "旧清单"
        out.append(e)
    return keep, out


def print_gate_summary(excluded):
    """排除汇总：按角色（优先级）数段，并交代怎么才能出。"""
    if not excluded:
        return
    by = {}
    for e in excluded:
        k = (e.get("who") or "?", e.get("prio") or "未评级")
        by[k] = by.get(k, 0) + 1
    print("\n已排除 %d 段（%s）：%s" % (len(excluded), GATE_TEXT, "、".join(
        "%s（%s）%d 段" % (who, prio, n) for (who, prio), n in sorted(by.items(), key=lambda kv: (-kv[1], kv[0])))))
    print("  已有的视频不受影响：已批的照常进游戏，待审的照常人审。%s。" % GATE_FIX)


def _or_chain(ids):
    return " OR ".join("n.id = %s" % common.q(i) for i in ids)


def anchors_of(illus_ids, root):
    """这些着装的锚点节点（static=1）→ {illus: {aid, a_status, a_image}}。每套至多一条（多的记异常）。"""
    if not illus_ids:
        return {}
    where = " OR ".join("il.id = %s" % common.q(i) for i in set(illus_ids))
    rows = common.cypher(
        "MATCH (il:IllusDesign)-[:expands_to]->(a:StandingIllustration) "
        "WHERE (%s) AND coalesce(a.static, 0) = 1 "
        "RETURN il.id AS illus, a.id AS aid, a.status AS a_status, a.image_path AS a_image "
        "ORDER BY aid LIMIT 200" % where, root)
    out = {}
    for r in rows:
        out.setdefault(r["illus"], []).append(r)
    return out


def resolve_ids(ids, root):
    """把用户给的 id 归到立绘上：立绘 id 直接用；节 id 沿「节 →produces→ 台词行 →uses→ 立绘」展开；
    视频id（StandingVideo）定位到它的立绘。返回 (立绘顺序, 来源信息)。"""
    rows = common.cypher("MATCH (n) WHERE %s RETURN n.id AS id, labels(n)[0] AS label ORDER BY id LIMIT 50"
                         % _or_chain(ids), root)
    label_of = {r["id"]: r["label"] for r in rows}
    stands, source = [], {}
    for i in ids:
        label = label_of.get(i)
        if label == "StandingIllustration":
            stands.append(i)
            source.setdefault(i, {"uses": None, "sections": []})
        elif label == "Section":
            sub = common.cypher(
                "MATCH (s:Section {id:%s})-[e:produces]->(l:LineAudio {op:'say'})-[u:uses]->(st:StandingIllustration) "
                "RETURN st.id AS stand, count(l) AS uses, min(e.order) AS first_order ORDER BY first_order LIMIT 200"
                % common.q(i), root)
            for r in sub:
                if r["stand"] not in stands:
                    stands.append(r["stand"])
                source.setdefault(r["stand"], {"uses": 0, "sections": []})
                source[r["stand"]]["uses"] += int(r["uses"])
                source[r["stand"]]["sections"].append(i)
        elif label == "StandingVideo":
            for r in common.cypher("MATCH (st:StandingIllustration)-[:produces]->(v:StandingVideo {id:%s}) "
                                   "RETURN st.id AS stand ORDER BY stand LIMIT 5" % common.q(i), root):
                if r["stand"] not in stands:
                    stands.append(r["stand"])
                source.setdefault(r["stand"], {"uses": None, "sections": []})
        else:
            source.setdefault(i, {"unknown": label})
    return stands, source


def fetch_clips(stands, source, root):
    """一次查询取回每张立绘的上下文与它（可能已有）的视频节点。返回 (clips, anomalies)。
    锚点从节点取（static=1 的那个），不是按目录推：待审 / 待重出的锚点在表里看得见。"""
    if not stands:
        return [], []
    rows = common.cypher(
        "MATCH (st:StandingIllustration) WHERE %s "
        "MATCH (il:IllusDesign)-[:expands_to]->(st) "
        "MATCH (ds:DesignSheet)-[:produces]->(il) "
        "MATCH (ch:Character)-[:has_appearance]->(:AppearanceStyle)-[:produces]->(ds) "
        "OPTIONAL MATCH (il)<-[:outfit_for]-(cos:CostumeStyle) "
        "OPTIONAL MATCH (st)-[:produces]->(v:StandingVideo) "
        "RETURN st.id AS stand, st.variant_label AS variant, st.status AS status, st.image_path AS image_path, "
        "st.vibe AS vibe, coalesce(st.static, 0) AS is_anchor, st.orientation AS orientation, "
        "st.motion_tier AS motion_tier, st.frames AS frames, il.id AS illus, il.image_path AS illus_image, "
        "il.display_scale AS display_scale, il.status AS illus_status, cos.id AS costume, ds.id AS ds, "
        "ch.id AS char, ch.name AS who, ch.gender AS gender, ch.priority AS prio, "
        "v.id AS video, v.status AS v_status, v.prompt_path AS v_prompt, v.video_path AS v_video, v.frames_path AS v_frames "
        "ORDER BY stand LIMIT 300" % " OR ".join("st.id = %s" % common.q(i) for i in stands), root)
    by_stand, anomalies = {}, []
    for r in rows:
        by_stand.setdefault(r["stand"], []).append(r)
    clips = []
    for sid in stands:
        rs = by_stand.get(sid)
        src = source.get(sid, {})
        if not rs:
            anomalies.append({"stand": sid, "why": "查不到上游链（IllusDesign / DesignSheet / Character）"})
            continue
        if len(rs) > 1:
            anomalies.append({"stand": sid, "why": "挂了 %d 个 StandingVideo，应为 1 个" % len(rs)})
        r = rs[0]
        cdir = common.costume_dir_of(r["image_path"]) if r["image_path"] else None
        c = {
            "stand": sid, "key": common.to_hexid(sid), "who": r["who"], "variant": r["variant"],
            "status": r["status"], "image": r["image_path"], "vibe": r["vibe"],
            "is_anchor": int(r["is_anchor"] or 0),
            "orientation": r["orientation"], "motion_tier": r["motion_tier"], "frames": r["frames"],
            "motion_path": ("%s/立绘/%s.motion.md" % (cdir, sid)) if cdir else None,
            "char": r["char"], "char_hexid": common.to_hexid(r["char"]), "gender": r["gender"],
            "prio": r["prio"],
            "ds": r["ds"], "ds_hexid": common.to_hexid(r["ds"]),
            "costume": r["costume"], "costume_hexid": common.to_hexid(r["costume"]) if r["costume"] else None,
            "illus": r["illus"], "illus_hexid": common.to_hexid(r["illus"]), "illus_image": r["illus_image"],
            "display_scale": r["display_scale"], "illus_status": r["illus_status"],
            "costume_dir": cdir, "anchor": None, "anchor_id": None, "anchor_status": None,
            "static": "99_game/assets/portraits/%s.png" % common.to_hexid(sid),
            "sections": src.get("sections", []), "uses": src.get("uses"),
            "video": r["video"], "video_hexid": common.to_hexid(r["video"]) if r["video"] else None,
            "v_status": r["v_status"],
            "v_prompt": r["v_prompt"], "v_video": r["v_video"], "v_frames": r["v_frames"],
            "out_dir": ("%s/立绘视频/%s" % (cdir, common.to_hexid(r["video"]))) if (r["video"] and cdir) else None,
        }
        for f in ("image", "static"):
            c[f + "_exists"] = bool(c[f]) and os.path.exists(common.abs_path(root, c[f]))
        clips.append(c)
    # 锚点节点（按着装一批查回，逐段并入）
    an_map = anchors_of([c["illus"] for c in clips], root)
    for c in clips:
        ans = an_map.get(c["illus"], [])
        if len(ans) > 1:
            anomalies.append({"stand": c["stand"], "why": "着装 %s 下有 %d 个 static=1 的锚点，应为 1 个" % (c["illus"], len(ans))})
        an = ans[0] if ans else None
        c["anchor_status"] = an.get("a_status") if an else None
        c["anchor_id"] = an.get("aid") if an else None
        info = {"anchor_id": c["anchor_id"], "anchor_image_path": (an or {}).get("a_image"),
                "costume_dir": c["costume_dir"]}
        _, c["anchor"] = standing_anchor.anchor_paths(info, root)
        c["anchor_exists"] = bool(c["anchor"]) and os.path.exists(common.abs_path(root, c["anchor"]))
    return clips, anomalies


def keyed_text(c):
    """清单条目的「成品帧」一列：视频节点没有就是 -；有则看图里有没有写 frames_path（批准并抠像之后才写）。"""
    if not c.get("video"):
        return "-"
    return "有" if c.get("v_frames") else "无"


def print_table(clips, anomalies, root):
    print("%-3s %-6s %-16s %-8s %-8s %-12s %-10s %-4s %s" % ("#", "角色", "立绘键", "变体", "立绘", "视频节点", "视频", "帧", "产物目录"))
    for i, c in enumerate(clips, 1):
        print("%-3d %-6s %-16s %-8s %-8s %-12s %-10s %-4s %s" % (
            i, c["who"], c["key"], c["variant"], common.STATUS_TEXT.get(c["status"], str(c["status"])),
            c["video"] or "（无）", common.STATUS_TEXT.get(c["v_status"], "-") if c["video"] else "-", keyed_text(c),
            c["out_dir"] or "-"))
    for a in anomalies:
        print("!! %s: %s" % (a["stand"], a["why"]))
    outfits = {}
    for c in clips:
        outfits.setdefault(c["illus_hexid"], []).append(c)
    print("\n着装 %d 套：" % len(outfits))
    for hx, cs in outfits.items():
        c0 = cs[0]
        if c0.get("anchor_status") is None:
            anchor_txt = "缺"
        elif c0.get("anchor_exists"):
            anchor_txt = ANCHOR_STATE_TEXT.get(c0["anchor_status"], str(c0["anchor_status"]))
        else:
            anchor_txt = "待出图"
        todo = sum(1 for c in cs if c["status"] == 11 and c["v_status"] != 11)
        wait_key = sum(1 for c in cs if c["v_status"] == 11 and not c.get("v_frames"))
        print("  %-18s %-16s %s  立绘 %d（已批准 %d，视频未到 11 的 %d%s）  锚点 %s  %s" % (
            c0["who"], hx, c0["costume_dir"], len(cs), sum(1 for c in cs if c["status"] == 11), todo,
            "，已批准待抠像 %d" % wait_key if wait_key else "", anchor_txt, c0["anchor"] or ""))
    no_static = [c["key"] for c in clips if not c["static_exists"]]
    if no_static:
        print("  游戏里缺静态立绘（装进游戏前要先发布所在章）: %s" % ", ".join(no_static))


def cmd_show(args, root):
    ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    stands, source = resolve_ids(ids, root)
    unknown = [i for i, s in source.items() if "unknown" in s]
    clips, anomalies = fetch_clips(stands, source, root)
    for u in unknown:
        anomalies.append({"stand": u, "why": "既不是 Section 也不是 StandingIllustration（%s）" % source[u]["unknown"]})
    clips, excluded = gate_clips(clips)
    plan = {"scope": ids, "clips": clips, "excluded": excluded, "anomalies": anomalies}
    print_table(clips, anomalies, root)
    print_gate_summary(excluded)
    if args.plan:
        common.save_json(args.plan, plan)
        print("\n清单已写入 %s（%d 段%s）" % (args.plan, len(clips),
                                           "，另有 %d 段被角色等级门排除，记录在清单的 excluded 键" % len(excluded) if excluded else ""))
    if args.json:
        print(json.dumps(plan, ensure_ascii=False))
    return 0


def cmd_create(args, root):
    plan = common.load_json(args.plan)
    if not plan:
        raise SystemExit("读不到清单 %s" % args.plan)
    # 角色等级门：不通过的段不建节点。清单可能是 show 之后角色的 priority 才变的，所以这里再筛一遍，
    # 摘要并进 plan 的 excluded 键（show 已经摘掉的那批也在里面），并落盘——后面几步都读这份清单
    allc = plan.get("clips") or []
    clips = [c for c in allc if video_allowed(c.get("prio"))]
    kept = {c["stand"] for c in clips}
    for c in allc:
        if c["stand"] not in kept:
            print("跳过 %s %s：%s" % (c["who"], c["variant"], gate_reason(c)))
    excluded = plan.get("excluded") or []
    have = {e.get("stand") for e in excluded}
    excluded += [{k: c.get(k) for k in EXCLUDED_FIELDS} for c in allc
                 if c["stand"] not in kept and c["stand"] not in have]
    plan["clips"], plan["excluded"] = clips, excluded
    if len(clips) != len(allc):
        print_gate_summary(gate_clips(allc)[1])
        common.save_json(args.plan, plan)
    need = [c for c in clips if c["status"] == 11 and not c["video"]]
    blocked = [c for c in clips if c["status"] != 11]
    for c in blocked:
        print("跳过 %s %s：立绘 %s（立绘批准后才推进视频）" % (c["who"], c["variant"], common.STATUS_TEXT.get(c["status"], c["status"])))
    if not need:
        print("没有要新建的视频节点。")
        return 0
    ids = common.new_ids(len(need), root)
    stmts = []
    for c, vid in zip(need, ids):
        # 第二条里 v 必须先用 MATCH 绑定，再 MERGE 边。写成 MERGE (st)-[r]->(v:StandingVideo {id}) 时 v 没有绑定，
        # MERGE 发现「st 到这个 id 的边」不存在就会另建一个同 id 的新节点来连——踩过：建出 23 个孤儿 + 23 个重复。
        stmts.append("MERGE (v:StandingVideo {id:%s}) ON CREATE SET v.status = 0;" % common.q(vid))
        stmts.append("MATCH (st:StandingIllustration {id:%s}), (v:StandingVideo {id:%s}) MERGE (st)-[r:produces]->(v) SET r.sync = true;"
                     % (common.q(c["stand"]), common.q(vid)))
    common.cypher_multi(stmts, root)
    print("已建 %d 个 StandingVideo（status=0）与 produces 边，读回核对：" % len(need))
    total = common.cypher("MATCH (v:StandingVideo) WHERE %s RETURN count(v) AS n LIMIT 1"
                          % " OR ".join("v.id = %s" % common.q(i) for i in ids), root)[0]["n"]
    stands = [c["stand"] for c in clips]
    fresh, anomalies = fetch_clips(stands, {}, root)
    clips, _ = gate_clips(fresh)                 # 重取后按同一道门再筛：期间角色的 priority 可能变了
    new_ids = set(ids)
    made = [c for c in clips if c["video"] in new_ids]    # 只认本次新建的；清单里原有的视频（被驳回的段等）不算
    bad = [c for c in made if c["v_status"] != 0]
    for c in made:
        print("  %-6s %-8s 立绘 %s → 视频 %s（%s）%s" % (c["who"], c["variant"], c["stand"], c["video"],
                                                     common.STATUS_TEXT.get(c["v_status"], c["v_status"]), c["out_dir"]))
    plan["clips"], plan["anomalies"] = clips, anomalies
    common.save_json(args.plan, plan)
    anoms = [a for a in anomalies if a["stand"] in {c["stand"] for c in need}]
    if len(made) != len(need) or bad or total != len(need) or anoms:
        raise SystemExit("读回不对：应有 %d 个节点（status=0、各连一条边），实际图里这些 id 共 %d 个、连上边的 %d 个%s%s"
                         % (len(need), total, len(made), "、状态异常 %d 个" % len(bad) if bad else "",
                            "、" + "；".join(a["why"] for a in anoms) if anoms else ""))
    print("清单已更新: %s" % args.plan)
    return 0


def _raw_count(od_abs, video, root=None):
    """节点目录里当前这一版原片的帧数：原片目录下唯一的那个子目录（common.current_run）。
    0 个或不止 1 个子目录、或里面没有帧，都返回 0。"""
    run = common.current_run(od_abs, common.to_hexid(video), root)
    return len(common.frame_files(common.raw_dir(od_abs, common.to_hexid(video), run, root))) if run else 0


def cmd_save(args, root):
    """生成完成后的保存结果（batch_run.py 调）：写 prompt_path / video_path + status = 10，并把 frames_path 置空。
    置空是因为这一版还没抠像——上一版的成品帧在落盘时已经删掉了，图里不能再指着它。
    先产物后写图：这一版的产物要齐（common.products_complete）——节点目录里有 prompt.md、video.mp4；
    工作区的节点目录（work/nodes/<视频 hexid>/）下有必留的端点三件套 endpoints/，原片目录 raw/ 下恰好一个带帧的子目录、
    里面有端点五件和**原片自检报告 raw_check.json**（自检没做完的版本不交上去）。
    节点当前是 11（已批准）时拒写：批准过的视频不覆盖，要重做先 graph.py redo。"""
    out_dir = args.out_dir.replace("\\", "/").rstrip("/")
    od_abs = common.abs_path(root, out_dir)
    node = common.to_hexid(args.video)
    paths = {"prompt_path": out_dir + "/prompt.md", "video_path": out_dir + "/video.mp4"}
    missing = [p for p in paths.values() if not os.path.exists(common.abs_path(root, p))]
    if missing:
        raise SystemExit("先产物后写图：这些产物还不在盘上，不写图: %s" % ", ".join(missing))
    run = common.current_run(od_abs, node, root)
    if not run or not common.products_complete(od_abs, node, run, with_check=True, root=root):
        raise SystemExit("先产物后写图，这一版的产物不齐，不写图: %s\n  节点目录里要有 prompt.md、video.mp4；工作区的节点目录（%s）下要有必留的端点三件套 "
                         "endpoints/，原片目录 raw/ 下恰好一个带帧的子目录，里面有 endpoints/ 五件和原片自检报告 raw_check.json"
                         % (out_dir, common.node_work_dir(od_abs, node, root)))
    n = len(common.frame_files(common.raw_dir(od_abs, node, run, root)))
    cur = _video_status([args.video], root)
    if not cur:
        raise SystemExit("查不到视频节点 %s" % args.video)
    if cur[0]["status"] == 11:
        raise SystemExit("视频 %s 已经是批准状态（11），不覆盖；要重做先 graph.py redo --ids %s" % (args.video, args.video))
    common.cypher_multi([
        "MATCH (st:StandingIllustration {id:%s}), (v:StandingVideo {id:%s}) "
        "MERGE (st)-[r:produces]->(v) SET r.sync = true;" % (common.q(args.stand), common.q(args.video)),
        "MATCH (v:StandingVideo {id:%s}) "
        "SET v.prompt_path = %s, v.video_path = %s, v.frames_path = null, v.status = 10;"
        % (common.q(args.video), common.q(paths["prompt_path"]), common.q(paths["video_path"])),
    ], root)
    back = _video_status([args.video], root)
    ok = bool(back) and back[0]["status"] == 10 and all(back[0][k] == v for k, v in paths.items()) \
        and back[0]["frames_path"] is None
    print(("OK " if ok else "FAIL") + " 视频 %s（立绘 %s）status=10，%d 张原片帧 → %s（frames_path 置空，等批准后抠像）"
          % (args.video, args.stand, n, out_dir))
    if not ok:
        raise SystemExit("写后读回不一致: %s" % back)
    return 0


def cmd_frames(args, root):
    """抠像完成后的保存结果（standing-video-finish 调）：只写 frames_path，status 不动。
    节点必须是 11（只有已批准的视频才有成品帧）；frames/ 里要有帧，第 1 帧得是带透明通道的 PNG（内容自证：这是抠像出来的帧，
    不是原片），原片还在时帧数要等于原片——先产物后写图。写后读回。"""
    out_dir = args.out_dir.replace("\\", "/").rstrip("/")
    od_abs = common.abs_path(root, out_dir)
    files = common.frame_files(os.path.join(od_abs, "frames"))
    n = len(files)
    if n == 0:
        raise SystemExit("成品帧目录里没有 f_*.png: %s/frames" % out_dir)
    if not common.first_frame_transparent(files[0]):
        raise SystemExit("成品帧的第 1 帧不是带透明通道的 PNG（背景不透明）——这不是抠像出来的帧，不写图: %s/frames" % out_dir)
    n_raw = _raw_count(od_abs, args.video, root)
    if n_raw and n_raw != n:
        raise SystemExit("成品帧 %d 张，原片 %d 张，对不上，不写图: %s" % (n, n_raw, out_dir))
    cur = _video_status([args.video], root)
    if not cur:
        raise SystemExit("查不到视频节点 %s" % args.video)
    if cur[0]["status"] != 11:
        raise SystemExit("视频 %s 是 status=%s，不是批准状态（11）；只有已批准的视频才写成品帧" % (args.video, cur[0]["status"]))
    frames_path = out_dir + "/frames"
    common.cypher_multi(["MATCH (v:StandingVideo {id:%s}) SET v.frames_path = %s;" % (common.q(args.video), common.q(frames_path))], root)
    back = _video_status([args.video], root)
    ok = bool(back) and back[0]["frames_path"] == frames_path and back[0]["status"] == 11
    print(("OK " if ok else "FAIL") + " 视频 %s frames_path → %s（%d 帧，status 仍是 11）" % (args.video, frames_path, n))
    if not ok:
        raise SystemExit("写后读回不一致: %s" % back)
    return 0


def cmd_list(args, root):
    """全部 StandingVideo 对应的立绘 id（给 standing-video-finish 不带 ids 时圈全量范围）。--json 打成 JSON 数组。"""
    rows = common.cypher("MATCH (st:StandingIllustration)-[:produces]->(v:StandingVideo) "
                         "RETURN st.id AS stand ORDER BY stand LIMIT 2000", root)
    if args.json:
        print(json.dumps([r["stand"] for r in rows]))
    else:
        print("%d 个立绘视频节点" % len(rows))
    return 0


def _video_status(ids, root):
    return common.cypher("MATCH (v:StandingVideo) WHERE %s RETURN v.id AS id, v.status AS status, v.prompt_path AS prompt_path, "
                         "v.video_path AS video_path, v.frames_path AS frames_path ORDER BY id LIMIT 200"
                         % " OR ".join("v.id = %s" % common.q(i) for i in ids), root)


def cmd_approve(args, root):
    """备用入口：常规审批在 dashboard（看绿底视频，10→11 / 驳回 →-1，有审计流水）。后台起不来、用户看过 video.mp4 并明确点名时才用它。"""
    ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    rows = _video_status(ids, root)
    if len(rows) != len(ids):
        raise SystemExit("有 id 查不到: %s" % sorted(set(ids) - {r["id"] for r in rows}))
    todo = [r["id"] for r in rows if r["status"] == 10]
    for r in rows:
        if r["status"] != 10:
            print("跳过 %s：status=%s（只有待审 10 能批准）" % (r["id"], r["status"]))
    if todo:
        common.cypher_multi(["MATCH (v:StandingVideo {id:%s}) SET v.status = 11;" % common.q(i) for i in todo], root)
        back = {r["id"]: r["status"] for r in _video_status(todo, root)}
        bad = [i for i in todo if back.get(i) != 11]
        for i in todo:
            print("  %s → %s" % (i, common.STATUS_TEXT.get(back.get(i), back.get(i))))
        if bad:
            raise SystemExit("读回不是 11: %s" % bad)
    print("已批准 %d 个" % len(todo))
    return 0


def cmd_redo(args, root):
    ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    rows = _video_status(ids, root)
    if len(rows) != len(ids):
        raise SystemExit("有 id 查不到: %s" % sorted(set(ids) - {r["id"] for r in rows}))
    # 角色等级门：不出视频的角色，它的视频不置回 -1。置回了也不会再重出，只会让 standing-video-finish 把它从游戏里下架
    stands, _ = resolve_ids(ids, root)
    clips, _ = fetch_clips(stands, {}, root)
    by_video = {c["video"]: c for c in clips}
    todo, gated = [], []
    for r in rows:
        c = by_video.get(r["id"])
        if r["status"] not in (10, 11):
            print("跳过 %s：status=%s" % (r["id"], r["status"]))
        elif c is None or not video_allowed(c.get("prio")):
            gated.append(r["id"])
        else:
            todo.append(r["id"])
    for i in gated:
        c = by_video.get(i)
        print("拒绝 %s：%s" % (i, gate_reason(c) if c else "查不到它所属的角色"))
    if gated:
        print("  已有的视频不受影响，status 没动；要让某段下架，去 dashboard 驳回（10 → -1）。")
    if todo:
        common.cypher_multi(["MATCH (v:StandingVideo {id:%s}) SET v.status = -1;" % common.q(i) for i in todo], root)
    print("已置回 -1 的 %d 个: %s" % (len(todo), ", ".join(todo)))
    if todo:
        print("置回 -1 只改图。这些段如果已经装进游戏，要再跑一次 standing-video-finish（finish.py run）才会从游戏里下架；"
              "重出走 char-stand-video。")
    return 0


def cmd_verify(args, root):
    e = common.cypher("MATCH (st:StandingIllustration)-[r:produces]->(v:StandingVideo) "
                      "RETURN count(*) AS edges, collect(DISTINCT r.sync) AS syncs LIMIT 1", root)[0]
    print("produces 边 %d 条，sync 取值 %s" % (e["edges"], e["syncs"]))
    multi = common.cypher("MATCH (st:StandingIllustration)-[:produces]->(v:StandingVideo) "
                          "WITH st, count(v) AS n WHERE n > 1 RETURN st.id AS stand, n AS n ORDER BY stand LIMIT 20", root)
    print("一立绘多视频的异常: %d%s" % (len(multi), ("  " + ", ".join("%s×%d" % (m["stand"], m["n"]) for m in multi)) if multi else ""))
    orphan = common.cypher("MATCH (v:StandingVideo) WHERE NOT ((:StandingIllustration)-[:produces]->(v)) "
                           "RETURN v.id AS id, v.status AS status ORDER BY id LIMIT 20", root)
    n_orphan = common.cypher("MATCH (v:StandingVideo) WHERE NOT ((:StandingIllustration)-[:produces]->(v)) "
                             "RETURN count(v) AS n LIMIT 1", root)[0]["n"]
    print("没被任何立绘指向的 StandingVideo（建重复了）: %d%s" % (n_orphan, ("  " + ", ".join(o["id"] for o in orphan)) if orphan else ""))
    nost = common.cypher("MATCH (st:StandingIllustration)-[:produces]->(v:StandingVideo) WHERE v.status IS NULL "
                         "RETURN count(v) AS n LIMIT 1", root)[0]["n"]
    if nost:
        print("连着边却没有 status 的 StandingVideo: %d 个" % nost)
    for r in common.cypher("MATCH (v:StandingVideo) RETURN v.status AS status, count(*) AS n ORDER BY status LIMIT 10", root):
        print("  StandingVideo status=%s: %d 个" % (r["status"], r["n"]))
    rows = common.cypher("MATCH (st:StandingIllustration)-[:produces]->(v:StandingVideo) "
                         "RETURN st.status AS sst, v.id AS id, v.status AS vst, v.prompt_path AS prompt_path, "
                         "v.video_path AS video_path, v.frames_path AS frames_path LIMIT 500", root)
    bad_st = [r["id"] for r in rows if r["sst"] != 11]
    wait_key = [r["id"] for r in rows if r["vst"] == 11 and r["frames_path"] is None]
    miss = []
    for r in rows:
        for k in ("prompt_path", "video_path", "frames_path"):
            if r[k] and not os.path.exists(common.abs_path(root, r[k])):
                miss.append("%s.%s" % (r["id"], k))
    print("立绘未批准却挂了视频的: %d；节点路径字段指向的文件不存在的: %d" % (len(bad_st), len(miss)))
    print("已批准（11）但 frames_path 还是空的（待抠像，跑 standing-video-finish）: %d 个" % len(wait_key))
    for x in (bad_st + miss)[:20]:
        print("  ", x)
    return 0 if (e["syncs"] == [True] and not multi and not orphan and not nost and not bad_st and not miss) else 1


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="立绘视频的图读写（两个 skill 共用）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("show")
    p.add_argument("--ids", required=True, help="立绘 id / 节 id / 视频 id，逗号分隔")
    p.add_argument("--plan", default=None, help="把清单写到这个 JSON")
    p.add_argument("--json", action="store_true", help="清单再以 JSON 打到标准输出")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_show)
    for name, fn, h in (("create", cmd_create, "给已批准且没有视频节点的立绘建节点"),):
        p = sub.add_parser(name, help=h)
        p.add_argument("--plan", required=True)
        p.add_argument("--root", default=None)
        p.set_defaults(fn=fn)
    p = sub.add_parser("save", help="生成后的保存结果：写 prompt_path / video_path + status=10，frames_path 置空")
    p.add_argument("--stand", required=True)
    p.add_argument("--video", required=True)
    p.add_argument("--out-dir", required=True, help="产物目录（项目根相对）")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_save)
    p = sub.add_parser("frames", help="抠像后的保存结果：只写 frames_path（节点须为 11）")
    p.add_argument("--video", required=True)
    p.add_argument("--out-dir", required=True, help="产物目录（项目根相对）")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_frames)
    p = sub.add_parser("list", help="全部立绘视频节点对应的立绘 id")
    p.add_argument("--json", action="store_true", help="打成 JSON 数组")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_list)
    for name, fn, h in (("approve", cmd_approve, "备用：待审 10 → 批准 11（常规审批在 dashboard）"),
                        ("redo", cmd_redo, "置回 -1 重做（只对 P0 / P1 角色的视频执行）")):
        p = sub.add_parser(name, help=h)
        p.add_argument("--ids", required=True, help="StandingVideo 的 id，逗号分隔")
        p.add_argument("--root", default=None)
        p.set_defaults(fn=fn)
    p = sub.add_parser("verify", help="核对边、sync、一立绘一视频、status 分布、产物是否都在")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_verify)
    args = ap.parse_args()
    root = common.project_root(args.root)
    return args.fn(args, root)


if __name__ == "__main__":
    sys.exit(main())

"""ink_script — 台词.ink 定稿行 vs 图上 LineAudio 行：对齐、定序、写图语句生成。

section-voice-publisher「拆分进图」的核心，dashboard 定稿编辑器的保存同用这一份——对齐语义
（签名 = op+who+text；update 沿用 id/order 置 0 重配；create 取中点 order；delete DETACH DELETE）
只有这一个出处。skill 目录下的 script_splitter.py 是壳 + 连图/文件系统那几步。

纯函数部分（不连图、不删文件、不认项目根）：
  align             定稿行 vs 图行（图行须按 order 升序）→ {keep, update, create, delete}
  assign_orders     最终序列分配 order；create 行的 id 由 new_id 生成器给
  build_actions     序列 → (Cypher 语句列表, 报告)。删行要清理的音频产物只列进 report["purge_files"]，
                    删不删、何时删由调用方定；-1 恢复的「母带在不在」由 wav_exists 判定
  order_statements  重排时对已有行补 SET order
  external_options_cypher  本节所属事件的选择去向查询（external 放行用），主线与 dashboard 同一条 Cypher
  cypher_str / text_sha1 / line_sig / set_props 上面几步用的零件

路径部分（给 asset_root，不读全局配置；exists/glob 是文件系统查询，不写不删）：
  line_audio_files / derived_master_path / legacy_voice_master_path / wav_exists
  ——LineAudio 的音频产物落盘规则：母带 15_声音/<*>/<block_hexid>/<key>.wav（或图行 master_path），
  运行时副本 99_game/assets/{voices,sfx}/<key>.wav，及两者的 .import 伴生。
"""
from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path

ORDER_STEP = 1000          # 初始间距


def text_sha1(text: str) -> str:
    """台词文本指纹（stale 判定唯一依据，不做 normalize）。与 voice_bundler._text_sha1 同实现。"""
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


def cypher_str(v) -> str:
    """Cypher 字符串字面量（单引号，转义 \\ 与 '）。None → null。"""
    if v is None:
        return "null"
    s = str(v).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{s}'"


def line_sig(r: dict) -> tuple:
    """对齐签名：ending 用 kind+落点；bed 起止用 bed id（防两个 bed_end 同签名产生配对
    歧义）；narrate 含内嵌氛围语义（v3 已废止内嵌，⟨⟩ 恒空——保留拼接防旧图残留行
    对齐断裂，残留行自然走 update 洗掉）。存量 op=scene（已去图化）必落 delete；
    存量 op=ambient 归一 transition（改名兼容，防历史图行对齐断裂误置 0 重配）。"""
    op = r.get("op")
    if op == "ambient":
        op = "transition"
    if op in ("choice", "gate"):
        # 图行 options 是 JSON 字符串、script 行是 list——归一为同构再序列化，防对齐断裂
        opts = r.get("options")
        if isinstance(opts, str):
            try:
                opts = json.loads(opts)
            except (TypeError, json.JSONDecodeError):
                opts = []
        return (op, "", json.dumps(opts or [], ensure_ascii=False))
    if op == "ending":
        return ("ending", "", (r.get("kind") or "") + "——" + (r.get("text") or ""))
    if op == "cutscene":
        # 过场记号行：签名 = 展示方式 + 拍 id（text 同为拍 id；图行老数据缺 sub_id 时退回 text）
        return ("cutscene", r.get("kind") or "", r.get("sub_id") or r.get("text") or "")
    if op in ("bed_start", "bed_end"):
        return (op, r.get("bed") or "", r.get("text") or "")
    if op == "narrate":
        return ("narrate", "", (r.get("text") or "") + "⟨" + (r.get("ambient_text") or "") + "⟩")
    return (op, r.get("who") or "", r.get("text") or "")


def safe_id(seq: list, new_id) -> str:
    """大小写折叠安全的行 id：新 id 的 lower 不得与本节已有行（keep/update 的
    图行 id ∪ 本批先建 create id）折叠相同，冲突则重取下一枚。

    同毫秒批连续发号时，行距恰为 26（Base62 字母表大小写同字母索引差）的两行
    id 仅末字符大小写不同——图上合法共存，但 voice key 以 id 作 wav 文件名段，
    Windows NTFS 大小写不敏感会静默合并成同一物理文件（后写覆盖先写）。源头避让，下游零改动。"""
    taken = {it["id"].lower() for it in seq if it.get("id")}
    while True:
        nid = new_id()   # 2026-12-01 起 id 是 hexid，全小写，折叠避让在结构上不再触发（保留兜底）
        if nid.lower() not in taken:
            return nid


# ── 对齐 ─────────────────────────────────────────────────────

def align(script_rows: list, graph_rows: list) -> dict:
    """定稿行 vs 图行（须按 order 升序）→ {keep, update, create, delete} 计划。

    hide 是舞台调度指令，**不产行入图**（合成期由 merge_sections_to_chapter 从 ink
    注入）：脚本侧滤除；图侧存量 hide 行签名必不匹配 → 落 delete 自动清场。

    keep   equal：签名全同（text 必相同）。-1 恢复 / 演出字段 diff 在 build_actions 处理
    update replace 块按位置配对：沿用图行 id/order，字段全量更新，status=0（stale 重配）
    create md 独有：新节点（雪花 id）+ order 中点
    delete 图独有：DETACH DELETE，真拆时连同清理它的音频产物（母带/运行时副本/.import）；
           dry-run 只把它们列进报告的 would_purge，不删
    """
    script_rows = [r for r in script_rows if r.get("op") != "hide"]
    sm = difflib.SequenceMatcher(None, [line_sig(r) for r in graph_rows], [line_sig(r) for r in script_rows])
    plan = {"keep": [], "update": [], "create": [], "delete": []}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                plan["keep"].append({"graph": graph_rows[i1 + k], "md": script_rows[j1 + k]})
        elif tag == "delete":
            plan["delete"].extend({"graph": g} for g in graph_rows[i1:i2])
        elif tag == "insert":
            plan["create"].extend({"md": m} for m in script_rows[j1:j2])
        else:  # replace：按位置配对，多出部分按删/建
            n = min(i2 - i1, j2 - j1)
            for k in range(n):
                plan["update"].append({"graph": graph_rows[i1 + k], "md": script_rows[j1 + k]})
            plan["delete"].extend({"graph": g} for g in graph_rows[i1 + n:i2])
            plan["create"].extend({"md": m} for m in script_rows[j1 + n:j2])
    return plan


def assign_orders(script_rows: list, plan: dict, new_id) -> tuple:
    """给最终序列（定稿顺序）分配 order。返回 (seq, reordered)。

    seq = [{md, action, graph?, id, order}]。create 行取上下邻居中点（同缝隙多行均分
    gap/(n+1)）；头/尾插入外推 ±1000；分配后非严格递增（或旧行缺 order）→ 全节重排
    (i+1)*1000（reordered=True，order 不进 voice key，重排安全）。new_id：新行 id 生成器。
    """
    script_rows = [r for r in script_rows if r.get("op") != "hide"]  # 与 align 同口径：hide 不入 seq（plan 外会误走 create）
    by_md = {}
    for action in ("keep", "update"):
        for it in plan[action]:
            by_md[id(it["md"])] = (action, it)
    seq = []
    for m in script_rows:
        hit = by_md.get(id(m))
        if hit:
            action, it = hit
            seq.append({"md": m, "action": action,
                        "graph": it["graph"], "id": it["graph"]["id"],
                        "order": it["graph"].get("ord")})
        else:
            seq.append({"md": m, "action": "create", "graph": None,
                        "id": safe_id(seq, new_id), "order": None})
    if any(item["action"] != "create" and item["order"] is None for item in seq):
        for i, item in enumerate(seq, 1):  # 旧图行缺 order：直接全节重排
            item["order"] = i * ORDER_STEP
        return seq, True
    fill_creates(seq)
    if not strictly_increasing(seq):
        for i, item in enumerate(seq, 1):
            item["order"] = i * ORDER_STEP
        return seq, True
    return seq, False


def fill_creates(seq: list) -> None:
    """为连续 create 段分配中点 order（同缝隙多行均分；头尾外推）。原地修改。"""
    i = 0
    while i < len(seq):
        if seq[i]["action"] != "create":
            i += 1
            continue
        j = i
        while j < len(seq) and seq[j]["action"] == "create":
            j += 1
        n = j - i
        prev_o = seq[i - 1]["order"] if i > 0 else None
        next_o = seq[j]["order"] if j < len(seq) else None
        if prev_o is None and next_o is None:      # 全新节：顺序铺开
            for k in range(n):
                seq[i + k]["order"] = (k + 1) * ORDER_STEP
        elif prev_o is None:                        # 头部插入：向左外推
            for k in range(n):
                seq[i + k]["order"] = next_o - ORDER_STEP * (n - k)
        elif next_o is None:                        # 尾部插入：向右外推
            for k in range(n):
                seq[i + k]["order"] = prev_o + ORDER_STEP * (k + 1)
        else:                                       # 缝隙均分 (prev, next)
            gap = next_o - prev_o
            step = gap // (n + 1)
            for k in range(n):
                seq[i + k]["order"] = prev_o + step * (k + 1) if step > 0 else prev_o
        i = j


def strictly_increasing(seq: list) -> bool:
    return all(a["order"] < b["order"] for a, b in zip(seq, seq[1:]))


# ── 动作生成（恢复 / 演出 diff / 字段更新 / 建删） ──────────────

def set_props(m: dict) -> str:
    """行字段全量 SET 子句（update/create 用）。status：音频行（say 配音 / transition
    点状音效 / bed_start 音床起）=0 待产；其余非音频行（纯 narrate/label/ending/
    bed_end/choice）=11。pos 恒 null——舞台调度（say 立绘位）不落图，合成期由
    merge_sections_to_chapter 从 ink 座位算法现算（null 顺带自愈存量脏值）；
    name/ambient_text 已废属性由 update 语句的 REMOVE 子句清除（不进 SET）；
    options 仅 choice / gate 行有值，其余恒 null（全量 SET 自愈脏值）。
    过场记号行（op=cutscene）：kind=展示方式（video / comic / narration）、sub_id=拍 id（过场拍的 SubEvent id，
    只在这一种行上有值，其余恒 null）、text 同为拍 id；非音频行，拆分即 11。
    gate 行 options=[{cond, to}]（条件分流行聚合，不给玩家看）；divert 行 text=去向 stitch 名；都是非音频行，
    拆分即 11。"""
    return ", ".join([
        f"l.op={cypher_str(m['op'])}",
        f"l.who={cypher_str(m.get('who'))}",
        "l.pos=null",
        f"l.text={cypher_str(m.get('text'))}",
        f"l.kind={cypher_str(m.get('kind'))}",
        f"l.bed={cypher_str(m.get('bed'))}",
        f"l.sub_id={cypher_str(m.get('sub_id'))}",
        f"l.scene_block_id={cypher_str(m.get('scene_block_id'))}",
        f"l.options={cypher_str(json.dumps(m['options'], ensure_ascii=False)) if m.get('options') is not None else 'null'}",
        f"l.text_sha1={cypher_str(text_sha1(m.get('text') or ''))}",
        f"l.status={0 if m['op'] in ('say', 'transition', 'bed_start') else 11}",
    ])


def build_actions(seq: list, plan: dict, section_id: str, *, audio_files=None, wav_exists=None) -> tuple:
    """最终序列 → (cypher 语句列表, 报告 dict)。含 keep 的 -1 恢复与块归属补写。
    舞台调度（say.pos / hide 行）不落图——投影期由 merge_sections_to_chapter 从 ink 现算。
    本函数不写图、不删文件：删行时要清理的音频产物列进报告的 purge_files（audio_files(graph_row) → 路径列表；
    不给就不列），删不删、何时删由调用方定。-1 恢复的「母带 wav 在不在」由 wav_exists(master_path, key, block) 判定，
    不给一律当不在（恢复到 0）。"""
    stmts = []
    report = {"counts": {"kept": 0, "created": 0, "updated": 0, "deleted": 0, "restored": 0},
              "created": [], "updated": [], "deleted": [], "restored": [], "warnings": []}
    wav_exists = wav_exists or (lambda master_path, key, scene_block_id: False)

    for it in plan["delete"]:  # 图有 md 无：删行；音频产物（母带/运行时副本/.import）列给调用方清理
        g = it["graph"]
        if audio_files:
            doomed = [str(p) for p in audio_files(g)]
            if doomed:
                report.setdefault("purge_files", []).extend(doomed)
        stmts.append(f"MATCH (l:LineAudio {{id:{cypher_str(g['id'])}}}) DETACH DELETE l;")
        report["deleted"].append({"id": g["id"], "op": g.get("op"),
                                  "text": (g.get("text") or "")[:30]})

    for item in seq:
        m, action, oid, order = item["md"], item["action"], item["id"], item["order"]
        if action == "create":
            stmts.append(
                f"MERGE (l:LineAudio {{id:{cypher_str(oid)}}}) "
                f"ON CREATE SET {set_props(m)} "
                f"WITH l MATCH (sec:Section {{id:{cypher_str(section_id)}}}) "
                f"MERGE (sec)-[r:produces]->(l) SET r.order={order}, r.sync=true;"
            )
            report["created"].append({"id": oid, "op": m["op"], "order": order,
                                      "text": (m.get("text") or m.get("scene_block_id") or "")[:30]})
        elif action == "update":  # 台词变了（stale）：沿用 id/order，全量更新，置 0 重配
            stmts.append(f"MATCH (l:LineAudio {{id:{cypher_str(oid)}}}) SET {set_props(m)} "
                         f"REMOVE l.name, l.ambient_text;")
            report["updated"].append({"id": oid, "op": m["op"],
                                      "text": (m.get("text") or "")[:30]})
        else:  # keep：未变行。仅 -1 恢复与块归属补写，status 0/10/11 原样保留
            g = item["graph"]
            if g.get("op") == "ambient" and m["op"] == "transition":
                # 存量 op=ambient 改名归一（幂等自愈；line_sig 已归一防对齐断裂，此处落图）
                stmts.append(f"MATCH (l:LineAudio {{id:{cypher_str(oid)}}}) SET l.op='transition';")
                g = {**g, "op": "transition"}
            if g.get("scene_block_id") != m.get("scene_block_id"):
                # scene 行去图化的存量迁移：行上补写块归属（不动 status，幂等）
                stmts.append(f"MATCH (l:LineAudio {{id:{cypher_str(oid)}}}) "
                             f"SET l.scene_block_id={cypher_str(m.get('scene_block_id'))};")
            if g.get("status") == -1:
                # 非音频行恢复 11；音频行按「键在 +（say 另需 text_sha1 匹配）+ 母带 wav 在」恢复 10
                # （transition/bed_start 音频行：ambient_track 在且母带在 → 10 否则 0——
                # 修复历史死条件：md 侧 op 永不为 'ambient'，旧写法实际落 else 置 11 违反
                # ambient-sfx-designer「track 在+wav 在→10 否则 0」的宣称）
                track = g.get("ambient_track")
                if m["op"] == "say":
                    ok = g.get("voice_key") and g.get("text_sha1") == text_sha1(m.get("text") or "") \
                        and wav_exists(g.get("master_path"), g.get("voice_key"), g.get("scene_block_id"))
                    new_status = 10 if ok else 0
                elif m["op"] in ("transition", "bed_start"):
                    new_status = 10 if (track and wav_exists(g.get("master_path"), track,
                                                             g.get("scene_block_id"))) else 0
                else:
                    new_status = 11
                stmts.append(f"MATCH (l:LineAudio {{id:{cypher_str(oid)}}}) SET l.status={new_status};")
                report["restored"].append({"id": oid, "to": new_status})
            if g.get("pos") is not None:  # 舞台调度出图：存量 pos 一次性清 null（自愈，幂等）
                stmts.append(f"MATCH (l:LineAudio {{id:{cypher_str(oid)}}}) SET l.pos=null;")
                report.setdefault("pos_cleared", []).append({"id": oid, "from": g.get("pos")})
            report["counts"]["kept"] += 1

    report["counts"].update(created=len(report["created"]), updated=len(report["updated"]),
                            deleted=len(report["deleted"]), restored=len(report["restored"]))
    return stmts, report


def order_statements(seq: list, section_id: str, reordered: bool) -> list:
    """order 写入：create 行已在建边语句带 order；重排时对已有行补 SET order。"""
    if not reordered:
        return []
    return [
        f"MATCH (sec:Section {{id:{cypher_str(section_id)}}})-[r:produces]->(l:LineAudio {{id:{cypher_str(item['id'])}}}) "
        f"SET r.order={item['order']};"
        for item in seq if item["action"] != "create"
    ]


# ── 同章别的节的选择去向（拆分对齐的 external 放行查询） ──────────

EXTERNAL_OPTIONS_CYPHER = (
    "MATCH (sec:Section {{id:{sec}}})-[:includes]->(p:Event)-[:presents]->(c:Choice)-[o:option]->(t:Event) "
    "RETURN c.id AS choice_id, o.label AS label LIMIT 2000")


def external_options_cypher(sec_literal: str) -> str:
    """查本节所属事件的选择项的 Cypher。sec_literal：Section id 的 Cypher 字符串字面量
    （主线 cypher_str(id)；dashboard 用参数占位 '$sec'）。结果经 ink_parser.external_stitches 变成去向 stitch 名集合。"""
    return EXTERNAL_OPTIONS_CYPHER.format(sec=sec_literal)


# ── 音频产物落盘规则（给 asset_root；只查路径，不写不删） ────────

def split_voice_key(key: str):
    """【legacy】旧四段键 <char>-<stem>-<block>-<行id> → 四元组（迁移前存量键反解）。

    新键（hexid，不含 '-'）返回 None。仅服务 2026-10-31 迁移期的旧 wav 定位，
    过渡期后删除。"""
    if not key or "-" not in key:
        return None
    parts = (key or "").rsplit("-", 3)
    if len(parts) != 4 or not all(p.strip() for p in parts):
        return None
    return tuple(parts)


def legacy_voice_master_path(root, key: str) -> Path:
    """【legacy】旧四段键 → 迁移前旧母带位置 15_声音/<stem>/<block>/<key>.wav。
    新键的母带定位读图行属性 master_path（或 derived_master_path 规则派生）。"""
    t = split_voice_key(key)
    if t is None:
        raise ValueError(f"无法解析旧资源键：{key!r}")
    _, stem, block, _ = t
    return Path(root) / "15_声音" / stem / block / f"{key}.wav"


def derived_master_path(asset_root, key: str, scene_block_id: str):
    """按母带落盘规则派生路径（15_声音/<*>/<block_hexid>/<key>.wav，章段通配）。
    key = hexid(行id)；返回首个命中 Path，未命中 None。"""
    if not key or not scene_block_id:
        return None
    return next((Path(asset_root) / "15_声音").glob(f"*/{scene_block_id}/{key}.wav"), None)


def wav_exists(asset_root, master_path, key: str = "", scene_block_id: str = "") -> bool:
    """母带是否已生成（-1 恢复判定）。优先读图行属性 master_path（唯一权威）；
    缺失时按落盘规则派生（voice/ambient 行同规则）；最后 legacy 旧键解析兜底
    （迁移前存量）。"""
    asset_root = Path(asset_root)
    if master_path:
        return (asset_root / master_path).exists()
    if not key:
        return False
    if derived_master_path(asset_root, key, scene_block_id) is not None:
        return True
    try:
        return legacy_voice_master_path(asset_root, key).exists()
    except ValueError:
        return False


def line_audio_files(asset_root, g: dict) -> list:
    """删这一行时要一并清理的音频产物，只查不删：母带 + 运行时副本 + Godot .import 伴生，只列此刻存在的。
    say 行按 voice_key（voices 目录），环境音行按 ambient_track（sfx 目录）。
    asset_root：产物根；game_root：旧键母带兜底所在的根（legacy，缺省同 asset_root）。"""
    asset_root = Path(asset_root)
    # voice/sfx 运行时目录按图字段来源分发（旧 amb-/bed- 前缀判定已废）
    entries = [(g.get("voice_key"), "voices"), (g.get("ambient_track"), "sfx")]
    out = []
    for key, rt_kind in entries:
        if not key:
            continue
        master = (asset_root / g["master_path"]) if g.get("master_path") else None
        if master is None:
            master = derived_master_path(asset_root, key, g.get("scene_block_id"))
        if master is None:
            try:
                master = legacy_voice_master_path(asset_root, key)  # legacy 旧键兜底
            except ValueError:
                continue
        runtime_root = asset_root / "99_game" / "assets" / rt_kind
        for p in (master, runtime_root / f"{key}.wav", Path(str(master) + ".import"),
                  Path(str(runtime_root / f"{key}.wav") + ".import")):
            if p.exists():
                out.append(p)
    return out

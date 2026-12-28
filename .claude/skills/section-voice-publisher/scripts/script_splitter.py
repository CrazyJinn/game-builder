"""台词.ink 拆分对齐进图（Section → 逐句 LineAudio，produces{order} 大间距排序）。

section-voice-publisher 第一步「拆分进图」的唯一实现。把已确认定稿（Section.status=11 的
台词.ink，人读 ink 方言——规范见同目录上一层的 references/ink方言规范.md）幂等
拆分为图节点：

  parse_ink 解析 台词.ink（方言 v4，标准合法 ink：ASCII knot/stitch 标识符、knot 行尾
            注释载 Scene 名/时段、结局两行式=落点内容行+行尾 ending tag+裸 -> END；
            存量 v1 === 行双格式兼容；音频三型 sfx:（点状→transition）/ bed+ bed-（音床
            起止→bed_start/bed_end，文件级配对校验）/ 旧环境音两型废止报错；llm: 占位
            不产行（split 门禁拒绝含占位定稿））→ 行序列（say/narrate/transition/
            bed_start/bed_end/label/ending/divert（行首 -> <stitch>→to）/
            choice（连续 * / + 选择行聚合一条，去向四种：= stitch 名→to / === 场景块 id→scene /
            END+ending 注释→leads_to_ending+kind / END // next→next；尾注可带 choice:<id>[<n>]→cond；
            去向的 stitch 名可以在同章别的节里——section_external 从图上算好放行，章合并时核）/
            gate（连续的条件分流行 * {<cond>} -> <stitch> 聚合一条，options=[{cond,to|scene}]，
            不给玩家看、运行时按条件分流）；
            cutscene（过场记号行 cutscene: 类型 // 拍 id——过场拍在 ink 里的留位，不写内容：
            kind=展示方式、sub_id=拍 id）；
            解析失败抛 ValueError 带行号；实现在同目录的 ink_parser.py——纯标准库、不认项目根，
            工作区 Harness 的 ink-washer 逐字节拷贝它做洗稿门禁，本文件 re-export 这些名字）
  align     定稿行 vs 图已有行 difflib 对齐（签名 = op+who+text）→ 保留/更新/新建/删除
  split     经 cypher_exec.py（--stdin --multi 单事务）写图 + 产出报告 JSON

数据模型（00_init/Schema/剧情/ 各节点文件）：
  行身份 = 节点雪花 id（voice key 末段，插入/删除行不影响其他行）
  顺序   = produces 边 order：初始 (i+1)*1000；两句之间插入取 (上+下)//2 中点；
           同缝隙多行均分；中点耗尽（分配后非严格递增）→ 全节重排（order 不进
           voice key，重排安全）
  恢复   = sync 级联置 -1 的行：text_sha1 匹配且 wav 在 → 10（音频复用，保守进审）；
           非 say 行 → 11（无音频语义，拆分即完成）；否则 0
  微调   = 人工改 ink 重批后重拆：未变行原样保留（含已批 11），只有改动句置 0
           ——单句修改不丢
  舞台   = 舞台调度（say 立绘位 pos / hide 下台行）**不落图**：hide
           不产行（存量 hide 图行随重拆自动删除、say 行存量 pos 清 null）；投影期由
           merge_sections_to_chapter 从 ink 座位算法（块规则 + stage/pos 声明）现算注入

CLI:
  python script_splitter.py split --section <sec_id> [--report out.json] [--dry-run]
        --dry-run 只出计划：图一行不写，文件一个不删（删行时本该清理的音频列在报告的 would_purge 里）。
        生成语句的 build_actions 缺省会真删这些文件——只出计划的调用方要传 purge=False（dashboard
        定稿编辑器的预览因此不调它）。
退码：0 成功（或 dry-run）/ 1 前置校验或解析失败 / 2 参数错。
"""
import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

def _find_repo_root(start: Path) -> Path:
    """向上搜索项目根（含 .claude/scripts/cypher_exec.py 的目录），不依赖固定层级。"""
    for p in (start, *start.parents):
        if (p / ".claude" / "scripts" / "cypher_exec.py").exists():
            return p
    raise RuntimeError("未找到项目根（向上搜索 .claude/scripts/cypher_exec.py 失败）")


ROOT = _find_repo_root(Path(__file__).resolve())     # 项目根
CYPHER_EXEC = ROOT / ".claude" / "scripts" / "cypher_exec.py"
sys.path.insert(0, str(ROOT / ".claude" / "scripts"))
sys.path.insert(0, str(ROOT))
from gamebuilder import paths as _gb  # noqa: E402
ASSET = _gb.asset_root()                     # Asset 根：15_声音 / 99_game 的产物从这里起
sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录：voice_bundler
from snowflake_base62 import SnowflakeGenerator, to_hexid  # noqa: E402
from voice_bundler import voice_master_path  # noqa: E402
# 解析与舞台校验的实现在同目录的 ink_parser.py（纯标准库、不认项目根——工作区 Harness 的洗稿器逐字节拷贝它做门禁）。
# 这里 re-export：下游（portrait_binder / 章合并工具 / dashboard 定稿编辑器）照旧从 script_splitter 取这些名字
from ink_parser import (  # noqa: E402,F401
    DUAL_TRACK_PAIRS,
    SAY_DEFAULT_POS,
    _block_pos_map,
    _stage_lint,
    branch_stitch,
    cond_stitch,
    ensure_no_placeholders,
    external_stitches,
    parse_ink,
    parse_ink_text,
    rejoin_stitch,
)

ORDER_STEP = 1000          # 初始间距


# 本节成员事件呈现的每个选择的全套选项（去向在不在本节都要给全——选项序号按 label 字典序排，少给就错位）。
# {sec} 处放 Section id 的 Cypher 字符串字面量：主线经 cypher_exec 传内联字面量，dashboard 传 '$sec' 走参数化
EXTERNAL_OPTIONS_CYPHER = (
    "MATCH (sec:Section {{id:{sec}}})-[:includes]->(p:Event)-[:presents]->(c:Choice)-[o:option]->(t:Event) "
    "RETURN c.id AS choice_id, o.label AS label LIMIT 2000")


def external_options_cypher(sec_literal: str) -> str:
    """查上面那批选项的 Cypher。sec_literal：Section id 的 Cypher 字符串字面量（主线 `_q(id)`；dashboard `'$sec'`）。"""
    return EXTERNAL_OPTIONS_CYPHER.format(sec=sec_literal)


def section_external(section_id: str) -> set:
    """本节的选择行可以跳去的 stitch 名（同章别的节里的去向 br_…；本节自己的那些与它重名，解析时本节的先命中）。
    经 cypher_exec 查图——主线 CLI 路径用；dashboard 走自己的 GraphRepo，拿 external_options_cypher 自己跑。"""
    return external_stitches(_run_cypher(external_options_cypher(_q(section_id))))

_GEN = SnowflakeGenerator()


def text_sha1(text: str) -> str:
    """台词文本指纹（stale 判定唯一依据，不做 normalize）。与 voice_bundler._text_sha1 同实现。"""
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


def _q(v) -> str:
    """Cypher 字符串字面量（单引号，转义 \\ 与 '）。None → null。"""
    if v is None:
        return "null"
    s = str(v).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{s}'"


def _run_cypher(cypher: str) -> list:
    """调 cypher_exec.py --json，提取返回的 JSON 数组（cypher_exec 输出含连接提示行）。"""
    proc = subprocess.run(
        [sys.executable, str(CYPHER_EXEC), "-c", cypher, "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    out = proc.stdout
    start, end = out.find("["), out.rfind("]")
    if start == -1 or end == -1:
        raise RuntimeError(
            f"cypher_exec 未返回 JSON（退出码 {proc.returncode}）:\nstderr: {proc.stderr}\nstdout: {out}"
        )
    return json.loads(out[start:end + 1])


def _run_cypher_multi(statements: list) -> None:
    """多语句单事务写图（--stdin --multi）；任一失败整体回滚。"""
    tx = "\n".join(statements)
    proc = subprocess.run(
        [sys.executable, str(CYPHER_EXEC), "--stdin", "--multi"],
        input=tx, capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"写图失败（退出码 {proc.returncode}）:\n{proc.stderr}")


def _sig(r: dict) -> tuple:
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


def _row_name(m: dict) -> str:
    """【已废弃 2026-11-12】name 字段随 M3 合并删除——行正文唯一载体 = text。
    choice 行摘要（「选择：a/b」）随 name 一并退役：对齐签名用 options（_sig），
    显示层（dashboard line_rows）读 text，choice 行 text 留空即空——选项明细在
    options JSON。保留本函数占位防旧分支误用，恒返回 text。"""
    return m.get("text") or ""


def _derived_master(key: str, scene_block_id: str):
    """按母带落盘规则派生路径（15_声音/<*>/<block_hexid>/<key>.wav，章段通配）。
    key = hexid(行id)；返回首个命中 Path，未命中 None。"""
    if not key or not scene_block_id:
        return None
    pattern = f"*/{to_hexid(str(scene_block_id))}/{key}.wav"
    return next((ASSET / "15_声音").glob(pattern), None)


def _wav_exists(master_path, key: str = "", scene_block_id: str = "") -> bool:
    """母带是否已生成（-1 恢复判定）。优先读图行属性 master_path（唯一权威）；
    缺失时按落盘规则派生（voice/ambient 行同规则）；最后 legacy 旧键解析兜底
    （迁移前存量）。"""
    if master_path:
        return (ASSET / master_path).exists()
    if not key:
        return False
    if _derived_master(key, scene_block_id) is not None:
        return True
    try:
        return voice_master_path(ASSET, key).exists()
    except ValueError:
        return False


def _line_audio_files(g: dict) -> list:
    """删这一行时要一并清理的音频产物，只查不删：母带 + 运行时副本 + Godot .import 伴生，只列此刻存在的。
    say 行按 voice_key（voices 目录），环境音行按 ambient_track（sfx 目录）。"""
    # voice/sfx 运行时目录按图字段来源分发（旧 amb-/bed- 前缀判定已废）
    entries = [(g.get("voice_key"), "voices"), (g.get("ambient_track"), "sfx")]
    out = []
    for key, rt_kind in entries:
        if not key:
            continue
        master = (ASSET / g["master_path"]) if g.get("master_path") else None
        if master is None:
            master = _derived_master(key, g.get("scene_block_id"))
        if master is None:
            try:
                master = voice_master_path(ROOT, key)  # legacy 旧键兜底
            except ValueError:
                continue
        runtime_root = ASSET / "99_game" / "assets" / rt_kind
        for p in (master, runtime_root / f"{key}.wav", Path(str(master) + ".import"),
                  Path(str(runtime_root / f"{key}.wav") + ".import")):
            if p.exists():
                out.append(p)
    return out


def _purge_line_audio_files(g: dict, report: dict) -> None:
    """删除行时清理其音频产物：母带 + 运行时副本 + Godot .import 伴生，清掉的记进 report["purged"]。
    只在真拆时调（build_actions 的 purge 开关）；--dry-run 不走到这里，只把它们列进 report["would_purge"]。"""
    purged = []
    for p in _line_audio_files(g):
        p.unlink()
        purged.append(str(p))
    if purged:
        report.setdefault("purged", []).extend(purged)


# ── 对齐 ─────────────────────────────────────────────────────

def _safe_id(seq: list) -> str:
    """大小写折叠安全的行 id：新 id 的 lower 不得与本节已有行（keep/update 的
    图行 id ∪ 本批先建 create id）折叠相同，冲突则重取下一枚雪花。

    同毫秒批连续发号时，行距恰为 26（Base62 字母表大小写同字母索引差）的两行
    id 仅末字符大小写不同（如 0514babe8c800006 / R2qT9zyTAm）——图上合法共存，但
    voice key 以 id 作 wav 文件名段，Windows NTFS 大小写不敏感会静默合并成同
    一物理文件（后写覆盖先写）。源头避让，下游（落盘/试听/发布）零改动。"""
    taken = {it["id"].lower() for it in seq if it.get("id")}
    while True:
        nid = _GEN.next_id_hexid()   # 2026-12-01 起 id 是 hexid，全小写，折叠避让在结构上不再触发（保留兜底）
        if nid.lower() not in taken:
            return nid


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
    sm = difflib.SequenceMatcher(None, [_sig(r) for r in graph_rows], [_sig(r) for r in script_rows])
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


def assign_orders(script_rows: list, plan: dict) -> tuple:
    """给最终序列（定稿顺序）分配 order。返回 (seq, reordered)。

    seq = [{md, action, graph?, id, order}]。create 行取上下邻居中点（同缝隙多行均分
    gap/(n+1)）；头/尾插入外推 ±1000；分配后非严格递增（或旧行缺 order）→ 全节重排
    (i+1)*1000（reordered=True，order 不进 voice key，重排安全）。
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
                        "id": _safe_id(seq), "order": None})
    if any(item["action"] != "create" and item["order"] is None for item in seq):
        for i, item in enumerate(seq, 1):  # 旧图行缺 order：直接全节重排
            item["order"] = i * ORDER_STEP
        return seq, True
    _fill_creates(seq)
    if not _strictly_increasing(seq):
        for i, item in enumerate(seq, 1):
            item["order"] = i * ORDER_STEP
        return seq, True
    return seq, False


def _fill_creates(seq: list) -> None:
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


def _strictly_increasing(seq: list) -> bool:
    return all(a["order"] < b["order"] for a, b in zip(seq, seq[1:]))


# ── 动作生成（恢复 / 演出 diff / 字段更新 / 建删） ──────────────

def _set_props(m: dict) -> str:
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
        f"l.op={_q(m['op'])}",
        f"l.who={_q(m.get('who'))}",
        "l.pos=null",
        f"l.text={_q(m.get('text'))}",
        f"l.kind={_q(m.get('kind'))}",
        f"l.bed={_q(m.get('bed'))}",
        f"l.sub_id={_q(m.get('sub_id'))}",
        f"l.scene_block_id={_q(m.get('scene_block_id'))}",
        f"l.options={_q(json.dumps(m['options'], ensure_ascii=False)) if m.get('options') is not None else 'null'}",
        f"l.text_sha1={_q(text_sha1(m.get('text') or ''))}",
        f"l.status={0 if m['op'] in ('say', 'transition', 'bed_start') else 11}",
    ])


def build_actions(seq: list, plan: dict, section_id: str, purge: bool = True) -> tuple:
    """最终序列 → (cypher 语句列表, 报告 dict)。含 keep 的 -1 恢复与块归属补写。
    舞台调度（say.pos / hide 行）不落图——投影期由 merge_sections_to_chapter 从 ink 现算。
    purge：删行时是否一并清理它的音频产物。缺省 True（真拆）；只出计划时传 False——文件一个不动，
    将被清理的列进报告的 would_purge。生成语句这件事两样都做，本函数自己不写图。"""
    stmts = []
    report = {"counts": {"kept": 0, "created": 0, "updated": 0, "deleted": 0, "restored": 0},
              "created": [], "updated": [], "deleted": [], "restored": [], "warnings": []}

    for it in plan["delete"]:  # 图有 md 无：删行；真拆时连同清理音频产物（母带/运行时副本/.import）
        g = it["graph"]
        if purge:
            _purge_line_audio_files(g, report)
        else:
            doomed = [str(p) for p in _line_audio_files(g)]
            if doomed:
                report.setdefault("would_purge", []).extend(doomed)
        stmts.append(f"MATCH (l:LineAudio {{id:{_q(g['id'])}}}) DETACH DELETE l;")
        report["deleted"].append({"id": g["id"], "op": g.get("op"),
                                  "text": (g.get("text") or "")[:30]})

    for item in seq:
        m, action, oid, order = item["md"], item["action"], item["id"], item["order"]
        if action == "create":
            stmts.append(
                f"MERGE (l:LineAudio {{id:{_q(oid)}}}) "
                f"ON CREATE SET {_set_props(m)} "
                f"WITH l MATCH (sec:Section {{id:{_q(section_id)}}}) "
                f"MERGE (sec)-[r:produces]->(l) SET r.order={order}, r.sync=true;"
            )
            report["created"].append({"id": oid, "op": m["op"], "order": order,
                                      "text": (m.get("text") or m.get("scene_block_id") or "")[:30]})
        elif action == "update":  # 台词变了（stale）：沿用 id/order，全量更新，置 0 重配
            stmts.append(f"MATCH (l:LineAudio {{id:{_q(oid)}}}) SET {_set_props(m)} "
                         f"REMOVE l.name, l.ambient_text;")
            report["updated"].append({"id": oid, "op": m["op"],
                                      "text": (m.get("text") or "")[:30]})
        else:  # keep：未变行。仅 -1 恢复与块归属补写，status 0/10/11 原样保留
            g = item["graph"]
            if g.get("op") == "ambient" and m["op"] == "transition":
                # 存量 op=ambient 改名归一（幂等自愈；_sig 已归一防对齐断裂，此处落图）
                stmts.append(f"MATCH (l:LineAudio {{id:{_q(oid)}}}) SET l.op='transition';")
                g = {**g, "op": "transition"}
            if g.get("scene_block_id") != m.get("scene_block_id"):
                # scene 行去图化的存量迁移：行上补写块归属（不动 status，幂等）
                stmts.append(f"MATCH (l:LineAudio {{id:{_q(oid)}}}) "
                             f"SET l.scene_block_id={_q(m.get('scene_block_id'))};")
            if g.get("status") == -1:
                # 非音频行恢复 11；音频行按「键在 +（say 另需 text_sha1 匹配）+ 母带 wav 在」恢复 10
                # （transition/bed_start 音频行：ambient_track 在且母带在 → 10 否则 0——
                # 修复历史死条件：md 侧 op 永不为 'ambient'，旧写法实际落 else 置 11 违反
                # ambient-sfx-designer「track 在+wav 在→10 否则 0」的宣称）
                track = g.get("ambient_track")
                if m["op"] == "say":
                    ok = g.get("voice_key") and g.get("text_sha1") == text_sha1(m.get("text") or "") \
                        and _wav_exists(g.get("master_path"), g.get("voice_key"), g.get("scene_block_id"))
                    new_status = 10 if ok else 0
                elif m["op"] in ("transition", "bed_start"):
                    new_status = 10 if (track and _wav_exists(g.get("master_path"), track,
                                                             g.get("scene_block_id"))) else 0
                else:
                    new_status = 11
                stmts.append(f"MATCH (l:LineAudio {{id:{_q(oid)}}}) SET l.status={new_status};")
                report["restored"].append({"id": oid, "to": new_status})
            if g.get("pos") is not None:  # 舞台调度出图：存量 pos 一次性清 null（自愈，幂等）
                stmts.append(f"MATCH (l:LineAudio {{id:{_q(oid)}}}) SET l.pos=null;")
                report.setdefault("pos_cleared", []).append({"id": oid, "from": g.get("pos")})
            report["counts"]["kept"] += 1

    report["counts"].update(created=len(report["created"]), updated=len(report["updated"]),
                            deleted=len(report["deleted"]), restored=len(report["restored"]))
    return stmts, report


def _order_statements(seq: list, section_id: str, reordered: bool) -> list:
    """order 写入：create 行已在建边语句带 order；重排时对已有行补 SET order。"""
    if not reordered:
        return []
    return [
        f"MATCH (sec:Section {{id:{_q(section_id)}}})-[r:produces]->(l:LineAudio {{id:{_q(item['id'])}}}) "
        f"SET r.order={item['order']};"
        for item in seq if item["action"] != "create"
    ]


# ── split 主流程 ─────────────────────────────────────────────

def split(section_id: str, dry_run: bool = False) -> dict:
    """拆分对齐进图。前置：Section.status=11。返回报告 dict（查询/解析/写图失败 raise）。
    dry_run=True：只出计划——图一行不写，文件一个不删（将被清理的音频列在报告的 would_purge 里）。"""
    rows = _run_cypher(
        "MATCH (sec:Section {id:'" + section_id + "'}) "
        "RETURN sec.script_path AS p, sec.status AS st LIMIT 1"
    )
    if not rows:
        raise ValueError(f"Section {section_id} 不存在")
    script_path, st = rows[0]["p"], rows[0]["st"]
    if st != 11:
        raise ValueError(f"Section.status={st}（须 11 定稿已确认才能拆分进图）")
    if not script_path:
        raise ValueError("Section.script_path 为空")
    parsed = parse_ink(script_path, external=section_external(section_id))   # 去向在同章别的节的 stitch 名放行
    ensure_no_placeholders(parsed)  # llm: 占位定稿拒绝拆分（防占位内容静默丢失）
    script_rows, blocks = parsed["rows"], parsed["blocks"]
    # 舞台 lint（纯 ink 层，先于图操作）：ERROR（覆盖换绘/双轨同框）拒绝拆分，WARNING 进报告
    stage_issues = _stage_lint(script_rows, parsed.get("pos_overrides") or {})
    stage_errors = [i for i in stage_issues if i["level"] == "ERROR"]
    if stage_errors:
        raise ValueError("舞台校验失败（改 台词.ink 座位声明/hide 后重试）:\n" + "\n".join(
            f"  [{i['rule']}] 块 {i['block']} {i['who']}: {i['detail']}" for i in stage_errors))

    graph_rows = _run_cypher(
        "MATCH (sec:Section {id:'" + section_id + "'})-[p:produces]->(l:LineAudio) "
        "RETURN l.id AS id, l.op AS op, l.who AS who, l.pos AS pos, "
        "l.text AS text, l.kind AS kind, l.bed AS bed, l.sub_id AS sub_id, l.scene_block_id AS scene_block_id, "
        "l.ambient_text AS ambient_text, l.options AS options, "
        "l.status AS status, l.voice_key AS voice_key, "
        "l.ambient_track AS ambient_track, l.master_path AS master_path, "
        "l.text_sha1 AS text_sha1, p.order AS ord "
        "ORDER BY p.order"
    )

    plan = align(script_rows, graph_rows)
    seq, reordered = assign_orders(script_rows, plan)
    stmts, report = build_actions(seq, plan, section_id, purge=not dry_run)
    # 块 id 校验。
    # 每个 ink 块 id 必须命中图 Scene 节点——不命中即拒绝拆分（防悬空块进图静默降级下游选绘）。
    # 块→场景名映射不再落图；ink 标记行注释是人读唯一来源，程序经 id join 图取真名。
    graph_scene_ids = {r["i"]: r["n"] for r in _run_cypher("MATCH (s:Scene) RETURN s.id AS i, s.name AS n")}
    merged_blocks = []
    for b in blocks:
        bid, ink_name = b.get("block"), b.get("scene_name")
        if bid not in graph_scene_ids:
            raise ValueError(
                f"ink 块 {bid!r}（注记场景名 {ink_name!r}）不是图上 Scene id——"
                f"块 id 须为所写机位的 scene_id")
        merged_blocks.append({"block": bid, "scene_name": graph_scene_ids[bid],
                              "ink_note": ink_name})
    stmts = _order_statements(seq, section_id, reordered) + stmts
    report.update({"section_id": section_id, "script_path": script_path,
                   "reordered": reordered, "statements": len(stmts), "dry_run": dry_run,
                   "blocks": merged_blocks, "stage_issues": stage_issues})
    if stmts and not dry_run:
        _run_cypher_multi(stmts)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="台词.ink 拆分对齐进图（Section→逐句 LineAudio）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_split = sub.add_parser("split", help="拆分进图")
    p_split.add_argument("--section", required=True, help="Section 节点 ID（snowflake）")
    p_split.add_argument("--report", help="报告 JSON 落盘路径（缺省仅 stdout）")
    p_split.add_argument("--dry-run", action="store_true",
                         help="只出计划：不写图，也不删任何文件（删行时本该清理的音频列在报告的 would_purge 里）")
    args = ap.parse_args(argv)

    try:
        report = split(args.section, dry_run=args.dry_run)
    except (ValueError, RuntimeError) as e:
        sys.stderr.write(f"拆分失败: {e}\n")
        return 1
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    c = report["counts"]
    print(f"OK: kept={c['kept']} created={c['created']} updated={c['updated']} "
          f"deleted={c['deleted']} restored={c['restored']} reordered={report['reordered']}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""
reject_repair.py — 驳回返修的范围护栏与执行（suggest-consumer 返修模式的写图入口）。

推进器拉起的无头会话（--agent event-design）按 dashboard 的驳回意见改图：event-stager 重拆 → suggest-consumer 产
`<主题>_建议.json`（lint 全 PASS）→ 本脚本按**被驳事件的子树**逐条分类：
  - 范围内（applied）：只动这个事件自己的演出节拍（SubEvent）、它的事实（establishes / origin_of 的 Info）、锚在它上面的
    认知（forms 指向它的 Cognition）、它自己的 occurs_at / involved / leads_to 边；别的节点只许作为挂边的端点被引用，不许被改。
  - 越界（skipped）：改 Event 的 title / start_time / end_time / condition / status；动子树外的既有节点；新建 Event /
    Character / Location / Choice / StoryArc / Section；没按 id 锚定的语句。
apply：范围内语句单事务执行（cypher_exec 的连接），前后数一遍子树里的节拍 / 事实 / 认知，旁边落 `<建议>.applied.json`
（执行 / 跳过的语句、原因、计数）——推进器把它带进 run 目录 rejects/ 的归档，这就是返修的留档。越界的不执行，由会话写进 needs_user。

    uv run python .claude/scripts/reject_repair.py scope --event <事件id> <建议.json> [--json]   # 只读：逐条分类
    uv run python .claude/scripts/reject_repair.py apply --event <事件id> <建议.json>            # 执行范围内语句 + 留档

stdout 恒为一个 JSON 对象。退出码：0 完成 / 2 用法或文件问题 / 3 lint 未全 PASS（什么都不执行）/ 4 图库错误。
本脚本不改 Event.status——返修之后推进器重出信封、重写小说、洗 ink，状态由信封工具 / 洗稿器 / dashboard 写。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import suggest_lint  # noqa: E402

PROTECTED_EVENT_PROPS = ("title", "start_time", "end_time", "condition", "status", "draft_path")
# 这些标签的既有节点只许作为挂边端点被引用（不改），也不许在本脚本里新建
ENDPOINT_ONLY = {"Character", "Location", "Spot", "Scene", "CostumeStyle", "IllusDesign", "StandingIllustration", "Choice",
                 "StoryArc", "Section", "Chapter", "LineAudio"}
FORBIDDEN_NEW = {"Event", "Character", "Location", "Choice", "StoryArc", "Section", "Chapter", "LineAudio"}
NARRATIVE = {"SubEvent": "subs", "Info": "infos", "Cognition": "cogs"}

_ANCHORED = re.compile(r"\(\s*([A-Za-z_]\w*)?\s*:\s*([A-Za-z_]\w*)\s*\{[^}]*?\bid\s*:\s*'([^']+)'", re.S)
# 没有 {id:…} 的带标签节点模式（锚定过的前面会先匹配掉）
_ANY_NODE = re.compile(r"\(\s*([A-Za-z_]\w*)?\s*:\s*([A-Za-z_]\w*)\s*(\{[^}]*\})?\s*\)", re.S)


def _masked(stmt: str) -> str:
    return suggest_lint.mask(stmt)


def _writes_var(masked: str, var: str) -> bool:
    """语句对这个变量做了写：SET / += / REMOVE / DELETE / ON CREATE SET / ON MATCH SET，或它是 CREATE / MERGE 的治理对象。"""
    v = re.escape(var)
    if re.search(rf"\b(?:SET|REMOVE)\s+{v}\s*[.=]", masked) or re.search(rf"\bSET\s+{v}\s*\+=", masked):
        return True
    if re.search(rf"\bDETACH\s+DELETE\s+{v}\b", masked) or re.search(rf"\bDELETE\s+{v}\b", masked):
        return True
    if re.search(rf"\b(?:MERGE|CREATE)\s*\(\s*{v}\s*:", masked):
        return True
    # MERGE (a)-[r:T]->(b) 两端都是引用（不写 a / b 本身）；但 (a) 若在前面没 MATCH 过会整 pattern 重建——那是 lint R2 的事
    return False


_PATH_BEFORE = re.compile(r"-\s*(?:\[[^\]]*\])?\s*->\s*$")            # …-[r:T]->( 紧跟在关系后面
_PATH_AFTER = re.compile(r"^\s*(?:<-\s*\[[^\]]*\]\s*-|-\s*\[[^\]]*\]\s*(?:->|-))")   # (x:Label)<-[r:T]-… / (x:Label)-[r:T]->…
_WRITTEN_NODE = re.compile(r"\b(?:MERGE|CREATE)\s*\(\s*([A-Za-z_]\w*)?\s*:\s*([A-Za-z_]\w*)\s*\{\s*id\s*:\s*'([^']+)'")


def classify_statement(stmt: str, scope: dict, created: dict | None = None) -> tuple[bool, str]:
    """一条语句 → (范围内?, 不在范围内的原因)。scope = fetch_scope 的形状：
    {event, sets: {subs, infos, cogs}, exists: 图上已有的 id 集}；created = 本文件前面语句新建的 {subs, infos, cogs}（当作已在子树里）。
    节点按 id 锚定；沿着关系从一个锚定节点走到的无 id 节点（如 (e:Event {id})-[:refines]->(s:SubEvent)）只许读、或在本语句锚定了
    被驳事件时改它——逗号分开的裸模式（MATCH (a), (b)）不算沿关系走到，一律不执行。"""
    masked = _masked(stmt)
    created = created or {"subs": set(), "infos": set(), "cogs": set()}
    anchored = _ANCHORED.findall(stmt)
    rest = _ANCHORED.sub("", stmt)
    event_anchored = any(lbl == "Event" and nid == scope["event"] for _, lbl, nid in anchored)
    for m in _ANY_NODE.finditer(rest):
        var, lbl = m.group(1), m.group(2)
        before, after = rest[:m.start()], rest[m.end():]
        if _PATH_BEFORE.search(before) or _PATH_AFTER.match(after):
            if lbl in NARRATIVE and event_anchored and not _writes_var(masked, var or ""):
                continue                              # 沿关系从被驳事件走到的节拍 / 事实 / 认知：只读，放行
            if lbl in NARRATIVE and event_anchored and _writes_var(masked, var or ""):
                continue                              # 改它也放行：关系把它限定在这个事件名下
            if lbl in ENDPOINT_ONLY and not _writes_var(masked, var or ""):
                continue                              # 当作端点读（如 (c:Character)-[:involved]->(e)）
        return False, f"节点 ({lbl} …) 没按 id 锚定、也不是沿着关系从被驳事件走到的——范围判不了，不执行"
    if not anchored:
        return False, "语句里没有按 id 锚定的节点"
    sets, exists = scope["sets"], scope["exists"]
    for var, label, nid in anchored:
        if label == "Event":
            if nid != scope["event"]:
                # 别的事件只许作为 leads_to 的端点被引用（挂因果边），不许改它、不许新建
                if _writes_var(masked, var):
                    return False, f"动了别的事件 {nid}"
                continue
            for prop in PROTECTED_EVENT_PROPS:
                hit = re.search(rf"\bSET\s+{re.escape(var)}\s*[.=]\s*{prop}\b\s*=?\s*(coalesce\()?", masked)
                if hit and not hit.group(1):         # SET e.status = coalesce(e.status, 0) 是入管线的幂等写法（已有值不动），放行
                    return False, f"改了 Event 的 {prop}（返修不改事件的身份 / 时间 / 条件 / 状态）"
                if re.search(rf"\bSET\s+{re.escape(var)}\s*\+=\s*\{{[^}}]*\b{prop}\s*:", masked):
                    return False, f"改了 Event 的 {prop}（返修不改事件的身份 / 时间 / 条件 / 状态）"
            continue
        if label in NARRATIVE:
            key = NARRATIVE[label]
            if nid in sets[key] or nid in created[key]:
                continue
            if nid not in exists:                     # 新节点（MERGE 新建）：节拍 / 事实 / 认知都可以加
                if not re.search(rf"\b(?:MERGE|CREATE)\s*\(\s*{re.escape(var)}\s*:\s*{label}\s*\{{\s*id\s*:\s*'{re.escape(nid)}'", stmt):
                    return False, f"新 {label} {nid} 不是用 MERGE/CREATE 建的"
                continue
            return False, f"{label} {nid} 不在被驳事件的子树里"
        if label in ENDPOINT_ONLY:
            if nid not in exists:
                return False, f"新建 {label} {nid} 不在返修范围"
            if _writes_var(masked, var):
                return False, f"改了 {label} {nid}（返修只许把它当挂边的端点引用）"
            continue
        return False, f"{label} 不在返修范围（只改节拍 / 事实 / 认知）"
    return True, ""


def fetch_scope(client, event_id: str, ids: list[str]) -> dict:
    """被驳事件的子树 + 一批 id 在图上存不存在。client = cypher_exec.Neo4jClient（run(cypher, params)）。"""
    def collect(cypher: str) -> set:
        rows = client.run(cypher, {"id": event_id}) or []
        return set((rows[0] or {}).get("ids") or []) if rows else set()

    sets = {
        "subs": collect("MATCH (e:Event {id:$id})-[:refines]->(s:SubEvent) RETURN collect(s.id) AS ids"),
        "infos": collect("MATCH (e:Event {id:$id})-[:establishes|origin_of]->(i:Info) RETURN collect(i.id) AS ids"),
        "cogs": collect("MATCH (c:Cognition)-[:forms]->(e:Event {id:$id}) RETURN collect(c.id) AS ids"),
    }
    exists = set()
    ids = [i for i in ids if i]
    for k in range(0, len(ids), 500):               # 分批 IN，免得参数过大
        chunk = ids[k:k + 500]
        rows = client.run("MATCH (n) WHERE n.id IN $ids RETURN collect(n.id) AS ids", {"ids": chunk}) or []
        exists |= set((rows[0] or {}).get("ids") or []) if rows else set()
    return {"event": event_id, "sets": sets, "exists": exists}


def counts(client, event_id: str) -> dict:
    out = {}
    for key, cypher in (("subs", "MATCH (e:Event {id:$id})-[:refines]->(s:SubEvent) RETURN count(s) AS c"),
                        ("infos", "MATCH (e:Event {id:$id})-[:establishes|origin_of]->(i:Info) RETURN count(i) AS c"),
                        ("cogs", "MATCH (c:Cognition)-[:forms]->(e:Event {id:$id}) RETURN count(c) AS c")):
        rows = client.run(cypher, {"id": event_id}) or []
        out[key] = int((rows[0] or {}).get("c") or 0) if rows else 0
    return out


def classify_document(arr: list, scope: dict) -> dict:
    """建议 JSON（顶层数组）→ 逐条分类。返回 {"applied": [{index, check, statements}], "skipped": [{index, check, statements, why}]}；
    条目里混有越界语句的，整条跳过（条目是一个语义单元，拆开执行会留下半截）。
    同一事务里前面的语句新建的节拍 / 事实 / 认知，后面的语句可以接着 MATCH 挂边（记在 created 里）。"""
    applied, skipped = [], []
    created = {"subs": set(), "infos": set(), "cogs": set()}
    for i, item in enumerate(arr or []):
        cypher = (item or {}).get("cypher") or ""
        if not cypher.strip():
            continue                                  # 通知 / 派单类条目：没有语句
        stmts = [s.strip() for s in suggest_lint.split_statements(cypher.strip().rstrip(";")) if s.strip()]
        whys, item_created = [], {k: set() for k in created}
        for s in stmts:
            ok, why = classify_statement(s, scope, {"subs": created["subs"] | item_created["subs"],
                                                    "infos": created["infos"] | item_created["infos"],
                                                    "cogs": created["cogs"] | item_created["cogs"]})
            if not ok:
                whys.append(why)
                continue
            for _var, lbl, nid in _WRITTEN_NODE.findall(s):
                if lbl in NARRATIVE and nid not in scope["exists"]:
                    item_created[NARRATIVE[lbl]].add(nid)
        row = {"index": i, "check": (item or {}).get("check", ""), "title": (item or {}).get("title", ""), "statements": stmts}
        if whys:
            skipped.append({**row, "why": "；".join(dict.fromkeys(whys))})
        else:
            applied.append(row)
            for k in created:
                created[k] |= item_created[k]
    return {"applied": applied, "skipped": skipped}


def _load(path: str) -> list:
    p = Path(path)
    if not p.is_file():
        raise SystemExit(2)
    arr = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(arr, list):
        raise SystemExit(2)
    return arr


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 3 or argv[0] not in ("scope", "apply") or argv[1] != "--event":
        print("用法：python reject_repair.py scope|apply --event <事件id> <建议.json> [--json]", file=sys.stderr)
        return 2
    cmd, event_id, path = argv[0], argv[2], argv[3]
    try:
        arr = _load(path)
    except (SystemExit, ValueError):
        print(json.dumps({"ok": False, "error": f"建议 JSON 读不了或顶层数组不对：{path}"}, ensure_ascii=False))
        return 2
    lint = suggest_lint.lint_document(arr)
    if not lint["ok"]:
        print(json.dumps({"ok": False, "error": "建议 JSON 的 lint 没全 PASS，什么都不执行", "lint": lint["summary"]}, ensure_ascii=False))
        return 3
    import cypher_exec
    try:
        with cypher_exec.Neo4jClient() as client:
            ids = sorted({m[2] for item in arr for m in _ANCHORED.findall((item or {}).get("cypher") or "")})
            scope = fetch_scope(client, event_id, ids)
            result = classify_document(arr, scope)
            out = {"ok": True, "cmd": cmd, "event": event_id, "suggestion": str(Path(path).resolve()).replace(os.sep, "/"),
                   "applied": len(result["applied"]), "skipped": len(result["skipped"]),
                   "skipped_why": [{"index": s["index"], "check": s["check"], "why": s["why"]} for s in result["skipped"]]}
            if cmd == "scope":
                out["detail"] = {"applied": [s["statements"] for s in result["applied"]],
                                 "skipped": [{"index": s["index"], "why": s["why"], "statements": s["statements"]} for s in result["skipped"]]}
                print(json.dumps(out, ensure_ascii=False, indent=2))
                return 0
            before = counts(client, event_id)
            flat = [s for row in result["applied"] for s in row["statements"]]
            if flat:
                cypher_exec.split_cypher_statements("\n;\n".join(flat) + "\n;\n")   # 自检：拼起来还能正确拆回
                client.run_in_transaction(flat)
            after = counts(client, event_id)
            record = {"event": event_id, "suggestion": out["suggestion"], "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "applied": [{"index": r["index"], "check": r["check"], "statements": r["statements"]} for r in result["applied"]],
                      "skipped": [{"index": r["index"], "check": r["check"], "why": r["why"], "statements": r["statements"]} for r in result["skipped"]],
                      "counts_before": before, "counts_after": after}
            rec_path = str(Path(path).with_suffix("")).replace(os.sep, "/") + ".applied.json"
            Path(rec_path).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            out.update(applied_json=rec_path, counts_before=before, counts_after=after)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
    except Exception as e:  # noqa: BLE001 —— 图库连不上 / 事务失败：原样报错，不擅自重试
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:400]}"}, ensure_ascii=False))
        return 4


if __name__ == "__main__":
    sys.exit(main())

"""lint — 建议 Cypher 的语句级护栏（R1–R8）：拆条、掩码、pattern 提取、lint_statement / lint_cypher。

唯一实现。两处壳：game-builder 的 .claude/scripts/suggest_lint.py（skill 侧：建议文案、文档级 lint、CLI、自测）
与 dashboard 的 app/services/cypher_lint.py（控制台「采纳」前的展示包装）。R1–R5 是 Cypher 语句级解析
（拆条、绑定语义），R6–R8 是 Schema 事实（IllusDesign 锚点、SubEvent 入管线、type 四值）——改规则只改这里，
两侧测试（game-builder selftest / dashboard tests/test_cypher_lint.py）语料同源。纯标准库，不连图、不认项目根。
"""
from __future__ import annotations

import re

# ── 拆条（执行侧 cascade / cypher_exec 同用这一个）──
SPLIT_RE = re.compile(r";[ \t]*(?:\r?\n|$)")


def split_statements(text: str) -> list:
    """按「;+换行/文末」拆分多语句文本（dashboard 执行侧 cascade 与 skill 侧同一份）。"""
    text = text.strip().rstrip(";")
    if not text:
        return []
    parts = SPLIT_RE.split(text)
    return [p.strip().rstrip(";") for p in parts if p.strip()]


# ── 掩码：字符串内容与 // 行注释 → 等长空格（保位置）──

def mask(stmt: str) -> str:
    """字符串字面量内容与 // 行注释替换为等长空格，保留引号/换行位置。

    处理 \\' 反斜杠转义与 '' 双写转义。后续正则在此结果上跑。
    """
    out = []
    i, n = 0, len(stmt)
    in_string = False
    string_char = None
    while i < n:
        ch = stmt[i]
        if not in_string and ch == "/" and i + 1 < n and stmt[i + 1] == "/":
            while i < n and stmt[i] != "\n":  # 注释整段掩为空格，留 \n
                out.append(" ")
                i += 1
            continue
        if in_string:
            if ch == "\\" and i + 1 < n:  # 转义对（含 \'）整体掩掉
                out.append("  ")
                i += 2
                continue
            if ch == string_char and i + 1 < n and stmt[i + 1] == ch:  # '' 双写
                out.append("  ")
                i += 2
                continue
            if ch == string_char:
                in_string = False
                out.append(ch)  # 闭引号保留
            else:
                out.append("\n" if ch == "\n" else " ")  # 内容掩空格、保换行
            i += 1
            continue
        if ch in ("'", '"'):
            in_string = True
            string_char = ch
            out.append(ch)  # 开引号保留
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _scan_semicolons(text: str) -> list:
    """字符串感知扫描（只感知字符串、不感知注释——与 dashboard 正则视角一致）。

    返回 [(分号位置, 'in_string'|'outside')]。
    """
    out = []
    i, n = 0, len(text)
    in_string = False
    string_char = None
    while i < n:
        ch = text[i]
        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == string_char:
                if i + 1 < n and text[i + 1] == ch:  # '' 双写
                    i += 2
                    continue
                in_string = False
        elif ch in ("'", '"'):
            in_string = True
            string_char = ch
        if ch == ";":
            out.append((i, "in_string" if in_string else "outside"))
        i += 1
    return out


# ── 规则元数据与固定文案 ──

RULE_R1 = "R1_dangling_endpoint_var"
RULE_R2 = "R2_merge_unbound_endpoint"
RULE_R3A = "R3a_semicolon_in_string"
RULE_R3B = "R3b_semicolon_not_at_eol"
RULE_R4 = "R4_bare_merge_node"
RULE_R5 = "R5_unsupported_clause"
RULE_R6 = "R6_illus_without_anchor"
RULE_R7 = "R7_subevent_without_enlist"
RULE_R8 = "R8_subevent_type_invalid"

MSG_R1 = ("边 pattern 端点变量 `{var}` 未在本语句内声明——`;` 分隔的语句间变量不延续，"
          "MERGE/CREATE 会挂错节点或新建幽灵节点。修法：把该端点写成本语句内的 "
          "MATCH ({var}:Label {{id:'…'}})（或把整段合成一条语句）。")
MSG_R2 = ("MERGE 边端点带标签/属性但未在本语句先前位置绑定——MERGE 未命中会整 pattern "
          "重建（新建仅带 {{id}} 的重复节点，2026-11-02 事故根因）。修法：端点先在本语句内 "
          "MATCH ({var}:Label {{id:'…'}}) 绑定，MERGE 边中只用裸变量 ({var})。")
MSG_R3A = "字符串内出现 ASCII 分号——描述文本请用中文分号『；』（执行侧按分号拆条依赖此约定）。"
MSG_R3B = ("分号后同行还有内容——dashboard 按『;+换行』拆条，此分号不是语句边界，语句会被拼成"
           "非法 Cypher。修法：每个分号独占行尾。")
MSG_R4 = "裸 MERGE 节点（无标签）违反 cypher_exec 硬约束 4——必须 MERGE (n:Label {{…}})。"
MSG_R5 = ("语句含建议 JSON 不支持的子句（WITH/UNWIND/FOREACH/CALL/LOAD CSV/$param）——"
          "请改写为自包含的常规 CREATE/MATCH/MERGE/SET/DELETE 语句。")
MSG_R6 = ("本条目新建了 IllusDesign 节点，但没有同时新建它的锚点占位——每套着装恰一个锚点"
          "（StandingIllustration，variant_label='平静'，static=1，status=0），建着装占位时一起建"
          "（CREATE 节点 + MERGE (idn)-[:expands_to {sync:true}]->(an) 挂边，模板见 suggest-consumer 的 stager 域）。"
          "只引用既有 IllusDesign（MATCH 绑定后挂边）不触发本规则。")
MSG_R7 = ("本语句新建了 SubEvent，却没有同时让父事件入管线——事件一有 SubEvent 就是已细化，"
          "Event.status 此刻起应为 0。修法：在这条语句末尾加一句 SET e.status = coalesce(e.status, 0)"
          "（父事件还没有 status 才写 0，已有值不动；模板见 suggest-consumer 的 stager 域）。"
          "只引用既有 SubEvent（MATCH 绑定后挂边）不触发本规则。")
MSG_R8 = ("本语句新建了 SubEvent，却没有把它的 type 写成四值之一（normal / video / comic / narration）"
          "——SubEvent.type（展示方式）必填。修法：在建拍语句的 ON CREATE SET 里加 sub.type='<值>'"
          "（模板见 suggest-consumer 的 stager 域）。只引用既有 SubEvent（MATCH 绑定后挂边）不触发本规则。")
# Schema 剧情/SubEvent.md 的 type 枚举——三个仓库互不 import（Dashboard node_fields / Harness pd_rules 各一份字面量），改一处要同步另两处
SUBEVENT_TYPES = ("normal", "video", "comic", "narration")

# ── pattern 提取（在 mask 后文本上）──

_REL = r"(?:<-\s*\[[^\]]*\]\s*-|-\s*\[[^\]]*\]\s*->|--?>|<--?)"
_PATH_RE = re.compile(r"\(([^()]*)\)\s*(?:" + _REL + r"\s*\(([^()]*)\)\s*)+")
_NODE_INNER_RE = re.compile(
    r"^\s*([A-Za-z_]\w*)?\s*(?::\s*[A-Za-z_]\w*)?\s*(\{\s*\}|\{[^{}]*\})?\s*$"
)
# 治理子句游走：顺序敏感（ON CREATE / ON MATCH / OPTIONAL MATCH / DETACH DELETE 先于短词）
_CLAUSE_RE = re.compile(
    r"\b(ON\s+CREATE|ON\s+MATCH|OPTIONAL\s+MATCH|DETACH\s+DELETE|ORDER\s+BY|LOAD\s+CSV"
    r"|MATCH|MERGE|CREATE|SET|WHERE|DELETE|DETACH|WITH|RETURN|UNWIND|CALL|FOREACH"
    r"|LIMIT|SKIP)\b"
)
_GOVERNING = {"MATCH", "OPTIONAL MATCH", "MERGE", "CREATE"}
_R5_RE = re.compile(r"\b(WITH|UNWIND|FOREACH|CALL|LOAD\s+CSV)\b|\$[A-Za-z_]", re.IGNORECASE)


def _clause_walk(masked: str):
    """返回 [(pos, keyword)]——治理子句识别用的有序关键字位置表。"""
    return [(m.start(), re.sub(r"\s+", " ", m.group(1)).upper())
            for m in _CLAUSE_RE.finditer(masked)]


def _governing_at(clauses, pos):
    """pos 之前最后一个治理子句关键字（MATCH/OPTIONAL MATCH/MERGE/CREATE），无则 None。"""
    gov = None
    for cpos, kw in clauses:
        if cpos >= pos:
            break
        if kw in _GOVERNING:
            gov = kw
    return gov


def _parse_node(inner: str):
    """节点模式内层判形：'(var)(:Label)({props})' → (var|None, has_label, has_props)；
    非节点形状（WHERE 子句、count(*) 等）→ None。
    """
    m = _NODE_INNER_RE.match(inner)
    if not m:
        return None
    var, props = m.group(1), m.group(2)
    has_label = ": " in inner or bool(re.search(r":\s*[A-Za-z_]", inner))
    return (var, has_label, props is not None)


def _label_of(inner: str):
    """节点模式内层的标签名（无标签 → None）。"""
    m = re.match(r"\s*[A-Za-z_]\w*\s*:\s*([A-Za-z_]\w*)", inner)
    return m.group(1) if m else None


def _created_standalone_labels(masked: str) -> set:
    """CREATE / MERGE 治理的独立节点模式（不在边 pattern 内）的标签集合（R6 用）。"""
    clauses = _clause_walk(masked)
    path_spans = [(m.start(), m.end()) for m in _PATH_RE.finditer(masked)]
    labels = set()
    for nm in re.finditer(r"\(([^()]*)\)", masked):
        if any(s <= nm.start() < e for s, e in path_spans):
            continue
        if not _parse_node(nm.group(1)):
            continue
        if _governing_at(clauses, nm.start()) in ("CREATE", "MERGE"):
            lbl = _label_of(nm.group(1))
            if lbl:
                labels.add(lbl)
    return labels


def _r6_check(stmts: list, masked_stmts: list) -> tuple:
    """R6：条目内有新建 IllusDesign 节点的语句，就必须同时有
    ① 新建锚点占位的语句（CREATE/MERGE 独立节点 StandingIllustration，含 static=1）
    ② expands_to 挂边语句（MERGE 边）。返回 (第一条建 IllusDesign 的语句下标 | None, 是否通过)。"""
    illus_idx = [i for i, ms in enumerate(masked_stmts)
                 if "IllusDesign" in _created_standalone_labels(ms)]
    if not illus_idx:
        return None, True
    has_anchor = any(
        "StandingIllustration" in _created_standalone_labels(ms)
        and re.search(r"static\s*=\s*1", ms)
        for ms in masked_stmts)
    has_edge = any(
        re.search(r"\bMERGE\b[^;]*:\s*expands_to\s*\]", ms) for ms in masked_stmts)
    return illus_idx[0], (has_anchor and has_edge)


# 入管线写法：SET x.status = coalesce(x.status, 0)——x 须在本语句里绑定到 Event（R7 用）
_R7_ENLIST_RE = re.compile(
    r"\bSET\s+([A-Za-z_]\w*)\.status\s*=\s*coalesce\(\s*\1\.status\s*,\s*0\s*\)", re.IGNORECASE)


def _r7_enlisted(masked: str) -> bool:
    """R7 的通过条件：语句里有 SET x.status = coalesce(x.status, 0)，且 x 在本语句里绑定到 Event。"""
    return any(re.search(r"\(\s*" + re.escape(m.group(1)) + r"\s*:\s*Event\b", masked)
               for m in _R7_ENLIST_RE.finditer(masked))


def _created_subevent_vars(masked: str) -> set:
    """CREATE / MERGE 治理的独立节点模式里标签为 SubEvent 的变量名（R8 用；匿名节点记 None）。"""
    clauses = _clause_walk(masked)
    path_spans = [(m.start(), m.end()) for m in _PATH_RE.finditer(masked)]
    vars_ = set()
    for nm in re.finditer(r"\(([^()]*)\)", masked):
        if any(s <= nm.start() < e for s, e in path_spans):
            continue
        parsed = _parse_node(nm.group(1))
        if not parsed:
            continue
        if _governing_at(clauses, nm.start()) in ("CREATE", "MERGE") and _label_of(nm.group(1)) == "SubEvent":
            vars_.add(parsed[0])
    return vars_


def _r8_type_errors(stmt: str, masked: str) -> list:
    """R8：本语句新建的每个 SubEvent 变量都要在同语句里写 type='四值之一'。
    值从原文 stmt 取（mask 会把字面量抹成空格）。返回 [(var, 写了的值 | None)]。"""
    errors = []
    for var in _created_subevent_vars(masked):
        if not var:
            errors.append(("", None))
            continue
        m = re.search(r"\b" + re.escape(var) + r"\.type\s*=\s*['\"]([^'\"]*)['\"]", stmt)
        if not m:
            errors.append((var, None))
        elif m.group(1) not in SUBEVENT_TYPES:
            errors.append((var, m.group(1)))
    return errors


def lint_statement(stmt: str) -> dict:
    """单条语句检测（R1/R2/R4/R5/R7/R8；R3 全文级在 lint_cypher 归并）。"""
    violations = []
    masked = mask(stmt)
    preview = re.sub(r"\s+", " ", stmt.strip())[:60]

    if _R5_RE.search(masked):
        violations.append({"rule": RULE_R5, "var": "", "at": preview, "message": MSG_R5})
        return {"preview": preview, "status": "FAIL", "violations": violations}

    # R7：新建 SubEvent 的语句必须同时让父事件入管线
    if "SubEvent" in _created_standalone_labels(masked) and not _r7_enlisted(masked):
        violations.append({"rule": RULE_R7, "var": "", "at": preview, "message": MSG_R7})

    # R8：新建 SubEvent 的语句必须同时写 type，且值在四值内
    for var, val in _r8_type_errors(stmt, masked):
        violations.append({"rule": RULE_R8, "var": var,
                           "at": preview if val is None else f"{var}.type='{val}'", "message": MSG_R8})

    clauses = _clause_walk(masked)
    # 边 pattern span（含链式）与端点
    path_spans = []
    endpoints = []  # [(pos, (var, has_label, has_props))]
    for m in _PATH_RE.finditer(masked):
        path_spans.append((m.start(), m.end()))
        for nm in re.finditer(r"\(([^()]*)\)", m.group(0)):
            parsed = _parse_node(nm.group(1))
            if parsed:
                endpoints.append((m.start() + nm.start(1) - 1, parsed))
    # 声明集：锚定节点模式（有变量 +（有标签或有属性）），独立节点与边端点均算
    declarations = []  # [(var, pos)]
    for nm in re.finditer(r"\(([^()]*)\)", masked):
        in_path = any(s <= nm.start() < e for s, e in path_spans)
        parsed = _parse_node(nm.group(1))
        if not parsed:
            continue
        var, has_label, has_props = parsed
        pos = nm.start()
        if var and (has_label or has_props):
            declarations.append((var, pos))
        # R4：MERGE 治理的独立节点无标签 → FAIL
        if not in_path and not has_label:
            gov = _governing_at(clauses, pos)
            if gov == "MERGE":
                violations.append({
                    "rule": RULE_R4, "var": var or "",
                    "at": re.sub(r"\s+", " ", stmt[pos:pos + 40]),
                    "message": MSG_R4.format(var=var or ""),
                })

    def declared_before(var, pos):
        return any(v == var and p < pos for v, p in declarations)

    # R1/R2：MERGE/CREATE 治理的边端点
    for pos, (var, has_label, has_props) in endpoints:
        gov = _governing_at(clauses, pos)
        if gov not in ("MERGE", "CREATE"):
            continue
        anchored = has_label or has_props
        at = re.sub(r"\s+", " ", stmt[pos:pos + 50])
        if not var and not anchored:  # 裸匿名 ()
            violations.append({"rule": RULE_R1, "var": "", "at": at, "message": MSG_R1.format(var="")})
            continue
        if var and not anchored:  # 裸变量：须先前声明
            if not declared_before(var, pos):
                violations.append({"rule": RULE_R1, "var": var, "at": at, "message": MSG_R1.format(var=var)})
            continue
        # 锚定端点：已声明变量的重复锚定语义安全；MERGE 未声明 → R2；CREATE 放行
        if gov == "MERGE" and not (var and declared_before(var, pos)):
            violations.append({"rule": RULE_R2, "var": var or "", "at": at,
                               "message": MSG_R2.format(var=var or "")})

    status = "FAIL" if violations else "PASS"
    return {"preview": preview, "status": status, "violations": violations}


def lint_cypher(text: str) -> list:
    """整段 cypher：R3 全文级（按分号位置归属语句）+ 拆条后逐语句 R1/R2/R4/R5/R7/R8 + 条目级 R6。"""
    text = text.strip().rstrip(";")
    stmts = split_statements(text)
    # 各语句在原文中的起始 offset（用于 R3 违规归属）
    offsets, cursor = [], 0
    for s in stmts:
        idx = text.find(s, cursor)
        offsets.append(idx if idx >= 0 else cursor)
        cursor = idx + len(s)
    results = [lint_statement(s) for s in stmts]
    # R6（条目级，2026-11-29 锚点占位约定）：新建 IllusDesign 必须同时建锚点占位 + expands_to 挂边
    r6_idx, r6_ok = _r6_check(stmts, [mask(s) for s in stmts])
    if r6_idx is not None and not r6_ok:
        results[r6_idx]["violations"].append({
            "rule": RULE_R6, "var": "", "at": results[r6_idx]["preview"], "message": MSG_R6,
        })
        results[r6_idx]["status"] = "FAIL"
    for pos, where in _scan_semicolons(text):
        if where == "in_string":
            rule, msg = RULE_R3A, MSG_R3A
        else:
            rest = text[pos + 1:]
            if not rest or rest[0] in " \t":
                stripped = rest.lstrip(" \t")
                if not stripped or stripped[0] in "\r\n":
                    continue  # ;+换行/EOF：合法语句边界
            elif rest[0] in "\r\n":
                continue
            rule, msg = RULE_R3B, MSG_R3B
        # 归属：分号所在位置之前的最后一条语句
        si = max(i for i, o in enumerate(offsets) if o <= pos) if offsets else 0
        results[si]["violations"].append({
            "rule": rule, "var": "", "at": text[max(0, pos - 30):pos + 1].strip(), "message": msg,
        })
        results[si]["status"] = "FAIL"
    return results

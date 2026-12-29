r"""
suggest_lint.py — 建议 JSON cypher 语句级护栏（MERGE 绑定语义，2026-11-02 重复节点事故后新增）

对 02_剧情数据/*_建议.json 逐项的 cypher 做拆条后逐语句静态校验，拦截两类事故形态：
  根因一（跨语句悬空变量）：`;` 拆条后每条语句是独立查询，引用前条语句变量的
    MERGE/CREATE 边要么静默挂错既有边、要么新建幽灵节点；
  根因二（MERGE 整 pattern 语义）：MERGE 边 pattern 端点带标签/属性但未在本语句
    先前位置绑定——pattern 未命中时整条创建，产出只带 {id} 的重复节点。
根因详解与正确写法即本文件规则表与「防误报关键语义」节（下条检测规则表头亦载双侧同步契约）。

── 检测规则表（实体在 gamebuilder/lint.py，本文件与 dashboard 的 cypher_lint.py 都是壳；改规则只改那一处，
    --selftest 与 dashboard tests/test_cypher_lint.py 语料同源）──

拆条用 gamebuilder.lint.split_statements（`;`+换行/文末；dashboard 执行侧 cascade 同一个函数；
不复用 cypher_exec.split_cypher_statements——语义对齐执行侧才是重点）。拆条后逐条语句检测：

  R1_dangling_endpoint_var   MERGE/CREATE 边 pattern 端点为裸变量 (v)，且 v 未在
                             本语句先前位置由锚定节点模式（MATCH/OPTIONAL MATCH/
                             CREATE/MERGE 节点模式，含逗号多 pattern、含 MATCH 边
                             的锚定端点）声明 → FAIL（根因一）
  R2_merge_unbound_endpoint  MERGE 边 pattern 端点带标签或属性（含匿名 (:Label
                             {..})）且未在本语句先前位置绑定 → FAIL（根因二）。
                             CREATE 边的锚定端点合法（CREATE 语义即创建），不触发
  R3a_semicolon_in_string    字符串字面量内出现 ASCII ; → FAIL（项目约定描述文本
                             用中文标点；执行侧按分号拆条依赖此约定）
  R3b_semicolon_not_at_eol   字符串外某 ; 之后同行还有非空白内容 → FAIL（dashboard
                             正则「;+换行」不会在此拆分，语句会被拼成非法 Cypher）
  R4_bare_merge_node         MERGE 独立节点模式无标签 → FAIL（cypher_exec 硬约束 4）
  R5_unsupported_clause      含 WITH/UNWIND/FOREACH/CALL/LOAD CSV/$param（字符串与
                             注释剥离后判定）→ FAIL（不支持形态，fail-closed 要求
                             改写；逃生口 = dashboard Cypher 控制台，不经本护栏）
  R6_illus_without_anchor    条目级：新建了 IllusDesign 节点，却没有同时新建锚点占位
                             （StandingIllustration，static=1）并用 expands_to 挂边 → FAIL
                             （每套着装恰一个锚点，建着装占位时一起建；2026-11-29 约定）。
                             只引用既有 IllusDesign（MATCH 绑定后挂边）不触发
  R7_subevent_without_enlist 语句级：新建了 SubEvent 节点，这条语句却没有同时让父事件
                             入管线 → FAIL。事件一有 SubEvent 就是已细化，Event.status 此刻起
                             应为 0——入管线是细化的职责，写法固定为
                             SET e.status = coalesce(e.status, 0)（父事件还没有 status 才写 0）。
                             并在同一条语句里：一个事件有几个 sub 就有几条这样的语句，并进去照模板抄
                             就不会漏。只引用既有 SubEvent（MATCH 绑定后挂边）不触发
  R8_subevent_type_invalid   语句级：新建了 SubEvent 节点，这条语句却没有把它的 type 写成四值之一
                             （normal / video / comic / narration——Schema 剧情/SubEvent.md 展示方式，
                             必填）→ FAIL。写法固定为建拍语句的 ON CREATE SET 里 sub.type='<值>'。
                             只引用既有 SubEvent（MATCH 绑定后挂边）不触发

防误报关键语义：
  - MERGE 节点模式绑定的变量，在同语句后续 MERGE 边中裸引用合法（正确写法即此形态）；
  - MATCH/OPTIONAL MATCH 治理的边端点任意形态不检（只读 pattern 匹配自绑定）；
  - 已声明变量的锚定端点（如 MATCH 过再带 pattern 引用）语义安全，PASS；
  - 裸匿名 () 作 MERGE/CREATE 边端点 → R1（会 CREATE 匿名幽灵节点）。

已知盲区（lint 不覆盖，见事故文档「执行后回查」兜底）：
  - MATCH 绑定 0 行（id 打错）时 MERGE 边静默 0 行——结构 lint 管不了数据存在性；
  - 缺 ; 的换行分隔：lint 与 dashboard 一致视为单语句（Cypher 合法），非事故形态；
  - MATCH (l) CREATE (l)-[:T]->(sp:Spot {id:'已存在id'}) 这类 CREATE 变体重建：
    CREATE 语义自明，R1/R2 均不覆盖（产出模板已无此形态）。

── 轻量解析策略（正则非解析器；项目语句形态规整：内联值、单引号、;+换行分隔、禁嵌套 map）──

  1. mask(stmt)：字符串字面量内容与 // 行注释替换为等长空格（保位置；防注释里的
     pattern 示例与字符串内 (){};:- 干扰正则）；
  2. 边 pattern 链提取 (a)-[r:T]->(b)-[..]->(c)（finditer 天然处理链式）；
  3. 节点模式 \(([^()]*)\)+ 结构判形，不符节点形状的括号对忽略（WHERE 子句、
     count(*) 防误报）；落在边 span 内的为边端点，否则独立节点模式；
  4. 正向关键字游走定每个 pattern 的治理子句（ON CREATE/ON MATCH 先于 CREATE/MATCH
     识别，不污染归属）；
  5. R3 用字符串感知扫描（只感知字符串不感知注释——与 dashboard 正则视角一致）。

── CLI ──

  uv run python .claude/scripts/suggest_lint.py <建议.json> [--json]   # 退出码 0=全 PASS/SKIP，1=有 FAIL，2=用法/IO/JSON 错误
  uv run python .claude/scripts/suggest_lint.py --selftest             # 内置用例表自测（与 Dashboard tests/test_cypher_lint.py 同源语料）
"""

import json
import sys
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))  # game-builder 根
from gamebuilder.lint import (  # noqa: E402
    MSG_R1,
    MSG_R2,
    MSG_R3A,
    MSG_R3B,
    MSG_R4,
    MSG_R5,
    MSG_R6,
    MSG_R7,
    MSG_R8,
    RULE_R1,
    RULE_R2,
    RULE_R3A,
    RULE_R3B,
    RULE_R4,
    RULE_R5,
    RULE_R6,
    RULE_R7,
    RULE_R8,
    SPLIT_RE,
    SUBEVENT_TYPES,
    _CLAUSE_RE,
    _GOVERNING,
    _NODE_INNER_RE,
    _PATH_RE,
    _R5_RE,
    _R7_ENLIST_RE,
    _REL,
    _clause_walk,
    _created_standalone_labels,
    _created_subevent_vars,
    _governing_at,
    _label_of,
    _parse_node,
    _r6_check,
    _r7_enlisted,
    _r8_type_errors,
    _scan_semicolons,
    lint_cypher,
    lint_statement,
    mask,
    split_statements,
)  # noqa: F401  —— 规则实体；这里只剩建议文案 / 文档级 lint / CLI / 自测


def lint_item(item: dict, index: int) -> dict:
    """建议 JSON 单项：cypher 空/缺 → SKIP（通知/派单类）。"""
    cypher = (item or {}).get("cypher") or ""
    base = {"index": index, "check": (item or {}).get("check", ""),
            "source": (item or {}).get("source", "")}
    if not cypher.strip():
        base.update({"status": "SKIP", "statements": []})
        return base
    stmts = lint_cypher(cypher)
    base.update({
        "status": "FAIL" if any(s["status"] == "FAIL" for s in stmts) else "PASS",
        "statements": stmts,
    })
    return base


def lint_document(arr) -> dict:
    """顶层建议数组 → 结构化报告。顶层数组非法时抛 SystemExit(2)。"""
    if not isinstance(arr, list):
        raise SystemExit(2)
    items = [lint_item(it, i) for i, it in enumerate(arr)]
    n_viol = sum(len(s["violations"]) for it in items for s in it.get("statements", []))
    return {
        "ok": all(it["status"] != "FAIL" for it in items),
        "summary": {
            "items": len(items),
            "fail_items": sum(1 for it in items if it["status"] == "FAIL"),
            "statements": sum(len(it.get("statements", [])) for it in items),
            "violations": n_viol,
        },
        "items": items,
    }


# ── CLI ──

def _print_report(report: dict, path: str) -> None:
    for it in report["items"]:
        if it["status"] == "SKIP":
            continue
        for si, s in enumerate(it["statements"]):
            if s["status"] != "FAIL":
                continue
            for v in s["violations"]:
                print(f"[FAIL] 项#{it['index']} {it['check']} · 语句{si + 1} "
                      f"[{v['rule']}] {v['var'] or ''} — {v['at']}")
                print(f"       {v['message']}")
    sm = report["summary"]
    tail = "（--json 看全量）" if not report["ok"] else ""
    print(f"{sm['fail_items']}/{sm['items']} 项 FAIL，{sm['violations']} 处违规，"
          f"{sm['statements']} 条语句 {tail}")


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--selftest" in argv:
        return selftest()
    args = [a for a in argv if a != "--json"]
    as_json = "--json" in argv
    if len(args) != 1:
        print("用法：python suggest_lint.py <建议.json> [--json] | --selftest", file=sys.stderr)
        return 2
    path = Path(args[0])
    try:
        arr = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"错误：读取/解析 {path} 失败：{exc}", file=sys.stderr)
        return 2
    try:
        report = lint_document(arr)
    except SystemExit:
        print(f"错误：{path} 顶层必须是建议数组（list）", file=sys.stderr)
        return 2
    if as_json:
        report["file"] = path.name
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report(report, str(path))
    return 0 if report["ok"] else 1


# ── 自测（用例语料与 Dashboard tests/test_cypher_lint.py 同源；改语料双侧同改）──

# 事故形态一：Spot 占位节点 + 第二句引用前句悬空变量 sp（根因一）
INCIDENT_FORM1 = (
    "CREATE (sp:Spot {id:'SP1'}) SET sp.name='临江公园-观景台', sp.kind='zone', sp.status=0;\n"
    "MATCH (l:Location {id:'L1'}) MERGE (l)-[r:part_of]->(sp) ON CREATE SET r.sync=false;\n"
)
# 事故形态二：S2 单语句 MERGE 边内联锚定端点 scn/il（根因二）
INCIDENT_FORM2 = (
    "MATCH (e:Event {id:'E1'})\n"
    "MERGE (sub:SubEvent {id:'SUB1'})\n"
    "ON CREATE SET sub.title='清晨告白 · 开场', sub.start_time='07:00', sub.end_time='07:00', sub.description='寒暄'\n"
    "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
    "MERGE (sub)-[a:anchored_at]->(scn:Scene {id:'SCN1'}) ON CREATE SET a.sync=false\n"
    "MERGE (sub)-[ap:appears_as]->(il:IllusDesign {id:'IL1'}) ON CREATE SET ap.sync=false;\n"
)
# 事故文档「正确写法」全文（自包含语句）
CORRECT_STAGER = (
    "CREATE (sp:Spot {id:'SP2'}) SET sp.name='临江公园-观景台', sp.kind='zone', sp.status=0;\n"
    "MATCH (l:Location {id:'L2'}) MATCH (sp:Spot {id:'SP2'}) MERGE (l)-[r:part_of]->(sp) ON CREATE SET r.sync=false;\n"
    "MATCH (e:Event {id:'E2'}) MERGE (sub:SubEvent {id:'SUB2'})\n"
    "ON CREATE SET sub.title='清晨告白 · 开场', sub.start_time='07:00', sub.end_time='07:00', sub.type='normal', sub.description='寒暄'\n"
    "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
    "SET e.status = coalesce(e.status, 0);\n"
    "MATCH (sub:SubEvent {id:'SUB2'}) MATCH (scn:Scene {id:'SCN2'})\n"
    "MERGE (sub)-[a:anchored_at]->(scn) ON CREATE SET a.sync=false;\n"
    "MATCH (sub:SubEvent {id:'SUB2'}) MATCH (il:IllusDesign {id:'IL2'})\n"
    "MERGE (sub)-[ap:appears_as]->(il) ON CREATE SET ap.sync=false, ap.detail='继承：同父兄弟着装';\n"
)
# 新 SKILL.md 模板形态（含注释行——掩码后不干扰；S3 收尾 DETACH DELETE）
CORRECT_TEMPLATE = (
    "// Spot 占位——节点本体\n"
    "CREATE (sp:Spot {id:'SP3'}) SET sp.name='小酒馆-吧台区', sp.kind='zone', sp.status=0;\n"
    "// part_of 边\n"
    "MATCH (l:Location {id:'L3'}) MATCH (sp:Spot {id:'SP3'}) MERGE (l)-[r:part_of]->(sp) ON CREATE SET r.sync=false;\n"
    "// Info 知晓边\n"
    "MATCH (e:Event {id:'E3'})\n"
    "MERGE (sub:SubEvent {id:'SUB3'})\n"
    "ON CREATE SET sub.title='内心独白', sub.start_time='09:00', sub.end_time='09:00', sub.type='normal', sub.description='忐忑'\n"
    "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
    "SET e.status = coalesce(e.status, 0);\n"
    "MATCH (sub:SubEvent {id:'SUB3'}) MATCH (scn:Scene {id:'SCN3'})\n"
    "MERGE (sub)-[a:anchored_at]->(scn) ON CREATE SET a.sync=false;\n"
    "MATCH (ch:Character {id:'CH3'}) MATCH (f:Info {id:'FACT1'}) MERGE (ch)-[rv:knows]->(f);\n"
)
# event-ideator 形态：逗号多 MATCH、无标签 MATCH 端点
CORRECT_IDEATOR = (
    "MATCH (e:Event {id:'E4'}), (l:Location {id:'L4'}) MERGE (e)-[r:occurs_at]->(l) ON CREATE SET r.sync=false;\n"
    "MATCH (c:Character {id:'C4'}), (f:Info {id:'FACT2'}) MERGE (c)-[r2:knows]->(f) ON CREATE SET r2.sync=false;\n"
    "MATCH (n {id:'E4'}) SET n.condition='choice:CH1[0]';\n"
)
# R7 语料：建 SubEvent 的自包含语句，入管线那一句有 / 无 / 写错了对象
R7_WITHOUT_ENLIST = (
    "MATCH (e:Event {id:'EV7'}) MERGE (sub:SubEvent {id:'SUB7'})\n"
    "ON CREATE SET sub.title='隔壁桌凑近', sub.start_time='18:42:00', sub.end_time='18:42:00', sub.type='normal', sub.description='嗤笑出声'\n"
    "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true;\n"
)
R7_WITH_ENLIST = (
    "MATCH (e:Event {id:'EV7'}) MERGE (sub:SubEvent {id:'SUB7'})\n"
    "ON CREATE SET sub.title='隔壁桌凑近', sub.start_time='18:42:00', sub.end_time='18:42:00', sub.type='normal', sub.description='嗤笑出声'\n"
    "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
    "SET e.status = coalesce(e.status, 0);\n"
)
R7_WRONG_TARGET = (
    "MATCH (e:Event {id:'EV7'}) MERGE (sub:SubEvent {id:'SUB7'})\n"
    "ON CREATE SET sub.title='隔壁桌凑近', sub.start_time='18:42:00', sub.end_time='18:42:00', sub.type='normal', sub.description='嗤笑出声'\n"
    "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
    "SET sub.status = coalesce(sub.status, 0);\n"
)

SELFTEST_CASES = [
    # (名称, cypher, 期望 FAIL 的规则列表——list 保留重复，一个端点一处违规)
    ("incident_form1_dangling_var", INCIDENT_FORM1, [RULE_R1]),
    ("incident_form2_merge_unbound", INCIDENT_FORM2, [RULE_R2, RULE_R2, RULE_R7, RULE_R8]),
    ("correct_stager_pass", CORRECT_STAGER, []),
    ("correct_template_pass", CORRECT_TEMPLATE, []),
    ("ideator_forms_pass", CORRECT_IDEATOR, []),
    ("bare_merge_node_fail", "MERGE (n {id:'X1'}) SET n.name='x';\n", [RULE_R4]),
    ("match_set_pass", "MATCH (n {id:'X2'}) SET n.name='x';\n", []),
    ("with_clause_fail", "MATCH (n:Event {id:'X3'}) WITH n MERGE (m:Info {id:'X4'});\n", [RULE_R5]),
    ("semicolon_same_line_fail", "CREATE (a:X {id:'1'}); CREATE (b:Y {id:'2'});\n", [RULE_R3B]),
    ("semicolon_in_string_fail", "CREATE (a:X {id:'3'}) SET a.d='半角;分号';\n", [RULE_R3A]),
    # R6：建 IllusDesign 必须同时建锚点占位 + expands_to 挂边
    ("r6_illus_without_anchor_fail",
     "CREATE (idn:IllusDesign {id:'IL9'}) SET idn.status=0;\n"
     "MATCH (cs:CostumeStyle {id:'CS9'}) MATCH (idn:IllusDesign {id:'IL9'}) MERGE (cs)-[r:outfit_for]->(idn) ON CREATE SET r.sync=true;\n",
     [RULE_R6]),
    ("r6_illus_with_anchor_pass",
     "CREATE (idn:IllusDesign {id:'IL8'}) SET idn.status=0;\n"
     "CREATE (an:StandingIllustration {id:'AN8'}) SET an.variant_label='平静', an.static=1, an.status=0;\n"
     "MATCH (idn:IllusDesign {id:'IL8'}) MATCH (an:StandingIllustration {id:'AN8'}) MERGE (idn)-[r:expands_to]->(an) ON CREATE SET r.sync=true;\n",
     []),
    ("r6_reference_only_pass",
     "MATCH (sub:SubEvent {id:'SUB9'}) MATCH (il:IllusDesign {id:'IL7'}) MERGE (sub)-[ap:appears_as]->(il) ON CREATE SET ap.sync=false;\n",
     []),
    # R7：新建 SubEvent 必须同时让父事件入管线（SET 父事件.status = coalesce(父事件.status, 0)）
    ("r7_subevent_without_enlist_fail", R7_WITHOUT_ENLIST, [RULE_R7]),
    ("r7_subevent_with_enlist_pass", R7_WITH_ENLIST, []),
    ("r7_enlist_wrong_target_fail", R7_WRONG_TARGET, [RULE_R7]),
    ("r7_reference_only_pass",
     "MATCH (sub:SubEvent {id:'SUB9'}) MATCH (scn:Scene {id:'SCN7'}) MERGE (sub)-[a:anchored_at]->(scn) ON CREATE SET a.sync=false;\n",
     []),
    # R8：新建 SubEvent 必须同时写 type，且值在 normal/video/comic/narration 内（R7 语料都带 type='normal'，两条规则互不串扰）
    ("r8_without_type_fail",
     "MATCH (e:Event {id:'EV8'}) MERGE (sub:SubEvent {id:'SUB8'})\n"
     "ON CREATE SET sub.title='漫展vlog', sub.start_time='20:10:00', sub.end_time='20:20:00', sub.description='cos 亮相入场；展厅扫谷；主舞台合影'\n"
     "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
     "SET e.status = coalesce(e.status, 0);\n",
     [RULE_R8]),
    ("r8_bad_type_fail",
     "MATCH (e:Event {id:'EV8'}) MERGE (sub:SubEvent {id:'SUB8'})\n"
     "ON CREATE SET sub.title='漫展vlog', sub.start_time='20:10:00', sub.end_time='20:20:00', sub.type='cutscene', sub.description='cos 亮相入场；展厅扫谷；主舞台合影'\n"
     "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
     "SET e.status = coalesce(e.status, 0);\n",
     [RULE_R8]),
    ("r8_video_type_pass",
     "MATCH (e:Event {id:'EV8'}) MERGE (sub:SubEvent {id:'SUB8'})\n"
     "ON CREATE SET sub.title='漫展vlog', sub.start_time='20:10:00', sub.end_time='20:20:00', sub.type='video', sub.description='cos 亮相入场；展厅扫谷；主舞台合影'\n"
     "MERGE (e)-[r:refines]->(sub) ON CREATE SET r.sync=true\n"
     "SET e.status = coalesce(e.status, 0);\n",
     []),
    ("r8_reference_only_pass",
     "MATCH (sub:SubEvent {id:'SUB9'}) SET sub.type='normal';\n",
     []),
]


def selftest() -> int:
    ok = True
    for name, cypher, expected in SELFTEST_CASES:
        results = lint_cypher(cypher)
        got = sorted(v["rule"] for r in results for v in r["violations"])
        want = sorted(expected)
        if got != want:
            ok = False
            print(f"[SELFTEST-FAIL] {name}: 期望 {want}，实际 {got}")
            for r in results:
                for v in r["violations"]:
                    print(f"    [{v['rule']}] {v['var']} — {v['at']}")
        else:
            print(f"[SELFTEST-PASS] {name} ({len(results)} 语句)")
    # SKIP 与坏 JSON 行为
    if lint_item({"check": "I1", "cypher": ""}, 0)["status"] != "SKIP":
        ok = False
        print("[SELFTEST-FAIL] skip_empty_cypher")
    else:
        print("[SELFTEST-PASS] skip_empty_cypher")
    print("selftest:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

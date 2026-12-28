"""test_reject_repair.py — reject_repair.py 单测（范围分类纯逻辑 + CLI 的 lint 门与 scope 子命令，图库用假客户端）。

覆盖：子树内的节拍 / 事实 / 认知可改可加可删；别的节点只许当挂边端点；改 Event 身份字段 / 动子树外节点 / 新建禁建标签 /
没按 id 锚定 → 越界；入管线的 coalesce 写法放行；条目里混一条越界整条跳过；lint 没全 PASS 什么都不执行。
在 game-builder 根下跑：uv run python -m pytest .claude/scripts/test_reject_repair.py -q
"""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stdout

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reject_repair as rr  # noqa: E402

EV = "04f5d8ae3e800057"
SCOPE = {"event": EV, "sets": {"subs": {"S1", "S2"}, "infos": {"F1"}, "cogs": {"CG1"}},
         "exists": {EV, "S1", "S2", "S7", "F1", "CG1", "C1", "SC1", "EV2"}}


def _ok(stmt: str):
    ok, why = rr.classify_statement(stmt, SCOPE)
    return ok


def test_in_scope_statements():
    assert _ok(f"MATCH (s:SubEvent {{id:'S1'}}) SET s.description = '她先迟疑，再开口'")
    assert _ok(f"MATCH (s:SubEvent {{id:'S2'}}) DETACH DELETE s")
    assert _ok(f"MATCH (e:Event {{id:'{EV}'}}) MERGE (s:SubEvent {{id:'S9'}}) ON CREATE SET s.title='迟疑', s.type='normal' "
               f"SET e.status = coalesce(e.status, 0)")                      # 新节拍 + 入管线的幂等写法
    assert _ok(f"MATCH (f:Info {{id:'F1'}}) SET f.title = '她其实早就知道'")
    assert _ok(f"MERGE (f:Info {{id:'F9'}}) ON CREATE SET f.title='新事实', f.knowledge_level=2")   # 新事实随边一起建时用 MERGE
    assert _ok(f"MATCH (e:Event {{id:'{EV}'}}) MATCH (f:Info {{id:'F1'}}) MERGE (e)-[r:establishes]->(f) ON CREATE SET r.sync=false")
    assert _ok(f"MATCH (cg:Cognition {{id:'CG1'}}) SET cg.type = 'KNOWS'")
    assert _ok(f"MATCH (s:SubEvent {{id:'S1'}}) MATCH (sc:Scene {{id:'SC1'}}) MERGE (s)-[r:anchored_at]->(sc) ON CREATE SET r.sync=false")
    assert _ok(f"MATCH (c:Character {{id:'C1'}}) MATCH (e:Event {{id:'{EV}'}}) MERGE (c)-[r:involved]->(e) ON CREATE SET r.sync=false")
    assert _ok(f"MATCH (a:Event {{id:'{EV}'}}) MATCH (e:Event {{id:'EV2'}}) MERGE (a)-[r:leads_to]->(e) ON CREATE SET r.sync=false")
    # 沿关系从被驳事件走到的无 id 节点：可读可改（关系把它限定在这个事件名下）
    assert _ok(f"MATCH (e:Event {{id:'{EV}'}})-[:refines]->(s:SubEvent) WHERE s.title = '熟悉基地' SET s.description = '她先迟疑再开口'")
    assert _ok(f"MATCH (c:Character {{id:'C1'}})-[:involved]->(e:Event {{id:'{EV}'}}) SET e.ending_kind = 'BE'")   # 反向读端点


def test_out_of_scope_statements():
    def why(stmt: str) -> str:
        ok, w = rr.classify_statement(stmt, SCOPE)
        assert not ok, stmt
        return w
    assert "title" in why(f"MATCH (e:Event {{id:'{EV}'}}) SET e.title = '换了个事'")
    assert "condition" in why(f"MATCH (e:Event {{id:'{EV}'}}) SET e += {{condition: 'choice:X[1]'}}")
    assert "status" in why(f"MATCH (e:Event {{id:'{EV}'}}) SET e.status = 10")
    assert "别的事件" in why("MATCH (e2:Event {id:'EV2'}) SET e2.title = 'y'")
    assert "子树里" in why("MATCH (s:SubEvent {id:'S7'}) SET s.description = 'x'")      # 图上有、但不在这个事件名下
    assert "Character" in why("MATCH (c:Character {id:'C1'}) SET c.vibe = 'x'")        # 端点引用可以，改它不行
    assert "Scene" in why("MATCH (sc:Scene {id:'SC1'}) SET sc.name = 'x'")
    assert "别的事件" in why("MERGE (e:Event {id:'EVNEW'}) ON CREATE SET e.title='新事件'")     # 新事件也不归返修（MERGE 就是在写它）
    assert "没按 id 锚定" in why("MATCH (s:SubEvent {title:'迟疑'}) SET s.description = 'x'")
    assert "范围判不了" in why(f"MATCH (e:Event {{id:'{EV}'}}), (s:SubEvent) SET s.description = 'x'")        # 逗号分开的裸模式：会改到全图的拍
    assert "范围判不了" in why("MATCH (c:Character {id:'C1'})-[:has_costume]->(k:CostumeStyle) SET k.vibe = 'x'")   # 没锚定被驳事件就沿关系改
    assert "不是用 MERGE" in why(f"MATCH (e:Event {{id:'{EV}'}}) MATCH (s:SubEvent {{id:'S404'}}) SET s.description = 'x'")  # 不存在的 id 被 MATCH
    assert "不在返修范围" in why(f"MATCH (l:LineAudio {{id:'L1'}}) SET l.text = 'x'")


def test_classify_document_lets_later_statements_reference_nodes_created_earlier():
    arr = [{"check": "S2_new", "cypher": f"MATCH (e:Event {{id:'{EV}'}}) MERGE (s:SubEvent {{id:'S9'}}) ON CREATE SET s.title='迟疑', s.type='normal' "
                                       f"SET e.status = coalesce(e.status, 0);\nMATCH (e:Event {{id:'{EV}'}}) MATCH (s:SubEvent {{id:'S9'}}) MERGE (e)-[r:refines]->(s) ON CREATE SET r.sync=true;"}]
    out = rr.classify_document(arr, SCOPE)
    assert out["skipped"] == [] and len(out["applied"]) == 1 and len(out["applied"][0]["statements"]) == 2
    # 被跳过的条目新建的节点不算「已建」：后面条目 MATCH 它仍然越界
    arr2 = [{"check": "bad", "cypher": f"MATCH (e:Event {{id:'{EV}'}}) MERGE (s:SubEvent {{id:'S9'}}) ON CREATE SET s.title='迟疑', s.type='normal' SET e.status = coalesce(e.status, 0); MATCH (c:Character {{id:'C1'}}) SET c.vibe='x';"},
            {"check": "edge", "cypher": f"MATCH (e:Event {{id:'{EV}'}}) MATCH (s:SubEvent {{id:'S9'}}) MERGE (e)-[r:refines]->(s) ON CREATE SET r.sync=true;"}]
    out2 = rr.classify_document(arr2, SCOPE)
    assert [r["index"] for r in out2["skipped"]] == [0, 1] and "不是用 MERGE" in out2["skipped"][1]["why"]


def test_classify_document_skips_whole_item_when_one_statement_is_out():
    arr = [
        {"check": "R1", "cypher": f"MATCH (s:SubEvent {{id:'S1'}}) SET s.description = 'a';\nMATCH (c:Character {{id:'C1'}}) SET c.vibe = 'b';"},
        {"check": "R2", "cypher": f"MATCH (s:SubEvent {{id:'S2'}}) SET s.description = 'c';"},
        {"check": "N1", "reason": "通知类，没有语句"},
    ]
    out = rr.classify_document(arr, SCOPE)
    assert [r["index"] for r in out["applied"]] == [1] and len(out["applied"][0]["statements"]) == 1
    assert [r["index"] for r in out["skipped"]] == [0] and "Character" in out["skipped"][0]["why"]


def _doc() -> list:
    return [
        {"check": "S2_update", "title": "改第二拍", "cypher": f"MATCH (s:SubView {{id:'S1'}}) SET s.description = 'a';"},
    ]


class FakeClient:
    """假图库：按查询文本回子树 / 计数；记下事务执行过的语句。"""

    def __init__(self, scope: dict):
        self.scope, self.txns = scope, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, cypher, parameters=None):
        if "collect(s.id) AS ids" in cypher:
            return [{"ids": sorted(self.scope["sets"]["subs"])}]
        if "collect(i.id) AS ids" in cypher:
            return [{"ids": sorted(self.scope["sets"]["infos"])}]
        if "collect(c.id) AS ids" in cypher:
            return [{"ids": sorted(self.scope["sets"]["cogs"])}]
        if "WHERE n.id IN $ids" in cypher:
            return [{"ids": sorted(set(parameters["ids"]) & self.scope["exists"])}]
        if "count(s) AS c" in cypher:
            return [{"c": len(self.scope["sets"]["subs"])}]
        if "count(i) AS c" in cypher:
            return [{"c": len(self.scope["sets"]["infos"])}]
        if "count(c) AS c" in cypher:
            return [{"c": len(self.scope["sets"]["cogs"])}]
        raise AssertionError(cypher)

    def run_in_transaction(self, cypher_list):
        self.txns.append(list(cypher_list))
        self.scope["sets"]["subs"].add("S9")
        return []


DOC = [
    {"check": "S2_update", "title": "改第二拍", "cypher": "MATCH (s:SubEvent {id:'S2'}) SET s.description = '她先迟疑，再开口';"},
    {"check": "S2_new", "title": "补一拍",
     "cypher": f"MATCH (e:Event {{id:'{EV}'}}) MERGE (s:SubEvent {{id:'S9'}}) ON CREATE SET s.title='迟疑', s.type='normal' "
               f"SET e.status = coalesce(e.status, 0);"},
    {"check": "I3_bad", "title": "越界：改角色", "cypher": "MATCH (c:Character {id:'C1'}) SET c.vibe = 'x';"},
]


def test_cli_scope_and_apply_with_fake_graph(monkeypatch, tmp_path):
    import cypher_exec
    client = FakeClient(SCOPE)
    monkeypatch.setattr(cypher_exec, "Neo4jClient", lambda *a, **k: client)
    path = tmp_path / "2026-12-24_返修_建议.json"
    path.write_text(json.dumps(DOC, ensure_ascii=False), encoding="utf-8")

    out = io.StringIO()
    with redirect_stdout(out):
        code = rr.main(["scope", "--event", EV, str(path)])
    res = json.loads(out.getvalue())
    assert code == 0 and res["ok"] and res["applied"] == 2 and res["skipped"] == 1
    assert res["skipped_why"] == [{"index": 2, "check": "I3_bad", "why": "改了 Character C1（返修只许把它当挂边的端点引用）"}]
    assert client.txns == [] and not (tmp_path / "2026-12-24_返修_建议.applied.json").exists()    # scope 只读

    out = io.StringIO()
    with redirect_stdout(out):
        code = rr.main(["apply", "--event", EV, str(path)])
    res = json.loads(out.getvalue())
    assert code == 0 and res["applied"] == 2 and res["counts_before"] == {"subs": 2, "infos": 1, "cogs": 1}
    assert res["counts_after"]["subs"] == 3 and res["applied_json"].endswith("/2026-12-24_返修_建议.applied.json")
    assert len(client.txns) == 1 and len(client.txns[0]) == 2 and all("Character" not in s for s in client.txns[0])
    rec = json.loads((tmp_path / "2026-12-24_返修_建议.applied.json").read_text(encoding="utf-8"))
    assert [a["check"] for a in rec["applied"]] == ["S2_update", "S2_new"] and rec["skipped"][0]["check"] == "I3_bad"
    assert rec["event"] == EV and rec["counts_after"] == {"subs": 3, "infos": 1, "cogs": 1}


def test_cli_refuses_to_touch_anything_when_lint_fails(monkeypatch, tmp_path):
    import cypher_exec
    client = FakeClient(SCOPE)
    monkeypatch.setattr(cypher_exec, "Neo4jClient", lambda *a, **k: client)
    bad = tmp_path / "bad_建议.json"
    bad.write_text(json.dumps([{"check": "X", "cypher": "MATCH (s:SubEvent {id:'S1'}) SET s.description = 'a;b';"}]), encoding="utf-8")
    out = io.StringIO()
    with redirect_stdout(out):
        code = rr.main(["apply", "--event", EV, str(bad)])
    res = json.loads(out.getvalue())
    assert code == 3 and res["ok"] is False and "lint" in res["error"] and client.txns == []


def test_cli_usage_and_bad_file(tmp_path):
    out = io.StringIO()
    with redirect_stdout(out):
        assert rr.main(["apply"]) == 2
    out = io.StringIO()
    with redirect_stdout(out):
        assert rr.main(["apply", "--event", EV, str(tmp_path / "nope.json")]) == 2
    out = io.StringIO()
    with redirect_stdout(out):
        assert rr.main(["scope", "--event", EV, str(tmp_path / "obj.json")]) == 2

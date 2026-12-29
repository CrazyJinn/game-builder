"""test_ink_script.py — 台词.ink 定稿行 vs 图行的对齐 / 定序 / 写图语句（gamebuilder/ink_script，纯函数）。

锁三件事：对齐语义（签名 = op+who+text；update 沿用 id/order；create 中点 order；delete 列清理清单不删）、
-1 恢复由 wav_exists 判定、external 查询与主线同一条。script_splitter 与 dashboard 的 script_sync 都是它的壳。
"""
from __future__ import annotations

from gamebuilder import ink_script as ks


def _row(op, who, text, **extra):
    return {"op": op, "who": who, "text": text, **extra}


def _graph(i, op, who, text, order, **extra):
    return {"id": i, "op": op, "who": who, "text": text, "ord": order, "status": 11, **extra}


IDS = iter(["n1", "n2", "n3"])


def _new_id():
    return next(IDS)


def test_align_keep_insert_delete_and_replace_pairing():
    # 插入：图 [a, b]，定稿 [a, 新, b] → create 中点；hide 不产行入图
    graph = [_graph("a", "say", "甲", "一", 1000), _graph("b", "say", "乙", "二", 2000)]
    script = [_row("say", "甲", "一"), _row("say", "丙", "新"), _row("say", "乙", "二")]
    plan = ks.align(script + [_row("hide", "", "")], graph)
    assert [p["graph"]["id"] for p in plan["keep"]] == ["a", "b"]
    assert [p["md"]["text"] for p in plan["create"]] == ["新"] and not plan["update"] and not plan["delete"]
    # 删除：图 [a, b, c]，定稿 [a, b] → delete c
    graph3 = graph + [_graph("c", "narrate", "", "三", 3000)]
    plan3 = ks.align(script[:1] + script[2:], graph3)
    assert [p["graph"]["id"] for p in plan3["delete"]] == ["c"]
    # replace 块按位置配对：图 [a, b, c]，定稿 [a, 二改, 三改] → update b, c（签名不同即 replace）
    plan4 = ks.align([script[0], _row("say", "乙", "二改"), _row("narrate", "", "三改")], graph3)
    assert [p["graph"]["id"] for p in plan4["update"]] == ["b", "c"] and not plan4["create"] and not plan4["delete"]


def test_assign_orders_midpoint_and_reorder():
    global IDS
    graph = [_graph("a", "say", "甲", "一", 1000), _graph("b", "say", "乙", "二", 2000)]
    script = [_row("say", "甲", "一"), _row("say", "丙", "新"), _row("say", "丁", "新二"), _row("say", "乙", "二")]
    IDS = iter(["n1", "n2"])
    plan = ks.align(script, graph)
    seq, reordered = ks.assign_orders(script, plan, _new_id)
    assert not reordered
    assert [(s["id"], s["action"], s["order"]) for s in seq] == [("a", "keep", 1000), ("n1", "create", 1333), ("n2", "create", 1666), ("b", "keep", 2000)]
    # 旧行缺 order → 全节重排
    graph2 = [{**g, "ord": None} for g in graph]
    ids2 = iter(["x1", "x2"])                                 # 发号器不能重复：safe_id 会一直重取
    seq2, reordered2 = ks.assign_orders(script, ks.align(script, graph2), lambda: next(ids2))
    assert reordered2 and [s["order"] for s in seq2] == [1000, 2000, 3000, 4000]


def test_build_actions_statements_purge_list_and_restore():
    graph = [_graph("a", "say", "甲", "一", 1000), _graph("b", "say", "乙", "二", 2000),
             _graph("c", "say", "丙", "三", 3000, status=-1, voice_key="k3", text_sha1=ks.text_sha1("三")),
             _graph("d", "narrate", "", "四", 4000)]
    script = [_row("say", "甲", "一"), _row("say", "乙", "二改"), _row("say", "丙", "三")]
    plan = ks.align(script, graph)
    IDS = iter([])
    seq, _ = ks.assign_orders(script, plan, _new_id)
    seen = []
    stmts, rep = ks.build_actions(seq, plan, "S1",
                                  audio_files=lambda g: seen.append(g["id"]) or ["/tmp/x.wav"],
                                  wav_exists=lambda mp, k, b: True)
    assert seen == ["d"]                                  # 只有删行才问音频产物
    assert rep["purge_files"] == ["/tmp/x.wav"]           # 只列不删
    assert "purged" not in rep and "would_purge" not in rep
    assert rep["counts"] == {"kept": 2, "created": 0, "updated": 1, "deleted": 1, "restored": 1}   # a、c 未变；b 改；d 删；c 从 -1 恢复
    assert rep["restored"] == [{"id": "c", "to": 10}]      # 母带在 → 10
    joined = "\n".join(stmts)
    assert "MATCH (l:LineAudio {id:'d'}) DETACH DELETE l;" in joined
    assert "MATCH (l:LineAudio {id:'b'}) SET l.op='say', l.who='乙', l.pos=null" in joined and "l.status=0" in joined
    assert "SET l.status=10;" in joined
    # 没给 wav_exists：恢复一律 0
    stmts2, rep2 = ks.build_actions(seq, plan, "S1")
    assert rep2["restored"] == [{"id": "c", "to": 0}] and "purge_files" not in rep2
    assert ks.order_statements(seq, "S1", False) == []


def test_external_options_cypher_shared():
    assert "$sec" in ks.external_options_cypher("$sec") and "LIMIT 2000" in ks.external_options_cypher("$sec")


def test_audio_path_rules(tmp_path):
    assert ks.split_voice_key("甲-ch01-b1-r1") == ("甲", "ch01", "b1", "r1")
    assert ks.split_voice_key("047e85bdc4000002") is None
    assert ks.legacy_voice_master_path("/A", "甲-ch01-b1-r1").as_posix().endswith("15_声音/ch01/b1/甲-ch01-b1-r1.wav")
    # 母带按规则派生：15_声音/<*>/<block>/<key>.wav
    (tmp_path / "15_声音" / "ch02" / "blk" ).mkdir(parents=True)
    (tmp_path / "15_声音" / "ch02" / "blk" / "k1.wav").write_bytes(b"")
    assert ks.wav_exists(tmp_path, None, "k1", "blk")
    assert not ks.wav_exists(tmp_path, None, "k2", "blk")
    assert ks.line_audio_files(tmp_path, {"voice_key": "k1", "scene_block_id": "blk"}) == [tmp_path / "15_声音" / "ch02" / "blk" / "k1.wav"]

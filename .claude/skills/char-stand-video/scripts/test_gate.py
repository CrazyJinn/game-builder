"""graph.py / batch_run.py 的角色等级门离线单测（不碰图数据库、不碰 ComfyUI）。

门只有一条：立绘动画只给 P0 / P1 的角色出，未评级按 P2。它只管「生成」——
show 把不出的立绘摘出清单、create 不给它们建节点、redo 不把它们的视频置回 -1、批跑开跑时再筛一遍；
fetch_clips 自己不过滤（下游 standing-video-finish 也要取到任何等级的段）。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch_run  # noqa: E402
import graph  # noqa: E402


def _clip(stand, prio, video=None, v_status=None, status=11):
    """fetch_clips 的条目形态（只列这几条命令会读到的键）。prio='缺' 模拟改动前出的旧清单：没有 prio 键。"""
    c = {
        "stand": stand, "key": "key_" + stand, "who": "旧角色" if prio == "缺" else "角色" + (prio or "未评级"),
        "variant": "平静",
        "status": status, "video": video, "v_status": v_status, "v_frames": None, "out_dir": None,
        "illus_hexid": "illus_" + stand, "costume_dir": None, "anchor": None, "anchor_status": None,
        "anchor_exists": False, "static_exists": True,
    }
    if prio != "缺":
        c["prio"] = prio
    return c


def _forbidden(*_a, **_k):
    raise AssertionError("这一步不该碰图")


def _write_plan(tmp_path, clips, excluded=None):
    path = tmp_path / "plan.json"
    plan = {"scope": "test", "clips": clips}
    if excluded is not None:
        plan["excluded"] = excluded
    path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return str(path)


def test_video_allowed_table():
    for prio in ("P0", "P1"):
        assert graph.video_allowed(prio), prio
    for prio in ("P2", "P3", "P4", "P5", None, ""):
        assert not graph.video_allowed(prio), prio
    assert graph.VIDEO_PRIORITIES == ("P0", "P1")


def test_gate_reason():
    assert "P2" in graph.gate_reason({"prio": "P2"})
    assert "未评级" in graph.gate_reason({"prio": None})        # 查到了角色但没有 priority
    assert "重跑 graph.py show" in graph.gate_reason({})          # 旧清单


def test_show_splits_mixed_list(tmp_path, monkeypatch, capsys):
    p0, p2 = _clip("S1", "P0"), _clip("S2", "P2", video="V2", v_status=-1)
    monkeypatch.setattr(graph, "resolve_ids", lambda ids, root: (["S1", "S2"], {}))
    monkeypatch.setattr(graph, "fetch_clips", lambda stands, source, root: ([p0, p2], []))
    args = argparse.Namespace(ids="S1,S2", plan=str(tmp_path / "plan.json"), json=False, root=None)

    assert graph.cmd_show(args, str(tmp_path)) == 0

    plan = json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))
    assert [c["stand"] for c in plan["clips"]] == ["S1"]            # P2 的立绘不进清单
    assert [e["stand"] for e in plan["excluded"]] == ["S2"]         # 摘掉的记在 excluded 键
    assert set(plan["excluded"][0]) == set(graph.EXCLUDED_FIELDS)
    assert plan["excluded"][0]["video"] == "V2"                    # 已有的视频带着记，转述时看得见
    out = capsys.readouterr().out
    assert "已排除 1 段" in out and "角色P2（P2）1 段" in out and "cypher_exec.py" in out


def test_create_only_gated_builds_nothing(tmp_path, monkeypatch, capsys):
    plan_path = _write_plan(tmp_path, [_clip("S2", "P2"), _clip("S9", None)])
    monkeypatch.setattr(graph.common, "new_ids", _forbidden)
    monkeypatch.setattr(graph.common, "cypher_multi", _forbidden)
    monkeypatch.setattr(graph.common, "cypher", _forbidden)
    args = argparse.Namespace(plan=plan_path, root=None)

    assert graph.cmd_create(args, str(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "没有要新建的视频节点" in out and "跳过 角色P2" in out and "未评级" in out
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    assert plan["clips"] == [] and [e["stand"] for e in plan["excluded"]] == ["S2", "S9"]


def test_create_mixed_list_builds_only_qualifying(tmp_path, monkeypatch, capsys):
    """混合清单：一张要新建的 P0 立绘、一张 P2 立绘、一张已有视频（被驳回 -1）的 P0 立绘。
    只给第一张建节点；读回只认本次新建的——清单里原有的视频不该把「读回不对」触发出来。"""
    new, gated, existing = _clip("S1", "P0"), _clip("S2", "P2"), _clip("S3", "P0", video="V3", v_status=-1)
    plan_path = _write_plan(tmp_path, [new, gated, existing])
    ran = {"multi": []}

    def fake_multi(stmts, root):
        ran["multi"].append(list(stmts))

    monkeypatch.setattr(graph.common, "new_ids", lambda n, root: ["N1"][:n])
    monkeypatch.setattr(graph.common, "cypher_multi", fake_multi)
    monkeypatch.setattr(graph.common, "cypher", lambda cy, root: [{"n": 1}])
    monkeypatch.setattr(graph, "fetch_clips", lambda stands, source, root: (
        [_clip("S1", "P0", video="N1", v_status=0), _clip("S3", "P0", video="V3", v_status=-1)], []))
    args = argparse.Namespace(plan=plan_path, root=None)

    assert graph.cmd_create(args, str(tmp_path)) == 0

    assert len(ran["multi"]) == 1 and len(ran["multi"][0]) == 2
    assert all("S1" in s or "N1" in s for s in ran["multi"][0])    # 语句里只有要新建的那一张
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    assert [c["stand"] for c in plan["clips"]] == ["S1", "S3"]      # 刷新后的清单里没有 P2 的立绘
    assert [e["stand"] for e in plan["excluded"]] == ["S2"]
    assert "读回不对" not in capsys.readouterr().out


def test_create_refuses_stale_plan(tmp_path, monkeypatch, capsys):
    plan_path = _write_plan(tmp_path, [_clip("S1", "缺", video=None)])   # 没有 prio 键
    monkeypatch.setattr(graph.common, "new_ids", _forbidden)
    monkeypatch.setattr(graph.common, "cypher_multi", _forbidden)
    monkeypatch.setattr(graph, "fetch_clips", _forbidden)
    args = argparse.Namespace(plan=plan_path, root=None)

    assert graph.cmd_create(args, str(tmp_path)) == 0
    assert "重跑 graph.py show" in capsys.readouterr().out


def test_redo_refuses_non_qualifying(tmp_path, monkeypatch, capsys):
    rows = [{"id": "V_P2", "status": 11}, {"id": "V_P0", "status": 11}, {"id": "V_X", "status": 10},
            {"id": "V_0", "status": 0}]
    ran = {"multi": []}
    monkeypatch.setattr(graph, "_video_status", lambda ids, root: rows)
    monkeypatch.setattr(graph, "resolve_ids", lambda ids, root: (["S2", "S1", "SX", "S0"], {}))
    monkeypatch.setattr(graph, "fetch_clips", lambda stands, source, root: (
        [_clip("S2", "P2", video="V_P2", v_status=11), _clip("S1", "P0", video="V_P0", v_status=11)], []))
    monkeypatch.setattr(graph.common, "cypher_multi", lambda stmts, root: ran["multi"].append(list(stmts)))
    args = argparse.Namespace(ids="V_P2,V_P0,V_X,V_0", root=None)

    assert graph.cmd_redo(args, str(tmp_path)) == 0

    assert len(ran["multi"]) == 1 and len(ran["multi"][0]) == 1 and "V_P0" in ran["multi"][0][0]
    out = capsys.readouterr().out
    assert "拒绝 V_P2" in out and "拒绝 V_X" in out and "查不到它所属的角色" in out
    assert "已置回 -1 的 1 个: V_P0" in out


def _run_args(plan_path):
    return argparse.Namespace(plan=plan_path, work=None, outfits=None, only=None, end_only=None, no_graph=False, anchor=None)


def test_batch_run_skips_gated(tmp_path, monkeypatch, capsys):
    """清单里只有不出的段：开跑即「没有要做的段」，在碰任何工作目录、服务之前就返回。"""
    plan_path = _write_plan(tmp_path, [_clip("S2", "P2", video="V2", v_status=-1)])
    monkeypatch.setattr(graph, "fetch_clips", lambda stands, source, root: (
        [_clip("S2", "P2", video="V2", v_status=-1)], []))
    monkeypatch.setattr(batch_run, "run_one", _forbidden)

    assert batch_run.cmd_run(_run_args(plan_path), str(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "跳过 角色P2 平静：角色优先级 P2" in out and "没有要做的段" in out


def test_batch_run_skips_stale_plan(tmp_path, monkeypatch, capsys):
    plan_path = _write_plan(tmp_path, [_clip("S1", "缺", video="V1", v_status=-1)])
    monkeypatch.setattr(graph, "fetch_clips", lambda stands, source, root: ([], []))   # 重读图也没取回
    monkeypatch.setattr(batch_run, "run_one", _forbidden)

    assert batch_run.cmd_run(_run_args(plan_path), str(tmp_path)) == 0
    assert "重跑 graph.py show" in capsys.readouterr().out


@pytest.mark.parametrize("prio", ["P0", "P1"])
def test_gate_clips_keeps_qualifying(prio):
    keep, out = graph.gate_clips([_clip("S1", prio), _clip("S2", "P2")])
    assert [c["stand"] for c in keep] == ["S1"] and [e["stand"] for e in out] == ["S2"]

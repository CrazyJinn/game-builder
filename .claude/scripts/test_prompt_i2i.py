"""test_prompt_i2i.py — prompt_i2i.py 单测（纯逻辑，不进 Blender、不连图库）。

覆盖：软装句按机位在室内还是室外选那一句、环境变量关掉；写提示词时两句各归各的机位。
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prompt_i2i as P  # noqa: E402
from blend_rules import work_dir  # noqa: E402


def test_decor_line_by_scene_kind(monkeypatch):
    monkeypatch.delenv("SCENE_BG_DECOR", raising=False)
    assert P.decor_line() == P.DECOR and P.decor_line(False) == P.DECOR
    assert P.decor_line(True) == P.DECOR_OPEN
    assert "墙面" not in P.DECOR_OPEN and "天花" not in P.DECOR_OPEN          # 室外没有墙面和天花
    assert all(w in P.DECOR_OPEN for w in ("地面", "越远越淡", "空着"))
    monkeypatch.setenv("SCENE_BG_DECOR", "0")
    assert P.decor_line() == "" and P.decor_line(True) == ""


def test_write_prompts_uses_outdoor_decor_for_open_cameras(tmp_path, monkeypatch):
    """读数里 info.open 的机位写室外那一句，其余写室内那一句；数据根指到别处时不看图层的保护状态。"""
    monkeypatch.delenv("SCENE_BG_DECOR", raising=False)
    loc, root = "abc", (tmp_path / "07_场景美术").resolve()
    work = work_dir(loc, root)
    work.mkdir(parents=True)
    facts = {"in": {"spot_id": "s1", "tod": "夜晚", "vibe": "v1", "layer_status": 0},
             "out": {"spot_id": "s1", "tod": "清晨", "vibe": "v2", "deco": "d2", "layer_status": 0}}
    (work / f"{loc}.scenes.json").write_text(json.dumps(facts), encoding="utf-8")
    (work / "check.json").write_text(json.dumps({"scenes": [
        {"scene_id": "in", "info": {"open": False, "items": []}},
        {"scene_id": "out", "info": {"open": True, "items": []}}]}), encoding="utf-8")
    out = P.write_prompts(loc, root=root, work=work)
    assert len(out) == 2
    a = (root / loc / "s1" / "in" / "background" / "prompt.md").read_text(encoding="utf-8")
    b = (root / loc / "s1" / "out" / "background" / "prompt.md").read_text(encoding="utf-8")
    assert P.DECOR.strip() in a and P.DECOR_OPEN.strip() not in a
    assert P.DECOR_OPEN.strip() in b and P.DECOR not in b
    assert "时段：夜晚。氛围：v1。" in a and "陈设：" not in a
    assert "时段：清晨。氛围：v2。" in b and "陈设：d2。" in b

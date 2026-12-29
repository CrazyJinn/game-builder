"""test_skill_scripts_import.py — 改成壳的 skill 脚本要真能 import：script_splitter（ink_script 壳）、portrait_binder、
voice_bundler、char-stand-video graph.py。锁两件事：壳里保留的名字（_run_cypher 等）一个不少；从 Schema 派生的常量取得到。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL_SCRIPTS = [
    ROOT / ".claude/skills/section-voice-publisher/scripts",
    ROOT / ".claude/skills/char-stand-video/scripts",
]


def _load(name: str):
    for d in SKILL_SCRIPTS:
        sys.path.insert(0, str(d))
    f = Path(spec_file(name))
    spec = importlib.util.spec_from_file_location(name, f)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def spec_file(name: str) -> str:
    for d in SKILL_SCRIPTS:
        if (d / f"{name}.py").is_file():
            return str(d / f"{name}.py")
    raise FileNotFoundError(name)


def test_script_splitter_shell_keeps_its_names():
    sp = _load("script_splitter")
    for n in ("_run_cypher", "_run_cypher_multi", "text_sha1", "_q", "_sig", "align", "assign_orders",
              "build_actions", "_order_statements", "section_external", "external_options_cypher", "external_stitches"):
        assert callable(getattr(sp, n)), n


def test_derived_constants_from_schema():
    assert _load("graph").VIDEO_PRIORITIES == ("P0", "P1")
    assert _load("portrait_binder").VARIANT_CAP == {"P0": 15, "P1": 10, "P2": 7, "P3": 2, "P4": 1, "P5": 0}
    vb = _load("voice_bundler")
    assert vb.voice_master_path("/A", "甲-ch01-b1-r1").name == "甲-ch01-b1-r1.wav"

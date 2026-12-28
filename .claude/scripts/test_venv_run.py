"""test_venv_run.py — venv_run.py 单测：独立环境解释器的定位与转发（不跑真脚本）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import venv_run  # noqa: E402


def _mk(root: Path, rel: str) -> Path:
    p = root / "env" / ".venv-qwen" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    return p


def test_finds_windows_layout(tmp_path):
    want = _mk(tmp_path, "Scripts/python.exe")
    assert venv_run.python_of("qwen", tmp_path) == want


def test_finds_posix_layout(tmp_path):
    want = _mk(tmp_path, "bin/python")
    assert venv_run.python_of("qwen", tmp_path) == want


def test_prefers_windows_layout(tmp_path):
    _mk(tmp_path, "bin/python")
    want = _mk(tmp_path, "Scripts/python.exe")
    assert venv_run.python_of("qwen", tmp_path) == want


def test_missing_env_exits_with_a_hint(tmp_path):
    with pytest.raises(SystemExit) as exc:
        venv_run.python_of("audiofly", tmp_path)
    assert "15_声音/requirements/audiofly.txt" in str(exc.value)


def test_runs_the_target_with_the_env_python(tmp_path, monkeypatch):
    want = _mk(tmp_path, "Scripts/python.exe")
    seen = {}

    def fake_call(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr(venv_run.paths, "asset_root", lambda: tmp_path)
    monkeypatch.setattr(venv_run.subprocess, "call", fake_call)
    rc = venv_run.main(["qwen", "-m", "pkg.mod", "--x", "a b"])
    assert rc == 7
    assert seen["argv"] == [str(want), "-m", "pkg.mod", "--x", "a b"]


def test_no_args_prints_usage(monkeypatch, capsys):
    monkeypatch.setattr(venv_run.paths, "asset_root", lambda: (_ for _ in ()).throw(AssertionError("不该解析 asset_root")))
    assert venv_run.main([]) == 2
    assert "venv_run" in capsys.readouterr().out

"""test_cypher_exec_rows.py — cypher_exec 的连接参数来源、skill 脚本逐条只读查询的进程内复用连接（run_rows）与各壳的回退，
图库与配置文件都是假的。

覆盖：连接参数的优先级（显式参数 > 环境变量 > settings.json > 默认值），空的环境变量不算给，配置读不成也不挡靠环境变量连的用法；
run_rows 的返回与 CLI --json 的输出同形；一个进程只建一次连接、退出时关闭；查询失败包成 RuntimeError；
六个查图壳（script_splitter / voice_bundler / standing_anchor / char-stand-video 的 common / neighborhood / preflight）
有驱动时走进程内连接，当前解释器缺 neo4j 包时回退到子进程调 cypher_exec.py。
在 game-builder 根下跑：uv run python -m pytest .claude/scripts/test_cypher_exec_rows.py -q
"""

from __future__ import annotations

import importlib
import io
import json
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))
import cypher_exec  # noqa: E402
from gamebuilder import graph, paths  # noqa: E402

CFG = {"neo4j_uri": "bolt://cfg:7687", "neo4j_user": "cfg_user", "neo4j_password": "cfg_pw"}

ROWS = [
    {"id": "053b70276d800000", "name": "王昊训练赛迟到", "status": 10, "flag": True, "note": None,
     "tags": ["a", "b"], "ratio": 0.5, "map": {"k": [1, 2, None]}},
    {"id": "x", "name": "", "status": None, "flag": False, "note": "汉字与 emoji 😀", "tags": [], "ratio": -0.25,
     "map": {}},
]


class _Client:
    """假连接：run 返回预置的行或抛预置的异常，记下收到的语句与关闭次数。"""

    def __init__(self, rows=None, error=None):
        self.rows, self.error, self.seen, self.closed, self.connected = rows, error, [], 0, 0

    def connect(self):
        self.connected += 1
        return self

    def close(self):
        self.closed += 1

    def run(self, cypher):
        self.seen.append(cypher)
        if self.error is not None:
            raise self.error
        return self.rows


def _use(monkeypatch, client):
    monkeypatch.setattr(cypher_exec, "_SHARED", client)


# ── 连接参数的来源 ─────────────────────────────────────────────────────────

def _config(monkeypatch, tmp_path, settings=CFG, broken=False):
    """清掉 NEO4J_* 环境变量；配置文件的位置指到一个存在的空文件，读到什么（或读不成）由假的 load_settings 给。"""
    for k in ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    fake = tmp_path / "settings.json"
    fake.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths, "SETTINGS_FILE", fake)

    def load(path):
        if broken:
            raise ValueError("settings.json 不是合法 JSON")
        return dict(settings)

    monkeypatch.setattr(graph, "_load_settings", load)


def test_connection_args_default_to_settings_then_builtin_defaults(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, {"neo4j_user": "cfg_user"})
    c = cypher_exec.Neo4jClient()
    assert (c.uri, c.user, c.password) == ("bolt://localhost:7687", "cfg_user", None)    # 配置没写的退回默认；密码没有默认


def test_connection_args_env_over_settings_and_flags_over_env(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path)
    assert cypher_exec.resolve_connection() == ("bolt://cfg:7687", "cfg_user", "cfg_pw")
    monkeypatch.setenv("NEO4J_URI", "bolt://env:7687")
    assert cypher_exec.resolve_connection() == ("bolt://env:7687", "cfg_user", "cfg_pw")     # 三项各算各的
    monkeypatch.setenv("NEO4J_USER", "env_user")
    monkeypatch.setenv("NEO4J_PASSWORD", "env_pw")
    assert cypher_exec.resolve_connection() == ("bolt://env:7687", "env_user", "env_pw")
    assert cypher_exec.resolve_connection("bolt://arg:7687", "arg_user", "arg_pw") == ("bolt://arg:7687", "arg_user", "arg_pw")
    assert cypher_exec.resolve_connection(uri="bolt://arg:7687") == ("bolt://arg:7687", "env_user", "env_pw")


def test_connection_args_ignore_empty_env_values(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path)
    for k in ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD"):
        monkeypatch.setenv(k, "")
    assert cypher_exec.resolve_connection() == ("bolt://cfg:7687", "cfg_user", "cfg_pw")


def test_connection_args_survive_broken_settings_file(monkeypatch, tmp_path):
    _config(monkeypatch, tmp_path, broken=True)
    assert cypher_exec.resolve_connection() == ("bolt://localhost:7687", "neo4j", None)
    monkeypatch.setenv("NEO4J_URI", "bolt://env:7687")
    monkeypatch.setenv("NEO4J_PASSWORD", "env_pw")
    assert cypher_exec.resolve_connection() == ("bolt://env:7687", "neo4j", "env_pw")      # 靠环境变量连的用法不受影响


# ── run_rows ───────────────────────────────────────────────────────────────

def test_run_rows_same_shape_as_cli_json(monkeypatch):
    _use(monkeypatch, _Client(ROWS))
    out = io.StringIO()
    with redirect_stdout(out):
        cypher_exec.execute_and_print(_Client(ROWS), "MATCH (n) RETURN n LIMIT 2", output_json=True)
    got = cypher_exec.run_rows("MATCH (n) RETURN n LIMIT 2")
    assert got == json.loads(out.getvalue()) == ROWS
    assert [type(r["status"]) for r in got] == [int, type(None)]      # 往返不改 int / None
    assert isinstance(got[0]["tags"], list) and got[0]["map"]["k"] == [1, 2, None]


def test_one_connection_per_process_and_closed_at_exit(monkeypatch):
    made, registered = [], []

    class Factory(_Client):
        def __init__(self, *a, quiet=False, **k):
            super().__init__(ROWS)
            self.quiet = quiet
            made.append(self)

    monkeypatch.setattr(cypher_exec, "_SHARED", None)
    monkeypatch.setattr(cypher_exec, "Neo4jClient", Factory)
    monkeypatch.setattr(cypher_exec, "atexit", SimpleNamespace(register=lambda fn, *a: registered.append((fn, a))))
    clients = [cypher_exec._shared_client() for _ in range(4)]
    for _ in range(3):
        cypher_exec.run_rows("MATCH (n) RETURN n LIMIT 1")
    assert len(made) == 1 and len({id(c) for c in clients}) == 1 and made[0].connected == 1
    assert made[0].quiet is True and len(made[0].seen) == 3
    assert len(registered) == 1 and registered[0][1] == (made[0],)       # 退出时关闭的就是这一个连接
    registered[0][0](*registered[0][1])
    assert made[0].closed == 1


@pytest.mark.parametrize("rows, error", [(None, ValueError("boom")), (object(), None), ([{"b": b"\x00"}], None)])
def test_run_rows_wraps_failures_as_runtime_error(monkeypatch, rows, error):
    client = _Client(rows, error)
    _use(monkeypatch, client)
    with pytest.raises(RuntimeError, match="查询失败"):
        cypher_exec.run_rows("MATCH (n) RETURN n LIMIT 1")
    assert cypher_exec._SHARED is client            # 查询出错不丢连接，下一条照用


def test_failed_connect_leaves_no_connection_to_retry(monkeypatch):
    class Down:
        def __init__(self, *a, **k):
            pass

        def connect(self):
            raise OSError("连接被拒")

    monkeypatch.setattr(cypher_exec, "_SHARED", None)
    monkeypatch.setattr(cypher_exec, "Neo4jClient", Down)
    monkeypatch.setattr(cypher_exec, "atexit", SimpleNamespace(register=lambda *a: pytest.fail("没连上不该登记关闭")))
    with pytest.raises(RuntimeError, match="连接被拒"):
        cypher_exec.run_rows("MATCH (n) RETURN n LIMIT 1")
    assert cypher_exec._SHARED is None


def test_quiet_client_prints_no_connection_notice(monkeypatch, tmp_path, capsys):
    _config(monkeypatch, tmp_path)

    class Driver:
        def verify_connectivity(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(cypher_exec, "GraphDatabase", SimpleNamespace(driver=lambda uri, auth=None: Driver()))
    client = cypher_exec.Neo4jClient(quiet=True, password="x")
    assert client.connect() is client
    client.close()
    assert capsys.readouterr().err == ""
    loud = cypher_exec.Neo4jClient(password="x")          # CLI 照旧打提示
    with redirect_stderr(io.StringIO()) as err:
        loud.connect()
        loud.close()
    assert "已连接" in err.getvalue() and "连接已关闭" in err.getvalue()


# ── 六个查图壳：有驱动走进程内连接，缺驱动回退子进程 ─────────────────────────

SHELLS = [
    ("section-voice-publisher/scripts", "script_splitter", "_run_cypher", "_run_cypher_subprocess", 1),
    ("section-voice-publisher/scripts", "voice_bundler", "_run_cypher", "_run_cypher_subprocess", 1),
    ("", "standing_anchor", "cypher", "cypher_subprocess", 2),
    ("char-stand-video/scripts", "common", "cypher", "cypher_subprocess", 2),
    ("event-ideator/scripts", "neighborhood", "run_cypher", "run_cypher_subprocess", 1),
    ("event-stager/scripts", "preflight", "run_cypher", "run_cypher_subprocess", 1),
]


def _shell(rel, name):
    if rel:
        sys.path.insert(0, str(ROOT / ".claude" / "skills" / rel))
    return importlib.import_module(name)


def _call(mod, fn, n_args, stmt="MATCH (n) RETURN n LIMIT 1"):
    return getattr(mod, fn)(stmt, "D:/asset") if n_args == 2 else getattr(mod, fn)(stmt)


def _fake_subprocess(monkeypatch, mod, stdout, rc=0):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return SimpleNamespace(stdout=stdout, stderr="", returncode=rc)

    monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL))
    return calls


@pytest.mark.parametrize("rel, name, fn, sub, n_args", SHELLS, ids=[s[1] for s in SHELLS])
def test_shell_uses_in_process_connection_when_driver_is_there(monkeypatch, rel, name, fn, sub, n_args):
    mod = _shell(rel, name)
    calls = _fake_subprocess(monkeypatch, mod, "[]")
    seen = []
    monkeypatch.setattr(mod, "cypher_exec", SimpleNamespace(run_rows=lambda stmt: seen.append(stmt) or ROWS[:1]))
    assert _call(mod, fn, n_args) == ROWS[:1] and seen == ["MATCH (n) RETURN n LIMIT 1"]
    assert calls == []


@pytest.mark.parametrize("rel, name, fn, sub, n_args", SHELLS, ids=[s[1] for s in SHELLS])
def test_shell_falls_back_to_subprocess_without_driver(monkeypatch, rel, name, fn, sub, n_args):
    mod = _shell(rel, name)
    assert hasattr(mod, "cypher_exec") and callable(getattr(mod, sub))      # 回退用的子进程入口还在
    monkeypatch.setattr(mod, "cypher_exec", None)
    calls = _fake_subprocess(monkeypatch, mod, "已连接: bolt://x\n" + json.dumps(ROWS, ensure_ascii=False) + "\n连接已关闭\n")
    assert _call(mod, fn, n_args) == ROWS
    argv, kw = calls[0]
    assert argv[:4] == [sys.executable, argv[1], "-c", "MATCH (n) RETURN n LIMIT 1"] and argv[4:] == ["--json"]
    assert Path(argv[1]).name == "cypher_exec.py" and kw["capture_output"] is True
    assert (kw["cwd"] == "D:/asset") if n_args == 2 else ("cwd" not in kw)

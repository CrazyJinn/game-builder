"""
graph — 图库访问（game-builder 共享库）：一个文件，只依赖标准库；neo4j driver 在 Client() 里才 import。

两种用法，同一个入口：
- 进程内：`Client(*resolve_auth(settings_path)).run(cypher)`。调用方的解释器带 driver 时用，
  省掉每条查询几秒的子进程启动
- 子进程：`python <工具目录>/graph_client.py --stdin --json [--settings <路径>]`（Harness 各工具目录下是壳）。
  调用方不带 driver 时，换一个带的解释器

连接参数（优先级从高到低）：环境变量 NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD > settings.json 的
neo4j_uri / neo4j_user / neo4j_password（带 inherit 键的先读被继承那份）> 默认 bolt://localhost:7687 / neo4j。
密码为空按免密后端连接（如 Memgraph）。

只执行单条 Cypher，返回 list[dict]（JSON 数组）。写语句由调用方给出，本文件不含业务逻辑。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from gamebuilder.paths import load_settings as _load_settings

DEFAULT_URI = "bolt://localhost:7687"
DEFAULT_USER = "neo4j"


def resolve_auth(settings_path: str | None = None) -> tuple[str, str, str | None]:
    """(uri, user, password)。不打印任何值；密码原样返回，可能是 None（免密）。

    settings_path 那份带 inherit 时先读被继承的（game-builder 根那份），本地键覆盖——密码只留一份。
    """
    data: dict = {}
    if settings_path and os.path.isfile(settings_path):
        try:
            data = _load_settings(settings_path) or {}
        except (OSError, ValueError):
            data = {}
    uri = os.environ.get("NEO4J_URI") or data.get("neo4j_uri") or DEFAULT_URI
    user = os.environ.get("NEO4J_USER") or data.get("neo4j_user") or DEFAULT_USER
    password = os.environ.get("NEO4J_PASSWORD") or data.get("neo4j_password") or None
    return uri, user, password


class Client:
    """Neo4j 连接客户端。run() 每次开一个会话执行单条 Cypher，返回 list[dict]。"""

    def __init__(self, uri: str, user: str, password: str | None):
        from neo4j import GraphDatabase
        self.uri, self.user = uri, user
        self.driver = GraphDatabase.driver(uri, auth=(user, password) if password else None)
        self.driver.verify_connectivity()

    def run(self, cypher: str, parameters=None) -> list[dict]:
        with self.driver.session() as session:
            return [record.data() for record in session.run(cypher, parameters or {})]

    def close(self) -> None:
        try:
            self.driver.close()
        except Exception:  # noqa: BLE001 —— 关闭失败无事可做
            pass


def _jsonable(rows: list) -> str:
    return json.dumps(rows, ensure_ascii=False, default=str)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="执行单条 Cypher，输出 JSON 数组")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--stdin", action="store_true", help="从 stdin 读 Cypher")
    g.add_argument("-c", "--cypher", help="Cypher 文本")
    ap.add_argument("--json", action="store_true", help="输出 JSON 数组")
    ap.add_argument("--settings", default=None, help="settings.json 路径（读 neo4j_* 连接参数）")
    a = ap.parse_args(argv)
    cypher = sys.stdin.buffer.read().decode("utf-8") if a.stdin else a.cypher
    try:
        client = Client(*resolve_auth(a.settings))
    except ImportError:
        print("这个解释器没有 neo4j driver：pip install neo4j，或给守护进程配 tabletop.graph_python 指向带 driver 的解释器",
              file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 —— 驱动异常类型不固定，统一报成一行
        print(f"图库连不上：{type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
        return 3
    try:
        rows = client.run(cypher)
    except Exception as e:  # noqa: BLE001
        print(f"图查询失败：{type(e).__name__}: {str(e)[:400]}", file=sys.stderr)
        return 1
    finally:
        client.close()
    if a.json:
        sys.stdout.write(_jsonable(rows))
    else:
        for row in rows:
            sys.stdout.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    return 0


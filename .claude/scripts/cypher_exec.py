"""
cypher_exec.py — Neo4j Cypher 执行脚本（统一图读写入口）

所有 skill 读写图数据库的唯一脚本。Cypher 由调用方（LLM）即时生成，
本脚本只负责执行与结构化返回。连接 bolt://localhost:7687，user neo4j。
**双后端（Neo4j/Memgraph）零分支**：Cypher 只用两后端共同支持的标准子集
（见下方约束 11-13）；差异仅认证——密码为空时按免密后端（Memgraph）连接。

连接参数来源（地址、用户、密码三项同一顺序，从高到低）：
    --uri / --user / --password  >  环境变量 NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD
    >  game-builder 根 settings.json 的 neo4j_uri / neo4j_user / neo4j_password
    地址与用户另有默认值 bolt://localhost:7687 / neo4j；密码全空 → auth=None 免密连接（对齐 Dashboard graph_repo 约定）

CLI 用法：
    # 单条查询，JSON 输出
    uv run python ${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py -c "MATCH (n:Character) RETURN n.name AS name" --json

    # 多语句文件，单事务执行（导入场景）
    uv run python ${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py -f path/to/import.cypher --multi --json

    # 从 stdin
    echo "MATCH (n) RETURN count(n) AS c" | uv run python ${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py --stdin --json

    # 裸标量输出（管道消费，如取一个 id）
    uv run python ${CLAUDE_SKILL_DIR}/../../scripts/cypher_exec.py -c "MATCH (c:Character {name:'陆择'}) RETURN c.id" --raw

作为模块导入（被 graph_builder.py 等脚本复用连接客户端）：
    from cypher_exec import Neo4jClient, create_client
    with Neo4jClient() as client:
        rows = client.run("MATCH (n) RETURN n LIMIT 5")
        stats = client.run_write("MERGE (n:Test {id:'x'})")  # 返回 nodes_created 等
        results = client.run_in_transaction(["MATCH (a) RETURN a", "MATCH (b) RETURN b"])

    skill 脚本里的逐条只读查询走 run_rows：连接在整个进程里复用，返回与 CLI --json 同形的行列表。
    不要为每条查询起一个 cypher_exec.py 子进程——启动、导入驱动、建连每条都要重付一遍：
        import cypher_exec
        rows = cypher_exec.run_rows("MATCH (n:Character) RETURN n.name AS name LIMIT 10")

支持 -c/-f/--stdin/--multi/--json/--raw。--multi 按 ; 分割多语句在单事务顺序执行，
正确处理字符串字面量内的 ; 与行注释 //。

── 写 Cypher 的核心约束（skill 生成 Cypher 时遵循）────────────

1. 先读 Schema：用 Read 工具读 schema/*.md，按其中的节点/边/属性英文名与
   方向生成 Cypher。Schema 是唯一事实来源。
2. 直接内联值，不用 $param：CLI 下 $param 会被 Shell 解析。值直接写进语句字面量
   （字符串用单引号，转义内部单引号）。长语句用 -f 文件或 --stdin。
3. 写操作用 MERGE：保证幂等，重复执行不产生重复节点/边。
4. 必须指定标签：MERGE (n:DesignSheet {id:'...'})，不要裸 MERGE (n {id:...})。
5. 属性名严格按 Schema 英文名：如 prompt_path、image_path、status、sync。
6. 查询加 LIMIT：避免全表扫描，如 ... RETURN n LIMIT 50。
7. 多语句按依赖排序：先建节点、再建边；--multi 在单事务内顺序执行。
8. status 白名单：仅 -1/0/1/2/10/11（见 schema/（各域节点文件 status 枚举）与治理后台
   dailian-dashboard 的 app/services/status.py）。生产态 0/1/2，审批专属 10(待审)/11(批准)，作废 -1。
9. --multi 只按 ; 分割语句：仅换行分隔的多条 MATCH...SET 会被拼接为单条查询（变量
   复用使后续 MATCH 退化为过滤条件），每批只有首条生效且退出码 0——静默丢失。
   批量写图语句必须 ; 分隔，且写后必须读回验证。
10. Cypher map 字面量键用裸标识符（本版 Neo4j 不接受双引号字符串键）：
    SET n += {name: 'x'} 而非 {"name": ...}。
11. 双后端（Memgraph/Neo4j）聚合兼容：多段 OPTIONAL MATCH 后禁止直接 RETURN 聚合
    （collect/count/sum 跨段引用 → Memgraph "Unbound variable" 崩，Neo4j 正常）。每段后
    紧跟 WITH <锚>, collect(...) AS ... 物化再进下一段；聚合后 ORDER BY 只用 RETURN
    别名（ORDER BY t，禁 ORDER BY e.start_time）。collect 物化后计数/过滤用列表推导，且
    一律显式滤 OPTIONAL 未命中的 null 项（x IS NOT NULL）。段数 ≥3 或混合行粒度时
    优先拆多条简单查询，Python/LLM 侧汇总。（仅读查询；建议 JSON 写语句仍禁 WITH，
    见 suggest_lint.py R5）
12. 禁 pattern comprehension [(a)-[:r]->(b) | expr]（Neo4j 独有，Memgraph 不支持）——
    改 OPTIONAL MATCH + WITH ... collect(...)，或拆查询。
13. 谓词/CASE 内避免 IN 字面量列表（Memgraph 实测 IN+负数列表 parse 崩；字符串字面量
    列表未实测不赌）：常量多值判断用 = + OR；动态 id 集合的 IN 可保留（服务器 Memgraph
    验证清单项）。计数用 collect 物化 + size([x IN l WHERE ...])。
"""

import os
import sys
import json
import argparse
import atexit
from pathlib import Path
from urllib.parse import urlparse, unquote


def _find_neo4j_python() -> str | None:
    """找一个装了 neo4j 包的 Python 解释器（当前解释器缺包时用）。

    候选优先级：环境变量 CYPHER_EXEC_PYTHON > 本脚本各级祖先下的 .venv（仓根环境）与
    兄弟仓 Dashboard / Harness 的 .venv（仓的目录名两种写法都认）。候选会先 subprocess 验证能 import neo4j。
    """
    import subprocess

    bin_dir, exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidates: list[str] = []
    env_py = os.environ.get("CYPHER_EXEC_PYTHON")
    if env_py:
        candidates.append(env_py)

    d = Path(__file__).resolve().parent
    for _ in range(6):
        for name in ("", "Dashboard", "dailian-dashboard", "Harness", "world_harness"):
            candidates.append(str(d / name / ".venv" / bin_dir / exe))
        if d.parent == d:
            break
        d = d.parent

    for cand in candidates:
        if not cand or not Path(cand).exists():
            continue
        try:
            ok = (
                subprocess.run(
                    [cand, "-c", "import neo4j"],
                    capture_output=True,
                    timeout=15,
                ).returncode
                == 0
            )
        except Exception:
            ok = False
        if ok:
            return cand
    return None


try:
    from neo4j import GraphDatabase
except ImportError:
    # 多解释器兼容：作为脚本执行且当前解释器缺 neo4j 时，自动切换到带包
    # 的解释器重跑（环境变量 _CYPHER_EXEC_BOOTSTRAPPED 防循环）。
    if os.environ.get("_CYPHER_EXEC_BOOTSTRAPPED") or __name__ != "__main__":
        raise
    _py = _find_neo4j_python()
    if _py is None:
        print(
            "错误：当前解释器缺 neo4j 包，且未找到带该包的 Python。\n"
            "可安装依赖，或用 CYPHER_EXEC_PYTHON 指向带 neo4j 的解释器。",
            file=sys.stderr,
        )
        sys.exit(1)
    os.environ["_CYPHER_EXEC_BOOTSTRAPPED"] = "1"
    print(f"提示：当前解释器缺 neo4j，改用 {_py} 重跑。", file=sys.stderr)
    # 起子进程而不用 os.execv：Windows 上 execv 不给含空格的参数加引号
    import subprocess

    sys.exit(subprocess.call([_py, str(Path(__file__).resolve())] + sys.argv[1:]))


# ─── 连接配置 ────────────────────────────────────────────────

def resolve_connection(uri=None, user=None, password=None) -> tuple[str, str, str | None]:
    """(uri, user, password)。显式参数 > 环境变量 NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD > game-builder 根
    settings.json 的 neo4j_uri / neo4j_user / neo4j_password > 默认 bolt://localhost:7687 / neo4j；密码没有默认，None = 免密。
    后三级与 Harness、Dashboard 走同一份规则（gamebuilder/graph.py 的 resolve_auth）。"""
    root = str(Path(__file__).resolve().parents[2])
    if root not in sys.path:
        sys.path.insert(0, root)
    from gamebuilder import graph as _gb_graph, paths as _gb_paths
    cfg_uri, cfg_user, cfg_password = _gb_graph.resolve_auth(str(_gb_paths.SETTINGS_FILE))
    return uri or cfg_uri, user or cfg_user, password or cfg_password


class Neo4jClient:
    """Neo4j 连接客户端，使用 bolt:// 协议。"""

    def __init__(self, uri=None, user=None, password=None, quiet=False):
        self.quiet = quiet      # 进程内复用的连接不往 stderr 打连接提示
        self.uri, self.user, self.password = resolve_connection(uri, user, password)
        self.driver = None

    def connect(self):
        """建立连接。空密码 → auth=None（免密后端，Memgraph；对齐 Dashboard 约定）。"""
        if not self.password:
            if not self.quiet:
                print("提示：密码为空，按免密后端（Memgraph）连接。", file=sys.stderr)
            auth = None
        else:
            auth = (self.user, self.password)
        self.driver = GraphDatabase.driver(self.uri, auth=auth)
        self.driver.verify_connectivity()
        if not self.quiet:
            print(f"已连接: {self.uri}", file=sys.stderr)
        return self

    def close(self):
        """关闭连接。"""
        if self.driver:
            self.driver.close()
            if not self.quiet:
                print("连接已关闭", file=sys.stderr)

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *args):
        self.close()

    def run_query(self, cypher, parameters=None):
        """run() 的别名。"""
        return self.run(cypher, parameters)

    def run(self, cypher, parameters=None):
        """执行单条 Cypher，返回结果列表。"""
        with self.driver.session() as session:
            result = session.run(cypher, parameters or {})
            return [record.data() for record in result]

    def run_in_transaction(self, cypher_list):
        """在单个事务中顺序执行多条 Cypher。"""
        with self.driver.session() as session:
            with session.begin_transaction() as tx:
                results = []
                for cypher in cypher_list:
                    cypher = cypher.strip()
                    if not cypher or cypher.startswith("//"):
                        continue
                    result = tx.run(cypher)
                    results.append([record.data() for record in result])
                tx.commit()
                return results

    def run_write(self, cypher, parameters=None):
        """执行写操作（MERGE/CREATE/SET），返回统计信息。"""
        with self.driver.session() as session:
            result = session.run(cypher, parameters or {})
            summary = result.consume()
            counters = summary.counters
            return {
                "nodes_created": counters.nodes_created,
                "nodes_deleted": counters.nodes_deleted,
                "relationships_created": counters.relationships_created,
                "relationships_deleted": counters.relationships_deleted,
                "properties_set": counters.properties_set,
                "labels_added": counters.labels_added,
            }


def create_client(uri=None, user=None, password=None):
    """工厂函数：创建并连接客户端。"""
    client = Neo4jClient(uri, user, password)
    client.connect()
    return client


# ─── 进程内复用连接（skill 脚本的逐条只读查询）─────────────────

_SHARED = None       # 本进程复用的那一个连接；None = 还没建


def _close_quietly(client) -> None:
    try:
        client.close()
    except Exception:
        pass


def _shared_client() -> Neo4jClient:
    """第一次用时建连、登记到进程退出时关闭，之后同一个进程里都用它。"""
    global _SHARED
    if _SHARED is None:
        client = Neo4jClient(quiet=True)
        client.connect()
        atexit.register(_close_quietly, client)
        _SHARED = client
    return _SHARED


def run_rows(cypher: str) -> list:
    """一条查询，返回与 CLI --json 输出同形的行列表（值的类型经 JSON 往返归一）；查询出错抛 RuntimeError。
    当前解释器得有 neo4j 包——缺包的脚本环境沿用子进程调本脚本的 CLI，由它换带包的解释器跑。"""
    try:
        rows = json.loads(json.dumps(_shared_client().run(cypher), ensure_ascii=False))
    except Exception as exc:
        raise RuntimeError(f"cypher_exec 查询失败：{exc}") from exc
    return rows


# ─── Cypher 文本处理 ──────────────────────────────────────────

def resolve_file_path(path):
    """解析文件路径，支持 file:/// URI 和普通路径。"""
    if path.startswith("file:///"):
        # file:///D:/foo/bar.cypher → D:/foo/bar.cypher
        parsed = urlparse(path)
        resolved = unquote(parsed.path)
        # Windows: 去掉开头的 /
        if resolved.startswith("/") and len(resolved) > 2 and resolved[2] == ":":
            resolved = resolved[1:]
        return resolved
    return path


def split_cypher_statements(text):
    """将多语句文本按 ; 分割为独立 Cypher 语句列表。

    正确处理：
    - 字符串字面量内的 ;（不作为分隔符）
    - 行注释 //：仅当不在字符串字面量内时视为注释，剥离整行；
      字符串内的 //（如 URL）不会被误判。
    """
    statements = []
    current = []
    in_string = False       # 是否在字符串字面量内
    string_char = None      # 当前字符串的引号字符 (' 或 ")
    escape_next = False     # 上一个字符是否为转义符 \

    i = 0
    n = len(text)
    while i < n:
        ch = text[i]

        # 行注释 //（仅当不在字符串内）：跳过到行尾，不写入 current
        if not in_string and ch == '/' and i + 1 < n and text[i + 1] == '/':
            while i < n and text[i] != '\n':
                i += 1
            continue  # 留下 \n 给主循环处理（保持换行语义）

        if escape_next:
            current.append(ch)
            escape_next = False
            i += 1
            continue
        if ch == '\\' and in_string:
            current.append(ch)
            escape_next = True
            i += 1
            continue
        if in_string:
            current.append(ch)
            if ch == string_char:
                in_string = False
            i += 1
            continue
        # 不在字符串内
        if ch in ("'", '"'):
            current.append(ch)
            in_string = True
            string_char = ch
        elif ch == ';':
            stmt = ''.join(current).strip()
            if stmt:
                statements.append(stmt)
            current = []
        else:
            current.append(ch)
        i += 1

    # 处理末尾无 ; 的残余
    stmt = ''.join(current).strip()
    if stmt:
        statements.append(stmt)

    return statements


# ─── 执行与输出 ───────────────────────────────────────────────

def execute_and_print(client, cypher, output_json=False):
    """执行单条 Cypher 并打印结果。"""
    results = client.run(cypher)
    if output_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        if not results:
            print("(无结果)")
            return
        # 打印表格
        keys = list(results[0].keys())
        col_widths = {k: max(len(str(k)), *(len(str(r.get(k, ""))) for r in results)) for k in keys}
        col_widths = {k: min(w, 40) for k, w in col_widths.items()}

        header = " | ".join(k.ljust(col_widths[k]) for k in keys)
        sep = "-+-".join("-" * col_widths[k] for k in keys)
        print(header)
        print(sep)
        for row in results:
            line = " | ".join(str(row.get(k, ""))[:col_widths[k]].ljust(col_widths[k]) for k in keys)
            print(line)
        print(f"\n({len(results)} 行)")


def execute_multi_and_print(client, cypher_text, output_json=False):
    """在单个事务中执行多条 Cypher（按 ; 分割），打印结果。"""
    statements = split_cypher_statements(cypher_text)
    if not statements:
        print("(无有效语句)")
        return

    results = client.run_in_transaction(statements)
    if output_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for i, (stmt, res) in enumerate(zip(statements, results), 1):
            # 截断显示语句
            preview = stmt.replace("\n", " ")[:80]
            print(f"\n--- 语句 {i}: {preview}{'...' if len(stmt) > 80 else ''} ---")
            if not res:
                print("(无结果)")
            else:
                keys = list(res[0].keys())
                col_widths = {k: max(len(str(k)), *(len(str(r.get(k, ""))) for r in res)) for k in keys}
                col_widths = {k: min(w, 40) for k, w in col_widths.items()}
                header = " | ".join(k.ljust(col_widths[k]) for k in keys)
                sep = "-+-".join("-" * col_widths[k] for k in keys)
                print(header)
                print(sep)
                for row in res:
                    line = " | ".join(str(row.get(k, ""))[:col_widths[k]].ljust(col_widths[k]) for k in keys)
                    print(line)
                print(f"({len(res)} 行)")


def execute_raw_and_print(client, cypher):
    """执行单条 Cypher，仅当结果为单行单列标量时输出裸值到 stdout（管道消费专用）。"""
    results = client.run(cypher)
    if len(results) != 1:
        print(f"错误：--raw 模式要求结果恰好 1 行，实际 {len(results)} 行", file=sys.stderr)
        sys.exit(1)
    row = results[0]
    if len(row) != 1:
        print(f"错误：--raw 模式要求结果恰好 1 列，实际 {len(row)} 列: {list(row.keys())}", file=sys.stderr)
        sys.exit(1)
    value = next(iter(row.values()))
    if value is None:
        print("错误：--raw 模式结果为 null（目标字段可能未设置）", file=sys.stderr)
        sys.exit(1)
    if isinstance(value, (list, dict)):
        print(f"错误：--raw 模式要求标量值，实际复合类型 {type(value).__name__}", file=sys.stderr)
        sys.exit(1)
    sys.stdout.write(str(value))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="执行 Cypher 查询")
    parser.add_argument("--uri", default=None, help="图库地址（不给：环境变量 NEO4J_URI > game-builder 根 settings.json 的 neo4j_uri > 默认）")
    parser.add_argument("--user", default=None, help="用户（不给：环境变量 NEO4J_USER > settings.json 的 neo4j_user > 默认 neo4j）")
    parser.add_argument("--password", default=None, help="Neo4j 密码（不给：环境变量 NEO4J_PASSWORD > settings.json 的 neo4j_password）")
    parser.add_argument("-c", "--cypher", help="要执行的 Cypher 语句（注意：$param 会被 Shell 解析，推荐用 -f 或 --stdin）")
    parser.add_argument("-f", "--file", help="要执行的 .cypher 文件路径（支持 file:/// URI）")
    parser.add_argument("--stdin", action="store_true", help="从标准输入读取 Cypher")
    parser.add_argument("--multi", action="store_true", help="多语句事务模式：按 ; 分割，在单个事务中顺序执行")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    parser.add_argument("--raw", action="store_true", help="裸标量输出：仅当结果为单行单列标量时，输出裸值到 stdout（管道消费专用，不加 JSON/表格包装）")
    args = parser.parse_args()

    if args.raw and (args.multi or args.json):
        parser.error("--raw 与 --multi/--json 互斥")

    # 收集 Cypher 输入
    cypher = None
    if args.stdin:
        cypher = sys.stdin.read()
    elif args.file:
        file_path = resolve_file_path(args.file)
        with open(file_path, "r", encoding="utf-8") as f:
            cypher = f.read()
    elif args.cypher:
        cypher = args.cypher

    if not cypher:
        parser.error("请提供 -c Cypher 语句、-f .cypher 文件或 --stdin")

    with Neo4jClient(args.uri, args.user, args.password) as client:
        if args.raw:
            execute_raw_and_print(client, cypher)
        elif args.multi:
            execute_multi_and_print(client, cypher, args.json)
        else:
            execute_and_print(client, cypher, args.json)

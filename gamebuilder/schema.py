"""schema — Schema 数据字典（game-builder 根 `schema/` 下的 md 表）的机器可读视图：表 → dict。

Schema 以 md 为源（agent 要 Read、约定有 prose），这里是它的解析器：dashboard 的字段中文名、到位值 / 审批，
harness 的状态白名单，立绘动画准入，从字典派生，不再手抄——同一事实只此一份。

认四种表（第一行表头）：
  `| 字段 | 中文 | … |`                          节点字段表：角色域在 角色/数据字典.md 的 `### Label` 节下；另三域每节点一文件 `<Label>.md`
  `| status | 中文 | 含义 |`                      status 通用态（Schema总览.md）：-1 / 0 / 10 / 11 全图同义
  `| 节点 | 中文名 | 基数 | 审批 | 到位 | 终端 |`  节点总表（角色域；人读摘要，须与 status 行派生一致——测试锁着）
  `| 级 | 定位 | … | 立绘动画（…） | 每套着装表情变体上限… |`   Character priority 分档（角色/约定.md）

status 行的取值格式：`0 / 1 / 10 / 11；-1 重做；1 = 中文`——分号前是该节点会出现的 status 全集，`N = 中文` 是节点级文案
（中间态 1 / 2 各节点自定义；11 个别节点有自己的叫法）。解析不了的（没有表、没有 status 行）不猜：没有就 KeyError，让缺表显形。
只收文本 / 目录，不连图。
"""
from __future__ import annotations

import re
from pathlib import Path

from gamebuilder.paths import CORE_ROOT

SCHEMA_DIR = CORE_ROOT / "schema"
FIELD_HEADER = ("字段", "中文")
STATUS_HEADER = ("status", "中文", "含义")
NODE_HEADER = ("节点", "中文名", "基数", "审批", "到位", "终端")
PRIORITY_HEADER = ("级", "定位")
DOMAINS = ("角色", "剧情", "场景美术", "声音")
_INT_LIST = re.compile(r"^\s*((?:-?\d+\s*/\s*)*-?\d+)")


# ── md 表 ───────────────────────────────────────────────────────

def parse_tables(text: str) -> list[dict]:
    """md 文本 → [{header: [...], rows: [[...]]}]。只收以 `|` 开头、第二行是 `---` 分隔的表；单元格两端空白去掉。"""
    tables, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        if lines[i].startswith("|") and i + 1 < len(lines) and _is_sep(lines[i + 1]):
            header = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            rows, j = [], i + 2
            while j < len(lines) and lines[j].startswith("|"):
                rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
                j += 1
            tables.append({"header": header, "rows": rows})
            i = j
        else:
            i += 1
    return tables


def _is_sep(line: str) -> bool:
    s = line.strip().strip("|").replace(" ", "")
    return bool(s) and all(set(part) <= set("-:") and "-" in part for part in s.split("|"))


def _table(text: str, header: tuple, where: str) -> dict:
    for t in parse_tables(text):
        if tuple(t["header"][:len(header)]) == header:
            return t
    raise KeyError(f"{where}：没有表头为 {header} 的表")


def _rows_by_first_cell(table: dict, where: str) -> dict[str, list[str]]:
    out = {}
    for row in table["rows"]:
        if row and row[0]:
            out[row[0]] = row
    if not out:
        raise KeyError(f"{where}：表为空")
    return out


# ── 节点字段 ────────────────────────────────────────────────────

def _iter_nodes(schema_dir: Path | str):
    """(label, {字段: 整行单元格}, 域)。角色域读 角色/数据字典.md 的 `### Label` 节（只取 `## 节点` 部分）；另三域读 `<域>/<Label>.md`。"""
    schema_dir = Path(schema_dir)
    dic = schema_dir / "角色" / "数据字典.md"
    nodes_part = dic.read_text(encoding="utf-8").split("\n## 边")[0]        # 边也用 ### 分节，只取节点部分
    sections = nodes_part.split("\n### ")[1:]
    if not sections:
        raise KeyError(f"{dic}：没有 `### Label` 节")
    for sec in sections:
        label = sec.split("\n", 1)[0].strip()
        body = sec.split("\n## ", 1)[0]
        yield label, _rows_by_first_cell(_table(body, FIELD_HEADER, f"{dic} ### {label}"), label), "角色"
    for dom in DOMAINS[1:]:
        for f in sorted((schema_dir / dom).glob("*.md")):
            if f.stem != "边":
                yield f.stem, _rows_by_first_cell(_table(f.read_text(encoding="utf-8"), FIELD_HEADER, str(f)), f.stem), dom


def node_fields(schema_dir: Path | str = SCHEMA_DIR) -> dict[str, dict[str, str]]:
    """全部节点 label → {字段: 中文}。"""
    return {label: {k: row[1] for k, row in rows.items()} for label, rows, _dom in _iter_nodes(schema_dir)}


def labels(schema_dir: Path | str = SCHEMA_DIR) -> dict[str, list[str]]:
    """各域的节点 label 清单（按域）。"""
    out: dict[str, list[str]] = {dom: [] for dom in DOMAINS}
    for label, _rows, dom in _iter_nodes(schema_dir):
        out[dom].append(label)
    return out


# ── status ──────────────────────────────────────────────────────

def status_enum(schema_dir: Path | str = SCHEMA_DIR) -> dict[int, str]:
    """通用四态（Schema总览.md）→ {status: 中文}：-1 重做 / 0 待处理 / 10 待审 / 11 批准。"""
    total = Path(schema_dir) / "Schema总览.md"
    rows = _rows_by_first_cell(_table(total.read_text(encoding="utf-8"), STATUS_HEADER, str(total)), str(total))
    return {int(k): row[1] for k, row in rows.items()}


def parse_status_cell(cell: str) -> tuple[set[int], dict[int, str]]:
    """`0 / 1 / 10 / 11；-1 重做；1 = 中文（说明）` → ({-1, 0, 1, 10, 11}, {1: 中文})。
    分号前是该节点的取值列表；分号后每段要么 `N 中文`（补进取值集，-1 重做 是通用态），要么 `N = 中文`（节点级文案，到句号止）。"""
    m = _INT_LIST.match(cell)
    if not m:
        raise ValueError(f"status 取值不是整数列表：{cell!r}")
    values = {int(x) for x in re.split(r"\s*/\s*", m.group(1))}
    rest = cell[m.end():].split("。", 1)[0]
    texts: dict[int, str] = {}
    for seg in re.split(r"[；;]", rest):
        seg = seg.strip()
        kv = re.match(r"^(-?\d+)\s*=\s*(.+)$", seg)
        if kv:
            values.add(int(kv.group(1)))
            texts[int(kv.group(1))] = kv.group(2).strip()
            continue
        bare = re.match(r"^(-?\d+)(?:\s|$)", seg)
        if bare:
            values.add(int(bare.group(1)))
    return values, texts


def node_status(schema_dir: Path | str = SCHEMA_DIR) -> dict[str, dict]:
    """有 status 行的节点 → {values: 排序后的全集, approval: 10 ∈ 集, done: max, texts: 节点级文案, zh}。
    approval / done 由 status 行派生；角色域的节点总表是人读摘要，测试锁两者一致。"""
    out: dict[str, dict] = {}
    for label, rows, _dom in _iter_nodes(schema_dir):
        if "status" not in rows or len(rows["status"]) < 5:
            continue
        values, texts = parse_status_cell(rows["status"][4])
        out[label] = {"values": sorted(values), "approval": 10 in values,
                      "done": max(values), "texts": texts, "zh": rows["status"][1]}
    if not out:
        raise KeyError(f"{schema_dir}：没有任何 status 行")
    return out


def status_whitelist(schema_dir: Path | str = SCHEMA_DIR) -> tuple[int, ...]:
    """全图 status 白名单 = 通用四态 ∪ 全部节点 status 行出现过的值（升序）。"""
    vals = set(status_enum(schema_dir))
    for ns in node_status(schema_dir).values():
        vals.update(ns["values"])
    return tuple(sorted(vals))


def node_table(schema_dir: Path | str = SCHEMA_DIR) -> dict[str, dict]:
    """节点总表（角色域）：label → {zh, base, approval, done, terminal}。"""
    schema_dir = Path(schema_dir)
    out: dict[str, dict] = {}
    for dic in sorted(schema_dir.glob("*/数据字典.md")):
        for t in parse_tables(dic.read_text(encoding="utf-8")):
            if tuple(t["header"]) != NODE_HEADER:
                continue
            for row in t["rows"]:
                if len(row) < 6 or not row[0]:
                    continue
                approval, done = row[3].strip(), row[4].strip()
                out[row[0]] = {"zh": row[1], "base": row[2],
                               "approval": approval.startswith("是"),
                               "done": int(done) if done.isdigit() else None,
                               "terminal": row[5].strip().startswith("是")}
    if not out:
        raise KeyError(f"{schema_dir}：没有节点总表（表头 {NODE_HEADER}）")
    return out


# ── Character priority 分档（角色/约定.md） ─────────────────────

def _priority_table(schema_dir: Path | str) -> dict[str, list[str]]:
    f = Path(schema_dir) / "角色" / "约定.md"
    return _rows_by_first_cell(_table(f.read_text(encoding="utf-8"), PRIORITY_HEADER, str(f)), str(f))


def video_priorities(schema_dir: Path | str = SCHEMA_DIR) -> tuple[str, ...]:
    """立绘动画准入：priority 表「立绘动画」列为 出 的级（按表序）。未评级按 P2（不出）。"""
    return tuple(p for p, row in _priority_table(schema_dir).items() if len(row) > 3 and row[3].strip() == "出")


def variant_caps(schema_dir: Path | str = SCHEMA_DIR) -> dict[str, int]:
    """每套着装表情变体上限（不含锚点）：priority 表最后一列为整数的级。"""
    return {p: int(row[4]) for p, row in _priority_table(schema_dir).items() if len(row) > 4 and row[4].strip().isdigit()}

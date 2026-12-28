#!/usr/bin/env python3
"""migrate_id_hexid.py — 图内节点 id 从裸 Base62 换成 hexid（一次性迁移）。

背景：文件名 / manifest 键 / 运行时键早就是 hexid（16 位小写 hex），只有图里的 n.id 还是裸 Base62
（大小写混合、9~11 位），靠 to_hexid / from_hexid 互转。本迁移把图 id 本身换成 hexid，之后
图 id = 文件名 = 运行时键。实施文档：02_剧情数据/2026-12-01_图id换hexid_实施文档.md。

改 n.id 不会连带改「属性值里嵌着的 id」和「文件内容里写的 id」，所以本脚本做的是映射表驱动的
通用扫描与替换，而不是按清单手改：
  图：路径属性（prompt_path / image_path / ref_audio_path / ref_image_path）、
      属性值内嵌 id（LineAudio.scene_block_id / Event.condition / Location.name / 边 relation.illus）、
      最后才是 n.id。扫描命中必须落在白名单内，出现清单外命中即停。
  盘：以裸 id 命名的文件（文件级移动——目标 hexid 目录多半已存在）。
  文本：三个仓库已跟踪的文本文件按 token 边界替换；跑团草稿的指纹头做「等价重写」
      （Event 的指纹把含 Choice id 的 condition 算了进去，换 id 后指纹必变——迁移前新鲜的行
      改成按迁移后的图值重算的结果，迁移前本来就 stale 的保持不动，使迁移前后的 stale 状态逐一相同）。
  工作区：立绘视频原片目录的运行名前缀（batch_run 的续跑判定只认运行名，不改会让待审段静默重出）、
      清单文件作废、跑团状态仓归档、旧 CSV 快照加标记。

顺序与闸门（冻结窗口内，每一步都可重入）：
  baseline                      采集迁移前基线（键 / 拓扑 / 草稿指纹），存 00_init/.migration_baseline_<日期>_hexid.json
  plan                          演练：只扫描与统计，不改任何东西
  apply --step fs               盘：裸 id 命名文件改名
  apply --step graph            图：路径属性 → 内嵌 id 属性 → n.id（按标签分批，每批一个事务，写后读回）
  《人工》代码翻转：from_hexid 幂等 + 生成器默认出 hexid（见实施文档 S2d，不在本脚本里）
  apply --step text             文本：三仓已跟踪文本替换 + 草稿指纹等价重写（要求图里已无裸 id）
  apply --step misc             工作区原片目录改名、清单作废、状态仓归档、旧快照标记
  verify                        断言清单，全过才解冻
  rollback <plan.json>          逆序回滚（只在冻结窗口内、没有任何新写入时有效）

图写入一律走 cypher_exec.py（--stdin --multi，; 分隔，每批 ≤100 条），不经 Dashboard
（控制台会把语句里的新旧 id 都当级联目标去触发级联）。审计写 00_init/.migration_plan_<日期>_hexid.json，
被改写的文本文件原文备份在 .cache/migration_hexid_backup/<日期>/（不入 git）。

用法（Asset 根）：uv run python -I .claude/scripts/migrate_id_hexid.py <子命令> […]
退出码：0 正常 / 1 有问题（扫描命中清单外、verify 有 FAIL）/ 2 用法或环境错误。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from snowflake_base62 import is_hexid, to_hexid  # noqa: E402

import fingerprint as fp_mod  # noqa: E402  草稿指纹的纯函数（fingerprint()），与 cmd_check 同算法

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # game-builder 根
from gamebuilder import paths as _gb  # noqa: E402
ASSET = _gb.asset_root()                     # Asset 根（settings.json 的 asset_root）
WORKSPACE = ASSET.parent                      # d:/project/ProxyLove
DASH = WORKSPACE / "Dashboard"
HARNESS = WORKSPACE / "Harness"
TT_SCRIPTS = HARNESS / "tabletop-dialoguer" / "scripts"
CYPHER_EXEC = HERE / "cypher_exec.py"
CACHE = ASSET / ".cache" / "char-stand-video"
STAMP = f"{date.today():%Y-%m-%d}"
PLAN_PATH = ASSET / "00_init" / f".migration_plan_{STAMP}_hexid.json"
BASE_PATH = ASSET / "00_init" / f".migration_baseline_{STAMP}_hexid.json"
BACKUP_DIR = ASSET / ".cache" / "migration_hexid_backup" / STAMP
BATCH = 100

# 属性值里嵌着别的节点 id 的面（实测；出现这之外的命中即停）
EMBED_WHITELIST = {("LineAudio", "scene_block_id"), ("Event", "condition"),
                   ("Location", "name"), ("relation", "illus")}
# 路径属性里用裸 id 作目录段 / 文件名的面
PATH_WHITELIST = {("StandingIllustration", "prompt_path"), ("StandingIllustration", "image_path"),
                  ("VoiceDesign", "ref_audio_path"), ("Character", "ref_image_path")}
REPOS = (("Asset", ASSET), ("Dashboard", DASH), ("Harness", HARNESS))
BIN_EXT = {".png", ".jpg", ".jpeg", ".wav", ".mp3", ".mp4", ".webp", ".onnx", ".ttf", ".otf", ".woff",
           ".woff2", ".pck", ".wasm", ".gif", ".ico", ".zip", ".7z", ".pyc", ".import"}
MAX_TEXT_BYTES = 16 * 1024 * 1024
RAW_ID = re.compile(r"^[0-9A-Za-z]{9,11}$")
HDR_LINE = re.compile(r"^((?:event|hook|info)\s+)(\S+)(\s+)([0-9a-f]{16})((?:\s+[ES])?\s*.*)$")


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- 图访问（与 migrate_id_anchoring.py 同一套纪律）

def run_cypher(cypher: str) -> list:
    proc = subprocess.run([sys.executable, str(CYPHER_EXEC), "-c", cypher, "--json"],
                          capture_output=True, text=True, encoding="utf-8", cwd=str(ASSET))
    out = proc.stdout
    start, end = out.find("["), out.rfind("]")
    if start == -1 or end == -1:
        raise RuntimeError(f"cypher_exec 无 JSON 输出:\n{out}\n{proc.stderr}")
    return json.loads(out[start:end + 1])


def run_write(statements: list) -> None:
    """多语句写图：; 分隔（--multi 按 ; 切分，只按换行分隔会静默丢失）。"""
    if not statements:
        return
    proc = subprocess.run([sys.executable, str(CYPHER_EXEC), "--stdin", "--multi"],
                          input=";\n".join(statements), capture_output=True, text=True,
                          encoding="utf-8", cwd=str(ASSET))
    if proc.returncode != 0 or "发生错误" in proc.stdout or "Error" in proc.stdout:
        raise RuntimeError(f"写图失败（退出码 {proc.returncode}）:\n{proc.stderr}\n{proc.stdout[-2000:]}")


def q(s) -> str:
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def unwrap(items: list, key_name: str) -> str:
    """[{k: v}, …] → UNWIND [{k: 'v'}, …]（Cypher map 字面量键用裸标识符）。"""
    return "UNWIND [" + ", ".join("{%s: %s}" % (key_name, q(v)) for v in items) + "] "


def load_graph() -> tuple[list, list]:
    nodes = run_cypher("MATCH (n) RETURN labels(n)[0] AS label, toString(n.id) AS id, properties(n) AS p LIMIT 10000")
    edges = run_cypher("MATCH (a)-[r]->(b) RETURN type(r) AS t, toString(a.id) AS a, toString(b.id) AS b, "
                       "properties(r) AS p LIMIT 20000")
    return nodes, edges


def labels_with_nodes() -> list:
    rows = run_cypher("MATCH (n) RETURN labels(n)[0] AS label, count(n) AS c ORDER BY label LIMIT 100")
    return [r["label"] for r in rows if r["label"]]


# ---------------------------------------------------------------- 映射与 token 替换

class Map:
    """旧 id → hexid。恒取自基线文件（重跑时图里一部分 id 已是 hexid，光看图凑不出完整映射）。"""

    def __init__(self, mapping: dict):
        self.m = mapping
        keys = sorted(set(mapping), key=len, reverse=True)        # 长的在前：9 位 id 可能是 10 位 id 的子串
        self.rx = re.compile(r"(?<![0-9A-Za-z])(" + "|".join(re.escape(k) for k in keys) + r")(?![0-9A-Za-z])") if keys else None

    def retoken(self, text: str) -> tuple[str, int]:
        """token 边界替换。返回 (新文本, 命中次数)。"""
        if not self.rx or not isinstance(text, str):
            return text, 0
        n = 0

        def rep(m):
            nonlocal n
            n += 1
            return self.m[m.group(1)]
        return self.rx.sub(rep, text), n

    def has_old_token(self, text) -> bool:
        return bool(self.rx) and isinstance(text, str) and bool(self.rx.search(text))


def load_plan() -> dict:
    return json.loads(PLAN_PATH.read_text(encoding="utf-8")) if PLAN_PATH.exists() else {
        "tool": "migrate_id_hexid", "created": now(), "steps": {}, "done": {}}


def save_plan(plan: dict) -> None:
    PLAN_PATH.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")


def load_baseline() -> dict:
    if not BASE_PATH.exists():
        raise SystemExit(f"找不到基线 {BASE_PATH.name}——先跑 baseline（迁移窗口开始时采集）")
    return json.loads(BASE_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 通用扫描（图内属性值里的旧 id token）

def scan_graph_embed(nodes, edges, mp: Map) -> tuple[dict, dict]:
    """返回 (命中表 {(label|边型, prop): [(a, b, old_val, new_val), …]}, 清单外表 {(…): 条数})。
    节点：a = 节点旧 id，b = None；边：a / b = 两端 id。不含 id 属性本身与 *_path 属性（后者另有白名单）。"""
    hits, path_hits = defaultdict(list), defaultdict(list)
    for r in nodes:
        for k, v in (r["p"] or {}).items():
            if k == "id" or not mp.has_old_token(v):
                continue
            nv, _ = mp.retoken(v)
            (path_hits if k.endswith("_path") else hits)[(r["label"], k)].append((r["id"], None, v, nv))
    for r in edges:
        for k, v in (r["p"] or {}).items():
            if mp.has_old_token(v):
                nv, _ = mp.retoken(v)
                hits[(r["t"], k)].append((r["a"], r["b"], v, nv))
    outside = {k: len(v) for k, v in hits.items() if k not in EMBED_WHITELIST}
    outside.update({k: len(v) for k, v in path_hits.items() if k not in PATH_WHITELIST})
    return hits, path_hits, outside


def assert_whitelist(outside: dict, where: str) -> None:
    if outside:
        print(f"!! {where}：扫描命中落在白名单之外，停下（评估稿漏掉的面就是靠这道网兜的）：")
        for k, n in sorted(outside.items()):
            print(f"   {k[0]}.{k[1]} × {n}")
        raise SystemExit(1)


# ---------------------------------------------------------------- 盘面：裸 id 命名的文件

def fs_moves(nodes, mp: Map) -> list:
    """按路径属性算出盘面改名清单：[(旧绝对路径, 新绝对路径, 说明)]。图里的路径值此时就是盘上的旧路径。"""
    moves = []
    for r in nodes:
        for k, v in (r["p"] or {}).items():
            if k.endswith("_path") and mp.has_old_token(v):
                nv, _ = mp.retoken(v)
                moves.append((ASSET / v, ASSET / nv, f"{r['label']}.{k}"))
    return moves


def do_fs_moves(moves, plan: dict, dry: bool) -> Counter:
    stat = Counter()
    entries = []
    for old, new, note in moves:
        if new.exists() and not old.exists():
            stat["skip"] += 1
            continue
        if not old.exists():
            stat["missing"] += 1
            print(f"   MISSING {old.relative_to(ASSET).as_posix()}（{note}）")
            continue
        if new.exists():
            stat["conflict"] += 1
            print(f"   CONFLICT 新旧都在：{old.relative_to(ASSET).as_posix()} vs {new.relative_to(ASSET).as_posix()}")
            continue
        stat["move"] += 1
        entries.append({"old": old.relative_to(ASSET).as_posix(), "new": new.relative_to(ASSET).as_posix(), "note": note})
        if not dry:
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
    if not dry and entries:
        # 文件级移动后，源目录若已空则删掉（4 个裸 id 目录的目标 hexid 目录本来就存在）
        for d in sorted({(ASSET / e["old"]).parent for e in entries}, key=lambda p: len(p.parts), reverse=True):
            try:
                next(d.iterdir())
            except StopIteration:
                if d != ASSET and d.is_dir():
                    d.rmdir()
        plan["steps"]["fs"] = entries
        plan["done"]["fs"] = now()
        save_plan(plan)
    return stat


# ---------------------------------------------------------------- 图：路径属性 / 内嵌 id / n.id

def do_graph_paths(path_hits: dict, plan: dict, dry: bool) -> int:
    entries, stmts = [], []
    for (label, prop), rows in sorted(path_hits.items()):
        for a, _b, old, new in rows:
            entries.append({"label": label, "node_old": a, "prop": prop, "old": old, "new": new})
        for i in range(0, len(rows), BATCH):
            chunk = rows[i:i + BATCH]
            maps = ", ".join("{a: %s, v: %s}" % (q(r[0]), q(r[3])) for r in chunk)
            stmts.append(f"UNWIND [{maps}] AS m MATCH (n:{label} {{id: m.a}}) SET n.{prop} = m.v;")
    if dry:
        print(f"[演练] 路径属性 {len(entries)} 条")
        return len(entries)
    run_write(stmts)
    plan["steps"]["graph_paths"] = plan["steps"].get("graph_paths", []) + entries   # 合并不覆盖：重跑时 entries 为空，不冲掉上次的审计
    save_plan(plan)
    return len(entries)


def do_graph_embed(hits: dict, plan: dict, dry: bool) -> int:
    entries, stmts = [], []
    for (label, prop), rows in sorted(hits.items()):
        for a, b, old, new in rows:
            entries.append({"where": label, "a_old": a, "b_old": b, "prop": prop, "old": old, "new": new})
        for i in range(0, len(rows), BATCH):
            chunk = rows[i:i + BATCH]
            if label == "relation":                      # 边属性：按两端节点定位
                maps = ", ".join("{a: %s, b: %s, v: %s}" % (q(r[0]), q(r[1]), q(r[3])) for r in chunk)
                stmts.append(f"UNWIND [{maps}] AS m MATCH (x {{id: m.a}})-[r:{label}]->(y {{id: m.b}}) SET r.{prop} = m.v;")
            else:
                maps = ", ".join("{a: %s, v: %s}" % (q(r[0]), q(r[3])) for r in chunk)
                stmts.append(f"UNWIND [{maps}] AS m MATCH (n:{label} {{id: m.a}}) SET n.{prop} = m.v;")
    if dry:
        print(f"[演练] 内嵌 id 属性 {len(entries)} 条")
        return len(entries)
    run_write(stmts)
    plan["steps"]["graph_embed"] = plan["steps"].get("graph_embed", []) + entries
    save_plan(plan)
    return len(entries)


def do_graph_ids(nodes, mp: Map, plan: dict, dry: bool) -> int:
    inv = {v: k for k, v in mp.m.items()}
    by_label = defaultdict(list)
    done_audits = []                       # 上次中断前已换掉的节点：补进审计（SET 跳过）
    for r in nodes:
        if is_hexid(r["id"]):
            if r["id"] in inv:             # 是本映射换出来的（不是新建节点）
                done_audits.append({"label": r["label"], "old": inv[r["id"]], "new": r["id"]})
            continue
        by_label[r["label"]].append((r["id"], mp.m[r["id"]]))
    total_pending = sum(len(v) for v in by_label.values())
    if dry:
        print(f"[演练] SET n.id {total_pending} 个节点，按标签分批：")
        for lb, v in sorted(by_label.items(), key=lambda kv: -len(kv[1])):
            print(f"   {lb:<22} {len(v)}")
        return total_pending
    entries = list(done_audits)
    for lb, v in sorted(by_label.items()):
        for i in range(0, len(v), BATCH):
            chunk = v[i:i + BATCH]
            maps = ", ".join("{o: %s, h: %s}" % (q(o), q(h)) for o, h in chunk)
            run_write([f"UNWIND [{maps}] AS m MATCH (n:{lb} {{id: m.o}}) SET n.id = m.h;"])
            rb = ", ".join("{h: %s}" % q(h) for _o, h in chunk)
            got = run_cypher(f"UNWIND [{rb}] AS m MATCH (n:{lb} {{id: m.h}}) RETURN count(n) AS c LIMIT 1")[0]["c"]
            if got != len(chunk):
                raise RuntimeError(f"{lb} 这一批写后读回 {got} ≠ {len(chunk)}，停")
            entries += [{"label": lb, "old": o, "new": h} for o, h in chunk]
        print(f"   {lb:<22} {len(v)} 已换")
    plan["steps"]["graph_ids"] = plan["steps"].get("graph_ids", []) + entries
    save_plan(plan)
    return total_pending


# ---------------------------------------------------------------- 草稿指纹

def materials(section_id: str) -> list:
    """某一节的素材圈定（与守护进程同一条查询，只读、不调模型）。"""
    proc = subprocess.run([sys.executable, str(TT_SCRIPTS / "tabletop_runner.py"), "materials", "--section", section_id],
                          capture_output=True, text=True, encoding="utf-8", cwd=str(TT_SCRIPTS))
    out = proc.stdout
    i = out.find("[")
    if proc.returncode != 0 or i < 0:
        raise RuntimeError(f"取素材失败（节 {section_id}）:\n{proc.stderr[-800:]}\n{out[-400:]}")
    return json.loads(out[i:])


def materials_either(section_old: str, mp: Map) -> list:
    """按「图里此刻存在的形态」取素材：迁移前图是裸 id、迁移后是 hexid，两种都试。"""
    try:
        return materials(section_old)
    except RuntimeError:
        return materials(mp.m.get(section_old, section_old))


def draft_files() -> list:
    return sorted((HARNESS / "25_剧本").glob("**/跑团草稿.md"))


def draft_section(path: Path) -> str | None:
    m = re.search(r"(?:^|/)ch(\d+)/(?:[^/]+/)?sec(\d+)/", path.relative_to(HARNESS).as_posix())
    if not m:
        return None
    rows = run_cypher(f"MATCH (ch:Chapter)-[:has_section]->(s:Section) WHERE ch.chapter_no = {int(m.group(1))} "
                      f"AND s.section_no = {int(m.group(2))} RETURN toString(s.id) AS id LIMIT 1")
    return rows[0]["id"] if rows else None


def header_rows(text: str) -> list:
    """指纹头里的行：(行号, kind, 素材 id, 指纹)。与 fingerprint._header_rows 同一块的识别。"""
    m = re.search(r"<!--\s*取材指纹.*?-->", text, re.S)
    if not m:
        return []
    out = []
    base = text[:m.start()].count("\n")
    for off, line in enumerate(m.group(0).splitlines()):
        h = HDR_LINE.match(line)
        if h:
            out.append((base + off, h.group(1), h.group(2), h.group(4)))
    return out


def draft_state(rows: list, hdr: list) -> dict:
    current = {str(r["id"]): fp_mod.fingerprint(r) for r in rows}
    fresh, changed, deleted = [], [], []
    for _ln, _kind, sid, fpv in hdr:
        if sid not in current:
            deleted.append(sid)
        elif current[sid] != fpv:
            changed.append(sid)
        else:
            fresh.append(sid)
    return {"fresh": sorted(fresh), "changed": sorted(changed), "deleted": sorted(deleted)}


# ---------------------------------------------------------------- 基线

def take_baseline() -> dict:
    nodes, edges = load_graph()
    mp = Map({r["id"]: to_hexid(r["id"]) for r in nodes if not is_hexid(r["id"])})
    print(f"节点 {len(nodes)}，边 {len(edges)}；待换 id 的节点 {len(mp.m)}")
    key_rows = run_cypher("MATCH (l:LineAudio) WHERE l.voice_key IS NOT NULL OR l.master_path IS NOT NULL "
                          "RETURN l.voice_key AS vk, l.master_path AS mp ORDER BY l.voice_key LIMIT 2000")
    manifest = ASSET / "99_game" / "data" / "manifest.json"
    man = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    anim = json.loads((ASSET / "99_game" / "data" / "portrait_anims.json").read_text(encoding="utf-8"))
    missing_paths = Counter()
    for r in nodes:
        for k, v in (r["p"] or {}).items():
            if k.endswith("_path") and isinstance(v, str) and v and not (ASSET / v).exists():
                missing_paths[f"{r['label']}.{k}"] += 1
    drafts = []
    for p in draft_files():
        text = p.read_text(encoding="utf-8")
        sec = draft_section(p)
        hdr = header_rows(text)
        if not sec or not hdr:
            drafts.append({"path": p.relative_to(HARNESS).as_posix(), "section": sec, "skipped": "无指纹头或查不到对应节"})
            continue
        drafts.append({"path": p.relative_to(HARNESS).as_posix(), "section": sec,
                       **draft_state(materials(sec), hdr)})
    base = {
        "taken_at": now(), "nodes": len(nodes), "edges": len(edges),
        "edge_counts": dict(sorted(Counter(e["t"] for e in edges).items())),
        "mapping": mp.m,
        "keys": {
            "manifest": {k: sorted(v.keys()) for k, v in man.items() if isinstance(v, dict)},
            "anims": sorted((anim.get("actions") or anim).keys()),
            "chapter_files": sorted(x.name for x in (ASSET / "99_game" / "data" / "chapters").glob("*.json")),
            "voice": sha(json.dumps(key_rows, ensure_ascii=False, sort_keys=True).encode("utf-8")),
            "sound_files": sorted(x.relative_to(ASSET).as_posix() for x in (ASSET / "15_声音").glob("**/*.wav")),
        },
        "missing_paths": dict(missing_paths),
        "drafts": drafts,
    }
    BASE_PATH.write_text(json.dumps(base, ensure_ascii=False, indent=1), encoding="utf-8")
    n_stale = sum(1 for d in drafts if d.get("changed") or d.get("deleted"))
    print(f"基线已存 {BASE_PATH.name}：草稿 {sum(1 for d in drafts if 'fresh' in d)} 份，其中迁移前就 stale 的 {n_stale} 份；"
          f"路径属性指向的文件缺失 {sum(missing_paths.values())} 条（既有状态，迁移后不得增多）")
    return base


def check_baseline_fresh(base: dict, nodes) -> None:
    """基线之后图有没有变：节点集合必须与基线逐一对应，否则重新采集。"""
    cur_hex = {r["id"] for r in nodes if is_hexid(r["id"])}
    cur_raw = {r["id"] for r in nodes if not is_hexid(r["id"])}
    inv = {v: k for k, v in base["mapping"].items()}
    ok = (len(nodes) == base["nodes"] and cur_raw <= set(base["mapping"])
          and all(h in inv for h in cur_hex) and {inv[h] for h in cur_hex}.isdisjoint(cur_raw))
    if not ok:
        raise SystemExit("!! 图在基线采集之后变过（节点数或 id 集合对不上）——先重新 baseline 再迁移")


# ---------------------------------------------------------------- 文本

def excluded(repo: str, rel: str) -> bool:
    if repo == "Asset":
        return rel == "CLAUDE.md" or rel.startswith("99_game/data/chapters/")
    if repo == "Dashboard":
        return rel.startswith("data/snapshots/")
    if repo == "Harness":
        return rel.startswith("tabletop-dialoguer/scripts/") and bool(
            re.search(r"(^|/)(test_[^/]*\.py|conftest\.py|fake_graph\.py)$", rel))
    return False


def tracked_text_files():
    for repo, root in REPOS:
        out = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", "ls-files", "-z"],
                             capture_output=True).stdout.decode("utf-8", "replace")
        for f in out.split("\0"):
            if not f or excluded(repo, f):
                continue
            p = root / f
            if not p.is_file() or p.suffix.lower() in BIN_EXT or p.stat().st_size > MAX_TEXT_BYTES:
                continue
            data = p.read_bytes()
            if b"\0" in data[:8192]:
                continue
            yield repo, f, p, data


def rewrite_draft(path: Path, text: str, base: dict, mp: Map, plan: dict, dry: bool) -> str:
    """草稿指纹等价重写：迁移前新鲜的行改成按迁移后图值重算的指纹，迁移前就 stale 的不动。调用前 id 已 token 替换。"""
    info = next((d for d in base["drafts"] if d["path"] == path.relative_to(HARNESS).as_posix()), None)
    if not info or "fresh" not in info:
        return text
    inv = {v: k for k, v in mp.m.items()}
    rows = materials_either(info["section"], mp)
    current = {str(r["id"]): fp_mod.fingerprint(r) for r in rows}
    fresh_old = set(info["fresh"])
    lines = text.split("\n")
    changed = 0
    for ln, _kind, sid, fpv in header_rows(text):
        if inv.get(sid, sid) not in fresh_old or sid not in current:
            continue
        if current[sid] != fpv:
            lines[ln] = HDR_LINE.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + current[sid] + m.group(5), lines[ln], count=1)
            changed += 1
    if changed:
        print(f"   指纹等价重写 {path.relative_to(HARNESS).as_posix()}：{changed} 行")
    return "\n".join(lines)


def do_text(base: dict, mp: Map, plan: dict, dry: bool) -> Counter:
    stat, entries = Counter(), []
    draft_set = {p for p in draft_files()}
    for repo, rel, p, data in tracked_text_files():
        text = data.decode("utf-8")
        new, n = mp.retoken(text)
        if not n:
            continue
        if p in draft_set:
            new = rewrite_draft(p, new, base, mp, plan, dry)
        stat[repo] += 1
        stat["tokens"] += n
        if dry:
            continue
        bk = BACKUP_DIR / repo / rel
        if not bk.exists():
            bk.parent.mkdir(parents=True, exist_ok=True)
            bk.write_bytes(data)
        p.write_bytes(new.encode("utf-8"))
        entries.append({"repo": repo, "file": rel, "tokens": n, "sha_before": sha(data), "sha_after": sha(new.encode("utf-8"))})
    if dry:
        print(f"[演练] 文本替换：{dict((k, v) for k, v in stat.items() if k != 'tokens')}，token {stat['tokens']} 个")
        return stat
    plan["steps"].setdefault("text", [])
    done = {e["file"] for e in plan["steps"]["text"]}
    plan["steps"]["text"] += [e for e in entries if e["file"] not in done]
    plan["done"]["text"] = now()
    save_plan(plan)
    return stat


# ---------------------------------------------------------------- 工作区与归档

def raw_run_renames(mp: Map) -> list:
    out = []
    work = CACHE / "work"
    for sub in ("nodes", "endpoints", "out", "test"):
        d = work / sub
        if not d.is_dir():
            continue
        for parent, dirs, files in os.walk(d):
            for name in list(dirs) + files:
                m = re.match(r"^([0-9A-Za-z]{9,11})_", name)
                if m and m.group(1) in mp.m:
                    out.append((Path(parent) / name, Path(parent) / (mp.m[m.group(1)] + name[len(m.group(1)):])))
    logs = work / "logs"
    if logs.is_dir():
        for f in logs.iterdir():
            m = re.match(r"^([0-9A-Za-z]{9,11})_", f.name)
            if m and m.group(1) in mp.m:
                out.append((f, logs / (mp.m[m.group(1)] + f.name[len(m.group(1)):])))
    # 深处在前：目录里的同名 mp4 要在目录本身改名之前改（否则目录一改，文件旧路径就失效）
    return sorted(out, key=lambda p: len(p[0].parts), reverse=True)


def do_misc(mp: Map, plan: dict, dry: bool) -> None:
    renames = [(a, b) for a, b in raw_run_renames(mp) if a.exists() and not b.exists()]
    print(f"工作区运行名改名（原片目录 / 日志 / 散件）：{len(renames)} 个")
    plans = [p for p in (CACHE / "plan.json", CACHE / "plan_night.json") if p.exists()]
    bs = CACHE / "work" / "batch_status.json"
    state = HARNESS / "tabletop-dialoguer" / ".tmp" / "tabletop"
    state_to = state.with_name(state.name + "_pre_hexid_" + STAMP)
    idx = DASH / "data" / "snapshots" / "index.json"
    print(f"清单作废：{[p.name for p in plans]}；batch_status.json {'在' if bs.exists() else '不在'}")
    print(f"跑团状态仓归档：{state.name} → {state_to.name}" + ("（已归档过）" if state_to.exists() and not state.exists() else ""))
    if idx.exists():
        n = len(json.loads(idx.read_text(encoding="utf-8")).get("versions", []))
        print(f"旧快照标记：index.json {n} 条版本")
    if dry:
        return
    for a, b in renames:
        b.parent.mkdir(parents=True, exist_ok=True)
        a.rename(b)
    for p in plans:
        dst = p.with_name(p.name + ".pre_hexid")
        if not dst.exists():
            p.rename(dst)
    if bs.exists():
        (BACKUP_DIR / "work").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(bs, BACKUP_DIR / "work" / bs.name)
        bs.unlink()
    if state.exists():
        if state_to.exists():
            raise SystemExit(f"!! 归档目标已存在：{state_to}")
        state.rename(state_to)
    if idx.exists():
        (BACKUP_DIR / "Dashboard").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(idx, BACKUP_DIR / "Dashboard" / "snapshots_index.json")
        data = json.loads(idx.read_text(encoding="utf-8"))
        for v in data.get("versions", []):
            note = "hexid 迁移前（勿直接导入）"
            if note not in (v.get("note") or ""):
                v["note"] = ((v.get("note") + "；") if v.get("note") else "") + note
        idx.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    plan["steps"]["misc"] = {"renames": len(renames), "plans": [p.name for p in plans],
                             "state_archived": str(state_to), "snapshots_marked": idx.exists()}
    plan["done"]["misc"] = now()
    save_plan(plan)


# ---------------------------------------------------------------- verify

def verify(base: dict, mp: Map) -> int:
    fails, notes = [], []

    def ck(ok: bool, msg: str, detail: str = "") -> None:
        print(("  ok   " if ok else "  FAIL ") + msg + (f"—— {detail}" if detail and not ok else ""))
        if not ok:
            fails.append(msg)

    nodes, edges = load_graph()
    ids = [r["id"] for r in nodes]
    print("verify：")
    # 1 全库形态
    bad = [i for i in ids if not is_hexid(i)]
    ck(not bad, f"1 全库 id 都是 16 位小写 hex（{len(ids) - len(bad)}/{len(ids)}）", str(bad[:5]))
    # 2 纯数字 id 仍是字符串
    numeric = [r for r in nodes if isinstance(r["id"], str) and r["id"].isdigit()]
    not_str = [r["label"] for r in numeric if not isinstance(r["p"].get("id"), str)]
    ck(len(numeric) == sum(1 for v in mp.m.values() if v.isdigit()) and not not_str,
       f"2 {len(numeric)} 个纯数字 id 在图里仍是字符串", str(not_str[:5]))
    notes.append("2b 人工：Dashboard 挑一条 scene_block_id 是纯数字的台词行编辑保存一次，读回仍是字符串")
    # 3 唯一
    dup = [k for k, v in Counter(ids).items() if v > 1]
    per_label_bad = []
    for lb in labels_with_nodes():
        rows = run_cypher(f"MATCH (n:{lb}) WITH n.id AS i, count(*) AS c WHERE c > 1 RETURN i LIMIT 5")
        per_label_bad += rows
    ck(not dup and not per_label_bad, "3 id 全库唯一（含四个没有唯一约束的标签）", str((dup + per_label_bad)[:5]))
    # 4 图内属性值复扫
    left = Counter()
    for r in nodes:
        for k, v in (r["p"] or {}).items():
            if k != "id" and mp.has_old_token(v):
                left[f"{r['label']}.{k}"] += 1
    for r in edges:
        for k, v in (r["p"] or {}).items():
            if mp.has_old_token(v):
                left[f"{r['t']}.{k}"] += 1
    ck(not left, "4 图内任何节点 / 边的字符串属性值里不再有旧 id", str(dict(left)))
    # 5 引用完整
    c1 = run_cypher("MATCH (l:LineAudio) WHERE l.scene_block_id IS NOT NULL AND NOT (l.scene_block_id =~ '[0-9a-f]{16}') "
                    "RETURN count(l) AS c LIMIT 1")[0]["c"]
    c2 = run_cypher("MATCH (l:LineAudio) WHERE l.scene_block_id IS NOT NULL AND NOT EXISTS { MATCH (s:Scene {id: l.scene_block_id}) } "
                    "RETURN count(l) AS c LIMIT 1")[0]["c"]
    ck(c1 == 0 and c2 == 0, "5a scene_block_id 全部指向存在的 Scene", f"{c1} 个非 hexid，{c2} 个查不到")
    e_bad = []
    for e in run_cypher("MATCH (e:Event) WHERE e.condition IS NOT NULL AND e.condition <> '' RETURN toString(e.id) AS id, e.condition AS c LIMIT 500"):
        for cid in re.findall(r"choice:([A-Za-z0-9]+)\[", e["c"] or ""):
            if not run_cypher(f"MATCH (x:Choice {{id: {q(cid)}}}) RETURN count(x) AS c LIMIT 1")[0]["c"]:
                e_bad.append((e["id"], cid))
    ck(not e_bad, "5b condition 里的 Choice id 全部存在", str(e_bad[:5]))
    ill = run_cypher("MATCH ()-[r:relation]->() WHERE r.illus IS NOT NULL "
                     "RETURN r.illus AS i, EXISTS { MATCH (t:IllusDesign {id: r.illus}) } AS ok LIMIT 20")
    ck(all(x["ok"] for x in ill), "5c relation.illus 指向存在的 IllusDesign", str(ill))
    loc = run_cypher("MATCH (l:Location) WHERE l.name CONTAINS '占位·' "
                     "RETURN split(l.name, '占位·')[-1] AS suf LIMIT 100")
    loc_bad = [x["suf"] for x in loc if not run_cypher(f"MATCH (c:Character {{id: {q(x['suf'])}}}) RETURN count(c) AS c LIMIT 1")[0]["c"]]
    ck(not loc_bad, "5d 占位 Location 名的后缀指向存在的 Character", str(loc_bad[:5]))
    # 6 路径属性指向的文件
    missing = Counter()
    for r in nodes:
        for k, v in (r["p"] or {}).items():
            if k.endswith("_path") and isinstance(v, str) and v and not (ASSET / v).exists():
                missing[f"{r['label']}.{k}"] += 1
    base_missing = base.get("missing_paths") or {}
    grew = {k: v for k, v in missing.items() if v > base_missing.get(k, 0)}
    ck(not grew, f"6 路径属性指向的文件缺失 {sum(missing.values())} 条（基线 {sum(base_missing.values())}，没有增多）", str(grew))
    # 7 盘面无裸 id 命名
    named = []
    for d in ("06_角色美术", "14_声音设计"):
        for x in (ASSET / d).iterdir():
            if RAW_ID.match(x.name) and x.name != x.name.lower():
                named.append(x.name)
    for x in (ASSET / "06_角色美术").glob("**/立绘/*"):
        if RAW_ID.match(x.stem) and x.stem != x.stem.lower():
            named.append(x.name)
    ck(not named, "7 盘面没有以裸 id 命名的文件 / 目录", str(named[:5]))
    # 8 文本
    left_files = Counter()
    for repo, rel, _p, data in tracked_text_files():
        _n, k = mp.retoken(data.decode("utf-8"))
        if k:
            left_files[f"{repo}/{rel}"] = k
    ck(not left_files, "8 已跟踪文本文件里不再有旧 id（旧快照 / Harness 测试夹具 / CLAUDE.md 除外）", str(dict(list(left_files.items())[:5])))
    # 9 ink 与草稿指纹
    scene_ids = {r["id"] for r in run_cypher("MATCH (s:Scene) RETURN toString(s.id) AS id LIMIT 1000")}
    ink_bad = []
    for ink in (ASSET / "25_剧本").glob("**/台词.ink"):
        for b in re.findall(r"^===\s+(\S+)", ink.read_text(encoding="utf-8"), re.M):
            if b not in scene_ids:
                ink_bad.append((ink.name, b))
    ck(not ink_bad, "9a 台词.ink 的块头全部是图上 Scene id", str(ink_bad[:5]))
    draft_bad = []
    for d in base["drafts"]:
        if "fresh" not in d:
            continue
        p = HARNESS / d["path"]
        st = draft_state(materials_either(d["section"], mp), header_rows(p.read_text(encoding="utf-8")))
        if st["changed"] != sorted(mp.m.get(x, x) for x in d["changed"]) or st["deleted"] != sorted(mp.m.get(x, x) for x in d["deleted"]):
            draft_bad.append(d["path"])
    ck(not draft_bad, "9b 21 份跑团草稿的指纹自检结果与迁移前基线逐一相同", str(draft_bad))
    notes.append("9c 基线里迁移前就 stale 的草稿：" + (", ".join(d["path"] for d in base["drafts"] if d.get("changed") or d.get("deleted")) or "无"))
    # 10 键基线与拓扑
    man = json.loads((ASSET / "99_game" / "data" / "manifest.json").read_text(encoding="utf-8"))
    keys_ok = all(sorted(v.keys()) == base["keys"]["manifest"].get(k) for k, v in man.items() if isinstance(v, dict))
    anim = json.loads((ASSET / "99_game" / "data" / "portrait_anims.json").read_text(encoding="utf-8"))
    keys_ok = keys_ok and sorted((anim.get("actions") or anim).keys()) == base["keys"]["anims"]
    keys_ok = keys_ok and sorted(x.name for x in (ASSET / "99_game" / "data" / "chapters").glob("*.json")) == base["keys"]["chapter_files"]
    keys_ok = keys_ok and sorted(x.relative_to(ASSET).as_posix() for x in (ASSET / "15_声音").glob("**/*.wav")) == base["keys"]["sound_files"]
    key_rows = run_cypher("MATCH (l:LineAudio) WHERE l.voice_key IS NOT NULL OR l.master_path IS NOT NULL "
                          "RETURN l.voice_key AS vk, l.master_path AS mp ORDER BY l.voice_key LIMIT 2000")
    keys_ok = keys_ok and sha(json.dumps(key_rows, ensure_ascii=False, sort_keys=True).encode("utf-8")) == base["keys"]["voice"]
    ck(keys_ok, "10a 键基线不变（manifest 五段键 / 动画清单键 / 章文件名 / 15_声音 文件 / voice_key 与 master_path）")
    ec = dict(sorted(Counter(e["t"] for e in edges).items()))
    ck(len(nodes) == base["nodes"] and len(edges) == base["edges"] and ec == base["edge_counts"],
       f"10b 节点 {len(nodes)} / 边 {len(edges)}，各边型条数与迁移前相同")
    # 11 原片目录运行名
    run_bad = []
    for raw in (CACHE / "work" / "nodes").glob("*/raw"):
        subs = [x for x in raw.iterdir() if x.is_dir()]
        if len(subs) != 1 or not re.match(r"^[0-9a-f]{16}_L\d+", subs[0].name):
            run_bad.append(raw.parent.name)
    ck(not run_bad, f"11 {len(list((CACHE / 'work' / 'nodes').glob('*/raw')))} 个原片目录各恰有一个运行名前缀为 hexid 的子目录", str(run_bad[:5]))
    notes.append("12 人工：两仓各新建一个测试节点确认是 hexid 后删除；三仓测试；Dashboard 总览 / 看板 / 审阅页冒烟；"
                 "standing_anchor.py check；graph.py show；preflight.py --consensus")
    for n in notes:
        print("  ..   " + n)
    print(f"\n[verify] FAIL {len(fails)}")
    for f in fails:
        print("   " + f)
    return 1 if fails else 0


# ---------------------------------------------------------------- rollback

def do_rollback(plan: dict, plan_path: Path) -> None:
    base = load_baseline()
    inv = {v: k for k, v in base["mapping"].items()}
    steps = plan.get("steps", {})
    print("回滚按 text → graph → fs → misc 的逆序做；前提是 apply 之后没有任何新写入（新建的 hexid 节点不在映射里，回滚不到）。")
    if input("确认冻结窗口内、无新写入，继续回滚？输入 yes：").strip() != "yes":
        raise SystemExit("已取消")
    # 文本：写回备份
    skipped = 0
    for e in steps.get("text", []):
        p = dict(REPOS)[e["repo"]] / e["file"]
        bk = BACKUP_DIR / e["repo"] / e["file"]
        if not bk.exists() or not p.exists() or sha(p.read_bytes()) != e["sha_after"]:
            skipped += 1
            continue
        p.write_bytes(bk.read_bytes())
    print(f"文本写回 {len(steps.get('text', [])) - skipped} 份，跳过 {skipped} 份（备份缺失或文件在迁移后被改过）")
    # 图 id
    by_label = defaultdict(list)
    for e in steps.get("graph_ids", []):
        by_label[e["label"]].append((e["new"], e["old"]))
    for lb, v in by_label.items():
        for i in range(0, len(v), BATCH):
            chunk = v[i:i + BATCH]
            maps = ", ".join("{n: %s, o: %s}" % (q(n), q(o)) for n, o in chunk)
            run_write([f"UNWIND [{maps}] AS m MATCH (x:{lb} {{id: m.n}}) SET x.id = m.o;"])
    print(f"图 id 逆写 {sum(len(v) for v in by_label.values())} 个")
    # 图属性
    for key, mk in (("graph_embed", None), ("graph_paths", None)):
        rows = steps.get(key, [])
        for i in range(0, len(rows), BATCH):
            chunk = rows[i:i + BATCH]
            stmts = []
            by = defaultdict(list)
            for r in chunk:
                where = r.get("where") or r["label"]
                by[(where, r["prop"], "b_old" in r and r["b_old"] is not None)].append(r)
            for (where, prop, is_edge), rs in by.items():
                if is_edge:
                    maps = ", ".join("{a: %s, b: %s, v: %s}" % (q(r["a_old"]), q(r["b_old"]), q(r["old"])) for r in rs)
                    stmts.append(f"UNWIND [{maps}] AS m MATCH (x {{id: m.a}})-[r:{where}]->(y {{id: m.b}}) SET r.{prop} = m.v;")
                else:
                    maps = ", ".join("{a: %s, v: %s}" % (q(r.get("node_old") or r["a_old"]), q(r["old"])) for r in rs)
                    stmts.append(f"UNWIND [{maps}] AS m MATCH (n:{where} {{id: m.a}}) SET n.{prop} = m.v;")
            if stmts:
                run_write(stmts)
    print(f"图属性逆写 {len(steps.get('graph_embed', [])) + len(steps.get('graph_paths', []))} 条")
    # 盘
    moved = 0
    for e in reversed(steps.get("fs", [])):
        new, old = ASSET / e["new"], ASSET / e["old"]
        if new.exists() and not old.exists():
            old.parent.mkdir(parents=True, exist_ok=True)
            new.rename(old)
            moved += 1
    print(f"盘逆挪 {moved} 个")
    # misc
    bs_bk = BACKUP_DIR / "work" / "batch_status.json"
    if bs_bk.exists():
        shutil.copyfile(bs_bk, CACHE / "work" / "batch_status.json")
    idx_bk = BACKUP_DIR / "Dashboard" / "snapshots_index.json"
    if idx_bk.exists():
        shutil.copyfile(idx_bk, DASH / "data" / "snapshots" / "index.json")
    state = HARNESS / "tabletop-dialoguer" / ".tmp" / ("tabletop_pre_hexid_" + STAMP)
    if state.exists():
        state.rename(state.with_name("tabletop"))
    for a, b in raw_run_renames(Map(inv)):
        if a.exists() and not b.exists():
            a.rename(b)
    print("misc 已逆（清单文件后缀、batch_status、快照标记、状态仓、原片目录名——未逐项核对，请人工看一眼）")
    print("别忘了代码也要回滚：from_hexid 的幂等行、生成器默认值。")


# ---------------------------------------------------------------- 入口

def main() -> int:
    ap = argparse.ArgumentParser(description="图内节点 id 从裸 Base62 换成 hexid（一次性迁移）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="通用扫描：图内属性值里嵌着的旧 id，对照白名单")
    sub.add_parser("baseline", help="采集迁移前基线（键 / 拓扑 / 草稿指纹）")
    sub.add_parser("plan", help="演练：扫描与统计，不改任何东西")
    a = sub.add_parser("apply", help="执行一步")
    a.add_argument("--step", required=True, choices=("fs", "graph", "text", "misc"))
    sub.add_parser("verify", help="断言清单")
    r = sub.add_parser("rollback", help="逆序回滚")
    r.add_argument("plan", nargs="?", default=str(PLAN_PATH))
    args = ap.parse_args()

    if args.cmd == "baseline":
        take_baseline()
        return 0

    nodes, edges = load_graph()

    if args.cmd == "scan":
        # 冻结前就能独立跑：映射直接从当前图现算
        mp0 = Map({r["id"]: to_hexid(r["id"]) for r in nodes if not is_hexid(r["id"])})
        hits, path_hits, outside = scan_graph_embed(nodes, edges, mp0)
        print("图内属性值里嵌着裸 id 的面（当前图）：")
        for k, v in sorted(hits.items()):
            print(f"   {'边 ' if k[0] == 'relation' else ''}{k[0]}.{k[1]} × {len(v)}")
        for k, v in sorted(path_hits.items()):
            print(f"   {k[0]}.{k[1]} × {len(v)}（路径属性）")
        assert_whitelist(outside, "scan")
        print("命中全部落在白名单内。")
        return 0

    base = load_baseline()
    mp = Map(base["mapping"])
    if args.cmd in ("plan", "apply"):
        check_baseline_fresh(base, nodes)
    hits, path_hits, outside = scan_graph_embed(nodes, edges, mp)

    if args.cmd == "plan":
        assert_whitelist(outside, "plan")
        print(f"== 演练（不改任何东西）==\n基线 {BASE_PATH.name}：节点 {base['nodes']}，待换 id 见下")
        moves = fs_moves(nodes, mp)
        print(f"S1 盘：待改名 {len(moves)} 个文件")
        print("   " + "；".join(f"{k} × {v}" for k, v in sorted(Counter(m[2] for m in moves).items())))
        do_fs_moves(moves, load_plan(), dry=True)
        do_graph_paths(path_hits, load_plan(), dry=True)
        do_graph_embed(hits, load_plan(), dry=True)
        do_graph_ids(nodes, mp, load_plan(), dry=True)
        do_text(base, mp, load_plan(), dry=True)
        do_misc(mp, load_plan(), dry=True)
        print("演练完毕。顺序：apply --step fs → graph →《人工代码翻转》→ text → misc → verify。")
        return 0
    if args.cmd == "apply":
        assert_whitelist(outside, f"apply --step {args.step}")
        plan = load_plan()
        if args.step == "fs":
            moves = fs_moves(nodes, mp)
            print(f"S1 盘：改名 {len(moves)} 个 → {dict(do_fs_moves(moves, plan, dry=False))}")
        elif args.step == "graph":
            print("S2a 路径属性…")
            n1 = do_graph_paths(path_hits, plan, dry=False)
            print("S2b 内嵌 id 属性…")
            n2 = do_graph_embed(hits, plan, dry=False)
            print("S2c SET n.id…")
            n3 = do_graph_ids(load_graph()[0], mp, plan, dry=False)
            print(f"图迁移完成：路径 {n1}，内嵌 {n2}，id {n3}。\n"
                  ">>> 现在做代码翻转（实施文档 S2d），做完再 apply --step text。")
        elif args.step == "text":
            if any(not is_hexid(r["id"]) for r in nodes):
                raise SystemExit("!! 图里还有裸 id——先 apply --step graph，再做代码翻转，最后才做文本替换")
            stat = do_text(base, mp, plan, dry=False)
            print(f"S3 文本：{dict((k, v) for k, v in stat.items() if k != 'tokens')}，token {stat['tokens']} 个")
        else:
            do_misc(mp, plan, dry=False)
            print("S4 完成。接着跑 verify。")
        return 0
    if args.cmd == "verify":
        return verify(base, mp)
    if args.cmd == "rollback":
        do_rollback(json.loads(Path(args.plan).read_text(encoding="utf-8")), Path(args.plan))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())

"""fingerprint.py — 小说.md 取材指纹的生成与自检(生成与自检同源,杜绝双入口不一致)。

归一化规则(改这里 = 改所有已产消费文件的新鲜度判据,慎动;已落盘文件需重产指纹):
  Event: '|'.join(title, start_time, type, ending_kind, condition)
  SubEvent: '|'.join(title, start_time, end_time, description)   ← 演出内容的唯一载体,拍的新增/改写/删除都算 stale
  Info(事件 Info / 固有 Info 统一 kind 令牌): '|'.join(title, content, knowledge_level)
        行里带 start_time(事件未刻画的事实开始为真的时刻,记在 Info 节点上)时再接一段 '|' + start_time;
        没有这一段的行(固有 Info、挂 establishes 的事件 Info)归一化串与此前逐位相同,存量指纹头零 stale
  每字段 strip,None/缺失 → 空串;整体 utf-8 后 sha256 取前 16 位 hex。
  旧指纹头的 `hook` 行按 `info` 归一读入(hash 算法不变,存量文件零 stale)。

素材 JSON 输入(cypher_exec --json 的查询产物,数组;行内 kind 或 label 二选一):
  [{"kind":"event","id":"…","title":"…",…},
   {"kind":"sub","id":"…","title":"…","start_time":"…","end_time":"…","description":"…"},
   {"kind":"info","id":"…","title":"…","content":"…","knowledge_level":3,"intensity":"E"}]
  intensity 可选 E/S(缺省 E)。event / sub 只进指纹,不参与新鲜度与邻检门禁。

用法:
  gen   产完整头部块(含 <!-- --> 包裹,直接嵌入小说.md 头部);--ids 只圈**实际取用**的素材子集
        (指纹=「使用的」而非「圈定的全部」,无关素材修订不误 stale 本节)。
        --ids 条目可带强度后缀 `id:E` / `id:S`(info 行;裸 id 缺省 E,event 行忽略强度):
        python fingerprint.py gen --in materials.json --at chNN/secMM [--ids id1:E,id2:S,…]
        [--root 25_剧本] [--force]   # 或 stdin 传 JSON
        落盘硬门禁(乱序写作防护):本节取用的每条 info,按 prior=(本节,标记强度)
        重算**节号序中下一个已写消费节**的档位(most_recent_wins 使影响半径恒为 1),
        下游按序重放不容其标记强度 → 拒绝落盘(退出码 2,明细走 stderr),降 S/剔除后重跑;
        确要硬写加 --force(放行并 stderr 留痕)。自由节排序按 mtime,不门禁。
  check 自检小说.md 头部清单 vs 当前素材:退出码 0=新鲜 / 1=stale(stdout 报告明细):
        python fingerprint.py check --novel 小说.md --in materials.json
        stale 判定 = 已记素材 hash 不等 / 已记素材被删 / 图上新增了头部未记的 sub(拍);圈定内未标注的不算 stale(未使用是常态)。
        按 id 比对,不看 kind 令牌:id 是全局唯一的雪花键,令牌只是行形状的投影——
        事件/固有 Info 统一 info 令牌(同款哈希字段),类别互换不影响指纹。
  consumed 扫描 root 下全部小说.md 指纹头部的 info 行,输出「id → 消费它的小说路径列表」
        JSON 映射(裸映射,调度/对账用)。--ids 只查给定子集:
        python fingerprint.py consumed [--root 25_剧本] [--ids id1,…]
  freshness 新鲜度计算(info 新鲜度算法,2026-11-11 方案):
        对 --in 素材中的每条 info,按「最近一次消费点 → --at 节」的间隔 Δ 算
        R = base × 2^(−Δ/h)(上次消费 E:base=1.0 / S:base=S_RESET),F = round(100×(1−R)),
        并给允许档位 explicit/side/blocked。--at 接受 chNN/secMM 相对形态或小说.md 路径:
        python fingerprint.py freshness --in materials.json --at ch02/sec06 [--root 25_剧本]

新鲜度参数表(方案定稿;改这里 = 全部小说的裁量档位变):
  BASE=100  S_RESET=0.6  H_BY_KL={1:12, 2:6, 3:3}  档位 F≥70 正面可 / ≥30 仅侧面 / <30 禁释放
  全局阅读序 = 目录序 chNN/secMM;自由节(自由节/secMM,无章位次)排在全部已组章节之后(按 mtime),
  其作为消费点 Δ 按 0 计(不给恢复);旧指纹头无强度标记 → 视为 E(保守)。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

KIND_FIELDS: dict[str, tuple[str, ...]] = {
    "event": ("title", "start_time", "type", "ending_kind", "condition"),
    "sub": ("title", "start_time", "end_time", "description"),
    "info": ("title", "content", "knowledge_level"),
}
# freshness 管制对象(info);event / sub 不参与
FRESHNESS_KINDS = {"info"}

# ── 新鲜度参数表(集中一处,改这里全生效) ──────────────────────────────
F_BASE = 100          # 百分制基准
S_RESET = 0.6         # 侧面消费后的记忆基线(正面重置到 1.0)
H_BY_KL = {1: 12, 2: 6, 3: 3}   # kl → 半衰期(节)
F_ALLOW_EXPLICIT = 70  # F ≥ 此值:正面/侧面均可
F_ALLOW_SIDE = 30      # F ≥ 此值:仅侧面;再低禁释放

HEADER_OPEN = "<!-- 取材指纹(chapter-novelist 生成,chapter-dialoguer 自检;变动=重写小说+作废定稿)"
HEADER_OPEN_TABLETOP = "<!-- 取材指纹(tabletop-dialoguer 生成,chapter-dialoguer 自检;变动=重跑跑团+作废定稿)"
# 存量 小说.md 头部与 HEADER_OPEN 严格匹配——该常量永不能改;跑团草稿走 TABLETOP 变体
STEM_FILES = ("小说.md", "跑团草稿.md")  # 指纹消费文件的文件名集(freshness/consumed 扫描范围)
HEADER_RE = re.compile(r"^(event|sub|hook|info)\s+(\S+)\s+([0-9a-f]{16})(?:\s+([ES]))?\s*(.*)$")


def _norm_kind(kind: str) -> str:
    return "info" if kind == "hook" else kind
PATH_ORDER_RE = re.compile(r"(?:^|/)(ch(\d+))(?:/|\\)(sec(\d+))")
FREE_RE = re.compile(r"(?:^|/)自由节(?:/|\\)(sec(\d+))")


def _kind(row: dict) -> str | None:
    k = str(row.get("kind") or row.get("label") or "").strip().lower()
    k = _norm_kind(k)
    return k if k in KIND_FIELDS else None


def fingerprint(row: dict) -> str:
    kind = _kind(row)
    if kind is None:
        raise ValueError(f"未知素材 kind/label: {row!r}")
    norm = "|".join("" if row.get(f) is None else str(row.get(f)).strip() for f in KIND_FIELDS[kind])
    if kind == "info":
        # 事件未刻画的事实带开始为真的时刻(Info.start_time):追加进哈希,改它 = 变动。
        # 没有这一段的行归一化串不变,存量指纹头零 stale
        start = "" if row.get("start_time") is None else str(row.get("start_time")).strip()
        if start:
            norm += "|" + start
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _materials(text: str) -> list[dict]:
    rows = json.loads(text)
    if not isinstance(rows, list):
        raise SystemExit("素材 JSON 顶层必须是数组(cypher_exec --json 单语句输出)")
    out = []
    for row in rows:
        if _kind(row) is None or not row.get("id"):
            continue  # 容错跳过非 event/sub/info 行(圈定查询可能带出别的列)
        out.append(row)
    return out


def _line(kind: str, row: dict, fp: str, intensity: str | None = None) -> str:
    # event / sub / info 左对齐到 6 列:令牌 + 间隔后 id 起始列一致(7 列)
    tok = f" {intensity}" if (intensity and kind == "info") else ""
    return f"{kind.ljust(6)} {row['id']} {fp}{tok} {str(row.get('title') or '')}"


def _scan_stems(root: str) -> list[str]:
    """扫描 root 下全部带指纹的消费文件(小说.md 存量 + 跑团草稿.md 现行),排序去重。"""
    import glob
    import os

    seen: set[str] = set()
    for name in STEM_FILES:
        for p in glob.glob(os.path.join(root, "**", name), recursive=True):
            seen.add(p)
    return sorted(seen)


def cmd_gen(rows: list[dict], ids: dict[str, str] | None, root: str | None = None,
            at: str | None = None, force: bool = False, target: str = "novel") -> int:
    if root is not None and at is not None:
        id_map = ids
        if id_map is None:
            id_map = {str(r["id"]): str(r.get("intensity") or "E").upper()
                      for r in rows if _kind(r) in FRESHNESS_KINDS}
        violations = _gate_next_consumption(rows, id_map, root, at)
        if violations:
            print(f"邻检门禁违规 {len(violations)} 条,拒绝落盘(降 S/剔除后重跑,或 --force 放行):",
                  file=sys.stderr)
            for v in violations:
                print(v, file=sys.stderr)
            if not force:
                return 2
            print("--force:违规放行(留痕)", file=sys.stderr)
    if ids is not None:
        want = set(ids)
        have = {str(r["id"]) for r in rows}
        missing = want - have
        if missing:
            raise SystemExit(f"--ids 指定的素材不在输入 JSON 中: {sorted(missing)}")
        rows = [r for r in rows if str(r["id"]) in want]
    if not rows:
        raise SystemExit("素材为空:圈定查询未命中任何 event/info 行(或 --ids 过滤后为空)")
    lines = [HEADER_OPEN_TABLETOP if target == "tabletop" else HEADER_OPEN]
    for row in rows:
        kind = _kind(row)
        assert kind is not None  # _materials 已滤
        intensity = None
        if kind == "info":
            if ids is not None:
                intensity = ids.get(str(row["id"]), "E")
            else:
                intensity = str(row.get("intensity") or "E").upper()
            if intensity not in ("E", "S"):
                intensity = "E"
        lines.append(_line(kind, row, fingerprint(row), intensity))
    lines.append("-->")
    print("\n".join(lines))
    return 0


def _header_rows(novel_text: str) -> list[tuple[str, str, str]]:
    """解析小说.md 头部取材指纹块(第一个 <!-- 取材指纹 … --> 之间)。"""
    m = re.search(r"<!--\s*取材指纹.*?-->", novel_text, re.S)
    if not m:
        raise SystemExit("文件头部未找到「取材指纹」块——旧版或手删,需重跑创作段(novelist 存量 / tabletop 现行)重产")
    out = []
    for line in m.group(0).splitlines():
        hit = HEADER_RE.match(line.strip())
        if hit:
            out.append((_norm_kind(hit.group(1)), hit.group(2), hit.group(3)))
    return out


def cmd_check(rows: list[dict], novel_path: str) -> int:
    # 按 id 比对,不看 kind 令牌:id 是全局唯一的雪花键,令牌只是 Info 类别的投影
    # (统一 info 令牌:事件/固有 Info 同款哈希字段)。同一 id 在素材里出现两次时哈希相同(字段同构),后到覆盖无影响。
    current = {str(r["id"]): fingerprint(r) for r in rows}
    old: dict[str, str] = {}
    old_kinds: dict[str, str] = {}
    for kind, sid, fp in _header_rows(open(novel_path, encoding="utf-8").read()):
        old[sid] = fp
        old_kinds[sid] = kind

    changed = [sid for sid, fp in old.items() if sid in current and current[sid] != fp]
    deleted = sorted(sid for sid in old if sid not in current)
    # 拍一律全量记入指纹头,所以「图上有、头部无」的 sub = 草稿产出之后新拆出的拍(其余素材未标注属常态,唯 sub 例外)
    added = sorted(str(r["id"]) for r in rows if _kind(r) == "sub" and str(r["id"]) not in old)

    if not (changed or deleted or added):
        print(f"新鲜:已记取材 {len(old)} 条素材指纹全部一致(圈定共 {len(current)} 条,未标注 {len(current) - len(old)} 条未使用属常态)")
        return 0
    print("STALE——需重跑创作段(novelist 存量重写小说 / tabletop 重跑跑团;均作废定稿):")
    for sid in changed:
        print(f"  变动  {old_kinds[sid]} {sid}:头部 {old[sid]} → 当前 {current[sid]}")
    for sid in deleted:
        print(f"  已删  {old_kinds[sid]} {sid}:头部有、图上无")
    for sid in added:
        print(f"  新增  sub {sid}:图上有、头部无")
    return 1


def cmd_consumed(root: str, ids: set[str] | None) -> int:
    """扫描 root 下全部指纹消费文件(小说.md + 跑团草稿.md)头部,汇总 id → 消费路径列表。"""
    novels = _scan_stems(root)
    mapping: dict[str, list[str]] = {}
    for path in novels:
        try:
            rows = _header_rows(open(path, encoding="utf-8").read())
        except SystemExit:
            continue  # 无指纹块的旧流程小说(如 ch00 存档)跳过
        for kind, sid, _fp in rows:
            if kind not in FRESHNESS_KINDS:
                continue
            mapping.setdefault(sid, []).append(path.replace("\\", "/"))
    if ids is not None:
        mapping = {k: v for k, v in mapping.items() if k in ids}
    print(json.dumps(mapping, ensure_ascii=False, indent=2))
    return 0


# ── freshness:全局节序 + 指数衰减 ────────────────────────────────────

def _sec_order_key(path: str, free_mtime: dict[str, float]):
    """小说路径 → 全局排序键。chNN/secMM → (0, NN, MM);自由节 → (1, mtime, sec) 排全部章节后。"""
    p = path.replace("\\", "/")
    m = PATH_ORDER_RE.search(p)
    if m:
        return (0, int(m.group(2)), int(m.group(4)))
    f = FREE_RE.search(p)
    if f:
        return (1, free_mtime.get(p, 0.0), int(f.group(2)))
    return None


def _header_rows_full(novel_text: str) -> list[tuple[str, str, str, str | None]]:
    """同 _header_rows,但带强度标记(无标记的旧头返回 None → 按 E 处理)。"""
    m = re.search(r"<!--\s*取材指纹.*?-->", novel_text, re.S)
    if not m:
        raise SystemExit("无指纹块")
    out = []
    for line in m.group(0).splitlines():
        hit = HEADER_RE.match(line.strip())
        if hit:
            out.append((_norm_kind(hit.group(1)), hit.group(2), hit.group(3), hit.group(4)))
    return out


def _at_key_of(at: str) -> tuple:
    """--at(chNN/secMM 或指纹文件路径)→ 全局节序键。"""
    at_norm = at.replace("\\", "/")
    if not any(at_norm.endswith(n) for n in STEM_FILES):
        at_norm = at_norm.rstrip("/") + "/小说.md"
    key = _sec_order_key(at_norm, {})
    if key is None:
        raise SystemExit(f"--at 无法解析节位次(须 chNN/secMM 或指纹文件路径): {at}")
    return key


def _consumption_events(root: str) -> dict[str, list[tuple[tuple, str, str]]]:
    """扫描 root 下全部指纹消费文件(小说.md + 跑团草稿.md)头:id → [(order_key, path, intensity)](仅 FRESHNESS_KINDS;旧头无标记按 E)。"""
    import os

    novels = _scan_stems(root)
    free_mtime = {}
    for p in novels:
        pn = p.replace("\\", "/")
        if _sec_order_key(pn, {}) is None:
            free_mtime[pn] = os.path.getmtime(pn)
    events: dict[str, list[tuple[tuple, str, str]]] = {}
    for p in novels:
        pn = p.replace("\\", "/")
        key = _sec_order_key(pn, free_mtime)
        if key is None:
            continue  # 目录形态外的小说不参与排序
        try:
            hrows = _header_rows_full(open(p, encoding="utf-8").read())
        except (SystemExit, OSError):
            continue
        for kind, sid, _fp, inten in hrows:
            if kind not in FRESHNESS_KINDS:
                continue
            events.setdefault(sid, []).append((key, pn, inten or "E"))
    return events


def _delta_to(lkey: tuple, target_key: tuple) -> int:
    """消费点 lkey → 目标节的间隔 Δ:同章节数差;跨章按章差近似;任一端自由节(章位 ∞)→ 0(不给恢复)。"""
    if target_key[0] == 1 or lkey[0] == 1:
        return 0
    if target_key[1] == lkey[1]:
        return target_key[2] - lkey[2]
    return target_key[1] - lkey[1]


def _decay(intensity: str, delta: int, h: int) -> tuple[float, int, str]:
    """prior 强度 + 间隔 Δ + 半衰期 → (R, F, 档位)。"""
    r = (1.0 if intensity == "E" else S_RESET) * (2 ** (-delta / h))
    f = max(0, min(F_BASE, round(F_BASE * (1 - r))))
    allow = "explicit" if f >= F_ALLOW_EXPLICIT else ("side" if f >= F_ALLOW_SIDE else "blocked")
    return r, f, allow


def _strong_first(e: tuple) -> tuple:
    """消费点排序键：位次升序，同位次 E 在前（取首个 = 下一个消费点里最强的那份）。"""
    return (e[0], 0 if e[2] == "E" else 1, e[1])


def _strong_last(e: tuple) -> tuple:
    """消费点排序键：位次升序，同位次 E 在后（取末个 = 最近一次消费里最强的那份）。"""
    return (e[0], 1 if e[2] == "E" else 0, e[1])


def _gate_next_consumption(rows: list[dict], ids: dict[str, str], root: str, at: str) -> list[str]:
    """落盘硬门禁(乱序写作防护):本节取用的每条 info,按 prior=(本节,标记强度)重算
    节号序中**下一个已写消费节**的档位(most_recent_wins 使回填的影响半径恒为 1),
    下游按序重放不容其标记强度(blocked / side 容不下 E)→ 报违规。返回明细(空=通过)。"""
    at_key = _at_key_of(at)
    if at_key[0] == 1:
        return []  # 自由节按 mtime 排序,位次不稳,不门禁
    events = _consumption_events(root)
    by_id = {str(r["id"]): r for r in rows}
    violations = []
    for sid, inten in ids.items():
        row = by_id.get(sid)
        if row is None or _kind(row) not in FRESHNESS_KINDS:
            continue
        kl = row.get("knowledge_level")
        h = H_BY_KL.get(int(kl)) if (kl is not None and str(kl).strip().lstrip("-").isdigit()) else None
        if h is None:
            continue  # kl 缺失/非法按无限制,同 freshness
        # 同一位次可能有多份草稿（按事件出稿后同一节里的事件共用节位次）：取最强的一份（有 E 则 E）
        nexts = sorted((e for e in events.get(sid, []) if e[0] > at_key), key=_strong_first)
        if not nexts:
            continue
        mkey, mpath, minten = nexts[0]
        _r, f, allow = _decay(inten, _delta_to(at_key, mkey), h)
        if allow == "blocked" or (allow == "side" and minten == "E"):
            want_desc = "禁释放" if allow == "blocked" else "仅容侧面 S"
            violations.append(
                f"  {sid} {row.get('title') or ''}:本节标 {inten} → 下一个消费 {mpath}(标 {minten})"
                f" 按序重放 F={f} {allow}({want_desc}) — 降 S 或剔除该素材后重跑;确要硬写加 --force")
    return violations


def cmd_freshness(rows: list[dict], root: str, at: str) -> int:
    at_key = _at_key_of(at)
    events = _consumption_events(root)
    want = {str(r["id"]): r for r in rows if _kind(r) in FRESHNESS_KINDS}
    out = {}
    for sid, row in want.items():
        kl = row.get("knowledge_level")
        h = None
        if kl is not None and str(kl).strip().lstrip("-").isdigit():
            h = H_BY_KL.get(int(kl))
        # 同上：最近一次消费的那一位次上有多份草稿时取最强的（E 排最后，取末元素）
        priors = sorted((e for e in events.get(sid, []) if e[0] < at_key), key=_strong_last)
        if not priors or h is None:
            note = "从未消费,无限制" if not priors else "kl 缺失/非法,按无限制处理"
            out[sid] = {"kind": _kind(row), "kl": kl, "h": h, "title": row.get("title"),
                        "last": None, "delta": None, "F": F_BASE, "allow": "explicit", "note": note}
            continue
        lkey, lpath, inten = priors[-1]
        delta = _delta_to(lkey, at_key)
        r, f, allow = _decay(inten, delta, h)
        out[sid] = {"kind": _kind(row), "kl": kl, "h": h, "title": row.get("title"),
                    "last": {"path": lpath, "intensity": inten}, "delta": delta,
                    "R": round(r, 4), "F": f, "allow": allow}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("gen", "check", "consumed", "freshness"):
        p = sub.add_parser(name)
        if name in ("gen", "check", "freshness"):
            p.add_argument("--in", dest="infile", help="素材 JSON 文件;缺省读 stdin")
        if name == "check":
            p.add_argument("--novel", required=True, help="指纹文件路径(小说.md / 跑团草稿.md)")
        elif name == "gen":
            p.add_argument("--ids", help="逗号分隔素材 id,可带强度后缀 id:E/id:S(缺省 E);只圈实际取用子集")
            p.add_argument("--at", required=True, help="本节位次:chNN/secMM 或指纹文件路径(邻检门禁)")
            p.add_argument("--root", default="25_剧本", help="扫描根目录(递归找指纹文件;邻检门禁)")
            p.add_argument("--force", action="store_true", help="邻检违规仍落盘(stderr 留痕放行)")
            p.add_argument("--target", choices=["novel", "tabletop"], default="novel",
                           help="指纹头变体:novel=存量小说链(默认) / tabletop=跑团草稿")
        elif name == "consumed":
            p.add_argument("--root", default="25_剧本", help="扫描根目录(递归找指纹文件)")
            p.add_argument("--ids", help="逗号分隔的 id 列表——只查给定子集")
        else:  # freshness
            p.add_argument("--at", required=True, help="目标节位次:chNN/secMM 或指纹文件路径")
            p.add_argument("--root", default="25_剧本", help="扫描根目录(递归找指纹文件)")
    args = ap.parse_args()
    if args.cmd == "consumed":
        ids = set(s.strip() for s in args.ids.split(",")) if args.ids else None
        return cmd_consumed(args.root, ids)
    text = open(args.infile, encoding="utf-8").read() if args.infile else sys.stdin.read()
    rows = _materials(text)
    if args.cmd == "gen":
        ids: dict[str, str] = {}
        if args.ids:
            for part in args.ids.split(","):
                part = part.strip()
                if not part:
                    continue
                if ":" in part:
                    sid, inten = part.rsplit(":", 1)
                    ids[sid.strip()] = inten.strip().upper()
                else:
                    ids[part] = "E"
        return cmd_gen(rows, ids, args.root, args.at, args.force, args.target)
    if args.cmd == "freshness":
        return cmd_freshness(rows, args.root, args.at)
    return cmd_check(rows, args.novel)


if __name__ == "__main__":
    sys.exit(main())

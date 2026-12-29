"""台词.ink 拆分对齐进图（Section → 逐句 LineAudio，produces{order} 大间距排序）。

section-voice-publisher 第一步「拆分进图」的唯一实现。把已确认定稿（Section.status=11 的
台词.ink，人读 ink 方言——规范见同目录上一层的 references/ink方言规范.md）幂等
拆分为图节点：

  parse_ink 解析 台词.ink（方言 v4，标准合法 ink：ASCII knot/stitch 标识符、knot 行尾
            注释载 Scene 名/时段、结局两行式=落点内容行+行尾 ending tag+裸 -> END；
            存量 v1 === 行双格式兼容；音频三型 sfx:（点状→transition）/ bed+ bed-（音床
            起止→bed_start/bed_end，文件级配对校验）/ 旧环境音两型废止报错；llm: 占位
            不产行（split 门禁拒绝含占位定稿））→ 行序列（say/narrate/transition/
            bed_start/bed_end/label/ending/divert（行首 -> <stitch>→to）/
            choice（连续 * / + 选择行聚合一条，去向四种：= stitch 名→to / === 场景块 id→scene /
            END+ending 注释→leads_to_ending+kind / END // next→next；尾注可带 choice:<id>[<n>]→cond；
            去向的 stitch 名可以在同章别的节里——section_external 从图上算好放行，章合并时核）/
            gate（连续的条件分流行 * {<cond>} -> <stitch> 聚合一条，options=[{cond,to|scene}]，
            不给玩家看、运行时按条件分流）；
            cutscene（过场记号行 cutscene: 类型 // 拍 id——过场拍在 ink 里的留位，不写内容：
            kind=展示方式、sub_id=拍 id）；
            解析失败抛 ValueError 带行号；实现在 gamebuilder/ink_parser.py——纯标准库、不认项目根，
            同目录的 ink_parser.py 是壳、Harness 的 ink-washer 直接 import 它做洗稿门禁，本文件 re-export 这些名字；
            对齐 / 定序 / 写图语句的实体在 gamebuilder/ink_script.py，dashboard 定稿编辑器同用）
  align     定稿行 vs 图已有行 difflib 对齐（签名 = op+who+text）→ 保留/更新/新建/删除
  split     经 cypher_exec.py（--stdin --multi 单事务）写图 + 产出报告 JSON

数据模型（schema/剧情/ 各节点文件）：
  行身份 = 节点雪花 id（voice key 末段，插入/删除行不影响其他行）
  顺序   = produces 边 order：初始 (i+1)*1000；两句之间插入取 (上+下)//2 中点；
           同缝隙多行均分；中点耗尽（分配后非严格递增）→ 全节重排（order 不进
           voice key，重排安全）
  恢复   = sync 级联置 -1 的行：text_sha1 匹配且 wav 在 → 10（音频复用，保守进审）；
           非 say 行 → 11（无音频语义，拆分即完成）；否则 0
  微调   = 人工改 ink 重批后重拆：未变行原样保留（含已批 11），只有改动句置 0
           ——单句修改不丢
  舞台   = 舞台调度（say 立绘位 pos / hide 下台行）**不落图**：hide
           不产行（存量 hide 图行随重拆自动删除、say 行存量 pos 清 null）；投影期由
           merge_sections_to_chapter 从 ink 座位算法（块规则 + stage/pos 声明）现算注入

CLI:
  python script_splitter.py split --section <sec_id> [--report out.json] [--dry-run]
        --dry-run 只出计划：图一行不写，文件一个不删（删行时本该清理的音频列在报告的 would_purge 里）。
        生成语句的 build_actions 缺省会真删这些文件——只出计划的调用方要传 purge=False（dashboard
        定稿编辑器的预览因此不调它）。
退码：0 成功（或 dry-run）/ 1 前置校验或解析失败 / 2 参数错。
"""
import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

def _find_repo_root(start: Path) -> Path:
    """向上搜索项目根（含 .claude/scripts/cypher_exec.py 的目录），不依赖固定层级。"""
    for p in (start, *start.parents):
        if (p / ".claude" / "scripts" / "cypher_exec.py").exists():
            return p
    raise RuntimeError("未找到项目根（向上搜索 .claude/scripts/cypher_exec.py 失败）")


ROOT = _find_repo_root(Path(__file__).resolve())     # 项目根
CYPHER_EXEC = ROOT / ".claude" / "scripts" / "cypher_exec.py"
sys.path.insert(0, str(ROOT / ".claude" / "scripts"))
sys.path.insert(0, str(ROOT))
from gamebuilder import paths as _gb  # noqa: E402
ASSET = _gb.asset_root()                     # Asset 根：15_声音 / 99_game 的产物从这里起
sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录：voice_bundler
from snowflake_base62 import SnowflakeGenerator, to_hexid  # noqa: E402
from voice_bundler import voice_master_path  # noqa: E402
try:
    import cypher_exec  # noqa: E402
except ImportError:      # 当前解释器缺 neo4j 包：查图回退到子进程，由 cypher_exec.py 换带包的解释器跑
    cypher_exec = None
# 解析与舞台校验的实现在同目录的 ink_parser.py（纯标准库、不认项目根——工作区 Harness 的洗稿器逐字节拷贝它做门禁）。
# 这里 re-export：下游（portrait_binder / 章合并工具 / dashboard 定稿编辑器）照旧从 script_splitter 取这些名字
from ink_parser import (  # noqa: E402,F401
    DUAL_TRACK_PAIRS,
    SAY_DEFAULT_POS,
    _block_pos_map,
    _stage_lint,
    branch_stitch,
    cond_stitch,
    ensure_no_placeholders,
    external_stitches,
    parse_ink,
    parse_ink_text,
    rejoin_stitch,
)

ORDER_STEP = 1000          # 初始间距


# 本节成员事件呈现的每个选择的全套选项（去向在不在本节都要给全——选项序号按 label 字典序排，少给就错位）。
# {sec} 处放 Section id 的 Cypher 字符串字面量：主线经 cypher_exec 传内联字面量，dashboard 传 '$sec' 走参数化
from gamebuilder.ink_script import EXTERNAL_OPTIONS_CYPHER, external_options_cypher  # noqa: E402  —— 与 dashboard 同一条查询


def _run_cypher(cypher: str) -> list:
    """一条只读查询，返回 JSON 行列表：进程内复用连接（cypher_exec.run_rows）；当前解释器缺 neo4j 包时
    回退到子进程调 cypher_exec.py。"""
    if cypher_exec is None:
        return _run_cypher_subprocess(cypher)
    return cypher_exec.run_rows(cypher)


def _run_cypher_subprocess(cypher: str) -> list:
    """子进程调 cypher_exec.py --json，提取返回的 JSON 数组（cypher_exec 输出含连接提示行）。"""
    proc = subprocess.run(
        [sys.executable, str(CYPHER_EXEC), "-c", cypher, "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    out = proc.stdout
    start, end = out.find("["), out.rfind("]")
    if start == -1 or end == -1:
        raise RuntimeError(
            f"cypher_exec 未返回 JSON（退出码 {proc.returncode}）:\nstderr: {proc.stderr}\nstdout: {out}"
        )
    return json.loads(out[start:end + 1])


def _run_cypher_multi(statements: list) -> None:
    """多语句单事务写图（--stdin --multi）；任一失败整体回滚。"""
    tx = "\n".join(statements)
    proc = subprocess.run(
        [sys.executable, str(CYPHER_EXEC), "--stdin", "--multi"],
        input=tx, capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"写图失败（退出码 {proc.returncode}）:\n{proc.stderr}")


def section_external(section_id: str) -> set:
    """本节的选择行可以跳去的 stitch 名（同章别的节里的去向 br_…；本节自己的那些与它重名，解析时本节的先命中）。
    经 cypher_exec 查图——主线 CLI 路径用；dashboard 走自己的 GraphRepo，拿 external_options_cypher 自己跑。"""
    return external_stitches(_run_cypher(external_options_cypher(_q(section_id))))

# ── 对齐 / 定序 / 写图语句：实现在 gamebuilder/ink_script.py（dashboard 定稿编辑器同用那一份）──
# 这里只剩壳 + 本 skill 那一侧的文件系统动作（Asset 下的音频产物查/删）。
from gamebuilder import ink_script as _ks  # noqa: E402

_GEN = SnowflakeGenerator()

text_sha1 = _ks.text_sha1
_q = _ks.cypher_str
_sig = _ks.line_sig
_set_props = _ks.set_props
align = _ks.align
_fill_creates = _ks.fill_creates
_strictly_increasing = _ks.strictly_increasing
_order_statements = _ks.order_statements


def _row_name(m: dict) -> str:
    """【已废弃 2026-11-12】name 字段随 M3 合并删除——行正文唯一载体 = text。占位，恒返回 text。"""
    return m.get("text") or ""


def _safe_id(seq: list) -> str:
    return _ks.safe_id(seq, _GEN.next_id_hexid)


def assign_orders(script_rows: list, plan: dict) -> tuple:
    """见 ink_script.assign_orders（新行 id 取本进程的雪花发号器）。"""
    return _ks.assign_orders(script_rows, plan, _GEN.next_id_hexid)


def _derived_master(key: str, scene_block_id: str):
    return _ks.derived_master_path(ASSET, key, scene_block_id)


def _wav_exists(master_path, key: str = "", scene_block_id: str = "") -> bool:
    return _ks.wav_exists(ASSET, master_path, key, scene_block_id)


def _line_audio_files(g: dict) -> list:
    return _ks.line_audio_files(ASSET, g)


def _purge_line_audio_files(paths: list, report: dict) -> None:
    """删除行时清理其音频产物：母带 + 运行时副本 + Godot .import 伴生，清掉的记进 report["purged"]。"""
    purged = []
    for p in paths:
        p.unlink()
        purged.append(str(p))
    if purged:
        report.setdefault("purged", []).extend(purged)


def build_actions(seq: list, plan: dict, section_id: str, purge: bool = True) -> tuple:
    """最终序列 → (cypher 语句列表, 报告 dict)（语句本身出自 ink_script.build_actions，这里只管音频产物的删与列）。
    purge：删行时是否一并清理它的音频产物。缺省 True（真拆）；只出计划时传 False——文件一个不动，
    将被清理的列进报告的 would_purge。"""
    stmts, report = _ks.build_actions(seq, plan, section_id,
                                      audio_files=_line_audio_files, wav_exists=_wav_exists)
    files = [Path(f) for f in report.pop("purge_files", [])]
    if files:
        if purge:
            _purge_line_audio_files(files, report)
        else:
            report.setdefault("would_purge", []).extend(str(f) for f in files)
    return stmts, report


# ── split 主流程 ─────────────────────────────────────────────

def split(section_id: str, dry_run: bool = False) -> dict:
    """拆分对齐进图。前置：Section.status=11。返回报告 dict（查询/解析/写图失败 raise）。
    dry_run=True：只出计划——图一行不写，文件一个不删（将被清理的音频列在报告的 would_purge 里）。"""
    rows = _run_cypher(
        "MATCH (sec:Section {id:'" + section_id + "'}) "
        "RETURN sec.script_path AS p, sec.status AS st LIMIT 1"
    )
    if not rows:
        raise ValueError(f"Section {section_id} 不存在")
    script_path, st = rows[0]["p"], rows[0]["st"]
    if st != 11:
        raise ValueError(f"Section.status={st}（须 11 定稿已确认才能拆分进图）")
    if not script_path:
        raise ValueError("Section.script_path 为空")
    parsed = parse_ink(script_path, external=section_external(section_id))   # 去向在同章别的节的 stitch 名放行
    ensure_no_placeholders(parsed)  # llm: 占位定稿拒绝拆分（防占位内容静默丢失）
    script_rows, blocks = parsed["rows"], parsed["blocks"]
    # 舞台 lint（纯 ink 层，先于图操作）：ERROR（覆盖换绘/双轨同框）拒绝拆分，WARNING 进报告
    stage_issues = _stage_lint(script_rows, parsed.get("pos_overrides") or {})
    stage_errors = [i for i in stage_issues if i["level"] == "ERROR"]
    if stage_errors:
        raise ValueError("舞台校验失败（改 台词.ink 座位声明/hide 后重试）:\n" + "\n".join(
            f"  [{i['rule']}] 块 {i['block']} {i['who']}: {i['detail']}" for i in stage_errors))

    graph_rows = _run_cypher(
        "MATCH (sec:Section {id:'" + section_id + "'})-[p:produces]->(l:LineAudio) "
        "RETURN l.id AS id, l.op AS op, l.who AS who, l.pos AS pos, "
        "l.text AS text, l.kind AS kind, l.bed AS bed, l.sub_id AS sub_id, l.scene_block_id AS scene_block_id, "
        "l.ambient_text AS ambient_text, l.options AS options, "
        "l.status AS status, l.voice_key AS voice_key, "
        "l.ambient_track AS ambient_track, l.master_path AS master_path, "
        "l.text_sha1 AS text_sha1, p.order AS ord "
        "ORDER BY p.order"
    )

    plan = align(script_rows, graph_rows)
    seq, reordered = assign_orders(script_rows, plan)
    stmts, report = build_actions(seq, plan, section_id, purge=not dry_run)
    # 块 id 校验。
    # 每个 ink 块 id 必须命中图 Scene 节点——不命中即拒绝拆分（防悬空块进图静默降级下游选绘）。
    # 块→场景名映射不再落图；ink 标记行注释是人读唯一来源，程序经 id join 图取真名。
    graph_scene_ids = {r["i"]: r["n"] for r in _run_cypher("MATCH (s:Scene) RETURN s.id AS i, s.name AS n")}
    merged_blocks = []
    for b in blocks:
        bid, ink_name = b.get("block"), b.get("scene_name")
        if bid not in graph_scene_ids:
            raise ValueError(
                f"ink 块 {bid!r}（注记场景名 {ink_name!r}）不是图上 Scene id——"
                f"块 id 须为所写机位的 scene_id")
        merged_blocks.append({"block": bid, "scene_name": graph_scene_ids[bid],
                              "ink_note": ink_name})
    stmts = _order_statements(seq, section_id, reordered) + stmts
    report.update({"section_id": section_id, "script_path": script_path,
                   "reordered": reordered, "statements": len(stmts), "dry_run": dry_run,
                   "blocks": merged_blocks, "stage_issues": stage_issues})
    if stmts and not dry_run:
        _run_cypher_multi(stmts)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="台词.ink 拆分对齐进图（Section→逐句 LineAudio）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_split = sub.add_parser("split", help="拆分进图")
    p_split.add_argument("--section", required=True, help="Section 节点 ID（snowflake）")
    p_split.add_argument("--report", help="报告 JSON 落盘路径（缺省仅 stdout）")
    p_split.add_argument("--dry-run", action="store_true",
                         help="只出计划：不写图，也不删任何文件（删行时本该清理的音频列在报告的 would_purge 里）")
    args = ap.parse_args(argv)

    try:
        report = split(args.section, dry_run=args.dry_run)
    except (ValueError, RuntimeError) as e:
        sys.stderr.write(f"拆分失败: {e}\n")
        return 1
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    c = report["counts"]
    print(f"OK: kept={c['kept']} created={c['created']} updated={c['updated']} "
          f"deleted={c['deleted']} restored={c['restored']} reordered={report['reordered']}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""ink_line_lint — 台词.ink 台词层量化门禁（chapter-dialoguer 段 2 自检）

用法：
    python ink_line_lint.py <台词.ink> --novel <事件草稿1> [--novel <事件草稿2> …]

检查项（任一违规 exit 1，输出违规明细后就地修后重跑）：
  1. 方言规范「量化门禁」的各条——旁白行长、旁白连排、每场景块旁白行数多于说话行数（内心独白与代述行也算说话行）、
     内心轨与 sfx 的量。规则不在本文件：行分类与量化规则在 section-voice-publisher/scripts/ink_line_rules.py
     （工作区 Harness 的洗稿器拷贝的是同一份）；阈值的默认值是方言规范默认值表里的数，命令行参数可以覆盖；
     内心轨说话人通过 --inner <名字> 指定，缺省「陆择」
  2. 搬运率（只属于跑团车道）：--novel 给定时，旁白+内心轨行与草稿原句连续重叠达 overlap_min_len 字的行占比 > overlap_max_ratio
     （重叠 = 该行文本与草稿任一句的最长公共子串，句按 。！？；\n 切；代述行是台词，不查）

--novel 可多次传（参数名是历史命名，传的是跑团草稿.md）：跑团以事件为单位（2026-12-06）之后一个节有多份草稿
（成员事件各一份），比对源 = 这个节全部成员事件的草稿。

只读，不改任何文件。
"""
from __future__ import annotations

import argparse
import difflib
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent.parent / "section-voice-publisher" / "scripts"))

import ink_line_rules as rules  # noqa: E402


def sentences(novel_text):
    parts = re.split(r"[。！？；\n]", novel_text)
    return [p for p in (p.strip() for p in parts) if len(p) >= 10]


def max_overlap(text, sents):
    best = 0
    for s in sents:
        m = difflib.SequenceMatcher(None, text, s, autojunk=False).find_longest_match(
            0, len(text), 0, len(s))
        best = max(best, m.size)
        if best >= len(text):
            break
    return best


def main(argv=None) -> int:
    d, o = rules.LINT_DEFAULTS, rules.OVERLAP_DEFAULTS
    ap = argparse.ArgumentParser()
    ap.add_argument("ink")
    ap.add_argument("--novel", action="append", default=[], help="比对源（跑团草稿.md），可多次传")
    ap.add_argument("--inner", default="陆择", help="内心轨的说话人")
    ap.add_argument("--max-narr-len", type=int, default=d["narr_max_len"])
    ap.add_argument("--max-narr-run", type=int, default=d["narr_max_run"])
    ap.add_argument("--max-sfx-per-block", type=int, default=d["sfx_max_per_block"])
    ap.add_argument("--max-sfx-total", type=int, default=d["sfx_max_total"])
    ap.add_argument("--max-sfx-desc", type=int, default=d["sfx_max_len"])
    ap.add_argument("--max-inner-per-block", type=int, default=d["inner_max_per_block"])
    ap.add_argument("--max-inner-total", type=int, default=d["inner_max_total"])
    ap.add_argument("--min-overlap-len", type=int, default=o["overlap_min_len"])
    ap.add_argument("--max-overlap-ratio", type=float, default=o["overlap_max_ratio"])
    a = ap.parse_args(argv)
    lint = {"narr_max_len": a.max_narr_len, "narr_max_run": a.max_narr_run, "sfx_max_per_block": a.max_sfx_per_block,
            "sfx_max_total": a.max_sfx_total, "sfx_max_len": a.max_sfx_desc,
            "inner_max_per_block": a.max_inner_per_block, "inner_max_total": a.max_inner_total}

    text = Path(a.ink).read_text(encoding="utf-8")
    rows = rules.scan(text)
    n_blocks = sum(1 for r in rows if r["kind"] == "block")
    if not n_blocks:
        print("FAIL: 未发现任何 === 场景块")
        return 1
    inner = {a.inner}
    errs = [f"L{i['line']} {i['msg']}" if i.get("line") else i["msg"] for i in rules.quantitative(rows, lint, inner)]
    sents = [s for p in a.novel for s in sentences(Path(p).read_text(encoding="utf-8"))]
    moved = [r for r in rows if (r["kind"] == "narrate" and not r.get("relay")) or (r["kind"] == "say" and r["who"] in inner)]
    moved_hit = 0
    for r in moved:
        if sents and max_overlap(r["text"], sents) >= a.min_overlap_len:
            moved_hit += 1
            errs.append(f"L{r['no']} 搬运(≥{a.min_overlap_len}字重叠): {r['text'][:24]}…")
    n_narr = sum(1 for r in rows if r["kind"] == "narrate" and not r.get("relay"))
    n_relay = sum(1 for r in rows if r.get("relay"))
    n_inner = sum(1 for r in rows if r["kind"] == "say" and r["who"] in inner)
    n_sfx = sum(1 for r in rows if r["kind"] == "sfx")
    ratio = (moved_hit / len(moved)) if moved else 0.0
    relay = f" · 代述 {n_relay}" if n_relay else ""
    print(f"块 {n_blocks} · 旁白 {n_narr}{relay} · 内心轨({a.inner}) {n_inner} · sfx {n_sfx} · 搬运率 {ratio:.0%}（限 {a.max_overlap_ratio:.0%}）")
    if ratio > a.max_overlap_ratio and not any("搬运(" in e for e in errs):
        errs.append(f"搬运率 {ratio:.0%} 超限")
    if errs:
        print(f"FAIL: {len(errs)} 项违规")
        for e in errs:
            print(" ", e)
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

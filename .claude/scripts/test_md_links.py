"""test_md_links.py — 仓内 md 相对链接检查。

两条规矩：相对链接的目标必须存在；链接不得跨出本仓（跨仓引用一律写纯文本「X 仓的 `路径`」，
git 托管端解析不了跨仓链接，agent 也不靠链接找文件）。扫 `.claude/`、`schema/`、仓根 README.md / TODO.md；
CLAUDE.md 由用户维护，不扫。`${CLAUDE_SKILL_DIR}` 与 http 链接跳过。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LINK = re.compile(r'\]\(([^)\s]+?)(?:\s+"[^"]*")?\)')
SKIP_PREFIX = ("http://", "https://", "mailto:")


def md_files():
    for d in (ROOT / ".claude", ROOT / "schema"):
        for p in sorted(d.rglob("*.md")):
            if "__pycache__" not in p.parts and ".tmp" not in p.parts:
                yield p
    for name in ("README.md", "TODO.md"):
        p = ROOT / name
        if p.is_file():
            yield p


def relative_links(path: Path):
    for m in LINK.finditer(path.read_text(encoding="utf-8")):
        t = m.group(1)
        if t.startswith(SKIP_PREFIX) or "$" in t:
            continue
        t = t.split("#", 1)[0]
        if t:
            yield t


def test_md_links_resolve_inside_repo():
    bad = []
    for p in md_files():
        for t in relative_links(p):
            target = (p.parent / t).resolve()
            if not target.exists():
                bad.append(f"{p.relative_to(ROOT)} -> {t}  （不存在）")
            elif not target.is_relative_to(ROOT):
                bad.append(f"{p.relative_to(ROOT)} -> {t}  （跨仓：改成纯文本「X 仓的 `路径`」）")
    assert not bad, "\n".join(bad)

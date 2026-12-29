"""test_art_style.py — 美术风格文件契约：模板里两个机器读字段都要读得到；同一行 / 下一行两种写法都认；缺字段返回 None。"""
from __future__ import annotations

from pathlib import Path

import art_style

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "美术风格.example.md"


def test_template_has_both_fields():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert art_style.style_en(text), "模板缺「英文画风句」反引号串"
    assert art_style.style_tail(text), "模板缺「风格收尾串」反引号串"


def test_same_line_and_next_line_forms():
    assert art_style.style_en("- **英文画风句**：`anime flat color`") == "anime flat color"
    assert art_style.style_en("- **英文画风句**：\n  `anime flat color`\n- 下一条") == "anime flat color"
    assert art_style.style_tail("### 提示词硬约束\n- **风格收尾串**：\n  `oil painting`\n- 其他") == "oil painting"


def test_missing_field_is_none():
    assert art_style.style_en("# 没有画风句") is None
    assert art_style.style_tail("# 没有收尾串") is None

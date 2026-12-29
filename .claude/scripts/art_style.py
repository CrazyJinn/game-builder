"""art_style.py — 项目美术风格文件里两个机器读字段的解析（唯一口径）。

项目美术风格文件在 <asset_root>/00_init/美术风格.md（Asset 仓，项目级输入，换项目就换它）。代码不写死画风，
只按字段名读：

- 「英文画风句」：立绘视频提示词用的英文画风串（gen_prompts.style_en 读；取不到回落 DEFAULT_STYLE）
- 「风格收尾串」（在「提示词硬约束」节）：每条场景提示词末尾原样拼接的风格串（prompt_i2i.style_tail 读；取不到报错）

契约：字段名所在行之后（同一行或下一行缩进）给一个反引号串。本模块只收文本不找文件——文件位置由调用方经
asset_root() 解析；模板见仓根 美术风格.example.md，test_art_style.py 锁着。
"""
from __future__ import annotations

import re

_FIELD = r"{label}[^\n]*\n?[ \t]*`([^`\n]+)`"
STYLE_EN_RE = re.compile(_FIELD.format(label="英文画风句"))
STYLE_TAIL_RE = re.compile(_FIELD.format(label="风格收尾串"))


def style_en(text: str) -> str | None:
    """英文画风句；文件里没有返回 None（调用方决定回落还是报错）。"""
    m = STYLE_EN_RE.search(text)
    return m.group(1).strip() if m else None


def style_tail(text: str) -> str | None:
    """风格收尾串；文件里没有返回 None。"""
    m = STYLE_TAIL_RE.search(text)
    return m.group(1).strip() if m else None

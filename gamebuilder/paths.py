"""paths — 各仓位置与 settings.json 读取。

各仓的 settings.json 互相指向兄弟仓（键名：asset_root / harness_root / core_root / inherit），
这里只负责 game-builder 自己这一份：

- core_root()   game-builder 根（本文件上数一层；这是身份，不是指针，不进 settings）。
- load_settings() 读一份 settings.json；带 inherit 键的先读被继承那份、本地键覆盖
                （Dashboard / Harness 用它继承这里的 neo4j 凭证，密码只留一份）。
- asset_root()  Asset（ProxyLove）仓库根——所有 skill 写产物、读 Schema 的起点。
- harness_root() Harness（world_harness）仓库根。

环境变量只是覆盖口（PROXYLOVE_ASSET_ROOT / PROXYLOVE_HARNESS_ROOT），不是第二来源。
asset_root() 不兜底当前目录：找不到就报错，产物写错仓没有任何报警比报错贵得多。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CORE_ROOT = Path(__file__).resolve().parents[1]
SETTINGS_FILE = CORE_ROOT / "settings.json"


def core_root() -> Path:
    """game-builder 仓库根。"""
    return CORE_ROOT


def load_settings(path: Path | str | None = None, _chain: tuple[Path, ...] = ()) -> dict:
    """读 settings.json（缺省 game-builder 根那一份）。

    有 "inherit": "<相对或绝对路径>" 时，先读那一份，本文件的键覆盖它。
    相对路径按所在 settings.json 的目录解析，与仓库放在哪无关。
    """
    p = Path(path) if path else SETTINGS_FILE
    if not p.is_file():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    inherit = data.get("inherit")
    if not inherit:
        return data
    target = (p.parent / inherit).resolve()
    if target in _chain or target == p.resolve():
        raise ValueError(f"settings.json 的 inherit 成环：{target}")
    merged = dict(load_settings(target, _chain + (p.resolve(),)))
    merged.update({k: v for k, v in data.items() if k != "inherit"})
    return merged


def _root(settings: dict | None, key: str, env: str) -> Path:
    s = load_settings() if settings is None else settings
    value = os.environ.get(env) or s.get(key)
    if not value:
        raise RuntimeError(
            f"未配置 {key}：在 game-builder 根 settings.json 设 \"{key}\": \"<兄弟仓路径>\"（或环境变量 {env}）"
        )
    return _resolve(value)


def _resolve(value: str | Path) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (CORE_ROOT / p).resolve()


def asset_root(settings: dict | None = None) -> Path:
    """Asset 仓库根。相对路径按 game-builder 根解析。"""
    return _root(settings, "asset_root", "PROXYLOVE_ASSET_ROOT")


def harness_root(settings: dict | None = None) -> Path:
    """Harness 仓库根。相对路径按 game-builder 根解析。"""
    return _root(settings, "harness_root", "PROXYLOVE_HARNESS_ROOT")

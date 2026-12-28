"""ink_parser — 壳：实现在 game-builder 的 gamebuilder/ink_parser.py（含私有名一并转出，`from ink_parser import _x` 照常可用）。"""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[4]))  # game-builder 根
import gamebuilder.ink_parser as _m

globals().update({k: v for k, v in vars(_m).items() if not k.startswith("__")})

"""snowflake_base62.py — 壳：实现在 gamebuilder/ids.py（CLI 入口与输出不变）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # game-builder 根
from gamebuilder.ids import *  # noqa: E402,F401,F403
from gamebuilder.ids import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())

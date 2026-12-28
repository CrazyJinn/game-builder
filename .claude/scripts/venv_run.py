"""venv_run — 用 Asset 的 env/ 下的独立环境跑一个脚本。

声音链（qwen）与环境音链（audiofly）的模型运行库钉在不同的 torch 上，不进仓根环境，各自放在
<asset_root>/env/.venv-<名字>/，依赖清单在 <asset_root>/15_声音/requirements/<名字>.txt。
环境的位置经 gamebuilder.paths.asset_root() 解析，与当前目录、操作系统无关。

用法（game-builder 根下）：uv run python .claude/scripts/venv_run.py <名字> <脚本或 -m 模块> [参数…]
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # game-builder 根
from gamebuilder import paths  # noqa: E402


def python_of(name: str, asset_root: Path | None = None) -> Path:
    """独立环境的解释器：<asset_root>/env/.venv-<名字>/ 下的 python（Windows 在 Scripts/，别的系统在 bin/）。"""
    venv = Path(asset_root or paths.asset_root()) / "env" / f".venv-{name}"
    for rel in (("Scripts", "python.exe"), ("bin", "python")):
        p = venv.joinpath(*rel)
        if p.is_file():
            return p
    raise SystemExit(f"找不到独立环境 {venv}：重建见 15_声音/requirements/{name}.txt")


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if args else 2
    return subprocess.call([str(python_of(args[0]))] + args[1:])


if __name__ == "__main__":
    sys.exit(main())

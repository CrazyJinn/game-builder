"""测试不依赖本机配置。

有几份脚本一导入就要取 asset_root（svg_plan、prompt_i2i、migrate_id_*、script_splitter）。没配 asset_root 的机器上
这里给一个临时目录顶上；配了的机器不动它，要读 Asset 根真实文件的测试照常读得到。
"""

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # game-builder 根
from gamebuilder import paths  # noqa: E402


def _asset_root_configured() -> bool:
    try:
        paths.asset_root()
    except RuntimeError:
        return False
    return True


if not _asset_root_configured():
    _tests_tmp = tempfile.mkdtemp(prefix="game-builder-tests-")
    atexit.register(shutil.rmtree, _tests_tmp, ignore_errors=True)
    os.environ["PROXYLOVE_ASSET_ROOT"] = _tests_tmp

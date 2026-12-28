# -*- coding: utf-8 -*-
"""blend_build.py —— 按 Location 组装 blend：新建空场景 → 平面图出外壳 → 依次执行各 <spot>/<spot>.build.py → 写回场景属性 →
存盘。每次全量重建，不增量。

在 Blender 内运行（经 blend_run.py 拉起，不用手敲）：
    blender -b --python blend_build.py -- --loc <hexid> [--root <数据根>] [--work <工作目录>]
数据根缺省是 07_场景美术/；产物 <工作目录>/<loc>.blend（工作目录缺省是 .tmp/scene-bg/<loc>/），不入库。
外壳从 <数据根>/<loc>/<loc>.svg 来（scene_kit.build_shell）：房间、门窗、楼层都从平面图来，
Spot 脚本写原生 bpy、经 scene_kit 登记。
"""
import sys
from pathlib import Path

import bpy

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from blend_rules import cli_arg, default_root, work_dir  # noqa: E402


def run_script(path: Path):
    """执行一份 Spot 脚本；脚本只依赖 scene_kit / svg_plan、bpy 与标准库。"""
    code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
    exec(code, {"__name__": "__build__", "__file__": str(path)})


def main():
    loc = cli_arg("--loc")
    if not loc:
        raise SystemExit("需要 --loc <hexid>")
    root = Path(cli_arg("--root") or default_root()).resolve()
    ldir = root / loc
    svg = ldir / f"{loc}.svg"
    if not svg.is_file():
        raise SystemExit(f"找不到平面图 {svg}")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    import scene_kit as K

    K.build_shell(loc)
    spots = sorted(p for p in ldir.glob("*/*.build.py") if p.name == f"{p.parent.name}.build.py")   # <spot>/<spot>.build.py
    for p in spots:
        run_script(p)
    K.finish()

    bpy.context.preferences.filepaths.save_version = 0
    work = Path(cli_arg("--work") or work_dir(loc, root)).resolve()
    work.mkdir(parents=True, exist_ok=True)
    out = work / f"{loc}.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(out), compress=False)
    print(f"BLEND_SAVED {out} spots={len(spots)} objects={len(bpy.data.objects)}")

main()

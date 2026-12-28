# -*- coding: utf-8 -*-
"""prompt_i2i.py —— i2i 的提示词，脚本拼接，不经 LLM。

用法（一般经 blend_run.py 的 prompt 步）：
    uv run python .claude/scripts/prompt_i2i.py --loc <hexid> [--scene <hexid> …] [--out <数据根>] [--work <工作目录>] [--force]
    <数据根>/<loc>/<spot>/<scene>/background/prompt.md    短模板 + 色块对照（画面哪个位置是什么物件）
读工作目录里的 <loc>.scenes.json（图上 Scene 文字）与 check.json（画内物件与开口，含实际露出的面积）、
00_init/美术风格.md 的风格收尾串。
色块图本身不说明谁是谁：物件身份靠提示词里的色块对照带给出图模型，出图只给这一张渲染图作参考。
SceneLayer 已是 10 / 11 的机位不重写——那份提示词属于已经审过的那张图；--force 才重写。
室外机位的色块对照后面跟一句建筑的概况（外墙、屋檐、窗是几层建筑的外立面）。
多一句软装句：参考图只画大件，让出图模型在空墙、地面、天花上按场所补软装与小件（大件不动、空地与通道保持空着）；
室外机位换成室外的一句（空着的地面、水面、天空补小件；远景只有轮廓，越远越淡）。
环境变量 SCENE_BG_DECOR=0 时两句都不写。
"""
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from blend_rules import asset_root, check_path, cli_arg, cli_scenes, default_root, mapping_line, work_dir  # noqa: E402

PROTECTED = (10, 11)      # SceneLayer 的状态：待审、已批

USE_PREFIX = {            # 用途前缀，按 scene_type
    "dialogue": "游戏对话背景图。",
    "functional": "游戏场景背景图。",
    "combat": "游戏场景背景图。",
    "ui": "游戏UI背景",
}

TEMPLATE = (
    "{prefix}\n\n"
    "以参考图的机位、透视、家具位置与明暗关系为准：不改构图、不增减大件、不移动相机。\n"
    "{decor}"
    "{mapping}时段：{tod}。氛围：{vibe}。\n"
    "{deco}"
    "{tail}，图面无描述性文字。\n"
)

# 软装句：参考图只画大件，房间一大就显得空。放开让出图模型按场所补软装与小件；它补的东西位置不受控，所以空地与通道要点名保住
DECOR = ("参考图只画了大件：空着的墙面、地面和天花上，可以按这个场所补上常见的软装与小件，比如挂画、踢脚线、地毯、灯具、"
         "绿植、摆件；不要新增高大的家具，参考图里空着的地面和通道保持空着。\n")
# 室外机位的那一句：没有墙面和天花，要补的是地面、水面、天空；远处的楼群、岸线、山影在参考图里只是几块平色
DECOR_OPEN = ("参考图只画了大件：空着的地面、水面和天空上，可以按这个场所补上常见的小件与细节；远处的楼群、岸线、山影只给了"
              "轮廓和位置，越远越淡；不要新增高大的物件，参考图里空着的地面和通道保持空着。\n")


def decor_line(open_shell=False):
    """软装句写哪一句：室外场地上的机位（open_shell）写室外的那句，其余写室内的；环境变量 SCENE_BG_DECOR=0 时都不写。"""
    if os.environ.get("SCENE_BG_DECOR") == "0":
        return ""
    return DECOR_OPEN if open_shell else DECOR


def style_tail() -> str:
    """风格收尾串：从 00_init/美术风格.md「提示词硬约束」节取（唯一来源，不写死）。"""
    art = asset_root() / "00_init" / "美术风格.md"
    m = re.search(r"风格收尾串[^\n]*\n\s*`([^`]+)`", art.read_text(encoding="utf-8"))
    if not m:
        raise ValueError("美术风格.md 未找到风格收尾串（『提示词硬约束』节）")
    return m.group(1).strip()


def write_prompts(loc, root=None, only=(), force=False, work=None):
    """给 Location 下每个 Scene 写 prompt.md，返回写了的路径。

    写进正式目录时，已有 SceneLayer 是 10 / 11 的机位跳过（那份提示词属于已经审过的那张图），force 才重写；
    数据根指到别处（试跑）时不受这个限制。work 是工作目录（读 <loc>.scenes.json），不给按数据根推。
    """
    root = Path(root or default_root()).resolve()
    formal = root == default_root().resolve()
    work = Path(work or work_dir(loc, root)).resolve()
    facts = json.loads((work / f"{loc}.scenes.json").read_text(encoding="utf-8"))
    ck = check_path(loc, root)
    checked = {s["scene_id"]: s for s in json.loads(ck.read_text(encoding="utf-8"))["scenes"]} if ck.is_file() else {}
    tail, out = style_tail(), []
    for sid, f in facts.items():
        if only and sid not in only:
            continue
        if formal and not force and f.get("layer_status") in PROTECTED:
            print(f"PROMPT_SKIP {sid} SceneLayer 已是 {f['layer_status']}，提示词属于那张图，不重写")
            continue
        res, bg = checked.get(sid), root / loc / f["spot_id"] / sid / "background"
        bg.mkdir(parents=True, exist_ok=True)
        text = TEMPLATE.format(prefix=USE_PREFIX.get(f.get("scene_type") or "dialogue", USE_PREFIX["dialogue"]),
                               tod=f.get("tod") or "未指定", vibe=f.get("vibe") or "以参考图为准",
                               deco=f"陈设：{f['deco']}。\n" if f.get("deco") else "", tail=tail,
                               mapping=mapping_line(res) if res else "",
                               decor=decor_line(bool(((res or {}).get("info") or {}).get("open"))))
        (bg / "prompt.md").write_text(text, encoding="utf-8")
        out.append(bg / "prompt.md")
        print(f"PROMPT_OK {sid}")
    return out


if __name__ == "__main__":
    loc = cli_arg("--loc")
    if not loc:
        sys.exit(__doc__)
    write_prompts(loc, cli_arg("--out") or None, cli_scenes(), bool(cli_arg("--force")), cli_arg("--work") or None)

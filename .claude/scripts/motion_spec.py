"""motion_spec.py — 立绘伴生动作规格（`立绘/<id>.motion.md`）的解析、档位↔帧数、校验。

三个消费方共用（唯一口径，双提示词方案实施文档 02_剧情数据/2026-12-01_双提示词方案_实施文档.md）：
- char-stand-designer / stand_batch.py：出图前 validate()，不合格不出图不写图
- char-stand-video / gen_prompts.py：渲染前 validate() + 取 end_pose / transition / moving_hold / 帧数
- standing_anchor.py：锚点固定 motion.md 的生成（anchor_motion_md()）与帧数常量

motion.md 形态（手写 YAML 子集，无依赖；与立绘 md 同次组装产出、驳回重出整体覆盖）：

    orientation: front        # front | three-quarter | side | back（与立绘 md 主体段朝向一致）
    motion_tier: L            # S | M | L
    end_pose: |               # 末帧姿势（英文），姿势段直接派生，朝向显式
      …
    transition: |             # 锚点姿势 → 末帧（表情先变→头/上身→手到位→收在末帧；不写时间词/走跳踢）
      …
    moving_hold: |            # 可选，仅 L 档：到达末帧后的眨眼/呼吸微动
      …

帧数不写在文件里：frames_of() 按 (motion_tier, 有无 moving_hold) 派生。
H3 只接受 17k+5 帧（24 帧/秒）：22 / 39 / 73 / 90 全在域内。
"""

import re

# ── 档位与帧数（唯一口径）─────────────────────────────────────
ORIENTATIONS = ("front", "three-quarter", "side", "back")
TIERS = ("S", "M", "L")
TIER_FRAMES = {"S": 39, "M": 39, "L": 73}   # S 小情绪单部位 / M 中等 2~3 部位（2026-12-01 试点对比后 S 定 39：22 帧仓促，见 cmp_yuexiao_s22_vs_s39）；L 大表演
HOLD_FRAMES = 90                             # L 档带保持尾巴（约 1s 微动）时的帧数

REQUIRED = ("orientation", "motion_tier", "end_pose", "transition")
OPTIONAL = ("moving_hold",)

# 渲染与校验共用的禁词：时间要求（违背「让模型自己把动作做完」）、锁头（违背「不限制头部与朝向」）、
# 朝镜头深度姿态（与固定机位句互斥，行业明文反模式）、进行时（落定态原则）
BANNED = (
    # 时间词
    "second", "seconds", "quickly", "slowly", "within", "after a moment",
    # 锁头
    "head still", "head does not move", "keep her head", "keep his head",
    "without moving her head", "without moving his head",
    # 朝镜头深度姿态
    "toward the camera", "towards the camera", "closer to the camera", "toward the viewer",
    # 进行时
    "about to", "mid-stride", "mid-step", "in mid-air", "leaping", "jumping",
)

# 朝向矛盾的强信号（只查 end_pose，transition 里的头/眼转向不算）
_CONTRA = {
    "front": ("turned away from the camera", "back to the camera", "back turned", "in profile", "side-on"),
    "back":  ("facing the camera", "facing the viewer", "looking at the camera"),
}

_KEY_RE = re.compile(r"^([A-Za-z_]+):\s*(\|?)\s*$")
_INLINE_RE = re.compile(r"^([A-Za-z_]+):\s*(.+)$")


class MotionSpecError(ValueError):
    pass


def parse(text) -> dict:
    """解析 motion.md 文本 → dict（含 REQUIRED 全键；缺键的键值为空串）。非法行即报错。"""
    spec = {k: "" for k in REQUIRED + OPTIONAL}
    key, buf = None, []
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if key is None:
            if not line.strip() or line.strip().startswith("#"):
                continue
            m = _KEY_RE.match(line) or _INLINE_RE.match(line)
            if not m:
                raise MotionSpecError(f"第 {ln} 行无法解析（应为 `key:` / `key: |` / `key: value`）: {line!r}")
            k = m.group(1)
            if k not in spec:
                raise MotionSpecError(f"第 {ln} 行的键 {k!r} 不在约定键集 {REQUIRED + OPTIONAL} 内")
            if m.group(2) == "|":                     # 块值开始
                key, buf = k, []
            else:
                spec[k] = m.group(2).strip()
        else:
            if line.strip() and not raw[:1].isspace():
                # 顶行且非空 → 块结束，回落到键解析
                spec[key] = _dedent(buf)
                key, buf = None, []
                m = _KEY_RE.match(line) or _INLINE_RE.match(line)
                if not m:
                    raise MotionSpecError(f"第 {ln} 行无法解析: {line!r}")
                k = m.group(1)
                if k not in spec:
                    raise MotionSpecError(f"第 {ln} 行的键 {k!r} 不在约定键集内")
                if m.group(2) == "|":
                    key, buf = k, []
                else:
                    spec[k] = m.group(2).strip()
            else:
                buf.append(line)
    if key is not None:
        spec[key] = _dedent(buf)
    return spec


def _dedent(buf: list) -> str:
    lines = [l for l in buf if l.strip()]
    if not lines:
        return ""
    pad = min(len(l) - len(l.lstrip()) for l in lines)
    return "\n".join(l[pad:] if len(l) >= pad else l.lstrip() for l in buf).strip()


def load(path) -> dict:
    from pathlib import Path
    return parse(Path(path).read_text(encoding="utf-8"))


def frames_of(spec: dict) -> int:
    """按 (motion_tier, 有无 moving_hold) 派生帧数。S/M 档的 moving_hold 被忽略（渲染层同样忽略）。"""
    tier = (spec.get("motion_tier") or "").strip()
    if tier not in TIER_FRAMES:
        raise MotionSpecError(f"motion_tier 非法: {tier!r}（应为 S/M/L）")
    if tier == "L" and (spec.get("moving_hold") or "").strip():
        return HOLD_FRAMES
    return TIER_FRAMES[tier]


def validate(spec: dict, *, relax_time_words: bool = False) -> tuple[list, list]:
    """校验 → (problems, warnings)。problems 非空即拒绝；warnings 只提示（如 S/M 带 hold，渲染时忽略）。
    relax_time_words=True 时豁免对齐声明的 -second mark（gen_prompts 拼完整 prompt 后复检用；本函数只查规格文本，默认不需要）。"""
    problems, warnings = [], []
    for k in REQUIRED:
        if not (spec.get(k) or "").strip():
            problems.append(f"缺必填键 {k}")
    o = (spec.get("orientation") or "").strip()
    t = (spec.get("motion_tier") or "").strip()
    if o and o not in ORIENTATIONS:
        problems.append(f"orientation 枚举外: {o!r}（应为 {' / '.join(ORIENTATIONS)}）")
    if t and t not in TIERS:
        problems.append(f"motion_tier 枚举外: {t!r}（应为 {' / '.join(TIERS)}）")
    texts = {k: " ".join((spec.get(k) or "").split()) for k in ("end_pose", "transition", "moving_hold")}
    low_full = " ".join(texts.values()).lower()
    for field, text in texts.items():
        if not text:
            continue
        low = text.lower()
        hit = [w for w in BANNED if w in low]
        if hit:
            problems.append(f"{field} 含禁词 {hit}（落定态/不写时间/不锁头/不朝镜头）")
    if o in _CONTRA:
        end_low = texts["end_pose"].lower()
        hit = [w for w in _CONTRA[o] if w in end_low]
        if hit:
            problems.append(f"朝向矛盾：orientation={o} 但 end_pose 写了 {hit}")
    if t and t in ("S", "M") and texts["moving_hold"]:
        warnings.append("moving_hold 只在 L 档渲染，S/M 档将忽略")
    if t == "S" and len(texts["transition"].split()) > 45:
        warnings.append("S 档（22 帧）transition 偏长，建议 2 个小变化")
    return problems, warnings


# ── 锚点固定 motion.md（standing_anchor.ensure 补写用）──────────────

def anchor_motion_md(anchor_pose_en: str, she: str = "she", her: str = "her") -> str:
    """锚点（static=1）的固定 motion.md：首尾同帧的 idle 段规格。
    anchor_pose_en 传入时其中的代词占位已由调用方填好（her/his）。"""
    pose = " ".join(str(anchor_pose_en or "").split()).rstrip(".")
    return (
        "orientation: front\n"
        "motion_tier: M\n"
        "end_pose: |\n"
        f"  {pose}\n"
        "transition: |\n"
        f"  {she} stays settled in the same calm standing pose, only blinking and breathing evenly\n"
    )


if __name__ == "__main__":
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="校验一份立绘伴生动作规格 motion.md")
    ap.add_argument("--check", required=True, help="motion.md 路径")
    args = ap.parse_args()
    try:
        spec = load(args.check)
    except MotionSpecError as e:
        print(f"解析失败: {e}")
        sys.exit(1)
    except OSError as e:
        print(f"读不到: {e}")
        sys.exit(2)
    problems, warnings = validate(spec)
    for w in warnings:
        print(f"警告: {w}")
    for p in problems:
        print(f"问题: {p}")
    if not problems:
        print(f"OK（{spec['orientation']} / {spec['motion_tier']} 档 / {frames_of(spec)} 帧）")
    sys.exit(1 if problems else 0)

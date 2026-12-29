#!/usr/bin/env python3
"""standing_anchor.py — 锚点立绘：占位的建立、出图登记、度量与合格判据、按着装查锚点状态。

锚点（每套「设计图版本 × 着装」即每个 IllusDesign 一张）是图里的一个正常立绘节点：
(:StandingIllustration {variant_label:'平静', static:1})，挂在 IllusDesign ─expands_to{sync:true}→ 下，
固定调性（vibe）+ 三字段（orientation/motion_tier/frames）+ 伴生 motion.md 建占位时一次写好（常量在下面）。它和普通立绘的差别只有三点：
占位由 char-illus-designer（出设计图时）/ event-stager（建着装占位时）经 ensure 建；出图归 char-stand-designer
（同普通变体的流程），但保存结果要过量测判据（submit）；dashboard 批准要求上游设计图先批准。
它是立绘视频的首帧（把它的 id 传给 char-stand-video 就是首尾帧相同的一段 idle 视频）。

用法（在 game-builder 根下跑，仓根环境的隔离模式）：
  uv run python -I .claude/scripts/standing_anchor.py measure --image <透明底 PNG>
      量一张图，打印 JSON：尺寸、透明占比、外接框、人物高、眼到脚底、YuNet 眼位、两个偏绿比例、sha256
  uv run python -I .claude/scripts/standing_anchor.py check --illus <IllusDesign id[,id…] [--json]
      每套着装的锚点状态：OK / 待审 / 待出图 / 待重出 / 不合格 / 无占位 / 异常 / 无设计图
  uv run python -I .claude/scripts/standing_anchor.py check --pending [--json]
      全部设计图已出、还没有合格锚点的着装，按「可以出图 / 已有立绘视频 / 等审批 / 不合格 / 无设计图」分组
  uv run python -I .claude/scripts/standing_anchor.py ensure [--illus <id[,id…]> | --all] [--dry-run] [--json]
      给还没有锚点节点的着装建占位（平静、static=1、固定姿势、status=0），已建但缺固定姿势的补齐。
      event-stager 建的最小占位（只有 variant_label/static/status）也靠它补齐。幂等，重跑无害。
  uv run python -I .claude/scripts/standing_anchor.py submit --illus <IllusDesign id[,id…]>
      把盘上量着合格的锚点登记进节点（写 prompt_path / image_path、status=10）。
      任一条件不全（锚点节点不在 / 设计图没出 / 提示词缺 / 图缺或不合格）这套就不写图。
  uv run python -I .claude/scripts/standing_anchor.py reset --illus <IllusDesign id[,id…]>
      把这套着装的锚点置 -1（设计图要重出之前用；还没出过图的保持 0）。
退出码：check / ensure 0 全部就绪 / 1 有未就绪 / 2 有 id 查不到或状态异常（measure：文件不在）。
写图的只有 ensure / submit / reset 三个子命令，其余只读。

判据（judge_anchor，全部可以在 char-stand-video 的着装档案 outfits/<hexid>.json 里看到结果）：
  - 尺寸 1024×1536（立绘画幅；align_endpoints.py 断言锚点与立绘同尺寸）
  - 人物高 ÷ 图高 ≥ 92%（立绘原画 94–99%、现有锚点约 98%）
  - 透明（alpha=0 的像素 > 1%）；YuNet 找得到眼睛（正面脸才找得到）
  - 已批准立绘 ≥ 3 张时，人物高与它们的中位数相差 ≤ 4%。不足 3 张不比：举手立绘的外接框是手到脚，
    会把小样本的中位数拉偏约 7%（align_endpoints.py 的举手判定同样是样本 ≥ 3 才判）
  - 人物身上偏绿（绿 − max(红, 蓝) > 30）的像素 ≤ 0.2%，否则做视频时会被绿幕键掉；
    绿 > 红 + 30 的像素 > 0.2% 时去溢色会改色，标 no_despill（抠像时关去溢色）
  - 幕色自动选（2026-11-30 蓝幕支线）：按键控冲突择幕——绿 ≤ 0.2% 用绿；绿超而蓝 ≤ 用蓝（绿色系
    着装：视频垫蓝底、抠像 type=blue）；绿蓝都超才拒。despill 超标不拒，标 no_despill（关去溢色）
    judge_anchor 第三项返回幕色 'green'|'blue'|None
样本池（approved_variants）排除锚点自己（static=1），不然锚点批准后会影响它自己的取景比对。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import unicodedata

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)               # 隔离模式（-I）下脚本目录不在 sys.path 里：snowflake_base62 在这里
from snowflake_base62 import to_hexid, SnowflakeGenerator  # noqa: E402
try:
    import cypher_exec  # noqa: E402
except ImportError:      # 当前解释器缺 neo4j 包：查图回退到子进程，由 cypher_exec.py 换带包的解释器跑
    cypher_exec = None

_GEN = SnowflakeGenerator(machine_id=0)   # ensure 建占位用；线程内逐个取，同一毫秒序列号自动递增

# 游戏里静态立绘的人物高：99_game/tools/process_portrait.py 把人物外接框归一化到这个高度。
# char-stand-video 的 common.DEFAULTS["person_h"] 与 install.py 的归一化都取这个值。
PERSON_H = 1200.0
YUNET_REL = "99_game/tools/face_detection_yunet.onnx"
EXPECT_SIZE = (1024, 1536)          # 立绘画幅（00_init/美术风格.md 的「立绘」分辨率）
MIN_PERSON_RATIO = 0.92             # 人物外接框高 ÷ 图高
MIN_TRANSPARENT_PCT = 1.0           # alpha=0 的像素占比
MAX_GREEN_KEY_PCT = 0.2             # 不透明像素里「绿 − max(红, 蓝) > 30」的占比
MAX_GREEN_DESPILL_PCT = 0.2         # 不透明像素里「绿 > 红 + 30」的占比
PERSON_H_TOL = 0.04                 # 与同着装已批准立绘的人物高中位数相差不超过这个比例
MIN_VARIANTS_RELATIVE = 3           # 已批准立绘至少这么多张才比中位数

# ── 锚点节点约定（Schema：schema/角色/约定.md 的「锚点」一节）──
ANCHOR_VARIANT = "平静"     # 锚点的 variant_label 固定值（同名普通变体会撞：ensure 遇到先报错，先改名）
ANCHOR_STATIC = 1           # static=1 = 这套着装的锚点；缺省 / 0 = 普通表情变体
# 固定调性，建占位时写进节点；char-stand-designer 组提示词时原样取用，不自己推导
ANCHOR_VIBE = "平静放松的中性站姿，正面朝向镜头、安静地看着镜头，是这套着装所有表情的起点"
# 锚点的「默认」站姿英文句：只在 ensure 给新占位补写 motion.md 时当 end_pose 用（占位还没出图，站姿没定）。
# 2026-12-02 起锚点站姿按角色性格写（char-prompt-assembler 模板「锚点分支」），出图组装时会把 end_pose 换成
# 该角色的站姿。正式的视频提示词（引用式锚定）不复述锚点姿势；对照用的 A 臂读的是锚点自己 motion.md 的 end_pose。
# 旧句「arms hanging relaxed at {her} sides, feet apart at shoulder width」画出来是军姿，已废。
# {her} 为代词占位——按角色 gender 填 her/his。
ANCHOR_POSE_EN = ("standing facing the camera in a relaxed natural stance with {her} weight resting on one leg "
                  "and the other foot eased slightly out to the side, head level, looking calmly into the camera "
                  "with lips closed and at ease, arms hanging loosely at {her} sides with a soft bend at the elbows "
                  "and a little space between {her} arms and body, fingers gently curled")
# 锚点的动作档位固定值（motion_spec 口径）：正面 / M 档 39 帧、无保持尾巴；伴生 motion.md 由 ensure 补写
ANCHOR_MOTION = {"orientation": "front", "motion_tier": "M"}
ANCHOR_FIELDS = ("vibe", "orientation", "motion_tier", "frames")   # 节点上应有的固定字段（按写序）

STATE_TEXT = {"OK": "OK", "待审": "待审", "待出图": "待出图", "待重出": "待重出",
              "不合格": "不合格", "无占位": "无占位", "异常": "异常", "无设计图": "无设计图"}


# ── 路径 / 进程 / 文件 ─────────────────────────────────────────────
def project_root(cli=None):
    """Asset 根：--root 参数 > 环境变量 PROXYLOVE_ROOT > game-builder 根 settings.json 的 asset_root。"""
    root = cli or os.environ.get("PROXYLOVE_ROOT")
    if not root:
        sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..")))
        from gamebuilder import paths as _gb
        root = str(_gb.asset_root())
    if not os.path.isfile(os.path.join(HERE, "cypher_exec.py")):
        raise SystemExit("脚本位置不对（.claude/scripts 下找不到 cypher_exec.py）: %s" % HERE)
    return os.path.abspath(root)


def abs_path(root, path):
    return os.path.abspath(path if os.path.isabs(path) else os.path.join(root, path))


def utf8_stdio():
    """Windows 下管道 / 重定向的默认编码可能是 GBK；统一成 UTF-8，并按行刷新（盯得到进度）。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj, indent=1):
    """原子写：先写临时文件再顶替，中途被打断不会留下截断的 JSON。"""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
        f.write("\n")
    os.replace(tmp, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Cypher（经同目录的 cypher_exec.py，与全项目同一个入口）──────────
def q(v):
    """Cypher 字符串字面量：单引号，转义反斜杠与单引号。"""
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def cypher(stmt, root):
    """单条只读查询，返回 JSON 行列表：进程内复用连接（cypher_exec.run_rows）；当前解释器缺 neo4j 包时回退到子进程
    （cypher_exec 自己找 game-builder 根的 settings.json，cwd 无关）。"""
    if cypher_exec is None:
        return cypher_subprocess(stmt, root)
    return cypher_exec.run_rows(stmt)


def cypher_subprocess(stmt, root):
    proc = subprocess.run([sys.executable, os.path.join(HERE, "cypher_exec.py"), "-c", stmt, "--json"],
                          cwd=root, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    out = proc.stdout or ""
    start, end = out.find("["), out.rfind("]")
    if start == -1 or end == -1:
        raise RuntimeError("cypher_exec 没有返回 JSON（退出码 %s）\nstderr: %s\nstdout: %s"
                           % (proc.returncode, proc.stderr, out))
    return json.loads(out[start:end + 1])


def cypher_write(stmts, root):
    """一组写语句（`;`+换行分隔）走 --stdin --multi 单事务执行。失败抛 RuntimeError（含 stderr）。
    调用方负责写后读回。"""
    text = "\n".join(s.rstrip() + ";" for s in stmts) + "\n"
    proc = subprocess.run([sys.executable, os.path.join(HERE, "cypher_exec.py"), "--stdin", "--multi"],
                          cwd=root, input=text, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError("写图失败（退出码 %s）\nstderr: %s\nstdout: %s"
                           % (proc.returncode, proc.stderr, proc.stdout))


# ── 立绘度量（读图 / 外接框 / YuNet 眼位）——char-stand-video 的 common.py 从这里 import ──
def imread_rgba(path):
    """读成 uint8 RGBA（H, W, 4）。没有 alpha 通道的图按不透明处理。"""
    with Image.open(path) as im:
        im = im.convert("RGBA")
    return np.asarray(im).copy()


def bbox_alpha(rgba, thr=127):
    """alpha > thr 的外接框 (top, bot, lf, rt)，含端点；没有不透明像素返回 None。"""
    ys, xs = np.nonzero(rgba[..., 3] > thr)
    if len(xs) == 0:
        return None
    return int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())


def detect_eyes(rgba, yunet_path, score_thr=0.5):
    """YuNet 双眼中心（与 99_game/tools/process_portrait.py normalize_head 同一套模型与参数，在原始分辨率上检测）。
    返回 {"cx", "cy", "level", "face": [x, y, w, h], "score"}；没有脸或模型文件不在返回 None。"""
    import cv2
    if not os.path.exists(yunet_path):
        return None
    try:    # OpenCV 的 DNN 每次建检测器都会往 stderr 打一行 setPreferableTarget 的告警，关掉
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
    except Exception:
        pass
    H, W = rgba.shape[:2]
    bgr = cv2.cvtColor(np.ascontiguousarray(rgba), cv2.COLOR_RGBA2BGR)   # 本模块读进来的都是 RGBA（PIL），别用 BGRA2BGR（红蓝互换后眼位会偏）
    det = cv2.FaceDetectorYN_create(str(yunet_path), "", (W, H), score_thr, 0.3, 1)
    det.setInputSize((W, H))
    _, faces = det.detect(bgr)
    if faces is None or len(faces) == 0:
        return None
    f = max(faces, key=lambda x: float(x[-1]))
    return {"cx": float(f[4] + f[6]) / 2.0, "cy": float(f[5] + f[7]) / 2.0, "level": "L1",
            "face": [float(f[0]), float(f[1]), float(f[2]), float(f[3])], "score": float(f[-1])}


def measure(path, root):
    """量一张立绘。键的集合与顺序不要动：整份结果会存进 char-stand-video 的着装档案（anchor_measure），
    再由别的脚本按字段名读。"""
    rgba = imread_rgba(path)
    H, W = rgba.shape[:2]
    a = rgba[..., 3]
    bb = bbox_alpha(rgba)
    if bb is None:
        raise SystemExit("这张图没有不透明像素: %s" % path)
    top, bot, lf, rt = bb
    person_h = float(bot - top)
    ph = PERSON_H
    eyes = detect_eyes(rgba, abs_path(root, YUNET_REL))
    op = a > 127
    rgb = rgba[..., :3].astype(np.int16)
    gmax = rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])
    bmax = rgb[..., 2] - np.maximum(rgb[..., 0], rgb[..., 1])
    n_op = max(int(op.sum()), 1)
    return {
        "size": [W, H],
        "transparent_pct": round(100.0 * float((a == 0).mean()), 2),
        "bbox": [top, bot, lf, rt],
        "person_h": int(person_h),
        "eye_to_feet": (bot - eyes["cy"]) if eyes else None,
        "norm_eye_to_feet": round((bot - eyes["cy"]) * ph / person_h, 1) if eyes else None,
        "eye_rel_y": round((eyes["cy"] - top) / person_h, 4) if eyes else None,
        "eyes": eyes,
        "green_key_pct": round(100.0 * float(((gmax > 30) & op).sum()) / n_op, 3),
        "green_despill_pct": round(100.0 * float((((rgb[..., 1] - rgb[..., 0]) > 30) & op).sum()) / n_op, 3),
        "blue_key_pct": round(100.0 * float(((bmax > 30) & op).sum()) / n_op, 3),
        "blue_despill_pct": round(100.0 * float((((rgb[..., 2] - rgb[..., 0]) > 30) & op).sum()) / n_op, 3),
        "sha256": sha256(path),
    }


def approved_variants(illus_id, root):
    """该 IllusDesign 下全部已批准的立绘（不限于某一次清单里用到的）——样本多，中位数才稳。
    排除锚点自己（static=1）：不然锚点批准后会被算进它自己的取景比对样本。"""
    return cypher(
        "MATCH (il:IllusDesign {id:%s})-[:expands_to]->(st:StandingIllustration) "
        "WHERE st.status = 11 AND coalesce(st.static, 0) <> 1 "
        "RETURN st.id AS id, st.variant_label AS variant, st.image_path AS image_path ORDER BY id LIMIT 100"
        % q(illus_id), root)


def measure_variants(illus_id, root):
    """量该着装全部已批准立绘，算两个中位数：「眼到脚底 ÷ 人物高」（归一化到人物高 1200；判举手立绘用，
    align_endpoints.py 读 variants.median / n）和人物高（查锚点取景用）。返回 (variants, probs)：
    probs 是原画不在盘上的立绘。variants 的键与算法不要动——整份存进着装档案。"""
    vs, probs = [], []
    for v in approved_variants(illus_id, root):
        p = abs_path(root, v["image_path"]) if v["image_path"] else ""
        if not p or not os.path.exists(p):
            probs.append("%s 的原画不在盘上" % v["variant"])
            continue
        m = measure(p, root)
        vs.append({"id": v["id"], "variant": v["variant"], "norm_eye_to_feet": m["norm_eye_to_feet"],
                   "person_h": m["person_h"], "eyes_level": m["eyes"]["level"] if m["eyes"] else None})
    vals = sorted(v["norm_eye_to_feet"] for v in vs if v["norm_eye_to_feet"] is not None)
    hvals = sorted(v["person_h"] for v in vs)
    return ({"n": len(vals), "items": vs,
             "median": (vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2.0) if vals else None,
             "person_h_median": (hvals[len(hvals) // 2] if len(hvals) % 2 else (hvals[len(hvals) // 2 - 1] + hvals[len(hvals) // 2]) / 2.0) if hvals else None},
            probs)


# ── 判据 ─────────────────────────────────────────────────────────
def judge_anchor(m, variants=None, yunet_ok=True):
    """锚点合不合格。返回 (问题列表, 是否要关去溢色, 幕色 'green'|'blue'|None)。
    纯函数：只吃度量结果，不碰盘也不碰图。
    m 是 measure() 的结果；variants 是 measure_variants() 的第一项（这套着装还没有立绘时传 None）；
    yunet_ok = YuNet 模型文件在不在（不在时量不了眼睛，不能判成「不是正面脸」）。

    幕色自动选（2026-11-30 蓝幕支线）：按**键控冲突**择幕——绿幕键控 ≤ 阈值 → 绿（惯例首选）；
    绿超而蓝 ≤ → 蓝（绿色系着装，如绿裙子，绿幕必键掉人物，落到蓝幕支线——视频垫蓝底、抠像
    type=blue）；两边键控都超才拒（改着装颜色或人工豁免）。
    去溢色冲突（despill）**不拒**，只标 no_despill=True（= 抠像时关去溢色；关了就不会改色，这是
    no_despill 标志的本意）——绿或蓝所选幕的 despill 超 0.2% 时置位。
    阈值常量 MAX_GREEN_* 两幕共用同一数值（语义 = 幕色冲突阈值）。"""
    problems = []
    if not yunet_ok:
        problems.append("缺 YuNet 眼位模型 %s，量不了眼睛（先补模型再查）" % YUNET_REL)
    if tuple(m["size"]) != EXPECT_SIZE:
        problems.append("尺寸 %dx%d 与立绘画幅 %dx%d 不一致（锚点要和立绘同一取景）"
                        % (m["size"][0], m["size"][1], EXPECT_SIZE[0], EXPECT_SIZE[1]))
    if m["size"][1] and m["person_h"] / float(m["size"][1]) < MIN_PERSON_RATIO:
        problems.append("人物只占画面高度的 %.1f%%（要 ≥ %.0f%%），取景与立绘不一致（立绘约占 94–99%%）"
                        % (100.0 * m["person_h"] / m["size"][1], MIN_PERSON_RATIO * 100))
    if m["transparent_pct"] < MIN_TRANSPARENT_PCT:
        problems.append("不是透明底（alpha=0 只占 %.2f%%）" % m["transparent_pct"])
    if yunet_ok and not m["eyes"]:
        problems.append("YuNet 找不到眼睛（不是正面脸？）")
    hm = (variants or {}).get("person_h_median")
    if hm and (variants.get("n") or 0) >= MIN_VARIANTS_RELATIVE and abs(m["person_h"] / hm - 1.0) > PERSON_H_TOL:
        problems.append("人物高 %d 与这套着装的立绘（中位数 %d）差 %.1f%%，取景不一致（相差不得超过 %.0f%%）"
                        % (m["person_h"], round(hm), 100.0 * (m["person_h"] / hm - 1.0), PERSON_H_TOL * 100))
    green_ok = m["green_key_pct"] <= MAX_GREEN_KEY_PCT
    blue_ok = m["blue_key_pct"] <= MAX_GREEN_KEY_PCT
    screen = "green" if green_ok else ("blue" if blue_ok else None)
    if screen is None:
        if m["green_key_pct"] > MAX_GREEN_KEY_PCT:
            problems.append("人物身上有 %.2f%% 的像素偏绿，会被绿幕键掉" % m["green_key_pct"])
        if m["blue_key_pct"] > MAX_GREEN_KEY_PCT:
            problems.append("人物身上有 %.2f%% 的像素偏蓝，会被蓝幕键掉（绿蓝两幕都用不了，改着装颜色或人工豁免）"
                            % m["blue_key_pct"])
        no_despill = True
    else:
        despill = m["green_despill_pct"] if screen == "green" else m["blue_despill_pct"]
        no_despill = despill > MAX_GREEN_DESPILL_PCT
    return problems, no_despill, screen


# ── 按着装查状态 ───────────────────────────────────────────────────
def list_outfits(ids, root, pending_only=False):
    """一批 IllusDesign 的基本信息，一次查询取回：{illus_id: info}。
    ids 给列表就查这些；不给且 pending_only 时 = 全部设计图已出的（status 10 / 11）。
    info 带：status、image_path、着装名、角色 id 与名字、立绘视频数、已批准立绘数（不含锚点）、
    锚点节点（id / status / 登记的路径 / 固定姿势字段）。"""
    if ids:
        where = "WHERE " + " OR ".join("i.id = %s" % q(i) for i in ids)
    elif pending_only:
        where = "WHERE i.status = 10 OR i.status = 11"
    else:
        where = ""
    rows = cypher(
        "MATCH (i:IllusDesign) %s "
        "OPTIONAL MATCH (i)<-[:outfit_for]-(cos:CostumeStyle)<-[:has_costume]-(ch:Character) "
        "RETURN i.id AS illus, i.status AS status, i.image_path AS image_path, "
        "cos.name AS costume, ch.id AS char_id, ch.name AS who, ch.gender AS gender LIMIT 500" % where, root)
    out = {}
    for r in rows:
        image = r.get("image_path") or None
        cdir = os.path.dirname(image).replace("\\", "/") if image else None
        out[r["illus"]] = {
            "illus": r["illus"], "status": r.get("status"), "who": r.get("who") or "", "char": r.get("char_id"),
            "gender": r.get("gender") or "", "costume": r.get("costume") or "", "image_path": image,
            "design_exists": bool(image) and os.path.exists(abs_path(root, image)),
            "costume_dir": cdir,
            "anchor_id": None, "anchor_status": None, "anchor_label": None,
            "anchor_prompt_path": None, "anchor_image_path": None,
            "anchor_fields": {}, "n_anchors": 0,
            "videos": 0, "n_variants": 0,
        }
    if not out:
        return out
    for r in cypher("MATCH (i:IllusDesign)-[:expands_to]->(:StandingIllustration)-[:produces]->(v:StandingVideo) "
                    "RETURN i.id AS illus, count(v) AS n LIMIT 500", root):
        if r["illus"] in out:
            out[r["illus"]]["videos"] = int(r["n"])
    for r in cypher("MATCH (i:IllusDesign)-[:expands_to]->(st:StandingIllustration) "
                    "WHERE st.status = 11 AND coalesce(st.static, 0) <> 1 "
                    "RETURN i.id AS illus, count(st) AS n LIMIT 500", root):
        if r["illus"] in out:
            out[r["illus"]]["n_variants"] = int(r["n"])
    # 锚点节点（static=1；正常恰一个）
    for r in cypher(
            "MATCH (i:IllusDesign)-[:expands_to]->(st:StandingIllustration) WHERE coalesce(st.static, 0) = 1 "
            "RETURN i.id AS illus, st.id AS id, st.variant_label AS label, st.status AS status, "
            "st.prompt_path AS prompt_path, st.image_path AS image_path, "
            "st.vibe AS vibe, st.orientation AS orientation, st.motion_tier AS motion_tier, "
            "st.frames AS frames LIMIT 500", root):
        d = out.get(r["illus"])
        if not d:
            continue
        d["n_anchors"] += 1
        d["anchor_id"], d["anchor_status"], d["anchor_label"] = r["id"], r.get("status"), r.get("label")
        d["anchor_prompt_path"] = r.get("prompt_path")
        d["anchor_image_path"] = r.get("image_path")
        d["anchor_fields"] = {k: r.get(k) for k in ANCHOR_FIELDS}
    return out


def _id_file_candidates(aid):
    """一个节点 id 在文件系统上的候选文件名：hexid 优先（ID 约定），裸 id 兜底（NTFS 大小写脱敏，
    同批 id 只在末位大小写不同时会撞——所以文件名一律 hexid；裸 id 只为了认出旧产物）。"""
    out = []
    try:
        out.append(to_hexid(aid))
    except Exception:                       # noqa: BLE001  id 不合法时只剩原样
        pass
    if aid not in out:
        out.append(aid)
    return out


def anchor_paths(info, root):
    """锚点文件的项目根相对路径 (prompt_path, image_path)：节点上登记的优先；
    没登记（或没到盘上）按 <着装目录>/立绘/<hexid 或裸 id> 推导，取第一个存在的，都没有就给首候选。"""
    aid = info.get("anchor_id")
    if not aid:
        return None, None
    reg_p = (info.get("anchor_prompt_path") or "").replace("\\", "/") or None
    reg_i = (info.get("anchor_image_path") or "").replace("\\", "/") or None
    cdir = info.get("costume_dir")
    prompt, image = reg_p, reg_i
    if cdir:
        cands = _id_file_candidates(aid)
        if not prompt:
            hit = next((cdir + "/立绘/" + c + ".md" for c in cands
                        if os.path.exists(abs_path(root, cdir + "/立绘/" + c + ".md"))), None)
            prompt = hit or (cdir + "/立绘/" + cands[0] + ".md")
        if not image:
            hit = next((cdir + "/立绘/" + c + ".png" for c in cands
                        if os.path.exists(abs_path(root, cdir + "/立绘/" + c + ".png"))), None)
            image = hit or (cdir + "/立绘/" + cands[0] + ".png")
    return prompt, image


def anchor_state_of(info, root, variants=None, do_measure=True):
    """一套着装的锚点状态（节点 status + 文件 → 状态），只读。返回 outfit_status 同构的 dict。
    variants 已量好就传进来（省一次立绘度量）；do_measure=False 只推状态不量图（批量圈范围用）。"""
    d = dict(info)
    d.update(state=None, ok=False, measure=None, problems=[], no_despill=False, screen=None,
             file_ok=None, variants=variants)
    if (d.get("n_anchors") or 0) > 1:
        d.update(state="异常", problems=["这套着装下有 %d 个 static=1 的立绘，要人工合并（查：MATCH (i:IllusDesign {id:'%s'})-[:expands_to]->(s:StandingIllustration) WHERE s.static = 1 RETURN s.id）"
                                        % (d["n_anchors"], d["illus"])])
        return d
    if not d["design_exists"]:
        d["state"] = "无设计图"
        d["problems"] = ["设计图还没出（IllusDesign status=%s）或文件不在盘上，出不了锚点" % d["status"]
                         if not d["image_path"] else "设计图文件不在盘上：%s" % d["image_path"]]
        return d
    if (d.get("n_anchors") or 0) == 0:
        d.update(state="无占位", problems=["没有锚点节点：先跑 standing_anchor.py ensure --illus %s" % d["illus"]])
        return d
    prompt_rel, image_rel = anchor_paths(d, root)
    has_png = bool(image_rel) and os.path.exists(abs_path(root, image_rel))
    has_prompt = bool(prompt_rel) and os.path.exists(abs_path(root, prompt_rel))
    d["anchor"] = image_rel
    d["anchor_md"] = prompt_rel
    d["has_prompt"], d["exists"] = has_prompt, has_png
    st = d.get("anchor_status")
    if st in (0, -1) or st is None:
        # 提示词不预生成：占位节点在、没图就是该出图（提示词由 char-stand-designer 出图时组装）
        d["state"] = "待重出" if has_png else "待出图"   # 待重出=被驳回/作废，旧图不算数
        return d
    # 10 / 11：必须节点登记了路径、文件在、量测过判据
    if not bool(d.get("anchor_image_path")):
        d.update(state="不合格", problems=["节点是 %s 但没登记 image_path（出图后要跑 submit 登记）" % STATE_TEXT.get(st, st)])
        return d
    if not has_png or not has_prompt:
        d.update(state="不合格", problems=["节点是 %s 但文件不在盘上：%s" % (STATE_TEXT.get(st, st),
                                          "、".join(x for x in (None if has_png else image_rel,
                                                               None if has_prompt else prompt_rel) if x))])
        return d
    if not do_measure:
        return d
    yunet_ok = os.path.exists(abs_path(root, YUNET_REL))
    try:
        m = measure(abs_path(root, image_rel), root)
        if variants is None:
            variants, probs = measure_variants(d["illus"], root)
        else:
            probs = []
    except SystemExit as exc:                  # 没有不透明像素这一类硬性问题
        d.update(state="不合格", problems=[str(exc)])
        return d
    problems, no_despill, screen = judge_anchor(m, variants, yunet_ok)
    d.update(variants=variants, measure=m, problems=list(probs) + problems, no_despill=no_despill,
             screen=screen, file_ok=not (probs or problems),
             state=("待审" if st == 10 else "OK") if not (probs or problems) else "不合格",
             ok=st == 11 and not (probs or problems))
    return d


def outfit_status(illus_id, root, info=None):
    """一套着装（一个 IllusDesign）的锚点状态。只读。节点查不到返回 None。
    state：OK / 待审 / 待出图 / 待重出 / 不合格 / 无占位 / 异常 / 无设计图。
    只有节点登记了图（10 / 11）的时候才量立绘、量锚点（别的状态用不着，量一遍要好几十秒）。"""
    d = dict(info) if info else (list_outfits([illus_id], root).get(illus_id))
    if not d:
        return None
    return anchor_state_of(d, root)


def _w(s):
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _pad(s, n):
    return s + " " * max(0, n - _w(s))


def describe(d):
    """一套着装的一行说明（状态后面的那一段）。"""
    name = "%s %s（%s）" % (d.get("who") or "?", d.get("costume") or "?", d["illus"])
    tail = "IllusDesign %s；锚点节点 %s" % (d.get("status"), d.get("anchor_id") or "无")
    st = d.get("anchor_status")
    scr = d.get("screen")
    scr_txt = "，%s幕%s" % ("蓝" if scr == "blue" else "绿",
                            "，抠像将关去溢色" if d.get("no_despill") else "") if scr else ""
    if d["state"] == "OK" and d.get("measure"):
        m = d["measure"]
        tail += "（%s%s）%dx%d，人物高 %d（%.1f%%），透明 %.1f%%；" % (
            STATE_TEXT.get(st, st), scr_txt, m["size"][0], m["size"][1], m["person_h"],
            100.0 * m["person_h"] / m["size"][1], m["transparent_pct"])
    elif d["state"] == "待审":
        tail += "（10，图量着合格%s，等 dashboard 批准）；" % scr_txt
    elif d["state"] == "不合格":
        tail += "（%s）问题：%s；" % (STATE_TEXT.get(st, st), "；".join(d["problems"]))
    elif d["state"] == "待出图":
        tail += "（%s）等 char-stand-designer 出图（提示词到时组装）；" % STATE_TEXT.get(st, st)
    elif d["state"] == "待重出":
        tail += "（%s）旧图还在盘上但节点已作废，重新出图覆盖；" % STATE_TEXT.get(st, st)
    elif d["state"] == "无占位":
        tail += "；"
    elif d["state"] == "异常":
        tail += "问题：%s；" % "；".join(d["problems"])
    else:
        tail += "无设计图；"
    return name, tail + "已批准立绘 %d 个；立绘视频 %d 段" % (d.get("n_variants") or 0, d.get("videos") or 0)


def _hint(ids, text):
    return ("  %s：%s" % (text, ",".join(ids))) if ids else None


def cmd_check(args, root):
    ids = [x.strip() for x in args.illus.split(",") if x.strip()] if args.illus else None
    infos = list_outfits(ids, root, pending_only=args.pending)
    missing = [i for i in (ids or []) if i not in infos]
    allres = [outfit_status(i, root, infos[i]) for i in sorted(infos)]
    n_ok = sum(1 for r in allres if r["ok"])
    results = [r for r in allres if not r["ok"]] if args.pending else allres
    if args.json:
        print(json.dumps({"results": results, "missing": missing, "n_ok": n_ok}, ensure_ascii=False, indent=1))
        return 2 if missing else (0 if all(r["ok"] for r in results) else 1)
    if n_ok and args.pending:
        print("另有 %d 套已有合格锚点，没列出" % n_ok)
    if not results:
        print("没有待处理的着装")
        return 0
    print("%s  %s" % ("状态", "着装"))
    for d in results:
        name, tail = describe(d)
        print("%s  %s  %s" % (_pad(d["state"], 10), _pad(name, 44), tail))
    for i in missing:
        print("查不到     %s  图里没有这个 IllusDesign" % i)
    gen = [r for r in results if r["state"] in ("待出图", "待重出", "无占位")]
    can = [r for r in gen if not r.get("videos")]
    hold = [r for r in gen if r.get("videos")]
    noanchor = [r for r in gen if r["state"] == "无占位"]
    notes = []
    if can:
        ids_txt = ",".join(r["anchor_id"] for r in can if r.get("anchor_id"))
        if ids_txt:
            notes.append("  出锚点图（付费，按锚点立绘 id 传）：char-stand-designer %s" % ids_txt)
        if noanchor:
            notes.append("  其中 %d 套还没有锚点节点，先跑：standing_anchor.py ensure --illus %s"
                         % (len(noanchor), ",".join(r["illus"] for r in noanchor)))
    if hold:
        notes.append(_hint([r["illus"] for r in hold], "已有立绘视频、不自动重出的（要换锚点先把视频节点置回 -1）"))
    wait = [r for r in results if r["state"] == "待审"]
    if wait:
        notes.append(_hint([r["illus"] for r in wait], "图已出、等 dashboard 审批的"))
    bad = [r for r in results if r["state"] == "不合格"]
    if bad:
        notes.append(_hint([r["illus"] for r in bad], "不合格、按问题重出的"))
    nodesign = [r["illus"] for r in results if r["state"] == "无设计图"]
    if nodesign:
        notes.append("  设计图还没出、出不了锚点的: %s（先走 char-illus-designer <char_id> 出设计图）" % ",".join(nodesign))
    if missing:
        notes.append("  有 %d 个 id 查不到: %s" % (len(missing), ",".join(missing)))
    notes = [x for x in notes if x]
    if notes:
        print("\n" + "\n".join(notes))
    if missing:
        return 2
    return 0 if all(r["ok"] for r in results) else 1


# ── 写图的三个子命令：ensure（建占位）/ submit（出图登记）/ reset（设计图重出前置）──

def _probe_all(illus_ids, root):
    """批量锚点预检（两条查询，不逐套起子进程）→ {illus: (锚点行列表, 撞名「平静」id 列表)}。"""
    where = ("(" + " OR ".join("il.id = %s" % q(i) for i in illus_ids) + ") AND ") if illus_ids else ""
    anchors = {}
    for r in cypher(
            "MATCH (il:IllusDesign)-[r:expands_to]->(st:StandingIllustration) "
            "WHERE %scoalesce(st.static, 0) = 1 "
            "RETURN il.id AS illus, st.id AS id, r.sync AS sync, st.vibe AS vibe, "
            "st.orientation AS orientation, st.motion_tier AS motion_tier, st.frames AS frames LIMIT 500" % where, root):
        anchors.setdefault(r["illus"], []).append(r)
    clash = {}
    for r in cypher(
            "MATCH (il:IllusDesign)-[:expands_to]->(st:StandingIllustration) "
            "WHERE %s(coalesce(st.static, 0) = 0 AND st.variant_label = %s) "
            "RETURN il.id AS illus, collect(st.id) AS ids LIMIT 500" % (where, q(ANCHOR_VARIANT)), root):
        clash[r["illus"]] = r.get("ids") or []
    return {i: (anchors.get(i, []), clash.get(i, [])) for i in illus_ids}


def _probe_anchors(illus_id, root):
    """一套着装的锚点节点现状（ensure 预检/读回）：(锚点行列表, 撞名「平静」id 列表)。"""
    return _probe_all([illus_id], root)[illus_id]


def _anchor_pose_filled(gender):
    """锚点姿势英文句：按角色 gender 填代词（男 his，女/缺省 her——缺省报错由调用方把关）。"""
    her = "his" if (gender or "").strip() == "男" else "her"
    return ANCHOR_POSE_EN.replace("{her}", her)


def _motion_md_path(info, anchor_id):
    """锚点伴生 motion.md 的项目根相对路径：<着装目录>/立绘/<hexid>.motion.md。"""
    cdir = info.get("costume_dir")
    if not cdir or not anchor_id:
        return None
    return "%s/立绘/%s.motion.md" % (cdir, to_hexid(anchor_id))


def _fixed_field_sets(fields):
    """缺哪些固定字段 → 对应的 SET 子句串。fields = {vibe, orientation, motion_tier, frames}（查回来的）。
    六字段（eye/brow/…）2026-12-01 已退役：锚点姿势的载体是伴生 motion.md 的 end_pose（2026-12-02 起按角色写），不再落节点。"""
    sets = []
    if not fields.get("vibe"):
        sets.append("a.vibe = %s" % q(ANCHOR_VIBE))
    if not fields.get("orientation"):
        sets.append("a.orientation = %s" % q(ANCHOR_MOTION["orientation"]))
    if not fields.get("motion_tier"):
        sets.append("a.motion_tier = %s" % q(ANCHOR_MOTION["motion_tier"]))
    if fields.get("frames") is None:
        sets.append("a.frames = %d" % 39)
    return sets


def _ensure_one(info, probe, root, dry):
    """一套：返回 (动作, 说明, 新锚点 id)。动作 ∈ create / fill / skip / error。
    除节点字段外还负责伴生 motion.md：缺失就补写固定内容（锚点 idle 段规格）。"""
    import motion_spec
    anchors, clash = probe
    if len(anchors) > 1:
        return "error", "已有 %d 个 static=1 的锚点，要人工合并：%s" % (
            len(anchors), ",".join(a["id"] for a in anchors)), None
    if clash:
        return "error", "这套着装已有叫「%s」的普通立绘（%s），先把它改名再建锚点" % (
            ANCHOR_VARIANT, ",".join(clash)), None
    md_rel = _motion_md_path(info, anchors[0]["id"] if anchors else None)
    if anchors:
        a = anchors[0]
        md_rel = _motion_md_path(info, a["id"])
        sets = _fixed_field_sets(a)
        if a.get("sync") is not True:
            sets.append("r.sync = true")
        md_missing = bool(md_rel) and not os.path.exists(abs_path(root, md_rel))
        if not sets and not md_missing:
            return "skip", "锚点已就绪", a["id"]
        # 补字段与边属性（有 id 就 MATCH，不 MERGE）
        stmts = []
        field_sets = [s for s in sets if s.startswith("a.")]
        if field_sets:
            stmts.append("MATCH (a:StandingIllustration {id:%s}) SET %s;" % (q(a["id"]), ", ".join(field_sets)))
        if "r.sync = true" in sets:
            stmts.append("MATCH (il:IllusDesign {id:%s})-[r:expands_to]->(a:StandingIllustration {id:%s}) "
                         "SET r.sync = true;" % (q(info["illus"]), q(a["id"])))
        if not dry:
            if stmts:
                cypher_write(stmts, root)
            if md_missing:
                _write_anchor_motion_md(info, a["id"], root)
        msg = "补齐 " + "、".join(s.split("=")[0].strip().split(".")[-1] for s in sets)
        if md_missing:
            msg += " + motion.md"
        return "fill", msg, a["id"]
    # 没有：新建占位
    new_id = _GEN.next_id_hexid()
    sets = ["a.variant_label = %s" % q(ANCHOR_VARIANT), "a.static = 1", "a.status = 0"]
    sets += _fixed_field_sets({})
    stmts = [
        "MERGE (a:StandingIllustration {id:%s}) ON CREATE SET %s;" % (q(new_id), ", ".join(sets)),
        "MATCH (il:IllusDesign {id:%s}), (a:StandingIllustration {id:%s}) "
        "MERGE (il)-[r:expands_to]->(a) SET r.sync = true;" % (q(info["illus"]), q(new_id)),
    ]
    md_rel = _motion_md_path(info, new_id)
    if not dry:
        cypher_write(stmts, root)
        if md_rel:
            _write_anchor_motion_md(info, new_id, root)
    return "create", "新建（含 motion.md）", new_id


def _write_anchor_motion_md(info, anchor_id, root):
    """补写锚点伴生 motion.md（固定 idle 规格；性别决定代词）。性别缺失时报错不猜。"""
    import motion_spec
    gender = (info.get("gender") or "").strip()
    if gender not in ("男", "女"):
        raise SystemExit("锚点 %s 的角色 gender 缺失或不是 男/女，代词没法定——先在 dashboard 补 Character.gender" % anchor_id)
    md_rel = _motion_md_path(info, anchor_id)
    if not md_rel:
        raise SystemExit("锚点 %s 缺着装目录（costume_dir），motion.md 没地方放" % anchor_id)
    pose = _anchor_pose_filled(gender)
    text = motion_spec.anchor_motion_md(pose, she=("he" if gender == "男" else "she"),
                                        her=("his" if gender == "男" else "her"))
    problems, _w = motion_spec.validate(motion_spec.parse(text))
    if problems:
        raise SystemExit("锚点 motion.md 自检不过: %s" % problems)
    dst = abs_path(root, md_rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("   motion.md 补写 %s" % md_rel)


def cmd_ensure(args, root):
    ids = [x.strip() for x in args.illus.split(",") if x.strip()] if args.illus else None
    if not ids and not args.all and not args.pending_all:
        print("要给谁建：--illus <IllusDesign id,…>、--all（全部着装）或 --pending-all（设计图已出的）之一")
        return 2
    if ids:
        infos = list_outfits(ids, root)
    elif args.all:
        rows = cypher("MATCH (i:IllusDesign) RETURN i.id AS id LIMIT 500", root)
        infos = list_outfits([r["id"] for r in rows], root)
    else:  # --pending-all：设计图已出的
        infos = list_outfits(None, root, pending_only=True)
    missing = [i for i in (ids or []) if i not in infos]
    probes = _probe_all(sorted(infos), root)
    report = {"created": [], "filled": [], "skipped": [], "errors": [], "missing": missing}
    n = {"create": 0, "fill": 0, "skip": 0, "error": 0}
    for i in sorted(infos):
        action, msg, new_id = _ensure_one(infos[i], probes[i], root, args.dry_run)
        d = infos[i]
        line = "%s %s（%s）%s" % (d.get("who") or "?", d.get("costume") or "?", i,
                                 " → %s" % new_id if new_id else "")
        if action == "error":
            report["errors"].append({"illus": i, "why": msg})
            print("异常   %s：%s" % (line, msg))
        elif action == "skip":
            report["skipped"].append({"illus": i, "anchor": new_id})
        else:
            report["created" if action == "create" else "filled"].append(
                {"illus": i, "anchor": new_id, "who": d.get("who"), "costume": d.get("costume")})
            print("%-6s %s：%s" % ("建占位" if action == "create" else "补字段", line, msg))
        n[action] += 1
    touched = [x["illus"] for x in report["created"] + report["filled"]]
    if not args.dry_run and touched:
        # 写后读回：每个动过的 illus 恰一个锚点、static=1、固定字段齐全、边 sync
        bad = []
        for i, probe in _probe_all(touched, root).items():
            anchors, _c = probe
            md = _motion_md_path(infos[i], anchors[0]["id"]) if len(anchors) == 1 else None
            if (len(anchors) != 1 or _fixed_field_sets(anchors[0]) or anchors[0].get("sync") is not True
                    or not md or not os.path.exists(abs_path(root, md))):
                bad.append(i)
        print("读回核对 %d 套：%s" % (len(touched), "全部就绪" if not bad else "不对 %s" % ",".join(bad)))
        if bad:
            report["errors"] += [{"illus": i, "why": "读回不对"} for i in bad]
    if args.dry_run:
        print("（dry-run：没有写图）")
    print("建占位 %d、补字段 %d、已就绪 %d、异常 %d%s" % (
        n["create"], n["fill"], n["skip"], n["error"],
        "、查不到 %d" % len(missing) if missing else ""))
    if missing:
        print("有 %d 个 id 查不到: %s" % (len(missing), ", ".join(missing)))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    rc = 2 if missing else (1 if (n["error"] or (report["errors"] and not args.dry_run)) else 0)
    return rc


def cmd_submit(args, root):
    """把盘上量着合格的锚点登记进节点（prompt_path / image_path、status=10）。
    条件不全的那套不写图，逐套说明原因。节点已是 10 / 11 的跳过（不能把 11 降回 10）。"""
    ids = [x.strip() for x in args.illus.split(",") if x.strip()] if args.illus else None
    if not ids:
        print("要登记哪几套：--illus <IllusDesign id,…>（submit 不做全量——批量出图后按本批 id 交）")
        return 2
    infos = list_outfits(ids, root)
    missing = [i for i in ids if i not in infos]
    report = {"submitted": [], "skipped": [], "rejected": [], "missing": missing}
    for i in ids:
        if i not in infos:
            print("查不到 %s：图里没有这个 IllusDesign" % i)
            continue
        d = infos[i]
        tag = "%s %s（%s）" % (d.get("who") or "?", d.get("costume") or "?", i)
        st = d.get("anchor_status")
        if (d.get("n_anchors") or 0) != 1:
            report["rejected"].append({"illus": i, "why": "锚点节点 %d 个" % (d.get("n_anchors") or 0)})
            print("拒绝   %s：锚点节点 %d 个，先处理（ensure / 人工合并）" % (tag, d.get("n_anchors") or 0))
            continue
        if st in (10, 11):
            report["skipped"].append({"illus": i, "anchor": d["anchor_id"], "status": st})
            print("跳过   %s：锚点已是 %s，不动" % (tag, STATE_TEXT.get(st, st)))
            continue
        if not d["design_exists"]:
            report["rejected"].append({"illus": i, "why": "设计图没出或不在盘上"})
            print("拒绝   %s：设计图还没出（IllusDesign status=%s），出不了也登记不了锚点" % (tag, d.get("status")))
            continue
        prompt_rel, image_rel = anchor_paths(d, root)
        have_prompt = bool(prompt_rel) and os.path.exists(abs_path(root, prompt_rel))
        have_image = bool(image_rel) and os.path.exists(abs_path(root, image_rel))
        if not have_prompt or not have_image:
            miss = "、".join(x for x, b in ((prompt_rel, have_prompt), (image_rel, have_image)) if not b)
            report["skipped"].append({"illus": i, "why": "缺文件", "missing": miss})
            print("跳过   %s：还没有可登记的产物（缺 %s）——先让 char-stand-designer 出图" % (tag, miss))
            continue
        try:
            m = measure(abs_path(root, image_rel), root)
            variants, probs = measure_variants(i, root)
        except SystemExit as exc:
            report["rejected"].append({"illus": i, "why": str(exc)})
            print("拒绝   %s：%s" % (tag, exc))
            continue
        problems, no_despill, screen = judge_anchor(m, variants, os.path.exists(abs_path(root, YUNET_REL)))
        if probs or problems:
            report["rejected"].append({"illus": i, "why": "判据不过", "problems": list(probs) + problems})
            print("拒绝   %s：判据不过——%s" % (tag, "；".join(list(probs) + problems)))
            continue
        report_entry = {"illus": i, "anchor": d["anchor_id"], "image": image_rel, "prompt": prompt_rel,
                        "screen": screen}
        stmts = ["MATCH (a:StandingIllustration {id:%s}) SET a.prompt_path = %s, a.image_path = %s, a.status = 10;"
                 % (q(d["anchor_id"]), q(prompt_rel), q(image_rel))]
        cypher_write(stmts, root)
        back = cypher("MATCH (a:StandingIllustration {id:%s}) RETURN a.status AS st, a.image_path AS img "
                      "LIMIT 1" % q(d["anchor_id"]), root)
        ok = back and back[0].get("st") == 10 and back[0].get("img") == image_rel
        if not ok:
            report["rejected"].append({"illus": i, "why": "读回不对"})
            print("异常   %s：写后读回不对（status=%s）" % (tag, back[0].get("st") if back else "查无"))
            continue
        report["submitted"].append(report_entry)
        print("登记   %s：锚点 %s → %s（人物高 %d，透明 %.1f%%，%s幕%s）"
              % (tag, d["anchor_id"], image_rel, m["person_h"], m["transparent_pct"],
                 "绿" if screen == "green" else "蓝",
                 "；去溢色冲突超标，抠像时将关闭去溢色（no_despill）" if no_despill else ""))
    ok_n = len(report["submitted"])
    print("登记 %d、跳过 %d、拒绝 %d%s" % (ok_n, len(report["skipped"]), len(report["rejected"]),
                                          "、查不到 %d" % len(missing) if missing else ""))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    return 2 if missing else (1 if report["rejected"] else 0)


def cmd_reset(args, root):
    """把这套着装的锚点置 -1（设计图要重出之前用）。出过图的（10 / 11）才动；还没出图的保持 0。
    不挪文件：旧图不算数这件事由 status 表达（check 会把「图在盘上但节点是 0/-1」报成待重出）。"""
    ids = [x.strip() for x in args.illus.split(",") if x.strip()] if args.illus else None
    if not ids:
        print("要重置哪几套：--illus <IllusDesign id,…>")
        return 2
    infos = list_outfits(ids, root)
    missing = [i for i in ids if i not in infos]
    touched = []
    for i in ids:
        if i not in infos:
            print("查不到 %s：图里没有这个 IllusDesign" % i)
            continue
        d = infos[i]
        tag = "%s %s（%s）" % (d.get("who") or "?", d.get("costume") or "?", i)
        if (d.get("n_anchors") or 0) != 1:
            print("异常   %s：锚点节点 %d 个，不动" % (tag, d.get("n_anchors") or 0))
            continue
        st = d.get("anchor_status")
        if st not in (10, 11):
            print("跳过   %s：锚点还没出过图（status=%s），保持 0" % (tag, st))
            continue
        cypher_write(["MATCH (il:IllusDesign {id:%s})-[r:expands_to]->(a:StandingIllustration) "
                      "WHERE coalesce(a.static, 0) = 1 SET a.status = -1;" % q(i)], root)
        back = cypher("MATCH (il:IllusDesign {id:%s})-[:expands_to]->(a:StandingIllustration) "
                      "WHERE coalesce(a.static, 0) = 1 RETURN a.status AS st LIMIT 1" % q(i), root)
        if not back or back[0].get("st") != -1:
            print("异常   %s：读回不对（status=%s）" % (tag, back[0].get("st") if back else "查无"))
            continue
        touched.append(i)
        print("置 -1  %s：锚点 %s（%s → -1，图还留在盘上，check 会报待重出）" % (tag, d["anchor_id"], STATE_TEXT.get(st, st)))
    print("置 -1 %d 套%s" % (len(touched), "、查不到 %d" % len(missing) if missing else ""))
    return 2 if missing else 0


def cmd_measure(args, root):
    if not os.path.isfile(abs_path(root, args.image)):
        raise SystemExit("文件不在: %s" % args.image)
    print(json.dumps(measure(abs_path(root, args.image), root), ensure_ascii=False, indent=1))
    return 0


def main():
    utf8_stdio()
    ap = argparse.ArgumentParser(description="立绘锚点：度量、合格判据、按着装查状态")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("measure", help="量一张立绘")
    p.add_argument("--image", required=True, help="透明底 PNG（项目根相对或绝对）")
    p.set_defaults(fn=cmd_measure)
    p = sub.add_parser("check", help="每套着装的锚点状态")
    p.add_argument("--illus", default=None, help="IllusDesign id，逗号分隔")
    p.add_argument("--pending", action="store_true", help="不给 --illus 时：全部设计图已出、还没有合格锚点的着装")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("ensure", help="给还没有锚点节点的着装建占位（写图，幂等）")
    p.add_argument("--illus", default=None, help="IllusDesign id，逗号分隔")
    p.add_argument("--all", action="store_true", help="全部着装（含占位与作废的）")
    p.add_argument("--pending-all", action="store_true", help="全部设计图已出（10 / 11）的着装")
    p.add_argument("--dry-run", action="store_true", help="只打印要给谁建，不写图")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_ensure)
    p = sub.add_parser("submit", help="把盘上量着合格的锚点登记进节点：写路径、status=10（写图）")
    p.add_argument("--illus", required=True, help="IllusDesign id，逗号分隔")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_submit)
    p = sub.add_parser("reset", help="把这套着装的锚点置 -1（设计图要重出之前用；写图）")
    p.add_argument("--illus", required=True, help="IllusDesign id，逗号分隔")
    p.set_defaults(fn=cmd_reset)
    for p in sub.choices.values():
        p.add_argument("--root", default=None)
    args = ap.parse_args()
    root = project_root(args.root)
    return args.fn(args, root)


if __name__ == "__main__":
    sys.exit(main())

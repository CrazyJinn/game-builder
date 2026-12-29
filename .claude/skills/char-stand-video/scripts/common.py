"""char-stand-video 公共函数：项目根与路径、hexid、Cypher 执行、帧文件、预乘 alpha 换算、ffmpeg。

立绘的读图 / 外接框 / YuNet 眼位三个函数（imread_rgba / bbox_alpha / detect_eyes）在文件头从项目根的
.claude/scripts/standing_anchor.py import——锚点（平静立绘 static=1）的度量、状态与合格判据也归那个脚本。

所有脚本都以仓根环境的隔离模式跑：uv run python -I <脚本> …
（隔离模式下脚本目录不在 sys.path 里，所以每个脚本开头先把自己的目录插进去再 import common。）
"""
import glob
import hashlib
import json
import os
import re
import subprocess
import sys

import numpy as np
from PIL import Image

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE_ROOT = os.path.abspath(os.path.join(SKILL_DIR, "..", "..", ".."))   # game-builder 根（.claude/ 在它下面）
if CORE_ROOT not in sys.path:
    sys.path.insert(0, CORE_ROOT)
from gamebuilder import paths as _gb  # noqa: E402
SKILL_NAME = os.path.basename(SKILL_DIR)
# 工作区目录名写死，不从 SKILL_NAME 推：立绘视频分两个 skill（char-stand-video 生成、standing-video-finish
# 抠像并进游戏），下游 skill 复用这里的模块，两边必须落在同一个工作区——着装档案 outfits/、安装报告、
# 还没装进游戏的那部分原片、验证日志都在里面，按 skill 名各开一个会让下游找不到上游写的东西。
WORK_DIR_NAME = "char-stand-video"
# 工作区放在项目根的 .cache/ 下，不放 .tmp/（2026-11-30 用户裁定）：.tmp 是「用后即删」的临时目录，
# 而这里有几样要跨会话长期留着的东西——还没装进游戏的原片（批准之后抠像要用）、每段必留的端点图（复查与安装要用）、
# 手写着装档案、动作表、安装报告。
# 以前在 .tmp/ 下，2026-11-30 晚用户要清空 .tmp 时整体搬到了这里。.cache/ 已在 .gitignore 里。
WORK_ROOT_NAME = ".cache"
# 立绘的读图 / 外接框 / YuNet 眼位归项目根的 .claude/scripts/standing_anchor.py 一份——锚点的度量与合格判据
# 也在那里（出锚点图的 char-stand-designer 与本 skill 共用）。这里按原名字再导出，下游脚本不用改。
sys.path.insert(0, os.path.normpath(os.path.join(SKILL_DIR, "..", "..", "scripts")))
from standing_anchor import PERSON_H, bbox_alpha, detect_eyes, imread_rgba  # noqa: E402,F401
try:
    import cypher_exec  # noqa: E402
except ImportError:      # 当前解释器缺 neo4j 包：查图回退到子进程，由 cypher_exec.py 换带包的解释器跑
    cypher_exec = None

# 本机环境的默认值；都能用命令行参数覆盖（见各脚本的 --help）
DEFAULTS = {
    "ffmpeg": "D:/ffmpeg/bin/ffmpeg.exe",
    "godot": "D:/godot/Godot_v4.7.1-stable_win64_console.exe",
    "comfy_root": "D:/comfyui/ComfyUI_windows_portable/ComfyUI",
    "comfy_server": "http://127.0.0.1:8188",
    "unet": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    "clip": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    "vae": "minimax_h3_video_vae_fp16.safetensors",
    # 画幅（2026-11-30 用户裁定 D9）。--size 是立绘原画画幅：量测与对齐都在这个坐标系里做；合成完按 sigma 缩到生成画幅，
    # 再在上方垫 top_pad 的余量 → canvas。768×1344 贴 MiniMax H3 的训练域（短边 768、长边 ≤ 1344、32 的倍数）。
    # 存量段是 1024×1664 的，各脚本的门槛按画布宽缩放（= 人物的缩放比），新旧可以并存。
    "stand_size": "1024x1536",    # 立绘原画画幅
    "sigma": 0.75,                # 原画画幅 → 生成画幅的缩放
    "canvas": "768x1344",         # 生成画幅 = 原画 × sigma + 头顶余量
    "top_pad": 192,               # 生成画布上方给抬头留的余量（折回原画坐标是 256）
    "fps": 24.0,                 # 成品帧的帧率（模型按 24 帧/秒出片，清单条目也写它）
    "key_lo": 0.2,               # 覆盖度低于它算全透明
    "key_hi": 0.8,               # 覆盖度高于它算全不透明
    "key_amin": 0.35,            # 反除背景色时的透明度下限
    "bg": "00FF00",              # 键色
    "soft": "48,160",            # 原画 alpha 软阈值
    "person_h": PERSON_H,        # 游戏里静态立绘的人物高（process_portrait.py）
    "head_ratio": 7.5,
    "tail_limit": 4.0,           # 末 3 帧平均帧间差超过它 → 加长重出一版
    # 空转帧（2026-12-07 加）：模型偶尔会每隔一两帧才换一个姿势（实测 122 段里 20 段），看着像 12 帧/秒的顿挫，
    # 而且是按种子随机出现的。逐帧的帧间差自检本来就在算，顺手判出来（metrics.stepping），批跑自动换种子重出。
    "step_window": 0.2,          # 运动段 = 首尾两个「帧间差 ≥ 整段最大变化 × 它」的帧之间；片头片尾停住的那段不算
    "step_neighbor": 0.35,       # 这一帧的变化 ≤ 左右邻居平均 × 它、且 < 最大变化 × step_max → 空转帧（没有完全相同的帧，要相对邻居看）
    "step_max": 0.25,
    "step_min_repeats": 3,       # 空转帧不少于这么多帧、且占运动段不少于 step_min_frac → 标红重出
    "step_min_frac": 0.30,
    "step_min_window": 4,        # 运动段不到这么多帧：不按空转帧判
    "step_min_motion": 6.0,      # 整段最大变化不到它 = 几乎不动，顿挫看不出来，不判
    "step_parity": 0.60,         # 兜底：帧间差按帧号奇偶分两组，大的一组占比 ≥ 它（前半顺、后半才隔帧的抓得到）
    "step_retry": 2,             # 标红后自动换种子重出的最多次数
    "raised_ratio": 0.95,        # 眼到脚底 / 同着装中位数 低于它 → 判为举手立绘
    "fade": 0.15,                # 进游戏时每段从当前画面淡入到第 0 帧的秒数
}

STATUS_TEXT = {-1: "作废", 0: "待生成", 10: "待审", 11: "批准"}


def utf8_stdio():
    """Windows 下管道/重定向的默认编码可能是 GBK；统一成 UTF-8，免得中文输出变乱码。
    同时改成按行刷新：输出重定向进日志文件时默认是攒满一块才写，盯不到进度。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass


def hold_awake():
    """告诉 Windows「系统需要保持运行」并重置空闲计时（不改任何电源设置，屏幕照常可以关）。
    本机接电源时 4 小时无操作会自动睡眠，几小时的批跑到点就会停，所以监控循环里反复登记它。"""
    if os.name != "nt":
        return False
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    try:
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
    except Exception:
        return False


# ── 路径 ────────────────────────────────────────────────────────
def project_root(cli=None):
    """Asset 根：--root 参数 > 环境变量 PROXYLOVE_ROOT > game-builder 根 settings.json 的 asset_root。"""
    root = cli or os.environ.get("PROXYLOVE_ROOT")
    if not root:
        root = str(_gb.asset_root())
    return os.path.abspath(root)


def work_dir(root):
    """立绘视频的工作区：<项目根>/.cache/char-stand-video/（不入 git，但不是临时目录，见 WORK_ROOT_NAME）。"""
    return os.path.join(root, WORK_ROOT_NAME, WORK_DIR_NAME)


def rel(root, path):
    """绝对路径 → 项目根相对路径（正斜杠），写进图里的路径字段用这个形态。"""
    return os.path.relpath(os.path.abspath(path), os.path.abspath(root)).replace("\\", "/")


def abs_path(root, path):
    return os.path.abspath(path if os.path.isabs(path) else os.path.join(root, path))


def costume_dir_of(image_path):
    """立绘原画路径 06_角色美术/<char>/<ds>/<costume>/立绘/<stand>.png → 着装目录（项目根相对）。"""
    parts = str(image_path).replace("\\", "/").split("/")
    try:
        i = parts.index("立绘")
    except ValueError:
        raise SystemExit("立绘路径里没有「立绘」一段，推不出着装目录: %s" % image_path)
    return "/".join(parts[:i])


# ── hexid / 雪花 id（gamebuilder.ids）────────────────────────────
def _use_project_scripts():
    """把 game-builder 的 .claude/scripts 放进 sys.path（motion_spec 等在那里）。用到时才做。"""
    d = os.path.join(CORE_ROOT, ".claude", "scripts")
    if d not in sys.path:
        sys.path.insert(0, d)


def to_hexid(base62_id):
    from gamebuilder.ids import to_hexid as _f
    return _f(base62_id.strip())


def from_hexid(hexid):
    from gamebuilder.ids import from_hexid as _f
    return _f(hexid.strip())


def new_ids(n, root):
    """生成 n 个新节点 id（hexid 形态，经 snowflake_base62.py，保持与全项目同一生成器）。"""
    out = run([sys.executable, "-I", os.path.join(CORE_ROOT, ".claude", "scripts", "snowflake_base62.py"),
               "-n", str(n), "-q"], cwd=root)
    ids = [x.strip() for x in out.split() if x.strip()]
    if len(ids) != n:
        raise RuntimeError("要 %d 个新 id，只拿到 %d 个" % (n, len(ids)))
    return ids


# ── Cypher（经 .claude/scripts/cypher_exec.py，与全项目同一个入口）────
def q(v):
    """Cypher 字符串字面量：单引号，转义反斜杠与单引号。None → null。"""
    if v is None:
        return "null"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def cypher(stmt, root):
    """单条只读查询，返回 JSON 行列表：进程内复用连接（cypher_exec.run_rows）；当前解释器缺 neo4j 包时回退到子进程
    （cypher_exec 自己找 game-builder 根的 settings.json，cwd 无关）。"""
    if cypher_exec is None:
        return cypher_subprocess(stmt, root)
    return cypher_exec.run_rows(stmt)


def cypher_subprocess(stmt, root):
    proc = subprocess.run([sys.executable, os.path.join(CORE_ROOT, ".claude", "scripts", "cypher_exec.py"),
                           "-c", stmt, "--json"], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          stdin=subprocess.DEVNULL)
    out = proc.stdout or ""
    start, end = out.find("["), out.rfind("]")
    if start == -1 or end == -1:
        raise RuntimeError("cypher_exec 没有返回 JSON（退出码 %s）\nstderr: %s\nstdout: %s"
                           % (proc.returncode, proc.stderr, out))
    return json.loads(out[start:end + 1])


def cypher_multi(statements, root):
    """多语句单事务（每条必须以 ; 结尾——cypher_exec 只按分号切分语句）；任一失败整体回滚。"""
    for s in statements:
        if not s.rstrip().endswith(";"):
            raise RuntimeError("多语句里的每一条都要以 ; 结尾: %r" % s[:80])
    proc = subprocess.run([sys.executable, os.path.join(CORE_ROOT, ".claude", "scripts", "cypher_exec.py"),
                           "--stdin", "--multi"], cwd=root, input="\n".join(statements), capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError("写图失败（退出码 %s）:\n%s" % (proc.returncode, proc.stderr))


# ── 进程 / 文件 ─────────────────────────────────────────────────
def run(cmd, cwd=None, timeout=None):
    """跑子进程并返回 stdout。子进程一律不读标准输入（ffmpeg 会吞调用方的输入）。"""
    r = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("命令失败（退出码 %d）: %s\n%s" % (r.returncode, " ".join(os.path.basename(c) for c in cmd[:4]),
                                                          (r.stderr or "")[-2500:]))
    return r.stdout


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_json_safe(path, default=None):
    """load_json 的防截断版：文件在但不是合法 JSON（写到一半被打断、被手改坏）按「没有」处理。
    判定流程的脚本（batch_run / graph / review / finish / install）一律用这个——一份坏文件只该让这一段报「产物不齐」，
    不该让整轮带着 traceback 崩掉。"""
    try:
        return load_json(path, default)
    except ValueError:
        return default


# ── 原片、端点、当前版 ──────────────────────────────────────────
# 正式目录（视频节点目录）里只有 prompt.md / video.mp4 与抠像之后的 frames/（和三张预览）——没有端点图，也没有任何记录文件。
# 「当前版是哪一版」不靠 JSON 记：原片目录下恒只有一个子目录，它就是当前版（下面 current_run）。
# 原片、端点图都是中间产物，不在正式目录里（2026-11-30 用户裁定 D8；同日深夜追加：端点图也一并挪进工作区）。
# 每个视频节点在工作区有一个节点目录 work/nodes/<视频 hexid>/，下面两样：
#   raw/        原片目录：这一版的原片帧、原视频、原片旁的端点五件、原片拼图、自检报告。必须活到批准、抠像、装进游戏并验收之后，
#               唯一的清理入口是 finish.py clean；
#   endpoints/  必留的三件套（透明底参照 ×2 + 对齐记录）。原片清理之后还留着——复查量还原度、安装取参照图、看对齐口径都靠它，
#               所以 clean 不清它；重出时在落盘那一步换成新版。
# 原片、端点图「在哪」只由下面几个函数决定，别的脚本不要自己拼路径。
ENDPOINT_KEEP = ("first_rgba.png", "last_rgba.png", "align.json")        # 必留的三件套：还原度的尺子 + 对齐口径
ENDPOINT_KEY = ("first.png", "last.png")                                 # 喂给模型的键色底（中间产物，跟着原片走）
ENDPOINT_FILES = ENDPOINT_KEY + ENDPOINT_KEEP                            # 原片旁凑齐的五件


def node_work_dir(od, node_key=None, root=None):
    """一个视频节点在工作区里的目录（原片的上一级）。node_key 为空 = 试做模式（--no-graph），没有工作区目录，原片跟着试做产物走。"""
    if not node_key:
        return od
    root = root or project_root()
    return os.path.join(work_dir(root), "work", "nodes", node_key)


def raw_base(od, node_key=None, root=None):
    """原片目录（它的每个子目录是一版原片，恒只有一个）。
    node_key = 视频节点的 hexid（试做模式没有视频节点时用立绘键）；node_key 为空 = 试做模式（--no-graph），原片跟着试做产物走。"""
    return os.path.join(node_work_dir(od, node_key, root), "raw")


def raw_dir(od, node_key=None, run=None, root=None):
    return os.path.join(raw_base(od, node_key, root), run) if run else raw_base(od, node_key, root)


def raw_endpoints_dir(od, node_key=None, run=None, root=None):
    """原片旁边那套端点图（五件：键色底 + 透明底参照 + 对齐记录）。原片在的时候用它——自足，抠像只读它。"""
    return os.path.join(raw_dir(od, node_key, run, root), "endpoints")


def endpoints_dir(od, node_key=None, run=None, root=None):
    """必留的三件套：first_rgba.png / last_rgba.png / align.json，在工作区节点目录的 endpoints/ 下
    （work/nodes/<视频 hexid>/endpoints/）。原片清理之后还留着——复查量还原度、安装取参照图、看对齐口径都靠它，
    finish.py clean 不清它。它是原片旁那套五件的副本：原片在的时候两边各有一份、内容相同。
    node_key 为空 = 试做模式（--no-graph），跟着试做产物走（od/endpoints）。run 只是为了和 raw_endpoints_dir 的参数对齐，用不到。"""
    return os.path.join(node_work_dir(od, node_key, root), "endpoints")


def current_run(od, node_key=None, root=None):
    """当前版的运行名 = 原片目录下唯一的那个子目录。
    0 个、不止 1 个、或那个子目录里没有帧，都返回 None——「唯一子目录 = 当前版」这条不变量被破坏时不猜，让调用方按「产物不齐」处理。"""
    base = raw_base(od, node_key, root)
    if not os.path.isdir(base):
        return None
    subs = [d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))]
    if len(subs) != 1 or not frame_files(os.path.join(base, subs[0])):
        return None
    return subs[0]


def endpoint_set_for(od, node_key=None, root=None):
    """按 align.json 的 video_mode 返回这一段必留的端点文件集。
    仅尾帧段（2026-12-03 用户裁定，见执行文档 §10.5）没有锚点首帧，endpoints/ 只有 last_rgba.png + align.json 两件；
    其余段是三件套（first_rgba.png / last_rgba.png / align.json）。align.json 缺或没写 video_mode 按三件套（更严的一档）处理。"""
    info = load_json_safe(os.path.join(endpoints_dir(od, node_key, None, root), "align.json"), {}) or {}
    if info.get("video_mode") == "end_only":
        return ("last_rgba.png", "align.json")
    return ENDPOINT_KEEP


def products_complete(od, node_key=None, run=None, with_check=False, root=None):
    """当前版的产物齐不齐：正式目录的 prompt.md / video.mp4，工作区节点目录下的必留端点（按 video_mode 取两件/三件套），
    加原片目录下恰好一个带帧的子目录、里面有对应的端点文件（仅尾帧段三件：last.png + last_rgba.png + align.json；
    其余五件）。不看 frames/——那是批准之后才有的。
    with_check=True 再要求原片自检报告 raw_check.json 在（写图 status=10 的闸门用：自检没做完的版本不交上去）。
    试做模式（node_key 为空）时端点和原片都在试做产物目录 od 下。"""
    if not all(os.path.exists(os.path.join(od, f)) for f in ("prompt.md", "video.mp4")):
        return False
    keep = endpoint_set_for(od, node_key, root)
    if not all(os.path.exists(os.path.join(endpoints_dir(od, node_key, None, root), f)) for f in keep):
        return False
    run = run or current_run(od, node_key, root)
    if not run:
        return False
    rd = raw_dir(od, node_key, run, root)
    if not frame_files(rd):
        return False
    req_raw = tuple(f for f in ENDPOINT_FILES if f in keep or f == "last.png")
    if not all(os.path.exists(os.path.join(rd, "endpoints", f)) for f in req_raw):
        return False
    return (not with_check) or os.path.exists(os.path.join(rd, "raw_check.json"))


def first_frame_transparent(path):
    """成品帧的内容自证：是带透明通道的 PNG，而且背景是透明的（原片是不透明的键色底 RGB）。只读第一帧的头与透明通道。"""
    from PIL import Image
    try:
        with Image.open(path) as im:
            if im.mode != "RGBA":
                return False
            a = np.asarray(im)[..., 3]
    except Exception:
        return False
    return bool((a < 128).any())


def save_json(path, obj, indent=1):
    """原子写：先写同目录下的临时文件，再 os.replace 顶替。中途被打断（看门狗中断、进程被杀）不会留下截断的 JSON——
    那种半截文件在重跑时会让 load_json 抛 JSONDecodeError，比没有文件更糟。"""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
        f.write("\n")
    os.replace(tmp, path)


def encode_mp4(ffmpeg, raw, name, fps):
    """用原片帧编码可播放的 mp4（raw/<运行名>/<运行名>.mp4）。帧图是无损母版；这个 mp4 是同一批帧的可播放副本
    （H.264，质量档 12，肉眼无损）——dashboard 审批看的就是它。"""
    out = os.path.join(raw, name + ".mp4")
    run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-framerate", "%.6g" % fps, "-start_number", "1",
         "-i", os.path.join(raw, "f_%05d_.png"), "-c:v", "libx264", "-preset", "medium", "-crf", "12",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", out])
    return out


def approx_key(rgb, bg, lo, hi, amin):
    """numpy 版「多余键色」近似抠像，与 key_frames.key_chain 的 ffmpeg 滤镜链是同一组公式，只是不存帧、不做去溢色。
    生成阶段用它在**键色底原片**上把指标先算一遍（末帧像不像立绘、人物有没有整体漂、结尾还在不在动），
    这样人在 dashboard 批准之前就能看到复查表。rgb 是 uint8 (H, W, 3)，bg 是 (R, G, B) 的键色。
    返回 (alpha uint8 (H, W), 反除背景色之后的 RGB uint8)。

    键色主导通道（2026-11-30 蓝幕支线）：量哪个分量比其余两个高出一截——绿键 00FF00 → G 通道，
    蓝键 0000FF → B 通道；两支公式与 key_chain 的 ffmpeg 表达式逐通道一致。

    两处要和 ffmpeg 对齐，否则边缘像素会对不上（拿 23 段成品帧逐像素比过）：
      - 截断取整（astype(uint8)），不是四舍五入；
      - 过渡带宽和键色写成 ffmpeg 表达式里那个格式的数（"%.6g" / "%.1f"）——0.8 - 0.2 在浮点里是 0.6000000000000001，
        直接拿来算，恰好落在档位边界的两千多个像素会差 1 级。"""
    f = np.asarray(rgb, np.float64)
    kr, kg, kb = (int(v) for v in bg)
    if kg >= kb:        # 绿键（默认）
        kdelta = float("%.1f" % float(kg - max(kr, kb)))
        cov = (kdelta - (f[..., 1] - np.maximum(f[..., 0], f[..., 2]))) / kdelta
    else:               # 蓝键
        kdelta = float("%.1f" % float(kb - max(kr, kg)))
        cov = (kdelta - (f[..., 2] - np.maximum(f[..., 0], f[..., 1]))) / kdelta
    w = float("%.6g" % (hi - lo))
    a8 = (255.0 * np.clip((cov - lo) / w, 0.0, 1.0)).astype(np.uint8)
    af = a8.astype(np.float64) / 255.0
    bgf = np.asarray((kr, kg, kb), np.float64)
    out = np.clip((f - (1.0 - af)[..., None] * bgf) / np.maximum(af, amin)[..., None], 0.0, 255.0).astype(np.uint8)
    return a8, out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def frame_files(d):
    """目录里的 f_00001_.png … 按帧号排序。帧文件名用程序拼，别手打。"""
    return sorted(glob.glob(os.path.join(d, "f_*.png")),
                  key=lambda p: int(re.search(r"f_(\d+)_", os.path.basename(p)).group(1)))


# ── 图像（中文路径安全）──────────────────────────────────────────
# imread_rgba / bbox_alpha / detect_eyes 在文件头从 .claude/scripts/standing_anchor.py import，这里不再定义。
def imwrite(path, arr):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    Image.fromarray(np.ascontiguousarray(arr)).save(path)


def to_pm(rgba_u8):
    f = rgba_u8.astype(np.float32) / 255.0
    return np.concatenate([f[..., :3] * f[..., 3:4], f[..., 3:4]], axis=-1)


def from_pm(pm):
    a = np.clip(pm[..., 3:4], 1e-4, 1.0)
    out = np.concatenate([np.clip(pm[..., :3] / a, 0, 1), np.clip(pm[..., 3:4], 0, 1)], axis=-1)
    return (out * 255.0 + 0.5).astype(np.uint8)


def phase_shift(a, b):
    """b 相对 a 平移了多少（亚像素）：频域互相关，峰值抛物线插值。a/b 为同尺寸二维亮度。返回 (dy, dx)。"""
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    fa, fb = np.fft.fft2((a - a.mean()) * win), np.fft.fft2((b - b.mean()) * win)
    cps = fa * np.conj(fb)
    cps /= np.abs(cps) + 1e-9
    r = np.real(np.fft.ifft2(cps))
    iy, ix = np.unravel_index(np.argmax(r), r.shape)
    h, w = r.shape
    out = []
    for i, n, axis in ((iy, h, 0), (ix, w, 1)):
        c = r[:, ix] if axis == 0 else r[iy, :]     # y 方向：沿峰所在的列看；x 方向：沿峰所在的行看
        m, p = c[(i - 1) % n], c[(i + 1) % n]
        denom = (m - 2 * c[i] + p)
        sub = 0.5 * (m - p) / denom if abs(denom) > 1e-12 else 0.0
        v = i + float(np.clip(sub, -0.5, 0.5))
        out.append(v - n if v > n / 2 else v)
    return float(out[0]), float(out[1])      # 纯 Python float（numpy 的 bool/float 进不了 json）


def luma_pm(pm):
    return pm[..., 0] * 0.299 + pm[..., 1] * 0.587 + pm[..., 2] * 0.114


def soft_alpha(a, lo, hi):
    """alpha 软阈值（smoothstep）：低于 lo 置 0、高于 hi 置 255。原画没有一个是全不透明的像素，轮廓外还有极淡光晕。"""
    x = np.clip((a.astype(np.float32) - lo) / float(hi - lo), 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x) * 255.0


def over(rgba_u8, alpha_u8, bg):
    """把透明底图合成到纯色底上：输出色 = 原色 × alpha + 底色 × (1 − alpha)。返回 uint8 RGB。"""
    a = alpha_u8.astype(np.float32)[..., None] / 255.0
    comp = rgba_u8[..., :3].astype(np.float32) * a + np.asarray(bg, np.float32)[None, None, :] * (1.0 - a)
    return np.clip(comp + 0.5, 0, 255).astype(np.uint8)


def parse_size(s):
    w, h = (int(v) for v in str(s).lower().split("x"))
    return w, h


def parse_hex(s):
    s = str(s).lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


def cjk_font(size):
    """给图上写中文用（PIL 的默认字体写不了中文，会变成方框）。"""
    from PIL import ImageFont
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def ffmpeg_path(override=None):
    p = override or os.environ.get("PROXYLOVE_FFMPEG") or DEFAULTS["ffmpeg"]
    if not os.path.exists(p):
        raise SystemExit("找不到 ffmpeg: %s（用 --ffmpeg 指定）" % p)
    return p

# 批跑：按清单逐段做「首尾帧对齐 → 生成 → 原片自检 → 产物落盘 → 写图（status=10）」，可中断续跑。
#
# 流程到 status=10 为止：抠像、进游戏是批准之后的事，归 standing-video-finish
# （2026-11-29 用户裁定：人在 dashboard 看绿底视频审批，批准 10→11 / 驳回 10→-1）。
#
# 用法（从项目根跑；长批次放后台，输出写文件，别接管道）：
#   python -I batch_run.py check                                    执行前自检（服务、模型、ffmpeg、队列、磁盘）
#   python -I batch_run.py run --plan <plan.json> [--only <立绘键,…>]   # 帧数按各立绘节点的 frames（档位派生）
#                                   [--end-only <立绘键,…>]   这些键按仅尾帧模式做（不给锚点首帧，2026-12-03 用户裁定）
#                                   [--no-long] [--no-graph] [--anchor <临时锚点>] [--force] [--retry N] [--seed N]
#                                   [--sigma 0.75] [--top-pad 192] [--step-retry N | --no-step-retry]
#                                   [--only <立绘键> --seed N]    只做一段并指定种子（想复现某一段时用）
# 每一段：
#   1. 对齐合成两端点（align_endpoints.py）：量测与对齐在立绘原画画幅（1024×1536）里做，合成后按 σ 缩到 768×1152、
#      上方垫 192 的余量 → 768×1344 的生成画布（2026-11-30 用户裁定 D9：贴 MiniMax H3 的训练域）；拷进 ComfyUI input 并校验；
#   2. 按 FL2VA 模板拼这一段、这个帧数的提示词；
#   3. h3_run.py 提交并监控（看门狗），成功后自动做原片自检（key_frames.py --raw-only：编码绿底 mp4、
#      在原片上把指标量一遍、出原片拼图。**不抠像**）；
#   4. 产物落盘（adopt）：正式目录里只放 prompt.md、video.mp4；原片（帧 + 原视频 + endpoints/ 五件 + sheet_raw.png +
#      raw_check.json）放进工作区（.cache/char-stand-video/）的 work/nodes/<视频 hexid>/raw/<运行名>/，必留的端点三件套
#      （透明底参照 ×2 + align.json）放进同一节点目录的 endpoints/（原片清理之后还留着）。
#      **不写任何记录文件**（2026-11-30 用户裁定：run.json / report.json 都不要——指标是派生数据，复查时由 review.py 现算）；
#   5. 写图：prompt_path + video_path + status=10，frames_path 置空（--no-graph 时不写，产物放工作区的 work/test/）；
#   6. 末 3 帧平均帧间差仍大于 tail_limit → 再出一版更长的（--long），采用长的那版，短的那版删掉。
#   7. 动作不是逐帧在变（原片自检 metrics.stepping 标红：运动段里空转帧多，或帧间差隔一帧大、隔一帧小——模型偶尔每隔一两帧
#      才换姿势，看着像 12 帧/秒）→ 换种子重出，最多 --step-retry 次（默认 2），每次顶替上一版；仍没好的保留这一版、
#      复查表里标红，交给人定（2026-12-07 加）。标红是按种子随机出现的，换种子就好；**不抽帧**——去掉空转帧不会让姿势变多。
#
# 种子（2026-11-30 用户裁定 D1）：每次提交默认随机——重出就该和上一版不同，跑出同样的结果反而是 bug。
#   不再有「种子 = 基数 + 序号」的公式；--retry N 只是给运行名加 _rN 后缀；想复现某一段时用 --only <键> --seed N。
# 续跑与重出——只认 status，不认「文件在不在」（文件在不代表这一版还有效）：
#   - 批跑开始时重新读图取每个视频节点的 status，不信可能已经过期的 plan.json（几小时的批次里人可能已经在 dashboard 批过 / 驳过）；
#   - 盘上已有同一运行名的完整产物时：节点是 10 且图里路径与盘上一致 → 跳过（续跑）；
#     节点是 0 / 没有 status（落盘成功、写图失败的那一次）→ 不重新生成，只补写图；
#     节点是 -1（被驳回 / 被级联作废）→ 照常重新生成并覆盖，上一版直接删（D2–D5：不留底、不记作废来源）；
#   - adopt 之前再查一次 status：是 11 就不覆盖节点目录（防长版重出时人刚好批了短版）。
# 角色等级门：立绘动画只给 P0 / P1 的角色出（未评级按 P2）——开跑时按图里此刻的 priority 再筛一遍，试做模式同样受管。
# 锚点（首帧，平静立绘 static=1）的图归 char-stand-designer 出，本 skill 不出任何图：着装档案里 anchor_ok 不是真的段在这里直接拦下（先跑 anchor.py check --plan），
# 且开跑前按锚点节点重查一次 status——档案是快照，中间锚点被驳回就过期了。
# 已有同一运行名完整产物的自动跳过；服务端队列不空或存在 logs/STOP_BATCH 就停。循环里的子进程一律不读标准输入。
import argparse
import datetime
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402
import gen_prompts  # noqa: E402
import graph  # noqa: E402
import metrics  # noqa: E402   # 空转帧的摘要（stepping_text）：重出那一步打日志用

common._use_project_scripts()          # 项目根 .claude/scripts（motion_spec 在那里）
import motion_spec  # noqa: E402       伴生动作规格（解析/档位帧数/校验的唯一口径）

UPGRADE_TIERS = {"S": 73, "M": 73}     # 「结尾还在动」时的自动升档：S/M→73（2026-12-01 起 S=M=39 帧），L 档不升（73/90 已是上限）

PY = [sys.executable, "-I"]
# 端点图：喂给模型的首尾帧（键色底）、透明底参照、对齐记录。落盘之后都在工作区的节点目录里（.cache/char-stand-video/work/nodes/<视频 hexid>/），
# 不进正式目录：五件（含键色底）跟着原片走，在 raw/<运行名>/endpoints/ 下，原片清理时一起删；
# 其中三件（透明底参照 + 对齐记录）另存一份在节点目录的 endpoints/ 下，原片清掉之后还留着（必留的三件套）。
# 清单与路径在 common.py（两个 skill 共用）。
ENDPOINT_FILES = common.ENDPOINT_FILES


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def call_logged(cmd, log_path, cwd):
    """跑子进程，输出追加进日志文件；返回退出码。子进程不读标准输入。"""
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
        lf.write("\n===== %s =====\n$ %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), " ".join(cmd)))
        lf.flush()
        r = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT)
    return r.returncode


def comfy_stats(server):
    import requests
    s = requests.Session()
    s.trust_env = False
    st = s.get(server + "/system_stats", timeout=15).json()
    q = s.get(server + "/queue", timeout=15).json()
    argv = (st.get("system") or {}).get("argv") or []
    out_dir = None
    for i, a in enumerate(argv):
        if a == "--output-directory" and i + 1 < len(argv):
            out_dir = argv[i + 1]
        elif a.startswith("--output-directory="):
            out_dir = a.split("=", 1)[1]
    dev = (st.get("devices") or [{}])[0]
    return {"vram_total": dev.get("vram_total", 0) / 2 ** 30, "vram_free": dev.get("vram_free", 0) / 2 ** 30,
            "queue": len(q.get("queue_running", [])) + len(q.get("queue_pending", [])), "output_dir": out_dir,
            "version": (st.get("system") or {}).get("comfyui_version", "?")}


def find_model(models_dir, name):
    for base, _, files in os.walk(models_dir):
        if name in files:
            return os.path.join(base, name)
    return None


def model_dirs(comfy_root):
    """模型可能放的地方：ComfyUI/models/ 下的各子目录，以及 extra_model_paths.yaml 里登记的外部目录（本机权重放在 D:/model/MiniMax-H3）。
    返回 {"unet": [目录…], "clip": [...], "vae": [...]}。"""
    kinds = {"unet": ("diffusion_models", "unet"), "clip": ("text_encoders", "clip"), "vae": ("vae",)}
    dirs = {k: [os.path.join(comfy_root, "models", s) for s in subs] for k, subs in kinds.items()}
    yml = os.path.join(comfy_root, "extra_model_paths.yaml")
    if os.path.exists(yml):
        import re
        with open(yml, encoding="utf-8") as f:
            text = f.read()
        bases = re.findall(r"^\s*base_path:\s*(\S+)", text, re.M)
        pairs = re.findall(r"^\s*(diffusion_models|text_encoders|vae):\s*(\S+)", text, re.M)
        alias = {"diffusion_models": "unet", "text_encoders": "clip", "vae": "vae"}
        for b in bases:
            for kind_dir, sub in pairs:
                dirs[alias[kind_dir]].append(os.path.join(b, sub.rstrip("/")))
    return dirs


def server_models(server):
    """服务端自己报的可用模型清单（按节点定义里的候选值）。服务没起时返回 None。"""
    import requests
    s = requests.Session()
    s.trust_env = False
    info = s.get(server + "/object_info", timeout=180).json()
    def opts(node, field):
        v = info[node]["input"]["required"][field][0]
        return set(v if isinstance(v, list) else (v or {}).get("options") or [])
    return {"unet": opts("UNETLoader", "unet_name"), "clip": opts("CLIPLoader", "clip_name"),
            "vae": opts("VAELoader", "vae_name")}


def cmd_check(args, root):
    work = args.work or os.path.join(common.work_dir(root), "work")
    want_out = os.path.join(work, "comfy_out")
    ok = True

    def item(good, label, detail=""):
        nonlocal ok
        ok = ok and good
        print("%s %-22s %s" % ("OK  " if good else "FAIL", label, detail))

    srv_models = None
    try:
        st = comfy_stats(args.server)
        item(True, "ComfyUI 服务", "v%s，显存 %.1f/%.1f GB 空闲" % (st["version"], st["vram_free"], st["vram_total"]))
        same = st["output_dir"] and os.path.normcase(os.path.abspath(st["output_dir"])) == os.path.normcase(os.path.abspath(want_out))
        item(bool(same), "服务端输出目录", "%s%s" % (st["output_dir"], "" if same else "  ← 应为 %s（服务要用 --output-directory \"%s\" 启动）" % (want_out, want_out)))
        item(st["queue"] == 0, "服务端队列", "运行中+排队 %d" % st["queue"])
        try:
            srv_models = server_models(args.server)
        except Exception as e:
            print("     （服务端的模型清单没取到：%r，改查磁盘）" % (e,))
    except Exception as e:
        item(False, "ComfyUI 服务", "连不上 %s：%r（起服务的命令见 references/环境与接口.md）" % (args.server, e))
    dirs = model_dirs(args.comfy_root)
    for key, label in (("unet", "扩散模型"), ("clip", "文本编码器"), ("vae", "视频 VAE")):
        name = common.DEFAULTS[key]
        if srv_models is not None:
            item(name in srv_models[key], label, "%s%s" % (name, "" if name in srv_models[key] else "  ← 不在服务端的候选清单里"))
            continue
        hit = [d for d in dirs[key] if os.path.exists(os.path.join(d, name))]
        item(bool(hit), label, hit[0] if hit else "在 %s 下都找不到 %s" % ("；".join(dirs[key]), name))
    p = common.DEFAULTS["ffmpeg"]
    item(os.path.exists(p), "ffmpeg", p)
    w0, h0 = common.parse_size(common.DEFAULTS["stand_size"])
    w, h = int(round(w0 * common.DEFAULTS["sigma"])), int(round(h0 * common.DEFAULTS["sigma"])) + common.DEFAULTS["top_pad"]
    item(w % 32 == 0 and h % 32 == 0 and min(w, h) == 768 and w * h <= 1032192, "画布在 H3 训练域内",
         "%dx%d（立绘原画 %dx%d × σ=%g + 余量 %d；要 32 的倍数、短边 768、面积 ≤ 1,032,192）" % (
             w, h, w0, h0, common.DEFAULTS["sigma"], common.DEFAULTS["top_pad"]))
    yunet = "99_game/tools/face_detection_yunet.onnx"
    item(os.path.exists(common.abs_path(root, yunet)), "YuNet 眼位模型", yunet)
    stop = os.path.join(work, "logs", "STOP_BATCH")
    item(not os.path.exists(stop), "STOP_BATCH", "不存在" if not os.path.exists(stop) else "存在 ← 上次中断留下的，处理完原因后删掉它")
    free = shutil.disk_usage(root).free / 2 ** 30
    item(free >= 20, "磁盘余量", "%.1f GB（项目根所在盘）" % free)
    print("自检%s" % ("通过" if ok else "没过：先处理上面标 FAIL 的项"))
    return 0 if ok else 1


def store_endpoints(src, raw_dir):
    """把这一段的端点图存进原片目录 raw/<运行名>/endpoints/。"""
    dst = os.path.join(raw_dir, "endpoints")
    os.makedirs(dst, exist_ok=True)
    for f in ENDPOINT_FILES:
        if os.path.exists(os.path.join(src, f)):
            shutil.copyfile(os.path.join(src, f), os.path.join(dst, f))
    return dst


def store_keep_endpoints(src, od, node_key=None, root=None):
    """把必留的端点文件（透明底参照 first_rgba / last_rgba + 对齐记录 align.json）存进工作区节点目录的 endpoints/
    （common.endpoints_dir）。原片清理之后，复查量还原度、安装取参照图、看对齐口径都还靠它。
    仅尾帧段没有 first_rgba.png（common.endpoint_set_for 按 align.json 判），存实际存在的那些。
    先清后写，不往上一次的目录里叠加。"""
    dst = common.endpoints_dir(od, node_key, None, root)
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst)
    for f in common.ENDPOINT_KEEP:
        p = os.path.join(src, f)
        if os.path.exists(p):
            shutil.copyfile(p, os.path.join(dst, f))
    return dst


def live_video(video, root):
    """图里这个视频节点此刻的状态与三个路径字段。批跑每一步要动节点目录或写图之前都以它为准——plan.json 可能已经过期。"""
    rows = common.cypher("MATCH (v:StandingVideo {id:%s}) RETURN v.status AS status, v.prompt_path AS prompt_path, "
                         "v.video_path AS video_path, v.frames_path AS frames_path LIMIT 1" % common.q(video), root)
    return rows[0] if rows else None


def resume_decision(cur, out_dir):
    """盘上已经有这一版的完整产物时，这一段该怎么走——只看图里此刻的 status（cur 是 live_video 的结果）。
    返回 "skip"（什么都不做）/ "resave"（不重新生成，只补写图）/ "regen"（重新生成并覆盖）。
    纯函数，不碰盘也不碰图，方便拿各种 status 核对。"""
    if not cur:
        return "regen"                 # 图里查不到这个视频节点：往下走会在写图那步报错
    st = cur["status"]
    if st == 11:
        return "skip"                  # 已批准：批准过的视频不覆盖
    if st == -1:
        return "regen"                 # 被驳回 / 被级联作废：必须重新生成并覆盖
    consistent = cur["prompt_path"] == out_dir + "/prompt.md" and cur["video_path"] == out_dir + "/video.mp4"
    if st == 10 and consistent:
        return "skip"                  # 待审：这一版已经交上去了（续跑）
    return "resave"                    # 0 / 没有 status / 路径对不上：落盘成功但写图没成，补写图


def adopt(root, work, c, run, frames, out_dir, post, endpoints, rec, node_key=None):
    """把一次成功生成的产物落盘。返回原片自检报告（工作区 out/<运行名>/report.json 的内容，多的话只多一条提示）。
    落完之后：
      正式目录（out_dir）里只有 prompt.md、video.mp4——没有端点图，没有成品帧（抠像是批准之后的事），也没有任何记录文件；
      工作区的节点目录（common.node_work_dir）下有两样：
        endpoints/   必留的三件套（透明底参照 ×2 + align.json），原片清理之后还留着；
        raw/         原片目录，下面只有 <运行名>/ 这一个子目录：原片帧 + 原视频 + endpoints/（五件，含键色底）+ sheet_raw.png + raw_check.json。
      原片是中间产物，装进游戏并验收之后由 finish.py clean 清（只清 raw/）。
    统一删旧（2026-11-30 用户裁定 D2–D5）：不管是人工驳回、上游级联作废，还是已批准后手动 redo，重出时上一版一律直接删——
    驳回的旧产物没有归档价值，重出也不该复现旧版；不记作废来源。删除时机就是这里（重新生成落盘时），不是 status 置 -1 的时候。
    node_key：这个视频节点的工作区键（视频 hexid；--no-graph 试做时为空，原片和端点图都跟着试做产物走）。"""
    od = os.path.abspath(out_dir) if os.path.isabs(out_dir) else common.abs_path(root, out_dir)
    os.makedirs(od, exist_ok=True)
    base = common.raw_base(od, node_key, root)
    raw_src, raw_dst = os.path.join(work, "comfy_out", run), common.raw_dir(od, node_key, run, root)

    # 新原片必须恰好是这一次生成出来的。ComfyUI 的 SaveImage 不覆盖同名文件（编号接着已有的往后排）：
    # comfy_out/<运行名>/ 里如果有上次没搬走的残留，同名重跑会把两段拼在一个目录里，帧数对账还看不出来。
    # run_one 提交前会先清这个目录，这里是第二道闸。
    n_new = len(common.frame_files(raw_src))
    if not n_new:
        raise SystemExit("comfy_out/%s 里没有原片帧，没法落盘（见 work/logs/%s.log）" % (run, run))
    if rec.get("frames") and n_new != len(rec["frames"]):
        raise SystemExit("comfy_out/%s 里有 %d 帧，但这一次生成只出了 %d 帧——目录里混进了上次留下的文件。"
                         "删掉这个目录再重跑这一段" % (run, n_new, len(rec["frames"])))

    # D1：每次提交默认随机 seed。重出之后第 0 帧与上一版逐像素相同，只可能是种子没换（bug），或者是显式 --seed 的复现——记一条，要能看见
    same_note = None
    old_run = common.current_run(od, node_key, root)
    if old_run:
        old_first, new_first = os.path.join(base, old_run, "f_00001_.png"), os.path.join(raw_src, "f_00001_.png")
        if os.path.exists(old_first) and common.sha256(old_first) == common.sha256(new_first):
            same_note = "与上一版（%s）的第 0 帧逐像素相同：种子没有换？每次提交默认随机 seed，重出不该复现旧版" % old_run

    # 统一删旧：上一版的成品帧、原片（含历史上留下的 _old<k> / _rN / frames_prev）、必留的端点三件套、三张抠像预览、
    # 旧版留下的记录文件（run.json / report.json，2026-11-30 之前的产物里还有），全部直接删。
    # 三件套必须在 新原片搬进来 之前删：落盘中途出错时，宁可它是「没有」（写图闸门 products_complete 会拦下），
    # 也不能留着上一版的——安装取参照图读的是它，旧的会让新视频按旧图摆位
    shutil.rmtree(os.path.join(od, "frames"), ignore_errors=True)
    shutil.rmtree(base, ignore_errors=True)
    shutil.rmtree(common.endpoints_dir(od, node_key, None, root), ignore_errors=True)
    shutil.rmtree(os.path.join(od, "raw"), ignore_errors=True)       # 原片放在节点目录时的旧位置
    shutil.rmtree(os.path.join(od, "endpoints"), ignore_errors=True)  # 端点图放在节点目录时的旧位置
    for f in ("preview.gif", "sheet.png", "compare.png", "run.json", "report.json"):
        if os.path.exists(os.path.join(od, f)):
            os.remove(os.path.join(od, f))

    os.makedirs(base, exist_ok=True)
    shutil.move(raw_src, raw_dst)
    shutil.copyfile(os.path.join(raw_dst, run + ".mp4"), os.path.join(od, "video.mp4"))
    store_endpoints(endpoints, raw_dst)                               # 五件跟着原片走（工作区）
    store_keep_endpoints(endpoints, od, node_key, root)               # 必留的三件套存进节点目录（工作区）
    for src, dst in ((os.path.join(endpoints, "prompt.txt"), os.path.join(od, "prompt.md")),
                     (os.path.join(post, "sheet_raw.png"), os.path.join(raw_dst, "sheet_raw.png")),
                     (os.path.join(post, "report.json"), os.path.join(raw_dst, "raw_check.json"))):
        shutil.copyfile(src, dst)
    report = common.load_json_safe(os.path.join(raw_dst, "raw_check.json"), {}) or {}
    if same_note:
        report["flags"] = list(report.get("flags") or []) + [same_note]
        common.save_json(os.path.join(raw_dst, "raw_check.json"), report)
    return report


def run_one(c, frames, retry, ctx, force=False):
    """做一段。返回 {"status": …, …}；status ∈ skip / done / fail / stop。
    force=True：盘上已有同一运行名的完整产物也重新生成并顶替（空转帧自动重出用；等同 --force，只对这一次生效）。"""
    root, work, args = ctx["root"], ctx["work"], ctx["args"]
    key = c["key"]
    run = "%s_L%d%s" % (c["stand"], frames, "_r%d" % retry if retry else "")
    out_dir = c["out_dir"] if not args.no_graph else os.path.join(work, "test", key)
    od = common.abs_path(root, out_dir)
    node_key = None if args.no_graph else (c["video_hexid"] or key)      # 试做模式没有视频节点：原片跟着试做产物走
    tag = "%s %s（%s）" % (c["who"], c["variant"], key)
    if os.path.exists(os.path.join(work, "logs", "STOP_BATCH")):
        log("停：存在 logs/STOP_BATCH")
        return {"status": "stop"}
    common.hold_awake()
    cur_run = common.current_run(od, node_key, root)
    if cur_run == run and not (args.force or force) and common.products_complete(od, node_key, run, root=root):
        # 盘上已有这一版的完整产物（原片目录下唯一的子目录就是它，见 common.current_run）。
        # 要不要重做只看图里的 status（见文件头「续跑与重出」）
        if args.no_graph:
            log("跳过 %s：%s 已有完整产物" % (tag, run))
            return {"status": "skip", "run": run}
        cur = live_video(c["video"], root)
        decision = resume_decision(cur, out_dir)
        st = cur["status"] if cur else None
        if decision == "skip":
            log("跳过 %s：%s 已有完整产物，节点是%s" % (tag, run, "已批准" if st == 11 else "待审（10）"))
            return {"status": "skip", "run": run}
        if decision == "resave":
            # 节点是 0 / 没有 status、或图里的路径跟盘上对不上：上一次落盘成功但写图没成（或没写完）——不重新生成，只补写图
            consistent = bool(cur) and cur["prompt_path"] == out_dir + "/prompt.md" and cur["video_path"] == out_dir + "/video.mp4"
            log("%s 盘上已有 %s 的完整产物，图里是 status=%s、路径%s → 不重新生成，只补写图" % (
                tag, run, st, "一致" if consistent else "不一致"))
            ep_log = os.path.join(work, "logs", run + ".log")
            rc = call_logged(PY + [os.path.join(HERE, "graph.py"), "save", "--stand", c["stand"], "--video", c["video"],
                                   "--out-dir", out_dir], ep_log, root)
            if rc != 0:
                log("失败 %s：补写图没成功（见 %s）" % (tag, ep_log))
                return {"status": "fail", "why": "补写图失败", "log": ep_log}
            rep = common.load_json_safe(os.path.join(common.raw_dir(od, node_key, run, root), "raw_check.json"), {}) or {}
            return {"status": "done", "run": run, "frames": frames, "reused": True,
                    "flags": list(rep.get("flags") or []), "tail": rep.get("tail_mean") or 0.0,
                    "stepping": rep.get("stepping") or {},      # 2026-12-07 之前生成的旧报告里没有这一项：当没标红
                    "seconds": 0, "out_dir": out_dir}
        log("%s %s 的产物还在，但节点是 -1（被驳回 / 作废）→ 重新生成并覆盖，上一版直接删" % (tag, run))
    for i in range(args.queue_wait):
        if comfy_stats(args.server)["queue"] == 0:
            break
        log("  服务端队列不空，等 30 秒")
        time.sleep(30)
    else:
        log("停：服务端队列一直不空")
        return {"status": "stop"}

    prof = common.load_json_safe(os.path.join(ctx["outfits"], c["illus_hexid"] + ".json"))
    try:
        spec = motion_spec.load(common.abs_path(root, c["motion_path"])) if c.get("motion_path") else None
    except motion_spec.MotionSpecError as e:
        spec = None
        log("失败 %s：motion.md 解析失败 %s" % (tag, e))
    if not prof or spec is None:
        log("失败 %s：缺着装档案或动作规格 motion.md（立绘组装的两份产出之一）" % tag)
        return {"status": "fail", "why": "缺着装档案 / 动作规格"}
    end_only = c["stand"].lower() in ctx["end_only"]
    if end_only:
        log("%s 仅尾帧模式：不给锚点首帧，模型自由开场（2026-12-03 用户裁定）" % tag)
    if not end_only and not args.anchor and not prof.get("anchor_ok"):
        # 着装档案里记着这套着装的锚点缺或不是「已批准且合格」（anchor.py check 写的快照）。锚点图归
        # char-stand-designer 出、本 skill 不出图；在这里拦下，不把十几分钟的生成花在没有合格首帧的段上
        if prof.get("anchor_state") == "待审":
            log("失败 %s：这套着装的锚点还在待审——先去 dashboard 批准（10→11）再跑" % tag)
        else:
            log("失败 %s：这套着装的锚点缺或不是已批准——出图：char-stand-designer %s；出好后重跑 anchor.py check --plan"
                % (tag, c.get("anchor_id") or ("<锚点立绘 id，查 standing_anchor.py check --illus %s>" % c["illus"])))
        return {"status": "fail", "why": "锚点缺或不是已批准"}
    if not end_only and not args.anchor:
        # 档案是第 2 步的快照，中间锚点可能被驳回 / 作废——开跑前按节点重查一次（一条只读查询）
        a_rows = common.cypher("MATCH (il:IllusDesign {id:%s})-[:expands_to]->(a:StandingIllustration) "
                               "WHERE coalesce(a.static, 0) = 1 RETURN a.status AS s LIMIT 5"
                               % common.q(c["illus"]), root)
        a_st = a_rows[0]["s"] if a_rows else None
        if a_st != 11:
            log("失败 %s：锚点节点不是已批准（status=%s；10=待审，先去 dashboard 批；0/-1=要重出）" % (tag, a_st))
            return {"status": "fail", "why": "锚点不是已批准"}
    anchor = None
    if not end_only:
        anchor = args.anchor or c["anchor"]
        if not anchor or not os.path.exists(common.abs_path(root, anchor)):
            log("失败 %s：缺锚点 %s（图归 char-stand-designer 出，本 skill 不出锚点）" % (tag, anchor))
            return {"status": "fail", "why": "缺锚点"}
    if not c["static_exists"]:
        log("失败 %s：游戏里没有这张立绘的静态图 %s" % (tag, c["static"]))
        return {"status": "fail", "why": "缺游戏静态立绘"}
    endpoints = os.path.join(work, "endpoints", c["video_hexid"] or key, run)
    key_color = (prof.get("key") or {}).get("color", common.DEFAULTS["bg"])
    w0, h0 = common.parse_size(args.size)                               # 立绘原画画幅（量测与对齐在它里面做）
    w, h = int(round(w0 * args.sigma)), int(round(h0 * args.sigma))     # 生成画幅（默认 0.75 → 768×1152）
    pad, height = args.top_pad, h + args.top_pad                        # 上方垫余量 → 生成画布（默认 768×1344）
    seed = args.seed                      # D1：不给就是每次随机（h3_run.py 自己取）；给了就是显式复现某一段

    # 1. 对齐合成
    ep_log = os.path.join(work, "logs", run + ".log")
    # 对齐的工作目录按运行名累积、align 自己不清空：换模式重出时（如首尾帧→仅尾帧）上一版留下的
    # first.png / first_rgba.png 会被落盘当成这一版的端点一并拷走——先清掉，目录里只留这一次写的东西
    shutil.rmtree(endpoints, ignore_errors=True)
    cmd = PY + [os.path.join(HERE, "align_endpoints.py"), "--stand", c["image"], "--static", c["static"],
                "--out", endpoints, "--run", run, "--outfit", os.path.join(ctx["outfits"], c["illus_hexid"] + ".json"),
                "--mode", args.mode, "--size", args.size, "--sigma", str(args.sigma), "--top-pad", str(pad), "--bg", key_color]
    if end_only:
        cmd.append("--end-only")
    else:
        cmd += ["--anchor", anchor]
    if args.no_comfy_copy:
        cmd.append("--no-comfy-copy")
    log("%s 对齐合成 → %s%s" % (tag, run, "（仅尾帧）" if end_only else ""))
    if call_logged(cmd, ep_log, root) != 0:
        log("失败 %s：对齐合成出错，见 %s" % (tag, ep_log))
        return {"status": "fail", "why": "对齐合成出错", "log": ep_log}
    # 2. 提示词（这一段、这个帧数；动作规格来自立绘组装的 motion.md）
    os.makedirs(endpoints, exist_ok=True)
    text = gen_prompts.build(c, prof, spec, frames, key_color, end_only=end_only)
    with open(os.path.join(endpoints, "prompt.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    # 3. 生成 + 原片自检
    post = os.path.join(work, "out", run)
    # ComfyUI 的 SaveImage 不覆盖同名文件（编号接着目录里已有的往后排）。上一次失败 / 被中断 / 生成期间节点被批准而没搬走的
    # comfy_out/<运行名>/ 如果还在，同名重跑就会把两段拼在一个目录里——提交之前先清掉
    shutil.rmtree(os.path.join(work, "comfy_out", run), ignore_errors=True)
    cmd = PY + [os.path.join(HERE, "h3_run.py"), "--name", run, "--length", str(frames), "--prompt",
                os.path.join(endpoints, "prompt.txt"),
                "--last-frame", "char-stand-video/%s/last.png" % run, "--width", str(w),
                "--height", str(height), "--outdir", os.path.join(work, "comfy_out"), "--logdir", os.path.join(work, "logs"),
                "--postdir", os.path.join(work, "out"), "--timeout", "10800",
                "--last-file", os.path.join(endpoints, "last.png"),
                "--ref-last", os.path.join(endpoints, "last_rgba.png")]
    if not end_only:
        cmd += ["--first-frame", "char-stand-video/%s/first.png" % run,
                "--first-file", os.path.join(endpoints, "first.png"),
                "--ref-first", os.path.join(endpoints, "first_rgba.png")]
    if seed is not None:
        cmd += ["--seed", str(seed)]
    log("%s 提交生成 %s（%d 帧%s，%s）…日志 %s" % (
        tag, run, frames, "，仅尾帧" if end_only else "",
        "seed %d（显式指定）" % seed if seed is not None else "随机 seed", ep_log))
    t0 = time.time()
    if call_logged(cmd, ep_log, root) != 0 or not os.path.exists(os.path.join(post, "report.json")):
        log("失败 %s：生成或原片自检没成功，见 %s" % (tag, ep_log))
        return {"status": "fail", "why": "生成或原片自检失败", "log": ep_log}
    rec = common.load_json_safe(os.path.join(work, "logs", run + ".json"), {}) or {}
    if os.path.exists(os.path.join(work, "logs", "STOP_BATCH")):
        log("停：看门狗留下了 STOP_BATCH")
        return {"status": "stop"}
    # 4. 落盘（动节点目录之前再看一眼图：生成期间被批准的不覆盖）
    if not args.no_graph:
        cur = live_video(c["video"], root)
        if cur and cur["status"] == 11:
            log("跳过 %s：生成期间这个视频节点已被批准（11），不覆盖节点目录；这次的原片留在 %s" % (
                tag, os.path.join(work, "comfy_out", run)))
            return {"status": "skip", "run": run, "why": "生成期间已被批准"}
    report = adopt(root, work, c, run, frames, out_dir, post, endpoints, rec, node_key=node_key)
    # 5. 写图
    if not args.no_graph:
        rc = call_logged(PY + [os.path.join(HERE, "graph.py"), "save", "--stand", c["stand"], "--video", c["video"],
                               "--out-dir", out_dir], ep_log, root)
        if rc != 0:
            # 产物已经在盘上。节点是 0 / 没有 status 时重跑同一条命令只会补写图；节点是 -1 时重跑会重新生成——那就手工补写图
            st_now = (live_video(c["video"], root) or {}).get("status")
            how = ("节点还是 0 / 没有 status：重跑同一条命令会补写图，不会重新生成" if st_now in (0, None)
                   else "节点是 %s：重跑会重新生成，只想补写图就手工跑下面这一条" % st_now)
            log("失败 %s：产物已落盘，但写图没成功（见 %s）。%s：\n    python -I %s save --stand %s --video %s --out-dir %s"
                % (tag, ep_log, how, os.path.join(HERE, "graph.py"), c["stand"], c["video"], out_dir))
            return {"status": "fail", "why": "写图失败", "log": ep_log}
    fid, flags = report.get("fidelity") or {}, list(report.get("flags") or [])
    stp = report.get("stepping") or {}
    log("完成 %s %s：%d 帧，%dx%d，服务端 %s 秒；末帧与立绘的差距（估计）%s；首帧残余错位 %s；%s；%s" % (
        tag, run, frames, w, height, rec.get("exec_seconds"), (fid.get("last") or {}).get("rgb_mean"),
        ("不适用（仅尾帧）" if end_only else "%s px" % (report.get("shift") or {}).get("residual_px")),
        "试做（--no-graph），没有写图" if args.no_graph else "节点 status=10，等 dashboard 审批",
        ("动作不是逐帧在变（%s）" % metrics.stepping_text(stp)) if stp.get("flagged") else metrics.stepping_text(stp)))
    for f in flags:
        log("  注意 %s：%s" % (tag, f))
    tail = report.get("tail_mean") or 0.0
    if tail > common.DEFAULTS["tail_limit"]:
        flags.append("末 3 帧平均帧间差 %.2f > %.1f：结尾还在动" % (tail, common.DEFAULTS["tail_limit"]))
    return {"status": "done", "run": run, "frames": frames, "flags": flags, "tail": tail, "stepping": stp,
            "seconds": round(time.time() - t0), "exec_seconds": rec.get("exec_seconds"), "out_dir": out_dir}


def going_long(c, r, frames, args):
    """这一版的短版「结尾还在动」、按升档规则稍后要再出一版长的：长版会顶替短版，短版就不必再为空转帧重出了。
    cmd_run 里两处都靠它判：主循环里决定短版要不要为空转帧重出，末尾挑要升档的段。"""
    up = UPGRADE_TIERS.get(c.get("motion_tier"))
    return bool(not args.no_upgrade and r.get("status") == "done" and not r.get("reused") and up and frames < up
                and any("结尾还在动" in f for f in r.get("flags") or []))


def reroll_stepping(c, frames, r, ctx):
    """动作不是逐帧在变（原片自检 metrics.stepping 标红）→ 换种子重出，最多 args.step_retry 次。返回 (最后一次的结果, 重出了几次)。
    每次重出都顶替上一版（统一删旧，不留底）。不重出的情形：这一版没标红；这一版是续跑时复用的盘上产物（reused）；
    显式给了 --seed（那是复现某一段，同一个种子重出等于原样再跑一遍）；重出途中看门狗停下（stop）或失败（fail）就停手。
    种子每次随机，重出必然是另一版；标红按种子随机出现（存量 122 段里 20 段），但每段有自己的出现率：出过的段每次重出约七成会再出
    （2026-12-07 实测 20 段重出 62 次：17 段换到逐帧在变的版本，多数在 3 次内；3 段 8 次都卡，别再无限重出）。重出后仍标红的保留这一版，复查表里是红的，交给人定。"""
    tag = "%s %s（%s）" % (c["who"], c["variant"], c["key"])
    args = ctx["args"]
    n = 0
    while (r.get("status") == "done" and not r.get("reused") and (r.get("stepping") or {}).get("flagged")
           and n < args.step_retry and args.seed is None):
        n += 1
        log("%s 动作不是逐帧在变（%s）→ 换种子重出，第 %d/%d 次" % (tag, metrics.stepping_text(r["stepping"]), n, args.step_retry))
        r = run_one(c, frames, 0, ctx, force=True)
        if r.get("status") != "done":
            log("!! %s 这次重出没有完成（%s）：%s" % (tag, r.get("status"), r.get("why", "")))
            break
        st = r.get("stepping") or {}
        if r.get("reused") or not st.get("flagged"):
            log("%s 重出后动作逐帧在变：%s" % (tag, metrics.stepping_text(st)))
            break
        log("  %s 重出后仍不是逐帧在变：%s" % (tag, metrics.stepping_text(st)))
    r["step_rerolls"] = n
    if r.get("status") == "done" and (r.get("stepping") or {}).get("flagged"):
        log("!! %s 重出 %d 次后动作仍不是逐帧在变（%s）：保留这一版，复查表里标红，交给人定" % (
            tag, n, metrics.stepping_text(r["stepping"])))
    return r, n


def cmd_run(args, root):
    work = args.work or os.path.join(common.work_dir(root), "work")
    plan = common.load_json(args.plan)
    if not plan:
        raise SystemExit("读不到清单 %s" % args.plan)
    outfits = args.outfits or os.path.join(common.work_dir(root), "outfits")
    only = set(x.strip().lower() for x in args.only.split(",")) if args.only else None
    end_only = set(x.strip().lower() for x in args.end_only.split(",")) if args.end_only else set()
    # 重新读图（两种模式都读——gender/frames/motion_path 等字段以图里此刻为准；只读查询无副作用）：
    # plan.json 可能是几小时前写的，期间视频节点的 status 也许已经变了（人在 dashboard 批过 / 驳过）
    fresh, anomalies = graph.fetch_clips([c["stand"] for c in plan["clips"]], {}, root)
    by_stand = {c["stand"]: c for c in fresh}
    if anomalies:
        for a in anomalies:
            log("!! %s: %s" % (a["stand"], a["why"]))
    clips = []
    for c in plan["clips"]:
        if only and c["key"].lower() not in only:
            continue
        if c["status"] != 11:
            log("跳过 %s %s：立绘 %s" % (c["who"], c["variant"], common.STATUS_TEXT.get(c["status"], c["status"])))
            continue
        f = by_stand.get(c["stand"])
        if f:
            c.update(f)                          # gender / frames / motion_path / 视频 id 等都以图里此刻的为准（试做模式也要刷新）
        if not graph.video_allowed(c.get("prio")):
            # 角色等级门（立绘动画只给 P0 / P1 的角色出，未评级按 P2）：按图里此刻的 priority 再筛一遍，不信清单。
            # 放在试做模式分支之前——--no-graph 的产物不进图，但不是一个绕过的口子
            log("跳过 %s %s：%s" % (c["who"], c["variant"], graph.gate_reason(c)))
            continue
        if not args.no_graph:
            if c.get("v_status") == 11:
                log("跳过 %s %s：视频已批准（11），不重做；要重做先 graph.py redo --ids %s" % (c["who"], c["variant"], c["video"]))
                continue
            if not c.get("out_dir"):
                log("跳过 %s %s：还没有视频节点（先 graph.py create）" % (c["who"], c["variant"]))
                continue
        clips.append(c)
    if not clips:
        print("没有要做的段")
        return 0
    ctx = {"root": root, "work": work, "args": args, "outfits": outfits, "end_only": end_only}
    status_path = os.path.join(work, "batch_status.json")
    status = common.load_json(status_path, {}) or {}
    if args.no_step_retry:
        args.step_retry = 0
    log("开始：%d 段，帧数按各立绘节点的 frames（档位 %s）%s%s%s" % (
        len(clips), "S=22/M=39/L=73/L+hold=90",
        "，运行名带 _r%d" % args.retry if args.retry else "",
        "，种子 %d（显式指定）" % args.seed if args.seed is not None else "，每次随机 seed",
        "；动作不是逐帧在变（空转帧标红）自动换种子重出，最多 %d 次" % args.step_retry
        if args.step_retry and args.seed is None else "；空转帧标红不自动重出"))
    results, todo_long, latest = [], [], {}
    for c in clips:
        frames = c.get("frames") or args.frames
        if not c.get("frames"):
            log("注意 %s %s：立绘节点没有 frames，兜底 %d（应在立绘出图时写入）" % (c["who"], c["variant"], frames))
        r = run_one(c, frames, args.retry, ctx)
        if r.get("status") == "done" and not going_long(c, r, frames, args):
            # 动作不是逐帧在变 → 换种子重出。短版稍后要升档的在这里不重出：长版会顶替它，长版自己再判一次
            r, _ = reroll_stepping(c, frames, r, ctx)
        status[c["key"] + ("_r%d" % args.retry if args.retry else "")] = r
        common.save_json(status_path, status)
        results.append((c, r, frames))
        latest[c["key"]] = (c, r)
        if r["status"] == "stop":
            break
    if not args.no_upgrade:
        for c, r, frames in results:
            up = UPGRADE_TIERS.get(c.get("motion_tier"))
            if going_long(c, r, frames, args):
                todo_long.append((c, up))
    for c, up in todo_long:
        log("%s %s 「结尾还在动」→ 升档重出一版 %d 帧" % (c["who"], c["variant"], up))
        r = run_one(c, up, 0, ctx)
        r, _ = reroll_stepping(c, up, r, ctx)
        status[c["key"] + "_long"] = r
        common.save_json(status_path, status)
        latest[c["key"]] = (c, r)
    n_done = sum(1 for _, r, _ in results if r["status"] == "done")
    n_fail = sum(1 for _, r, _ in results if r["status"] == "fail")
    log("结束：完成 %d，失败 %d，跳过 %d；明细 %s" % (n_done, n_fail, sum(1 for _, r, _ in results if r["status"] == "skip"), status_path))
    n_reroll = sum(1 for _, r in latest.values() if r.get("step_rerolls"))
    if n_reroll:
        log("其中 %d 段因动作不是逐帧在变自动换种子重出过（看各段日志里的重出次数）" % n_reroll)
    stepped = [c for c, r in latest.values() if r.get("status") == "done" and (r.get("stepping") or {}).get("flagged")]
    if stepped:
        log("!! 有 %d 段动作不是逐帧在变、重出后仍标红（看着卡）：%s——复查表里是红的，交给人定要不要再重出" % (
            len(stepped), "；".join("%s %s" % (c["who"], c["variant"]) for c in stepped)))
    if args.no_graph and n_done:
        log("这是试做（--no-graph）：产物在 %s，没有写图、不进待审队列" % os.path.join(work, "test"))
    elif n_done:
        log("节点现在是 10（待审）：跑 review.py 出复查表，请用户去 dashboard 看绿底视频审批；批准之后跑 standing-video-finish")
    return 1 if n_fail else 0


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="立绘视频批跑（生成到 status=10 为止）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="执行前自检")
    p.add_argument("--server", default=common.DEFAULTS["comfy_server"])
    p.add_argument("--comfy-root", default=common.DEFAULTS["comfy_root"])
    p.add_argument("--work", default=None)
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("run", help="按清单批跑")
    p.add_argument("--plan", required=True)
    p.add_argument("--only", default=None, help="只做这些立绘键，逗号分隔")
    p.add_argument("--end-only", default=None,
                   help="这些立绘键按仅尾帧模式做（逗号分隔；2026-12-03 用户裁定：不给锚点首帧，模型自由开场落到立绘姿势）")
    p.add_argument("--frames", type=int, default=39, help="兜底帧数（正常都用立绘节点上的 frames；节点缺值时告警并用这个）")
    p.add_argument("--no-upgrade", action="store_true", help="结尾还在动也不自动升档重出（默认 S→39 / M→73，L 不升）")
    p.add_argument("--step-retry", type=int, default=common.DEFAULTS["step_retry"],
                   help="动作不是逐帧在变（原片自检的空转帧标红：每隔一两帧才换姿势，看着卡）时自动换种子重出的最多次数，默认 %d" % common.DEFAULTS["step_retry"])
    p.add_argument("--no-step-retry", action="store_true", help="空转帧标红也不自动重出（只在复查表里标红，交给人）")
    p.add_argument("--no-graph", action="store_true", help="不写图；产物放工作区的 work/test/（技术验证用）")
    p.add_argument("--anchor", default=None, help="临时锚点（覆盖清单里各着装的锚点；技术验证用）")
    p.add_argument("--mode", default="auto", choices=("auto", "bbox", "eye"))
    p.add_argument("--force", action="store_true",
                   help="盘上已有同一运行名的完整产物也重新生成（上一版直接删，不留底）")
    p.add_argument("--retry", type=int, default=0,
                   help="给运行名加 _r<N> 后缀（第 N 次重出）。只是个名字，不影响种子——种子每次都是随机的")
    p.add_argument("--seed", type=int, default=None,
                   help="显式指定种子，只想复现某一段时用。只能配合 --only 恰好一个立绘键；不给就是每次随机")
    p.add_argument("--outfits", default=None)
    p.add_argument("--work", default=None, help="工作目录，默认 .cache/char-stand-video/work")
    p.add_argument("--server", default=common.DEFAULTS["comfy_server"])
    p.add_argument("--queue-wait", type=int, default=20, help="开跑前等服务端队列清空，最多等这么多个 30 秒")
    p.add_argument("--size", default=common.DEFAULTS["stand_size"], help="立绘原画画幅（量测与对齐在这个坐标系里做）")
    p.add_argument("--sigma", type=float, default=common.DEFAULTS["sigma"],
                   help="原画画幅 → 生成画幅的缩放，默认 %g（768×1344 画布）；给 1.0 并配 --top-pad 128 就是旧的 1024×1664 画布，用来对照"
                   % common.DEFAULTS["sigma"])
    p.add_argument("--top-pad", type=int, default=common.DEFAULTS["top_pad"],
                   help="生成画布上方垫的头顶余量，默认 %d" % common.DEFAULTS["top_pad"])
    p.add_argument("--no-comfy-copy", action="store_true")
    p.add_argument("--root", default=None)
    p.set_defaults(fn=cmd_run)
    args = ap.parse_args()
    if getattr(args, "seed", None) is not None and len([x for x in (args.only or "").split(",") if x.strip()]) != 1:
        # 整批同一个种子没有意义（每段提示词不同，谈不成「复现」），还容易让人以为种子又变回了确定性的
        print("--seed 只能配合 --only <恰好一个立绘键> 用（复现某一段）；不给 --seed 就是每次随机")
        return 2
    root = common.project_root(args.root)
    if getattr(args, "anchor", None) and not getattr(args, "no_graph", False):
        # 临时锚点是技术验证用的：不带 --no-graph 会把验证产物写进图（status=10 绕过了 dashboard 审批）
        print("--anchor 临时锚点只能和 --no-graph 同用（技术验证不写图）；正式生成用清单里着装自己的锚点节点")
        return 2
    return args.fn(args, root)


if __name__ == "__main__":
    sys.exit(main())

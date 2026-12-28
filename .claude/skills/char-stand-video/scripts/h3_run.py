# 向本机 ComfyUI 提交一次 MiniMax H3 首尾帧图生视频，轮询到结束，把逐帧 PNG 存下来，成功后接着做原片自检。
#
# 节点结构照搬官方模板 video_minimax_h3_i2v 的子图（20 步 / res_multistep / simple），去掉了 Turbo 开关和音频解码，
# 输出从有损视频换成无损 PNG 帧。首帧与末帧都走 MiniMaxH3ImageToVideo 的可选输入 first_frame / last_frame
# （各再加一个 LoadImage 节点）；两个都不给就是纯文生视频，只给末帧就是「仅尾帧」模式（2026-12-03 用户裁定）。
#
# 用法:
#   python -I h3_run.py --name <运行名> --length <帧数> --prompt <提示词文件> [--first-frame <ComfyUI input 下的相对路径>]
#        [--last-frame <ComfyUI input 下的相对路径>] --outdir <raw 目录> --logdir <日志目录> --postdir <自检产物目录>
#        [--seed N] [--steps 20] [--width 768] [--height 1344] [--server http://127.0.0.1:8188] [--timeout 10800]
#        [--first-file <首帧 PNG>] [--last-file <末帧 PNG>] [--ref-first <首帧透明合成图>] [--ref-last <末帧透明合成图>]
#        [--ffmpeg <ffmpeg.exe>] [--check] [--no-post] [--unet …] [--clip …] [--vae-name …]
#
# --check 只查节点定义，不提交。注意：/prompt 没有「只校验」模式，提交就是真跑。
# --seed 不给就是每次随机（uuid 取 53 位）：重出就该和上一版不同，同种子重出是 bug（2026-11-30 用户裁定；想复现某一段才显式给）。
# 画布默认 768×1344（立绘原画 1024×1536 按 σ=0.75 缩到 768×1152，上方垫 192 的余量），贴 MiniMax H3 的训练域；宽高要是 32 的倍数。
# 帧数按 17k+5 向上取整（24 帧/秒：22 / 39 / 56 / 73 …）。帧文件落在 <outdir>/<运行名>/f_00001_.png …；
# 运行记录（耗时、内存峰值、工作流 JSON、提示词全文）落在 <logdir>/<运行名>.json。
# 生成成功后自动调用同目录的 key_frames.py --raw-only（原片自检：编码绿底 mp4、在原片上把指标量一遍、出原片拼图）。
# **这里不抠像**：抠像是批准之后的事，由 standing-video-finish 做（2026-11-29 用户裁定：人在 dashboard 看绿底视频审批）。
# 监控方出任何异常都先中断服务端的任务再退出——否则任务会在没人看管的情况下继续跑十几分钟。
import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
import uuid

import requests
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402

VAES = {"minimax_h3_video_vae_fp16.safetensors": "fp16", "minimax_h3_video_vae_int8_convrot.safetensors": "int8"}


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def mem_gb():
    """返回 (空闲物理内存 GB, 可提交余量 GB, 提交上限 GB)。只支持 Windows；别的系统返回 None（看门狗随之失效）。"""
    if os.name != "nt":
        return None
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(m)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return (m.ullAvailPhys / 2 ** 30, m.ullAvailPageFile / 2 ** 30, m.ullTotalPageFile / 2 ** 30)


def align_length(n):
    while n % 17 != 5:
        n += 1
    return n


def is_link(v):
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], int)


def check_workflow(wf, server):
    """提交前的本地预检：只读接口上的节点定义，不向队列提交任何东西。返回 (问题列表, 提醒列表)。"""
    info = requests.get(server + "/object_info", timeout=180).json()
    problems, warnings = [], []
    for nid, node in wf.items():
        ct = node["class_type"]
        if ct not in info:
            problems.append("节点 %s(%s): 接口上没有这种节点" % (nid, ct))
            continue
        spec = info[ct]["input"]
        ins = node["inputs"]
        known = set()
        for kind in ("required", "optional"):
            for name, val in spec.get(kind, {}).items():
                known.add(name)
                if name not in ins:
                    if kind == "required":
                        problems.append("节点 %s(%s): 缺必填输入 %s" % (nid, ct, name))
                    continue
                v = ins[name]
                if is_link(v):
                    src, slot = v
                    if src not in wf:
                        problems.append("节点 %s(%s).%s 指向不存在的工作流节点 %s" % (nid, ct, name, src))
                    elif slot >= len(info[wf[src]["class_type"]]["output"]):
                        problems.append("节点 %s(%s).%s 指向 %s 的第 %s 个输出, 但它只有 %d 个输出"
                                        % (nid, ct, name, src, slot, len(info[wf[src]["class_type"]]["output"])))
                    continue
                t = val[0]
                if t == "COMBO":
                    options = (val[1] or {}).get("options") or []
                    if options and v not in options:
                        problems.append("节点 %s(%s).%s: %r 不在候选里" % (nid, ct, name, v))
                elif isinstance(t, list) and v not in t:
                    # 动态候选（图片文件列表）可能是过期缓存，只提醒不拦
                    warnings.append("节点 %s(%s).%s: %r 不在接口当前给出的候选里（多半是列表缓存过期，服务端按文件是否存在校验）"
                                    % (nid, ct, name, v))
        extra = sorted(set(ins) - known)
        if extra:
            problems.append("节点 %s(%s): 多出了接口不认的输入 %s" % (nid, ct, extra))
    return problems, warnings


def build_workflow(args, prompt, frame_count):
    wf = {
        "2": {"class_type": "UNETLoader", "inputs": {"unet_name": args.unet, "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": args.clip, "type": "minimax", "device": "default"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": args.vae_name}},
        "5": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {
            "clip": ["3", 0], "vae": ["4", 0], "prompt": prompt,
            "width": args.width, "height": args.height, "length": frame_count}},
        "6": {"class_type": "BasicScheduler", "inputs": {
            "model": ["2", 0], "scheduler": "simple", "steps": args.steps, "denoise": 1.0}},
        "7": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
        "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": args.seed}},
        "9": {"class_type": "BasicGuider", "inputs": {"model": ["2", 0], "conditioning": ["5", 0]}},
        "10": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["8", 0], "guider": ["9", 0], "sampler": ["7", 0], "sigmas": ["6", 0],
            "latent_image": ["5", 1]}},
        "11": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["4", 0]}},
        "12": {"class_type": "SaveImage", "inputs": {"images": ["11", 0], "filename_prefix": "%s/f" % args.name}},
    }
    if args.first_frame:
        # 首帧：节点对它是「原样拉伸到画布」，所以首帧图必须与画布同尺寸同构图
        wf["1"] = {"class_type": "LoadImage", "inputs": {"image": args.first_frame}}
        wf["5"]["inputs"]["first_frame"] = ["1", 0]
    if args.last_frame:
        # 末帧：节点对它是「保持宽高比铺满画布后居中裁切」，所以末帧图必须与画布同尺寸同构图
        wf["13"] = {"class_type": "LoadImage", "inputs": {"image": args.last_frame}}
        wf["5"]["inputs"]["last_frame"] = ["13", 0]
    return wf


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="提交一次 MiniMax H3 首尾帧图生视频并做原片自检")
    ap.add_argument("--name", required=True)
    ap.add_argument("--length", type=int, required=True, help="想要的帧数，会被向上取整到 17k+5")
    ap.add_argument("--prompt", required=True, help="提示词文件（全文就是要送给模型的文本）")
    ap.add_argument("--first-frame", default=None, help="首帧：ComfyUI input 下的相对路径（不给就是不给首帧——仅尾帧模式）")
    ap.add_argument("--last-frame", default=None, help="末帧：ComfyUI input 下的相对路径")
    ap.add_argument("--seed", type=int, default=None, help="随机种子；不给就是每次随机（2026-11-30 起不再有确定性公式）")
    ap.add_argument("--steps", type=int, default=20)
    _cw, _ch = common.parse_size(common.DEFAULTS["canvas"])      # 生成画布的默认值只在 common.DEFAULTS 里定一次
    ap.add_argument("--width", type=int, default=_cw, help="生成画布宽，默认 %d（common.DEFAULTS.canvas）" % _cw)
    ap.add_argument("--height", type=int, default=_ch, help="生成画布高，默认 %d（common.DEFAULTS.canvas）" % _ch)
    ap.add_argument("--server", default=common.DEFAULTS["comfy_server"])
    ap.add_argument("--outdir", required=True, help="raw 帧目录（服务端把帧写到 <outdir>/<运行名>/）")
    ap.add_argument("--logdir", required=True)
    ap.add_argument("--postdir", default=None, help="原片自检的产物目录（给了才做自检）")
    ap.add_argument("--timeout", type=float, default=10800)
    ap.add_argument("--check", action="store_true", help="只做本地预检（查节点定义），不提交")
    ap.add_argument("--first-file", default=None, help="喂给模型的首帧（键色底 PNG）的本机路径，供自检量「离首帧多远」")
    ap.add_argument("--last-file", default=None, help="喂给模型的末帧（键色底 PNG）的本机路径")
    ap.add_argument("--ref-first", default=None, help="首帧的透明底合成图（画布同尺寸），自检量第 0 帧的还原度用（只量不改帧）")
    ap.add_argument("--ref-last", default=None, help="末帧的透明底合成图（画布同尺寸），自检量末帧的还原度用")
    ap.add_argument("--ffmpeg", default=None)
    ap.add_argument("--no-post", action="store_true", help="生成完不做后处理")
    ap.add_argument("--unet", default=common.DEFAULTS["unet"])
    ap.add_argument("--clip", default=common.DEFAULTS["clip"])
    ap.add_argument("--vae-name", default=common.DEFAULTS["vae"], choices=sorted(VAES))
    ap.add_argument("--no-guard", action="store_true", help="关闭内存看门狗")
    ap.add_argument("--guard-commit", type=float, default=0.15, help="可提交余量低于多少 GB 触发看门狗")
    ap.add_argument("--guard-ram", type=float, default=2.5, help="空闲物理内存低于多少 GB 触发看门狗")
    ap.add_argument("--guard-samples", type=int, default=3, help="连续低于安全线多少次（每次间隔 2 秒）触发")
    ap.add_argument("--attach", default=None, help="不提交，接管服务端上这个 prompt_id 的任务继续监控和后处理")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)

    # 两张端点图必须与画布同尺寸：首帧被节点原样拉伸（尺寸不对人物会变形），末帧被等比铺满后居中裁切（尺寸不对人物会变大被裁）
    for tag, p in (("首帧", args.first_file), ("末帧", args.last_file)):
        if p:
            with Image.open(p) as im:
                if im.size != (args.width, args.height):
                    raise SystemExit("%s %s 是 %s，与画布 %dx%d 不一致" % (tag, p, im.size, args.width, args.height))
    if args.last_frame and not args.ref_last:
        print("提醒：给了 --last-frame 但没给 --ref-last，后处理量不了末帧还原度")

    frame_count = align_length(args.length)
    if args.seed is None:
        args.seed = int.from_bytes(uuid.uuid4().bytes[:6], "big") % (2 ** 53)
    with open(args.prompt, encoding="utf-8") as f:
        prompt = f.read().strip()
    wf = build_workflow(args, prompt, frame_count)

    s = requests.Session()
    s.trust_env = False      # 本机回环，不走系统代理
    problems, warnings = check_workflow(wf, args.server)
    for w in warnings:
        print("提醒:", w)
    if args.check or problems:
        print("预检: %s" % ("没有发现问题" if not problems else "发现 %d 个问题" % len(problems)))
        for p in problems:
            print("  问题:", p)
        if args.check:
            print("预检通过，没有提交任何东西。" if not problems else "预检不通过，没有提交任何东西。")
            return 0 if not problems else 2
        return 2
    t_submit = time.time()
    if args.attach:
        pid = args.attach          # 接管一个已经在服务端的任务（比如监控脚本重启之后），不重复提交
        print("接管 %s: prompt_id %s" % (args.name, pid))
    else:
        r = s.post(args.server + "/prompt", json={"prompt": wf, "client_id": "char-stand-video"}, timeout=120)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or "prompt_id" not in body:
            print("提交失败 HTTP %d" % r.status_code)
            print(json.dumps(body, ensure_ascii=False, indent=1)[:3000])
            return 2
        pid = body["prompt_id"]
        print("已提交 %s: 帧数 %d (%.2f 秒), %dx%d, 首帧 %s, 末帧 %s, %d 步, seed %d, prompt_id %s"
              % (args.name, frame_count, frame_count / 24, args.width, args.height,
                 "有" if args.first_frame else "无", "有" if args.last_frame else "无",
                 args.steps, args.seed, pid))
    print("提示词 %d 字符" % len(prompt))

    def stop_everything(reason):
        """监控方主动收场：中断服务端上正在跑的这个任务，并写下 STOP_BATCH 让整批停下。"""
        try:
            s.post(args.server + "/interrupt", timeout=10)
        except Exception:
            pass
        with open(os.path.join(args.logdir, "STOP_BATCH"), "a", encoding="utf-8") as f:
            f.write("%s %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), args.name, reason))
        print("已中断生成并写下 STOP_BATCH: " + reason, flush=True)

    os.makedirs(args.logdir, exist_ok=True)
    peak = {"ram_free_min": 1e9, "commit_left_min": 1e9, "commit_limit_max": 0.0, "vram_free_min": 1e9}
    last_note = t_submit
    result = None
    guard_low, guard_hit = 0, None
    try:
        common.hold_awake()      # 长批次期间别让机器睡（见 common.hold_awake）
        while time.time() - t_submit < args.timeout:
            time.sleep(2)
            common.hold_awake()
            m = mem_gb()
            if m:
                peak["ram_free_min"] = min(peak["ram_free_min"], m[0])
                peak["commit_left_min"] = min(peak["commit_left_min"], m[1])
                peak["commit_limit_max"] = max(peak["commit_limit_max"], m[2])
            vram_now = float("nan")
            try:
                st = s.get(args.server + "/system_stats", timeout=10).json()
                vram_now = st["devices"][0]["vram_free"] / 2 ** 30
                peak["vram_free_min"] = min(peak["vram_free_min"], vram_now)
            except Exception:
                pass
            # 看门狗：可提交余量或空闲物理内存连续几次低于安全线，就中断当前生成并让整批停下。
            # 「可提交余量」贴着 0.3 GB 走是 Windows 页面文件按需扩大的常态，不代表内存快用完（物理内存一直有几 GB 空闲）；
            # 盯它是为了防页面文件扩得慢时真的顶到提交上限。
            if m and not args.no_guard and (m[1] < args.guard_commit or m[0] < args.guard_ram):
                guard_low += 1
                if guard_low >= args.guard_samples:
                    guard_hit = "可提交余量 %.2f GB, 空闲内存 %.2f GB, 连续 %d 次低于安全线" % (m[1], m[0], guard_low)
                    stop_everything(guard_hit)
                    break
            else:
                guard_low = 0
            now = time.time()
            if now - last_note >= 20 and m:
                print("  [%5.0f 秒] 内存空闲 %.1f GB, 可提交余量 %.1f GB, 显存空闲 %.1f GB"
                      % (now - t_submit, m[0], m[1], vram_now), flush=True)
                last_note = now
            h = s.get(args.server + "/history/" + pid, timeout=30).json()
            if pid in h:
                result = h[pid]
                break
    except BaseException as e:
        # 监控脚本自己出错或被强行结束时，不能让生成任务在服务端无人看管地继续跑
        stop_everything("提交脚本在监控期间中断: %r" % (e,))
        raise

    elapsed = time.time() - t_submit
    rec = {"name": args.name, "prompt_id": pid, "seed": args.seed, "length": frame_count,
           "seconds": round(frame_count / 24, 3), "width": args.width, "height": args.height,
           "steps": args.steps, "unet": args.unet, "clip": args.clip, "vae": args.vae_name,
           "first_frame": args.first_frame, "last_frame": args.last_frame,
           "prompt_text": prompt, "prompt_file": args.prompt, "workflow": wf,
           "wall_seconds": round(elapsed, 1), "mem_peak": {k: round(v, 2) for k, v in peak.items()}}
    if result is None:
        print("超时 (%.0f 秒) 仍未结束" % elapsed)
        rec["status"] = "timeout"
        if guard_hit:
            rec["status"] = "aborted_by_guard"
            rec["guard"] = guard_hit
            print("看门狗触发，已请求中断并写下 STOP_BATCH: " + guard_hit)
    else:
        status = result.get("status", {})
        rec["status"] = status.get("status_str")      # 历史记录里的键名是 status_str
        rec["completed"] = status.get("completed")
        ts = {}
        for kind, val in status.get("messages", []):
            if isinstance(val, dict):
                if "timestamp" in val:
                    ts[kind] = val["timestamp"]
                if kind == "execution_cached":
                    rec["cached_nodes"] = len(val.get("nodes", []))
            if kind == "execution_error":
                rec["error"] = val
        if "execution_start" in ts and "execution_success" in ts:
            rec["exec_seconds"] = round((ts["execution_success"] - ts["execution_start"]) / 1000, 1)
        files = []
        for node_out in result.get("outputs", {}).values():
            for im in node_out.get("images", []):
                files.append(im.get("filename"))
        rec["frames"] = sorted(files)
        print("结束: %s | 提交到结束 %.1f 秒 | 服务端执行 %s 秒 | 帧文件 %d 个 -> %s/%s/"
              % (rec["status"], elapsed, rec.get("exec_seconds"), len(files), args.outdir, args.name))
        if rec["status"] != "success":
            print(json.dumps(rec.get("error"), ensure_ascii=False, indent=1)[:3000])
    print("内存峰值: 物理空闲最低 %.1f GB | 可提交余量最低 %.1f GB (提交上限最高 %.1f GB) | 显存空闲最低 %.1f GB"
          % (peak["ram_free_min"], peak["commit_left_min"], peak["commit_limit_max"], peak["vram_free_min"]))
    common.save_json(os.path.join(args.logdir, args.name + ".json"), rec)
    if rec.get("status") != "success":
        return 1
    if args.no_post:
        return 0
    if not args.postdir:
        print("没有给 --postdir，不做原片自检")
        return 0
    cmd = [sys.executable, "-I", os.path.join(HERE, "key_frames.py"),
           "--raw", os.path.join(args.outdir, args.name), "--out", args.postdir, "--name", args.name, "--raw-only"]
    if args.first_file:
        cmd += ["--first", args.first_file]
    if args.last_file:
        cmd += ["--last", args.last_file]
    if args.ref_first:
        cmd += ["--ref-first", args.ref_first]
    if args.ref_last:
        cmd += ["--ref-last", args.ref_last]
    if args.ffmpeg:
        cmd += ["--ffmpeg", args.ffmpeg]
    print("原片自检:", " ".join(cmd[3:]))
    return subprocess.call(cmd, stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    sys.exit(main())

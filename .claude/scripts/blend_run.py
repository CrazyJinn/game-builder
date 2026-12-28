# -*- coding: utf-8 -*-
"""blend_run.py —— 驱动（系统 Python，不进 Blender）：查图导出 Scene 事实 → 拉起 Blender 跑 build / check → 平面图叠机位 →
拉起 Blender 渲染 → 写提示词 → 出图（i2i）；另报现状。

用法（在 Asset 根下，用带 requests / PIL / neo4j 的解释器，Windows 上是 D:/python/python.exe）：
    python .claude/scripts/blend_run.py <步[,步…]> --loc <hexid> [--scene <hexid> …] [--out <数据根>] [--force] [--yes]
    步：build check plan section render prompt i2i status view ；all = build,check,plan,section,render,prompt（不含 i2i）

    build   组装 <工作目录>/<loc>.blend：空场景 → 平面图出外壳 → 依次跑 Spot 脚本，每次全量重建
    check   全部相机跑一遍读数与报警，另查一遍全量物件（不看相机），写 <工作目录>/check.json（只有执行类的错是 FAIL）
    plan    平面图叠机位视锥 → <工作目录>/plan_cams.png（机位取自 check.json）
    section 俯视剖面图 → <工作目录>/section_L<层>.png：对着平面图核外壳、家具落位、门洞；平光、不投影
    render  出各机位的 render.png（i2i 的参考图）与总览 <工作目录>/preview.png（这次渲染的机位各叠上界面区，拼在一起）；
            只出 check 结论不是 FAIL 的 Scene，--force 才出 FAIL 的；参考图过暗或过曝打一行 RENDER_WARN
    prompt  写各 Scene 的 prompt.md；SceneLayer 已是 10 / 11 的不重写，--force 才重写
    i2i     付费出图：参考图 + prompt.md → background.png。
            必须用 --scene 点名机位；不带 --yes 只 dry-run（落提示词、打印命令、不调接口）；
            环境变量 SCENE_BG_NO_I2I=1 时带了 --yes 也只 dry-run；图层已批准（11）的机位默认不重出，--force 才重出
    status  带 --loc：逐机位报门禁结论、参考图新旧、家具占画幅、图层状态。
            不带 --loc：全库现状，一个地点一行，末尾合计与要处理的（只读，不写任何文件）
    view    在 Blender 界面里按机位看 3D（须用 --scene 点名一个机位）

文件放在哪（目录名与文件名都是节点的 hexid）
    数据根 07_场景美术/<loc>/      入库的只有 <loc>.svg、<spot>/<spot>.build.py、各 Scene 的 prompt.md 与 background.png；
                                   <spot>/<scene>/background/render.png（参考图）不入库
    工作目录 .tmp/scene-bg/<loc>/    <loc>.blend、<loc>.scenes.json（图上文字事实的导出）、check.json（读数）、plan_cams.png、
                                   section_L*.png、preview.png：每次运行都会重画，不入库，随时可以整个删掉

- 数据根缺省是 07_场景美术/，--out 指到别处试跑；工作根跟着数据根走（数据根上一级下的 .tmp/scene-bg）。
- 图只读：Spot 与 Scene 的字段经 cypher_exec.py 取出，写 <工作目录>/<loc>.scenes.json，供 check 与 prompt 用。
- Blender 可执行文件取环境变量 BLENDER_EXE，没有则取 game-builder 根 settings.json 的 blender_path；代码里不写死路径。
- 出图脚本要 requests：用当前解释器跑，环境变量 OFOX_PYTHON 可以另指一个。
- stdout 里大写前缀开头的行给 agent 读。
"""
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from blend_rules import check_path, cli_scenes, default_root, work_dir  # noqa: E402
from gamebuilder import paths as _gb  # noqa: E402（blend_rules 已把根放进 sys.path）

SETTINGS = _gb.SETTINGS_FILE
OFOX = SCRIPTS.parent / "skills" / "infra-image-generator" / "scripts" / "ofoxai_api.py"
MARKERS = ("BLEND_", "CHECK_", "RENDER_", "BUILD_", "PLAN_", "SECTION_", "BUILD_ERROR", "CHECK_ERROR", "RENDER_ERROR")
STEPS = ("build", "check", "plan", "section", "render", "prompt", "i2i", "status", "view")


def settings():
    """game-builder 根的 settings.json（不入 git，机器相关的路径都在那里）；文件不在就当空的。"""
    return _gb.load_settings(SETTINGS)


def blender_exe():
    """环境变量 BLENDER_EXE 优先，其次 settings.json 的 blender_path；不设默认路径。"""
    exe = os.environ.get("BLENDER_EXE") or settings().get("blender_path")
    if not exe:
        sys.exit("没配 Blender 路径：在项目根 settings.json 里写 blender_path，或设环境变量 BLENDER_EXE")
    if not Path(exe).is_file():
        sys.exit(f"找不到 Blender：{exe}（查环境变量 BLENDER_EXE 与 settings.json 的 blender_path）")
    return exe


def export_scenes(loc, root):
    """只读查询：Location 下的 Spot 与 Scene 文字事实，写 <工作目录>/<loc>.scenes.json。图上找不到这个 Location 就停。"""
    cypher = (
        "MATCH (l:Location {id:'%s'})-[:part_of]->(s:Spot) " % loc
        + "OPTIONAL MATCH (s)-[:realizes]->(sc:Scene) "
        + "OPTIONAL MATCH (sc)-[:has_layer]->(ly:SceneLayer {layer_type:'background'}) "
        + "RETURN s.id AS spot_id, s.name AS spot_name, s.dsl_path AS dsl_path, sc.id AS scene_id, sc.name AS scene_name, "
        + "sc.scene_type AS scene_type, sc.time_of_day AS tod, sc.vibe AS vibe, sc.deco AS deco, "
        + "sc.status AS scene_status, ly.status AS layer_status LIMIT 500"
    )
    p = subprocess.run([sys.executable, str(SCRIPTS / "cypher_exec.py"), "--stdin", "--json"],
                       input=cypher, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        sys.exit("查图失败：\n" + p.stdout + p.stderr)
    rows = [s for s in json.loads(p.stdout[p.stdout.index("["):]) if s.get("scene_id")]
    if not rows:
        sys.exit(f"图上找不到 Location {loc}，或它下面没有 Scene")
    out = {s["scene_id"]: s for s in rows}
    path = work_dir(loc, root) / f"{loc}.scenes.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def export_all(root):
    """一次只读查询取出全部 Location 的 Scene 事实，返回 {loc: {scene_id: 事实}}。全库查现状用，不写文件。"""
    cypher = (
        "MATCH (l:Location)-[:part_of]->(s:Spot) "
        "OPTIONAL MATCH (s)-[:realizes]->(sc:Scene) "
        "OPTIONAL MATCH (sc)-[:has_layer]->(ly:SceneLayer {layer_type:'background'}) "
        "RETURN l.id AS loc_id, l.name AS loc_name, l.priority AS prio, s.id AS spot_id, s.name AS spot_name, "
        "s.dsl_path AS dsl_path, sc.id AS scene_id, sc.name AS scene_name, sc.scene_type AS scene_type, "
        "sc.time_of_day AS tod, sc.vibe AS vibe, sc.deco AS deco, sc.status AS scene_status, ly.status AS layer_status "
        "LIMIT 5000"
    )
    p = subprocess.run([sys.executable, str(SCRIPTS / "cypher_exec.py"), "--stdin", "--json"],
                       input=cypher, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        sys.exit("查图失败：\n" + p.stdout + p.stderr)
    out = {}
    for r in json.loads(p.stdout[p.stdout.index("["):]):
        if r.get("scene_id"):
            out.setdefault(r["loc_id"], {})[r["scene_id"]] = r
    return out


def in_blender(script, *args, blend=None):
    """跑一份 Blender 内的脚本；只回显标记行，失败时回显末尾日志。

    --python-exit-code：脚本抛异常时让 Blender 以非零码退出。不加的话退出码仍是 0，标记行打出来之后才崩的话，
    这里会当作成功，往下拿磁盘上原有的 blend 继续跑。"""
    cmd = [blender_exe(), "-b"] + ([str(blend)] if blend else []) + \
        ["--python-exit-code", "3", "--python", str(SCRIPTS / script), "--", *map(str, args)]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    t = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    lines = (p.stdout + p.stderr).splitlines()
    shown = [ln for ln in lines if ln.startswith(MARKERS)]
    err = p.returncode or any(ln.endswith("_ERROR") or "_ERROR " in ln for ln in shown) or not shown
    for ln in shown:
        print(ln)
    if err:
        print("── Blender 日志末尾 ──")
        print("\n".join(lines[-25:]))
    print(f"[{script} {p.returncode} {time.time() - t:.1f}s]")
    return not err


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def ofox_python():
    """跑出图脚本的解释器：ofoxai_api.py 要 requests，当前解释器不一定有。"""
    cands = [os.environ.get("OFOX_PYTHON"), sys.executable]
    for exe in cands:
        if exe and Path(exe).is_file() and subprocess.run([exe, "-c", "import requests"], capture_output=True).returncode == 0:
            return exe
    sys.exit("当前解释器没有 requests：换一个解释器跑本脚本，或用环境变量 OFOX_PYTHON 指定")


def i2i_refused(f, force=False):
    """这个机位现在不许重出的原因，可以重出返回空串。图层已批准的默认不重出：成图是原地覆盖的，那等于换掉人批过的图。"""
    return "" if force or f.get("layer_status") != 11 else "图层已批准（11）"


def scene_cover(res):
    """读数记录里的家具占画幅；没有读数、或是室外机位，返回 None（室外不判空）。"""
    info = (res or {}).get("info") or {}
    return None if info.get("open") else info.get("cover")


def is_empty(res):
    """房间太空：读数判的（20 m² 以上的室内、家具占画幅不到 blend_rules.COVER_EMPTY、图层不是已批准），记在 info.empty。"""
    return bool(((res or {}).get("info") or {}).get("empty"))


def run_i2i(loc, root, facts, only, yes, force=False):
    """出图：参考图 + prompt.md → background.png。只写数据根，不写图。图层已批准的机位默认跳过（force 才重出）。"""
    if not only:
        sys.exit("i2i 要用 --scene 点名机位")
    blocked = os.environ.get("SCENE_BG_NO_I2I") == "1"
    real = yes and not blocked
    for sid in only:
        f = facts.get(sid)
        if not f:
            print(f"I2I_ERROR {sid} 不在这个 Location 下")
            continue
        why = i2i_refused(f, force)
        if why:
            print(f"I2I_SKIP {sid} {why}，不重出；确要重出带 --force")
            continue
        bg = root / loc / f["spot_id"] / sid / "background"
        if not (bg / "prompt.md").is_file() or not (bg / "render.png").is_file():
            print(f"I2I_ERROR {sid} 缺 prompt.md 或 render.png，先跑 all")
            continue
        cmd = [ofox_python(), str(OFOX), "submit", "--prompt-stdin", "--size", "1536x1024", "-o", str(bg / "background.png"),
               "--image", str(bg / "render.png")]
        if not real:
            print(f"I2I_PLAN {sid} " + subprocess.list2cmdline(cmd[1:]) + ("（SCENE_BG_NO_I2I，只 dry-run）" if blocked else ""))
            continue
        t = time.time()
        p = subprocess.run(cmd, input=(bg / "prompt.md").read_text(encoding="utf-8"), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        res = (p.stdout.strip().splitlines() or [""])[-1]
        ok = p.returncode == 0 and "done" in res and (bg / "background.png").is_file()
        print(f"I2I_{'OK' if ok else 'ERROR'} {sid} rc={p.returncode} {time.time() - t:.0f}s {res[:160]}")
        if not ok:
            print(f"I2I_ERROR {sid} {(p.stdout + p.stderr)[-500:]}")


def plan_cameras(scenes):
    """check.json 的 scenes → svg_plan.draw_plan 的 cameras：世界前向 (fx, fy) 换算成平面图的 rot（0 = 朝 +z，图纸上方）。"""
    cams = []
    for s in scenes:
        i = s.get("info") or {}
        if i.get("cam_xy") and i.get("fwd"):
            fx, fy = i["fwd"]
            cams.append(dict(level=i.get("level") or 1, name=s.get("name") or s.get("scene_id", ""), pos=(i["cam_xy"][0], -i["cam_xy"][1]),
                             rot=math.degrees(math.atan2(fx, -fy)), fov=i.get("fov") or 60.0))
    return cams


def draw_plan_cams(loc, root):
    """平面图叠机位视锥：<loc>.svg + check.json 里各相机的世界坐标与朝向 → <工作目录>/plan_cams.png。

    自检循环里 agent 看的图之一：机位落在哪个房间、朝哪面墙，一眼看全。
    """
    svg = root / loc / f"{loc}.svg"
    if not svg.is_file():
        print(f"PLAN_SKIP {loc} 没有 {svg.name}")
        return None
    import svg_plan

    plan = svg_plan.load(svg)
    cams = plan_cameras(load_json(check_path(loc, root)).get("scenes", []))
    out = work_dir(loc, root) / "plan_cams.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    svg_plan.draw_plan(plan, out, cameras=cams)
    print(f"PLAN_OK {out} 机位 {len(cams)}")
    return out


def run_status(loc, root, facts):
    """逐机位一行：门禁结论、参考图新不新、家具占画幅、图层状态。"""
    checked = {s["scene_id"]: s for s in load_json(check_path(loc, root)).get("scenes", [])}
    blend = work_dir(loc, root) / f"{loc}.blend"
    tally = {}
    for sid, f in facts.items():
        res = checked.get(sid)
        render = root / loc / f["spot_id"] / sid / "background" / "render.png"
        rs = "missing" if not render.is_file() else \
            "stale" if blend.is_file() and render.stat().st_mtime < blend.stat().st_mtime else "fresh"
        key = (res or {}).get("status", "NOCHECK")
        tally[key] = tally.get(key, 0) + 1
        cover = scene_cover(res)
        print(f"STATUS {sid} {f.get('scene_name', '')} gate={key} render={rs} layer={f.get('layer_status')} spot={f['spot_id']}"
              + ("" if cover is None else f" cover={cover:.1f}% empty={int(is_empty(res))}"))
    print("STATUS_DONE 机位 " + " ".join(f"{k} {v}" for k, v in sorted(tally.items())))


LAYER_ZH = {None: "待生成", 0: "待生成", -1: "待生成", 10: "待审", 11: "已批"}


def status_all(root):
    """全库现状，有 Scene 的地点一行：机位数、门禁结论、参考图新旧、图层状态、太空的机位数。末尾一行合计，再列要处理的。只读。"""
    facts = export_all(root)
    tot = dict(scenes=0, fresh=0, stale=0, missing=0, empty=0)
    gates, layers, todo = {}, {}, []
    for loc in sorted(facts, key=lambda k: (next(iter(facts[k].values())).get("loc_name") or k)):
        first = next(iter(facts[loc].values()))
        loc_dir = root / loc
        checked = {s["scene_id"]: s for s in load_json(check_path(loc, root)).get("scenes", [])}
        blend = work_dir(loc, root) / f"{loc}.blend"
        row = dict(scenes=0, fresh=0, stale=0, missing=0, empty=0)
        g, ly = {}, {}
        for sid, f in facts[loc].items():
            res, key = checked.get(sid), "NOCHECK"
            row["scenes"] += 1
            if res:
                key = res.get("status", "NOCHECK")
            g[key], gates[key] = g.get(key, 0) + 1, gates.get(key, 0) + 1
            render = loc_dir / f["spot_id"] / sid / "background" / "render.png"
            rs = "missing" if not render.is_file() else                 "stale" if blend.is_file() and render.stat().st_mtime < blend.stat().st_mtime else "fresh"
            row[rs], tot[rs] = row[rs] + 1, tot[rs] + 1
            lk = LAYER_ZH.get(f.get("layer_status"), str(f.get("layer_status")))
            ly[lk], layers[lk] = ly.get(lk, 0) + 1, layers.get(lk, 0) + 1
            if is_empty(res):
                row["empty"], tot["empty"] = row["empty"] + 1, tot["empty"] + 1
                todo.append(f"房间太空 {f.get('scene_name')}（{first.get('loc_name') or loc}，机位 {sid}）")
            if key == "FAIL":
                todo.append(f"门禁 FAIL {f.get('scene_name')}（{first.get('loc_name') or loc}，机位 {sid}）")
        tot["scenes"] += row["scenes"]
        order = lambda d, ks: " ".join(f"{k} {d[k]}" for k in ks if d.get(k))  # noqa: E731
        print(f"STATUS_LOC {loc} {first.get('loc_name') or loc}{'（P3，推进器不推）' if first.get('prio') == 'P3' else ''} "
              f"机位 {row['scenes']} 门禁 {order(g, ['FAIL', 'WARN', 'PASS', 'NOCHECK']) or '—'} "
              f"参考 {order(row, ['fresh', 'stale', 'missing'])} 图层 {order(ly, ['待生成', '待审', '已批']) or '—'}"
              + (f" 太空 {row['empty']}" if row["empty"] else ""))
    print(f"STATUS_ALL 地点 {len(facts)} 机位 {tot['scenes']} 门禁 {order(gates, ['FAIL', 'WARN', 'PASS', 'NOCHECK'])} "
          f"参考 {order(tot, ['fresh', 'stale', 'missing'])} 图层 {order(layers, ['待生成', '待审', '已批'])}"
          + (f" 太空 {tot['empty']}" if tot["empty"] else ""))
    for t in todo:
        print(f"STATUS_TODO {t}")


def open_view(loc, root, facts, only):
    """在 Blender 界面里打开 blend 并切到某个 Scene 的 3D 视图；不点名机位就列出可选的。"""
    blend = work_dir(loc, root) / f"{loc}.blend"
    if not blend.is_file():
        sys.exit("还没有 blend，先跑 build")
    if len(only) != 1:
        for sid, f in facts.items():
            print(f"VIEW_SCENE {sid} {f.get('scene_name', '')}")
        sys.exit("view 需要用 --scene <hexid> 点名一个机位" if facts else "view 需要用 --scene <hexid> 点名一个机位")
    subprocess.Popen([blender_exe(), str(blend), "--python", str(SCRIPTS / "blend_view.py"), "--", "--scene", only[0]])
    print(f"VIEW_LAUNCHED {only[0]} {facts.get(only[0], {}).get('scene_name', '')}")


def main():
    a = sys.argv[1:]

    def val(k, d=None):
        return a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else d

    loc = val("--loc")
    if not loc:
        if a and not a[0].startswith("--") and set(a[0].split(",")) == {"status"}:
            status_all(Path(val("--out") or default_root()).resolve())
            return
        sys.exit(__doc__)
    steps = a[0] if a and not a[0].startswith("--") else "all"
    todo = {"build", "check", "plan", "section", "render", "prompt"} if steps == "all" else set(steps.split(","))
    bad = todo - set(STEPS)
    if bad:
        sys.exit(f"不认识的步：{sorted(bad)}\n{__doc__}")
    only, root = cli_scenes(), Path(val("--out") or default_root()).resolve()   # 绝对路径：Blender 里工作目录未必同这里
    work = work_dir(loc, root)
    facts = export_scenes(loc, root)
    if "view" in todo:
        open_view(loc, root, facts, only)
        return
    blend = work / f"{loc}.blend"
    if todo & {"build", "check", "plan", "section", "render", "prompt"} and not (root / loc / f"{loc}.svg").is_file():
        sys.exit(f"找不到平面图 {root / loc / f'{loc}.svg'}")
    if "build" in todo and not in_blender("blend_build.py", "--loc", loc, "--root", root, "--work", work):
        sys.exit(1)
    if todo & {"check", "render", "plan", "section"} and not in_blender(
            "blend_check.py", "--loc", loc, "--root", root, "--work", work, blend=blend):
        sys.exit(1)
    if "plan" in todo:
        draw_plan_cams(loc, root)
    if "section" in todo and not in_blender("blend_section.py", "--loc", loc, "--root", root, "--work", work, blend=blend):
        sys.exit(1)
    if "render" in todo:
        res = load_json(check_path(loc, root))["scenes"]

        def want(s):
            return (not only or s["scene_id"] in only) and (s["status"] != "FAIL" or "--force" in a)

        picked = [s for s in res if want(s)]
        if not picked:
            print("RENDER_SKIP 没有 check 不是 FAIL 的 Scene（--force 可强行出 FAIL 的）")
        elif not in_blender("blend_render.py", "--loc", loc, "--root", root, "--work", work,
                            *[x for s in picked for x in ("--scene", s["scene_id"])], blend=blend):
            sys.exit(1)
    if "prompt" in todo:
        from prompt_i2i import write_prompts
        write_prompts(loc, root, only, "--force" in a, work)
    if "i2i" in todo:
        run_i2i(loc, root, facts, only, "--yes" in a, "--force" in a)
    if "status" in todo:
        run_status(loc, root, facts)
    print(f"SCENES {len(facts)}")


if __name__ == "__main__":
    main()

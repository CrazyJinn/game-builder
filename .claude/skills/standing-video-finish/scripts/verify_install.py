# 立绘视频装进游戏之后的自动检查，一条命令跑完（都是 headless，不开窗口）：
#   覆盖检查 → 导入 → 接线（正式场景用的是动画层、接了 line_ready，清单与雪碧图都读得进来）→ 对位（左中右三槽）→ 头顶余量 → 冒烟。
# 属于 skill standing-video-finish。每一步的完整输出写进 .cache/char-stand-video/verify/，这里只打结论。
#
# 这里只查数据和接线。游戏里的画面（换了立绘的台词是不是从锚点自然过渡到表情、同一张立绘连说几句是不是不动、
# 播完停住时对不对）由用户自己进游戏看，
# 不自动抓图——2026-11-29 用户裁定：验证他自己做，需要自动化验证时会另行要求写代码。
#
# 以**清单**为驱动：清单里有几条立绘视频，就对几条做对位 / 头顶余量 / 冒烟。安装报告（工作区里的 install_report.json）
# 缺了键就明确失败，不悄悄少查——以前报告缺失时会打印「立绘视频条目 0 个」然后「2 步通过」，是个假通过。
#
# 用法（从项目根跑；导入前先关 Godot 编辑器）：
#   python -I verify_install.py [--skip-import]
# 退出码：0 全过 / 1 有失败。
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# 公共模块在上游 skill char-stand-video 里（两个 skill 共用一份，工作区也共用 .cache/char-stand-video/）
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "char-stand-video", "scripts")))
import common  # noqa: E402


def run_to_log(cmd, log_path, cwd, env=None, timeout=None):
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    with open(log_path, "w", encoding="utf-8", errors="replace") as lf:
        lf.write("$ " + " ".join(cmd) + "\n")
        lf.flush()
        r = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                           env=env, timeout=timeout)
    return r.returncode


def tail(log_path, n=6, width=220):
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip() for ln in f.readlines() if ln.strip()]
    except OSError:
        return ["（没有日志）"]
    return [ln[:width] for ln in lines[-n:]]


def count_marks(log_path, mark):
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            return sum(1 for ln in f if ln.startswith(mark))
    except OSError:
        return 0


def who_of(root, key):
    rows = common.cypher(
        "MATCH (st:StandingIllustration {id:%s})<-[:expands_to]-(:IllusDesign)<-[:outfit_for]-(:CostumeStyle)"
        "<-[:has_costume]-(c:Character) RETURN c.name AS who LIMIT 1" % common.q(common.from_hexid(key)), root)
    return rows[0]["who"] if rows else ""


def pick_static_key(root, actions):
    """找一个没有动作条目、游戏里有静态图的立绘键（冒烟测试要用它当「无动画的静态立绘」）。"""
    rows = common.cypher("MATCH (st:StandingIllustration) RETURN st.id AS id ORDER BY id LIMIT 500", root)
    for r in rows:
        key = common.to_hexid(r["id"])
        if key not in actions and os.path.exists(common.abs_path(root, "99_game/assets/portraits/%s.png" % key)):
            return key
    return None


def main():
    common.utf8_stdio()
    ap = argparse.ArgumentParser(description="立绘视频装进游戏之后的自动检查（headless；游戏里的画面由用户自己看）")
    ap.add_argument("--skip-import", action="store_true", help="跳过 Godot 导入（已经导过）")
    ap.add_argument("--root", default=None)
    args = ap.parse_args()
    root = common.project_root(args.root)
    work = common.work_dir(root)
    out = os.path.join(work, "verify")
    os.makedirs(out, exist_ok=True)
    godot = common.DEFAULTS["godot"]
    game = os.path.join(root, "99_game")
    manifest = common.load_json(os.path.join(game, "data", "portrait_anims.json")) or {}
    actions = manifest.get("actions") or {}

    def is_fl(e):
        return isinstance(e, dict) and bool(e.get("from_anchor"))

    manifest_fl = [k for k, e in actions.items() if is_fl(e)]
    old_keys = [k for k in actions if not is_fl(actions[k])]
    report_path = os.path.join(work, "install_report.json")
    report = common.load_json(report_path)
    report = (report or {}) if isinstance(report, dict) else {}
    missing = [k for k in manifest_fl if k not in report]
    new_keys = [k for k in manifest_fl if k in report]
    print("清单里有立绘视频条目 %d 个（安装报告覆盖 %d 个）、旧格式条目 %d 个（一并做回归）；日志在 %s"
          % (len(manifest_fl), len(new_keys), len(old_keys), out))
    results = []

    def step(ok, label, log, show_tail=True):
        results.append(ok)
        print("%s %s" % ("OK  " if ok else "FAIL", label))
        if not ok and show_tail:
            for ln in tail(log, 8):
                print("       " + ln)

    # ⓪ 覆盖检查：清单里的每一条立绘视频都要有安装记录（角色名、pad、内容范围都从它来）。缺了，后面的对位 / 头顶余量 / 冒烟就会悄悄少查
    step(not missing, "⓪ 安装报告覆盖清单里的全部立绘视频条目%s" % (
        "" if not missing else "——缺 %d 个: %s" % (len(missing), ", ".join(missing[:8]) + (" …" if len(missing) > 8 else ""))),
        os.path.join(out, "coverage.log"), show_tail=False)
    if missing:
        print("       安装报告 %s 里没有这些键。多半是工作区里的安装报告被清过，或者这些段是绕过 install.py 手工放进清单的。" % report_path)
        print("       补法：跑 standing-video-finish（finish.py run）——它按帧指纹发现这些段没装而重装并重建报告；")
        print("       之后重新跑本检查。在那之前下面的步骤只覆盖有安装记录的 %d 条。" % len(new_keys))
    if not new_keys:
        if not missing and not old_keys:
            print("\n清单里没有立绘视频条目，没什么可查的。")
            return 0
        print("\n没有可做对位 / 头顶余量 / 冒烟的条目，检查到此为止。")
        return 1 if missing or results.count(False) else 0

    # ① 导入新雪碧图。必须在接线检查之前：安装会重写雪碧图、删掉它们的导入记录，
    #    没导入的图在运行时不算存在（清单条目会被丢掉、回退静态）——刚装完就检查的话，先查接线必然报缺图
    if not args.skip_import:
        log = os.path.join(out, "import.log")
        step(run_to_log([godot, "--headless", "--import", "--path", "99_game"], log, root, timeout=600) == 0,
             "① Godot 导入新雪碧图", log)

    # ② 正式场景的接线：立绘层是 AnimPortraitLayer、line_ready 接到了它、清单与雪碧图都读得进来（headless，几秒）
    log = os.path.join(out, "wiring.log")
    rc = run_to_log([godot, "--headless", "-s", os.path.join(HERE, "check_game_wiring.gd"), "--path", "99_game", "--"] + new_keys,
                    log, root, timeout=120)
    step(rc == 0, "② 正式场景接线：Game.tscn 用动画层并接了 line_ready；清单 %d 条立绘视频都能播（%d 项通过、%d 项失败）"
         % (len(new_keys), count_marks(log, "OK"), count_marks(log, "FAIL")), log)

    # ③ 对位：新条目 + 旧格式条目回归
    items = ["%s:%s" % (k, report[k].get("who", "")) for k in new_keys]
    for k in old_keys:
        items.append("%s:%s" % (k, who_of(root, k)))
    if items:
        log = os.path.join(out, "check_align.log")
        env = dict(os.environ)
        env["PROXYLOVE_ANIM_META"] = report_path
        rc = run_to_log([godot, "--headless", "-s", os.path.join(HERE, "check_align.gd"), "--path", "99_game", "--"] + items,
                        log, root, env=env, timeout=300)
        step(rc == 0, "③ 对位：每键 × 左中右三槽，共 %d 项通过、%d 项失败"
             % (count_marks(log, "OK"), count_marks(log, "FAIL")), log)

    # ④ 头顶余量
    if new_keys:
        log = os.path.join(out, "pad_head_check.log")
        rc = run_to_log([sys.executable, "-I", os.path.join(HERE, "pad_head_check.py")], log, root, timeout=600)
        step(rc == 0, "④ 头顶余量", log)

    # ⑤ 冒烟：每个角色挑一段；旧格式条目各挑一个
    static_key = pick_static_key(root, actions)
    if static_key is None:
        step(False, "⑤ 冒烟：找不到没有动作条目的静态立绘键", os.path.join(out, "smoke.log"))
    tried = set()
    for k, who in [(k, report[k].get("who", "")) for k in new_keys] + [(k, who_of(root, k)) for k in old_keys]:
        if who in tried or not who:
            continue
        tried.add(who)
        log = os.path.join(out, "smoke_%s.log" % who)
        rc = run_to_log([godot, "--headless", "-s", os.path.join(HERE, "smoke_anim_portrait.gd"), "--path", "99_game", "--",
                         k, static_key, who], log, root, timeout=120)
        step(rc == 0, "⑤ 冒烟：%s（动作键 %s）" % (who, k), log)

    n_fail = results.count(False)
    print("\n自动检查%s：%d 步，失败 %d 步。游戏里的画面请自己进游戏看：" % ("通过" if n_fail == 0 else "没过", len(results), n_fail))
    print("  PROXYLOVE_CHAPTER=<章hexid> PROXYLOVE_SCENE=<游戏场景id> godot --path 99_game res://scenes/Game.tscn")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())

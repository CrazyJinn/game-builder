"""test_ink_spec.py — 台词.ink 方言规范与它的实现、拷贝的一致性，以及行分类与量化规则（ink_line_rules）的行为。

方言规范的唯一出处是 .claude/skills/section-voice-publisher/references/ink方言规范.md，本文件锁着：
- 规范「量化门禁」的默认值表 == ink_line_rules 里的默认值
- 规范「写法速览」里的阈值占位都是量化阈值的键，保留字一个不少
- 工作区 Harness 洗稿器的 prompts/dialect.md 是「写法速览」的逐字节拷贝（工作区里没有 Harness 仓库时跳过）
再加上 ink_line_rules 的行为：跑团车道的 chapter-dialoguer（ink_line_lint）与洗稿器的门禁共用它。
纯逻辑，不连图库、不调模型。用 D:/python/python.exe -m pytest .claude/scripts/ -q 跑。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent                       # Asset/.claude/scripts
REPO = SCRIPTS.parent.parent                                   # Asset 根
SKILL = REPO / ".claude" / "skills" / "section-voice-publisher"
if not (SKILL / "scripts").is_dir():
    pytest.skip("找不到 section-voice-publisher/scripts", allow_module_level=True)
sys.path.insert(0, str(SKILL / "scripts"))

import ink_line_rules as rules  # noqa: E402

SPEC = SKILL / "references" / "ink方言规范.md"
WASHER_PROMPTS = REPO.parent / "Harness" / "ink-washer" / "prompts"
LINT_DIR = REPO / ".claude" / "skills" / "chapter-dialoguer" / "scripts"


# ─── 规范：唯一出处，与它的实现、拷贝一致 ───


def _spec() -> str:
    if not SPEC.is_file():
        pytest.skip("找不到方言规范（.claude/skills/section-voice-publisher/references/ink方言规范.md）")
    return SPEC.read_text(encoding="utf-8").replace("\r\n", "\n")


def _section(spec: str, title: str) -> str:
    """规范里一个二级标题下的正文（到下一个二级标题为止）。"""
    return spec.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def _defaults(spec: str) -> dict:
    """「量化门禁」默认值表：| `键` | 默认值 | 管什么 | → {键: 数值}，百分数换算成小数。"""
    table = _section(spec, "量化门禁")
    return {k: float(v) / (100 if pct else 1)
            for k, v, pct in re.findall(r"^\|\s*`([a-z_]+)`\s*\|\s*(\d+(?:\.\d+)?)(%?)\s*\|", table, flags=re.M)}


def _summary(spec: str) -> str:
    """「写法速览」里标记之间的一段：给写 ink 的模型的系统提示。"""
    between = spec.split("<!-- ink-dialect:start -->\n", 1)[1].split("<!-- ink-dialect:end -->", 1)[0]
    return between.rstrip("\n") + "\n"


def test_spec_defaults_table_matches_the_code():
    """规范的默认值表与 ink_line_rules 里的默认值是同一组数：改了一边没改另一边，这条就红。"""
    table = _defaults(_spec())
    assert len(table) == 9, table
    assert table == {**rules.LINT_DEFAULTS, **rules.OVERLAP_DEFAULTS}


def test_spec_summary_placeholders_are_lint_keys():
    """速览里的 {{…}} 只能是量化阈值的键：写了配置里没有的占位，洗稿器渲染系统提示时会缺变量。"""
    used = set(re.findall(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", _summary(_spec())))
    assert used == {"narr_max_len", "narr_max_run", "inner_max_per_block", "inner_max_total",
                    "sfx_max_len", "sfx_max_per_block", "sfx_max_total"}, used


def test_spec_summary_names_every_reserved_word():
    """速览告诉模型哪些名字不能当角色名——与解析器认的保留字一致。"""
    summary = _summary(_spec())
    missing = [w for w in rules.RESERVED if w not in summary]
    assert missing == [], missing


def test_washer_prompt_is_a_copy_of_the_spec_summary():
    """工作区 Harness 洗稿器的 prompts/dialect.md 是规范「写法速览」的逐字节拷贝：改了规范要同步它。"""
    path = WASHER_PROMPTS / "dialect.md"
    if not path.is_file():
        pytest.skip("工作区里没有 Harness 仓库——拷贝的一致性由 Harness 的 test_iw_copies 锁")
    assert path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8") == _summary(_spec())


# ─── 行分类与台词层量化规则（ink_line_rules：跑团车道的 lint 与洗稿器的门禁共用）───


RULES_HEAD = "=== b1 // 甲（白天）\nstage: 陈默=left 陆择=left\n\n"       # 内容行从第 4 行起


def _issues(*lines, inner=("陆择",), lint=None) -> list:
    text = RULES_HEAD + "".join(ln + "\n" for ln in lines)
    return rules.quantitative(rules.scan(text), lint or {}, inner)


def _codes(issues: list) -> list:
    return sorted(i["code"] for i in issues)


def test_scan_classifies_every_line_kind_with_its_number():
    rows = rules.scan(RULES_HEAD + "hide: 陈默\n陆择:……\n旁白:他坐下了。\nsfx:门轴吱呀\nllm:待补\n* 留下 -> b1\n"
                                  "-> END\n= b1\ncutscene: comic // abc\n// 注释\n")
    assert [(r["no"], r["kind"]) for r in rows] == [
        (1, "block"), (2, "stage"), (3, "blank"), (4, "hide"), (5, "say"), (6, "narrate"), (7, "sfx"), (8, "llm"),
        (9, "choice"), (10, "divert_end"), (11, "stitch"), (12, "cutscene"), (13, "comment")]
    assert all(r["block"] == "b1" for r in rows[2:]) and rows[4]["who"] == "陆择"      # 下台行、舞台行不是说话行


def test_quantitative_rules_point_at_the_offending_line():
    issues = _issues("旁白:" + "字" * 26, "旁白:一。", "旁白:二。", "旁白:三。",       # 第 4 行超长；连排到第 6 行
                     "陆择:一。", "陆择:二。", "陆择:三。", "陆择:四。")               # 内心独白一个场景块 4 行
    assert [(i["code"], i["line"]) for i in issues] == [("narr_too_long", 4), ("narr_run", 6), ("inner_too_many", 8)]
    run = [i["line"] for i in _issues(*[f"旁白:第{n}句。" for n in range(1, 7)]) if i["code"] == "narr_run"]
    assert run == [6, 9]                                                      # 连排六行报两次：第 3 行一次，再连三行又一次


def test_narration_counted_against_every_speaking_line_including_inner_voice():
    """旁白不多于说话：内心独白也算说话行——三句旁白对一句台词加两句内心独白不算多，对一句台词才算。"""
    assert "narr_gt_say" not in _codes(_issues("旁白:一。", "旁白:二。", "旁白:三。", "陈默:嗯。", "陆择:一。", "陆择:二。"))
    issues = _issues("旁白:一。", "旁白:二。", "旁白:三。", "陈默:嗯。")             # 只有一句台词：三句旁白就是多了
    assert [i["line"] for i in issues if i["code"] == "narr_gt_say"] == [4]
    # 同一个块 id 切走再切回算一个场景块：前一段的一句旁白对后一段的一句台词，不算多
    assert "narr_gt_say" not in _codes(_issues("旁白:一。", "=== b1 // 甲（白天）", "陈默:嗯。"))


def test_sfx_and_inner_totals_and_overridable_thresholds():
    issues = _issues("sfx:门轴吱呀", "sfx:键盘连点", "陈默:嗯。")                 # 一个场景块 2 个
    assert _codes(issues) == ["sfx_too_many"] and issues[0]["line"] == 4
    assert _codes(_issues("陈默:嗯。", "=== b2 // 乙（白天）", "sfx:远处传来一声很长很长的闷雷声")) == ["sfx_too_long"]
    sfx = [ln for n in range(4) for ln in (f"=== b{n} // 乙（白天）", "sfx:门轴吱呀", "陈默:嗯。")]
    assert [(i["code"], i["line"]) for i in _issues(*sfx)] == [("sfx_too_many", None)]        # 每块 1 个不超，全文 4 个超了
    inner = [ln for n in range(4) for ln in (f"=== c{n} // 丙（白天）", "陆择:一。", "陆择:二。", "陆择:三。")]
    assert [(i["code"], i["line"]) for i in _issues(*inner)] == [("inner_too_many", None)]    # 每块 3 行不超，全文 12 行超了
    long_narr = "旁白:" + "字" * 26
    assert _issues(long_narr, "陈默:嗯。", lint={"narr_max_len": 30}) == []       # 阈值可覆盖
    bare = rules.quantitative(rules.scan("=== b1 // 甲（白天）\n" + long_narr + "\n"), {}, ())
    assert _codes(bare) == ["narr_gt_say", "narr_too_long"]                      # 不给阈值取默认值


def test_line_lint_cli_runs_the_shared_rules(monkeypatch, tmp_path, capsys):
    """chapter-dialoguer 的量化门禁调的是同一份规则：合规的 PASS；违规的逐条带行号、退出码 1；阈值可以用命令行放宽。"""
    monkeypatch.syspath_prepend(str(LINT_DIR))
    import ink_line_lint

    ink = tmp_path / "a.ink"
    ink.write_text(RULES_HEAD + "陈默:嗯。\n旁白:他坐下了。\n", encoding="utf-8")
    assert ink_line_lint.main([str(ink)]) == 0 and capsys.readouterr().out.strip().splitlines()[-1] == "PASS"
    ink.write_text(RULES_HEAD + "旁白:" + "字" * 26 + "\n", encoding="utf-8")
    assert ink_line_lint.main([str(ink)]) == 1                                   # 行长超了，再加上「旁白多于说话」
    assert "FAIL: 2 项违规" in capsys.readouterr().out
    assert ink_line_lint.main([str(ink), "--max-narr-len", "30"]) == 1            # 放宽行长之后还剩「旁白多于说话」
    out = capsys.readouterr().out
    assert "FAIL: 1 项违规" in out and "L4 块 b1：旁白 1 行多于说话 0 行" in out


# ─── 代述行：不出图的角色（P5）的台词，写成一行旁白 `旁白:【角色名】:原话` ───


def test_relay_lines_are_recognised_leniently():
    """代述行认半角与全角冒号、冒号后的空白、原话外面的「」；缺冒号、缺原话、名字里带方括号的都不算。"""
    assert rules.relay_of("【星耀二队3号位】:我太穷了，线上崩了。") == "星耀二队3号位"
    assert rules.relay_of("【 星耀二队3号位 】： 我太穷了。") == "星耀二队3号位"
    assert rules.relay_of("【群主·代练之家】:「@全体成员 重申。」") == "群主·代练之家"
    assert rules.relay_of("【名】原话") is None and rules.relay_of("【名】:") is None
    assert rules.relay_of("【【名】】:原话") is None and rules.relay_of("他坐下了。") is None and rules.relay_of("") is None
    assert rules.RELAY_HINT_RE.match("【名】原话") and rules.RELAY_HINT_RE.match("【名】:") and not rules.RELAY_HINT_RE.match("他走了")


def test_half_width_brackets_are_not_the_dialect_and_get_normalised():
    """半角方括号的 `[角色名]:原话` 不是方言的写法：不算代述行，靠 RELAY_BRACKET_RE 认出来拦下；整理输出时换成全角的【】。"""
    half = "[星耀二队3号位]:我太穷了，线上崩了。"
    assert rules.relay_of(half) is None and rules.RELAY_BRACKET_RE.match(half)
    assert rules.normalize_relay(half) == "【星耀二队3号位】:我太穷了，线上崩了。"
    assert rules.normalize_relay("[ 星耀二队3号位 ]: 我太穷了。") == "【星耀二队3号位】:我太穷了。"
    full = "【星耀二队3号位】:我太穷了。"
    assert rules.normalize_relay(full) == full                          # 已经是规范写法：原样
    assert rules.normalize_relay("[提示]他走了。") == "[提示]他走了。"     # 缺冒号：不是代述行，不动
    assert rules.normalize_relay("他坐下了。") == "他坐下了。" and rules.normalize_relay("") == ""


def test_relay_lines_count_as_speech_not_narration():
    """代述行是台词：又长又连排也不报旁白的行长与连排；在「旁白多于说话」里算说话行，也不打断旁白的连排。"""
    long_relay = "旁白:【星耀二队3号位】:" + "字" * 40
    relayed = ["旁白:【星耀二队3号位】:我太穷了，线上崩了。", "旁白:【星耀二队4号位】:我也是。", "旁白:【星耀二队5号位】:加我一个。"]
    assert _issues(long_relay, *relayed) == []
    assert "narr_gt_say" not in _codes(_issues(relayed[0], "旁白:他走了。"))       # 一句台词对一句旁白：旁白没多于说话
    assert "narr_gt_say" in _codes(_issues("旁白:嗯。", "旁白:他走了。"))           # 对照：两句都是旁白就是多了
    split = _issues("旁白:一。", "旁白:二。", relayed[0], "旁白:三。", "旁白:四。")
    assert "narr_run" not in _codes(split)                                       # 代述行打断了旁白的连排
    assert "narr_run" in _codes(_issues("旁白:一。", "旁白:二。", "旁白:三。", "旁白:四。"))   # 对照：中间没有它就连排了
    rows = rules.scan(RULES_HEAD + relayed[0] + "\n")
    assert rows[3]["kind"] == "narrate" and rows[3]["relay"] == "星耀二队3号位" and rows[3]["text"] == "【星耀二队3号位】:我太穷了，线上崩了。"
    assert all("relay" not in r or r["relay"] is None for r in rows[:3]) and rules.relay_of(rows[3]["text"]) == "星耀二队3号位"


def test_line_lint_cli_leaves_relay_lines_out_of_narration(monkeypatch, tmp_path, capsys):
    """跑团车道的 lint 同一个口径：代述行不按旁白拦，统计行里单列。"""
    monkeypatch.syspath_prepend(str(LINT_DIR))
    import ink_line_lint

    ink = tmp_path / "a.ink"
    ink.write_text(RULES_HEAD + "旁白:【星耀二队3号位】:" + "字" * 40 + "\n旁白:【星耀二队5号位】:加我一个。\n", encoding="utf-8")
    assert ink_line_lint.main([str(ink)]) == 0
    out = capsys.readouterr().out
    assert "旁白 0 · 代述 2" in out and out.strip().splitlines()[-1] == "PASS"

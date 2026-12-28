"""ink_line_rules — 台词.ink 方言 v4 的行分类与台词层量化规则：纯标准库，不连图、不认项目根。

scan            带行号的行分类（行型正则与解析器 ink_parser 同一份；门禁、改动比对都要指得到行）
relay_of        旁白行是不是代述行（不出图的角色的台词 `旁白:【角色名】:原话`）→ 角色名
normalize_relay 代述行正文的一种写法规整：半角方括号的 `[角色名]:原话` 换成方言的 `【角色名】:原话`
quantitative    台词层量化规则 → 违规清单 [{code, line, msg}]
RESERVED        保留字（不得当角色名）
LINT_DEFAULTS   量化规则的阈值默认值；OVERLAP_DEFAULTS 是搬运率的阈值默认值（只属于跑团车道）
                ——两者与方言规范「量化门禁」的默认值表一致，有测试锁着
方言规范：game-builder 的 .claude/skills/section-voice-publisher/references/ink方言规范.md（本模块与 ink_parser.py 是它的机器侧权威）。
skill 目录下的 ink_line_rules.py 是壳；工作区 Harness 的 ink-washer 直接 import 本模块，不再拷贝。

量化规则（跑团车道的 chapter-dialoguer 与洗稿车道的洗稿器共用这一份；洗稿器当软门禁，只进报告）：
  narr_too_long    旁白一行超过 narr_max_len 字
  narr_run         旁白连着 narr_max_run 行
  narr_gt_say      一个场景块里旁白行数多于说话行数（内心独白也算说话行）
  inner_too_many   内心独白一个场景块超过 inner_max_per_block 行，或全文超过 inner_max_total 行
  sfx_too_many     点状音效一个场景块超过 sfx_max_per_block 个，或全文超过 sfx_max_total 个
  sfx_too_long     点状音效的语义超过 sfx_max_len 字
  旁白行长、旁白连排、旁白多于说话只管真正的旁白：代述行是台词，不计旁白的行长与连排，计入说话行。
同机位多段（同一个块 id 切走再切回）按一个场景块算。

代述行：不出图的角色（P5）的台词，写成一行旁白 `旁白:【角色名】:原话`——角色名两边的括号是全角的【】。scan 给它标 relay = 角色名。
这个角色该不该不出图（是不是 P5）规则本身不判，由调用方对着骨架判。写坏了的代述行 relay 为空：全角括号但缺冒号或缺原话的
（RELAY_HINT_RE）、用了半角方括号的（RELAY_BRACKET_RE——不是方言的写法，认它只为了拦下并提示）。
"""
from __future__ import annotations

import re

from gamebuilder import ink_parser as ip

# 代述行的正文：【角色名】+ 冒号 + 原话（解析器容忍全角冒号与冒号后的空白，这里同样认）；看着像代述行、却不合这个格式的由 RELAY_HINT_RE 认
RELAY_RE = re.compile(r"^【\s*([^【】]{1,40}?)\s*】\s*[:：]\s*(.+)$")
RELAY_HINT_RE = re.compile(r"^【[^【】]*】")
RELAY_BRACKET_RE = re.compile(r"^\[\s*([^【】\[\]]{1,40}?)\s*\]\s*[:：]\s*(.+)$")

RESERVED = ("旁白", "sfx", "llm", "hide", "pos", "stage", "cutscene")
LINT_DEFAULTS = {"narr_max_len": 25, "narr_max_run": 3, "inner_max_per_block": 3, "inner_max_total": 10,
                 "sfx_max_per_block": 1, "sfx_max_total": 3, "sfx_max_len": 10}
OVERLAP_DEFAULTS = {"overlap_min_len": 10, "overlap_max_ratio": 0.15}


def relay_of(text: str) -> str | None:
    """一段旁白正文是不是代述行（`【角色名】:原话`）→ 角色名；不是返回 None。"""
    m = RELAY_RE.match(text or "")
    return m.group(1) if m else None


def normalize_relay(text: str) -> str:
    """代述行正文写法的规整：半角方括号的 `[角色名]:原话` 换成方言的 `【角色名】:原话`——只换括号、去掉冒号后的空白，
    名字与原话不动；别的原样返回。半角方括号不是方言的写法，认它只是因为模型爱照着人手改的修订稿抄。"""
    m = RELAY_BRACKET_RE.match(text or "")
    return f"【{m.group(1)}】:{m.group(2).strip()}" if m else text


def scan(text: str) -> list[dict]:
    """带行号的行分类（解析器不产行号，报错要指得到行）。

    kind ∈ block / say / narrate / sfx / hide / stage / pos / llm / choice / gate / divert / stitch / ending /
    divert_end / bed / cutscene / comment / blank / other。行型正则与解析器同一份；block = 这一行所在的场景块 id。
    选择行带 label / dest / ending / next / cond（尾注拆开），条件分流行带 cond / dest，跳转行带 dest；
    旁白行里是代述行的另带 relay = 被代述的角色名。"""
    out, cur = [], None
    for no, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        row = {"no": no, "raw": raw, "block": None, "kind": "other", "who": "", "text": "", "label": "", "dest": ""}
        if not s:
            row["kind"] = "blank"
        elif s.startswith("//"):
            row["kind"] = "comment"
        elif s.startswith("==="):
            m = ip._SCENE_RE.match(s)
            cur = m.group(1) if m else s
            row.update(kind="block", text=cur)
        elif ip._BARE_END_RE.match(s):
            row["kind"] = "divert_end"
        elif s.startswith("->") and ip._DIVERT_RE.match(s):
            row.update(kind="divert", text=ip._DIVERT_RE.match(s).group(1), dest=ip._DIVERT_RE.match(s).group(1))
        elif ip._CHOICE_RE.match(s):
            m = ip._CHOICE_OPT_RE.match(s)
            if m:
                label, dest = m.group(1).strip(), m.group(2)
                g = ip._GATE_RE.match(label)
                if g:
                    # 条件分流行：cond = 花括号里的条件字面量（原子之间多余的空白抹平，与解析器同一口径），dest = 去向
                    row.update(kind="gate", text=s, label=label, dest=dest, who=dest,
                               cond="|".join(a.strip() for a in g.group(1).split("|")))
                else:
                    row.update(kind="choice", text=s, label=label, dest=dest, who=dest)
                    try:
                        tail = ip._parse_tail(m.group(3) or "", no, s)
                    except ValueError:
                        tail = {"kind": None, "next": False, "cond": None}   # 尾注写坏的交给解析器带行号报错
                    row.update(ending=tail["kind"], next=tail["next"], cond=tail["cond"])
            else:
                row.update(kind="choice", text=s)
        elif ip._STITCH_RE.match(s):
            row.update(kind="stitch", text=ip._STITCH_RE.match(s).group(1).strip())
        elif ip._ENDING_LINE_RE.match(s):
            m = ip._ENDING_LINE_RE.match(s)
            row.update(kind="ending", text=m.group(1).strip(), who=m.group(2))
        elif ip._NARRATE_RE.match(s):
            text = ip._NARRATE_RE.match(s).group(1).strip()
            row.update(kind="narrate", text=text, relay=relay_of(text))
        elif ip._SFX_RE.match(s):
            row.update(kind="sfx", text=ip._SFX_RE.match(s).group(1).strip())
        elif ip._CUTSCENE_HINT_RE.match(s):
            # 过场记号行：who = 展示方式，text = 拍 id；格式坏的也归这一类，交给解析器带行号报错
            m = ip._CUTSCENE_RE.match(s)
            row.update(kind="cutscene", **({"who": m.group(1), "text": m.group(2)} if m else {"text": s}))
        elif ip._HIDE_RE.match(s):
            row.update(kind="hide", who=ip._HIDE_RE.match(s).group(1).strip())
        elif ip._LLM_RE.match(s):
            row.update(kind="llm", text=ip._LLM_RE.match(s).group(1).strip())
        elif ip._STAGE_RE.match(s):
            row["kind"] = "stage"
        elif ip._POS_RE.match(s):
            row["kind"] = "pos"
        elif ip._BED_START_RE.match(s) or ip._BED_END_RE.match(s):
            row["kind"] = "bed"
        else:
            m = ip._SAY_RE.match(s)
            if m:
                row.update(kind="say", who=m.group(1).strip(), text=m.group(2).strip())
        row["block"] = cur
        out.append(row)
    return out


def issue(code: str, msg: str, no: int | None = None) -> dict:
    return {"code": code, "line": no, "msg": msg}


def quantitative(rows: list, lint: dict, inner_names=()) -> list:
    """台词层量化规则 → 违规清单 [{code, line, msg}]。

    line 是违规行的行号；整块的违规指到该块的第一条相关行，全文内心独白、全文音效没有行号。
    rows 是 scan 的输出；lint 是阈值，缺的键取 LINT_DEFAULTS；inner_names 是算「内心独白」的说话人。"""
    lint = {**LINT_DEFAULTS, **(lint or {})}
    inner_names = set(inner_names or ())
    warns = []

    def is_relay(r: dict) -> bool:                      # 代述行是台词：旁白的行长与连排不管它，「旁白多于说话」里算说话行
        return bool(r.get("relay"))

    for r in rows:
        if r["kind"] == "narrate" and not is_relay(r) and len(r["text"]) > lint["narr_max_len"]:
            warns.append(issue("narr_too_long", f"旁白 {len(r['text'])} 字，超过 {lint['narr_max_len']}：{r['text'][:30]}…", r["no"]))
    run = 0
    for r in rows:
        if r["kind"] in ("blank", "comment"):
            continue
        run = run + 1 if r["kind"] == "narrate" and not is_relay(r) else 0
        if run >= lint["narr_max_run"]:
            warns.append(issue("narr_run", f"旁白连着 {run} 行", r["no"]))
            run = 0

    def by_block(pred) -> dict:
        acc: dict = {}
        for r in rows:
            if pred(r):
                acc.setdefault(r["block"], []).append(r)
        return acc

    narr = by_block(lambda r: r["kind"] == "narrate" and not is_relay(r))
    says = by_block(lambda r: r["kind"] == "say" or is_relay(r))
    inners = by_block(lambda r: r["kind"] == "say" and r["who"] in inner_names)
    sfxs = by_block(lambda r: r["kind"] == "sfx")
    for bid in sorted(set(narr) | set(says), key=str):
        if len(narr.get(bid) or []) > len(says.get(bid) or []):
            warns.append(issue("narr_gt_say", f"块 {bid}：旁白 {len(narr.get(bid) or [])} 行多于说话 {len(says.get(bid) or [])} 行",
                               (narr[bid] or [{}])[0]["no"]))
    for bid, rs in inners.items():
        if len(rs) > lint["inner_max_per_block"]:
            warns.append(issue("inner_too_many", f"块 {bid}：内心独白 {len(rs)} 行，超过 {lint['inner_max_per_block']}", rs[0]["no"]))
    if sum(map(len, inners.values())) > lint["inner_max_total"]:
        warns.append(issue("inner_too_many", f"全文内心独白 {sum(map(len, inners.values()))} 行，超过 {lint['inner_max_total']}"))
    for bid, rs in sfxs.items():
        if len(rs) > lint["sfx_max_per_block"]:
            warns.append(issue("sfx_too_many", f"块 {bid}：音效 {len(rs)} 个，超过 {lint['sfx_max_per_block']}", rs[0]["no"]))
    if sum(map(len, sfxs.values())) > lint["sfx_max_total"]:
        warns.append(issue("sfx_too_many", f"全文音效 {sum(map(len, sfxs.values()))} 个，超过 {lint['sfx_max_total']}"))
    for r in rows:
        if r["kind"] == "sfx" and len(r["text"]) > lint["sfx_max_len"]:
            warns.append(issue("sfx_too_long", f"音效描述 {len(r['text'])} 字，超过 {lint['sfx_max_len']}：{r['text']}", r["no"]))
    return warns

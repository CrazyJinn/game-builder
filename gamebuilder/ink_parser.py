"""ink_parser — 台词.ink 方言 v4 的解析与舞台校验：纯标准库，不连图、不认项目根。

parse_ink / parse_ink_text  台词.ink（文件 / 文本）→ {"rows", "blocks", "llm_hints", "pos_overrides"}
                            external=同章别的节里、本文件的选择可以跳去的 stitch 名（拆分器从图上算好传进来）
branch_stitch / cond_stitch / rejoin_stitch / external_stitches
                            分支落点的 stitch 名怎么取（选择去向 br_… / 挂条件事件 cd_… / 汇流 …_rejoin）
_stage_lint                 舞台时序回放（撞槽覆盖换绘 / 双轨同框是 ERROR，其余 WARNING）
ensure_no_placeholders      split 门禁：含 llm: 占位的定稿拒绝拆分
方言规范：game-builder 的 .claude/skills/section-voice-publisher/references/ink方言规范.md（本模块是它的机器侧权威）。
skill 目录下的 ink_parser.py 是壳；工作区 Harness 的 ink-washer 直接 import 本模块做洗稿门禁，不再拷贝。

行型（parse_ink 的 row dict：op/who/text/kind/bed/options/scene_block_id）：say / narrate / transition（sfx:）/
bed_start / bed_end / label / choice / gate / divert / ending / cutscene；hide 只在 rows 里（不落图）。
解析失败抛 ValueError（带行号与原文）。
"""
from __future__ import annotations

import re
from pathlib import Path

SAY_DEFAULT_POS = "left"   # say 行立绘位兜底（单人块规则值；update 沿用存量时的兜底）


def _block_pos_map(script_rows_in_block: list) -> dict:
    """块内 say 行 who（按首次说话序）→ 立绘位（md 不写 pos，块级规则值即缺省值）：
    1 人 left（独白靠左，与对话框正文起始位一致）/ 2 人先说话者 left 后说话者 right（对话分侧）/
    ≥3 人按首话序 left/right/center（第 4+ 人兜底 center）。"""
    whos = []
    for m in script_rows_in_block:
        if m.get("op") == "say" and m.get("who") and m["who"] not in whos:
            whos.append(m["who"])
    if not whos:
        return {}
    if len(whos) == 1:
        seats = ["left"]
    elif len(whos) == 2:
        seats = ["left", "right"]
    else:
        seats = ["left", "right", "center"]
    return {w: (seats[i] if i < len(seats) else "center") for i, w in enumerate(whos)}


def _stage_lint(rows: list, pos_overrides: dict) -> list:
    """舞台时序回放校验（纯 ink 层，不连图；dry-run/真拆均先跑）。
    逐块重演 say 写槽 / hide 清槽 / 换块清场，与 build_actions 同一套座位算法
    （_block_pos_map + overrides），命中分级返回 issues：
    ERROR（raise 由调用方汇总）：撞槽覆盖换绘 / 双轨同框（DUAL_TRACK_PAIRS）；
    WARNING（进 report 提示，可能是刻意演出）：双人偏构图 / 三人满场 / 无效 hide。
    """
    issues = []
    rows_by_block = {}
    for r in rows:
        rows_by_block.setdefault(r.get("scene_block_id"), []).append(r)
    for bid, blk_rows in rows_by_block.items():
        pos_map = _block_pos_map(blk_rows)
        pos_map.update(pos_overrides.get(bid) or {})
        # 分支不可线性回放（choice 的各条去向、gate 分出去的支线、divert 之后的段落各自 hide 同一角色，
        # 串行演必有一个"无效"）——有分支的块跳过「无效 hide」检查，其余规则照报
        has_choice = any(r.get("op") in ("choice", "gate", "divert") for r in blk_rows)
        slots = {}  # {left|center|right: who}——块首空舞台
        for r in blk_rows:
            op = r.get("op")
            if op == "say":
                who = r.get("who") or ""
                pos = pos_map.get(who) or SAY_DEFAULT_POS
                if pos == "center":
                    issues.append({"block": bid, "who": who, "level": "WARNING", "rule": "center 停用",
                                   "detail": "双槽模型（2026-10-19 起）——stage 声明 left/right 轮替/对峙；"
                                             "确需三人同框时人工豁免本条"})
                prev = slots.get(pos)
                if prev and prev != who:
                    issues.append({"block": bid, "who": who, "level": "ERROR", "rule": "覆盖换绘",
                                   "detail": f"{pos} 槽仍挂着 {prev}（缺 hide 或座位声明冲突）"})
                slots[pos] = who
                for a, b in DUAL_TRACK_PAIRS:
                    if a in slots.values() and b in slots.values():
                        issues.append({"block": bid, "who": f"{a}/{b}", "level": "ERROR",
                                       "rule": "双轨同框", "detail": "同身体两张立绘同场——切换前补 hide"})
                if len(slots) == 2 and "center" in slots and not ({"left", "right"} <= set(slots)):
                    issues.append({"block": bid, "who": who, "level": "WARNING", "rule": "偏构图",
                                   "detail": f"双人场 {sorted(slots)}（缺 left/right 一侧）——检查座位声明"})
                if len(slots) >= 3:
                    issues.append({"block": bid, "who": who, "level": "WARNING", "rule": "三人满场",
                                   "detail": f"{sorted(slots.items())}——确认为刻意演出"})
            elif op == "hide":
                w = r.get("who") or ""
                if w not in slots.values() and not has_choice:
                    issues.append({"block": bid, "who": w, "level": "WARNING", "rule": "无效 hide",
                                   "detail": "该角色当前不在场（顺序错或重复 hide）"})
                slots = {k: v for k, v in slots.items() if v != w}
    return issues


# 场景块标记（knot）双格式：v2「=== <ascii_id> // <Scene 名>（<时段>）」（优先，行尾注释——标准 ink）
# + v1「=== <id> <Scene 名>（<时段>）」（空格分隔，存量 chapter00 中文 id 封存兼容；
#   哨兵 (?!//) 防 v1 把 // 后缀当 Scene 名）
_SCENE_RE = re.compile(r"^===\s+(\S+)(?:\s+//\s*|\s+(?!//))(.+?)\s*(?:（([^）]*)）)?\s*$")
_NARRATE_RE = re.compile(r"^旁白\s*:\s*(.+)$")
# 说话行不支持 [表情] 标注（演出层已与台词分离）：角色名排除 [ 与 ]，残留标注（陆择[微笑]:x）
# 因 group(1) 无法跨 [ 而整行不匹配 → 落入末尾 ValueError 显式拦截
_SAY_RE = re.compile(r"^([^:\[\]]+?)\s*:\s*(.+)$")
# 分支标记（= stitch）→ op=label；解析器不校验字符集（ASCII 是文档契约，存量中文零风险）
_STITCH_RE = re.compile(r"^=\s+(.+?)\s*$")
# v2 两行式结局·落点行：裸内容行 + 行尾 ending tag（官方 tag 挂内容行）；
# text=落点、kind=tag 段；判定必须先于 narrate/say（tag 冒号会被 _SAY_RE 吃）
_ENDING_LINE_RE = re.compile(r"^(.+?)\s*#\s*ending[:：]\s*(BE|TE|HE|NE)\s*$")
# ending 哨兵：行内含「# ending」但不匹配完整格式 → 显式报错（防 _SAY_RE 产垃圾 say 行）
_ENDING_HINT_RE = re.compile(r"#\s*ending")
# 裸收束行 -> END：不产行（线性节尾可加，消 inklecate loose ends 警告）
_BARE_END_RE = re.compile(r"^->\s*END\s*$")
# 选择行（* once-only / + sticky 均可，解析不区分）：连续行聚合一条 op=choice；正文是 {<条件>} 的是条件分流行，
# 连续行聚合一条 op=gate。选项正文 + 去向 + 可选 // 尾注（空白分隔的记号：ending:<kind> / next / choice:<ChoiceId>[<n>]）
_CHOICE_RE = re.compile(r"^[*+](\s|$)")
_CHOICE_OPT_RE = re.compile(r"^[*+]\s+(.+?)\s*->\s*(\S+)(?:\s*//\s*(.*?))?\s*$")
_GATE_RE = re.compile(r"^\{(.+?)\}$")
_TAIL_ENDING_RE = re.compile(r"^ending[:：](BE|TE|HE|NE)$")
# 条件字面量（与图上分支事件的 condition 同一套写法）：原子 choice:<ChoiceId>[<选项序>]，| 为或
_COND_ATOM_RE = re.compile(r"^choice:([A-Za-z0-9_]+)\[(\d+)\]$")
# 跳转行 -> <本文件 stitch 名> → op=divert
_DIVERT_RE = re.compile(r"^->\s*(\S+)$")
# 注释行（ink 中 # 是 tag 非注释，注释是 //）
_COMMENT_RE = re.compile(r"^//")
# ── 音频行型 v3（sfx 点状 / bed± 音床起止 / llm 占位）──
# sfx 点状音效：→ op=transition（图/投影/运行时语义不变，纯语法层）。含冒号，先于 _SAY_RE
_SFX_RE = re.compile(r"^sfx\s*[:：]\s*(.+)$")
# 立绘下台指令：→ op=hide（清 slots 中该角色槽——演出层，如双轨同身体角色切换/电话场景）
_HIDE_RE = re.compile(r"^hide\s*[:：]\s*(.+)$")
# 立绘位覆盖指令：pos: <角色名>=<left|center|right>——拆分期消费（覆盖块规则值），不产行不进图
_POS_RE = re.compile(r"^pos\s*[:：]\s*(.+?)\s*=\s*(left|center|right)\s*$")
# 舞台声明指令：stage: <角色名>=<位> (,<角色名>=<位>)*——pos: 的批量语法糖（块级，一处声明
# 全块座位表；展开进 pos_overrides 同容器，同角色后出现者胜）。推荐 left/right 双槽对峙，
# center 留给三人同框等特殊演出
_STAGE_RE = re.compile(r"^stage\s*[:：]\s*(.+)$")
_STAGE_ITEM_RE = re.compile(r"^(.+?)\s*=\s*(left|center|right)$")
# 同身体双轨角色对（两张立绘不得同框、互为顶替者）——lint ERROR 判定用。
# 章宿主变更时更新此处（chapter01 宿主=陈默，内心轨=陆择）
DUAL_TRACK_PAIRS = [("陈默", "陆择")]
# 音床起止对：id 限 [A-Za-z0-9_]+（配对/多床并行/嵌套）；起始行语义必填（AudioFly 生成提示语）
_BED_START_RE = re.compile(r"^bed\+\s+([A-Za-z0-9_]+)(?:\s*//\s*(.+))?$")
_BED_END_RE = re.compile(r"^bed-\s+([A-Za-z0-9_]+)$")
_BED_HINT_RE = re.compile(r"^bed[+-]")  # 哨兵：bed 行格式坏 → 定向报错（防落兜底笼统错误）
# LLM 占位：不产行不进图（split 门禁拒绝含占位定稿）；含冒号，必须先于 _SAY_RE
_LLM_RE = re.compile(r"^llm\s*[:：]\s*(.+)$")
# 过场记号行：cutscene: <video|comic|narration> // <拍 id>——展示方式非 normal 的拍（过场拍）在 ink 里的留位，本身不写内容
# （过场由过场流程另行生成）。→ op=cutscene，kind=展示方式、sub_id=拍 id、text 同为拍 id（行正文唯一载体，显示层读它）。
# 含冒号，必须先于 _SAY_RE；格式坏的（类型不在三种里、缺拍 id）由哨兵定向报错，防被当成说话人「cutscene」的说话行
CUTSCENE_TYPES = ("video", "comic", "narration")
_CUTSCENE_RE = re.compile(r"^cutscene\s*[:：]\s*(video|comic|narration)\s*//\s*([A-Za-z0-9]+)\s*$")
_CUTSCENE_HINT_RE = re.compile(r"^cutscene\s*[:：]")
# v3 废止探测（报错引导新语法，防静默丢行/丢声）：
# 环境音独立行（→ sfx:）与内嵌【环境音:…】（→ bed±）
_AMBIENT_RE = re.compile(r"^环境音\s*[:：]\s*(.+)$")
_INLINE_AMBIENT_RE = re.compile(r"【环境音[:：]([^】]+)】")


def parse_ink(path, external=None) -> dict:
    """解析 台词.ink 文件 → {"rows", "blocks", "llm_hints"}（薄壳，主体在 parse_ink_text）。"""
    return parse_ink_text(Path(path).read_text(encoding="utf-8"), external=external)


# ─── stitch 名（分支在 ink 里的落点怎么称呼；拼节器、拆分器、章合并工具共用这一份规则）───

def _id_tail(x) -> str:
    """id 末 6 位里的字母数字（stitch 名只许 ASCII 字母数字下划线）；取不到记作 0。"""
    return "".join(ch for ch in str(x or "")[-6:] if ch.isalnum()) or "0"


def branch_stitch(choice_id, rank: int) -> str:
    """选择去向事件的 stitch 名：br_<Choice id 末 6 位>_<选项序号>。选项序号 = 该 Choice 全部选项按 label
    字典序的 1 基序号（与图上 condition 里的 [<n>] 同一口径），不随呈现顺序、不随有没有稿变。"""
    return f"br_{_id_tail(choice_id)}_{int(rank)}"


def _id_chars(x) -> str:
    """id 全串里的 ASCII 字母数字（stitch 名只许 ASCII 字母数字下划线）；取不到记作 0。"""
    return "".join(ch for ch in str(x or "") if ch.isascii() and ch.isalnum()) or "0"


def cond_stitch(event_id) -> str:
    """挂条件事件（不是选择去向）自己的 stitch 名：cd_<事件 id>（全串，不截尾）。事件 id 的低位常是 0——同一天的
    两场戏末 6 位可以都是 000000，截尾的话标签在一个节里就撞了。"""
    return f"cd_{_id_chars(event_id)}"


def rejoin_stitch(group: str) -> str:
    """一组分支的汇流标签：<组名>_rejoin（各条分支末尾跳到这里，之后是几条线共同的内容）。"""
    return f"{group}_rejoin"


def external_stitches(option_rows) -> set:
    """别的节里的选择去向 stitch 名——拆分期放行用。option_rows = 本节成员事件呈现的每个选择的**全套**选项
    [{choice_id, label}]（去向在不在本节都要给全，序号才对）。"""
    by: dict[str, list] = {}
    for o in option_rows or ():
        by.setdefault(str((o or {}).get("choice_id") or ""), []).append(str((o or {}).get("label") or ""))
    return {branch_stitch(cid, rank) for cid, labels in by.items() for rank, _ in enumerate(sorted(labels), 1)}


def _parse_tail(tail: str, line_no: int, raw: str) -> dict:
    """选择行 // 尾注 → {"kind": 结局类型|None, "next": 是否接下一章, "cond": 条件原子|None}。
    记号空白分隔、顺序随意，各至多一个；认不出的记号报错（防静默丢掉去向语义）。"""
    out = {"kind": None, "next": False, "cond": None}
    if not tail or not tail.strip():
        return out
    for tok in re.sub(r"ending[:：]\s+", "ending:", tail.strip()).split():
        m = _TAIL_ENDING_RE.match(tok)
        if m:
            if out["kind"] is not None:
                raise ValueError(f"台词.ink 第 {line_no} 行选项尾注写了两个 ending：{raw!r}")
            out["kind"] = m.group(1)
        elif tok == "next":
            if out["next"]:
                raise ValueError(f"台词.ink 第 {line_no} 行选项尾注写了两个 next：{raw!r}")
            out["next"] = True
        elif _COND_ATOM_RE.match(tok):
            if out["cond"] is not None:
                raise ValueError(f"台词.ink 第 {line_no} 行选项尾注写了两个 choice: 条件：{raw!r}")
            out["cond"] = tok
        else:
            raise ValueError(
                f"台词.ink 第 {line_no} 行选项尾注认不出：{tok!r}（{raw!r}）"
                "（尾注只能是 ending: <BE|TE|HE|NE>、next、choice:<ChoiceId>[<选项序>]，空白分隔）")
    return out


def _check_cond(cond: str, line_no: int, raw: str) -> str:
    """条件分流行的条件：原子 choice:<ChoiceId>[<选项序>]，| 为或；返回去掉多余空白的条件字面量。"""
    atoms = [a.strip() for a in cond.split("|")]
    bad = [a for a in atoms if not _COND_ATOM_RE.match(a)]
    if bad:
        raise ValueError(
            f"台词.ink 第 {line_no} 行条件分流行的条件写错：{cond!r}（{raw!r}）"
            "（应为 {choice:<ChoiceId>[<选项序>]}，几个条件用 | 连接表示或）")
    return "|".join(atoms)


def _resolve_choice_target(dest: str, kind_tag, next_flag: bool, stitch_names: set, block_ids: set,
                           external: set, line_no: int, raw: str, gate: bool = False) -> dict:
    """选项去向 → option 目标字段（与章 JSON schema choiceOption 对齐）：
    END+ending 注释 → {leads_to_ending, kind}；END+next → {next: True}；本文件或同章别的节的 stitch 名 → {to}；
    场景块 id → {scene}。条件分流行的去向只能是 stitch 名或场景块 id。
    消歧规则：目标名同时命中 stitch 与块 id → 报错（改名其一）；均未命中 → 报错。
    """
    if dest == "END":
        if gate:
            raise ValueError(f"台词.ink 第 {line_no} 行条件分流行的去向写成了 END：{raw!r}"
                             "（分流行后面紧跟的无条件跳转负责兜底，全假时落到下一行）")
        if kind_tag and next_flag:
            raise ValueError(f"台词.ink 第 {line_no} 行选项尾注 ending 与 next 不能同时写：{raw!r}")
        if kind_tag:
            return {"leads_to_ending": True, "kind": kind_tag}
        if next_flag:
            return {"next": True}
        raise ValueError(
            f"台词.ink 第 {line_no} 行选项 -> END 缺 ending 注释：{raw!r}"
            "（直达结局须写 -> END // ending: <BE|TE|HE|NE>；接到下一章写 -> END // next；"
            "普通跳转去向用 stitch 名/场景块 id）")
    if next_flag:
        raise ValueError(f"台词.ink 第 {line_no} 行尾注 next 只能与 -> END 搭配（它表示这一支接到下一章）：{raw!r}")
    if kind_tag:
        raise ValueError(f"台词.ink 第 {line_no} 行尾注 ending 只能与 -> END 搭配（结局没有落点，靠这个记号直达）：{raw!r}")
    if dest in stitch_names and dest in block_ids:
        raise ValueError(f"台词.ink 第 {line_no} 行选项去向 {dest!r} 同名 stitch 与场景块，无法消歧——改名其一：{raw!r}")
    if dest in stitch_names:
        return {"to": dest}
    if dest in block_ids:
        return {"scene": dest}
    if dest in external:
        return {"to": dest}
    where = "既非本文件的 stitch 也非场景块 id" if gate else "既非本文件（及同章别的节）的 stitch 也非场景块 id"
    raise ValueError(f"台词.ink 第 {line_no} 行选项去向 {dest!r} {where}：{raw!r}")


def parse_ink_text(text: str, external=None) -> dict:
    """解析 台词.ink 文本（方言 v4，标准合法 ink）→
    {"rows": [...], "blocks": [{block, scene_name}, ...], "llm_hints": [(行号, 提示语), ...]}。

    行 dict：op/who/text/kind/bed/options/scene_block_id。演出层（立绘选择）不在拆分期——
    由配音判断期选绘建 LineAudio-[:uses]->StandingIllustration 边。
    external：同章别的节里、本文件的选择行可以跳去的 stitch 名（拆分器从图上算好传进来；不传则只认本文件的）。
    判定次序（防线，顺序敏感）：空行 → // 注释 → */+ 选择行（收集进 pending，随下一个
    产行 flush 为 op=choice；正文是 {条件} 的 flush 为 op=gate）→ === 场景块（双格式，先于 =）→ 首块前内容行报错 →
    行首 # 报错 → 行首 ->（裸 END 跳过 / -> <stitch> 是 op=divert / 其余报错）→ ending 落点行（先于 narrate/say）→
    内嵌【环境音:】哨兵（v3 废止，通杀旁白/说话行）→ 旁白 → 环境音独立行（v3 废止报错）
    → 过场记号行（cutscene: → op=cutscene）→ sfx:（点状→transition）→ hide:（立绘下台→op=hide）→ bed+ / bed-（音床起止 +
    配对状态机）→ llm:（占位不产行）→ bed 哨兵（格式坏定向报错）→ = 分支（label）
    → 说话行 → 兜底。sfx:/llm:/hide: 含冒号，**必须先于 _SAY_RE**（否则被吃成
    who）。解析失败抛 ValueError（带行号与原文）。
    """
    external = set(external or ())
    rows, blocks, llm_hints = [], [], []
    open_beds = {}  # bed id -> (起始行号, scene_block_id)；配对状态机（多床并行/嵌套天然支持）
    cur_block = None
    pending_choices = []  # 选择行与条件分流行；遇产行按连续同类 flush 为 op=choice / op=gate
    pos_overrides = {}    # {block_id: {who: pos}}——pos: 指令行收集（拆分期消费）
    # 预扫：去向目标集合（选择可指向后文 stitch/场景块——sec00 即如此，须先收集再判定）
    lines = text.splitlines()
    stitch_names = set()
    block_ids = set()
    for raw in lines:
        s = raw.strip()
        if s.startswith("==="):
            m = _SCENE_RE.match(s)
            if m:
                block_ids.add(m.group(1))
        else:
            m = _STITCH_RE.match(s)
            if m:
                stitch_names.add(m.group(1).strip())

    def _flush_choices():
        i = 0
        while i < len(pending_choices):          # 连续的选择行归一条 choice、连续的分流行归一条 gate，保持先后
            gate = pending_choices[i]["gate"]
            group = []
            while i < len(pending_choices) and pending_choices[i]["gate"] == gate:
                group.append(pending_choices[i])
                i += 1
            opts = []
            for p in group:
                target = _resolve_choice_target(p["dest"], p["tail"]["kind"], p["tail"]["next"], stitch_names,
                                                block_ids, external, p["ln"], lines[p["ln"] - 1], gate=gate)
                if gate:
                    opts.append({"cond": p["cond"], **target})
                else:
                    opts.append({"label": p["label"], **({"cond": p["tail"]["cond"]} if p["tail"]["cond"] else {}),
                                 **target})
            rows.append({"op": "gate" if gate else "choice", "options": opts, "scene_block_id": cur_block})
        pending_choices.clear()

    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or _COMMENT_RE.match(line):
            continue  # 空行 / // 注释
        if _CHOICE_RE.match(line):
            m = _CHOICE_OPT_RE.match(line)
            if not m:
                raise ValueError(f"台词.ink 第 {n} 行选项格式错误：{raw!r}"
                                 "（应为 * <选项文本> -> <去向>；直达结局写 -> END // ending: <BE|TE|HE|NE>；"
                                 "条件分流写 * {<条件>} -> <stitch 名>）")
            if cur_block is None:
                raise ValueError(f"台词.ink 第 {n} 行选择出现在首个场景块标记之前：{raw!r}")
            label, dest, tail = m.group(1).strip(), m.group(2), _parse_tail(m.group(3) or "", n, raw)
            g = _GATE_RE.match(label)
            if g:
                pending_choices.append({"ln": n, "gate": True, "cond": _check_cond(g.group(1), n, raw),
                                        "dest": dest, "tail": tail})
            else:
                pending_choices.append({"ln": n, "gate": False, "label": label, "dest": dest, "tail": tail})
            continue
        _flush_choices()  # 选择块到此为止：choice 行就位后再处理当前行（保序）
        if line.startswith("==="):
            m = _SCENE_RE.match(line)
            if not m:
                raise ValueError(f"台词.ink 第 {n} 行场景块标记格式错误：{raw!r}"
                                 "（应为 === <scene_block_id> // <Scene 名>（<时段>）；"
                                 "存量 v1 行式 === <id> <Scene 名>（<时段>）兼容）")
            cur_block = m.group(1)
            blocks.append({"block": cur_block, "scene_name": m.group(2).strip()})
            continue
        if cur_block is None:
            raise ValueError(f"台词.ink 第 {n} 行出现在首个场景块标记之前：{raw!r}")
        if line.startswith("#"):
            raise ValueError(f"台词.ink 第 {n} 行以 # 开头（tag 非行首语法，仅结局落点行行尾支持）：{raw!r}")
        if line.startswith("->"):
            if _BARE_END_RE.match(line):
                continue  # 裸 -> END：纯收束行，不产行（线性节尾消 loose ends）
            m = _DIVERT_RE.match(line)
            if m and m.group(1) in stitch_names:
                rows.append({"op": "divert", "to": m.group(1), "text": m.group(1), "scene_block_id": cur_block})
                continue
            what = f"跳转行的去向 {m.group(1)!r} 不是本文件的 stitch 名" if m else "跳转行格式错误"
            raise ValueError(f"台词.ink 第 {n} 行{what}：{raw!r}"
                             "（行首 -> 后面只能是 END 或本文件里定义过的 stitch 名，单独成行；"
                             "v1 单行式 -> END # ending: 已废止——结局改两行式："
                             "<落点一句话> # ending: <BE|TE|HE|NE> 内容行 + 单独一行 -> END）")
        if _ENDING_HINT_RE.search(line):
            m = _ENDING_LINE_RE.match(line)
            if not m:
                raise ValueError(f"台词.ink 第 {n} 行结局落点行格式错误：{raw!r}"
                                 "（应为 <落点一句话> # ending: <BE|TE|HE|NE>）")
            rows.append({"op": "ending", "kind": m.group(2), "text": m.group(1).strip(),
                         "scene_block_id": cur_block})
            continue
        if _INLINE_AMBIENT_RE.search(line):
            raise ValueError(f"台词.ink 第 {n} 行内嵌环境音标注已废止（方言 v3）：{raw!r}"
                             "——区间声景改用 bed+ <id> // <语义> … bed- <id>，"
                             "点状音效改用 sfx: <语义>")
        m = _NARRATE_RE.match(line)
        if m:
            rows.append({"op": "narrate", "text": m.group(1).strip(),
                         "scene_block_id": cur_block})
            continue
        if _AMBIENT_RE.match(line):
            raise ValueError(f"台词.ink 第 {n} 行独立环境音行已废止（方言 v3）：{raw!r}"
                             "——点状音效改 sfx: <语义>，区间音床改 bed+ <id> // <语义> … bed- <id>")
        if _CUTSCENE_HINT_RE.match(line):
            m = _CUTSCENE_RE.match(line)
            if not m:
                raise ValueError(f"台词.ink 第 {n} 行过场记号格式错误：{raw!r}"
                                 "（应为 cutscene: <video|comic|narration> // <拍 id>，单独一行）")
            rows.append({"op": "cutscene", "kind": m.group(1), "sub_id": m.group(2), "text": m.group(2),
                         "scene_block_id": cur_block})
            continue
        m = _SFX_RE.match(line)
        if m:
            rows.append({"op": "transition", "text": m.group(1).strip(),
                         "scene_block_id": cur_block})
            continue
        m = _HIDE_RE.match(line)
        if m:
            rows.append({"op": "hide", "who": m.group(1).strip(),
                         "scene_block_id": cur_block})
            continue
        m = _POS_RE.match(line)
        if m:
            if cur_block is None:
                raise ValueError(f"台词.ink 第 {n} 行 pos 指令出现在首个场景块标记之前：{raw!r}")
            pos_overrides.setdefault(cur_block, {})[m.group(1).strip()] = m.group(2)
            continue  # 拆分期消费（覆盖块规则 pos），不产行不进图
        m = _STAGE_RE.match(line)
        if m:
            if cur_block is None:
                raise ValueError(f"台词.ink 第 {n} 行 stage 声明出现在首个场景块标记之前：{raw!r}")
            for item in re.split(r"[，,\s]+", m.group(1).strip()):
                if not item:
                    continue
                mi = _STAGE_ITEM_RE.match(item)
                if not mi:
                    raise ValueError(f"台词.ink 第 {n} 行 stage 声明项格式错误：{item!r}"
                                     "（应为 stage: <角色名>=<left|center|right>（多项以空格/逗号分隔））")
                pos_overrides.setdefault(cur_block, {})[mi.group(1).strip()] = mi.group(2)
            continue  # 拆分期展开为块级 pos 覆盖，不产行不进图
        m = _BED_START_RE.match(line)
        if m:
            if not m.group(2):
                raise ValueError(f"台词.ink 第 {n} 行 bed+ 缺语义（AudioFly 生成提示语必填）：{raw!r}"
                                 "（应为 bed+ <id> // <语义>）")
            bid = m.group(1)
            if bid in open_beds:
                raise ValueError(f"台词.ink 第 {n} 行音床 {bid} 重复起始"
                                 f"（第 {open_beds[bid][0]} 行已起始且未闭合）")
            open_beds[bid] = (n, cur_block)
            rows.append({"op": "bed_start", "bed": bid, "text": m.group(2).strip(),
                         "scene_block_id": cur_block})
            continue
        m = _BED_END_RE.match(line)
        if m:
            bid = m.group(1)
            if bid not in open_beds:
                raise ValueError(f"台词.ink 第 {n} 行 bed- {bid} 无对应未闭合的 bed+")
            s_ln, s_blk = open_beds.pop(bid)
            if s_blk != cur_block:
                raise ValueError(f"台词.ink 第 {n} 行 bed- {bid} 跨场景块"
                                 f"（bed+ 在第 {s_ln} 行·块 {s_blk}，bed- 在块 {cur_block}）"
                                 "——运行时换段即停床，起止必须在同一场景块内")
            rows.append({"op": "bed_end", "bed": bid, "scene_block_id": cur_block})
            continue
        m = _LLM_RE.match(line)
        if m:
            llm_hints.append((n, m.group(1).strip()))
            continue  # 占位不产行不进图（split 门禁拒绝含占位定稿）
        if _BED_HINT_RE.match(line):
            raise ValueError(f"台词.ink 第 {n} 行音床行格式错误：{raw!r}"
                             "（应为 bed+ <id> // <语义> 或 bed- <id>，id 限 ASCII 字母数字下划线）")
        m = _STITCH_RE.match(line)
        if m:
            rows.append({"op": "label", "text": m.group(1).strip(),
                         "scene_block_id": cur_block})
            continue
        m = _SAY_RE.match(line)
        if m:
            rows.append({"op": "say", "who": m.group(1).strip(),
                         "text": m.group(2).strip(), "scene_block_id": cur_block})
            continue
        raise ValueError(f"台词.ink 第 {n} 行无法解析：{raw!r}"
                         "（方言规范见 section-voice-publisher references/ink方言规范.md）")
    _flush_choices()
    if not blocks:
        raise ValueError("台词.ink 缺场景块标记行（=== <scene_block_id> // <Scene 名>（<时段>））")
    if open_beds:
        raise ValueError("台词.ink 有未闭合音床：" +
                         "、".join(f"{bid}（第 {ln} 行）" for bid, (ln, _) in open_beds.items()))
    return {"rows": rows, "blocks": blocks, "llm_hints": llm_hints,
            "pos_overrides": pos_overrides}


def ensure_no_placeholders(parsed: dict) -> None:
    """split 门禁：含 llm: 占位的定稿拒绝拆分进图（占位不产行，静默拆分会丢内容）。
    先由 chapter-dialoguer 填充模式扩写占位，再拆分。"""
    hints = parsed.get("llm_hints") or []
    if hints:
        where = "、".join(f"第 {ln} 行" for ln, _ in hints)
        raise ValueError(f"台词.ink 含 {len(hints)} 处 llm: 占位（{where}）——"
                         "先由 chapter-dialoguer 填充模式扩写占位，再拆分进图")

"""选绘（say 行 → StandingIllustration）候选池生成与建边应用。

section-voice-publisher 配音判断期的选绘两步（3b 之前的候选、3b 之后的应用）：
  candidates  查图产候选池 JSON（每 (scene_block, who) 的可选立绘 + 兜底 IllusDesign 决策）
  apply       读 tasks JSON 的 stand 字段 → 新变体兜底建 + uses 边幂等替换

设计约束（00_init/Schema/剧情/边.md uses 边）：
  - 选绘范围 ⊇ 配音挑行：say 且 status∈{0,-1}，另含 status∈{10,11} 且无 uses 边的
    补选绘行（先配音、角色着装链后建的时序坑，或 hexid 迁移清边后的存量已批行，
    链就绪后回头补选绘；配音挑行 voice_bundler.collect_graph_tasks 仍只认 {0,-1}，
    两范围自此不再相同。11 且无 uses 的纳入 = 计划 A′-4 预案（2026-12-03 启用）：
    apply 只建边不动行 status，已批音频免重审；有 uses 边的 11 行仍不纳入——
    重选须经显式驳回）
  - 每句 say 行都显式建 uses 边（sync=false）；apply 先全量校验后单事务写，任一项不合法即
    整体拒绝（不写图）——LLM 漏判可补 tasks 后重跑，无图副作用
  - **uses 的目标 = 这句台词期间角色所处的姿态**（2026-12-03 用户裁定，立绘换成视频之后）：运行时
    换了目标才播立绘视频、没换就保持。所以选绘主动避开「挨得近的台词重播同一段」，运行时的
    「同键保持」只做兜底。由此多出两条写图前的校验：
    **冷却**——同一角色在同一个场景块区间内，一个 stand 用过之后要隔 COOLDOWN 句别的 stand 才能
    再用；违规必须由该行显式声明（tasks 里的 "repeat_ok": true），否则整批拒绝
    **额度**——每套着装的表情变体（不含锚点）数有上限，按角色 priority 分档（VARIANT_CAP）；
    建新变体超过上限即拒绝
  - 贴切与否按 vibe 的语义判（规则在 SKILL.md 3b，不由本脚本执行）：candidates 给每个候选带 vibe，
    缺 vibe 的候选记 warning
  - **Event 驱动化**：候选池与 apply 共用同一 IllusDesign 解析——
    `Section→includes→Event→refines→SubEvent→anchored_at→Scene(块名)` 的事件 `→appears_as→IllusDesign`
    直读，零推理；多个终点按 id 字典序取首并记 warning，重跑稳定。原 depicts/wears/
    has_costume 三路推演已随边删除废止
  - **形象版本判定已物化到写边时**（appears_as 建边/回填时按事件时间 vs
    DesignSheet.active_from 选版）——读路径零过滤，_effective_ds 仅作 LLM 对齐展示

CLI:
  python portrait_binder.py candidates --section <sec_id> [-o out.json]
  python portrait_binder.py apply --section <sec_id> --tasks <tasks.json> [--report out.json]
退码：0 成功 / 1 前置校验或 tasks 不合法 / 2 参数错。
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # 同目录：script_splitter
from script_splitter import _q, _run_cypher, _run_cypher_multi  # noqa: E402
from snowflake_base62 import SnowflakeGenerator  # noqa: E402

_GEN = SnowflakeGenerator()

# IllusDesign 解析来源标签（Event 驱动化后单路直读）
_SOURCE = "appears_as"

_POS_CACHE = {}   # section_id → 叙事位置 int 或 None
_EFF_CACHE = {}   # (section_id, who) → 生效 DesignSheet dict 或 None

# ── 冷却与额度（2026-12-03 用户裁定）────────────────────────
COOLDOWN = 2               # 同一角色在同一个场景块区间内，一个 stand 用过之后要隔几句别的 stand 才能再用
REPEAT_FLAG = "repeat_ok"  # tasks 行上显式声明「知道会重复、仍然这么选」的字段
VARIANT_CAP = {"P0": 15, "P1": 10, "P2": 7, "P3": 2, "P4": 1, "P5": 0}   # 每套着装表情变体上限（不含锚点）；P0 15 与 P1 10 / P2 7 为用户裁定
CAP_UNRATED = "P2"         # 未评级 / priority 不认识的角色按这一档；表以 00_init/Schema/角色美术/Character.md 为准
ROWS_LIMIT = 5000          # section_rows 的 LIMIT：取满即报错——截断的行会让冷却静默失效


# ── 公共查询 ─────────────────────────────────────────────────

def fetch_section_head(section_id: str) -> dict:
    """Section 头信息（sec.status≠11 raise）。Section.scene_blocks 已废止——块 id=scene_id，块→场景解析走 id 直连（resolve_illus scn.id join）。"""
    rows = _run_cypher(
        "MATCH (sec:Section {id:'" + section_id + "'}) "
        "RETURN sec.status AS st LIMIT 1"
    )
    if not rows:
        raise ValueError(f"Section {section_id} 不存在")
    st = rows[0]["st"]
    if st != 11:
        raise ValueError(f"Section.status={st}（须 11 定稿已确认才能选绘）")
    return {"section_id": section_id}


def judgeable_lines(section_id: str) -> list:
    """待判 say 行（选绘范围 = 配音挑行 ∪ 补选绘行）：say ∧ (status∈{0,-1}
    ∨ (status=10 ∧ 无 uses 边) ∨ (status=11 ∧ 无 uses 边))，按 produces.order。
    补选绘行 = 已配音但选绘期候选池空没建成 uses 边（先配音、着装链后建，或 hexid
    迁移清边后的存量已批行），链就绪后由此补——2026-12-03 起 11 且无 uses 的已批行
    也纳入（计划 A′-4 预案），apply 只建边不动行 status，已批音频免重审。"""
    return _run_cypher(
        "MATCH (sec:Section {id:'" + section_id + "'})-[p:produces]->(l:LineAudio) "
        # 不写 IN [0, -1]：Cypher 硬约束 13（Memgraph 对 IN + 负数列表 parse 崩）
        "WHERE l.op = 'say' AND (l.status = 0 OR l.status = -1 "
        "OR ((l.status = 10 OR l.status = 11) AND NOT (l)-[:uses]->())) "
        "OPTIONAL MATCH (l)-[:uses]->(st:StandingIllustration) "
        "RETURN l.id AS node_id, l.who AS who, l.scene_block_id AS block, l.text AS text, "
        "l.status AS status, st.id AS current_stand ORDER BY p.order"
    )


def _section_pos(section_id: str):
    """Section 叙事位置 = 节成员事件的最早 start_time（与 DesignSheet.active_from 同为
    datetime 字符串，直接字符串序比较）；节无成员或缺 Chapter → None（降级不过滤）。"""
    if section_id not in _POS_CACHE:
        rows = _run_cypher(
            "MATCH (sec:Section {id:" + _q(section_id) + "})<-[:has_section]-(ch:Chapter) "
            "OPTIONAL MATCH (sec)-[:includes]->(e:Event) "
            "RETURN min(e.start_time) AS anchor LIMIT 1"
        )
        _POS_CACHE[section_id] = (rows[0].get("anchor")
                                  if rows and rows[0].get("anchor") else None)
    return _POS_CACHE[section_id]


def _effective_ds(section_id: str, who: str, warnings: list):
    """该 (节, 角色) 生效的 DesignSheet 版本 → {"id","notes"} 或 None。

    形象版本时间线（DesignSheet 版本链，如剪发前后）：取 active_from 为空（首版）或
    ≤本节叙事位置的最新版本；并列（同 active_from）按 id 字典序取首 + warning；全部
    active_from 在未来（病态）→ 最早版兜底 + warning。None = 不过滤（无定位/无 DS，
    单版本角色常态——行为与旧版一致）。
    """
    key = (section_id, who)
    if key in _EFF_CACHE:
        return _EFF_CACHE[key]
    eff = None
    pos = _section_pos(section_id)
    if pos is None:
        warnings.append(f"{section_id}：节无成员事件或缺 Chapter，形象版本时间线过滤跳过（旧行为）")
    else:
        _base = ("MATCH (c:Character {name:" + _q(who) + "})-[:has_appearance]->()"
                 "-[:produces]->(ds:DesignSheet) ")
        rows = _run_cypher(
            _base + "WHERE ds.active_from IS NULL OR ds.active_from <= " + _q(pos) + " "
            "WITH coalesce(ds.active_from, '') AS af, ds ORDER BY af DESC, ds.id ASC "
            "WITH af, collect({id: ds.id, notes: ds.delta_notes}) AS cands "
            "ORDER BY af DESC LIMIT 1 RETURN cands"
        )
        if not rows:  # 病态兜底：全部版本 active_from 在未来 → 取最早版
            rows = _run_cypher(
                _base + "WITH coalesce(ds.active_from, '') AS af, ds ORDER BY af ASC, ds.id ASC "
                "WITH af, collect({id: ds.id, notes: ds.delta_notes}) AS cands "
                "ORDER BY af ASC LIMIT 1 RETURN cands"
            )
            if rows:
                warnings.append(f"{who}：本节叙事位置早于全部设计图版本的 active_from，取最早版兜底")
        if rows:
            cands = rows[0]["cands"]
            ids = sorted(c["id"] for c in cands)
            if len(ids) > 1:
                warnings.append(f"{who}：生效点并列多个设计图版本（{ids}），按 id 字典序取首 {ids[0]}")
            eff = next(c for c in cands if c["id"] == ids[0])
    _EFF_CACHE[key] = eff
    return eff


def resolve_illus(section_id: str, scene_id: str, who: str, warnings: list) -> tuple:
    """该 (scene, who) 的着装 IllusDesign 决策 → (illus_id, source)。

    SubEvent 细化层：`Section→includes→Event→refines→SubEvent→anchored_at→Scene`
    的演出段 `→appears_as→IllusDesign` 直读（经 outfit_for←has_costume 限定到该 Character），
    零推理——形象版本判定在写 appears_as 边时已物化，读路径不做 active_from 过滤。
    多个终点按 id 字典序取首（决定性），记 warning；全空 → ("", "")。
    scene_id 为块 id（LineAudio.scene_block_id，id 直连无 name join）；
    为空（不命中图 Scene）时退化为「节内该角色全部 sub 的 appears_as」。

    控制者穿透：who 自身在该块无 appears_as 授权、且 who 有
    `(who)-[:relation {type:'控制', illus}]->(host)` 出边时，直接取边上的 illus——
    穿越者内心独白镜头配穿越者本体立绘（边属性 illus = 本体造型锚，即穿越时刻的造型）。
    """
    def _resolve(who_name: str) -> list:
        anchor_hop = ("MATCH (sub)-[:anchored_at]->(:Scene {id:" + _q(scene_id) + "}) "
                      if scene_id else "")
        rows = _run_cypher(
            "MATCH (sec:Section {id:" + _q(section_id) + "})-[:includes]->(e:Event) "
            "MATCH (e)-[:refines]->(sub:SubEvent) " + anchor_hop +
            "OPTIONAL MATCH (c0:Character {name:" + _q(who_name) + "})-[:involved]->(e) "
            "OPTIONAL MATCH (sub)-[:appears_as]->(il:IllusDesign)"
            "<-[:outfit_for]-(:CostumeStyle)<-[:has_costume]-(c0) "
            "RETURN DISTINCT il.id AS illus_id"
        )
        return sorted({r["illus_id"] for r in rows if r.get("illus_id")})

    vals = _resolve(who)
    if not vals:
        anchors = _run_cypher(
            "MATCH (:Character {name:" + _q(who) + "})"
            "-[r:relation {type:'控制'}]->() WHERE r.illus IS NOT NULL "
            "RETURN r.illus AS illus LIMIT 2"
        )
        for arow in anchors:
            warnings.append(f"{scene_id}/{who}：本块无 appears_as 授权，"
                            f"经 relation{{type:'控制'}} 取本体造型锚 {arow['illus']}")
            vals = [arow["illus"]]
            break
    if scene_id and not vals:
        warnings.append(f"{scene_id}：本节 sub 无 anchored_at 命中此 Scene"
                        f"（块 id 与图 Scene 不符，或未归组/未细化）——请核对 ink 块标记 id 是否为 scene_id"
                        f"及 event-stager/scene-designer 归组")
    if len(vals) > 1:
        warnings.append(f"{scene_id}/{who}：appears_as 命中多个 IllusDesign（{vals}），"
                        f"按 id 字典序取首 {vals[0]}")
    if vals:
        return vals[0], _SOURCE
    return "", ""


def stands_of_illus(illus_id: str) -> list:
    """该 IllusDesign 的全部变体（含未出图——LLM 可选；新变体建到 status=0 即止，只提需求，出图由 char-design 推进）。"""
    return _run_cypher(
        "MATCH (:IllusDesign {id:" + _q(illus_id) + "})-[:expands_to]->(st:StandingIllustration) "
        "RETURN st.id AS id, st.variant_label AS variant_label, st.status AS status, "
        "st.vibe AS vibe, coalesce(st.static, 0) AS is_anchor ORDER BY variant_label"
    )



# ── 冷却与额度 ───────────────────────────────────────────────

def cap_of(priority) -> int:
    """角色 priority → 每套着装表情变体上限。None / 未评级 / 表里没有的值一律按 CAP_UNRATED。"""
    return VARIANT_CAP[priority if priority in VARIANT_CAP else CAP_UNRATED]


def char_priority(who: str, warnings: list):
    """角色 priority（按名字直查——本模块里 who 一律是 Character 名；控制者穿透时额度也按 who 本人的档位算）。
    查不到节点、或节点没有 priority → None（调用方按 CAP_UNRATED 处理）。"""
    rows = _run_cypher(
        "MATCH (c:Character {name:" + _q(who) + "}) RETURN c.priority AS priority LIMIT 2"
    )
    vals = sorted({r["priority"] for r in rows if r.get("priority")})
    if len(vals) > 1:
        warnings.append(f"{who}：同名 Character 的 priority 不一致（{vals}），按字典序取首 {vals[0]}")
    return vals[0] if vals else None


def quota_of(illus_id: str, who: str, warnings: list) -> dict:
    """某个 (着装, 角色) 的变体额度与冷却适用性 → {priority, cap, used, pool, budget_left, cooldown_applies}
      pool          这套着装下的全部立绘（含锚点，任何 status）
      used          其中的表情变体（不含锚点，任何 status——作废待重做的也占着位置）
      budget_left   cap - used（存量超额时显示截到 0，额度校验按原值）
      cooldown_applies  冷却是否约束这个角色：池子凑得出「X Y Z X」（pool > COOLDOWN+1）或还有额度可提新变体，
                        才算有得选；两者都不满足（P3 / P4 的小池子）时豁免——反正避不开，不要求逐句声明
    没有着装（illus_id 空）→ 一律 0、不约束。"""
    if not illus_id:
        return {"priority": None, "cap": 0, "used": 0, "pool": 0, "budget_left": 0, "cooldown_applies": False}
    priority = char_priority(who, warnings)
    cap = cap_of(priority)
    stands = stands_of_illus(illus_id)
    used = sum(1 for s in stands if not int(s.get("is_anchor") or 0))
    left = cap - used
    return {"priority": priority if priority in VARIANT_CAP else CAP_UNRATED, "cap": cap, "used": used,
            "pool": len(stands), "budget_left": max(0, left),
            "cooldown_applies": bool(len(stands) > COOLDOWN + 1 or left > 0)}


def section_rows(section_id: str, warnings: list) -> list:
    """本节全部图行（任何 op）按 produces.order →
    [{node_id, op, who, block, text, ord, stand_id, label}]（stand_id / label 来自现有的 uses 边）。
    冷却要看「同角色在本块里前后用了什么」，所以取整节的行而不只是待判行；区间边界要看旁白等非 say 行的
    块 id 变化。一行挂了多条 uses（存量重复边）只留第一条并记 warning。"""
    rows = _run_cypher(
        "MATCH (sec:Section {id:" + _q(section_id) + "})-[p:produces]->(l:LineAudio) "
        "OPTIONAL MATCH (l)-[:uses]->(st:StandingIllustration) "
        "RETURN l.id AS node_id, l.op AS op, l.who AS who, l.scene_block_id AS block, l.text AS text, "
        "p.order AS ord, st.id AS stand_id, st.variant_label AS label "
        "ORDER BY ord LIMIT " + str(ROWS_LIMIT)
    )
    if len(rows) >= ROWS_LIMIT:
        raise RuntimeError(f"Section {section_id} 的图行达到 {ROWS_LIMIT} 条上限——冷却检查需要整节的行，"
                           f"拒绝在可能被截断的数据上判断")
    out, seen = [], set()
    for r in rows:
        nid = r.get("node_id")
        if nid in seen:
            warnings.append(f"行 {nid} 挂了多条 uses 边，冷却检查只按第一条算（忽略 {r.get('stand_id')}）")
            continue
        seen.add(nid)
        out.append(r)
    return out


def split_intervals(rows: list) -> int:
    """给每行标区间号（原地写 row["interval"]），返回区间数。纯函数。
    区间 = 舞台上连续的一段：
      - 任何一行的块 id 变了就开新区间——包括中间只夹着旁白、没有台词的短暂切走（运行时进新块会清空舞台，
        回来时本来就会重播）；同一个块 id 切走再切回算两个区间；
      - 分支落点（label 行）也开新区间——线性上挨着它的前一句，玩家未必听过；
      - hide 不入图，所以 hide 不重置：hide 前后同 stand 再出场会被当成相邻重复（运行时其实会重播），仍要声明。"""
    n, cur_block = -1, None
    for r in rows:
        if n < 0 or r.get("block") != cur_block or r.get("op") == "label":
            n += 1
            cur_block = r.get("block")
        r["interval"] = n
    return n + 1


def _stand_ref(r: dict) -> dict:
    return {"node_id": r.get("node_id"), "stand": r.get("stand_id"), "label": r.get("label")}


def neighbor_stands(rows: list, node_ids) -> dict:
    """给指定行（待判行）算同角色在本区间内前后各 COOLDOWN 句 say 行的 stand →
    {node_id: {"before": […], "after": […]}}（旧到新，每项 {node_id, stand, label}）。
    还没建边的行 stand 为 None——要让 LLM 知道「有这一句、还没定」，而不是当成没有前科。先调 split_intervals。"""
    want = set(node_ids)
    groups = {}
    for r in rows:
        if r.get("op") == "say":
            groups.setdefault((r.get("interval"), r.get("who")), []).append(r)
    out = {}
    for seq in groups.values():
        for i, r in enumerate(seq):
            if r.get("node_id") in want:
                out[r["node_id"]] = {
                    "before": [_stand_ref(x) for x in seq[max(0, i - COOLDOWN):i]],
                    "after": [_stand_ref(x) for x in seq[i + 1:i + 1 + COOLDOWN]],
                }
    return out


def _chosen_stands(rows: list, planned: list) -> dict:
    """合成查重用的完整序列：本批（planned）的行用新选择，其余行用图上现有的 uses；没有 stand 的行不进。"""
    by_node = {p["node_id"]: p for p in planned}
    chosen = {}
    for r in rows:
        if r.get("op") != "say":
            continue
        p = by_node.get(r["node_id"])
        if p is not None:
            chosen[r["node_id"]] = {"stand": p["stand_id"], "label": p["label"],
                                    "task": True, "repeat": p["repeat"]}
        elif r.get("stand_id"):
            chosen[r["node_id"]] = {"stand": r["stand_id"], "label": r.get("label") or "",
                                    "task": False, "repeat": False}
    return chosen


def cooldown_violations(rows: list, chosen: dict, applies: dict) -> tuple:
    """冷却查重。纯函数。
    rows     已标 interval 的整节行（section_rows + split_intervals）
    chosen   {node_id: {stand, label, task, repeat}} 合成后的完整序列（_chosen_stands）
    applies  {(block, who): 是否受冷却约束}（quota_of 的 cooldown_applies）
    → (errors, declared, used_flags)
      errors     未声明的违规，已写成给 LLM 看的句子
      declared   [{who, node_id, stand, label, kind}] 已声明的重复；kind = adjacent（与同角色上一句相邻）
                 / separated（隔句重播）
      used_flags 哪些本批行的 repeat_ok 真的起了作用（没用上的由调用方记 warning）

    判定：同一角色在同一个区间内，一句的 stand 与它前面 COOLDOWN 句「有 stand 的」里任何一句相同即违规。
      本批的行违规      → 必须自己声明；
      不在本批的行违规  → 只有窗口里有「本批没声明的行」时才算这次的错（单句重配不能把相邻行弄违规），
                          全由已声明的本批行引起则放行、计入报告；
      两头都不在本批    → 存量重复，不归本次管。"""
    groups = {}
    for r in rows:
        if r.get("op") == "say":
            groups.setdefault((r.get("interval"), r.get("who")), []).append(r)
    errors, declared, used = [], [], set()

    def _judge(who, cur, hits, prev):
        adjacent = any(p["node"] == prev["node"] for p in hits)
        if cur["task"]:
            if not cur["repeat"]:
                others = "、".join(f"行 {p['node']}（{p['label']}）" for p in hits)
                errors.append(
                    f"行 {cur['node']}（{who}：{cur['text']}…）选「{cur['label']}」，与同角色前面的 {others} "
                    f"在冷却窗口内重复（一个 stand 用过要隔 {COOLDOWN} 句别的才能再用）"
                    f"——换一个 stand、在额度内提新变体，或给该行写 \"{REPEAT_FLAG}\": true")
                return
            declared.append({"who": who, "node_id": cur["node"], "stand": cur["stand"],
                             "label": cur["label"], "kind": "adjacent" if adjacent else "separated"})
            used.add(cur["node"])
            return
        culprits = [p for p in hits if p["task"] and not p["repeat"]]
        if culprits:
            ids = "、".join(f"行 {p['node']}" for p in culprits)
            errors.append(
                f"{ids} 的选择让同角色后面的行 {cur['node']}（{who}：{cur['text']}…）在冷却窗口内重复"
                f"「{cur['label']}」（运行时会重播同一段视频）——换一个 stand，或给{ids}写 \"{REPEAT_FLAG}\": true")
            return
        for p in hits:
            if p["task"]:      # 全由已声明的本批行引起：放行，记在那行头上
                entry = {"who": who, "node_id": p["node"], "stand": p["stand"], "label": p["label"],
                         "kind": "adjacent" if adjacent else "separated"}
                if entry not in declared:
                    declared.append(entry)
                used.add(p["node"])

    for (_iv, who), seq in groups.items():
        if not applies.get((seq[0].get("block"), who), False):
            continue
        recent = []      # 本角色在本区间内最近的 COOLDOWN 句「有 stand 的」行
        for r in seq:
            c = chosen.get(r["node_id"])
            if c is None:
                continue
            cur = {"node": r["node_id"], "text": (r.get("text") or "")[:20], **c}
            hits = [p for p in recent if p["stand"] == cur["stand"]]
            if hits:
                _judge(who, cur, hits, recent[-1])
            recent.append(cur)
            if len(recent) > COOLDOWN:
                recent.pop(0)
    return errors, declared, used


# ── candidates：候选池 ────────────────────────────────────────

def build_candidates(section_id: str) -> dict:
    """待判行 + 每 (block, who) 候选立绘池 → JSON dict（供 3b LLM 读）。
    2026-12-03 起多带三类上下文：每行的 prev_stands / next_stands（同角色在本块里前后两句的 stand）、
    每个角色的额度与冷却适用性、顶层的 cooldown 说明。"""
    fetch_section_head(section_id)
    warnings = []
    lines = judgeable_lines(section_id)
    rows = section_rows(section_id, warnings)
    split_intervals(rows)
    near = neighbor_stands(rows, [l["node_id"] for l in lines])
    for l in lines:
        l["prev_stands"] = near.get(l["node_id"], {}).get("before", [])
        l["next_stands"] = near.get(l["node_id"], {}).get("after", [])

    scenes = {}
    for block in dict.fromkeys(l.get("block") for l in lines):  # 保序去重（block=scene_id）
        chars = {}
        for who in dict.fromkeys(l.get("who") for l in lines if l.get("block") == block):
            illus_id, source = resolve_illus(section_id, block or "", who, warnings)
            stands = stands_of_illus(illus_id) if illus_id else []
            if not illus_id:
                warnings.append(f"{block}/{who}：无着装 IllusDesign（该场景事件无 appears_as "
                                f"或角色未 involved）——apply 无法建边，需补 appears_as（E1）或先补角色着装链")
            for s in stands:
                if not (s.get("vibe") or "").strip():
                    # 选绘按 vibe 的语义判贴切与否（SKILL.md 3b）：没有 vibe 的候选 LLM 判不了
                    warnings.append(f"{block}/{who}：候选「{s.get('variant_label')}」缺 vibe——选绘按 vibe 的语义"
                                    f"判断贴切与否，没有 vibe 判不了，出图前先补")
            entry = {"illus_id": illus_id, "illus_source": source, "stands": stands}
            eff = _effective_ds(section_id, who, warnings)   # 已缓存，取生效形象供 LLM 对齐
            if eff:
                entry["design_sheet"] = eff                  # {"id","notes"}——剪发后形象以 notes 为准
            entry.update(quota_of(illus_id, who, warnings))   # priority / cap / used / pool / budget_left / cooldown_applies
            chars[who] = entry
        scenes[block] = {"scene_id": block or "", "chars": chars}

    return {"section_id": section_id,
            "cooldown": {"window": COOLDOWN, "declare": REPEAT_FLAG},
            "scenes": scenes, "lines": lines, "warnings": warnings}


# ── apply：建边 ───────────────────────────────────────────────

def _flat_tasks(tasks: dict) -> list:
    """tasks JSON（{char: [item…]}）→ 展平 item 列表。"""
    return [item for items in tasks.values() for item in items]


def _find_existing_stand(illus_id: str, label: str):
    """同 IllusDesign 下同 variant_label 的已有变体 → stand_id or None。"""
    rows = _run_cypher(
        "MATCH (:IllusDesign {id:" + _q(illus_id) + "})-[:expands_to]->"
        "(st:StandingIllustration) WHERE st.variant_label = " + _q(label) + " "
        "RETURN st.id AS id LIMIT 1"
    )
    return rows[0]["id"] if rows else None


def _lookup_stand(stand_id: str) -> dict:
    """stand 节点存在性与归属（expands_to 的 IllusDesign）→ {id, variant_label, illus_id} or {}。"""
    rows = _run_cypher(
        "MATCH (st:StandingIllustration {id:" + _q(stand_id) + "}) "
        "OPTIONAL MATCH (i:IllusDesign)-[:expands_to]->(st) "
        "RETURN st.id AS id, st.variant_label AS variant_label, i.id AS illus_id LIMIT 1"
    )
    return rows[0] if rows else {}


def _quotas_for(section_id: str, planned: list, resolve_cache: dict, warnings: list) -> dict:
    """planned 涉及的每个 (块, 角色) 的额度与冷却适用性 → {(block, who): quota_of(...)}；同一组合只解析一次。"""
    quotas = {}
    for p in planned:
        k = (p["scene_name"], p["who"])
        if k not in quotas:
            if k not in resolve_cache:
                resolve_cache[k] = resolve_illus(section_id, p["scene_name"], p["who"], warnings)
            quotas[k] = quota_of(resolve_cache[k][0], p["who"], warnings)
    return quotas


def _quota_errors(new_nodes: dict, planned: list, quotas: dict) -> list:
    """本批真要新建的变体不能把该着装的表情变体数顶过上限。
    new_nodes: 变体 id → (提出它的行, IllusDesign, 标签)；同一着装下本批新建的累加着数。"""
    by_illus = {}
    for sid, (node_id, illus_id, label) in new_nodes.items():
        by_illus.setdefault(illus_id, []).append((node_id, label))
    first = {p["node_id"]: p for p in planned}
    errs = []
    for illus_id, news in by_illus.items():
        p = first[news[0][0]]
        q = quotas[(p["scene_name"], p["who"])]
        if q["used"] + len(news) > q["cap"]:
            ids = "、".join(f"行 {n}" for n, _l in news)
            labels = "、".join(f"「{l}」" for _n, l in news)
            errs.append(
                f"{ids}：新变体 {labels} 超出额度——{p['who']}（{q['priority']}）这套着装的表情变体已有 "
                f"{q['used']} 个，上限 {q['cap']}，本批还要新建 {len(news)} 个——改选已有变体"
                f"（按标签复用已有节点的不占额度），或给该行写 \"{REPEAT_FLAG}\": true")
    return errs


def _cooldown_report(quotas: dict) -> dict:
    """报告用：哪些 (块, 角色) 受冷却约束、哪些豁免及原因。"""
    applies, exempt = [], []
    for (block, who), q in quotas.items():
        row = {"block": block, "who": who, "priority": q["priority"], "cap": q["cap"],
               "used": q["used"], "budget_left": q["budget_left"]}
        if q["cooldown_applies"]:
            applies.append(row)
        else:
            row["reason"] = ("无着装 IllusDesign" if not q["pool"] else
                             f"池子只有 {q['pool']} 张（含锚点）且没有剩余额度，避不开重复")
            exempt.append(row)
    return {"window": COOLDOWN, "applies": applies, "exempt": exempt}


def build_actions(section_id: str, tasks: dict, warnings: list) -> tuple:
    """tasks + 候选解析 → (cypher 语句列表, 报告 dict)。校验失败 raise ValueError（一次列出全部坏项）。
    校验分两段，都在写图之前：①原有的逐项校验（缺 stand / stand 不存在 / 行不属于本节）；
    ②额度（建新变体不超上限）与冷却（同角色挨得近的台词不重用同一个 stand，除非声明 repeat_ok）。"""
    fetch_section_head(section_id)
    judgeable = {l["node_id"]: l for l in judgeable_lines(section_id)}
    items = _flat_tasks(tasks)

    errors = []
    planned = []       # [{node_id, line, stand_id, label, repeat, new_variant?, who, scene_name, illus_id}]
    label_cache = {}   # (illus_id, label) → stand_id（同组合多句复用同一新变体）
    resolve_cache = {}  # (scene_name, who) → (illus_id, source)
    new_nodes = {}     # 本批真要新建的变体 id → (提出它的行, IllusDesign, 标签)——额度按它数
    for item in items:
        node_id = item.get("node_id")
        line = judgeable.get(node_id)
        if line is None:
            errors.append(f"行 {node_id}：不属于本节待判 say 行（不存在 / 非 say / "
                          f"status∉{{0,-1}} 且非 10/11 无 uses 补选绘行）")
            continue
        stand = item.get("stand")
        if stand is None or stand == "":
            errors.append(f"行 {node_id}（{line.get('who')}：{(line.get('text') or '')[:20]}…）：缺 stand 字段")
            continue
        who = line.get("who") or ""
        block = line.get("block") or ""
        scene_name = block or ""  # 块 id（scene_id），id 直连解析
        repeat = item.get(REPEAT_FLAG, False)
        if not isinstance(repeat, bool):
            errors.append(f"行 {node_id}：{REPEAT_FLAG} 须为 true / false")
            continue

        def _resolve():
            if (scene_name, who) not in resolve_cache:
                resolve_cache[(scene_name, who)] = resolve_illus(section_id, scene_name, who, warnings)
            return resolve_cache[(scene_name, who)]

        if isinstance(stand, str):
            hit = _lookup_stand(stand)
            if not hit:
                errors.append(f"行 {node_id}：stand_id {stand} 不存在（StandingIllustration 无此节点）")
                continue
            if hit.get("illus_id") and scene_name:
                # 归属检查：LLM 传的 stand_id 是否出自本 (scene, who) 的候选 IllusDesign
                cand_id, _src = _resolve()
                if cand_id and hit["illus_id"] != cand_id:
                    warnings.append(f"行 {node_id}：stand {hit.get('variant_label')} 属 IllusDesign "
                                    f"{hit['illus_id']}，与 {block}/{who} 候选 {cand_id} 不同"
                                    f"（跨着装/形象版本引用，已放行）")
            planned.append({"node_id": node_id, "stand_id": stand, "who": who,
                            "scene_name": scene_name, "illus_id": hit.get("illus_id") or "",
                            "label": hit.get("variant_label") or "", "repeat": repeat})
        elif isinstance(stand, dict):
            label = (stand.get("variant_label") or "").strip()
            if not (2 <= len(label) <= 24):
                errors.append(f"行 {node_id}：新变体 variant_label 须 2~24 字（得 {label!r}）")
                continue
            illus_id, _src = _resolve() if scene_name else ("", "")  # scene_name=块 id
            if not illus_id:
                errors.append(f"行 {node_id}：{block}/{who} 无着装 IllusDesign，无法兜底建新变体")
                continue
            if not (stand.get("vibe") or stand.get("description") or "").strip():
                warnings.append(f"行 {node_id}：新变体 {label} 缺 vibe（变体调性），出图把握降级")
            cache_key = (illus_id, label)
            if cache_key not in label_cache:
                existing = _find_existing_stand(illus_id, label)
                label_cache[cache_key] = existing or _GEN.next_id_hexid()
                if existing is None:   # 真要新建的变体才占额度（按标签复用已有节点的不占）
                    new_nodes[label_cache[cache_key]] = (node_id, illus_id, label)
            planned.append({"node_id": node_id, "stand_id": label_cache[cache_key],
                            "new_variant": {"id": label_cache[cache_key], "variant_label": label,
                                            "vibe": (stand.get("vibe") or stand.get("description") or "").strip()},
                            "who": who, "scene_name": scene_name, "illus_id": illus_id,
                            "label": label, "repeat": repeat})
        else:
            errors.append(f"行 {node_id}：stand 须为 stand_id 字符串或 {{variant_label, vibe}} 对象")

    if errors:
        raise ValueError("tasks 校验失败（未写图，补齐后重跑）：\n  - " + "\n  - ".join(errors))

    # ── 额度与冷却：同样在写图之前，一次列出全部问题 ──
    quotas = _quotas_for(section_id, planned, resolve_cache, warnings)
    quota_errs = _quota_errors(new_nodes, planned, quotas)
    rows = section_rows(section_id, warnings)
    split_intervals(rows)
    cd_errs, declared, used_flags = cooldown_violations(
        rows, _chosen_stands(rows, planned),
        {k: q["cooldown_applies"] for k, q in quotas.items()})
    if quota_errs or cd_errs:
        raise ValueError("选绘校验失败（未写图，按清单回 3b 改 tasks 后重跑）：\n  - "
                         + "\n  - ".join(quota_errs + cd_errs))
    for p in planned:
        if p["repeat"] and p["node_id"] not in used_flags:
            warnings.append(f"行 {p['node_id']}：写了 {REPEAT_FLAG} 但没构成冷却窗口内的重复（多余，忽略）")

    stmts = []
    report = {"counts": {"lines_bound": 0, "new_variants": 0, "reused_variants": 0,
                         "uses_replaced": 0, "repeats_declared": len(declared)},
              "new_variants": [], "warnings": warnings,
              "repeats": declared, "cooldown": _cooldown_report(quotas)}
    built_ids = set()   # 已产建节点语句的新变体 id（同 (illus,label) 多句只建一次）
    for p in planned:
        nv = p.get("new_variant")
        if nv:
            sid, label, vibe = nv["id"], nv["variant_label"], nv["vibe"]
            existing = _find_existing_stand(p["illus_id"], label)
            if existing:
                p["stand_id"] = existing          # 查重兜底：同 label 已有则复用
                report["counts"]["reused_variants"] += 1
            elif sid not in built_ids:
                built_ids.add(sid)
                stmts.append(
                    f"MERGE (st:StandingIllustration {{" + f"id:{_q(sid)}" + "}) "
                    f"SET st.variant_label={_q(label)}, st.vibe={_q(vibe or None)}, st.status=0;"  # 字段清单以 00_init/Schema/角色美术/StandingIllustration.md 表为准
                )
                stmts.append(
                    f"MATCH (i:IllusDesign {{" + f"id:{_q(p['illus_id'])}" + "}), "
                    f"(st:StandingIllustration {{" + f"id:{_q(sid)}" + "}) "
                    f"MERGE (i)-[e:expands_to]->(st) SET e.sync=true;"
                )
                # Character→has_voice_style 反查（char-stand-designer 前驱）
                report["counts"]["new_variants"] += 1
                report["new_variants"].append({"id": sid, "variant_label": label,
                                               "illus_id": p["illus_id"], "char": p["who"],
                                               "scene_name": p["scene_name"]})
        stmts.append(
            f"MATCH (l:LineAudio {{" + f"id:{_q(p['node_id'])}" + "}) "
            f"OPTIONAL MATCH (l)-[o:uses]->() DELETE o "
            f"WITH DISTINCT l "
            f"MATCH (st:StandingIllustration {{" + f"id:{_q(p['stand_id'])}" + "}) "
            f"MERGE (l)-[u:uses]->(st) SET u.sync=false;"
        )
        report["counts"]["lines_bound"] += 1
        report["counts"]["uses_replaced"] += 1
    return stmts, report


def apply(section_id: str, tasks_path: str, report_path=None) -> dict:
    """校验 → 单事务写图 → 报告。"""
    tasks = json.loads(Path(tasks_path).read_text(encoding="utf-8"))
    warnings = []
    stmts, report = build_actions(section_id, tasks, warnings)
    if stmts:
        _run_cypher_multi(stmts)
    report.update({"section_id": section_id, "tasks": tasks_path, "statements": len(stmts)})
    if report_path:
        Path(report_path).parent.mkdir(parents=True, exist_ok=True)
        Path(report_path).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


# ── CLI ──────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="选绘候选池与建边应用（say 行 → StandingIllustration）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_c = sub.add_parser("candidates", help="查图产候选池 JSON")
    p_c.add_argument("--section", required=True, help="Section 节点 ID（snowflake）")
    p_c.add_argument("-o", "--out", help="落盘路径（缺省仅 stdout）")
    p_a = sub.add_parser("apply", help="读 tasks 的 stand 字段建 uses 边")
    p_a.add_argument("--section", required=True, help="Section 节点 ID（snowflake）")
    p_a.add_argument("--tasks", required=True, help="voice tasks JSON 路径（含 stand 字段）")
    p_a.add_argument("--report", help="报告 JSON 落盘路径（缺省仅 stdout）")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "candidates":
            data = build_candidates(args.section)
            text = json.dumps(data, ensure_ascii=False, indent=2)
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(text + "\n", encoding="utf-8")
            print(text)
            if not data["lines"]:
                print("[candidates] 0 行待判——无需选绘", file=sys.stderr)
            else:
                print(f"OK: lines={len(data['lines'])} blocks={len(data['scenes'])} "
                      f"warnings={len(data['warnings'])}", file=sys.stderr)
        else:
            report = apply(args.section, args.tasks, report_path=args.report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            c = report["counts"]
            print(f"OK: lines_bound={c['lines_bound']} new_variants={c['new_variants']} "
                  f"reused_variants={c['reused_variants']} repeats_declared={c['repeats_declared']}",
                  file=sys.stderr)
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as e:
        sys.stderr.write(f"选绘失败: {e}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

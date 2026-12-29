"""test_schema.py — Schema 数据字典的机器可读视图：字段表 / 节点总表解析；和 dashboard 手抄表的对照在 dashboard 自己的测试里。"""
from __future__ import annotations

from gamebuilder import schema as sc


def test_parse_tables_ignores_prose_and_sep_rows():
    t = sc.parse_tables("# 标题\n\n| 字段 | 中文 |\n|---|---|\n| id | 编号 |\n| name | 姓名 |\n\n正文\n| 属性 | 中文 |\n|---|---|\n| sync | 同步 |\n")
    assert [x["header"] for x in t] == [["字段", "中文"], ["属性", "中文"]]
    assert t[0]["rows"] == [["id", "编号"], ["name", "姓名"]]


def test_node_fields_all_23_labels_with_chinese():
    nf = sc.node_fields()
    assert len(nf) == 23, sorted(nf)
    assert nf["Character"]["id"] == "编号" and nf["Character"]["name"] == "姓名"
    assert nf["Event"]["status"] == "草稿状态"          # 另三域：每节点一文件
    assert nf["BgmTrack"]["vibe"] == "氛围"
    assert "ref_style" not in nf["StandingIllustration"]  # 已删字段不进字典


def test_node_table_character_domain():
    nt = sc.node_table()
    assert nt["StandingVideo"] == {"zh": "立绘视频", "base": "每张立绘至多一个", "approval": True, "done": 11, "terminal": True}
    assert nt["Character"]["approval"] is False and nt["Character"]["done"] is None
    assert set(nt) == {"Character", "AppearanceStyle", "LanguageStyle", "CostumeStyle", "DesignSheet",
                       "IllusDesign", "StandingIllustration", "StandingVideo"}


def test_labels_per_domain():
    lb = sc.labels()
    assert "StandingVideo" in lb["角色"] and "Event" in lb["剧情"] and "Scene" in lb["场景美术"] and "BgmTrack" in lb["声音"]
    assert all("边" not in v and "数据字典" not in v for v in lb.values())


def test_missing_table_raises():
    import pytest
    with pytest.raises(KeyError):
        sc._table("# 没有表\n\n正文", sc.FIELD_HEADER, "x.md")
    with pytest.raises(ValueError):
        sc.parse_status_cell("枚举见下方")


def test_status_enum_is_the_universal_four():
    assert sc.status_enum() == {-1: "重做", 0: "待处理", 10: "待审", 11: "到位"}


def test_parse_status_cell_values_and_node_texts():
    assert sc.parse_status_cell("0 / 1 / 10 / 11；-1 重做；1 = 轻小说已交；2 = 修订稿待重洗。事件草稿的状态（枚举详述…）") == (
        {-1, 0, 1, 2, 10, 11}, {1: "轻小说已交", 2: "修订稿待重洗"})
    assert sc.parse_status_cell("0（占位标记，无审批态）") == ({0}, {})
    assert sc.parse_status_cell("0 / 1 / 11；1 = 提示词完成（wav 待外部生成）；11 = 音频已归档") == ({0, 1, 11}, {1: "提示词完成（wav 待外部生成）", 11: "音频已归档"})


def test_node_status_matches_character_summary_table():
    ns = sc.node_status()
    for lab, row in sc.node_table().items():
        if lab not in ns:
            continue                                            # Character 无 status 行
        assert ns[lab]["approval"] == row["approval"], lab
        assert ns[lab]["done"] == row["done"], lab
    # 另三域现在也写实了
    assert ns["BgmTrack"] == {"values": [0, 1, 11], "approval": False, "done": 11, "texts": {1: "提示词完成（wav 待外部生成）", 11: "音频已归档"}, "zh": "流程状态"}
    assert ns["Event"]["values"] == [-1, 0, 1, 2, 10, 11] and ns["Event"]["approval"]
    assert "Character" not in ns and "Location" not in ns
    # 甲口径：无审批的数据节点建档即到位 11（用户裁定 2026-12-29）
    assert ns["AppearanceStyle"] == {"values": [-1, 0, 11], "approval": False, "done": 11, "texts": {11: "建档完成"}, "zh": "流程状态"}
    assert ns["Scene"]["done"] == 11 and ns["Spot"] == {"values": [0, 11], "approval": False, "done": 11, "texts": {11: "已建模（dsl_path 已写）"}, "zh": "流程状态"}
    assert sc.status_whitelist() == (-1, 0, 1, 2, 10, 11)


def test_priority_table_derives_video_gate_and_variant_caps():
    assert sc.video_priorities() == ("P0", "P1")
    assert sc.variant_caps() == {"P0": 15, "P1": 10, "P2": 7, "P3": 2, "P4": 1}

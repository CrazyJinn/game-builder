"""fetch_candidates.py 离线单测（不打外网，不碰图数据库）。唯一取材源头 = Naver 新闻照。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import re
import sys
import urllib.parse

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_candidates as fc  # noqa: E402


def _make_jpeg(w: int, h: int, color=(120, 140, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color=color).save(buf, "JPEG", quality=85)
    return buf.getvalue()


def test_parse_naver_news_links():
    """只认 imgnews 直链：pstatic 图床代理全排除、保序、跨条目去重。"""
    sample_html = """
    <div class="news_area">
      <img src="http://imgnews.naver.net/image/5140/2026/12/08/202612080001_800.jpg" alt="">
      <a href="https://imgnews.naver.net/image/003/2026/12/09/202612090002.jpeg">
      <img src="http://imgnews.naver.net/image/081/2026/12/09/202612090003.png">
      <img src="http://imgnews.naver.net/image/5140/2026/12/08/202612080001_800.jpg" alt="重复，应去重">
      <img src="https://search.pstatic.net/common/?src=http://imgnews.naver.net/image/5140/2026/12/08/202612080001_800.jpg&w=120&h=150">
      <img src="https://s.pstatic.net/static/newsstand/2026/1208/article_thumb.png">
      <img src="https://blogfiles.pstatic.net/MjAyNjEyMDlfMzkg/MDAxNzY1MJxxx.png">
    </div>
    """
    links = fc.parse_naver_news_html(sample_html)
    assert links == [
        "http://imgnews.naver.net/image/5140/2026/12/08/202612080001_800.jpg",
        "https://imgnews.naver.net/image/003/2026/12/09/202612090002.jpeg",
        "http://imgnews.naver.net/image/081/2026/12/09/202612090003.png",
    ]


def test_fetch_naver_news_min_edge(tmp_path):
    """news 子命令短边下限 NEWS_MIN_EDGE=600：550×700 拒、700×900 收。"""
    char_id = "0564d4eda7c00001"
    small = _make_jpeg(550, 700, (10, 20, 30))
    big = _make_jpeg(700, 900, (40, 50, 60))
    search_html = (
        '<img src="http://imgnews.naver.net/image/5140/a/s1.jpg">'
        '<img src="http://imgnews.naver.net/image/5140/a/s2.jpg">'
    )

    def fake_fetcher(url: str) -> bytes:
        if "search.naver.com" in url:
            return search_html.encode("utf-8")
        if url.endswith("s1.jpg"):
            return small
        if url.endswith("s2.jpg"):
            return big
        raise RuntimeError(f"unexpected url: {url}")

    assert fc.NEWS_MIN_EDGE == 600
    r = fc.fetch_naver_news_candidates(
        char_id, ["송강호 배우"], asset_root=tmp_path, fetcher=fake_fetcher
    )
    assert r["downloaded"] == 1
    assert r["new_items"][0]["pool_id"] == "nv_01"
    assert r["new_items"][0]["source"] == "naver_news"
    assert r["skipped"] == 1
    assert "600" in r["skipped_samples"][0]["reason"]


def test_fetch_naver_news_pool_and_finalize(tmp_path):
    """nv_ 前缀与历史 pk_/px_ 序号互不干扰；finalize 零改动兼容 nv 前缀；重抓接着排。"""
    char_id = "0564d4eda7c00001"
    search_html = "".join(
        f'<img src="http://imgnews.naver.net/image/5140/a/n{i}.jpg">' for i in range(1, 4)
    )

    def fake_fetcher(url: str) -> bytes:
        if "search.naver.com" in url:
            return search_html.encode("utf-8")
        if "imgnews.naver.net" in url:
            n = url.rsplit("n", 1)[1].split(".")[0]
            return _make_jpeg(800, 1000, (10, int(n) * 80, 30))
        raise RuntimeError(f"unexpected url: {url}")

    r = fc.fetch_naver_news_candidates(
        char_id,
        ["박보영 배우", "박보영 근황", "박보영 인터뷰"],
        limit=30,
        asset_root=tmp_path,
        fetcher=fake_fetcher,
    )
    assert r["downloaded"] == 3
    assert [it["pool_id"] for it in r["new_items"]] == ["nv_01", "nv_02", "nv_03"]

    spec = {
        "query_note": "Naver 新闻照测试",
        "items": [
            {"pool_id": "nv_01", "rating": 5, "note": "平光正面"},
            {"pool_id": "nv_02", "rating": 4, "note": "微侧清晰"},
            {"pool_id": "nv_03", "rating": 3, "note": "全身可读"},
        ],
    }
    fin = fc.finalize_candidates(char_id, "测试角色", spec, asset_root=tmp_path)
    assert fin["count"] == 3
    cache_dir = tmp_path / ".cache" / "ref-image-candidates" / char_id
    meta = json.loads((cache_dir / "candidates.json").read_text(encoding="utf-8"))
    assert meta["items"][0]["pool_id"] == "nv_01"
    assert meta["items"][0]["source"] == "naver_news"
    assert meta["pool_seq"] == {"nv": 3}

    # 暂存池已随定稿清空：再抓从 nv_04 接着排，不与上一批重号
    r2 = fc.fetch_naver_news_candidates(
        char_id, ["박보영 이벤트"], asset_root=tmp_path, fetcher=fake_fetcher
    )
    assert r2["new_items"][0]["pool_id"] == "nv_04"


def test_fetch_and_finalize_end_to_end(tmp_path):
    """news 抓池 → finalize 固化的端到端：尺寸门拒小图、旧残留清理、审阅单渲染。"""
    char_id = "0564d4eda7c00001"
    search_html = (
        '<img src="http://imgnews.naver.net/image/5140/a/big1.jpg">'
        '<img src="http://imgnews.naver.net/image/5140/a/small1.jpg">'
    )
    big = _make_jpeg(1200, 900, (10, 20, 30))
    small = _make_jpeg(550, 700, (40, 50, 60))  # 短边 550 < 600 → 拒

    def fake_fetcher(url: str) -> bytes:
        if "search.naver.com" in url:
            return search_html.encode("utf-8")
        if url.endswith("big1.jpg"):
            return big
        if url.endswith("small1.jpg"):
            return small
        raise RuntimeError(f"unexpected url: {url}")

    r = fc.fetch_naver_news_candidates(
        char_id, ["송강호 배우"], asset_root=tmp_path, fetcher=fake_fetcher
    )
    assert r["downloaded"] == 1
    assert r["skipped"] == 1

    # 预先放一张旧图，验证 finalize 会清掉旧残留
    cache_dir = tmp_path / ".cache" / "ref-image-candidates" / char_id
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "99.jpg").write_bytes(b"stale")

    spec = {
        "query_note": "中年男性测试",
        "shortfall": "仅测试 1 张",
        "items": [
            {
                "pool_id": "nv_01",
                "model_hint": "송강호·画报棚拍",
                "readability": "正面清晰大半身",
                "vibe_fit": "沉稳务实",
                "rating": 5,
                "note": "首选",
            },
        ],
    }
    fin = fc.finalize_candidates(char_id, "林梦爸爸", spec, asset_root=tmp_path)
    assert fin["count"] == 1
    assert not (cache_dir / "99.jpg").exists()
    assert (cache_dir / "01.jpg").is_file()
    meta = json.loads((cache_dir / "candidates.json").read_text(encoding="utf-8"))
    assert [it["filename"] for it in meta["items"]] == ["01.jpg"]
    assert meta["items"][0]["rating"] == 5
    md = (cache_dir / "审阅单.md").read_text(encoding="utf-8")
    assert "林梦爸爸" in md and "仅测试 1 张" in md and "01.jpg" in md
    # 默认清理暂存池
    assert not (tmp_path / ".tmp" / "ref-finder" / char_id).exists()


def test_finalize_rejects_over_limit(tmp_path):
    char_id = "0564d4eda7c00001"
    with pytest.raises(ValueError, match="不能超过"):
        fc.finalize_candidates(
            char_id,
            "测试",
            {"items": [{"pool_id": f"nv_{i:02d}"} for i in range(1, 12)]},
            asset_root=tmp_path,
        )


def test_pool_ids_never_restart_and_finalize_reuses_previous_batch(tmp_path):
    """暂存池清空后重新抓图不与上一批重号；续改单张时 reuse 沿用上一批定稿，失败不动旧图。"""
    char_id = "0564d4eda7c00001"
    blobs = {
        "111": _make_jpeg(1200, 900, (10, 20, 30)),
        "222": _make_jpeg(1200, 900, (200, 10, 10)),
        "333": _make_jpeg(1200, 900, (10, 200, 10)),
    }

    def fake_fetcher(url: str) -> bytes:
        if "search.naver.com" in url:
            m = re.search(r"테스트(\d+)$", urllib.parse.unquote(url))
            assert m is not None
            return f'<img src="http://imgnews.naver.net/image/a/{m.group(1)}.jpg">'.encode("utf-8")
        if "imgnews.naver.net" in url:
            n = url.rsplit("/", 1)[1].split(".")[0]
            return blobs[n]
        raise RuntimeError(f"unexpected url: {url}")

    def fetch(num: str) -> dict:
        return fc.fetch_naver_news_candidates(
            char_id, [f"테스트{num}"],
            asset_root=tmp_path, fetcher=fake_fetcher,
        )

    assert fetch("111")["new_items"][0]["pool_id"] == "nv_01"
    assert fetch("222")["new_items"][0]["pool_id"] == "nv_02"
    fc.finalize_candidates(
        char_id, "测试",
        {"items": [{"pool_id": "nv_01", "rating": 5}, {"pool_id": "nv_02", "rating": 4}]},
        asset_root=tmp_path,
    )
    cache_dir = tmp_path / ".cache" / "ref-image-candidates" / char_id
    meta1 = json.loads((cache_dir / "candidates.json").read_text(encoding="utf-8"))
    assert [it["pool_id"] for it in meta1["items"]] == ["nv_01", "nv_02"]
    assert meta1["pool_seq"] == {"nv": 2}
    kept_bytes = (cache_dir / "01.jpg").read_bytes()

    # 暂存池已随定稿清空：再抓图从 nv_03 接着排，不与上一批重号
    assert fetch("333")["new_items"][0]["pool_id"] == "nv_03"

    # 续改：01 沿用上一批定稿，02 换成新抓的 nv_03
    fin = fc.finalize_candidates(
        char_id, "测试",
        {"items": [
            {"pool_id": "nv_01", "reuse": True, "rating": 5},
            {"pool_id": "nv_03", "rating": 3},
        ]},
        asset_root=tmp_path,
    )
    assert fin["reused"] == 1
    meta2 = json.loads((cache_dir / "candidates.json").read_text(encoding="utf-8"))
    assert [it["pool_id"] for it in meta2["items"]] == ["nv_01", "nv_03"]
    assert meta2["pool_seq"] == {"nv": 3}
    assert (cache_dir / "01.jpg").read_bytes() == kept_bytes  # 沿用的那张原样复制
    assert sorted(p.name for p in cache_dir.glob("*.jpg")) == ["01.jpg", "02.jpg"]
    assert not (cache_dir / ".staging").exists()

    # reuse 指向上一批没有的 pool_id → 报错，且已有候选原封不动
    with pytest.raises(ValueError, match="上一批定稿"):
        fc.finalize_candidates(
            char_id, "测试", {"items": [{"pool_id": "nv_09", "reuse": True}]},
            asset_root=tmp_path,
        )
    assert sorted(p.name for p in cache_dir.glob("*.jpg")) == ["01.jpg", "02.jpg"]
    assert json.loads((cache_dir / "candidates.json").read_text(encoding="utf-8"))["items"] == meta2["items"]

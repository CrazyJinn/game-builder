"""fetch_candidates.py — 角色参考图候选池抓取与定稿工具（char-ref-finder skill 专用）。

唯一取材源头 = Naver 影视演员新闻照（imgnews 原图直链）；只读外网与本地磁盘操作，
零图数据库写入、不触碰正式目录 `06_角色美术/`。
暂存池：`Asset/.tmp/ref-finder/<char_hexid>/`（finalize 后默认清理）
定稿池：`Asset/.cache/ref-image-candidates/<char_hexid>/`（01.jpg~10.jpg + candidates.json + 审阅单.md）

子命令：
  news      按韩文/中文检索词从 Naver 搜索页提取 imgnews 新闻原图直链，下载影视演员候选到暂存池（短边下限 600px）
  finalize  按人工/vision 目检后的选片清单固化到 .cache/ref-image-candidates/<hexid>/
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image, ImageOps

CORE_ROOT = Path(__file__).resolve().parents[4]          # game-builder 根
sys.path.insert(0, str(CORE_ROOT))
from gamebuilder import paths as _gb  # noqa: E402

ASSET_ROOT = _gb.asset_root()                             # Asset 根：.tmp / .cache 在它下面
SCRIPTS_DIR = CORE_ROOT / ".claude" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from snowflake_base62 import to_hexid  # noqa: E402

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
NEWS_MIN_EDGE = 600  # 新闻照渠道短边下限（通稿原图实测 600~1400px）
MAX_FINAL_ITEMS = 10
NAVER_SEARCH_BASE = "https://search.naver.com/search.naver?query="
NAVER_REFERER = "https://search.naver.com/"

_IMGINEWS_RE = re.compile(
    r"(https?://imgnews\.naver\.net/image/[^\"'\\ &<>]+(?:jpg|jpeg|png))"
)


def _pool_dir(char_hexid: str, asset_root: Path = ASSET_ROOT) -> Path:
    return asset_root / ".tmp" / "ref-finder" / char_hexid


def _cache_dir(char_hexid: str, asset_root: Path = ASSET_ROOT) -> Path:
    return asset_root / ".cache" / "ref-image-candidates" / char_hexid


def http_get(url: str, timeout: int = 12, referer: str = "") -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "ko,zh-CN;q=0.9,en;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def naver_http_get(url: str) -> bytes:
    """Naver 搜索页与 imgnews 原图统一 fetcher（UA + Referer，超时 15s）。"""
    return http_get(url, timeout=15, referer=NAVER_REFERER)


def inspect_image_bytes(data: bytes, min_edge: int = NEWS_MIN_EDGE) -> tuple[int, int, str]:
    """校验图片有效性与最小短边，返回 (width, height, sha1)。不合格抛 ValueError。"""
    try:
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)
        im.load()
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法解码图片: {exc}") from exc
    w, h = im.size
    if min(w, h) < min_edge:
        raise ValueError(f"分辨率不足: {w}x{h} (短边 < {min_edge})")
    return w, h, hashlib.sha1(data).hexdigest()


def _load_pool(pool_root: Path) -> dict:
    meta_path = pool_root / "pool.json"
    if meta_path.is_file():
        return json.loads(meta_path.read_text(encoding="utf-8"))
    return {"items": []}


def _save_pool(pool_root: Path, pool: dict) -> None:
    """写前与磁盘已有 pool.json 合并（按 pool_id / source_url 去重），避免多渠道并发写覆盖。"""
    pool_root.mkdir(parents=True, exist_ok=True)
    meta_path = pool_root / "pool.json"
    merged: list[dict] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    if meta_path.is_file():
        try:
            disk = json.loads(meta_path.read_text(encoding="utf-8"))
            for it in disk.get("items", []):
                pid = it.get("pool_id", "")
                url = it.get("source_url", "")
                if pid and pid not in seen_ids and url not in seen_urls:
                    merged.append(it)
                    seen_ids.add(pid)
                    seen_urls.add(url)
        except (OSError, ValueError):
            pass
    for it in pool.get("items", []):
        pid = it.get("pool_id", "")
        url = it.get("source_url", "")
        if pid and pid not in seen_ids and url not in seen_urls:
            merged.append(it)
            seen_ids.add(pid)
            seen_urls.add(url)
    meta_path.write_text(
        json.dumps({"items": merged}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


_POOL_ID_RE = re.compile(r"^([a-z]+)_(\d+)$")


def _read_meta(out_dir: Path) -> dict:
    """读已定稿的 candidates.json（没有 / 坏文件 → 空 dict）。"""
    f = out_dir / "candidates.json"
    if not f.is_file():
        return {}
    try:
        meta = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _pool_floor(char_hexid: str, prefix: str, asset_root: Path = ASSET_ROOT) -> int:
    """该角色这个前缀已经用到的最大暂存池序号（记在上一批定稿的 candidates.json）。

    暂存池定稿后清空，重新抓图时序号从这里接着排而不是从 01 重来——pool_id 在一个
    角色下永不重号，选片清单里的 pool_id 才能跨批次稳定指向同一张图（续改单张时
    标 `reuse` 沿用上一批的那张，不会被新抓的同号图顶掉）。"""
    meta = _read_meta(_cache_dir(char_hexid, asset_root))
    best = 0
    seq = meta.get("pool_seq")
    if isinstance(seq, dict):
        best = max(best, int(seq.get(prefix, 0) or 0))
    items = meta.get("items")
    for it in items if isinstance(items, list) else []:
        m = _POOL_ID_RE.match(str(it.get("pool_id", ""))) if isinstance(it, dict) else None
        if m and m.group(1) == prefix:
            best = max(best, int(m.group(2)))
    return best


def _next_pool_id(pool: dict, prefix: str, floor: int = 0) -> str:
    used = {it.get("pool_id", "") for it in pool.get("items", [])}
    n = max(1, int(floor) + 1)
    while f"{prefix}_{n:02d}" in used:
        n += 1
    return f"{prefix}_{n:02d}"


def parse_naver_news_html(page_html: str) -> list[str]:
    """提取 Naver 搜索结果页里的 imgnews 原图直链（保序、去重）。

    只认 imgnews.naver.net 域；一切 *.pstatic.net 图床代理（本机全超时、缩略图仅
    120×150）丢弃。imgnews 原图无查询串，`&` 截断天然安全，不对 \\u0026 转义形态
    二次拼接。"""
    out: list[str] = []
    seen: set[str] = set()
    for m in _IMGINEWS_RE.finditer(page_html):
        url = m.group(1)
        if "pstatic.net" in url or url in seen:
            continue
        seen.add(url)
        out.append(url)
    return out


def fetch_naver_news_candidates(
    char_id: str,
    queries: list[str],
    *,
    limit: int = 30,
    min_edge: int = NEWS_MIN_EDGE,
    asset_root: Path = ASSET_ROOT,
    fetcher=naver_http_get,
) -> dict:
    """Naver 影视演员新闻照渠道：逐检索词搜页 → 提取 imgnews 直链 → 下载入池。

    每页直链约 4~17 条，量不足换检索词补。短边下限 NEWS_MIN_EDGE=600（通稿原图
    够用，图库渠道 800px 不变）；pool_id 前缀 nv_，与 pk_/px_ 共池不重号。"""
    char_hexid = to_hexid(char_id)
    pool_root = _pool_dir(char_hexid, asset_root)
    img_dir = pool_root / "pool"
    img_dir.mkdir(parents=True, exist_ok=True)
    pool = _load_pool(pool_root)
    nv_floor = _pool_floor(char_hexid, "nv", asset_root)
    existing_urls = {it["source_url"] for it in pool["items"]}
    existing_sha1s = {it["sha1"] for it in pool["items"]}

    # 1) 各检索词请求搜索页，直链去重合并（首见归属其 query，供溯源）
    all_urls: list[str] = []
    url_query: dict[str, str] = {}
    query_stats: list[dict] = []
    for q in queries:
        q = q.strip()
        if not q:
            continue
        url = NAVER_SEARCH_BASE + urllib.parse.quote(q)
        try:
            body = fetcher(url).decode("utf-8", "ignore")
        except Exception as exc:  # noqa: BLE001
            query_stats.append({"query": q, "found": 0, "error": str(exc)})
            continue
        found = parse_naver_news_html(body)
        added = 0
        for u in found:
            if u not in url_query:
                url_query[u] = q
                all_urls.append(u)
                added += 1
        query_stats.append({"query": q, "found": len(found), "new": added})

    # 2) 截取 limit，逐条下载校验入池
    downloaded: list[dict] = []
    skipped: list[dict] = []
    for img_url in all_urls[: max(0, limit)]:
        if img_url in existing_urls:
            skipped.append({"source_url": img_url, "reason": "已在暂存池中"})
            continue
        try:
            data = fetcher(img_url)
        except Exception as exc:  # noqa: BLE001
            skipped.append({"source_url": img_url, "reason": f"下载失败: {exc}"})
            continue
        try:
            w, h, sha1 = inspect_image_bytes(data, min_edge=min_edge)
        except ValueError as exc:
            skipped.append({"source_url": img_url, "reason": str(exc)})
            continue
        if sha1 in existing_sha1s:
            skipped.append({"source_url": img_url, "reason": "内容重复"})
            continue

        pid = _next_pool_id(pool, "nv", nv_floor)
        dst = img_dir / f"{pid}.jpg"
        dst.write_bytes(data)
        record = {
            "pool_id": pid,
            "source": "naver_news",
            "source_url": img_url,
            "image_url": img_url,
            "title": Path(urllib.parse.urlparse(img_url).path).stem,
            "series_hint": "",
            "query": url_query.get(img_url, ""),
            "width": w,
            "height": h,
            "sha1": sha1,
            "local_path": str(dst),
        }
        pool["items"].append(record)
        existing_urls.add(img_url)
        existing_sha1s.add(sha1)
        downloaded.append(record)

    _save_pool(pool_root, pool)
    return {
        "char_id": char_id,
        "char_hexid": char_hexid,
        "pool_dir": str(pool_root),
        "queries": query_stats,
        "downloaded": len(downloaded),
        "skipped": len(skipped),
        "total_in_pool": len(pool["items"]),
        "new_items": downloaded,
        "skipped_samples": skipped[:10],
    }


def _render_review_md(meta: dict) -> str:
    lines = [
        f"# 角色参考图候选审阅单：{meta['char_name']}（`{meta['char_hexid']}`）",
        "",
        f"- 生成时间：{meta['generated_at']}",
        f"- 检索口径：{meta.get('query_note') or '—'}",
        f"- 候选数量：{len(meta['items'])} 张（上限 10，未选用的留档备胎）",
    ]
    if meta.get("shortfall"):
        lines.append(f"- ⚠️ 缺口说明：{meta['shortfall']}")
    lines += [
        "",
        "> 使用方式：在 Dashboard 生产看板点击该角色的 `Character` 或 `AppearanceStyle` 节点 → 点击「🖼 参考图…」弹窗即可预览本批候选并一键选用（自动压缩、写 `Character.ref_image_path` 并级联）。",
        "",
        "| 序号 | 文件 | 来源 | 分辨率 | 面部/发型/体型可读性 | 与 vibe 相符点 / 小冲突 | 推荐度 | 备注 |",
        "|---:|---|---|---|---|---|---:|---|",
    ]
    for idx, it in enumerate(meta["items"], start=1):
        stars = "★" * int(it.get("rating", 3)) + "☆" * (5 - int(it.get("rating", 3)))
        src_link = f"[{it['source']}]({it['source_url']})" if it.get("source_url") else it["source"]
        res = f"{it['width']}×{it['height']}"
        def _cell(s: str) -> str:
            return (s or "—").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {idx:02d} | `{it['filename']}` | {src_link} | {res} | "
            f"{_cell(it.get('readability', ''))} | {_cell(it.get('vibe_fit', ''))} | "
            f"{stars} ({it.get('rating', 3)}/5) | {_cell(it.get('note', ''))} |"
        )
    lines.append("")
    return "\n".join(lines)


_FINAL_EXTS = (".jpg", ".jpeg", ".png")
_STAGING_NAME = ".staging"


def _load_existing_final(out_dir: Path) -> dict[str, dict]:
    """上一批定稿候选按 pool_id 索引（candidates.json 的条目带 pool_id）。

    续改单张时暂存池通常已清空：选片清单里标 `"reuse": true` 的条目直接沿用上一批
    定稿文件，只给要换的那几张重新抓图。"""
    out: dict[str, dict] = {}
    items = _read_meta(out_dir).get("items")
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        pid, fname = it.get("pool_id"), it.get("filename")
        if not pid or not fname or Path(str(fname)).name != fname:
            continue
        p = out_dir / str(fname)
        if p.is_file():
            out[str(pid)] = {**it, "local_path": str(p)}
    return out


def _bump_pool_seq(prev_seq, pids: list[str]) -> dict:
    """各前缀已用到的最大序号（上一批的记录与本批 pool_id 取大）。"""
    seq: dict[str, int] = {}
    if isinstance(prev_seq, dict):
        for k, v in prev_seq.items():
            try:
                seq[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
    for pid in pids:
        m = _POOL_ID_RE.match(pid)
        if m:
            seq[m.group(1)] = max(seq.get(m.group(1), 0), int(m.group(2)))
    return seq


def finalize_candidates(
    char_id: str,
    char_name: str,
    spec: dict,
    *,
    keep_pool: bool = False,
    asset_root: Path = ASSET_ROOT,
) -> dict:
    """将目检选出的候选固化到 Asset/.cache/ref-image-candidates/<hexid>/。

    选片清单条目默认从暂存池取图；标 `"reuse": true` 的条目沿用上一批定稿里同
    pool_id 的那张（续改单张用）。全部条目先解析、再写进暂存目录、最后整体替换——
    任何一步失败都不动已有候选。"""
    char_hexid = to_hexid(char_id)
    pool_root = _pool_dir(char_hexid, asset_root)
    pool = _load_pool(pool_root)
    by_id = {it["pool_id"]: it for it in pool.get("items", [])}
    out_dir = _cache_dir(char_hexid, asset_root)
    prev_meta = _read_meta(out_dir)
    existing = _load_existing_final(out_dir)

    chosen = spec.get("items") or []
    if len(chosen) > MAX_FINAL_ITEMS:
        raise ValueError(f"候选数不能超过 {MAX_FINAL_ITEMS}（收到 {len(chosen)}）")

    # 先解析全部条目：任何一条取不到图，都不动已有候选
    resolved: list[tuple[dict, dict, Path, str, bool]] = []
    seen_pids: set[str] = set()
    for entry in chosen:
        pid = str(entry.get("pool_id", "")).strip()
        if not pid or pid in seen_pids:
            raise ValueError(f"无效或重复的 pool_id: {pid!r}")
        reuse = bool(entry.get("reuse"))
        item = existing.get(pid) if reuse else by_id.get(pid)
        if item is None:
            raise ValueError(f"{'上一批定稿' if reuse else '暂存池'}中不存在 pool_id: {pid!r}")
        src = Path(item["local_path"])
        if not src.is_file():
            raise ValueError(f"候选文件缺失: {src}")
        seen_pids.add(pid)
        resolved.append((entry, item, src, pid, reuse))

    out_dir.mkdir(parents=True, exist_ok=True)
    staging = out_dir / _STAGING_NAME
    shutil.rmtree(staging, ignore_errors=True)  # 上次中途失败留下的
    staging.mkdir()

    final_items: list[dict] = []
    reused_n = 0
    try:
        for idx, (entry, item, src, pid, reuse) in enumerate(resolved, start=1):
            fname = f"{idx:02d}.jpg"
            dst = staging / fname
            if reuse:
                # 定稿文件已转正、已编码：原样沿用，不再压一遍
                shutil.copyfile(src, dst)
                with Image.open(dst) as probe:
                    w, h = probe.size
                reused_n += 1
            else:
                # 统一存为 EXIF 转正后的高质量 JPEG，保持原始分辨率（≥800px）
                im = ImageOps.exif_transpose(Image.open(src))
                im.convert("RGB").save(dst, "JPEG", quality=92)
                w, h = im.size
            rating = max(1, min(5, int(entry.get("rating", 3))))
            final_items.append(
                {
                    "filename": fname,
                    "pool_id": pid,
                    "src_sha1": item.get("sha1", ""),
                    "source": item["source"],
                    "source_url": item["source_url"],
                    "image_url": item.get("image_url", ""),
                    "width": w,
                    "height": h,
                    "model_hint": entry.get("model_hint") or item.get("series_hint", ""),
                    "readability": entry.get("readability", ""),
                    "vibe_fit": entry.get("vibe_fit", ""),
                    "rating": rating,
                    "note": entry.get("note", ""),
                }
            )
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    # 整体替换：旧候选图清掉，暂存目录里的新图就位
    for old in out_dir.iterdir():
        if old.is_file() and old.suffix.lower() in _FINAL_EXTS:
            old.unlink()
    for n in range(1, len(final_items) + 1):
        (staging / f"{n:02d}.jpg").replace(out_dir / f"{n:02d}.jpg")
    shutil.rmtree(staging, ignore_errors=True)

    meta = {
        "char_id": char_id,
        "char_hexid": char_hexid,
        "char_name": char_name,
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "query_note": spec.get("query_note", ""),
        "shortfall": spec.get("shortfall", ""),
        "pool_seq": _bump_pool_seq(prev_meta.get("pool_seq"), [r[3] for r in resolved]),
        "items": final_items,
    }
    (out_dir / "candidates.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "审阅单.md").write_text(_render_review_md(meta), encoding="utf-8")

    if not keep_pool and pool_root.exists():
        shutil.rmtree(pool_root, ignore_errors=True)

    return {
        "ok": True,
        "char_id": char_id,
        "char_hexid": char_hexid,
        "out_dir": str(out_dir),
        "count": len(final_items),
        "reused": reused_n,
        "review_md": str(out_dir / "审阅单.md"),
        "candidates_json": str(out_dir / "candidates.json"),
    }


def _cli() -> None:
    parser = argparse.ArgumentParser(description="角色参考图候选池抓取与定稿工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_nv = sub.add_parser("news", help="从 Naver 搜索页提取 imgnews 新闻原图直链抓候选到暂存池")
    p_nv.add_argument("--char-id", required=True)
    p_nv.add_argument("--queries", nargs="+", required=True)
    p_nv.add_argument("--limit", type=int, default=30)
    p_nv.add_argument("--min-edge", type=int, default=NEWS_MIN_EDGE)

    p_fin = sub.add_parser("finalize", help="固化目检后的选片到 .cache/ref-image-candidates/")
    p_fin.add_argument("--char-id", required=True)
    p_fin.add_argument("--char-name", required=True)
    p_fin.add_argument("--spec", required=True, help="选片清单 JSON 路径")
    p_fin.add_argument("--keep-pool", action="store_true")

    args = parser.parse_args()
    if args.cmd == "news":
        res = fetch_naver_news_candidates(
            args.char_id, args.queries, limit=args.limit, min_edge=args.min_edge
        )
    else:
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        res = finalize_candidates(
            args.char_id, args.char_name, spec, keep_pool=args.keep_pool
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()

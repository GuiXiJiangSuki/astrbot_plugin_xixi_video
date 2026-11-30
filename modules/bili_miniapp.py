"""B 站小程序卡片标题反查（含封面 OCR 精确定位）。

背景
────
QQ 官方机器人收到「哔哩哔哩小程序」分享卡片时，AstrBot 只能拿到：

    [卡片消息] 小程序
    摘要: [QQ小程序]纳西妲来啦！！！
    title: 纳西妲来啦！！！
    preview: https://qq.ugcimg.cn/...
    source: 哔哩哔哩

**没有 URL**，也没有 UP 主名。而 title 经常重名（实测「纳西妲来啦！！！」
能搜到十几个同名视频），光靠标题必错。

两步走
──────
1) **封面 OCR**（关键）
   B 站分享卡片的封面图上印着 UP 主名和统计数字：

       七葉kirisaki  UP主        3108粉丝
       1420播放 88点赞 3弹幕

   用 RapidOCR 读出这些文字 → 得到 author 和 play 两个强特征。

2) **带特征搜索**
   先用 UP 主名搜视频（B 站视频搜索会返回 author / play 字段），
   多页多排序收集该 UP 的投稿，再用播放量做二次校验。
   播放量几乎是唯一指纹，能精确定位。

实测案例
────────
    标题「纳西妲来啦！！！」+ OCR(UP=七葉kirisaki, play=1420)
      → BV1us4y137SK 「纳西妲来啦！！！」 播放 1420  ✅ 精确命中

降级
────
OCR 不可用 / 封面读不出文字时，退回纯标题搜索（相似度阈值 0.82），
并优先选「发布时间排序」，因为默认排序会过滤低播放视频。
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from difflib import SequenceMatcher
from typing import Any

try:
    import httpx
except ImportError:  # 插件环境一定有 httpx
    httpx = None  # type: ignore[assignment]

try:
    from astrbot.api import logger
except ImportError:
    import logging

    logger = logging.getLogger("astrbot.video_analysis")

try:
    from .bili_ocr import extract_preview_url, ocr_cover_image
except ImportError:
    try:
        from bili_ocr import extract_preview_url, ocr_cover_image
    except ImportError:  # OCR 模块缺失时降级
        extract_preview_url = None  # type: ignore[assignment]
        ocr_cover_image = None  # type: ignore[assignment]


MINIAPP_HINT = "小程序"
BILI_SOURCE_HINTS = ("哔哩哔哩", "bilibili", "哔哩哔哩弹幕网")

SIMILARITY_THRESHOLD = 0.82
# 播放量匹配容差：播放数会缓慢增长，留 5% 或 30 的余量
PLAY_TOLERANCE_RATIO = 0.05
PLAY_TOLERANCE_MIN = 30

_SEARCH_ORDERS = ("pubdate", "click", "totalrank", "")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]

_wbi_cache: dict[str, Any] = {"keys": None, "at": 0.0}
_WBI_TTL = 3600 * 6


def _strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", "", str(s or ""))


def _norm(s: str) -> str:
    s = str(s or "")
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[!-/:-@\[-`{-~\u3001-\u303f\uff01-\uff5e]+", "", s)
    for ch in "【】《》「」":
        s = s.replace(ch, "")
    return s.strip().lower()


def _similarity(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.95
    return SequenceMatcher(None, na, nb).ratio()


def _mixin_key(orig: str) -> str:
    return "".join(orig[i] for i in _MIXIN_KEY_ENC_TAB if i < len(orig))[:32]


def _sign_wbi(params: dict[str, Any], img_key: str, sub_key: str) -> str:
    mixin = _mixin_key(img_key + sub_key)
    p = dict(params)
    p["wts"] = int(time.time())
    items = []
    for k in sorted(p.keys()):
        v = re.sub(r"[!'()*]", "", str(p[k]))
        items.append(f"{k}={v}")
    query = "&".join(items)
    w_rid = hashlib.md5((query + mixin).encode()).hexdigest()
    return f"{query}&w_rid={w_rid}"


async def _get_wbi_keys(client: "httpx.AsyncClient") -> tuple[str, str] | None:
    now = time.time()
    cached = _wbi_cache.get("keys")
    if cached and now - float(_wbi_cache.get("at") or 0) < _WBI_TTL:
        return cached  # type: ignore[return-value]
    try:
        r = await client.get(
            "https://api.bilibili.com/x/web-interface/nav",
            headers={"User-Agent": _UA, "Referer": "https://www.bilibili.com/"},
        )
        j = r.json()
        wbi = (j.get("data") or {}).get("wbi_img") or {}
        img_url = str(wbi.get("img_url") or "")
        sub_url = str(wbi.get("sub_url") or "")
        if not img_url or not sub_url:
            return None
        keys = (
            img_url.rsplit("/", 1)[-1].split(".")[0],
            sub_url.rsplit("/", 1)[-1].split(".")[0],
        )
        _wbi_cache["keys"] = keys
        _wbi_cache["at"] = now
        return keys
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[bili-miniapp] 获取 wbi 密钥失败: {exc}")
        return None


async def _search_page(
    client: "httpx.AsyncClient",
    keyword: str,
    order: str,
    page: int,
    keys: tuple[str, str] | None,
) -> list[dict]:
    headers = {
        "User-Agent": _UA,
        "Referer": "https://search.bilibili.com/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    params: dict[str, Any] = {
        "search_type": "video",
        "keyword": keyword,
        "page": page,
    }
    if order:
        params["order"] = order

    if keys:
        try:
            q = _sign_wbi(params, keys[0], keys[1])
            url = "https://api.bilibili.com/x/web-interface/wbi/search/type?" + q
            r = await client.get(url, headers=headers)
            j = r.json()
            if j.get("code") == 0:
                res = (j.get("data") or {}).get("result") or []
                if isinstance(res, list) and res:
                    return res
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[bili-miniapp] wbi 搜索异常: {exc}")

    try:
        url = "https://api.bilibili.com/x/web-interface/search/type"
        r = await client.get(url, params=params, headers=headers)
        j = r.json()
        if j.get("code") == 0:
            res = (j.get("data") or {}).get("result") or []
            if isinstance(res, list):
                return res
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[bili-miniapp] 普通搜索异常: {exc}")
    return []


def _play_matches(actual: int, target: int) -> bool:
    if not target or not actual:
        return False
    tol = max(PLAY_TOLERANCE_MIN, int(target * PLAY_TOLERANCE_RATIO))
    return abs(actual - target) <= tol


async def search_by_author_and_play(
    up_name: str,
    play: int,
    title: str,
    *,
    pages: int = 3,
    timeout: float = 15.0,
) -> str | None:
    """用 UP 主名 + 播放量精确定位视频。

    这是最可靠的方式：先按 UP 主名搜（B 站视频搜索会返回 author 字段），
    收集该 UP 的投稿，再用播放量做指纹校验。
    """
    if not up_name or httpx is None:
        return None

    candidates: dict[str, dict[str, Any]] = {}

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            keys = await _get_wbi_keys(client)

            for order in ("pubdate", "click", "totalrank"):
                for page in range(1, pages + 1):
                    results = await _search_page(client, up_name, order, page, keys)
                    if not results:
                        break
                    for item in results:
                        if not isinstance(item, dict):
                            continue
                        bvid = str(item.get("bvid") or "").strip()
                        author = str(item.get("author") or "")
                        if not bvid or up_name not in author:
                            continue
                        if bvid in candidates:
                            continue
                        candidates[bvid] = {
                            "play": int(item.get("play") or 0),
                            "title": _strip_html(str(item.get("title") or "")),
                        }
                    await asyncio.sleep(1.2)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[bili-miniapp] UP主搜索异常: {exc}")

    if not candidates:
        logger.info(f"[bili-miniapp] 按UP主「{up_name}」未搜到视频")
        return None

    logger.info(
        f"[bili-miniapp] 按UP主「{up_name}」收集到 {len(candidates)} 个视频"
    )

    # 1) 播放量精确匹配 + 标题相似
    best: tuple[float, str] | None = None
    for bvid, info in candidates.items():
        hit_play = _play_matches(info["play"], play)
        sim = _similarity(title, info["title"])
        score = 0.0
        if hit_play:
            score += 10.0  # 播放量匹配权重最高
        score += sim
        if best is None or score > best[0]:
            best = (score, bvid)
        if hit_play and sim >= 0.5:
            logger.info(
                f"[bili-miniapp] 播放量+标题双命中: {bvid}"
                f"（播放 {info['play']} ≈ {play}，相似度 {sim:.2f}）"
            )
            return bvid

    # 2) 仅播放量匹配（标题可能被改动）
    for bvid, info in candidates.items():
        if _play_matches(info["play"], play):
            logger.info(
                f"[bili-miniapp] 播放量命中: {bvid}"
                f"（{info['play']} ≈ {play}）「{info['title'][:30]}」"
            )
            return bvid

    # 3) 标题高度相似（播放量对不上，可能数据已变）
    if best and _similarity(title, candidates[best[1]]["title"]) >= 0.95:
        logger.info(
            f"[bili-miniapp] 标题高度相似: {best[1]}"
            f"「{candidates[best[1]]['title'][:30]}」"
        )
        return best[1]

    logger.info(
        f"[bili-miniapp] UP主「{up_name}」下未找到播放量≈{play} 的视频"
    )
    return None


async def search_video_by_title(
    title: str,
    *,
    timeout: float = 15.0,
) -> str | None:
    """纯标题搜索（OCR 不可用时的降级路径）。"""
    title = str(title or "").strip()
    if not title or httpx is None:
        return None

    keyword = re.sub(r"[!！?？。.,，、~～\s]+$", "", title).strip() or title
    best_bvid: str | None = None
    best_score = 0.0
    seen: set[str] = set()

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            keys = await _get_wbi_keys(client)
            for order in _SEARCH_ORDERS:
                results = await _search_page(client, keyword, order, 1, keys)
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    bvid = str(item.get("bvid") or "").strip()
                    if not bvid or bvid in seen:
                        continue
                    seen.add(bvid)
                    cand = _strip_html(str(item.get("title") or ""))
                    score = _similarity(title, cand)
                    if score > best_score:
                        best_score = score
                        best_bvid = bvid
                if best_score >= 0.95:
                    break
                await asyncio.sleep(0.8)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[bili-miniapp] 标题反查异常: {exc}")

    if best_bvid and best_score >= SIMILARITY_THRESHOLD:
        logger.info(
            f"[bili-miniapp] 标题反查命中: 「{title}」 -> {best_bvid}"
            f"（相似度 {best_score:.2f}）"
        )
        return best_bvid

    logger.info(f"[bili-miniapp] 标题反查未命中: 「{title}」（{best_score:.2f}）")
    return None


def extract_miniapp_card(event: Any) -> dict[str, str] | None:
    """从事件里提取 B 站小程序卡片信息；不是则返回 None。"""
    try:
        raw = getattr(event.message_obj, "raw_message", None)
    except Exception:  # noqa: BLE001
        return None
    if raw is None:
        return None

    text_parts: list[str] = []
    for attr in ("content", "title", "desc", "source", "summary"):
        try:
            v = getattr(raw, attr, None)
            if isinstance(v, str) and v:
                text_parts.append(v)
        except Exception:  # noqa: BLE001
            pass

    if isinstance(raw, dict):
        for k in ("title", "desc", "summary", "source", "content", "raw_message"):
            v = raw.get(k)
            if isinstance(v, str) and v:
                text_parts.append(v)

    try:
        text_parts.append(str(raw))
    except Exception:  # noqa: BLE001
        pass
    try:
        text_parts.append(str(event.message_obj))
    except Exception:  # noqa: BLE001
        pass

    blob = "\n".join(text_parts)
    if not blob or MINIAPP_HINT not in blob:
        return None

    low = blob.lower()
    if not any(h.lower() in low for h in BILI_SOURCE_HINTS):
        return None

    title = ""
    m = re.search(r"title[:：]\s*(.+)", blob)
    if m:
        title = m.group(1).strip()
    if not title:
        m = re.search(r"\[QQ小程序\]\s*(.+)", blob)
        if m:
            title = m.group(1).strip()
    if not title:
        return None

    title = re.sub(r"\s*[-—–]\s*哔哩哔哩\s*$", "", title).strip()

    preview = ""
    if extract_preview_url is not None:
        try:
            preview = extract_preview_url(event)
        except Exception:  # noqa: BLE001
            preview = ""

    return {"title": title, "source": "哔哩哔哩", "preview": preview, "raw": blob}


async def resolve_miniapp_to_url(event: Any) -> tuple[str | None, str]:
    """把 B 站小程序卡片反查成视频 URL。

    优先走「封面 OCR → UP主名+播放量精确定位」，
    OCR 不可用时退回纯标题搜索。

    Returns:
        (url, title)：命中时 url 为 https://www.bilibili.com/video/BVxxxx；
        未命中时 url 为 None，title 仍返回（供提示语使用）。
    """
    card = extract_miniapp_card(event)
    if card is None:
        return None, ""

    title = card["title"]
    preview = card.get("preview", "")
    logger.info(f"[bili-miniapp] 检测到 B 站小程序卡片，标题：「{title}」")

    # ── 第一步：封面 OCR ──
    ocr_info: dict[str, Any] | None = None
    if preview and ocr_cover_image is not None:
        try:
            ocr_info = await ocr_cover_image(preview)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[bili-miniapp] 封面 OCR 异常: {exc}")
            ocr_info = None

    # ── 第二步：有 UP 主名就精确搜 ──
    if ocr_info and ocr_info.get("up_name"):
        up_name = str(ocr_info["up_name"])
        play = int(ocr_info.get("play") or 0)
        bvid = await search_by_author_and_play(up_name, play, title)
        if bvid:
            return f"https://www.bilibili.com/video/{bvid}", title
        logger.info(
            f"[bili-miniapp] UP主精确搜索失败（UP={up_name} play={play}），"
            "退回标题搜索"
        )

    # ── 第三步：降级到标题搜索 ──
    bvid = await search_video_by_title(title)
    if not bvid:
        return None, title

    return f"https://www.bilibili.com/video/{bvid}", title

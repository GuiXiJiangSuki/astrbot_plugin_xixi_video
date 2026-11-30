"""从 B 站小程序卡片的封面图上识别文字。

为什么需要
──────────
QQ 官方机器人收到「哔哩哔哩小程序」卡片时只给这些字段：

    title:     纳西妲来啦！！！
    preview:   https://qq.ugcimg.cn/...   ← 封面图
    source:    哔哩哔哩

**没有 URL，也没有 UP 主名**。光靠 title 搜不到区分同名视频，
（实测：「纳西妲来啦！！！」命中 1.00 但匹配到了无关视频）。

突破口
──────
B 站分享卡片的封面图里，**印着 UP 主名和统计数据**：

    ┌─────────────────────────────┐
    │ (头像) 七葉kirisaki  UP主   3108粉丝 │
    │                             │
    │        [视频封面画面]        │
    │                             │
    │ 1420播放 88点赞 3弹幕        │
    └─────────────────────────────┘

用 OCR 把「UP 主名」和「播放量」读出来，就能：
  1. 用 UP 主名精确定位（搜索关键词加 author）
  2. 用播放量做二次校验（搜索结果里的 play 字段和图上数字对上）

这样即使标题重名也能唯一确定。
"""

from __future__ import annotations

import io
import re
from typing import Any

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

try:
    from astrbot.api import logger
except ImportError:
    import logging

    logger = logging.getLogger("astrbot.video_analysis")

# rapidocr 延迟加载（首次调用比较慢，且未安装时要能降级）
_ocr_engine: Any = None
_ocr_failed = False


def _get_ocr() -> Any:
    """懒加载 RapidOCR 引擎；不可用时返回 None。"""
    global _ocr_engine, _ocr_failed
    if _ocr_engine is not None:
        return _ocr_engine
    if _ocr_failed:
        return None
    try:
        from rapidocr_onnxruntime import RapidOCR

        _ocr_engine = RapidOCR()
        logger.info("[bili-miniapp] OCR 引擎已加载 (RapidOCR)")
        return _ocr_engine
    except Exception as exc:  # noqa: BLE001
        _ocr_failed = True
        logger.warning(f"[bili-miniapp] OCR 引擎不可用，跳过封面识别: {exc}")
        return None


# ── 从 OCR 文本里抽取结构化信息 ──

# 「1420播放」「1420 播放」「1.4万播放」
_RE_PLAY = re.compile(r"(\d+(?:\.\d+)?)\s*([万wW])?\s*播放")
# 「3108粉丝」「3108 粉丝」
_RE_FANS = re.compile(r"(\d+(?:\.\d+)?)\s*([万wW])?\s*粉丝")
# 「88点赞」
_RE_LIKE = re.compile(r"(\d+(?:\.\d+)?)\s*([万wW])?\s*点赞")
# 「3弹幕」
_RE_DANMAKU = re.compile(r"(\d+(?:\.\d+)?)\s*([万wW])?\s*弹幕")

# UP 主名常见形态：
#   「七葉kirisaki UP主」 「七葉kirisaki」
# 去掉后面的 UP主/粉丝/播放 等词
_RE_UP_TAG = re.compile(r"^(.*?)\s*(?:UP主|up主|UP|up)\s*$")
_RE_NOISE = re.compile(
    r"(UP主|up主|UP|up|粉丝|播放|点赞|弹幕|关注|已关注|视频|投稿|动态)\s*$"
)


def _num(val: str, unit: str | None) -> int:
    """把「1.4万」转成 14000。"""
    try:
        n = float(val)
    except (TypeError, ValueError):
        return 0
    if unit:
        n *= 10000
    return int(round(n))


def parse_ocr_texts(texts: list[str]) -> dict[str, Any]:
    """从 OCR 识别出的文本行里抽取 UP 主名 / 播放 / 点赞 / 弹幕。"""
    info: dict[str, Any] = {
        "up_name": "",
        "play": 0,
        "fans": 0,
        "like": 0,
        "danmaku": 0,
        "raw_lines": texts,
    }

    joined = "\n".join(texts)

    m = _RE_PLAY.search(joined)
    if m:
        info["play"] = _num(m.group(1), m.group(2))

    m = _RE_FANS.search(joined)
    if m:
        info["fans"] = _num(m.group(1), m.group(2))

    m = _RE_LIKE.search(joined)
    if m:
        info["like"] = _num(m.group(1), m.group(2))

    m = _RE_DANMAKU.search(joined)
    if m:
        info["danmaku"] = _num(m.group(1), m.group(2))

    # UP 主名：优先找带「UP主」标记的
    for line in texts:
        s = line.strip()
        if not s:
            continue
        if re.search(r"[Uu][Pp]\s*主", s):
            name = re.sub(r"[Uu][Pp]\s*主", "", s).strip()
            name = _RE_NOISE.sub("", name).strip()
            # 太短的名字（如「某」「A」）不可靠，跳过后面的退化逻辑
            if name and len(name) >= 2 and not re.fullmatch(r"[\d\s.万wW]+", name):
                info["up_name"] = name
                break

    # 退化：找第一行「看起来像 UP 名」的短文本（非纯数字、不含统计词）
    if not info["up_name"]:
        for line in texts:
            s = line.strip()
            if not s or len(s) > 30:
                continue
            if re.search(r"(播放|点赞|弹幕|粉丝|关注)", s):
                continue
            if re.fullmatch(r"[\d\s.,:：万wW+\-]+", s):
                continue
            info["up_name"] = s
            break

    return info


async def ocr_cover_image(image_url: str, *, timeout: float = 15.0) -> dict[str, Any] | None:
    """下载封面图并 OCR，返回抽取到的信息；失败返回 None。"""
    if not image_url or httpx is None:
        return None

    engine = _get_ocr()
    if engine is None:
        return None

    # 下载图片
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            r = await client.get(
                image_url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://www.bilibili.com/",
                },
            )
            if r.status_code != 200 or not r.content:
                logger.debug(f"[bili-miniapp] 封面下载失败: HTTP {r.status_code}")
                return None
            img_bytes = r.content
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[bili-miniapp] 封面下载异常: {exc}")
        return None

    # OCR（同步 CPU 任务，放线程池避免阻塞事件循环）
    try:
        import asyncio

        loop = asyncio.get_running_loop()

        def _run() -> list[str]:
            res, _ = engine(img_bytes)
            if not res:
                return []
            # res 每项: [[x1,y1],...], text, score
            out = []
            for item in res:
                try:
                    out.append(str(item[1]))
                except Exception:  # noqa: BLE001
                    continue
            return out

        texts = await loop.run_in_executor(None, _run)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[bili-miniapp] OCR 识别失败: {exc}")
        return None

    if not texts:
        logger.debug("[bili-miniapp] 封面 OCR 无文本")
        return None

    info = parse_ocr_texts(texts)
    logger.info(
        f"[bili-miniapp] 封面 OCR: UP=「{info['up_name']}」 "
        f"播放={info['play']} 点赞={info['like']} 弹幕={info['danmaku']} "
        f"粉丝={info['fans']}"
    )
    return info


def extract_preview_url(event: Any) -> str:
    """从事件里抠出封面图 URL。"""
    blob = ""
    try:
        raw = getattr(event.message_obj, "raw_message", None)
        blob = str(raw) if raw is not None else ""
    except Exception:  # noqa: BLE001
        blob = ""
    if not blob:
        try:
            blob = str(event.message_obj)
        except Exception:  # noqa: BLE001
            blob = ""

    # URL 结束符要精确：raw_message 常是 JSON/Python repr，
    # 尾巴会带 ", 或 '}} 之类，用 \S+ 会把垃圾一起吃进去导致下载失败。
    # 这里限定 URL 合法字符集，遇到引号/括号/逗号即停止。
    _URL_CH = r"[A-Za-z0-9\-._~:/?#\[\]@!$&*+,;=%]"

    m = re.search(r"preview[:：]\s*(https?://" + _URL_CH + r"+)", blob)
    if m:
        return m.group(1).rstrip(".,;)]}")
    # 兜底：任何 qq.ugcimg.cn 的图
    m = re.search(r"(https?://qq\.ugcimg\.cn/" + _URL_CH + r"+)", blob)
    return m.group(1).rstrip(".,;)]}") if m else ""

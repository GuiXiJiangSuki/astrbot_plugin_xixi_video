"""小黑盒（Heybox / 小黑盒）帖子解析。

实现方式
────────
小黑盒的 API 需要 `hkey` 签名，而签名里的 `nonce` 掺入了浏览器设备指纹
（WebGL renderer + Canvas + UA + 时区 + 语言）。在纯 Python 里复现风险高：
实测即使签名算法完全正确（前 5 位可复现），校验位仍会差几位而被判「非法请求」。

因此改用**无头浏览器**直接打开帖子页，让它自己发合法请求，
我们只从网络响应里取 JSON。稳、准，代价是每个链接 3~6 秒。

支持链接形态
────────────
    https://www.xiaoheihe.cn/app/bbs/link/<link_id>
    https://xiaoheihe.cn/app/bbs/link/<link_id>?...
    https://api.xiaoheihe.cn/...  （分享短链会 302 到上面）
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

try:
    from astrbot.api import logger
except ImportError:
    import logging

    logger = logging.getLogger("astrbot.video_analysis")

try:
    from .xhh_fetch import XhhPost, extract_link_id, fetch_post
except ImportError:
    try:
        from xhh_fetch import XhhPost, extract_link_id, fetch_post  # type: ignore
    except ImportError:
        XhhPost = None  # type: ignore[assignment]
        extract_link_id = None  # type: ignore[assignment]
        fetch_post = None  # type: ignore[assignment]


# 页面上常见的干扰图（头像/图标/二维码），过滤掉
_SKIP_PATTERNS = (
    "avatar",
    "/icon/",
    "qrcode",
    "app_icon",
    "share_qrcode",
)


def _is_content_image(url: str) -> bool:
    low = url.lower()
    if any(p in low for p in _SKIP_PATTERNS):
        return False
    # 正文图都在 /web/bbs/ 或 /bbs/ 下
    return "/bbs/" in low or "imgheybox" in low


def build_post_text(post: "XhhPost") -> str:
    """把帖子组织成适合发群的文本。"""
    if post is None:
        return ""

    lines = []
    if post.title:
        lines.append(f"【小黑盒】{post.title}")
    if post.author:
        who = post.author
        if post.publish_time:
            who += f" · {post.publish_time}"
        lines.append(who)
    if post.desc:
        d = post.desc.strip()
        if len(d) > 240:
            d = d[:240] + "…"
        lines.append("")
        lines.append(d)
    if post.images:
        lines.append("")
        lines.append(f"（共 {len(post.images)} 张图）")
    return "\n".join(lines).strip()


async def parse_xiaoheihe(url: str, *, cookie: str = "", max_images: int = 9) -> "XhhPost | None":
    """解析一个小黑盒链接。

    Returns:
        XhhPost；失败返回 None。
    """
    if extract_link_id is None or fetch_post is None:
        logger.warning("[xhh] 解析模块缺失")
        return None

    lid = extract_link_id(url)
    if not lid:
        logger.info(f"[xhh] 无法从 URL 提取 link_id: {url[:80]}")
        return None

    logger.info(f"[xhh] 开始解析 link_id={lid}")
    try:
        post = await fetch_post(lid, cookie=cookie)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[xhh] 解析异常: {exc}")
        return None

    if post is None:
        logger.warning(f"[xhh] 解析失败 link_id={lid}")
        return None

    # 过滤干扰图，限制数量
    if post.images:
        content = [u for u in post.images if _is_content_image(u)]
        post.images = (content or post.images)[:max_images]

    # 时间戳转可读
    if post.publish_time and str(post.publish_time).isdigit():
        try:
            import datetime

            ts = int(post.publish_time)
            dt = datetime.datetime.fromtimestamp(ts)
            post.publish_time = dt.strftime("%Y-%m-%d %H:%M")
        except (ValueError, OSError):
            pass

    logger.info(
        f"[xhh] 解析成功: 「{post.title[:30]}」 作者={post.author} 图={len(post.images)}"
    )
    return post

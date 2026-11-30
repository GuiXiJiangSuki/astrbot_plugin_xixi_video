"""用无头浏览器直接抓小黑盒内容（不自己算签名）。

思路
────
小黑盒的签名依赖浏览器环境（WebGL/Canvas 指纹进 nonce），
在 Python 里复现风险高、易失效。
最稳的做法：让真实浏览器打开页面，它自己发合法请求，
我们只负责从渲染后的 DOM / 网络响应里取数据。

代价：每个链接约 3~6 秒。
"""

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any

try:
    from astrbot.api import logger
except ImportError:
    import logging

    logger = logging.getLogger("astrbot.video_analysis")


@dataclass
class XhhPost:
    link_id: str = ""
    title: str = ""
    desc: str = ""
    author: str = ""
    author_id: str = ""
    publish_time: str = ""
    images: list[str] = field(default_factory=list)
    video_url: str = ""
    comments: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def has_media(self) -> bool:
        return bool(self.images or self.video_url)


_LID_PATH_RE = re.compile(
    r"(?:xiaoheihe\.cn|heybox\.com)/(?:app/)?(?:bbs/)?(?:link|share)/([0-9a-zA-Z]{6,})"
)
# 卡片 jump_url 形式：...?link_id=xxxx&...
_LID_QUERY_RE = re.compile(r"[?&]link_id=([0-9a-zA-Z]{6,})")


def extract_link_id(url: str) -> str:
    """从各种小黑盒 URL 形态里提取 link_id。

    支持：
      * https://www.xiaoheihe.cn/app/bbs/link/<id>
      * https://xiaoheihe.cn/share/<id>
      * https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?...&link_id=<id>&...
    """
    s = str(url or "")
    m = _LID_PATH_RE.search(s)
    if m:
        return m.group(1)
    m = _LID_QUERY_RE.search(s)
    return m.group(1) if m else ""


async def fetch_post(link_id: str, *, cookie: str = "", timeout_ms: int = 40000) -> XhhPost | None:
    """用无头浏览器打开帖子页，抓取数据。"""
    from playwright.async_api import async_playwright

    url = f"https://www.xiaoheihe.cn/app/bbs/link/{link_id}"
    api_payload: dict[str, Any] = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        try:
            ctx = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                viewport={"width": 1440, "height": 900},
            )

            if cookie:
                jar = []
                for part in cookie.split(";"):
                    part = part.strip()
                    if "=" not in part:
                        continue
                    k, v = part.split("=", 1)
                    jar.append(
                        {"name": k, "value": v, "domain": ".xiaoheihe.cn", "path": "/"}
                    )
                if jar:
                    await ctx.add_cookies(jar)

            page = await ctx.new_page()

            # 反自动化检测
            try:
                await page.add_init_script(
                    """
                    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                    Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN','zh']});
                    Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
                    window.chrome = window.chrome || {runtime: {}};
                    """
                )
            except Exception:
                pass

            # 拦 link/tree 的 JSON 响应
            async def on_response(resp):
                try:
                    if "api.xiaoheihe.cn" in resp.url and "link/tree" in resp.url:
                        body = await resp.json()
                        if body.get("status") == "ok" and (body.get("result") or {}).get("link"):
                            api_payload.update(body)
                except Exception:
                    pass

            page.on("response", on_response)

            # 先访问首页建立会话，再进帖子页（更像真人）
            try:
                await page.goto(
                    "https://www.xiaoheihe.cn/",
                    wait_until="domcontentloaded",
                    timeout=timeout_ms,
                )
                await page.wait_for_timeout(1200)
            except Exception as e:
                logger.debug(f"[xhh] 首页预热失败: {e}")

            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as e:
                logger.debug(f"[xhh] goto 警告: {e}")

            # 等接口返回（最多 20 秒）
            for _ in range(40):
                if api_payload:
                    break
                await page.wait_for_timeout(500)

            post = XhhPost(link_id=link_id)

            # ── 优先用接口数据 ──
            if api_payload:
                res = api_payload.get("result") or {}
                lk = res.get("link") or {}
                post.title = str(lk.get("title") or "")
                post.desc = str(lk.get("description") or "")
                u = lk.get("user") or {}
                post.author = str(u.get("username") or "")
                post.author_id = str(u.get("userid") or "")
                post.publish_time = str(lk.get("create_at") or "")

                # 图片：正文 HTML 在 text 字段里（[{text: "<p>...<img src=...>"}]）
                html_parts: list[str] = []
                raw_text = lk.get("text")
                if isinstance(raw_text, list):
                    for seg in raw_text:
                        if isinstance(seg, dict):
                            html_parts.append(str(seg.get("text") or ""))
                        elif isinstance(seg, str):
                            html_parts.append(seg)
                elif isinstance(raw_text, str):
                    html_parts.append(raw_text)
                html = "\n".join(html_parts)

                # ── 收集正文图片 ──
                # 同一张图在小黑盒里会以多种 URL 出现：
                #   imgheybox.max-c.com/bbs/.../<hash>/thumb.png
                #   imgheybox1.max-c.com/bbs/.../<hash>/thumb.png?imageMogr2/...
                # 所以必须按 **图片哈希** 去重，不能按完整 URL 比。
                seen_hashes: dict[str, str] = {}

                def _img_hash(u: str) -> str:
                    """从 URL 里取图片唯一哈希（路径里那串 32 位 hex）。"""
                    m = re.search(
                        r"/([0-9a-f]{16,})(?:/|\.|\?|$)", u.split("?")[0], re.I
                    )
                    if m:
                        return m.group(1).lower()
                    # 退化：用路径（去掉查询参数和末尾斜杠）
                    return u.split("?")[0].rstrip("\\/").lower()

                def _add_img(u: str) -> None:
                    u = u.strip().rstrip("\\").strip()
                    if u.startswith("//"):
                        u = "https:" + u
                    if not u.startswith("http"):
                        return
                    h = _img_hash(u)
                    prev = seen_hashes.get(h)
                    if prev is None:
                        seen_hashes[h] = u
                    else:
                        # 已有同图：优先保留不带 imageMogr2 参数的（原图）
                        if "imageMogr2" in prev and "imageMogr2" not in u:
                            seen_hashes[h] = u

                for src in re.findall(
                    r'<img[^>]+src=["\']([^"\']+)["\']', html, re.I
                ):
                    _add_img(src)

                # 兜底：直接扫 max-c 图床链接
                if not seen_hashes:
                    for src in re.findall(
                        r'https://imgheybox\d*\.max-c\.com/[^\s"\'<>\\\\]+', html
                    ):
                        _add_img(src)

                post.images = list(seen_hashes.values())

                # 视频
                has_video = int(lk.get("has_video") or 0)
                for m in re.finditer(
                    r'<video[^>]+src=["\']([^"\']+)["\']', html, re.I
                ):
                    post.video_url = m.group(1)
                    break
                if not post.video_url and has_video:
                    for m in re.finditer(
                        r'(https?://[^\s"\'<>]+\.mp4[^\s"\'<>]*)', html
                    ):
                        post.video_url = m.group(1)
                        break

                # 评论
                for cm in (res.get("comments") or [])[:5]:
                    if isinstance(cm, dict):
                        txt = str(cm.get("text") or "")[:80]
                        if txt:
                            post.comments.append(txt)

                post.raw = lk

                # ── DOM 兜底：接口没给 text/图片时，从渲染后的页面取 ──
                if not post.images:
                    try:
                        dom_imgs = await page.eval_on_selector_all(
                            "img",
                            """els => els
                                .map(e => e.currentSrc || e.src || '')
                                .filter(s => s && /imgheybox\\d*\\.max-c\\.com/.test(s)
                                             && /\\/bbs\\//.test(s))""",
                        )
                        # 同样按哈希去重，避免不同域名/CDN 变体重复
                        dom_seen: dict[str, str] = {}
                        for u in dom_imgs:
                            u = str(u).split("?")[0].rstrip("\\")
                            if not u.startswith("http"):
                                continue
                            h = _img_hash(u)
                            if h not in dom_seen:
                                dom_seen[h] = u
                        post.images = list(dom_seen.values())
                    except Exception as e:  # noqa: BLE001
                        logger.debug(f"[xhh] DOM 取图失败: {e}")

                logger.info(
                    f"[xhh] 接口解析成功: {post.title[:30]} "
                    f"图{len(post.images)} 视频{'有' if post.video_url else '无'}"
                )
                return post

            # ── 降级：从 DOM 里抓 ──
            logger.info("[xhh] 接口未拦到，改从页面 DOM 提取")
            post.title = (await page.title()) or ""
            try:
                text = await page.inner_text("body")
            except Exception:
                text = ""

            if text:
                lines = [x.strip() for x in text.split("\n") if x.strip()]
                # 标题通常是前几行里最长的一条
                cand = [x for x in lines[:40] if 6 <= len(x) <= 80]
                if cand and not post.title:
                    post.title = cand[0]
                body_start = 0
                for i, ln in enumerate(lines[:60]):
                    if len(ln) > 40:
                        body_start = i
                        break
                if body_start:
                    post.desc = " ".join(lines[body_start : body_start + 12])[:1500]

            # 收集图片
            try:
                imgs = await page.eval_on_selector_all(
                    "img",
                    "els => els.map(e => e.src).filter(s => s && s.includes('max-c.com'))",
                )
                post.images = list(dict.fromkeys(imgs))[:9]
            except Exception:
                pass

            return post if (post.title or post.images) else None

        finally:
            try:
                await browser.close()
            except Exception:
                pass

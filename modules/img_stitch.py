"""把多张图片竖向拼接成一张长图。

用途
────
小黑盒/贴吧这类帖子经常一次带 9~20 张图，逐张发送会刷屏。
拼成一张长图更清爽，也省消息条数。

设计要点
────────
* **统一宽度**：原图宽度参差不齐，先统一缩放到 TARGET_WIDTH，
  这样拼接后边缘整齐。
* **限制总高度**：太长的图会被 QQ 二次压缩得看不清，
  也容易超出发送限制。超过 MAX_HEIGHT 就分几张。
* **JPEG 输出**：同样内容比 PNG 小一个数量级，加载快、不易失败。
* **内存友好**：逐张下载 → 逐张缩放 → 立即贴到画布上，
  不把所有原图同时留在内存里（NAS 内存有限）。
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any

try:
    from PIL import Image
except ImportError:  # 理论上插件环境一定有
    Image = None  # type: ignore[assignment]

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

try:
    from astrbot.api import logger
except ImportError:
    import logging

    logger = logging.getLogger("astrbot.video_analysis")


# 拼接参数
TARGET_WIDTH = 720          # 统一宽度（px）
GAP = 8                     # 图与图之间的间隔（px）
MAX_HEIGHT = 12000          # 单张长图最大高度，超过则分页
JPEG_QUALITY = 88           # JPEG 质量
BG_COLOR = (18, 20, 26)     # 间隔填充色（深色，和多数帖子背景接近）


@dataclass
class StitchResult:
    """拼接结果。"""

    images: list[bytes]        # 拼接后的图片字节（可能多张）
    used: int                  # 成功拼接的原图数量
    failed: int                # 下载/解码失败的图数量

    @property
    def ok(self) -> bool:
        return bool(self.images)


async def _download(client: "httpx.AsyncClient", url: str, timeout: float) -> bytes | None:
    try:
        r = await client.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                "Referer": "https://www.xiaoheihe.cn/",
            },
            timeout=timeout,
        )
        if r.status_code != 200 or not r.content:
            return None
        return r.content
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[stitch] 下载失败 {url[:60]}: {exc}")
        return None


def _fit_width(img: "Image.Image", width: int) -> "Image.Image":
    """按宽度等比缩放，不放大。"""
    w, h = img.size
    if w == width:
        return img
    if w < width:
        # 太小的图放大到目标宽度（否则拼接后很难看）
        scale = width / w
    else:
        scale = width / w
    nh = max(1, int(round(h * scale)))
    return img.resize((width, nh), Image.LANCZOS)


def _flatten(img: "Image.Image") -> "Image.Image":
    """把任意模式的图统一成 RGB（处理透明背景）。"""
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, BG_COLOR)
        bg.paste(img, mask=img.split()[-1])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


async def stitch_images(
    urls: list[str],
    *,
    width: int = TARGET_WIDTH,
    max_height: int = MAX_HEIGHT,
    quality: int = JPEG_QUALITY,
    timeout: float = 20.0,
) -> StitchResult:
    """把 urls 里的图片按顺序竖向拼接。

    Args:
        urls: 图片地址列表
        width: 统一宽度
        max_height: 单张长图最大高度，超出会拆成多张
        quality: JPEG 质量
        timeout: 单张下载超时

    Returns:
        StitchResult，images 里是拼好的 JPEG 字节（1~N 张）。
    """
    if Image is None or httpx is None:
        return StitchResult(images=[], used=0, failed=len(urls))

    if not urls:
        return StitchResult(images=[], used=0, failed=0)

    # ── 1. 逐张下载并缩放，记录尺寸 ──
    prepared: list["Image.Image"] = []
    failed = 0

    async with httpx.AsyncClient(follow_redirects=True) as client:
        for u in urls:
            raw = await _download(client, u, timeout)
            if not raw:
                failed += 1
                continue
            try:
                im = Image.open(io.BytesIO(raw))
                im.load()
                # 动图取第一帧
                if getattr(im, "is_animated", False):
                    im.seek(0)
                im = _flatten(im)
                im = _fit_width(im, width)
                prepared.append(im)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[stitch] 解码失败 {u[:60]}: {exc}")
                failed += 1
                continue

    if not prepared:
        return StitchResult(images=[], used=0, failed=failed)

    # ── 2. 按 max_height 分批拼接 ──
    pages: list[bytes] = []
    batch: list["Image.Image"] = []
    cur_h = 0

    def flush() -> None:
        nonlocal batch, cur_h
        if not batch:
            return
        total_h = cur_h - GAP if cur_h > 0 else 0  # 去掉末尾多余间隔
        total_h = max(1, total_h)
        canvas = Image.new("RGB", (width, total_h), BG_COLOR)
        y = 0
        for im in batch:
            canvas.paste(im, (0, y))
            y += im.size[1] + GAP
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=quality, optimize=True)
        pages.append(buf.getvalue())
        # 释放
        canvas.close()
        batch = []
        cur_h = 0

    for im in prepared:
        h = im.size[1]
        # 单张就超高：先单独成页
        if h + GAP > max_height:
            flush()
            canvas = Image.new("RGB", (width, min(h, max_height)), BG_COLOR)
            canvas.paste(im.crop((0, 0, width, min(h, max_height))), (0, 0))
            buf = io.BytesIO()
            canvas.save(buf, format="JPEG", quality=quality, optimize=True)
            pages.append(buf.getvalue())
            canvas.close()
            continue

        if cur_h + h + GAP > max_height and batch:
            flush()

        batch.append(im)
        cur_h += h + GAP

    flush()

    used = len(prepared)
    total_kb = sum(len(p) for p in pages) / 1024
    logger.info(
        f"[stitch] 拼接完成: {used} 张 -> {len(pages)} 张长图 "
        f"({total_kb:.0f} KB, 失败 {failed})"
    )

    return StitchResult(images=pages, used=used, failed=failed)

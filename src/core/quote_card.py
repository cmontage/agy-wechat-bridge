#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Quote Card Renderer (语录名言图生成器)
Generates mobile-friendly (16:10, ~1.6:1) black-background quote cards that display
100% uncropped in WeChat mobile & desktop chat bubbles, with a compact left avatar,
large crisp white 『quote』 text, and — nickname attribution.
"""

import os
from typing import List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageOps


_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> float:
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        bbox = draw.textbbox((0, 0), text, font=font)
        return float(bbox[2] - bbox[0])


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: float,
) -> List[str]:
    """Wrap CJK/Latin text accurately by pixel width, preserving explicit newlines."""
    lines: List[str] = []
    for raw_para in text.splitlines():
        if not raw_para:
            if lines:
                lines.append("")
            continue
        cur = ""
        for ch in raw_para:
            candidate = cur + ch
            if cur and _text_width(draw, candidate, font) > max_width:
                lines.append(cur)
                cur = ch
            else:
                cur = candidate
        if cur:
            lines.append(cur)
    return lines or [""]


def _build_fallback_avatar(size: Tuple[int, int], nickname: str) -> Image.Image:
    """Create a sleek dark placeholder avatar when a user's avatar cannot be fetched."""
    w, h = size
    img = Image.new("RGB", (w, h), (34, 38, 48))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        shade = int(28 + 20 * (1.0 - abs((y / max(1, h - 1)) - 0.45)))
        draw.line([(0, y), (w, y)], fill=(shade, shade + 4, shade + 12))

    initial = (nickname.strip()[:1] or "友").upper()
    font = _load_font(int(min(w, h) * 0.42))
    bbox = draw.textbbox((0, 0), initial, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((w - tw) / 2, (h - th) / 2 - bbox[1]), initial, font=font, fill=(210, 216, 226))
    return img


def _apply_soft_edge_fade(avatar_rgb: Image.Image) -> Image.Image:
    """
    Fade avatar smoothly into pure black on top, bottom, and right edges (and subtly left)
    so the compact square portrait melts naturally into the black quote card.
    """
    w, h = avatar_rgb.size
    rgba = avatar_rgb.convert("RGBA")
    alpha = Image.new("L", (w, h), 255)
    px = alpha.load()

    def _smooth(t: float) -> float:
        t = max(0.0, min(1.0, t))
        return t * t * (3.0 - 2.0 * t)

    right_fade_start = int(w * 0.56)
    right_span = max(1, w - right_fade_start)
    edge_v = max(1, int(h * 0.14))
    edge_l = max(1, int(w * 0.06))

    for y in range(h):
        fy = 1.0
        if y < edge_v:
            fy = _smooth(y / edge_v)
        elif y >= h - edge_v:
            fy = _smooth((h - 1 - y) / edge_v)

        for x in range(w):
            fx = 1.0
            if x >= right_fade_start:
                fx = _smooth((w - 1 - x) / right_span)
            elif x < edge_l:
                fx = _smooth(x / edge_l)
            px[x, y] = int(round(255 * fx * fy))

    rgba.putalpha(alpha)
    return rgba


def render_quote_card(
    quote_text: str,
    nickname: str,
    avatar_path: Optional[str] = None,
    output_path: Optional[str] = None,
) -> str:
    """
    Render a mobile-friendly quote card PNG (default 900x560, ~1.6:1 aspect ratio)
    and return its saved file path.
    Designed to display 100% uncropped in both mobile and desktop WeChat chat bubbles.
    """
    clean_quote = (quote_text or "").strip()
    if (clean_quote.startswith("『") and clean_quote.endswith("』")) or (
        clean_quote.startswith("「") and clean_quote.endswith("」")
    ):
        formatted_quote = clean_quote
    else:
        formatted_quote = f"『{clean_quote}』"

    clean_nick = (nickname or "").strip() or "群友"
    if len(clean_nick) > 22:
        clean_nick = clean_nick[:21] + "…"

    # 900x560 (~1.61:1) stays safely below WeChat mobile's ~1.8:1 thumbnail crop threshold
    width = 900
    base_height = 560
    avatar_x = 18
    avatar_size = 250  # Compact portrait (~28% of card width) so text gets ~65% width
    pad_left = avatar_x + avatar_size + 14  # 282px
    pad_right = 54
    text_max_w = width - pad_left - pad_right  # 564px

    tmp_img = Image.new("RGB", (10, 10), (0, 0, 0))
    tmp_draw = ImageDraw.Draw(tmp_img)

    chosen_font = _load_font(52)
    chosen_lines: List[str] = []
    line_h = int(52 * 1.45)

    for sz in (56, 48, 42, 36, 32, 28):
        fnt = _load_font(sz)
        single_lines = _wrap_text(tmp_draw, formatted_quote, fnt, text_max_w)
        if len(single_lines) == 1:
            lines = single_lines
        else:
            lines = _wrap_text(tmp_draw, "\u3000\u3000" + formatted_quote, fnt, text_max_w)

        lh = int(sz * 1.45)
        total_h = len(lines) * lh
        if total_h <= (base_height - 170) or sz == 28:
            chosen_font = fnt
            chosen_lines = lines
            line_h = lh
            break

    needed_h = len(chosen_lines) * line_h + 180
    height = max(base_height, min(needed_h, 960))

    # Pure black canvas
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 255))

    # Load and fit compact square avatar on the left (vertically centered)
    avatar_img: Optional[Image.Image] = None
    if avatar_path and os.path.exists(avatar_path):
        try:
            with Image.open(avatar_path) as raw_av:
                avatar_img = ImageOps.fit(
                    raw_av.convert("RGB"),
                    (avatar_size, avatar_size),
                    Image.Resampling.LANCZOS,
                )
        except Exception:
            avatar_img = None

    if avatar_img is None:
        avatar_img = _build_fallback_avatar((avatar_size, avatar_size), clean_nick)

    feathered = _apply_soft_edge_fade(avatar_img)
    avatar_y = max(24, (height - avatar_size) // 2 - 10)
    canvas.alpha_composite(feathered, (avatar_x, avatar_y))

    # Draw quote text cleanly inside safe margins
    draw = ImageDraw.Draw(canvas)
    quote_block_h = len(chosen_lines) * line_h
    top_zone_top = 52
    top_zone_bottom = height - 112
    y_start = top_zone_top + max(0, (top_zone_bottom - top_zone_top - quote_block_h) // 2)

    is_single_line = len(chosen_lines) == 1
    for idx, line in enumerate(chosen_lines):
        y = y_start + idx * line_h
        if is_single_line:
            lw = _text_width(draw, line, chosen_font)
            x = pad_left + max(0.0, (text_max_w - lw) / 2.0)
        else:
            x = float(pad_left)
        draw.text((x, y), line, font=chosen_font, fill=(255, 255, 255, 255))

    # Draw bottom-right attribution well inside safe margins for mobile bubble preview
    attr_text = f"— {clean_nick}"
    attr_font = _load_font(32)
    attr_w = _text_width(draw, attr_text, attr_font)
    attr_x = max(float(pad_left), width - pad_right - attr_w)
    attr_y = height - 82
    draw.text((attr_x, attr_y), attr_text, font=attr_font, fill=(230, 230, 230, 255))

    if not output_path:
        import tempfile
        import time
        out_dir = os.path.join(tempfile.gettempdir(), "agy_quote_cards")
        os.makedirs(out_dir, exist_ok=True)
        output_path = os.path.join(out_dir, f"quote_{int(time.time() * 1000)}.png")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    canvas.convert("RGB").save(output_path, "PNG", optimize=True)
    return output_path

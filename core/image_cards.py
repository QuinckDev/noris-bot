import io
import os
from pathlib import Path
from typing import Sequence
from PIL import Image, ImageDraw, ImageFont, ImageOps

BASE_DIR = Path(__file__).resolve().parent.parent

# Палитра в тёмном матовом стиле (как на референсах)
BG_COLOR = (15, 16, 20)
PANEL_BG = (23, 25, 31)
CARD_BG = (30, 33, 41)
BORDER_COLOR = (48, 52, 64)
TEXT_PRIMARY = (244, 246, 250)
TEXT_SECONDARY = (154, 161, 178)
TEXT_MUTED = (110, 117, 134)

BRANCH_ACCENTS: dict[str, tuple[int, int, int]] = {
    "moderator": (235, 78, 95),
    "support": (86, 178, 255),
    "creative": (240, 88, 152),
    "closemod": (118, 224, 146),
    "eventsmod": (250, 186, 72),
    "mafiamod": (176, 120, 255),
}

STATUS_COLORS: dict[str, tuple[int, int, int]] = {
    "Активен": (74, 222, 128),
    "В отпуске": (250, 204, 21),
    "Отгул": (96, 165, 250),
    "Неактивен": (148, 163, 184),
}

_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

REGULAR_FONT_PATHS = [
    str(BASE_DIR / "assets" / "fonts" / "Inter-Regular.ttf"),
    str(BASE_DIR / "assets" / "fonts" / "Montserrat-Regular.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/GoogleSans-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

BOLD_FONT_PATHS = [
    str(BASE_DIR / "assets" / "fonts" / "Inter-Bold.ttf"),
    str(BASE_DIR / "assets" / "fonts" / "Montserrat-Bold.ttf"),
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]


def _load_font(size: int, *, bold: bool = False):
    key = ("bold" if bold else "regular", size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    paths = BOLD_FONT_PATHS if bold else REGULAR_FONT_PATHS
    for p in paths:
        if os.path.isfile(p):
            try:
                f = ImageFont.truetype(p, size=size)
                _FONT_CACHE[key] = f
                return f
            except OSError:
                continue
    fallback = ImageFont.load_default()
    _FONT_CACHE[key] = fallback
    return fallback


async def fetch_image_bytes(url: str | None) -> bytes | None:
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    if len(data) <= 8 * 1024 * 1024:
                        return data
    except Exception:
        return None
    return None


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> str:
    text = " ".join((text or "").splitlines()).strip()
    if not text:
        return "—"
    if draw.textlength(text, font=font) <= max_width:
        return text
    out = text
    while len(out) > 1 and draw.textlength(out + "…", font=font) > max_width:
        out = out[:-1]
    return out.rstrip() + "…"


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, max_lines: int = 4) -> list[str]:
    words = (text or "").replace("\n", " \n ").split()
    lines: list[str] = []
    cur = ""
    for w in words:
        if w == "\n":
            lines.append(cur)
            cur = ""
            if len(lines) >= max_lines:
                break
            continue
        candidate = f"{cur} {w}".strip()
        if draw.textlength(candidate, font=font) <= max_width:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if not lines:
        return ["—"]
    if len(lines) == max_lines:
        lines[-1] = _truncate(draw, lines[-1], font, max_width)
    return lines


def _make_circle_avatar(avatar_bytes: bytes | None, size: int, fallback_letter: str, accent: tuple[int, int, int]) -> Image.Image:
    if avatar_bytes:
        try:
            img = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
            img = ImageOps.fit(img, (size, size), method=Image.Resampling.LANCZOS)
        except Exception:
            img = None
    else:
        img = None

    if img is None:
        img = Image.new("RGBA", (size, size), (*accent, 255))
        d = ImageDraw.Draw(img)
        f = _load_font(int(size * 0.45), bold=True)
        ch = (fallback_letter or "N")[0].upper()
        bbox = d.textbbox((0, 0), ch, font=f)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text(((size - tw) / 2, (size - th) / 2 - bbox[1] / 2), ch, fill=TEXT_PRIMARY, font=f)

    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((0, 0, size - 1, size - 1), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _draw_dot_grid(canvas: Image.Image):
    draw = ImageDraw.Draw(canvas)
    w, h = canvas.size
    for y in range(18, h, 22):
        for x in range(18, w, 22):
            draw.point((x, y), fill=(27, 29, 36))


def _save_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ==============================================================================
# 1. Staff Profile Card PNG (for all 6 branches)
# ==============================================================================

def render_staff_profile_card(
    *,
    branch_key: str,
    branch_title: str,
    branch_code: str,
    staff_number: int,
    username: str,
    display_name: str,
    user_id: int,
    status_raw: str,
    days_on_branch: int,
    level: int,
    rating: float,
    currency_name: str,
    points: int,
    salary: int,
    warns: int,
    max_warns: int,
    verbal_warns: int,
    voice_str: str,
    stat_items: Sequence[tuple[str, str]],
    week_cells: Sequence[tuple[str, str, bool]],
    week_points: int,
    weekly_norm: int,
    avatar_bytes: bytes | None = None,
    has_role: bool = True,
) -> bytes:
    W = 1040
    stat_rows = max(1, (len(stat_items) + 2) // 3)
    H = 470 + stat_rows * 68 + 145

    accent = BRANCH_ACCENTS.get(branch_key, (235, 78, 95))
    status_col = STATUS_COLORS.get(status_raw, (148, 163, 184))

    canvas = Image.new("RGBA", (W, H), (*BG_COLOR, 255))
    _draw_dot_grid(canvas)
    draw = ImageDraw.Draw(canvas)

    # Outer main card
    draw.rounded_rectangle((18, 18, W - 18, H - 18), radius=24, fill=PANEL_BG, outline=BORDER_COLOR, width=2)
    # Top thin accent bar
    draw.rounded_rectangle((42, 18, 220, 23), radius=3, fill=accent)

    # Avatar + status dot
    av_size = 112
    av_x, av_y = 46, 46
    draw.ellipse((av_x - 4, av_y - 4, av_x + av_size + 4, av_y + av_size + 4), outline=accent, width=3)
    avatar = _make_circle_avatar(avatar_bytes, av_size, display_name, accent)
    canvas.paste(avatar, (av_x, av_y), avatar)
    draw.ellipse((av_x + av_size - 24, av_y + av_size - 24, av_x + av_size + 2, av_y + av_size + 2), fill=PANEL_BG)
    draw.ellipse((av_x + av_size - 20, av_y + av_size - 20, av_x + av_size - 2, av_y + av_size - 2), fill=status_col)

    f_title = _load_font(30, bold=True)
    f_sub = _load_font(17, bold=False)
    f_badge = _load_font(15, bold=True)
    f_sec = _load_font(18, bold=True)
    f_lbl = _load_font(14, bold=False)
    f_val = _load_font(22, bold=True)
    f_small = _load_font(13, bold=False)

    # Name & handle
    name_x = av_x + av_size + 26
    shown_name = _truncate(draw, display_name, f_title, 440)
    draw.text((name_x, 50), shown_name, fill=TEXT_PRIMARY, font=f_title)
    draw.text((name_x, 89), f"@{username}  •  ID {user_id}", fill=TEXT_SECONDARY, font=f_sub)

    # Status pill + days pill
    pill_y = 122
    st_text = status_raw if has_role else "Архив (снят)"
    st_w = int(draw.textlength(st_text, font=f_badge)) + 34
    draw.rounded_rectangle((name_x, pill_y, name_x + st_w, pill_y + 30), radius=15, fill=CARD_BG, outline=BORDER_COLOR, width=1)
    draw.ellipse((name_x + 11, pill_y + 10, name_x + 21, pill_y + 20), fill=status_col)
    draw.text((name_x + 27, pill_y + 6), st_text, fill=TEXT_PRIMARY, font=f_badge)

    days_text = f"На ветке: {days_on_branch} дн."
    dx = name_x + st_w + 10
    dw = int(draw.textlength(days_text, font=f_badge)) + 26
    draw.rounded_rectangle((dx, pill_y, dx + dw, pill_y + 30), radius=15, fill=CARD_BG, outline=BORDER_COLOR, width=1)
    draw.text((dx + 13, pill_y + 6), days_text, fill=TEXT_SECONDARY, font=f_badge)

    # Top-right branch badge
    br_text = f"{branch_title.upper()}  •  {branch_code} #{staff_number}"
    br_w = int(draw.textlength(br_text, font=f_badge)) + 32
    draw.rounded_rectangle((W - 46 - br_w, 48, W - 46, 82), radius=12, fill=CARD_BG, outline=accent, width=2)
    draw.text((W - 46 - br_w + 16, 56), br_text, fill=TEXT_PRIMARY, font=f_badge)

    # Level & Rating right sub-badge
    meta_right = f"LVL {level}   •   Рейтинг {rating:.1f}"
    mr_w = int(draw.textlength(meta_right, font=f_badge)) + 28
    draw.rounded_rectangle((W - 46 - mr_w, 92, W - 46, 124), radius=12, fill=CARD_BG, outline=BORDER_COLOR, width=1)
    draw.text((W - 46 - mr_w + 14, 99), meta_right, fill=TEXT_SECONDARY, font=f_badge)

    # Divider
    draw.line((46, 180, W - 46, 180), fill=BORDER_COLOR, width=1)

    # 4 Main KPI Tiles
    kpis = [
        (currency_name, f"{points:,}".replace(",", " "), accent),
        ("Зарплата", f"{salary:,}".replace(",", " "), (118, 224, 146)),
        ("Выговоры / Устные", f"{warns}/{max_warns}  •  {verbal_warns}/2", (245, 110, 110) if warns > 0 else TEXT_PRIMARY),
        ("Онлайн в войсе", voice_str, (96, 165, 250)),
    ]
    tile_gap = 16
    tile_w = (W - 92 - tile_gap * 3) // 4
    tile_y = 200
    tile_h = 92
    for i, (lbl, val, vcol) in enumerate(kpis):
        tx = 46 + i * (tile_w + tile_gap)
        draw.rounded_rectangle((tx, tile_y, tx + tile_w, tile_y + tile_h), radius=16, fill=CARD_BG, outline=BORDER_COLOR, width=1)
        draw.text((tx + 18, tile_y + 16), _truncate(draw, lbl, f_lbl, tile_w - 32), fill=TEXT_SECONDARY, font=f_lbl)
        draw.text((tx + 18, tile_y + 44), _truncate(draw, val, f_val, tile_w - 32), fill=vcol, font=f_val)

    # Branch Stats Section
    sec_y = tile_y + tile_h + 26
    draw.text((46, sec_y), f"Статистика ветки ({branch_title})", fill=TEXT_PRIMARY, font=f_sec)
    grid_y = sec_y + 34
    col_gap = 16
    col_w = (W - 92 - col_gap * 2) // 3
    row_h = 56
    for idx, (s_lbl, s_val) in enumerate(stat_items):
        r = idx // 3
        c = idx % 3
        sx = 46 + c * (col_w + col_gap)
        sy = grid_y + r * (row_h + 12)
        draw.rounded_rectangle((sx, sy, sx + col_w, sy + row_h), radius=14, fill=CARD_BG, outline=BORDER_COLOR, width=1)
        draw.text((sx + 16, sy + 18), _truncate(draw, s_lbl, f_lbl, col_w - 96), fill=TEXT_SECONDARY, font=f_lbl)
        vw = draw.textlength(s_val, font=f_sec)
        draw.text((sx + col_w - 16 - vw, sy + 16), s_val, fill=TEXT_PRIMARY, font=f_sec)

    # Weekly Norm Calendar
    cal_y = grid_y + stat_rows * (row_h + 12) + 22
    draw.line((46, cal_y - 12, W - 46, cal_y - 12), fill=BORDER_COLOR, width=1)

    norm_ratio = min(1.0, week_points / max(1, weekly_norm))
    draw.text((46, cal_y), "Календарь нормы (Пн–Вс)", fill=TEXT_PRIMARY, font=f_sec)
    norm_txt = f"Неделя: {week_points} / {weekly_norm} ({int(norm_ratio * 100)}%)"
    nt_w = draw.textlength(norm_txt, font=f_badge)
    draw.text((W - 46 - nt_w, cal_y + 3), norm_txt, fill=accent if norm_ratio < 1.0 else (74, 222, 128), font=f_badge)

    # Progress bar
    bar_y = cal_y + 32
    bar_w = W - 92
    draw.rounded_rectangle((46, bar_y, 46 + bar_w, bar_y + 10), radius=5, fill=(38, 41, 52))
    fill_w = max(10, int(bar_w * norm_ratio)) if week_points > 0 else 0
    if fill_w > 0:
        draw.rounded_rectangle((46, bar_y, 46 + fill_w, bar_y + 10), radius=5, fill=(74, 222, 128) if norm_ratio >= 1.0 else accent)

    # 7 Day Pills
    day_y = bar_y + 24
    day_gap = 12
    day_w = (W - 92 - day_gap * 6) // 7
    day_h = 62
    for i, (d_lbl, d_val, is_active) in enumerate(week_cells[:7]):
        dx = 46 + i * (day_w + day_gap)
        outline = accent if is_active else BORDER_COLOR
        draw.rounded_rectangle((dx, day_y, dx + day_w, day_y + day_h), radius=12, fill=CARD_BG, outline=outline, width=2 if is_active else 1)
        lw = draw.textlength(d_lbl, font=f_small)
        draw.text((dx + (day_w - lw) / 2, day_y + 10), d_lbl, fill=TEXT_SECONDARY, font=f_small)
        vw = draw.textlength(d_val, font=f_badge)
        draw.text((dx + (day_w - vw) / 2, day_y + 33), _truncate(draw, d_val, f_badge, day_w - 12), fill=TEXT_PRIMARY if is_active else TEXT_MUTED, font=f_badge)

    return _save_png(canvas)


# ==============================================================================
# 2. Love Profile Card PNG (/love-profile)
# ==============================================================================

def render_love_profile_card(
    *,
    marriage_id: int,
    name1: str,
    name2: str,
    days_together: int,
    married_date: str,
    love_balance: str,
    voice_str: str,
    room_name: str,
    room_status: str,
    bio: str = "",
    avatar1_bytes: bytes | None = None,
    avatar2_bytes: bytes | None = None,
) -> bytes:
    W, H = 980, 480
    accent = (242, 92, 134)

    canvas = Image.new("RGBA", (W, H), (*BG_COLOR, 255))
    _draw_dot_grid(canvas)
    draw = ImageDraw.Draw(canvas)

    draw.rounded_rectangle((18, 18, W - 18, H - 18), radius=24, fill=PANEL_BG, outline=BORDER_COLOR, width=2)
    draw.rounded_rectangle((W // 2 - 90, 18, W // 2 + 90, 23), radius=3, fill=accent)

    f_title = _load_font(26, bold=True)
    f_sub = _load_font(16, bold=False)
    f_lbl = _load_font(14, bold=False)
    f_val = _load_font(20, bold=True)
    f_badge = _load_font(14, bold=True)

    # Top header tag
    tag = f"ЛЮБОВНЫЙ ПРОФИЛЬ  •  #{marriage_id}"
    tw = draw.textlength(tag, font=f_badge)
    draw.text(((W - tw) / 2, 38), tag, fill=accent, font=f_badge)

    # Dual avatars centered
    av_size = 112
    cy = 72
    cx1 = W // 2 - 155
    cx2 = W // 2 + 43

    draw.ellipse((cx1 - 4, cy - 4, cx1 + av_size + 4, cy + av_size + 4), outline=accent, width=3)
    draw.ellipse((cx2 - 4, cy - 4, cx2 + av_size + 4, cy + av_size + 4), outline=accent, width=3)
    av1 = _make_circle_avatar(avatar1_bytes, av_size, name1, accent)
    av2 = _make_circle_avatar(avatar2_bytes, av_size, name2, (165, 110, 255))
    canvas.paste(av1, (cx1, cy), av1)
    canvas.paste(av2, (cx2, cy), av2)

    # Heart connector circle in middle
    hx, hy = W // 2, cy + av_size // 2
    draw.ellipse((hx - 24, hy - 24, hx + 24, hy + 24), fill=CARD_BG, outline=accent, width=2)
    # Draw crisp geometric heart
    draw.ellipse((hx - 11, hy - 9, hx, hy + 2), fill=accent)
    draw.ellipse((hx, hy - 9, hx + 11, hy + 2), fill=accent)
    draw.polygon([(hx - 11, hy - 1), (hx + 11, hy - 1), (hx, hy + 12)], fill=accent)

    # Couple names
    couple_txt = f"{_truncate(draw, name1, f_title, 340)}  &  {_truncate(draw, name2, f_title, 340)}"
    cw = draw.textlength(couple_txt, font=f_title)
    draw.text(((W - cw) / 2, 198), couple_txt, fill=TEXT_PRIMARY, font=f_title)

    # Bio or date subtitle
    sub_line = f"«{_truncate(draw, bio, f_sub, W - 120)}»" if bio.strip() else f"В браке с {married_date}"
    sw = draw.textlength(sub_line, font=f_sub)
    draw.text(((W - sw) / 2, 236), sub_line, fill=TEXT_SECONDARY, font=f_sub)

    draw.line((46, 274, W - 46, 274), fill=BORDER_COLOR, width=1)

    # 4 metric tiles (2x2)
    tiles = [
        ("Вместе", f"{days_together} дн. (с {married_date})", accent),
        ("Семейный банк", love_balance, (118, 224, 146)),
        ("Совместный войс", voice_str, (96, 165, 250)),
        (f"Лаврума: {room_name}", room_status, TEXT_PRIMARY),
    ]
    gap = 16
    tw_box = (W - 92 - gap) // 2
    th_box = 72
    for idx, (lbl, val, col) in enumerate(tiles):
        r, c = divmod(idx, 2)
        tx = 46 + c * (tw_box + gap)
        ty = 294 + r * (th_box + 14)
        draw.rounded_rectangle((tx, ty, tx + tw_box, ty + th_box), radius=16, fill=CARD_BG, outline=BORDER_COLOR, width=1)
        draw.text((tx + 18, ty + 13), _truncate(draw, lbl, f_lbl, tw_box - 36), fill=TEXT_SECONDARY, font=f_lbl)
        draw.text((tx + 18, ty + 37), _truncate(draw, val, f_val, tw_box - 36), fill=col, font=f_val)

    return _save_png(canvas)


# ==============================================================================
# 3. Economy / Online Profile Card PNG (/balance, /online)
# ==============================================================================

def render_economy_profile_card(
    *,
    title: str,
    username: str,
    display_name: str,
    user_id: int,
    balance_text: str,
    balance_rank: int,
    voice_str: str,
    voice_rank: int,
    messages_text: str,
    status_note: str,
    avatar_bytes: bytes | None = None,
) -> bytes:
    W, H = 940, 360
    accent = (250, 186, 72)

    canvas = Image.new("RGBA", (W, H), (*BG_COLOR, 255))
    _draw_dot_grid(canvas)
    draw = ImageDraw.Draw(canvas)

    draw.rounded_rectangle((18, 18, W - 18, H - 18), radius=24, fill=PANEL_BG, outline=BORDER_COLOR, width=2)
    draw.rounded_rectangle((42, 18, 210, 23), radius=3, fill=accent)

    av_size = 104
    av_x, av_y = 46, 46
    draw.ellipse((av_x - 4, av_y - 4, av_x + av_size + 4, av_y + av_size + 4), outline=accent, width=3)
    av = _make_circle_avatar(avatar_bytes, av_size, display_name, accent)
    canvas.paste(av, (av_x, av_y), av)

    f_title = _load_font(28, bold=True)
    f_sub = _load_font(16, bold=False)
    f_badge = _load_font(14, bold=True)
    f_lbl = _load_font(14, bold=False)
    f_val = _load_font(22, bold=True)

    nx = av_x + av_size + 24
    draw.text((nx, 52), _truncate(draw, display_name, f_title, 440), fill=TEXT_PRIMARY, font=f_title)
    draw.text((nx, 89), f"@{username}  •  ID {user_id}", fill=TEXT_SECONDARY, font=f_sub)
    draw.text((nx, 118), _truncate(draw, status_note, f_lbl, 520), fill=TEXT_MUTED, font=f_lbl)

    tag = title.upper()
    tw = int(draw.textlength(tag, font=f_badge)) + 28
    draw.rounded_rectangle((W - 46 - tw, 48, W - 46, 80), radius=12, fill=CARD_BG, outline=accent, width=2)
    draw.text((W - 46 - tw + 14, 55), tag, fill=TEXT_PRIMARY, font=f_badge)

    draw.line((46, 174, W - 46, 174), fill=BORDER_COLOR, width=1)

    tiles = [
        (f"Баланс  •  Топ #{balance_rank}", balance_text, accent),
        (f"Голосовой онлайн  •  Топ #{voice_rank}", voice_str, (96, 165, 250)),
        ("Сообщений в чатах", messages_text, (118, 224, 146)),
    ]
    gap = 16
    tw_box = (W - 92 - gap * 2) // 3
    th_box = 112
    for i, (lbl, val, col) in enumerate(tiles):
        tx = 46 + i * (tw_box + gap)
        ty = 198
        draw.rounded_rectangle((tx, ty, tx + tw_box, ty + th_box), radius=16, fill=CARD_BG, outline=BORDER_COLOR, width=1)
        draw.text((tx + 18, ty + 20), _truncate(draw, lbl, f_lbl, tw_box - 34), fill=TEXT_SECONDARY, font=f_lbl)
        draw.text((tx + 18, ty + 54), _truncate(draw, val, f_val, tw_box - 34), fill=col, font=f_val)

    return _save_png(canvas)


# ==============================================================================
# 4. Afisha Banner Card PNG (used by Creative /afisha-host in Patch B)
# ==============================================================================

def render_afisha_card(
    *,
    brand_name: str,
    title: str,
    description: str,
    hashtags: str,
    reward_text: str,
    duration_text: str,
    poster_bytes: bytes | None = None,
) -> bytes:
    W, H = 960, 440
    canvas = Image.new("RGBA", (W, H), (14, 14, 16, 255))
    _draw_dot_grid(canvas)
    draw = ImageDraw.Draw(canvas)

    # Left poster box (0..410)
    poster_w = 410
    if poster_bytes:
        try:
            poster = Image.open(io.BytesIO(poster_bytes)).convert("RGBA")
            poster = ImageOps.fit(poster, (poster_w, H), method=Image.Resampling.LANCZOS)
            canvas.paste(poster, (0, 0))
        except Exception:
            draw.rectangle((0, 0, poster_w, H), fill=(20, 20, 24))
    else:
        draw.rectangle((0, 0, poster_w, H), fill=(20, 20, 24))

    # Top-left reward & duration pill (like Hanami afisha reference)
    f_pill = _load_font(18, bold=True)
    f_hdr = _load_font(15, bold=True)
    f_tag = _load_font(14, bold=False)
    f_title = _load_font(38, bold=True)
    f_desc = _load_font(16, bold=False)

    rw = max(72, int(draw.textlength(reward_text, font=f_pill)) + 28)
    dw = max(92, int(draw.textlength(duration_text, font=f_pill)) + 28)
    px, py, ph = 22, 22, 42
    draw.rounded_rectangle((px, py, px + rw + dw, py + ph), radius=8, fill=(18, 19, 23, 230), outline=(44, 46, 54), width=1)
    draw.line((px + rw, py + 6, px + rw, py + ph - 6), fill=(52, 55, 64), width=1)
    r_tw = draw.textlength(reward_text, font=f_pill)
    d_tw = draw.textlength(duration_text, font=f_pill)
    draw.text((px + (rw - r_tw) / 2, py + 10), reward_text, fill=(92, 214, 108), font=f_pill)
    draw.text((px + rw + (dw - d_tw) / 2, py + 10), duration_text, fill=TEXT_PRIMARY, font=f_pill)

    # Right info side
    rx = poster_w + 42
    max_w = W - rx - 38
    draw.text((rx, 34), f"Creative {brand_name}", fill=(235, 78, 95), font=f_hdr)
    af_w = draw.textlength("Афиша", font=f_tag)
    draw.text((W - 38 - af_w, 34), "Афиша", fill=TEXT_MUTED, font=f_tag)

    draw.text((rx, 134), _truncate(draw, hashtags or "Мероприятие", f_tag, max_w), fill=TEXT_MUTED, font=f_tag)
    draw.text((rx, 160), _truncate(draw, title, f_title, max_w), fill=TEXT_PRIMARY, font=f_title)

    desc_lines = _wrap_text(draw, description, f_desc, max_w, max_lines=6)
    dy = 218
    for line in desc_lines:
        draw.text((rx, dy), line, fill=TEXT_SECONDARY, font=f_desc)
        dy += 24

    return _save_png(canvas)

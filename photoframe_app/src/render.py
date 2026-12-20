"""Native 800×480 E1002 PNG rendering. Fonts and control text are never dithered."""
from __future__ import annotations

import calendar
import io
import math
import os
import re
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from focal import subject_box
from control import weather_display, DAILY_WORD_COUNT

SIZE = (800, 480)
BLACK = (21, 22, 20)
WHITE = (255, 255, 255)
RED = (160, 55, 48)
YELLOW = (219, 177, 51)
BLUE = (53, 86, 132)
GREEN = (75, 113, 69)
PALETTE = (BLACK, WHITE, RED, YELLOW, BLUE, GREEN)
# Exact RGB888 swatches from Seeedash's E1002 full-color quantizer.
# Keep the artwork's softer aesthetic palette independent.
E1002_BLACK = (0, 0, 0)
E1002_RED = (255, 0, 0)
E1002_YELLOW = (255, 255, 0)
E1002_BLUE = (0, 0, 255)
E1002_GREEN = (0, 255, 0)
INFO_PALETTE = (E1002_BLACK, WHITE, E1002_RED, E1002_YELLOW, E1002_BLUE, E1002_GREEN)
WEEK = "월화수목금토일"
CONDITIONS = {
    "sunny": ("sun", "맑음"), "clear": ("sun", "맑음"), "clear-night": ("sun", "맑음"),
    "partlycloudy": ("part", "구름 조금"), "part": ("part", "구름 조금"),
    "cloudy": ("cloud", "흐림"), "overcast": ("cloud", "흐림"),
    "fog": ("cloud", "안개"), "windy": ("cloud", "바람"),
    "windy-variant": ("cloud", "바람"), "hail": ("snow", "우박"),
    "lightning": ("rain", "번개"), "lightning-rainy": ("rain", "천둥·비"),
    "pouring": ("rain", "강한 비"), "rainy": ("rain", "비"), "rain": ("rain", "비"),
    "snowy": ("snow", "눈"), "snowy-rainy": ("snow", "눈·비"), "snow": ("snow", "눈"),
    "sun": ("sun", "맑음"), "cloud": ("cloud", "흐림"), "exceptional": ("", "특이 기상"),
}


@lru_cache(maxsize=128)
def _font(size: int, bold: bool = False):
    weight = "Bold" if bold else "Regular"
    override = os.environ.get("PHOTOFRAME_FONT_DIR")
    custom = tuple((str(Path(override) / name), index) for name, index in ((f"NotoSansKR-{weight}.ttf", 0), (f"NotoSansKR-{weight}.otf", 0), (f"NotoSansCJK-{weight}.ttc", 1))) if override else ()
    for p, index in (*custom,
        (f"/usr/share/fonts/opentype/noto/NotoSansCJK-{weight}.ttc", 1),
        (f"/usr/share/fonts/noto/NotoSansCJK-{weight}.ttc", 1),
        (f"/usr/share/fonts/noto-cjk/NotoSansCJK-{weight}.ttc", 1),
        (f"/usr/share/fonts/opentype/noto/NotoSansKR-{weight}.otf", 0),
        (f"/usr/share/fonts/truetype/noto/NotoSansKR-{weight}.ttf", 0),
        (f"/app/fonts/NotoSansKR-{weight}.ttf", 0),
    ):
        if Path(p).is_file():
            return ImageFont.truetype(p, size, index=index)
    raise RuntimeError("A Korean Noto Sans CJK font is required")


def _clean(value, limit=800):
    if not isinstance(value, (str, int, float)):
        return ""
    return " ".join(str(value)[:limit].split())


def _rows(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _first(obj, *keys):
    for key in keys:
        if isinstance(obj, dict) and obj.get(key) is not None and obj.get(key) != "":
            return obj[key]
    return None


def _width(s, font):
    return math.ceil(font.getlength(s))


def _short(s, font, width):
    s = _clean(s)
    if _width(s, font) <= width:
        return s
    while s and _width(s + "…", font) > width:
        s = s[:-1]
    return s.rstrip() + "…" if s else ""


def _wrap(text, font, width, count):
    rest = _clean(text)
    out = []
    for i in range(count):
        if not rest:
            break
        if i == count - 1:
            out.append(_short(rest, font, width))
            break
        if _width(rest, font) <= width:
            out.append(rest)
            break
        n = 0
        while n < len(rest) and _width(rest[:n + 1], font) <= width:
            n += 1
        if n == 0:
            break
        # Prefer word breaks, but wrap continuous Korean or overlong words safely.
        p = rest.rfind(" ", 0, n + 1)
        if p >= max(1, n // 2):
            n = p
        out.append(rest[:n].strip())
        rest = rest[n:].lstrip()
    return out


def _png(image):
    dst = io.BytesIO()
    image.save(dst, format="PNG", optimize=True)
    return dst.getvalue()


def _quantized(image, dither, colors=PALETTE):
    palette = Image.new("P", (1, 1))
    palette.putpalette(sum((list(p) for p in colors + (WHITE,) * (256-len(colors))), []))
    return image.quantize(
        palette=palette, dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    ).convert("RGB")


def _info_glyph_mask(text, size, bold, anchor):
    """Rasterize information glyphs at 4x and return a binary coverage mask.
    
    A quarter-pixel outline reinforces small regular strokes; bold glyphs
    need only the tuned coverage threshold. No dithering or grey is emitted.
    The mask is aligned to the native pixel grid and retains the original
    anchor and nominal text size.
    """
    scale = 4
    font = _font(size * scale, bold)
    stroke = 1 if not bold and size <= 18 else 0
    left, top, right, bottom = font.getbbox(text, anchor=anchor, stroke_width=stroke)
    l, t = left // scale - 2, top // scale - 2
    r, b = (right + scale - 1) // scale + 2, (bottom + scale - 1) // scale + 2
    mask = Image.new("L", ((r-l)*scale, (b-t)*scale))
    ImageDraw.Draw(mask).text((-l*scale, -t*scale), text, font=font, fill=255,
                              anchor=anchor, stroke_width=stroke, stroke_fill=255)
    mask = mask.resize((r-l, b-t), Image.Resampling.BOX)
    threshold = 112 if bold else 118
    return mask.point(lambda v: 255 if v >= threshold else 0), l, t


def _label(draw, x, y, text, size, *, bold=False, color=BLACK, anchor="lt", maxw=None, native_info=False):
    font = _font(size, bold)
    text = _clean(text)
    if maxw is not None:
        text = _short(text, font, maxw)
    if text:
        if native_info:
            mask, left, top = _info_glyph_mask(text, size, bold, anchor)
            draw.bitmap((round(x)+left, round(y)+top), mask, fill=color)
        else:
            draw.text((x, y), text, font=font, fill=color, anchor=anchor)


def _fit_info(draw, box, value, maximum, *, minimum=11, bold=True, align="left", color=E1002_BLACK):
    """Fit actual native ink and center it vertically inside existing cell bounds."""
    left, top, right, bottom = box
    text = _clean(value)
    if not text:
        return
    for size in range(maximum, minimum-1, -1):
        candidate = text if size != minimum else _short(text, _font(size, bold), right-left-2)
        if not candidate or _width(candidate, _font(size, bold)) > right-left:
            continue
        mask, _, _ = _info_glyph_mask(candidate, size, bold, "lt")
        bounds = mask.getbbox()
        if not bounds:
            continue
        ink = mask.crop(bounds)
        if ink.width > right-left or ink.height > bottom-top:
            continue
        x = left if align == "left" else right-ink.width if align == "right" else left+(right-left-ink.width)//2
        y = top+(bottom-top-ink.height)//2
        draw.bitmap((x, y), ink, fill=color)
        return size


def _number(value, suffix):
    if isinstance(value, str):
        value = value.strip().removesuffix(suffix).strip()
    try:
        v = float(value)
        return f"{round(v)}{suffix}" if math.isfinite(v) else "–"
    except (ValueError, TypeError, OverflowError):
        return "–"


def _condition(value):
    raw = _clean(value, 33)
    return CONDITIONS.get(raw.lower(), ("", raw if re.search(r"[가-힣]", raw) else ""))


def _icon(draw, x, y, mode, scale=1):
    def sun(xx, yy, k):
        r = 6 * k
        draw.ellipse((round(xx-r), round(yy-r), round(xx+r), round(yy+r)), fill=E1002_YELLOW)
        for n in range(8):
            a = n * math.pi / 4
            draw.line((round(xx+(8*k)*math.cos(a)), round(yy+(8*k)*math.sin(a)),
                       round(xx+(11*k)*math.cos(a)), round(yy+(11*k)*math.sin(a))),
                      fill=E1002_YELLOW, width=max(2, round(k)))

    def cloud(xx, yy, k):
        coords = [(-12, 2), (-10, -2), (-6, -3), (-3, -7), (2, -8),
                  (6, -5), (7, -2), (11, -1), (13, 3), (10, 6), (-9, 6), (-12, 2)]
        p = [(round(xx+a*k), round(yy+b*k)) for a,b in coords]
        draw.polygon(p, fill=WHITE)
        draw.line(p, fill=E1002_BLACK, width=max(2, round(k*1.6)), joint="curve")
    if mode == "sun":
        sun(x, y, scale)
    elif mode:
        if mode == "part":
            sun(x-5*scale, y-5*scale, scale*.82)
        cloud(x+(2*scale if mode == "part" else 0), y, scale)
        if mode in ("rain", "snow"):
            for dx in (-6, 0, 6):
                xx, yy = round(x+dx*scale), round(y+8*scale)
                if mode == "rain":
                    draw.line((xx+1, yy, xx-1, yy+4), fill=E1002_BLACK, width=2)
                else:
                    draw.rectangle((xx, yy+1, xx+1, yy+2), fill=E1002_BLACK)


def _forecast_days(rows, target):
    """Only dated, unique real forecasts; never synthesize dates or empty columns."""
    found={}
    for row in _rows(rows):
        value=_first(row,"date","datetime")
        if not isinstance(value,str): continue
        try:
            day=datetime.fromisoformat(value).date()
        except ValueError:
            continue
        if day<target or _first(row,"condition","high","low","temperature","templow") is None:
            continue
        if day not in found: found[day]=row
    return sorted(found.items())[:7]


def _dashes(draw, x, y, end, *, vertical=False):
    """Make a pale separator using only native black and white pixels."""
    for at in range(y if vertical else x, end+1,4):
        line=(x,at,x,min(at+1,end)) if vertical else (at,y,min(at+1,end),y)
        draw.line(line,fill=E1002_BLACK,width=1)


def _draw_today(draw, x, y, number, color):
    """Center the ink, not the font metrics, in an equal-sized date badge."""
    regular = color == E1002_BLACK
    draw.rounded_rectangle((x-13, y-9, x+13, y+9), radius=3, outline=E1002_BLUE,
                           width=2, fill=E1002_BLUE if regular else None)
    _fit_info(draw, (x-11, y-7, x+12, y+8), number, 19, align="center",
              color=WHITE if regular else color)


def _draw_weather_period(draw, left, right, top, label, period):
    """Draw one 145px column; preserve separate rows for all secondary details."""
    width = right-left
    x = left+width//2
    period = period if isinstance(period, dict) else {}

    def text(dy1, dy2, value, max_size, minimum=11):
        _fit_info(draw, (left+5, top+dy1, right-5, top+dy2), value, max_size,
                  minimum=minimum, align="center")

    text(0, 22, label, 24)
    if not (period.get("condition") or _first(period, "temp", "temperature", "rain",
                                              "precipitation_probability", "humidity", "feels_like") is not None):
        text(29, 67, "예보 없음", 21)
        return
    mode, desc = _condition(period.get("condition"))
    temp = _number(_first(period, "temp", "temperature"), "°")
    rain = _number(_first(period, "rain", "precipitation_probability"), "%")
    humidity = _number(period.get("humidity"), "%")
    feels = _number(period.get("feels_like"), "°")
    approx = "약 " if feels != "–" and period.get("feels_estimate") is True else ""
    icon_space = 65 if mode else 0
    size = next((v for v in range(50, 23, -1) if _width(temp, _font(v, True))+icon_space <= width-12), 24)
    temp_width = _width(temp, _font(size, True))
    row_left = left + (width-temp_width-icon_space+1)//2
    if mode:
        _icon(draw, row_left+30, top+(51 if mode == "part" else 45), mode, 2.10)
    _fit_info(draw, (row_left+icon_space, top+23, row_left+icon_space+temp_width+1, top+68),
              temp, size, minimum=24)
    if desc:
        text(69, 85, desc, 21)
    text(86, 101, f"강수 {rain} · 습도 {humidity}", 18)
    text(102, 118, f"체감 {approx}{feels}", 18)


def render_info(data: dict, settings: dict, now: datetime) -> bytes:
    """Render downloaded information; missing sources are labelled, not synthesized."""
    im = Image.new("RGB", SIZE, WHITE)
    d = ImageDraw.Draw(im)
    words = _rows(data.get("words"))
    children = _rows(data.get("children"))
    weather = data.get("weather")
    target_day,tomorrow = weather_display(now)
    weather = weather if isinstance(weather, dict) and weather.get("date",target_day.isoformat())==target_day.isoformat() else {}
    def rule(x, y, x2, width=1, color=E1002_BLACK):
        d.line((x, y, x2, y), fill=color, width=width)

    # Match the weather rule without changing the text baseline.
    rule(22, 43, 463, 3, E1002_BLUE)
    def f(box, value, size, **kw):
        return _fit_info(d, box, value, size, **kw)

    f((22, 15, 288, 41), "Today's Words", 30)
    f((294, 16, 463, 41), f"{now.month}월 {now.day}일 {WEEK[now.weekday()]}요일", 17, align="right")
    if not words:
        f((23, 73, 460, 105), "아직 영어 단어가 준비되지 않았습니다.", 19)
    for index,item in enumerate(words[:DAILY_WORD_COUNT]):
        y = 49 + 39*index
        if index:
            rule(22, y, 463)
        word = _first(item,"word","term")
        value = _clean(_first(item,"definition","meaning","meaning_en"))
        f((23, y+3, 154, y+36), word, 29, minimum=15, color=E1002_BLUE)
        if value:
            for size in range(19, 13, -1):
                if _width(value, _font(size,True)) <= 298:
                    f((163, y+3, 463, y+36), value, size, minimum=size)
                    break
                lines = _wrap(value, _font(size,True), 298, 2)
                if len(lines)==2 and (not lines[-1].endswith("…") or size==14):
                    for n, phrase in enumerate(lines):
                        f((163, y+2+17*n, 463, y+19+17*n), phrase, size, minimum=14)
                    break

    d.line((473, 20, 473, 204), fill=E1002_BLACK, width=1)
    location = _first(weather, "location") or _first(settings, "weather_location", "location_name")
    weather_title = "※내일날씨" if tomorrow else "오늘 날씨"
    weather_title += f" · {_clean(location, 12)}" if location else ""
    rule(487, 218, 778, 3, E1002_YELLOW)
    temp_hi, temp_lo = _first(weather, "high", "temperature"), _first(weather, "low", "templow")
    pair = f"{_number(temp_hi, '°')} / {_number(temp_lo, '°')}" if temp_hi is not None or temp_lo is not None else ""
    pair_width = min(105, _width(pair, _font(19, True))) if pair else 0
    f((487, 224, 778-pair_width-8, 259), weather_title, 29)
    if pair:
        f((778-pair_width, 224, 778, 259), pair, 19, align="right")
    if not weather:
        f((487, 265, 778, 297), "날씨 정보 없음", 19)
    else:
        _dashes(d, 633, 265, 373, vertical=True)
        for left, right, label, key in ((487, 632, "오전", "am"), (634, 779, "오후", "pm")):
            _draw_weather_period(d, left, right, 263, label, weather.get(key))
        _dashes(d, 487, 382, 778)
        days = _forecast_days(weather.get("days"), target_day)
        for i, (day, entry) in enumerate(days):
            cell = 292 / len(days)
            x = round(487 + (i + .5) * cell)
            hi = _number(_first(entry, "high", "temperature"), "°")
            lo = _number(_first(entry, "low", "templow"), "°")
            f((x-16, 388, x+17, 408), WEEK[day.weekday()], 19, align="center",
              color=E1002_RED if day.weekday() == 6 else E1002_BLUE if day.weekday() == 5 else E1002_BLACK)
            _icon(d, x, 423, _condition(entry.get("condition"))[0], 1.10)
            pair = f"{hi}/{lo}"
            pair_room = round(cell)-3
            f((x-pair_room//2, 439, x+(pair_room+1)//2, 466), pair, 18, minimum=9, align="center")

    rule(22, 218, 463, 3, E1002_GREEN)
    d.rectangle((22, 237, 32, 248), fill=E1002_GREEN)
    f((38, 224, 463, 258), "키즈노트 준비물 & 알림장", 26)
    if not children:
        f((24, 262, 460, 296), "키즈노트 동기화 대기 중", 19)
    for i, child in enumerate(children[:2]):
        y = 268 + i * 99
        who = _clean(_first(child, "name", "display_name"), 16).strip("()")
        due = _clean(child.get("due"), 24)
        supply = child.get("supply")
        if isinstance(supply, dict):
            due = due or _clean(_first(supply, "due", "date"), 24)
            supply = _first(supply, "text", "name", "title")
        urgent = due.casefold().startswith(("오늘", "today")) or due[:10] == now.date().isoformat()
        d.rounded_rectangle((22, y, 463, y+88), radius=4, outline=E1002_RED if urgent else E1002_BLACK, width=2)
        if who:
            f((33, y+4, 110, y+30), who, 22)
        f((114, y+4, 198, y+30), due, 16, color=E1002_RED if urgent else E1002_BLUE)
        f((203, y+4, 451, y+30), supply or "표시할 준비물 없음", 22 if supply else 18)
        rule(33, y+34, 451)
        for n, (key, heading) in enumerate((("report", "알림장 요약"), ("notice", "공지 요약"))):
            value = child.get(key)
            if isinstance(value, dict):
                value = _first(value, "summary", "text", "title")
            f((33, y+38+n*23, 111, y+61+n*23), heading, 15, color=E1002_BLUE if n else E1002_BLACK)
            f((114, y+38+n*23, 451, y+61+n*23), value or "–", 20, minimum=14)

    rule(487, 43, 778, 3, E1002_RED)
    f((487, 14, 650, 41), f"{now.month}월", 31)
    f((660, 14, 778, 41), f"{now.year}년", 17, align="right")
    for i, day in enumerate("일월화수목금토"):
        x = 508+i*42
        f((x-17, 49, x+18, 73), day, 17, align="center",
          color=E1002_RED if i == 0 else E1002_BLUE if i == 6 else E1002_BLACK)
    holidays = {x for x in (data.get("holiday_dates") or []) if isinstance(x, str)}
    for row, week in enumerate(calendar.Calendar(6).monthdayscalendar(now.year, now.month)):
        for col, number in enumerate(week):
            if not number:
                continue
            x, y = 508 + 42*col, 78 + 23*row
            is_holiday = date(now.year, now.month, number).isoformat() in holidays
            color = E1002_RED if is_holiday or col == 0 else E1002_BLUE if col == 6 else E1002_BLACK
            if number == now.day:
                _draw_today(d, x, y+5, number, color)
            else:
                f((x-19, y-5, x+20, y+16), number, 20, align="center", color=color)
    return _png(_quantized(im, False, INFO_PALETTE))


def native_art_png(png):
    """Export the existing palette indices unchanged to Seeedash's canonical RGB swatches."""
    with Image.open(io.BytesIO(png)) as source:
        image = source.convert("RGB")
    colors = image.getcolors(maxcolors=8)
    if colors and all(color in INFO_PALETTE for _, color in colors):
        return png
    # The six authored/dithered art palette indices are already known. Translate
    # them losslessly. No second dithering pass or change to crops/text/layout.
    # Per-channel source values are distinct for the original six art colors.
    tables = []
    for band in range(3):
        lut = list(range(256))
        for old, new in zip(PALETTE, INFO_PALETTE):
            lut[old[band]] = new[band]
        tables.extend(lut)
    remapped = image.point(tables)
    native = remapped.getcolors(maxcolors=8)
    if not native or any(color not in INFO_PALETTE for _, color in native):
        # Defensive fallback only if a previous version's cached art had extra colors.
        remapped = _quantized(image, False, INFO_PALETTE)
    return _png(remapped)


def _option_int(settings, name, default, lower, upper):
    try:
        return max(lower, min(upper, int(settings.get(name, default))))
    except (ValueError, TypeError, OverflowError):
        return default


def _frame_art(source: Image.Image, value) -> Image.Image:
    """Cover at original aspect ratio, preserving an AI-identified subject region."""
    region = subject_box(value)
    method = Image.Resampling.LANCZOS
    if region is None:
        return ImageOps.fit(source, SIZE, method=method, centering=(.5, .5))

    w, h = source.size
    scale = max(SIZE[0] / w, SIZE[1] / h)
    crop_w, crop_h = min(w, SIZE[0] / scale), min(h, SIZE[1] / scale)
    left, top, right, bottom = (region[0]*w, region[1]*h, region[2]*w, region[3]*h)

    x = max(0., min(w - crop_w, (left + right - crop_w) / 2.))
    y = max(0., min(h - crop_h, (top + bottom - crop_h) / 2.))
    return source.resize(SIZE, resample=method, box=(x, y, min(w, x + crop_w), min(h, y + crop_h)))


def _visible_boxes(values, size, crop_region):
    """Project native-image normalized rectangles through the same fill crop."""
    w, h = size
    zoom = max(SIZE[0] / w, SIZE[1] / h)
    cw, ch = min(w,SIZE[0]/zoom), min(h,SIZE[1]/zoom)
    center = subject_box(crop_region)
    cx, cy = ((center[0]+center[2])/2,(center[1]+center[3])/2) if center else (.5,.5)
    ox, oy = max(0.,min(w-cw,cx*w-cw/2)), max(0.,min(h-ch,cy*h-ch/2))
    boxes=[]
    for raw in values:
        rect=subject_box(raw)
        if rect is None:continue
        a,b,c,d=rect
        projected=(max(0.,(a*w-ox)*zoom),max(0.,(b*h-oy)*zoom),
                   min(SIZE[0],(c*w-ox)*zoom),min(SIZE[1],(d*h-oy)*zoom))
        if projected[0]<projected[2] and projected[1]<projected[3]:
            boxes.append(projected)
    return boxes


def _text_side(left, right, boxes, recommended=None):
    def coverage(bounds):
        x,y,r,b=bounds
        return sum(max(0,min(r,c)-max(x,a))*max(0,min(b,d)-max(y,k))
                   for a,k,c,d in boxes)
    if not boxes:
        return recommended if recommended in ("left","right") else "right"
    a,b=coverage(left),coverage(right)
    if a==0 and b==0:return "right"
    if a==b:return recommended if recommended in ("left","right") else "right"
    return "left" if a<b else "right"


def _safe_text_group(group, kind, item, size, crop_region, opaque):
    if not group:return group
    if kind=="title":
        left=[(22,y,s,z,"lt") for _,y,s,z,_ in group]
    else:
        left=[(22,y,s,z,a) for _,y,s,z,a in group]
    d=ImageDraw.Draw(Image.new("L",(1,1)))
    def bounds(lines):
        boxes=[d.textbbox((x,y),s,font=_font(z,True),anchor=a) for x,y,s,z,a in lines]
        margin=8 if opaque else 3
        return min(x[0] for x in boxes)-margin, min(x[1] for x in boxes)-margin, max(x[2] for x in boxes)+margin, max(x[3] for x in boxes)+margin
    rec=item.get(kind+"_side")
    # GPT visual review of today's existing artwork, before the new curator fields.
    if str(item.get("id"))=="14655" and rec not in ("left","right") and not item.get("protected_boxes"):
        return left if kind=="caption" else group
    raw=item.get("protected_boxes")
    raw=raw if isinstance(raw,(list,tuple)) else []
    # Explicit GPT choices on legacy/uncalibrated items take precedence over a
    # coarse subject box. New submissions include small protected regions.
    if not raw and rec not in ("left","right") and item.get("subject_box"):
        raw=[item["subject_box"]]
    boxes=_visible_boxes(raw,size,crop_region)
    return left if _text_side(bounds(left),bounds(group),boxes,rec)=="left" else group


def _art_outline_mask(text, size, anchor):
    """Render the existing two-pixel black outline on the same 4x glyph grid."""
    scale = 4
    stroke = 2 * scale
    font = _font(size * scale, True)
    left, top, right, bottom = font.getbbox(text, anchor=anchor, stroke_width=stroke)
    l, t = left // scale - 2, top // scale - 2
    r, b = (right + scale - 1) // scale + 2, (bottom + scale - 1) // scale + 2
    mask = Image.new("L", ((r-l)*scale, (b-t)*scale))
    ImageDraw.Draw(mask).text((-l*scale, -t*scale), text, font=font, fill=255,
                              anchor=anchor, stroke_width=stroke, stroke_fill=255)
    mask = mask.resize((r-l, b-t), Image.Resampling.BOX)
    return mask.point(lambda v: 255 if v >= 112 else 0), l, t


def render_art(image_bytes: bytes | None, item: dict, settings: dict) -> bytes:
    """Fit a painting, apply optional six-color dithering, then add crisp labels."""
    plate = Image.new("RGB", SIZE, WHITE)
    valid = False
    if image_bytes and len(image_bytes) <= 20_000_000:
        try:
            with Image.open(io.BytesIO(image_bytes)) as source:
                if source.width * source.height <= 34_000_000:
                    region = item.get("subject_box") if settings.get("ai_crop", True) else None
                    upright = ImageOps.exif_transpose(source).convert("RGB")
                    source_size = upright.size
                    framed = _frame_art(upright, region)
                    plate = _quantized(framed, bool(settings.get("dither", True)))
                    valid = True
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
            pass
    if not valid:
        d = ImageDraw.Draw(plate)
        _label(d, 400, 203, "명화를 준비하고 있습니다.", 24, bold=True, anchor="mt")
        _label(d, 400, 240, "다음 화면 갱신 때 다시 확인해 주세요.", 15, anchor="mt")
        return _png(plate)

    opaque = settings.get("art_style") == "black_on_white"
    title_size = _option_int(settings, "title_size", 25, 12, 50)
    desc_size = _option_int(settings, "description_size", 14, 10, 33)
    namesize = max(11, min(20, round(title_size * .62)))
    desc_en_size = max(10, desc_size - 1)
    title = _first(item, "title_ko", "title")
    artist = _clean(_first(item, "artist_ko", "artist"))
    year = _clean(item.get("year"))
    attribution = " · ".join(x for x in (artist, year) if x)
    # Prevent line overflow even at maximum user-selected size.
    top = []
    if title:
        title_lines = _wrap(title, _font(title_size, True), 359, 2)
        for j, text in enumerate(title_lines):
            top.append((778, 22 + j*(title_size+5), text, title_size, "rt"))
        if attribution:
            top.append((778, 31 + len(title_lines)*(title_size+5),
                        _short(attribution, _font(namesize, True), 359), namesize, "rt"))
    elif attribution:
        top.append((778, 22, _short(attribution, _font(namesize, True), 359), namesize, "rt"))

    width = 288 if desc_size <= 16 else 360
    ko = _wrap(_first(item, "description_ko", "summary_ko"), _font(desc_size, True), width, 3)
    en = _wrap(_first(item, "description_en", "summary_en"), _font(desc_en_size, True), width, 3)
    step_ko, step_en = desc_size + 6, desc_en_size + 6
    gap = 7 if ko and en else 0
    total = len(ko)*step_ko + len(en)*step_en + gap
    y = 465 - total
    bottom = []
    for line in ko:
        bottom.append((778-width, y, line, desc_size, "lt"))
        y += step_ko
    y += gap
    for line in en:
        bottom.append((778-width, y, line, desc_en_size, "lt"))
        y += step_en

    if settings.get("gpt_text_position", True):
        top = _safe_text_group(top, "title", item, source_size, region, opaque)
        bottom = _safe_text_group(bottom, "caption", item, source_size, region, opaque)

    fills, outlines = Image.new("L", SIZE), Image.new("L", SIZE)
    fd, od = ImageDraw.Draw(fills), ImageDraw.Draw(outlines)
    draw = ImageDraw.Draw(plate)
    for group in (top, bottom):
        if opaque and group:
            b = [fd.textbbox((x,y), s, font=_font(sz, True), anchor=a) for x,y,s,sz,a in group]
            draw.rounded_rectangle((max(0, min(p[0] for p in b)-8), max(0, min(p[1] for p in b)-7),
                min(799, max(p[2] for p in b)+8), min(479, max(p[3] for p in b)+7)),
                radius=5, fill=WHITE)
        for x,y,s,sz,a in group:
            mask, left, top = _info_glyph_mask(s, sz, True, a)
            fills.paste(255, (x+left,y+top), mask)
            if not opaque:
                mask, left, top = _art_outline_mask(s, sz, a)
                outlines.paste(255, (x+left,y+top), mask)
    threshold = lambda v: 255 if v >= 105 else 0
    if not opaque:
        plate.paste(BLACK, (0,0,*SIZE), outlines.point(threshold))
    plate.paste(BLACK if opaque else WHITE, (0,0,*SIZE), fills.point(threshold))
    return _png(plate)

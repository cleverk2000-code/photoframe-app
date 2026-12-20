import io
import sys
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest.mock import patch
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "photoframe_app/src"))
from render import INFO_PALETTE, E1002_BLUE, E1002_GREEN, E1002_RED, E1002_YELLOW, BLACK, PALETTE, RED, SIZE, WHITE, render_art, render_info, native_art_png


def read_png(blob):
    im = Image.open(io.BytesIO(blob))
    assert im.format == "PNG"
    return im.convert("RGB")


def painting():
    im = Image.new("RGB", (100, 180), (121, 141, 161))
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


class FrameTests(unittest.TestCase):
    def test_info_accepts_full_and_missing_data(self):
        now = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
        blank = read_png(render_info({}, {}, now))
        data = {"words": [{"word": "wonder", "definition": "To think about something you want to know."}],
                "weather": {"am": {"condition": "sunny", "temp": -5, "rain": 5},
                            "pm": {"condition": "rainy", "temp": 4},
                            "days": [{"high": 4, "low": -5, "condition": "cloudy"}] * 7},
                "children": [{"name": "첫째", "supply": "준비물", "due": "오늘", "report": "알림장", "notice": "공지"},
                             {"name": "둘째", "supply": "준비물", "report": "알림장", "notice": "공지"}]}
        panel = read_png(render_info(data, {}, now))
        self.assertEqual(blank.size, SIZE)
        self.assertEqual(panel.size, SIZE)
        self.assertNotEqual(panel.tobytes(), blank.tobytes())
        self.assertEqual(set(c for _,c in panel.getcolors(8)), set(INFO_PALETTE))
        self.assertEqual(panel.getpixel((30,44)), E1002_BLUE)
        self.assertEqual(panel.getpixel((499,44)), E1002_RED)
        self.assertEqual(panel.getpixel((30,219)), E1002_GREEN)
        self.assertEqual(panel.getpixel((499,219)), E1002_YELLOW)
        for chip in (E1002_RED,E1002_YELLOW,E1002_BLUE,E1002_GREEN):
            self.assertGreaterEqual(dict((color,n) for n,color in panel.getcolors(8))[chip],450)
        encoded = Image.open(io.BytesIO(render_info(data, {}, now)))
        self.assertEqual(encoded.mode,"RGB")

    def test_compact_six_week_calendar_centers_today_badge(self):
        from render import E1002_BLACK, _draw_today
        for number in range(1, 32):
            for style in (E1002_BLACK, E1002_RED, E1002_BLUE):
                im = Image.new("RGB", (35, 23), WHITE)
                _draw_today(ImageDraw.Draw(im), 17, 11, number, style)
                ink = WHITE if style == E1002_BLACK else style
                coords = [(x, y) for y in range(5, 18) for x in range(7, 28) if im.getpixel((x, y)) == ink]
                self.assertTrue(coords)
                self.assertLessEqual(abs(min(x for x, _ in coords)+max(x for x, _ in coords)-34), 1)
                self.assertLessEqual(abs(min(y for _, y in coords)+max(y for _, y in coords)-22), 1)
        now = datetime(2026, 8, 31, 16, tzinfo=ZoneInfo("Asia/Seoul"))
        im = read_png(render_info({}, {}, now))
        self.assertEqual(im.getpixel((550,198)), E1002_BLUE)
        self.assertEqual(im.getpixel((550,208)), WHITE)

    def test_large_periods_fit_with_all_seven_days(self):
        from render import _label, _info_glyph_mask, _short, _font
        now = datetime(2026, 12, 20, 15, tzinfo=ZoneInfo("Asia/Seoul"))
        conditions = ("sunny", "partlycloudy", "rainy", "snowy", "cloudy", "알 수 없는 긴 기상 정보")
        for condition in conditions:
            period = {"condition": condition, "temp": -30, "rain": 100, "humidity": 100,
                      "feels_like": -38, "feels_estimate": True}
            weather = {"am": period, "pm": dict(period, temp=40), "high": 40, "low": -30,
                       "days": [{"date": (now.date()+timedelta(days=i)).isoformat(),
                                 "high": -12, "low": -30, "condition": "partlycloudy"} for i in range(7)]}
            with patch("render._label", wraps=_label) as label:
                im = read_png(render_info({"weather": weather}, {}, now))
            self.assertEqual(im.size, SIZE)
            self.assertEqual(sum(c.args[3] == "-12°/-30°" for c in label.call_args_list), 7)
            self.assertEqual(im.getpixel((487,382)), (0,0,0))
            for c in label.call_args_list:
                x, y, value, size = c.args[1:5]
                if 263 <= y <= 367 and "anchor" in c.kwargs:
                    value = _short(value, _font(size, True), c.kwargs["maxw"])
                    mask, a, b = _info_glyph_mask(value, size, True, c.kwargs["anchor"])
                    bounds = mask.getbbox()
                    if bounds is None:
                        continue
                    lx, ly, rx, ry = bounds
                    self.assertGreaterEqual(x+a+lx, 487 if x < 633 else 634)
                    self.assertLessEqual(x+a+rx, 633 if x < 633 else 779)
                    self.assertGreaterEqual(y+b+ly, 263)
                    self.assertLess(y+b+ry, 382)

    def test_glyphs_are_binary_and_used_for_both_modes(self):
        from render import _info_glyph_mask, _label
        mask, _, _ = _info_glyph_mask("알림장 Quiet", 13, False, "lt")
        self.assertEqual(set(mask.getdata()), {0, 255})
        current = Image.new("RGB", (160, 40), WHITE)
        improved = current.copy()
        _label(ImageDraw.Draw(current), 4, 4, "알림장 Quiet", 13, color=BLACK)
        _label(ImageDraw.Draw(improved), 4, 4, "알림장 Quiet", 13, color=BLACK, native_info=True)
        self.assertTrue(set(c for _, c in improved.getcolors(8)) <= {WHITE, BLACK})
        self.assertNotEqual(current.tobytes(), improved.tobytes())
        now = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
        with patch("render._info_glyph_mask", wraps=_info_glyph_mask) as rasterize:
            render_info({}, {}, now)
            self.assertGreater(rasterize.call_count, 0)
        from render import _art_outline_mask, _frame_art, _quantized
        outline, _, _ = _art_outline_mask("그림 Quiet", 14, "lt")
        self.assertEqual(set(outline.get_flattened_data()), {0, 255})
        with patch("render._info_glyph_mask", wraps=_info_glyph_mask) as fill, patch("render._art_outline_mask", wraps=_art_outline_mask) as edge:
            render_art(painting(), {"title":"명화 제목", "description_ko":"그림 이야기"}, {})
            self.assertGreater(fill.call_count, 0)
            self.assertEqual(fill.call_count, edge.call_count)
        # Without any captions neither palette conversion nor the artwork changes.
        raw = painting()
        source = Image.open(io.BytesIO(raw)).convert("RGB")
        plate = _quantized(_frame_art(source, None), True)
        self.assertEqual(read_png(render_art(raw, {}, {})).tobytes(), plate.tobytes())
        with patch("render._info_glyph_mask", side_effect=AssertionError("Invalid art draw should not use caption mask")):
            render_art(None, {}, {})

    def test_art_caption_styles_and_native_palette(self):
        item = {"title": "명화 제목", "artist": "작가", "year": "1700", "description_ko": "아이를 위한 그림 이야기입니다.",
                "description_en": "A little story about the artist and the painting."}
        source = painting()
        default = read_png(render_art(source, item, {"dither": False}))
        opaque = read_png(render_art(source, item, {"dither": False, "art_style": "black_on_white",
                                                    "title_size": 48, "description_size": 28}))
        colored = read_png(render_art(source, item, {"dither": True}))
        self.assertEqual(default.size, SIZE)
        self.assertLessEqual({c for _, c in colored.getcolors(8)}, set(PALETTE))
        self.assertNotEqual(colored.tobytes(), default.tobytes())
        self.assertEqual(default.getpixel((25, 200)), opaque.getpixel((25, 200)))
        self.assertIn(WHITE, {c for _, c in default.crop((500, 400, 800, 480)).getcolors(8)})
        self.assertIn(BLACK, {c for _, c in default.crop((500, 0, 800, 100)).getcolors(8)})
        self.assertGreater(sum(count for count, color in opaque.getcolors(8) if color == WHITE),
                           sum(count for count, color in default.getcolors(8) if color == WHITE))

    def test_art_crop_follows_subject_in_portrait_and_panorama(self):
        for size, points, subject in (
            ((200, 400), (50, 20, 149, 59), [.25, .05, .75, .15]),
            ((400, 100), (20, 25, 59, 74), [.05, .25, .15, .75]),
        ):
            with self.subTest(size=size):
                im = Image.new("RGB", size, BLACK)
                ImageDraw.Draw(im).rectangle(points, fill=RED)
                out = io.BytesIO()
                im.save(out, format="PNG")
                def render(region):
                    return read_png(render_art(out.getvalue(), {"subject_box": region}, {"dither": False}))
                center = render(None)
                malformed = render([0, float("nan"), 1, 1])
                moved = render(subject)
                disabled = read_png(render_art(out.getvalue(), {"subject_box": subject},
                                               {"dither": False, "ai_crop": False}))
                self.assertEqual(center.tobytes(), disabled.tobytes())
                self.assertEqual(center.tobytes(), malformed.tobytes())
                original_red=sum(n for n, color in center.getcolors(8) if color == RED)
                self.assertEqual(original_red,0)
                self.assertEqual(center.getpixel((0,0)),BLACK)
                self.assertLess(original_red,sum(n for n, color in moved.getcolors(8) if color == RED))
                self.assertGreater(sum(n for n, color in moved.getcolors(8) if color == RED), 30000)
                self.assertEqual(moved.size, SIZE)

    def test_oversized_subject_still_edge_fills_without_stretching(self):
        image = read_png(render_art(painting(), {"subject_box": [.2, .1, .8, .9]}, {"dither": False}))
        self.assertNotEqual(image.getpixel((0, 0)), WHITE)
        self.assertNotEqual(image.getpixel((400, 240)), WHITE)

    def test_art_wire_colors_map_without_changing_dither_placement(self):
        original = render_art(painting(), {"title":"작품"}, {"dither":True})
        wire = native_art_png(original)
        preview = read_png(original)
        target = read_png(wire)
        swap = dict(zip(PALETTE,INFO_PALETTE))
        self.assertEqual(set(target.get_flattened_data()), {swap[c] for c in preview.get_flattened_data()})
        self.assertEqual(list(target.get_flattened_data()),[swap[c] for c in preview.get_flattened_data()])
        self.assertEqual(native_art_png(wire),wire)

    def test_weather_header_uses_literal_tomorrow_korean_label(self):
        from render import _label
        for h, expected in ((21,"오늘 날씨"),(22,"※내일날씨"),(23,"※내일날씨"),(0,"오늘 날씨")):
            now=datetime(2026,12,16,h,tzinfo=ZoneInfo("Asia/Seoul"))
            with patch("render._label",wraps=_label) as label:
                render_info({}, {}, now)
                strings=[call.args[3] for call in label.call_args_list]
            self.assertIn(expected,strings)
            self.assertNotIn("※내일날씨" if h in (0,21) else "오늘 날씨",strings)

    def test_bad_art_is_safe(self):
        for absent in (None, b"invalid image"):
            self.assertEqual(read_png(render_art(absent, {}, {})).size, SIZE)


if __name__ == "__main__":
    unittest.main()

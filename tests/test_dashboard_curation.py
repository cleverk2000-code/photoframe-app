import datetime as dt
import io
import json
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image
from chicago import CATALOG
from control import slots_today
from main import App, INFO_COLOR_PROFILE
from render import E1002_BLACK, E1002_RED, E1002_BLUE, INFO_PALETTE, WHITE, _forecast_days, render_info
from sources import Sources


KST=ZoneInfo("Asia/Seoul")
NOW=dt.datetime(2026,12,17,5,56,tzinfo=KST)
WORDS=[{"word":w,"definition":meaning} for w,meaning in [
    ("distant","far away"),("cluster","a group of things"),("reflect","to show an image"),("glide","to move smoothly")]]
ART=[{"id":key,"description_ko":"고요한 그림을 찾아보세요.","description_en":"Look for the light in the painting.",
      "subject_box":[0.1,0.1,0.9,0.9]} for key in list(CATALOG)[:10]]

class LayoutCuration(unittest.TestCase):
    def test_oneoff_updates_quiet_preview_and_no_push(self):
        with tempfile.TemporaryDirectory() as folder:
            app=App(folder)
            app.cache.update(holiday_month="2026-12",holiday_dates=["2026-12-25"])
            app.state.update(published_mode="info",info_color_profile=INFO_COLOR_PROFILE)
            app.frames["panel"]=render_info(app.cache,app.cfg,NOW)
            previous=app.frames["panel"]
            data=dict(date=NOW.date().isoformat(),words=WORDS,artworks=ART)
            with patch.object(app,"local_now",return_value=NOW),patch.object(app.source,"holiday_dates",return_value=["2026-12-25"]),patch.object(app.seeed,"offer") as send:
                self.assertEqual(app.save_curation(data,False)["status"],"queued")
                app.tick()
                send.assert_not_called()
                snap=app.snapshot()
                self.assertEqual(snap["curated_once"]["status"],"applied")
                self.assertEqual(snap["words"],WORDS)
                self.assertEqual(len(snap["artwork"]),len(slots_today(NOW,app.cfg["schedule"])))
                self.assertEqual(snap["mode"],"info")
                self.assertEqual(snap["info_profile"],INFO_COLOR_PROFILE)
                self.assertNotEqual(previous,app.frames["panel"])
                self.assertEqual(app.save_curation(data,False)["status"],"applied")
                self.assertEqual(len(snap["candidates"]),10)

    def test_daily_stages_then_waits_for_fresh_success(self):
        with tempfile.TemporaryDirectory() as folder:
            app=App(folder)
            stage=NOW.replace(hour=17,minute=0)
            current=stage.replace(hour=19,minute=13)
            tomorrow=stage+dt.timedelta(days=1)
            data=dict(date=stage.date().isoformat(),art_date=tomorrow.date().isoformat(),words=WORDS,artworks=ART)
            with patch.object(app,"local_now",return_value=stage):
                self.assertEqual(app.save_curation(data,True)["status"],"sync_not_configured")
            app.cfg.update(sync_enabled=True,sync_button="button.example",sync_sensor="sensor.example")
            self.assertFalse(app.release_curation(current,app.cfg,stage=True))
            app.state["sync"]={"date":stage.date().isoformat(),"last_success_at":stage.replace(hour=4).isoformat()}
            self.assertFalse(app.release_curation(current,app.cfg,stage=True))
            app.state["sync"]["last_success_at"]=current.isoformat()
            self.assertTrue(app.release_curation(current,app.cfg,stage=True))
            self.assertFalse(app.release_curation(current,app.cfg,stage=True))
            self.assertEqual(app.cache["words"],WORDS)
            self.assertNotIn("artworks",app.cache)
            self.assertEqual(app.cache["curated_art_pending"]["date"],tomorrow.date().isoformat())
            self.assertEqual(app.cache["curated_words_until"],tomorrow.date().isoformat())

    def test_api_rejects_unknown_art_and_extra_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            app=App(folder)
            with patch.object(app,"local_now",return_value=NOW):
                with self.assertRaises(ValueError):
                    app.save_curation(dict(date=NOW.date().isoformat(),words=WORDS,artworks=ART,child="do not accept"),False)
                with self.assertRaises(ValueError):
                    app.save_curation(dict(date=NOW.date().isoformat(),words=WORDS,artworks=[dict(ART[0],id="9999")]+ART[1:]),False)
                self.assertFalse(app.curation)

    def test_calendar_date_list_uses_only_official_endpoint(self):
        source=Sources()
        start=NOW.replace(day=1)
        end=(start+dt.timedelta(days=32)).replace(day=1)
        response=[{"start":{"date":"2026-12-25"},"end":{"date":"2026-12-26"},"summary":"do not store"},
                  {"start":{"dateTime":"2026-12-27T00:00:00+09:00"},"end":{"dateTime":"2026-12-28T00:00:00+09:00"}}]
        with patch.object(source,"_ha",return_value=response) as call:
            self.assertEqual(source.holiday_dates("calendar.daehanmingug",start,end),["2026-12-25"])
            self.assertTrue(call.call_args.args[0].startswith("calendars/calendar.daehanmingug?start="))

    def test_native_layout_holiday_red_and_date_dedup(self):
        am={"condition":"rainy","temp":4,"humidity":60,"rain":20,"feels_like":2}
        forecasts=[{"date":"2026-12-17","high":5,"low":3},{"date":"2026-12-17","high":9},
                   {"date":"garbage","high":3},{"date":"2026-12-19","high":6,"condition":"sunny"}]
        rows=_forecast_days(forecasts,NOW.date())
        self.assertEqual([d.day for d,_ in rows],[17,19])
        expanded=dict(holiday_dates=["2026-12-25"],words=WORDS,weather={"date":NOW.date().isoformat(),"am":am,"pm":am,
                      "days":forecasts})
        frame=Image.open(io.BytesIO(render_info(expanded,{},NOW)))
        self.assertEqual(frame.size,(800,480))
        self.assertLessEqual({rgb for _,rgb in frame.getcolors(8)},set(INFO_PALETTE))
        colors=lambda im:{rgb for _,rgb in im.getcolors(8)}
        # 25 Dec 2026 is Friday, fourth row in this Sunday-first grid.
        self.assertIn(E1002_RED, colors(frame.crop((702,143,735,165))))
        self.assertNotIn(E1002_BLUE, colors(frame.crop((487,263,778,382))))
        self.assertEqual([frame.getpixel((x,382)) for x in range(487,491)],[E1002_BLACK,E1002_BLACK,WHITE,WHITE])
        christmas=NOW.replace(day=25,hour=10)
        selected=Image.open(io.BytesIO(render_info(expanded,{},christmas)))
        both=colors(selected.crop((702,143,735,165)))
        self.assertTrue({E1002_RED,E1002_BLUE}<=both)

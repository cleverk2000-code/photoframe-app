import io
import json
from pathlib import Path
from datetime import date,datetime,timedelta
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from main import App
from render import render_info,_fit_info,E1002_BLUE,E1002_YELLOW
from sources import KST,Sources,apparent_temperature,merge_weather,weather_for_day,OPEN_METEO,SourceError


class FakeWeather(Sources):
    def __init__(self):
        super().__init__()
        self.public_calls=[]
        self.native_rain=False
        self.is_public_up=True
        self.day=date(2026,12,16)
    def _ha(self,path,payload=None):
        assert path=="states/weather.home"
        return {"attributes":{"temperature_unit":"°C","wind_speed_unit":"km/h"}}
    def _forecast(self,entity,kind):
        tomorrow=self.day+timedelta(days=1)
        if kind=="daily":
            return [{"datetime":f"{d}T00:00:00+09:00","temperature":high,"templow":lo,"condition":"sunny"}
                    for d,high,lo in ((self.day,8,1),(tomorrow,5,-1))]
        return [{"datetime":f"{d}T{h:02d}:00:00+09:00","temperature":temp,"humidity":rh,
                "wind_speed":10.8,"condition":"sunny","precipitation":0,
                **({"precipitation_probability":0} if self.native_rain else {})}
                for d,h,temp,rh in ((self.day,9,3,70),(self.day,15,8,60),(tomorrow,9,-1,78),(tomorrow,15,5,47))]
    def _get(self,url,**kwargs):
        assert url.startswith(OPEN_METEO+"?")
        assert "latitude=37.6" in url and "longitude=127.0" in url
        assert kwargs.get("token") is None and kwargs.get("payload") is None
        self.public_calls.append(url)
        if not self.is_public_up:
            raise SourceError("offline")
        ds=[self.day,self.day+timedelta(days=1)]
        return {"timezone":"Asia/Seoul","hourly":{
                    "time":[f"{d}T{h:02d}:00" for d in ds for h in (9,15)],
                    "precipitation_probability":[20,0,30,60]}}
    def words(self,*args):
        return []


class WeatherMetricsTests(TestCase):
    def test_apparent_temperature_requires_inputs_and_units(self):
        self.assertAlmostEqual(apparent_temperature(10,50,10.8,"°C","km/h"),5.9)
        self.assertAlmostEqual(apparent_temperature(50,50,3,"°F","m/s"),42.7)
        for args in ((10,None,10.8,"°C","km/h"),(10,130,10.8,"°C","km/h"),
                     (10,50,None,"°C","km/h"),(10,50,3,None,"m/s"),(10,50,3,"°C",None)):
            self.assertIsNone(apparent_temperature(*args))

    def test_model_values_only_at_the_same_forecast_time(self):
        src=FakeWeather()
        with patch("sources._now", return_value=datetime(2026,12,16,21,59,tzinfo=KST)):
            weather=src.weather("weather.home")
            tomorrow=weather_for_day(weather,date(2026,12,17))
        self.assertEqual(len(src.public_calls),1)
        self.assertEqual((weather["am"]["rain"],weather["pm"]["rain"],tomorrow["am"]["rain"],tomorrow["pm"]["rain"]),(20,0,30,60))
        self.assertEqual((tomorrow["am"]["humidity"],tomorrow["pm"]["humidity"]),(78,47))
        self.assertTrue(tomorrow["am"]["feels_estimate"])
        self.assertEqual(tomorrow["am"]["rain_source"],"open_meteo_seoul")
        self.assertAlmostEqual(tomorrow["am"]["feels_like"],-5.6)
        self.assertEqual((tomorrow["high"],tomorrow["low"]),(5,-1))

    def test_missing_probability_stays_missing_and_native_zero_is_kept(self):
        src=FakeWeather()
        with patch("sources._now",return_value=datetime(2026,12,16,22,0,tzinfo=KST)):
            src.is_public_up=False
            self.assertIsNone(src.weather("weather.home")["am"]["rain"])
            src.is_public_up=True
            src.native_rain=True
            self.assertEqual(src.weather("weather.home")["am"]["rain"],0)
            self.assertEqual(len(src.public_calls),1)

    def test_preserve_cached_values_only_for_exact_sample_time(self):
        day=date(2026,12,16)
        def row(at,rain,humidity,feels,estimated):
            return {"periods":{str(day):{"am":{"at":at,"distance":0,"temp":2,"rain":rain,"humidity":humidity,
                   "feels_like":feels,"feels_estimate":estimated,"rain_source":"open_meteo_seoul" if rain is not None else ""}}}}
        start=row("2026-12-16T09:00:00+09:00",30,72,0,True)
        lost=row("2026-12-16T09:00:00+09:00",None,None,None,False)
        merged=weather_for_day(merge_weather(start,lost,day),day)["am"]
        self.assertEqual((merged["rain"],merged["humidity"],merged["feels_like"],merged["feels_estimate"]),(30,72,0,True))
        different=row("2026-12-16T10:00:00+09:00",None,None,None,False)
        self.assertIsNone(weather_for_day(merge_weather(start,different,day),day)["am"]["rain"])

    def test_home_assistant_png_with_metrics_and_aligned_header_at_night_and_midnight(self):
        hours=[datetime(2026,12,16,21,59,tzinfo=KST),datetime(2026,12,16,22,0,tzinfo=KST),
               datetime(2026,12,17,0,0,tzinfo=KST)]
        fake=FakeWeather()
        with TemporaryDirectory() as tmp:
            app=App(tmp,fake)
            app.cfg["weather_entity"]="weather.home"
            for i,now in enumerate(hours):
                app.local_now=lambda now=now:now
                with patch("sources._now",return_value=now),patch("render._fit_info",wraps=_fit_info) as label:
                    app.tick()
                frame=app.frames["panel"]
                with Image.open(io.BytesIO(frame)) as im:
                    self.assertEqual((im.size,im.mode),((800,480),"RGB"))
                    for y in range(42,45):
                        self.assertEqual(im.getpixel((350,y)),E1002_BLUE)
                        self.assertEqual(im.getpixel((502,y+175)),E1002_YELLOW)
                expected_rain="강수 20% · 습도 70%" if i==0 else "강수 30% · 습도 78%"
                messages=[call.args[2] for call in label.call_args_list]
                self.assertIn(expected_rain,messages)
                self.assertIn("강수 0% · 습도 60%" if i==0 else "강수 60% · 습도 47%",messages)
                self.assertIn("※내일날씨" if i==1 else "오늘 날씨",messages)
                self.assertTrue(any(line.startswith("체감 약 ") for line in messages))
                state=app.snapshot()["weather_screen"]
                self.assertEqual(state["date"],"2026-12-16" if i==0 else "2026-12-17")
                self.assertEqual(state["period_metrics"]["am"]["rain_source"],"open_meteo_seoul")

    def test_mocked_panel_does_not_turn_missing_metrics_into_zero(self):
        ts=datetime(2026,12,17,8,tzinfo=KST)
        weather={"weather":{"date":"2026-12-17","am":{"temp":1,"humidity":91},"pm":{"temp":8,"rain":0}}}
        with patch("render._fit_info",wraps=_fit_info) as l:
            render_info(weather,{},ts)
        messages=[x.args[2] for x in l.call_args_list]
        self.assertIn("강수 – · 습도 91%",messages)
        self.assertIn("강수 0% · 습도 –",messages)
        self.assertIn("체감 –",messages)

    def test_fourth_word_renders_and_legacy_cache_upgrades_before_7am(self):
        words=[{"word":word,"definition":"An easy example."} for word in ("first","second","third","fourth")]
        now=datetime(2026,12,17,0,1,tzinfo=KST)
        with patch("render._fit_info",wraps=_fit_info) as label:
            png=render_info({"words":words+[{"word":"fifth","definition":"Must not appear."}]},{},now)
        self.assertEqual(Image.open(io.BytesIO(png)).size,(800,480))
        hits={x.args[2]:x.args[1] for x in label.call_args_list}
        fourth=next(x for x in label.call_args_list if x.args[2]=="fourth")
        first=next(x for x in label.call_args_list if x.args[2]=="first")
        self.assertEqual(fourth.args[1][1]-first.args[1][1],117)
        self.assertEqual(fourth.args[1][0],first.args[1][0])
        self.assertNotIn("fifth",hits)
        with TemporaryDirectory() as tmp:
            (Path(tmp)/"content.json").write_text(json.dumps({"words":words[:3],"word_day":now.date().isoformat(),
                      "word_attempt":now.timestamp(),"word_history":words[:3]}))
            src=FakeWeather()
            with patch.object(src,"words",return_value=words) as make:
                app=App(tmp,src)
                app.local_now=lambda:now
                app.tick()
            make.assert_called_once()
            self.assertEqual([row["word"] for row in app.snapshot()["words"]],["first","second","third","fourth"])

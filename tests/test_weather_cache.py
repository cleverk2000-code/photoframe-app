import datetime as dt
import unittest
from unittest.mock import patch

from control import weather_display
from sources import KST, Sources, merge_weather, weather_for_day


class WeatherCacheTests(unittest.TestCase):
    def setUp(self):
        self.today=dt.date(2026,12,16)
        self.tomorrow=self.today+dt.timedelta(days=1)

    def hours(self,day,times):
        return [{"datetime":f"{day}T{h:02d}:00:00+09:00",
                "temperature":h,"condition":"partlycloudy"} for h in times]

    def forecast(self,at,rows):
        s=Sources()
        with patch("sources._now",return_value=at), patch.object(s,"_forecast",side_effect=lambda entity,kind:rows if kind=="hourly" else []) as request:
            result=s.weather("weather.home",public_seoul=False)
        self.assertEqual([x.args[1] for x in request.call_args_list],["daily","hourly"])
        return result

    def test_late_first_start_keeps_today_empty_and_prefetches_real_tomorrow(self):
        data=self.forecast(dt.datetime(2026,12,16,23,tzinfo=KST),self.hours(self.today,[23])+self.hours(self.tomorrow,range(24)))
        self.assertIsNone(data["am"]["temp"])
        self.assertIsNone(data["pm"]["temp"])
        cache=merge_weather({},data,self.today)
        self.assertEqual(weather_for_day(cache,self.tomorrow)["am"]["temp"],9)
        self.assertEqual(weather_for_day(cache,self.tomorrow)["pm"]["temp"],15)

    def test_same_day_forecast_survives_empty_window_and_keeps_best_samples(self):
        morning=dt.datetime(2026,12,16,9,tzinfo=KST)
        late=morning.replace(hour=18)
        initial=self.forecast(morning,self.hours(self.today,range(9,24)))
        later=self.forecast(late,self.hours(self.today,range(18,24)))
        cache=merge_weather(initial,later,self.today)
        self.assertEqual(weather_for_day(cache,self.today)["am"]["temp"],9)
        self.assertEqual(weather_for_day(cache,self.today)["pm"]["temp"],15)
        overnight=merge_weather(cache,{},self.tomorrow)
        self.assertIsNone(weather_for_day(overnight,self.tomorrow)["am"]["temp"])
        self.assertNotIn(self.today.isoformat(),overnight["periods"])

    def test_same_representative_hour_can_be_refreshed(self):
        first={"periods":{str(self.today):{"pm":{"condition":"sunny","temp":3,"distance":0}}}}
        latest={"periods":{str(self.today):{"pm":{"condition":"cloudy","temp":2,"distance":0}}}}
        self.assertEqual(weather_for_day(merge_weather(first,latest,self.today),self.today)["pm"]["temp"],2)

    def test_display_date_10pm_and_midnight(self):
        stamp=dt.datetime(2026,12,16,21,59,tzinfo=KST)
        self.assertEqual(weather_display(stamp),(self.today,False))
        self.assertEqual(weather_display(stamp.replace(hour=22,minute=0)),(self.tomorrow,True))
        self.assertEqual(weather_display(stamp+dt.timedelta(hours=3)),(self.tomorrow,False))

    def test_tomorrow_high_low_and_periods_are_all_for_same_date(self):
        stamp=dt.datetime(2026,12,16,23,tzinfo=KST)
        data={"days":[{"date":str(self.today),"high":20,"low":11},{"date":str(self.tomorrow),"high":8,"low":-2}],"periods":{
            str(self.tomorrow):{"am":{"temp":0,"condition":"sunny"},"pm":{"temp":6,"condition":"cloudy"}}}}
        out=weather_for_day(merge_weather({},data,self.today),weather_display(stamp)[0])
        self.assertEqual((out["am"]["temp"],out["pm"]["temp"],out["high"],out["low"]),(0,6,8,-2))
        self.assertEqual(out["days"][0]["date"],str(self.tomorrow))

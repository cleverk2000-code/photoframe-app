from datetime import datetime
from zoneinfo import ZoneInfo
from tempfile import TemporaryDirectory
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import json,os,unittest
from PIL import Image
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from control import DEFAULT_TIMES, DEFAULT, programmed, slots_today, slot_index, next_transition, sync_plan, schedule_rows, validate_schedule
from main import App, launch
TZ=ZoneInfo("Asia/Seoul")
def dt(h,m,day=16):return datetime(2026,12,day,h,m,tzinfo=TZ)
class FakeSource:
    def words(self,*args):return [{"word":x,"definition":"Short meaning."} for x in ("notice","gather","patient")]
    def art_candidates(self,*args):return []
class ControlTests(unittest.TestCase):
    def test_weekday_and_weekend_boundaries(self):
        for now, expected in [(dt(7,0),("info",False)),(dt(9,0),("art",False)),(dt(17,30),("info",False)),(dt(22,0),("info",True)),
                              (dt(8,59,19),("info",False)),(dt(9,0,19),("art",False)),(dt(18,30,19),("art",False)),
                              (dt(21,59,19),("art",False)),(dt(22,0,19),("art",True)),(dt(23,59,19),("art",True)),
                              (dt(0,0,20),("art",True)),(dt(6,59,20),("art",True)),(dt(7,0,20),("art",False)),
                              (dt(8,59,20),("art",False)),(dt(18,29,20),("art",False)),(dt(18,30,20),("info",False)),
                              (dt(22,0,20),("info",True)),(dt(0,0,21),("info",True)),(dt(9,0,21),("art",False))]:
            self.assertEqual(programmed(now,DEFAULT_TIMES),expected,now)
        self.assertEqual(len(slots_today(dt(12,0),DEFAULT_TIMES)),9)
        sat=slots_today(dt(12,0,19),DEFAULT_TIMES)
        sun=slots_today(dt(12,0,20),DEFAULT_TIMES)
        self.assertEqual(sat,[dt(h,0,19) for h in range(9,22)])
        self.assertEqual(sun,[dt(h,0,20) for h in range(7,19)])
        self.assertEqual(slot_index(dt(23,0,19),DEFAULT_TIMES),12)
        self.assertEqual(slot_index(dt(7,0,20),DEFAULT_TIMES),0)
        self.assertEqual(slot_index(dt(18,0,20),DEFAULT_TIMES),11)
        self.assertEqual(next_transition(dt(21,0),DEFAULT_TIMES),dt(22,0))
        self.assertEqual(next_transition(dt(18,30,19),DEFAULT_TIMES),dt(22,0,19))
        self.assertEqual(next_transition(dt(23,59,19),DEFAULT_TIMES),dt(7,0,20))
        self.assertEqual(next_transition(dt(7,0,20),DEFAULT_TIMES),dt(18,30,20))
        self.assertEqual(next_transition(dt(18,30,20),DEFAULT_TIMES),dt(22,0,20))

    def test_schedule_rows_and_saved_weekend_time_keys(self):
        rows=schedule_rows(dt(10,0,19),DEFAULT_TIMES)
        self.assertEqual([row["key"] for row in rows],["weekday","saturday","sunday"])
        self.assertEqual([row["current"] for row in rows],[False,True,False])
        for row in rows:self.assertEqual(sum(s["minutes"] for s in row["segments"]),1440)
        sat,sun=rows[1]["segments"],rows[2]["segments"]
        self.assertEqual([(x["start"],x["end"],x["mode"],x["quiet"]) for x in sat],
                         [("00:00","07:00","info",True),("07:00","09:00","info",False),
                          ("09:00","22:00","art",False),("22:00","24:00","art",True)])
        self.assertEqual([(x["start"],x["end"],x["mode"],x["quiet"]) for x in sun],
                         [("00:00","07:00","art",True),("07:00","18:30","art",False),
                          ("18:30","22:00","info",False),("22:00","24:00","info",True)])
        custom={**DEFAULT_TIMES,"weekend_start":"20:00","weekend_end":"08:30"}
        validate_schedule(custom)
        self.assertEqual(programmed(dt(19,59,19),custom),("info",False))
        self.assertEqual(programmed(dt(20,0,19),custom),("art",False))
        self.assertEqual(programmed(dt(8,30,20),custom),("info",False))
        with self.assertRaises(ValueError):validate_schedule({**custom,"weekend_end":"23:00"})
        with TemporaryDirectory() as tmp:
            # The original schedule keys are still accepted on update.
            (Path(tmp)/"settings.json").write_text(json.dumps({"schedule":custom}))
            app=App(tmp,FakeSource())
            self.assertEqual(app.cfg["schedule"],custom)
            app.local_now=lambda:dt(23,0,19)
            app.state["published_mode"]="art"
            self.assertEqual(app.desired(),"art")
            app.local_now=lambda:dt(6,30,20)
            self.assertEqual(app.desired(),"art")
            self.assertEqual(app.snapshot()["scheduled_mode"],"art")
            self.assertTrue(app.snapshot()["quiet"])
            self.assertTrue(app.snapshot()["schedule_rows"][2]["current"])
    def test_saturday_can_start_at_morning_and_save_through_http(self):
        custom={**DEFAULT_TIMES,"weekend_start":DEFAULT_TIMES["morning"]}
        validate_schedule(custom)
        for bad in ("06:59","22:00"):
            with self.assertRaises(ValueError):validate_schedule({**custom,"weekend_start":bad})
        self.assertEqual(programmed(dt(6,59,19),custom),("info",True))
        self.assertEqual(programmed(dt(7,0,19),custom),("art",False))
        self.assertEqual(programmed(dt(8,59,19),custom),("art",False))
        self.assertEqual(slots_today(dt(12,0,19),custom),[dt(h,0,19) for h in range(7,22)])
        self.assertEqual(slot_index(dt(23,0,19),custom),14)
        self.assertEqual(next_transition(dt(6,59,19),custom),dt(7,0,19))
        self.assertEqual(next_transition(dt(7,0,19),custom),dt(22,0,19))
        self.assertEqual(programmed(dt(18,29,20),custom),("art",False))
        self.assertEqual(programmed(dt(18,30,20),custom),("info",False))
        with TemporaryDirectory() as tmp, patch.dict(os.environ,{"PHOTOFRAME_DEV":"1"}):
            app=App(tmp,FakeSource())
            app.local_now=lambda:dt(8,0,19)
            server=launch(app,"127.0.0.1",0,False)
            try:
                origin=f"http://127.0.0.1:{server.server_port}"
                def get_state():
                    with urlopen(origin+"/api/state",timeout=3) as response:return json.load(response)
                token=get_state()["session"]
                def save(value):
                    req=Request(origin+"/api/config",data=json.dumps({"schedule":{"weekend_start":value}}).encode(),headers={"Content-Type":"application/json","X-PhotoFrame-Request":token})
                    with urlopen(req,timeout=3) as response:return json.load(response)
                self.assertTrue(save("07:00")["ok"])
                state=get_state()
                self.assertEqual(state["settings"]["schedule"],custom)
                self.assertEqual(state["scheduled_mode"],"art")
                self.assertEqual([(x["start"],x["end"],x["mode"],x["quiet"]) for x in state["schedule_rows"][1]["segments"]],
                                 [("00:00","07:00","info",True),("07:00","22:00","art",False),("22:00","24:00","art",True)])
                with self.assertRaises(HTTPError) as exc:save("06:59")
                self.assertEqual(exc.exception.code,400)
                self.assertEqual(get_state()["settings"]["schedule"],custom)
                self.assertEqual(App(tmp,FakeSource()).cfg["schedule"],custom)
            finally:
                server.shutdown();server.server_close()

    def test_weekend_panel_retains_last_art_overnight_and_returns_sunday(self):
        class WeekendSource(FakeSource):
            day=19
            def art_candidates(self,*args):
                return [{"id":f"{self.day}-{i}","title":f"Artwork {self.day}-{i}","artist":"Fixture","image_url":f"fixture-{self.day}-{i}"} for i in range(16)]
            def art_select(self,candidates,count,cloud,recent,*,ai_crop=True):
                return candidates[:count]
            def art_image(self,item):
                buf=BytesIO()
                Image.new("RGB",(200,400),"red" if self.day==19 else "blue").save(buf,format="JPEG")
                return buf.getvalue()
        with TemporaryDirectory() as folder, patch.dict(os.environ,{"PHOTOFRAME_DEV":"1"}):
            source=WeekendSource()
            app=App(folder,source)
            def tick_at(instant):
                source.day=instant.day
                app.local_now=lambda:instant
                app.tick()
                return app.snapshot()
            sat=tick_at(dt(21,0,19))
            self.assertEqual(sat["published_mode"],"art")
            self.assertEqual(sat["published_art_id"],"19-12")
            self.assertEqual(len(sat["artwork"]),13)
            old_png=app.frames["panel"]
            for night in (dt(22,0,19),dt(23,59,19),dt(0,0,20),dt(6,59,20)):
                state=tick_at(night)
                self.assertEqual(state["mode"],"art")
                self.assertTrue(state["quiet"])
                self.assertEqual(state["published_art_id"],"19-12")
                self.assertEqual(app.frames["panel"],old_png)
            sunday=tick_at(dt(7,0,20))
            self.assertEqual(sunday["published_art_id"],"20-0")
            self.assertEqual(len(sunday["artwork"]),12)
            self.assertNotEqual(app.frames["panel"],old_png)
            self.assertEqual(tick_at(dt(18,0,20))["published_art_id"],"20-11")
            evening=tick_at(dt(18,30,20))
            self.assertEqual(evening["published_mode"],"info")
            self.assertIsNone(evening["published_art_id"])

    def test_sync_window_and_overlap(self):
        c={**DEFAULT,"sync_enabled":True,"sync_button":"button.sync","sync_sensor":"sensor.sync"}
        idle={"state":"idle","attributes":{}}
        self.assertEqual(sync_plan(dt(18,40),c,{},idle),"waiting")
        self.assertEqual(sync_plan(dt(19,0),c,{},idle),"press")
        self.assertEqual(sync_plan(dt(19,20),c,{},{"state":"running","attributes":{}}),"running")
        self.assertEqual(sync_plan(dt(19,0),c,{},{"state":"idle","attributes":{"last_success_at":dt(18,40).isoformat()}}),"success")
        self.assertEqual(sync_plan(dt(19,31),c,{},idle),"window_closed")
        st={"attempts":1,"attempt_at":dt(19,0).isoformat(),"accepted":False}
        self.assertEqual(sync_plan(dt(19,10),c,st,idle),"retry_wait")
        self.assertEqual(sync_plan(dt(19,15),c,st,idle),"press")
    def test_art_subject_stays_cached_between_screen_refreshes(self):
        class ArtSource(FakeSource):
            def art_candidates(self,*args):
                return [{"id":"art","image_url":"fixture"}]
            def art_select(self,candidates,count,cloud,recent,*,ai_crop=True):
                self.picks=getattr(self,"picks",0)+1
                return [{**candidates[0],"subject_box":[.1,.1,.8,.8]}]
            def art_image(self,item):
                buf=BytesIO()
                Image.new("RGB",(200,400),"red").save(buf,format="JPEG")
                return buf.getvalue()
        with TemporaryDirectory() as tmp:
            source=ArtSource()
            app=App(tmp,source)
            for time in (dt(10,0), dt(10,1), dt(11,0)):
                app.local_now=lambda:time
                app.tick()
            previous=app.last_fingerprint
            self.assertTrue(app.snapshot()["settings"]["ai_crop"])
            app.config_save({"ai_crop":False})
            app.tick()
            self.assertFalse(app.snapshot()["settings"]["ai_crop"])
            self.assertNotEqual(previous,app.last_fingerprint)
            self.assertEqual(source.picks,1)
            cached=json.loads((Path(tmp)/"content.json").read_text())
            self.assertEqual(cached["artworks"][0]["subject_box"],[.1,.1,.8,.8])
            self.assertEqual(Image.open(BytesIO(app.frames["panel"])).size,(800,480))

    def test_end_to_end_routes_styles_and_access(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ,{"PHOTOFRAME_DEV":"1"}):
            app=App(tmp,FakeSource())
            app.local_now=lambda:dt(11,55)
            app.tick()
            admin=launch(app,"127.0.0.1",0,False);panel=launch(app,"127.0.0.1",0,True)
            try:
                a=f"http://127.0.0.1:{admin.server_port}";p=f"http://127.0.0.1:{panel.server_port}"
                def req(base,path,payload=None,token=None):
                    headers={"Content-Type":"application/json"}
                    if token:headers["X-PhotoFrame-Request"]=token
                    with urlopen(Request(base+path,data=(json.dumps(payload).encode() if payload is not None else None),headers=headers),timeout=3) as r:return r.read()
                st=json.loads(req(a,"/api/state"));self.assertEqual(st["mode"],"art")
                self.assertIn("PhotoFrame",req(a,"/").decode())
                with self.assertRaises(HTTPError) as ex:req(a,"/api/mode",{"mode":"info"})
                self.assertEqual(ex.exception.code,403)
                req(a,"/api/mode",{"mode":"info"},st["session"])
                app.tick()  # No demo art is published; the valid info mode supplies a PNG.
                state=json.loads(req(a,"/api/state"))
                self.assertTrue(state["manual"])
                self.assertEqual(state["published_mode"],"info")
                req(a,"/api/config",{"art_style":"black_on_white","title_size":31,"description_size":16,"ai_crop":False},st["session"])
                self.assertEqual(app.cfg["art_style"],"black_on_white")
                self.assertFalse(app.cfg["ai_crop"])
                self.assertEqual((app.cfg["title_size"],app.cfg["description_size"]),(31,16))
                req(a,"/api/mode",{"mode":"auto"},st["session"])
                self.assertFalse(json.loads(req(a,"/api/state"))["manual"])
                page=req(p,st["panel_path"]).decode();self.assertIn("panel.css",page)
                self.assertIn(b"margin:0",req(p,st["panel_path"]+"/panel.css"))
                img=Image.open(BytesIO(req(p,st["panel_path"]+"/screen.png")));self.assertEqual(img.size,(800,480))
                for route in ("/api/state","/panel/wrong/screen.png"):
                    with self.assertRaises(HTTPError) as ex:req(p,route)
                    self.assertEqual(ex.exception.code,404)
            finally:
                admin.shutdown();panel.shutdown();admin.server_close();panel.server_close()
if __name__=="__main__":unittest.main()

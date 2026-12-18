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
from control import DEFAULT_TIMES, DEFAULT, programmed, slots_today, next_transition, sync_plan
from main import App, launch
TZ=ZoneInfo("Asia/Seoul")
def dt(h,m,day=16):return datetime(2026,12,day,h,m,tzinfo=TZ)
class FakeSource:
    def words(self,*args):return [{"word":x,"definition":"Short meaning."} for x in ("notice","gather","patient")]
    def art_candidates(self,*args):return []
class ControlTests(unittest.TestCase):
    def test_weekday_and_weekend_boundaries(self):
        for now, expected in [(dt(7,0),("info",False)),(dt(9,0),("art",False)),(dt(17,30),("info",False)),(dt(22,0),("info",True)),(dt(18,0,19),("art",False)),(dt(18,30,19),("info",False))]:
            self.assertEqual(programmed(now,DEFAULT_TIMES),expected)
        self.assertEqual(len(slots_today(dt(12,0),DEFAULT_TIMES)),9)
        self.assertEqual(len(slots_today(dt(12,0,19),DEFAULT_TIMES)),10)
        self.assertEqual(next_transition(dt(21,0),DEFAULT_TIMES),dt(22,0))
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

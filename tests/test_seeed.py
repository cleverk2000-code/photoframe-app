"""Offline integration: HA ingress -> real frame scheduler -> mocked official HMI transport."""
from datetime import datetime
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from zoneinfo import ZoneInfo
import json, os, unittest

from main import App, launch
from seeed import Seeed, DeliveryError, V2, request

KEY = "dummy-not-a-credential"
MAC = "00:11:22:33:44:55"
CONFIG = dict(enabled=True, consent=True, device_id=7, key=KEY)
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=ZoneInfo("Asia/Seoul"))


class OfflineSource:
    def words(self, *args):
        return []


class SeeedTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.calls = []
        self.failed_endpoint = None
        self.pid = 55
        self.next_playlist=33
        self.playlists={}
        self.mac = MAC
        self.stub = patch("seeed.request", side_effect=self.fake)
        self.stub.start()
        self.addCleanup(self.stub.stop)

    def fake(self, key, endpoint, body=None, png=None):
        self.assertEqual(key, KEY)
        self.calls.append((endpoint,body,png))
        if endpoint == self.failed_endpoint:
            raise DeliveryError("Server unavailable")
        if endpoint == V2+"device/list":
            return {"list":[{"id":7,"device_name":"Frame","mac_address":self.mac},
                            {"id":8,"device_name":"Other","mac_address":"00:11:22:33:44:66"}]}
        if endpoint == V2+"playlist":
            self.assertEqual(body["mac_address"], MAC)
            destination=self.next_playlist
            self.next_playlist+=1
            return {"id":destination}
        if endpoint == "/api/v1/oss/file/upload":
            return {"data":{"image_url":"https://example.org/signed-asset"}}
        if endpoint == V2+"page":
            self.assertEqual(body["pages"][0]["dither"], 3)
            self.assertEqual(body["pages"][0]["resolution"], "800x480")
            self.assertEqual(body["pages"][0]["type"], "img")
            self.assertEqual(body["pages"][0]["data"], "https://example.org/signed-asset")
            self.pid += 1
            return {"ids":[self.pid]}
        if endpoint == V2+"playlist/upsert_pages":
            self.assertEqual(body["pages"],[{"id":self.pid,"sort":0}])
            self.playlists[body["playlist_id"]]=body["pages"]
            return True
        if endpoint.startswith(V2+"playlist/pages?playlist_id="):
            return {"pages":self.playlists[int(endpoint.rsplit("=",1)[1])]}
        self.assertEqual(endpoint, V2+"device/deploy")
        self.assertEqual(body,{"mode":"replace","mac_addresses":[MAC],"pages":[{"id":self.pid,"sort":0}]})
        return True

    def admit_existing(self, seeed):
        seeed.data.update(sole_photoframe_playlist_v1=True,sole_approved_device="7")
        seeed.save()

    def count(self, suffix):
        return sum(ep == V2+suffix for ep,_,_ in self.calls)

    def test_ingress_scheduler_png(self):
        with patch.dict(os.environ,{"PHOTOFRAME_DEV":"1"}):
            app = App(self.path, OfflineSource())
            app.local_now = lambda: NOW
            app.tick()
            self.assertFalse(self.calls)
            admin=launch(app,"127.0.0.1",0,False)
            panel=launch(app,"127.0.0.1",0,True)
            try:
                def api(path, body=None, token="", host=admin):
                    req = Request(f"http://127.0.0.1:{host.server_port}/api/{path}",
                                  None if body is None else json.dumps(body).encode(),
                                  {"Content-Type":"application/json","X-PhotoFrame-Request":token})
                    with urlopen(req,timeout=5) as r:
                        return json.load(r)
                token = api("state")["session"]
                for host,auth in ((admin,""),(panel,token)):
                    with self.assertRaises(HTTPError) as ex:
                        api("seeed", CONFIG, auth, host)
                    self.assertEqual(ex.exception.code,403)
                self.assertFalse(self.calls)
                rows = api("seeed-devices", {"key":KEY},token)["devices"]
                self.assertEqual(rows[0],{"id":"7","name":"Frame"})
                self.assertFalse(app.seeed.path.exists())
                api("seeed",CONFIG,token)
                self.admit_existing(app.seeed)
                app.condition.clear()
                app.tick()
                uploaded = [png for _,_,png in self.calls if png]
                self.assertEqual(uploaded,[app.frames["panel"]])
                self.assertTrue(uploaded[0].startswith(b"\x89PNG"))
                st = api("state")
                self.assertNotIn(KEY,json.dumps(st))
                self.assertNotIn("signed-asset",json.dumps(st))
                self.assertTrue(st["seeed"]["last_sent"])
                self.assertEqual(app.seeed.path.stat().st_mode & 0o777,0o600)
                self.assertEqual(self.count("device/deploy"),1)
                app.tick()
                self.assertEqual(self.count("device/deploy"),1)
            finally:
                for server in (admin,panel):
                    server.shutdown()
                    server.server_close()

    def test_retry_dedup_restart_and_change(self):
        s = Seeed(self.path)
        s.configure(CONFIG)
        self.admit_existing(s)
        self.failed_endpoint = V2+"device/deploy"
        s.offer(b"one","info",NOW)
        self.assertIsNone(s.status()["last_sent"])
        self.assertIn("기기 배포",s.status()["error"])
        self.failed_endpoint = None
        s.offer(b"one","info",NOW)
        self.assertEqual(self.count("device/deploy"),1)
        s = Seeed(self.path)
        s.offer(b"one","info",NOW)
        self.assertEqual(self.count("page"),1)
        self.assertEqual(self.count("device/deploy"),2)
        Seeed(self.path).offer(b"one","info",NOW)
        self.assertEqual(self.count("device/deploy"),2)
        s.offer(b"two","art",NOW)
        self.assertEqual(self.count("playlist"),2)
        self.assertEqual(self.count("page"),2)
        self.assertEqual(self.count("device/deploy"),3)
        self.assertEqual(s.status()["mode"],"art")

    def test_consent_target_change_and_stop(self):
        s = Seeed(self.path)
        for invalid in ({"consent":False},{"device_id":9},{"enabled":"true"}):
            with self.assertRaises(ValueError):
                s.configure({**CONFIG,**invalid})
        s.configure(CONFIG)
        self.admit_existing(s)
        self.mac = "11:22:33:44:55:66"
        s.offer(b"one","info",NOW)
        self.assertEqual(self.count("playlist"),0)
        self.assertTrue(s.status()["error"])
        s.configure({"enabled":False,"forget":True})
        self.assertNotIn(KEY,s.path.read_text())
        self.calls.clear()
        Seeed(self.path).offer(b"two","info",NOW)
        self.assertFalse(self.calls)

    def test_ambiguous_creation_never_repeated_automatically(self):
        s=Seeed(self.path)
        s.configure(CONFIG)
        self.admit_existing(s)
        self.failed_endpoint=V2+"playlist"
        s.offer(b"one","info",NOW)
        self.failed_endpoint=None
        s=Seeed(self.path)
        s.offer(b"one","info",NOW)
        self.assertEqual(self.count("playlist"),1)
        self.assertTrue(s.status()["uncertain"])
        self.assertEqual(self.count("page"),0)

    def test_multipart_and_redacted_error(self):
        with patch("seeed.http.client.HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"code":9003,"message":"do-not-log"}'
            with self.assertRaises(DeliveryError) as ex:
                request(KEY,"/api/v1/oss/file/upload",{"filename":"x.png","mac_address":MAC},b"PNGex")
            self.assertNotIn("do-not-log",str(ex.exception))
            method,_,body,headers=conn.return_value.request.call_args.args
            self.assertEqual(method,"POST")
            self.assertEqual(headers["api-key"],KEY)
            self.assertIn(b'name="file"; filename="x.png"',body)
            self.assertIn(b"\r\n\r\nPNGex\r\n",body)

    def test_read_only_diagnosis(self):
        s=Seeed(self.path)
        s.configure(CONFIG)
        self.admit_existing(s)
        s.offer(b"one","info",NOW)
        before=s.path.read_bytes()
        with patch("seeed.request",return_value=[{"id":7,"device_name":"Frame","mac_address":MAC,
                "online_status":0,"playlist_id":33,"page_id":77,"api_key":KEY,
                "manifest_url":"https://example.org/private","ssid":"private"}]) as transport:
            restored=Seeed(self.path)
            self.assertTrue(restored.status()["enabled"])
            self.assertEqual(restored.status()["downlink"]["result_type"],"bool")
            r=restored.diagnose()
            self.assertTrue(r["device_match"])
            self.assertEqual(r["online_status"],0)
            self.assertTrue(r["playlist_matches"]["playlist"])
            self.assertFalse(r["page_matches"]["page"])
            self.assertNotIn("private",json.dumps(r))
            self.assertNotIn(KEY,json.dumps(r))
            self.assertNotIn(MAC,json.dumps(r))
            restored.offer(b"one","info",NOW)
            self.assertEqual([call.args[1] for call in transport.call_args_list],
                             [V2+"device/list","/api/v1/user/device/status/7"])
            self.assertEqual(s.path.read_bytes(),before)

    def test_empty_catalog_shows_status_without_demo_or_switching_info(self):
        app=App(self.path,OfflineSource())
        app.local_now=lambda:NOW
        app.cache["art_attempt"]=NOW.timestamp()
        app.cache["children"]=[{"report":"sample","notice":""},{"report":"sample","notice":"sample"}]
        state=app.snapshot()
        self.assertEqual(state["mode"],"info")
        self.assertEqual(state["status_errors"]["art_candidates"],"catalog_empty")
        self.assertEqual(state["artwork"],[])
        self.assertEqual(state["frame_counts"]["report"],2)
        self.assertEqual(state["frame_counts"]["notice"],1)
        self.assertNotIn("sample",json.dumps(state))

    def test_color_profile_invalidates_old_black_and_white_hash_once(self):
        from hashlib import sha256
        s=Seeed(self.path)
        s.configure(CONFIG)
        self.admit_existing(s)
        s.offer(b"old-png","info",NOW)
        s.data["sent_hash"]=sha256(b"old-png").hexdigest()
        s.save()
        migrated=Seeed(self.path)
        migrated.offer(b"old-png","info",NOW)
        self.assertEqual(self.count("playlist"),2)
        self.assertEqual(self.count("page"),2)
        self.assertEqual(self.count("device/deploy"),2)
        Seeed(self.path).offer(b"old-png","info",NOW)
        self.assertEqual(self.count("page"),2)

    def test_color_upgrade_repaints_info_without_changing_quiet_schedule(self):
        app=App(self.path,OfflineSource())
        app.frames["panel"]=b"save of old RGB frame"
        app.state["published_mode"]="info"
        app.local_now=lambda: NOW.replace(hour=23)
        self.assertTrue(app.snapshot()["quiet"])
        self.assertFalse(app.snapshot()["manual"])
        app.tick()
        self.assertTrue(app.frames["panel"].startswith(b"\x89PNG"))
        self.assertTrue(app.snapshot()["quiet"])
        self.assertFalse(app.snapshot()["manual"])
        self.assertEqual(app.snapshot()["published_mode"],"info")
        self.assertEqual(self.calls,[])

    def test_exact_active_owned_e6_playlist_is_refreshed_at_most_once_without_reupload(self):
        s=Seeed(self.path)
        s.configure(CONFIG)
        self.admit_existing(s)
        s.offer(b"current","info",NOW)
        current=s.status()["page_id"]
        outgoing=[]
        def fake(key,endpoint,body=None,png=None):
            outgoing.append((endpoint,body,png))
            if endpoint.startswith(V2+"playlist/pages?"):
                return {"pages":[{"id":current,"dither":3,"resolution":"800x480"}]}
            if endpoint.startswith(V2+"device/playlist?"):
                return {"id":33,"pages":[{"id":current}]}
            if endpoint.startswith(V2+"page/detail?"):
                return {"id":current,"dither":3,"resolution":"800x480"}
            if endpoint==V2+"device/deploy":
                self.assertEqual(body,{"mode":"refresh","playlist_id":33,"mac_addresses":[MAC]})
                return True
            return self.fake(key,endpoint,body,png)
        with patch("seeed.request",side_effect=fake):
            self.assertTrue(s.verify_playlist()["active_latest"])
            result=s.verify_playlist(refresh=True)
            self.assertTrue(result["refresh_ok"])
            self.assertTrue(Seeed(self.path).verify_playlist(refresh=True)["refresh_duplicate"])
        self.assertTrue(all(frame is None for _,_,frame in outgoing))
        self.assertEqual(sum(path==V2+"device/deploy" for path,_,_ in outgoing),1)

    def test_refuse_refresh_when_playlist_is_not_managed(self):
        s=Seeed(self.path)
        s.configure(CONFIG)
        self.admit_existing(s)
        s.offer(b"current","info",NOW)
        current=s.status()["page_id"]
        def fake(key,endpoint,body=None,png=None):
            if endpoint.startswith(V2+"playlist/pages?"):
                return {"pages":[{"id":current,"dither":3,"resolution":"800x480"}]}
            if endpoint.startswith(V2+"device/playlist?"):
                return {"id":99,"pages":[{"id":12345}]}
            if endpoint.startswith(V2+"page/detail?"):
                return {"id":current,"dither":3,"resolution":"800x480"}
            return self.fake(key,endpoint,body,png)
        with patch("seeed.request",side_effect=fake):
            result=s.verify_playlist(refresh=True)
        self.assertFalse(result["active_playlist_matches"])
        self.assertFalse(result["refresh_dispatched"])
        self.assertEqual(self.count("device/deploy"),1)

    def test_fresh_existing_page_rebind_then_two_slot_rotation(self):
        calls=[]
        created=[]
        next_page=70
        active={}
        def mock(key,endpoint,body=None,png=None):
            nonlocal next_page
            calls.append((endpoint,body,png))
            if endpoint==V2+"device/list":return [{"id":7,"name":"Frame","mac_address":MAC}]
            if endpoint==V2+"playlist":
                created.append(33+len(created))
                return {"id":created[-1]}
            if endpoint=="/api/v1/oss/file/upload":
                return {"url":"https://example.org/png"}
            if endpoint==V2+"page":
                next_page+=1
                return {"id":next_page}
            if endpoint==V2+"playlist/upsert_pages":
                active[body["playlist_id"]]=body["pages"][0]["id"]
            if endpoint.startswith(V2+"playlist/pages?playlist_id="):
                return {"pages":[{"id":active[int(endpoint.rsplit("=",1)[1])]}]}
            return True
        s=Seeed(self.path)
        with patch("seeed.request",side_effect=mock):
            s.configure(CONFIG)
            self.admit_existing(s)
            s.offer(b"first","info",NOW)
            original=s.status()["page_id"]
            res=s.activate_playlist_rotation()
            self.assertTrue(res["accepted"])
            self.assertEqual(active[33],original)
            self.assertEqual(active[34],original)
            self.assertTrue(Seeed(self.path).activate_playlist_rotation()["already_active"])
            s=Seeed(self.path)
            s.offer(b"second","info",NOW)
            s.offer(b"third","art",NOW)
            s.offer(b"third","art",NOW)
        self.assertEqual(created,[33,34])
        self.assertEqual([body["playlist_id"] for ep,body,_ in calls if ep==V2+"device/down_link"],[34])
        self.assertEqual([body["pages"][0]["id"] for ep,body,_ in calls if ep==V2+"device/deploy"],[71,72,73])
        self.assertEqual(sum(ep=="/api/v1/oss/file/upload" for ep,_,_ in calls),3)
        self.assertEqual(len(active),2)

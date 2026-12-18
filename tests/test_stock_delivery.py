"""Offline stock E1002 post-send verification and safe, bounded downlink recovery."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from seeed import Seeed, DeliveryError, V2

T = datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone(timedelta(hours=9)))
MAC = "00:11:22:33:44:55"


class StockDeliveryTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.calls = []
        self.pages = {}
        self.contact = -1
        self.active = 101
        self.bad_mac = False
        self.error = ""
        self.s = Seeed(self.path)
        stub = patch("seeed.request", side_effect=self.gateway)
        stub.start()
        self.addCleanup(stub.stop)
        self.s.configure(dict(device_id=7, key="test-key", enabled=True, consent=True))
        self.s.data.update(sole_photoframe_playlist_v1=True,sole_approved_device="7")
        self.s.offer(b"first", "info", T)
        self.s.data["alternate_playlist_id"] = 34
        self.s.save()
        self.tick(1)
        self.calls.clear()

    def tick(self, seconds, data=b"new"):
        self.s.offer(data, "info", T+timedelta(seconds=seconds))

    def gateway(self, key, path, body=None, png=None):
        self.calls.append((path, body, png))
        if self.error and path.startswith(self.error):
            raise DeliveryError("Unavailable")
        if path == V2+"device/list":
            return [{"id":7, "mac_address":MAC if not self.bad_mac else "00:11:22:33:44:66",
                     "last_seen":int((T.timestamp()+self.contact)*1000)}]
        if path == V2+"playlist":
            return {"id":33}
        if path == "/api/v1/oss/file/upload":
            return {"url":"https://example.org/"+sha256(png).hexdigest()+"?sig=private"}
        if path == V2+"page":
            page = len(self.pages)+101
            self.pages[page] = dict(id=page, **body["pages"][0])
            return {"id":page}
        if path.startswith(V2+"playlist/pages?"):
            return {"pages":[self.pages[max(self.pages)]]}
        if path.startswith(V2+"page/detail?"):
            return {"page":self.pages[max(self.pages)]}
        if path.startswith(V2+"device/playlist?"):
            row = self.pages.get(self.active, {"id":900, "name":"Other", "dither":3, "resolution":"800x480"})
            return {"playlist":{"id":88,"pages":[{"id":999, "page":row}]}}
        if path in (V2+"playlist/upsert_pages", V2+"device/deploy"):
            return True
        raise AssertionError("Unexpected route")

    def writes(self):
        return [(path,body) for path,body,_ in self.calls if body is not None]

    def test_one_retry_after_contact_only_no_upload_even_on_restart(self):
        self.tick(80)
        self.assertEqual(self.calls, [])
        self.tick(120)
        self.tick(500)
        self.assertEqual(self.writes(), [])
        self.contact = 710
        self.tick(810)
        self.assertEqual(self.writes(), [(V2+"device/deploy",
                          {"mode":"replace","mac_addresses":[MAC],"pages":[{"id":102,"sort":0}]})])
        self.s = Seeed(self.path)
        self.contact = 900
        self.tick(1050)
        self.tick(1500)
        self.assertEqual(len(self.writes()), 1)
        self.assertFalse(any(png for _,_,png in self.calls))
        self.assertNotIn("private", self.s.path.read_text())

    def test_clone_with_rotating_query_and_different_ids_no_false_retry(self):
        latest = dict(self.pages[102])
        latest.update(id=800, name="", data=latest["data"].split("?")[0]+"?sig=rotated")
        self.pages[800] = latest
        self.pages[801] = dict(latest, id=102)
        self.active = 800
        self.contact = 90
        self.tick(120)
        self.assertIn("활성 목록 일치", self.s.status()["delivery_note"])
        self.assertIn("표시 미확인", self.s.status()["delivery_note"])
        self.assertEqual(self.writes(), [])
        self.calls.clear()
        self.tick(500)
        self.assertFalse(self.calls)
        self.assertNotIn("private", json.dumps(self.s.verify_playlist()))

    def test_one_old_observation_not_enough_and_recovered_frame_is_not_resent(self):
        self.contact = 50
        self.tick(160)
        self.assertEqual(self.writes(), [])
        self.active = 102
        self.tick(290)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.s.data["delivery_watch"]["next"], 0)

    def test_no_retry_unknown_or_unauthorized_or_different_device(self):
        self.contact = 15
        self.active = -1
        self.tick(160)
        self.tick(500)
        self.active = 101
        self.bad_mac = True
        self.tick(850)
        self.tick(1250)
        self.bad_mac = False
        self.error = V2+"page/detail?"
        self.tick(1700)
        self.tick(2100)
        self.assertEqual(self.writes(), [])
        self.assertIn("확인 불가",self.s.status()["delivery_note"])

    def test_timeout_is_not_replayed_and_disable_stops_readback(self):
        self.contact = 20
        self.tick(120)
        self.error = V2+"device/deploy"
        self.tick(280)
        self.assertIn("재요청 결과 미확인",self.s.status()["delivery_note"])
        self.s = Seeed(self.path)
        self.tick(900)
        self.assertEqual(len(self.writes()), 1)
        self.s.configure({"enabled":False,"forget":True})
        self.calls.clear()
        self.tick(1500)
        self.assertFalse(self.calls)

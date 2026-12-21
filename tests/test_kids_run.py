import unittest
from urllib.error import HTTPError
from main import App
import test_kids_gpt

class DigestTests(unittest.TestCase):
    setUp=test_kids_gpt.KidsGPT.setUp
    call=test_kids_gpt.KidsGPT.call

    def test_preflight(self):
        path="kids-digest/check"
        with self.assertRaises(HTTPError) as e:self.call(path,{})
        self.assertEqual(e.exception.code,403)
        m=self.call("kids-digest")
        with self.assertRaises(HTTPError):self.call(path,{"text":"wrong"},m["session"])
        self.assertEqual(self.call(path,{},m["session"]),dict(status="ready",pending_count=3,entry_count=3))
        self.assertFalse(self.app.kids_approved)
        self.app.kids_approved={r["key"]:dict(digest=r["digest"],summary="기존 요약") for r in m["entries"]}
        self.assertEqual(self.call(path,{},m["session"])["pending_count"],0)
        self.assertEqual(len(self.app.kids_approved),3)

    def test_save(self):
        s=self.call("state")
        for v in [dict(digest_time="25:20"),dict(digest_time="19:99"),dict(digest_enabled="true")]:
            with self.assertRaises(HTTPError):self.call("config",v,s["session"])
        self.call("config",dict(digest_time="20:01",digest_enabled=False),s["session"])
        a=App(self.app.path)
        self.assertFalse(a.cfg["digest_enabled"])
        self.assertEqual(a.cfg["digest_time"],"20:01")
        self.assertEqual(a.cfg["sync_time"],s["settings"]["sync_time"])
        self.assertFalse(a.kids_approved)

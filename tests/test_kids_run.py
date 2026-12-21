from datetime import datetime, timedelta
from pathlib import Path
import tempfile, unittest
from unittest.mock import patch
from urllib.error import HTTPError
from test_kids_gpt import note, KST
import test_kids_gpt
from main import App
from kids_review import concise

class DigestTests(unittest.TestCase):
    def setUp(self):
        test_kids_gpt.KidsGPT.setUp(self)
        self.now=datetime(2026,12,21,19,50,tzinfo=KST)
        self.app.digest_since=self.now-timedelta(days=1)
        self.app.local_now.return_value=self.now

    call=test_kids_gpt.KidsGPT.call

    def test_manual_http_and_preserve(self):
        path="kids-digest/run"
        with self.assertRaises(HTTPError) as e:self.call(path,{})
        self.assertEqual(e.exception.code,403)
        m=self.call("kids-digest")
        old=m["entries"][0]
        self.app.kids_approved[old["key"]]=dict(digest=old["digest"],summary="이미 검토한 문장")
        r=self.call(path,{},m["session"])
        self.assertEqual((r["status"],r["count"]),("applied",2))
        self.assertNotIn("독서 행사",str(r))
        self.assertEqual(self.app.kids_approved[old["key"]]["summary"],"이미 검토한 문장")
        before=self.call("preview.png")
        self.app.tick()
        self.assertNotEqual(before,self.call("preview.png"))
        self.assertEqual(self.call("state")["kids_digest_status"]["pending_count"],0)
        self.assertEqual(self.call(path,{},m["session"])["status"],"empty")
        self.assertFalse(self.call("kids-digest")["has_updates"])

    def test_scheduling_and_late_sync(self):
        a=self.app
        a.cfg.update(sync_enabled=True)
        a.run_due_digest(self.now-timedelta(seconds=1))
        self.assertFalse(a.kids_approved)
        a.run_due_digest(self.now)
        self.assertEqual(len(a.kids_approved),3)
        note(self.archive,"children/123/reports",94,"책 읽기와 미술 활동",date_written="2026-12-21",center=20,cls=25)
        a.run_due_digest(self.now+timedelta(minutes=1))
        self.assertEqual(a.kids_metadata()["pending_count"],1)
        a.state["sync"]={"last_success_at":(self.now+timedelta(minutes=2)).isoformat()}
        a.run_due_digest(self.now+timedelta(minutes=3))
        self.assertEqual(a.kids_metadata()["pending_count"],0)
        self.assertEqual(a.state["digest_run"]["count"],1)
        a.tick()
        fresh=App(a.path)
        self.assertEqual(fresh.state["digest_daily"],a.state["digest_daily"])

    def test_save(self):
        s=self.call("state")
        with self.assertRaises(HTTPError):self.call("config",dict(digest_time="25:20"),s["session"])
        self.call("config",dict(digest_time="20:01",digest_enabled=False),s["session"])
        a=App(self.app.path)
        self.assertFalse(a.cfg["digest_enabled"])
        self.assertEqual(a.cfg["digest_time"],"20:01")
        self.assertEqual(a.cfg["sync_time"],s["settings"]["sync_time"])
        a.run_due_digest(self.now+timedelta(hours=1))
        self.assertFalse(a.kids_approved)

    def test_skip_private_and_greeting(self):
        self.assertFalse(concise(dict(kind="report",text="안녕하세요. 전화번호 010-3333-5555. 투약 안내")))
        self.assertEqual(concise(dict(kind="notice",text="안녕하세요. 4월 문집을 보내드립니다. 기한 내 제출해 주시면 감사하겠습니다.")),"4월 문집 · 기한 내 제출")

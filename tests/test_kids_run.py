from datetime import datetime, timedelta
from urllib.error import HTTPError
from unittest.mock import patch
import unittest
import test_kids_gpt
from test_kids_gpt import KST
from dot_queue import DotQueue

class DotSummaryTests(unittest.TestCase):
    def setUp(self):
        test_kids_gpt.KidsGPT.setUp(self)
        self.now=datetime(2026,12,21,19,50,tzinfo=KST)
        self.app.local_now.return_value=self.now
        self.app.kick_dot_worker=lambda: None

    call=test_kids_gpt.KidsGPT.call

    def test_private_endpoint_queues_without_automatic_local_summary(self):
        with self.assertRaises(HTTPError) as e:
            self.call("kids-digest/run",{})
        self.assertEqual(e.exception.code,403)
        token=self.call("state")["session"]
        self.assertEqual(self.call("kids-digest/run",{},token)["status"],"not_linked")
        self.app.dot_relay={"active":True}
        a=self.call("kids-digest/run",{},token)
        b=self.call("kids-digest/run",{},token)
        self.assertEqual(a,b)
        self.assertEqual(a["kind"],"kids")
        self.assertEqual(a["status"],"queued")
        self.assertFalse(self.app.kids_approved)
        self.assertTrue(self.call("kids-digest")["has_updates"])
        self.assertEqual(self.call("dot-jobs",{"action":"claim","id":a["id"]},token)["status"],"ignored")
        self.assertEqual(self.app.dot_queue.next_signal(self.now),a["id"])
        self.assertEqual(self.call("dot-jobs",{"action":"claim","id":a["id"]},token)["status"],"running")
        self.assertEqual(self.call("dot-jobs",{"action":"claim","id":a["id"]},token)["status"],"ignored")
        self.assertEqual(self.call("dot-jobs",{"action":"finish","id":a["id"],"status":"done"},token)["status"],"done")

    def test_respects_separate_schedules_and_waits_for_sync(self):
        a=self.app
        a.dot_relay={"active":True}
        a.cfg.update(sync_enabled=True,dot_art_time="19:50")
        a.run_due_digest(self.now-timedelta(seconds=1))
        self.assertFalse(a.dot_queue.public_state(self.now))
        a.run_due_digest(self.now)
        self.assertEqual(set(a.dot_queue.public_state(self.now)),{"art"})
        a.state["sync"]={"last_success_at":(self.now+timedelta(minutes=1)).isoformat()}
        t=self.now+timedelta(minutes=2)
        a.local_now.return_value=t
        a.run_due_digest(t)
        b=a.dot_queue.public_state(t)
        self.assertEqual(set(b),{"kids","art"})
        self.assertFalse(a.kids_approved)
        a.run_due_digest(t+timedelta(minutes=1))
        self.assertEqual(DotQueue(a.path).public_state(t),b)

    def test_settings_validation_and_sync_preserved(self):
        s=self.call("state")
        with self.assertRaises(HTTPError):
            self.call("config",dict(dot_art_time="25:20"),s["session"])
        self.call("config",dict(digest_time="20:01",dot_art_time="17:10"),s["session"])
        c=self.call("state")["settings"]
        self.assertEqual((c["digest_time"],c["dot_art_time"]),("20:01","17:10"))
        self.assertEqual(c["sync_time"],s["settings"]["sync_time"])

    def test_probe_cannot_activate_without_claim(self):
        token=self.call("state")["session"]
        job=self.call("dot-jobs",{"action":"configure","repository":"example/photoframe-dot-signal",
                                 "branch":"photoframe-dot-wake"},token)
        self.assertFalse(self.call("dot-jobs")["linked"])
        self.assertEqual(self.call("dot-jobs",{"action":"finish","id":job["id"],"status":"done"},token)["status"],"ignored")
        self.app.dot_queue.next_signal(self.now)
        self.call("dot-jobs",{"action":"claim","id":job["id"]},token)
        self.call("dot-jobs",{"action":"finish","id":job["id"],"status":"done"},token)
        self.assertTrue(self.call("dot-jobs")["linked"])

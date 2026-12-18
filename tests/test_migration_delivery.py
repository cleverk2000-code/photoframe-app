"""Offline tests for the deployment scope used on the existing E1002 frame."""
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from seeed import Seeed, V2

NOW=datetime(2026, 12, 18, 14, tzinfo=timezone(timedelta(hours=9)))
MAC="00:11:22:33:44:55"
DEVICE="7"
KEY="dummy-fixture-only"


class DeviceDeployScope(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.s=Seeed(Path(folder.name))
        self.s.data.update(enabled=True, device_id=DEVICE, key=KEY, mac=MAC)
        self.calls=[]
        self.membership=True

    def server(self,key,path,body=None,png=None):
        self.calls.append((path,body,png))
        if path==V2+"device/list":
            return [{"id":int(DEVICE), "mac_address":MAC}]
        if path==V2+"playlist":
            return {"id":77}
        if path=="/api/v1/oss/file/upload":
            return {"url":"https://example.invalid/test.png"}
        if path==V2+"page":
            self.assertEqual((body["pages"][0]["dither"],body["pages"][0]["resolution"]),(3,"800x480"))
            return {"id":101}
        if path==V2+"playlist/upsert_pages":
            self.assertEqual(body,{"playlist_id":77,"pages":[{"id":101,"sort":0}]})
            return True
        if path==V2+"playlist/pages?playlist_id=77":
            return {"pages":[{"id":101}]} if self.membership else {"pages":[{"id":999}]}
        if path==V2+"device/deploy":
            self.assertEqual(body,{"mode":"replace","mac_addresses":[MAC],"pages":[{"id":101,"sort":0}]})
            return True
        self.fail("Unexpected delivery endpoint")

    def approve_existing(self):
        self.s.data.update(sole_photoframe_playlist_v1=True,sole_approved_device=DEVICE)

    def test_existing_device_verified_membership_exact_replace_and_no_immediate_duplicate(self):
        self.approve_existing()
        with patch("seeed.request",side_effect=self.server):
            self.s.offer(b"stand-in-PNG","art",NOW)
            before=list(self.calls)
            self.s.offer(b"stand-in-PNG","art",NOW+timedelta(seconds=40))
        self.assertEqual([row[0] for row in before].count(V2+"device/deploy"),1)
        self.assertEqual(self.calls,before)
        self.assertTrue(self.s.status()["last_sent"])

    def test_wrong_page_in_dedicated_list_never_deploys(self):
        self.approve_existing()
        self.membership=False
        with patch("seeed.request",side_effect=self.server):
            self.s.offer(b"stand-in-PNG","art",NOW)
        self.assertNotIn(V2+"device/deploy",[row[0] for row in self.calls])
        self.assertFalse(self.s.status()["last_sent"])

    def test_device_without_last_approval_cannot_upload_or_replace(self):
        for approval in (None,"8"):
            if approval:self.s.data.update(sole_photoframe_playlist_v1=True,sole_approved_device=approval)
            with patch("seeed.request",side_effect=self.server):
                self.s.offer(b"stand-in-PNG","info",NOW)
        self.assertFalse(any(body or png for _,body,png in self.calls))

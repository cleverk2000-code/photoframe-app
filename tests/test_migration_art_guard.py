"""Release checks for 0.1.20 PhotoFrame migration. No live endpoints or data."""
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image
from main import App, HERE
from render import SIZE


def sample_image():
    out = BytesIO()
    Image.new("RGB", (200, 400), (240, 123, 120)).save(out, format="PNG")
    return out.getvalue()


class ArtworkGuard(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = App(self.tmp.name)
        self.now = datetime(2026, 12, 18, 13, tzinfo=ZoneInfo("Asia/Seoul"))
        self.app.local_now = lambda: self.now
        self.app.desired = lambda n=None: "art"
        self.out = Path(self.tmp.name) / "panel.png"
        self.item = {"id": "verified-id", "image_url": "offline-fixture"}

    def test_empty_and_failed_source_never_offer_over_last_frame(self):
        old = sample_image()
        self.app.frames["panel"] = old
        self.out.write_bytes(old)
        self.app.state.update(published_mode="art", published_art_id="last-good")
        for day, rows, payload in (
            (None, [], None),
            (self.now.date().isoformat(), [self.item], b"not an image"),
            ("2026-12-17", [self.item], sample_image()),
        ):
            self.app.cache.update(artworks=rows, art_day=day)
            with patch.object(self.app, "update_content"), patch.object(self.app.source, "art_image", return_value=payload), patch.object(self.app.seeed, "offer") as offer:
                self.app.tick()
            offer.assert_not_called()
            self.assertEqual(self.out.read_bytes(), old)
            self.assertEqual(self.app.frames["panel"], old)
            self.assertEqual(self.app.state["published_art_id"], "last-good")

    def test_boot_does_not_restore_unverified_art(self):
        self.out.write_bytes(sample_image())
        self.app.state.update(published_mode="art")
        with patch.object(self.app, "update_content"), patch.object(self.app.seeed, "offer") as offer:
            self.app.tick(boot=True)
        self.assertNotIn("panel", self.app.frames)
        offer.assert_not_called()
        self.assertFalse((HERE / "assets" / "first-steps.jpg").exists())
        self.app.cache["art_attempt"] = self.now.timestamp()
        status = self.app.snapshot()
        self.assertEqual(status["artwork"], [])
        self.assertEqual(status["status_errors"].get("art_candidates"), "catalog_empty")

    def test_valid_art_renders_fully_and_is_offered(self):
        self.app.cache["artworks"] = [self.item]
        with patch.object(self.app, "update_content"), patch.object(self.app.source, "art_image", return_value=sample_image()), patch.object(self.app.seeed, "offer") as offer:
            self.app.tick()
        self.assertEqual(offer.call_count, 1)
        self.assertEqual(self.app.state["published_art_id"], self.item["id"])
        with Image.open(self.out) as rendered:
            self.assertEqual(rendered.size, SIZE)

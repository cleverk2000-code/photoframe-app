"""Small, fixed Chicago Open Access catalog. No names, keys or user paths."""
from functools import lru_cache
import hashlib
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile, BadZipFile

ASSETS = Path(__file__).parent / "assets"
PACK_SHA256 = "c222fb0dc4e434bb67622f7e73d7ed3caa30b0ed709c15f40af826fa4895b464"
CATALOG = {str(r["id"]): r for r in json.loads((ASSETS/"chicago.json").read_text("utf-8"))
           if r.get("is_public_domain") is True}


def image_path(row):
    return "https://www.artic.edu/iiif/2/" + row["image_id"] + "/full/843,/0/default.jpg"


@lru_cache(maxsize=1)
def _images():
    # Never extract archive paths or derive paths from network/cache data.
    try:
        blob = (ASSETS/"chicago.pack").read_bytes()
        if hashlib.sha256(blob).hexdigest() != PACK_SHA256:
            return {}
        with ZipFile(BytesIO(blob)) as pack:
            return {key:pack.read(key+".webp") for key in CATALOG}
    except (OSError, BadZipFile, KeyError):
        return {}


def local_image(item):
    key = str(item.get("id", ""))
    row = CATALOG.get(key)
    if row and item.get("image_url") == image_path(row):
        return _images().get(key)
    return None


def archive(day, parse):
    """Rotate curator-reviewed Chicago works before recent-history sorting."""
    rows = list(CATALOG.values())
    shift = (day.toordinal() * 7) % len(rows)
    for row in rows[shift:] + rows[:shift]:
        item = parse(row)
        if not item or not local_image(item):
            continue
        title, artist, ko, en = row["labels"]
        item.update(title=title,artist=artist,description_ko=ko,description_en=en,
                    reason="시카고 미술관 · 소장품 사본")
        yield item

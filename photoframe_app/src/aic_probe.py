"""Bounded random museum connectivity check. Never persists or schedules content."""
from datetime import datetime
from io import BytesIO
import re
from threading import Lock
import time
from zoneinfo import ZoneInfo
from PIL import Image

SEARCH = "https://api.artic.edu/api/v1/artworks/search"
IIIF = "https://www.artic.edu/iiif/2"
MAX_CANDIDATES = 30
MAX_IMAGES = 12
_PROBE_LOCK = Lock()

def _query(n):
    return {
        "resources": "artworks", "boost": False, "limit": MAX_CANDIDATES,
        "fields": ["id", "title", "artist_title", "artwork_type_title",
                   "is_public_domain", "is_boosted", "image_id"],
        "query": {"function_score": {
            "query": {"bool": {"filter": [
                {"term": {"is_public_domain": True}},
                {"term": {"artwork_type_title.keyword": "Painting"}},
                {"exists": {"field": "image_id"}},
                {"exists": {"field": "thumbnail.width"}},
                {"exists": {"field": "thumbnail.height"}},
            ]}},
            "boost_mode": "replace", "random_score": {"field": "id", "seed": n},
        }},
    }

def _count(result, key):
    result[key] = result.get(key, 0)+1

def _check(get, seed, *, sleep=time.sleep, clock=time.monotonic):
    started = clock()
    out = {"requested": MAX_CANDIDATES, "image_limit": MAX_IMAGES,
           "records": 0, "candidates": 0, "catalog_matches": None,
           "images_attempted": 0, "images_ok": 0, "image_statuses": {}}
    meta_diag = {}
    try:
        payload = get(SEARCH, payload=_query(seed), cap=250000, timeout=7, diagnostic=meta_diag)
        out["search_status"] = meta_diag.get("http_status", 200)
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            out["stop"] = "invalid_catalog"
            return out
        total = (payload.get("pagination") or {}).get("total")
        out["catalog_matches"] = total if type(total) is int and total >= 0 else None
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        out["search_status"] = meta_diag.get("http_status") or getattr(exc, "status", None)
        out["stop"] = "catalog_unavailable"
        return out
    out["records"] = len(rows)
    candidates = {}
    for row in rows[:MAX_CANDIDATES]:
        if not isinstance(row, dict): continue
        ident, image = row.get("id"), row.get("image_id")
        if (type(ident) is int and ident > 0 and row.get("is_public_domain") is True
                and row.get("artwork_type_title") == "Painting" and isinstance(image, str)
                and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", image)):
            candidates.setdefault(ident,image)
    out["candidates"] = len(candidates)
    sample = list(dict.fromkeys(candidates.values()))[:MAX_IMAGES]
    forbidden = 0
    out["stop"] = "sample_complete" if sample else "no_candidates"
    for image in sample:
        if clock()-started >= 32:
            out["stop"] = "time_limit"
            break
        sleep(1.05)
        out["images_attempted"] += 1
        marker = {}
        try:
            raw = get(f"{IIIF}/{image}/full/843,/0/default.jpg",
                      raw=True, cap=3500000, timeout=4, diagnostic=marker)
            with Image.open(BytesIO(raw)) as img:
                if img.format != "JPEG" or img.width*img.height > 6000000:
                    raise ValueError("invalid image")
                img.load()
            out["images_ok"] += 1
            _count(out["image_statuses"],"200_jpeg")
            forbidden = 0
        except (OSError, RuntimeError, ValueError, TypeError, Image.DecompressionBombError) as exc:
            status = getattr(exc,"status",None) or marker.get("http_status")
            _count(out["image_statuses"],str(status) if status and status!=200 else "invalid_or_unavailable")
            forbidden = forbidden+1 if status in (403,429) else 0
            if forbidden >= 3:
                out["stop"] = "repeated_access_restriction"
                break
    return out

def probe(get, seed=None):
    if seed is None:
        seed = int(datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d"))
    if type(seed) is not int or not 1<=seed<=2147483647:
        raise ValueError("테스트 번호가 올바르지 않습니다.")
    if not _PROBE_LOCK.acquire(blocking=False):
        return {"stop":"already_running"}
    try:
        return _check(get,seed)
    finally:
        _PROBE_LOCK.release()

"""Read-only Seeedash membership check. Never infer the physical screen from it.

Run inside the existing add-on: PYTHONPATH=/app python -B - < this_file
Only fixed-origin GETs, no storage, secrets, arbitrary page inputs, or URL output.
"""
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode

from seeed import (V2, E1002_DITHER, E1002_RESOLUTION, DeliveryError, Seeed,
                   _asset_id, _page_meta, devices, request)


def _num(value, zero=False):
    if re.fullmatch(r"(?:0|[1-9][0-9]{0,18})" if zero else r"[1-9][0-9]{0,18}", str(value)):
        return int(value)
    return None


def _alias(value):
    # Stable opaque identifiers solely for comparing consecutive observations.
    # Hide even the IDs of unrelated manual designs in diagnostic output.
    return hashlib.sha256(f"slot:{value}".encode()).hexdigest()[:16] if value else None


def _records(d):
    watch = d.get("delivery_watch") or {}
    if not isinstance(watch, dict) or _num(watch.get("page")) != _num(d.get("page_id")):
        return {}
    prior = watch.get("prior")
    rows = [watch] + (prior[:4] if isinstance(prior, list) else [])
    records = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        page = _num(row.get("page"))
        tag, asset = row.get("tag"), row.get("asset")
        if (page and page not in records and re.fullmatch(r"PhotoFrame [a-f0-9]{12}", str(tag))
                and re.fullmatch(r"[a-f0-9]{64}", str(asset))):
            records[page] = ("latest" if not index else "prior" + str(index), tag, asset)
    return records


def _evidence(row, record):
    _, tag, asset = record
    url_hash = next((v for field in ("data", "image_url", "url")
                     if (v := _asset_id(row.get(field)))), None)
    return {"same_tag": row.get("name") == tag,
            "same_asset": url_hash == asset,
            "same_thumbnail": _asset_id(row.get("thumbnail")) == asset,
            "has_asset": bool(url_hash),
            "is_img": row.get("type") == "img",
            "e6": str(row.get("dither")) == str(E1002_DITHER),
            "resolution_800x480": row.get("resolution") == E1002_RESOLUTION}


def _inspect(d, active):
    """Only query detail on a unique device snapshot with a known local source."""
    if not isinstance(active, dict) or not isinstance(active.get("pages"), list):
        return {"state": "invalid_list"}
    pages = active["pages"]
    if len(pages) > 100 or any(not isinstance(row, dict) for row in pages):
        return {"state": "invalid_list"}
    records = _records(d)
    playlist = _num(active.get("id")) or _num(active.get("playlist_id"))
    pending = active.get("pending_deploy")
    ordered = []
    candidates = []
    for raw in pages:
        row = _page_meta(raw)
        pos = _num(raw.get("sort"), zero=True)
        snap, source = _num(row.get("id")), _num(row.get("source_page_id"))
        rid = _num(raw.get("row_id"))
        snapshot = row.get("kind") == "snapshot" or source is not None
        item = {"sort": pos, "row": _alias(rid), "id": _alias(snap),
                "source": _alias(source), "snapshot": snapshot}
        record = records.get(source)
        if record and snapshot and snap:
            evidence = _evidence(row, record)
            item.update(source_match=record[0], **evidence)
            if evidence["same_tag"] or evidence["same_asset"]:
                candidates.append((item, snap, source, record))
        else:
            item.update(source_match=None)
        ordered.append(item)
    # The Seeedash device editor displays (sort ?? 0) ascending.
    ordered.sort(key=lambda row: row["sort"] or 0)
    def unique(field):
        values = {x[field] for x in ordered}
        return None not in values and len(values) == len(ordered)
    report = {"device_list": _alias(playlist),
              "workspace_id_matches": bool(playlist and playlist == _num(d.get("playlist_id"))),
              "pending_deploy": pending if type(pending) is bool else None,
              "order_unambiguous": unique("sort"), "row_ids_unique": unique("row"),
              "page_ids_unique": unique("id"), "ordered": ordered,
              "known_sources": sum(row["source_match"] is not None for row in ordered),
              "physical_display_verified": False}
    if len(candidates) != 1 or report["known_sources"] != 1:
        report["state"] = "ambiguous" if report["known_sources"] > 1 else "no_verified_source"
        return report
    item, sid, source, record = candidates[0]
    report["position"] = ordered.index(item) + 1
    report["source_match"] = record[0]
    if not report["page_ids_unique"]:
        report["state"] = "ambiguous"
        return report
    try:
        detail = request(d["key"], V2+"page/detail?"+urlencode({"page_id":sid, "kind":"snapshot"}))
    except DeliveryError as ex:
        report.update(state="snapshot_unavailable", code=_num(ex.code))
        return report
    if not isinstance(detail, dict):
        report["state"] = "invalid_snapshot"
        return report
    detail = _page_meta(detail)
    evidence = _evidence(detail, record)
    src = _num(detail.get("source_page_id"))
    report["detail"] = {**evidence, "id_matches": _num(detail.get("id")) == sid,
                        "source_matches": src == source if src else None}
    exact = (report["detail"]["id_matches"] and src == source and
             all(evidence[k] for k in ("same_asset","same_tag","is_img","e6","resolution_800x480"))
             and item["same_tag"] and (not item["has_asset"] or item["same_asset"]))
    report["state"] = "snapshot_matches" if exact else "snapshot_inconclusive"
    return report


def standalone(directory):
    """Use only this add-on's configured device. Recheck local state after the GETs."""
    d = Seeed(directory).data
    if not isinstance(d, dict) or d.get("enabled") is not True or not all(
            d.get(k) for k in ("key","device_id","mac","page_id","playlist_id")) or d.get("pending"):
        return {"state":"not_ready"}
    if devices(d["key"]).get(str(d["device_id"]), {}).get("mac") != d["mac"]:
        return {"state":"device_mismatch"}
    payload = request(d["key"], V2+"device/playlist?"+urlencode({"mac_address": d["mac"], "type":"all"}))
    active = payload.get("playlist", payload) if isinstance(payload, dict) else payload
    report = _inspect(d, active)
    if Seeed(directory).data != d:
        return {"state":"local_state_changed"}
    return report


if __name__ == "__main__":
    try:
        print(json.dumps(standalone(Path(os.getenv("PHOTOFRAME_DATA_DIR","/data")))))
    except Exception:
        # Fail closed. Never include an exception string, traceback or upstream data.
        print('{"state":"read_failed"}')


def direct_scope(directory, payload):
    """One exact, unchanged-photo refresh; fail closed before any vendor write."""
    if payload not in ({}, {"confirm":"verify-existing-photoframe-only"}):
        raise ValueError("잘못된 읽기 검사 요청입니다.")
    try:
        report = standalone(directory)
        result = {"state":report.get("state","unknown")}
        for field in ("pending_deploy","order_unambiguous","row_ids_unique","page_ids_unique",
                      "known_sources","position","workspace_id_matches"):
            if field in report and (report[field] is None or type(report[field]) in (int,bool)):
                result[field] = report[field]
        result["member_count"] = len(report.get("ordered",[]))
        if payload == {}:
            return result
        if (result["state"] != "snapshot_matches" or result.get("pending_deploy") is not False
                or not all(result.get(f) for f in ("order_unambiguous","row_ids_unique","page_ids_unique"))
                or result.get("known_sources") != 1):
            return {**result,"probe":"no_write_preflight_not_exact"}
        d=Seeed(directory).data
        key,mac=d["key"],d["mac"]
        endpoint=V2+"device/playlist?"+urlencode({"mac_address":mac,"type":"all"})
        payload2=request(key,endpoint)
        active=payload2.get("playlist",payload2) if isinstance(payload2,dict) else payload2
        current=_inspect(d,active)
        if current != report or not isinstance(active,dict):
            return {**result,"probe":"no_write_concurrent_change"}
        members=active.get("pages")
        if not isinstance(members,list) or any(not isinstance(x,dict) for x in members):
            return {**result,"probe":"no_write_member_shape"}
        ordered=sorted(members,key=lambda x:_num(x.get("sort"),zero=True))
        row=_page_meta(ordered[result["position"]-1])
        source=_num(row.get("source_page_id"))
        if not source or source not in _records(d):
            return {**result,"probe":"no_write_source_unknown"}
        linked=request(key,V2+"page/deployed-devices?"+urlencode({"page_id":source,"type":"img"}))
        rows=linked.get("devices") if isinstance(linked,dict) else None
        if not isinstance(rows,list) or len(rows)!=1:
            return {**result,"probe":"no_write_link_scope_unconfirmed"}
        linked_mac=rows[0]
        if isinstance(linked_mac,dict):
            linked_mac=linked_mac.get("mac_address") or linked_mac.get("macAddress")
        if linked_mac != mac or devices(key).get(str(d["device_id"]),{}).get("mac") != mac or Seeed(directory).data != d:
            return {**result,"probe":"no_write_exact_target_unconfirmed"}
        try:
            fd=os.open(directory/"seeed-direct-unchanged-refresh-v1.attempt",os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:
            return {**result,"probe":"no_write_already_attempted"}
        os.close(fd)
        try:
            request(key,V2+"device/deploy",{"mode":"refresh","page_ids":[source],"mac_addresses":[mac]})
        except DeliveryError as exc:
            return {**result,"probe":"vendor_response_not_accepted","status_code":exc.code if type(exc.code) is int else None}
        try:
            after_payload=request(key,endpoint)
            after=after_payload.get("playlist",after_payload) if isinstance(after_payload,dict) else after_payload
            summary=_inspect(d,after)
            unchanged=all(summary.get(f)==report.get(f) for f in ("device_list","ordered","pending_deploy","known_sources"))
        except Exception:
            unchanged=None
        return {**result,"probe":"vendor_accepted_exact_unchanged_refresh","unchanged_membership_readback":unchanged}
    except Exception:
        return {"state":"read_or_transport_inconclusive"}

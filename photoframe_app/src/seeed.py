"""Opt-in stock E1002 delivery. Protocol: Seeed-Solution/reterminal_skill/skill/scripts/reterminal-skill.mjs."""
from datetime import datetime
import hashlib
import http.client
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import urlsplit, urlencode

HOST = "sensecraft-hmi-api.seeed.cc"
V2 = "/api/v2/user/"
# SenseCraft Seeedash's E1002 Full Color (Zo.E6) page profile. The generic
# CLI sample hardcodes BW=0; stock firmware honors the page's color mode.
E1002_DITHER = 3
E1002_RESOLUTION = "800x480"
PAGE_PROFILE = "e1002-e6-800x480"


class DeliveryError(Exception):
    """Only safe local messages, never include raw API text, URLs or tokens."""
    def __init__(self,message,code=None):
        super().__init__(message)
        self.code=code


def request(key, endpoint, body=None, png=None):
    headers = {"api-key": key, "Accept": "application/json"}
    if png is not None:
        boundary = secrets.token_hex(24)
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        data = bytearray()
        for field, value in body.items():
            data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode())
        data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{body["filename"]}"\r\nContent-Type: image/png\r\n\r\n'.encode())
        data.extend(png)
        data.extend(f"\r\n--{boundary}--\r\n".encode())
    elif body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    else:
        data = None
    # Fixed HTTPS origin. Do not forward credentials to redirects.
    conn = http.client.HTTPSConnection(HOST, timeout=12)
    try:
        conn.request("GET" if body is None else "POST", endpoint, data, headers)
        r = conn.getresponse()
        if r.status in (401, 403):
            raise DeliveryError("SenseCraft 키 또는 권한을 확인하세요.",r.status)
        if not 200 <= r.status < 300:
            raise DeliveryError(f"SenseCraft HTTP {r.status}",r.status)
        payload = json.loads(r.read(1024 * 1024))
        if not isinstance(payload, dict):
            raise DeliveryError("SenseCraft 응답 형식을 확인하세요.")
        code = str(payload.get("code", ""))
        if code in ("401", "403", "9003"):
            raise DeliveryError("SenseCraft 키 또는 권한을 확인하세요.")
        if code not in ("0", "200") or payload.get("result") is False:
            raise DeliveryError("SenseCraft 거절: " + (code if re.fullmatch(r"\d{1,6}", code) else "응답 오류"))
        return payload.get("result")
    except (OSError, http.client.HTTPException, ValueError):
        raise DeliveryError("SenseCraft 응답을 확인하지 못했습니다.") from None
    finally:
        conn.close()


def rows_for(key):
    rows = request(key, V2 + "device/list")
    if isinstance(rows, dict):
        rows = rows.get("list") or rows.get("devices") or rows.get("items")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def devices(key):
    found = {}
    for row in rows_for(key):
        if not isinstance(row, dict):
            continue
        ident = str(row.get("id", ""))
        mac = str(row.get("mac_address") or row.get("macAddress") or "")
        if not re.fullmatch(r"[1-9]\d{0,18}", ident) or not re.fullmatch(r"(?:[a-fA-F0-9]{2}[:-]?){5}[a-fA-F0-9]{2}", mac):
            continue
        if ident in found:
            raise DeliveryError("기기 ID가 중복됩니다.")
        found[ident] = {"id": ident, "mac": mac, "name": str(row.get("device_name") or row.get("name") or "reTerminal")[:64]}
    if not found:
        raise DeliveryError("이 키로 조회된 기기가 없습니다.")
    return found


def get_id(result, field):
    if isinstance(result, dict):
        ids = result.get("ids")
        ident = ids[0] if field == "page_id" and isinstance(ids, list) and ids else result.get("id") or result.get(field)
        if re.fullmatch(r"[1-9]\d{0,18}", str(ident)):
            return int(ident)
    raise DeliveryError("SenseCraft에서 ID를 돌려주지 않았습니다.")


def upload(key, mac, digest, png):
    result = request(key, "/api/v1/oss/file/upload", {
        "filename": "photoframe-" + digest[:16] + ".png", "mac_address": mac,
    }, png)
    for item in (result, result.get("data") if isinstance(result, dict) else None):
        if isinstance(item, dict):
            for field in ("url", "image_url", "file_url", "path", "object_url"):
                url = item.get(field)
                if isinstance(url, str) and len(url) <= 8192 and url.startswith("https://") and urlsplit(url).hostname:
                    return url
    raise DeliveryError("업로드한 PNG의 HTTPS 주소가 없습니다.")


def _epoch(value):
    """Seeed normally reports Unix milliseconds, but some versions return ISO timestamps."""
    if isinstance(value, bool):
        return 0
    try:
        seconds = float(value)
        if seconds >= 1e12:
            seconds /= 1000
        return int(seconds) if 0 < seconds < 1e11 else 0
    except (TypeError, ValueError):
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return int(stamp.timestamp()) if stamp.tzinfo else 0
        except (OverflowError, ValueError, OSError):
            return 0


def _asset_id(url):
    """A signed URL may be rotated; compare origin and immutable object path only."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    try:
        u = urlsplit(url)
        if u.hostname and u.path and u.path != "/":
            return hashlib.sha256(f"{u.hostname}:{u.port or 443}{u.path}".encode()).hexdigest()
    except ValueError:
        pass
    return None


def _page_meta(row):
    for field in ("page", "detail"):
        if isinstance(row.get(field), dict):
            row = {**row, **row[field]}
    return row


def _page_asset(row):
    for field in ("data", "image_url", "url", "thumbnail"):
        asset = _asset_id(row.get(field))
        if asset:
            return asset
    return None


def _known_frame(row, record):
    return bool(record and (
        any(str(row.get(field) or "") == str(record.get("page") or "-") for field in ("page_id", "source_page_id", "id"))
        or (record.get("asset") and record["asset"] == _page_asset(row))
        or (record.get("tag") and row.get("name") == record["tag"])
    ))


def _note(watch):
    if not watch:
        return ""
    message = {
        "waiting": "활성 목록 확인 대기",
        "unknown": "활성 목록 확인 불가",
        "different": "활성 목록 불일치",
        "matched": "활성 목록 일치",
        "stale": "이전 화면 유지",
        "retry": "기존 페이지 1회 재요청",
        "retry_unknown": "재요청 결과 미확인",
    }.get(watch.get("state"), "")
    if watch.get("post_contact"):
        return message + " · 전송 후 기기 접속 확인(표시 미확인)"
    return message + " · 전송 후 기기 접속 미확인"


class Seeed:
    """One dedicated playlist per verified device, single-flight and restart-safe."""
    def __init__(self, directory):
        self.path = directory / "seeed.json"
        self.lock = threading.RLock()
        try:
            self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
        except (OSError, ValueError):
            self.data = {}
        self.busy = False
        self.generation = 0
        self.retry = self.failures = 0
        self.error = ""

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fp:
            json.dump(self.data, fp)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, self.path)

    def status(self):
        with self.lock:
            d = self.data
            return {"downlink": d.get("downlink"), "rotation": bool(d.get("alternate_playlist_id")),
                    "enabled": d.get("enabled") is True, "key_set": bool(d.get("key")),
                    "device_id": d.get("device_id"), "device_name": d.get("name"),
                    "delivery_note": _note(d.get("delivery_watch")) if d.get("enabled") else "",
                    "last_sent": d.get("last_sent"), "busy": self.busy, "error": self.error,
                    "playlist_id": d.get("playlist_id"), "page_id": d.get("page_id"),
                    "uncertain": bool(d.get("creating") and not d.get("playlist_id")), "mode": d.get("mode")}

    def diagnose(self):
        """Read only the official device list. No raw device data, SSIDs or URLs returned."""
        with self.lock:
            d = dict(self.data)
        if not d.get("key"):
            raise ValueError("등록된 키가 없습니다.")
        try:
            match = [r for r in rows_for(d["key"]) if str(r.get("id")) == d.get("device_id")]
        except DeliveryError as ex:
            raise ValueError(str(ex)) from None
        if len(match) != 1:
            return {"device_match": False}
        row = match[0]
        if (row.get("mac_address") or row.get("macAddress")) != d.get("mac"):
            return {"device_match": False}
        out = {"device_match": True, "name_match": (row.get("device_name") or row.get("name")) == d.get("name")}
        fields = ("online_status", "online", "is_online", "status", "device_status",
                  "refresh_interval", "battery_saving", "power_saving", "last_online_time",
                  "last_seen", "last_update", "update_time", "updated_at", "last_sync_time",
                  "sync_time", "last_refresh_time", "firmware_version", "model", "device_model",
                  "last_heartbeat", "last_active_at", "active_time", "last_online_at")
        for key in fields:
            value = row.get(key)
            if isinstance(value, (int, bool)) or isinstance(value, str) and (
                re.fullmatch(r"[0-9TZv.+: -]{1,35}", value)
                or re.fullmatch(r"(?:offline|online|sleeping|sleep|awake|idle|active|standby|(?:reTerminal )?E[0-9]+)", value, re.I)
            ):
                out[key] = value
        for kind in ("playlist", "page"):
            ids = []
            for prefix in ("current_", "now_", "active_", "playing_", "last_", ""):
                obj = row.get(prefix+kind)
                value = row.get(prefix+kind+"_id")
                if value is None:
                    value = obj.get("id") if isinstance(obj, dict) else obj
                if re.fullmatch(r"[1-9]\d{0,18}", str(value)):
                    ids.append((prefix+kind, int(value) == d.get(kind+"_id")))
            out[kind+"_matches"] = dict(ids)
        # Only indicate the presence of vendor manifest fields, never their values.
        # Use the same read-only status response as the official Seeedash settings screen.
        try:
            status = request(d["key"], "/api/v1/user/device/status/"+str(d["device_id"]))
            for field in ("actual_interval","target_interval","actual_deep_sleep_enabled","target_deep_sleep_enabled"):
                value=status.get(field) if isinstance(status,dict) else None
                if type(value) in (int,bool):out[field]=value
            out["interval_status_available"]=isinstance(status,dict)
        except DeliveryError as exc:
            out["interval_status_available"]=False
            if type(exc.code) is int:out["interval_status_code"]=exc.code
        out["manifest_fields"] = [k for k in ("manifest","manifest_url","epd_url","images","playlist","pages","image_list","file_list","screen","sync_status","last_sync") if k in row]
        return out

    @staticmethod
    def _inspect_playlist(d):
        """Return redacted observations, not JPEG/PNG locations or private page metadata."""
        own_id, own_page = d["playlist_id"], d["page_id"]
        key, mac, dev = d["key"], d["mac"], d["device_id"]
        result = {}

        def lookup(name, endpoint):
            try:
                row = request(key, endpoint)
                result[name+"_ok"] = True
                return row
            except DeliveryError as ex:
                result[name+"_ok"] = False
                result[name+"_code"] = ex.code
                return None

        def pages(payload):
            if isinstance(payload, dict):
                payload = payload.get("pages")
            return [x for x in payload if isinstance(x, dict)] if isinstance(payload, list) else []

        own = lookup("own", V2+"playlist/pages?"+urlencode({"playlist_id": own_id}))
        active = lookup("active", V2+"device/playlist?"+urlencode({"mac_address": mac, "type": "all"}))
        if isinstance(active, dict) and isinstance(active.get("playlist"), dict):
            active = active["playlist"]
        rows = pages(own)
        device_rows = [_page_meta(x) for x in pages(active)]
        expected = {"page": own_page}
        match = next((x for x in rows if _known_frame(x, expected) or _known_frame(_page_meta(x), expected)), {})
        detail = lookup("detail", V2+"page/detail?"+urlencode({"page_id": own_page}))
        detail_matches = isinstance(detail, dict) and (
            _known_frame(detail, expected) or _known_frame(_page_meta(detail), expected))
        meta = _page_meta(detail if detail_matches else match)
        active_id = active.get("id", active.get("playlist_id")) if isinstance(active, dict) else None
        known = d.get("delivery_watch", {})
        asset = _page_asset(meta)
        expected_asset = known.get("asset") or asset
        expected_tag = known.get("tag")
        same_asset = bool(expected_asset and any(_page_asset(x) == expected_asset for x in device_rows))
        same_tag = bool(expected_tag and any(x.get("name") == expected_tag for x in device_rows))
        same_page = any(_known_frame(x, expected) for x in device_rows)
        previous = known.get("prior", [])
        older = any(_known_frame(x, r) for r in previous for x in device_rows)
        # A vendor-created copy may have different row and playlist IDs. Never
        # equate an ID alone to a matching object if it names a known older PNG.
        latest = same_asset or ((same_page or same_tag) and not older)
        result.update(
            detail_id_matches=detail_matches,
            active_latest_same_asset=same_asset, active_latest_same_tag=same_tag, active_latest_same_page=same_page,
            active_previous_managed=older and not latest,
            active_e6=any(str(x.get("dither")) == str(E1002_DITHER) for x in device_rows),
            active_resolution_800x480=any(str(x.get("resolution")) == E1002_RESOLUTION for x in device_rows),
            own_count=len(rows), active_count=len(device_rows), own_latest=bool(match),
            own_e6=str(meta.get("dither")) == str(E1002_DITHER),
            own_resolution_800x480=str(meta.get("resolution")) == E1002_RESOLUTION,
            own_asset_matches=bool(asset and asset == expected_asset),
            active_playlist_matches=str(active_id) == str(own_id), active_latest=latest,
            device_matches=False, last_seen=None,
        )
        try:
            matches = [row for row in rows_for(key) if str(row.get("id")) == dev]
            if len(matches) == 1 and (matches[0].get("mac_address") or matches[0].get("macAddress")) == mac:
                result.update(device_matches=True, last_seen=_epoch(matches[0].get("last_seen")) or None)
        except DeliveryError:
            pass
        return result

    def verify_playlist(self, refresh=False):
        """Read the official web-app playlist endpoints with the app's API key only."""
        with self.lock:
            d = dict(self.data)
            revision = self.generation
            if self.busy or not all(d.get(k) for k in ("enabled", "key", "playlist_id", "page_id")):
                raise ValueError("전송 중이거나 앱 전용 재생목록이 없습니다.")
        result = self._inspect_playlist(d)
        if not refresh:
            return result
        with self.lock:
            if (self.busy or self.generation != revision or self.data.get("page_id") != d["page_id"]
                    or self.data.get("playlist_id") != d["playlist_id"] or not result["own_ok"]
                    or not result["active_ok"] or result["own_count"] != 1 or not result["own_latest"]
                    or not result["own_e6"] or not result["own_resolution_800x480"]
                    or not result["device_matches"] or not result["active_latest"]):
                result["refresh_dispatched"] = False
                return result
            pair = f"{d['playlist_id']}:{d['page_id']}"
            if self.data.get("ui_refresh_attempt") == pair:
                result.update(refresh_dispatched=False, refresh_duplicate=True)
                return result
            self.data["ui_refresh_attempt"] = pair
            self.save()
            result["refresh_dispatched"] = True
            try:
                request(d["key"], V2+"device/deploy", {"mode":"refresh","playlist_id":d["playlist_id"],"mac_addresses":[d["mac"]]})
                result["refresh_ok"] = True
                self.data["ui_refreshed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())
                self.save()
            except DeliveryError as ex:
                result.update(refresh_ok=False, refresh_code=ex.code)
            return result

    def _check_receipt(self, now, revision, d):
        """An accepted down_link is not delivery. Observe unchanged frames too.

        A retry uses only the previously uploaded page's *same* playlist. It
        requires two stable observations, a post-accept device contact, and a
        previous PhotoFrame-owned page. Unknown or manually edited lists are
        never targeted by a repair and no second PNG is sent.
        """
        watch = dict(d["delivery_watch"])
        ts = int(now.timestamp())
        seen = None
        try:
            obs = self._inspect_playlist(d)
            seen = obs.get("last_seen")
            valid = (obs["own_ok"] and obs["detail_ok"] and obs["active_ok"] and obs["device_matches"]
                     and obs["detail_id_matches"] and obs["own_count"] == obs["active_count"] == 1
                     and obs["own_latest"] and obs["own_e6"] and obs["own_resolution_800x480"])
        except (DeliveryError, TypeError, KeyError, ValueError):
            valid = False
        if seen and watch["accepted"] < seen <= ts + 30:
            watch["post_contact"] = True
        watch["next"] = ts + 300
        stale = False
        if not valid:
            watch["state"] = "unknown"
        elif obs["active_latest"] and obs["active_e6"] and obs["active_resolution_800x480"]:
            watch["state"] = "matched"
            if watch.get("post_contact"):
                watch["next"] = 0
        elif (not obs["active_latest"] and obs["active_previous_managed"]
              and obs["own_asset_matches"] and watch.get("asset")):
            watch["state"] = "stale"
            stale = True
        else:
            watch["state"] = "different"
        if stale:
            watch.setdefault("stale_since", ts)
        else:
            watch.pop("stale_since", None)
        if ts - watch["accepted"] >= 3600 and watch["next"]:
            watch["next"] = ts + 1800
        retry = (stale and not watch.get("retried") and seen and watch["accepted"] < seen <= ts - 90
                 and ts - watch["stale_since"] >= 90)
        if stale and not retry and watch.get("post_contact") and not watch.get("retried"):
            watch["next"] = ts + 120
        with self.lock:
            if self.generation != revision or not self.data.get("enabled") or self.data.get("page_id") != d["page_id"]:
                return
            if retry:
                # Persist before POST. A timeout/restart cannot cause an unbounded replay.
                watch.update(retried=True, state="retry_unknown", next=ts+120)
            self.data["delivery_watch"] = watch
            self.save()
            if retry:
                try:
                    if d.get("sole_deploy_v2"):
                        request(d["key"], V2+"device/deploy",
                                {"mode":"replace","mac_addresses":[d["mac"]],"pages":[{"id":d["page_id"],"sort":0}]})
                    else:
                        request(d["key"], V2+"device/down_link",
                                {"mac_address": d["mac"], "type": 1, "playlist_id": d["playlist_id"]})
                except DeliveryError:
                    return
                watch.update(state="retry", accepted=ts, post_contact=False)
                self.save()

    def activate_playlist_rotation(self):
        """Attach the already uploaded E6 page to one fresh dedicated playlist, once."""
        with self.lock:
            d=self.data
            if self.busy or not d.get("enabled") or not d.get("key"):
                raise ValueError("자동 전송 연결과 작업 상태를 확인하세요.")
            key, mac = d["key"], d["mac"]
            page, previous = d.get("page_id"), d.get("playlist_id")
            if not page or not previous or not str(d.get("sent_hash","")).startswith(PAGE_PROFILE+":"):
                raise ValueError("전송이 완료된 앱 전용 E6 화면이 없습니다.")
            if d.get("alternate_playlist_id"):
                return {"already_active":True}
            stage="device"
            result={}
            try:
                if devices(key).get(d["device_id"],{}).get("mac")!=mac:
                    raise DeliveryError("등록 기기가 일치하지 않습니다.")
                stage="playlist"
                retained=d.get("rotation_arming") or {}
                if retained.get("creating") and not retained.get("id"):
                    raise DeliveryError("이전 목록 생성 결과를 확인할 수 없습니다.")
                if retained.get("page")!=page:
                    retained={"page":page, **({"id":retained["id"]} if retained.get("id") else {})}
                    d["rotation_arming"]=retained
                    self.save()
                if not retained.get("id"):
                    retained["creating"]=True
                    self.save()
                    new=get_id(request(key,V2+"playlist",{"name":"PhotoFrame + "+secrets.token_hex(4),"mac_address":mac}),"playlist_id")
                    if new==previous:
                        raise DeliveryError("새 전용 목록의 ID가 기존 것과 같습니다.")
                    retained.update(id=new,creating=False)
                    self.save()
                target=retained["id"]
                stage="membership"
                if not retained.get("attached"):
                    request(key,V2+"playlist/upsert_pages",{"playlist_id":target,"pages":[{"id":page,"sort":0}]})
                    retained["attached"]=True
                    self.save()
                result["existing_e6_page_attached"]=True
                result["new_playlist_distinct"]=target!=previous
                stage="device"
                if retained.get("downlink_attempted"):
                    raise DeliveryError("이전 요청의 수신 여부가 불명확해 중복 요청하지 않습니다.")
                retained["downlink_attempted"]=True
                self.save()
                ack=request(key,V2+"device/down_link",{"mac_address":mac,"type":1,"playlist_id":target})
                shape="none" if ack is None else type(ack).__name__
                d.update(playlist_id=target,alternate_playlist_id=previous,rotation_arming=None,
                         downlink={"accepted":True,"result_type":shape},
                         rotation_confirmed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()))
                self.save()
                result.update(accepted=True,automatic_rotation=True)
            except DeliveryError as ex:
                result.update(accepted=False,stage=stage,code=ex.code)
            return result

    def resolve(self, key):
        with self.lock:
            key = key or self.data.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{8,256}", key.strip()):
            raise ValueError("SenseCraft HMI API 키를 확인하세요.")
        try:
            return key.strip(), devices(key.strip())
        except DeliveryError as exc:
            raise ValueError(str(exc)) from None

    def options(self, key):
        _, rows = self.resolve(key)
        return [{"id": i, "name": row["name"]} for i, row in rows.items()]

    def configure(self, payload):
        with self.lock:
            revision = self.generation
        if payload.get("enabled") is True:
            if payload.get("consent") is not True:
                raise ValueError("전체 PNG의 외부 전송 및 전용 재생목록 사용에 동의해야 합니다.")
            key, rows = self.resolve(payload.get("key"))
            row = rows.get(str(payload.get("device_id")))
            if not row:
                raise ValueError("기기 목록에서 전자액자를 선택하세요.")
        elif payload.get("enabled") is not False:
            raise ValueError("전송 설정을 확인하세요.")
        with self.lock:
            if revision != self.generation:
                raise ValueError("설정이 변경되었습니다. 새로고침 후 다시 시도하세요.")
            old = self.data
            if payload["enabled"]:
                same = (old.get("device_id"), old.get("mac")) == (row["id"], row["mac"])
                data = dict(old) if same else {}
                if data.get("creating") and not data.get("playlist_id"):
                    if payload.get("retry_create") is not True:
                        raise ValueError("이전 재생목록 생성 결과가 불명확합니다. SenseCraft 확인 후 재시도하세요.")
                    data.pop("creating")
                if not old.get("enabled"):
                    data.pop("sent_hash", None)
                data.update(enabled=True, key=key, device_id=row["id"], name=row["name"], mac=row["mac"])
            else:
                data = dict(old, enabled=False)
                if payload.get("forget") is True:
                    data.pop("key", None)
            self.data = data
            try:
                self.save()
            except Exception:
                self.data = old
                raise
            self.generation += 1
            self.retry = self.failures = 0
            self.error = ""

    def offer(self, png, mode, now):
        """Called after a completed render; retry even if the next tick skips render."""
        with self.lock:
            d = self.data
            if not png or self.busy or d.get("enabled") is not True or not d.get("key") or time.monotonic() < self.retry:
                return
            digest = hashlib.sha256(png).hexdigest()
            # A color-mode/profile change invalidates even an identical PNG.
            # Include the profile in identity to migrate previously B/W pages once.
            identity = PAGE_PROFILE + ":" + digest
            # A proved stable slot uses scoped refresh, never the legacy whole-list command.
            if not d.get("sole_photoframe_playlist_v1"):
                # One-time, explicitly approved migration away from prior test assignments.
                # Keep the old owner receipt on disk for recovery, but never deploy it.
                from seeed_owned_auto import settings_receipt
                try:
                    previous = settings_receipt(self)
                    if (not previous or str(previous["device"]) != str(d.get("device_id"))
                            or devices(d["key"]).get(str(d["device_id"]), {}).get("mac") != d.get("mac")):
                        return
                    backup = self.path.with_name("seeed.before-sole-photoframe.json")
                    if not backup.exists():
                        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(fd, "w") as fp:
                            json.dump(d, fp)
                            fp.flush()
                            os.fsync(fp.fileno())
                    for field in ("playlist_id","alternate_playlist_id","page_id","pending","sent_hash",
                                  "creating","delivery_watch","downlink","rotation_arming"):
                        d.pop(field, None)
                    d["sole_photoframe_playlist_v1"] = True
                    d["sole_approved_device"] = str(d["device_id"])
                    self.save()
                except Exception:
                    self.error = "전용 재생목록 전환 확인 필요"
                    self.retry = time.monotonic() + 90
                    return
            if d.get("sole_approved_device") != str(d.get("device_id")):
                return
            same = identity == d.get("sent_hash") and not d.get("pending") and d.get("sole_deploy_v2") is True
            if same:
                watch = d.get("delivery_watch") or {}
                if (not watch.get("next") or now.timestamp() < watch["next"]
                        or d.get("page_id") != watch.get("page") or d.get("playlist_id") != watch.get("slot")):
                    return
            self.busy = True
            rev = self.generation
            key, mac = d["key"], d["mac"]
        if same:
            try:
                self._check_receipt(now, rev, dict(d))
            finally:
                with self.lock:
                    self.busy = False
            return
        stage = "기기 확인"

        def active():
            with self.lock:
                return rev == self.generation and d.get("enabled") is True

        def checkpoint(**changes):
            with self.lock:
                if not active():
                    return False
                d.update(changes)
                self.save()
                return True

        try:
            if devices(key).get(d["device_id"], {}).get("mac") != mac:
                raise DeliveryError("등록한 기기와 일치하지 않습니다.")
            last_playlist = d.get("playlist_id")
            alternate = d.get("alternate_playlist_id")
            playlist = alternate or last_playlist
            if last_playlist and not alternate and d.get("sent_hash") and d.get("sole_deploy_v2") and not d.get("creating_alternate"):
                stage = "전용 보조 재생목록 생성"
                if not checkpoint(creating_alternate=True):
                    return
                alternate = get_id(request(key, V2+"playlist", {"name":"PhotoFrame " + secrets.token_hex(4), "mac_address":mac}), "playlist_id")
                if alternate == last_playlist or not checkpoint(alternate_playlist_id=alternate,creating_alternate=False):
                    raise DeliveryError("전용 재생목록 확인 필요")
                playlist = alternate
            if not playlist:
                stage = "재생목록 생성"
                if d.get("creating"):
                    raise DeliveryError("이전 생성 결과 불명확. 목록 확인 후 재시도하세요.")
                if not checkpoint(creating=True):
                    return
                playlist = get_id(request(key, V2+"playlist", {"name": "PhotoFrame " + secrets.token_hex(4), "mac_address": mac}), "playlist_id")
                if not checkpoint(playlist_id=playlist, creating=False):
                    return
            pending = d.get("pending") or {}
            if (not pending and not d.get("sole_deploy_v2") and d.get("sent_hash")==identity
                    and d.get("page_id") and d.get("playlist_id")):
                prior = self._inspect_playlist(d)
                old_watch = d.get("delivery_watch") or {}
                if (prior.get("own_count")==1 and prior.get("own_latest") is True
                        and prior.get("own_asset_matches") is True and prior.get("own_e6") is True
                        and prior.get("own_resolution_800x480") is True and old_watch.get("asset")):
                    pending={"digest":identity,"page_id":d["page_id"],"asset":old_watch["asset"]}
                    if not checkpoint(pending=pending):
                        return
            if pending.get("digest") != identity:
                if not active():
                    return
                stage = "PNG 업로드"
                url = upload(key, mac, digest, png)
                if not active():
                    return
                stage = "이미지 페이지 생성"
                page = {"type": "img", "name": "PhotoFrame " + digest[:12], "data": url, "thumbnail": url, "dither": E1002_DITHER, "resolution": E1002_RESOLUTION}
                pid = get_id(request(key, V2+"page", {"pages": [page], "mac_address": mac}), "page_id")
                pending = {"digest": identity, "page_id": pid, "asset": _asset_id(url)}
                if not checkpoint(pending=pending):
                    return
            if not active():
                return
            stage = "페이지 연결"
            request(key, V2+"playlist/upsert_pages", {"playlist_id": playlist, "pages": [{"id": pending["page_id"], "sort": 0}]})
            if not active():
                return
            stage = "전용 재생목록 검증"
            listed = request(key,V2+"playlist/pages?"+urlencode({"playlist_id":playlist}))
            pages = listed.get("pages") if isinstance(listed,dict) else listed
            if (not isinstance(pages,list) or len(pages)!=1 or
                    not any(_known_frame(row,{"page":pending["page_id"]}) for row in (pages[0],_page_meta(pages[0])))):
                raise DeliveryError("PhotoFrame 한 페이지만 확인되지 않아 배포하지 않았습니다.")
            stage = "기기 배포"
            result = request(key, V2+"device/deploy", {"mode":"replace","mac_addresses":[mac],"pages":[{"id":pending["page_id"],"sort":0}]})
            with self.lock:
                shape = "none" if result is None else type(result).__name__
                slots={"playlist_id":playlist,"alternate_playlist_id":last_playlist} if alternate else {}
                old = d.get("delivery_watch") or {}
                prior = []
                if d.get("page_id") and d.get("sent_hash"):
                    prior = [{"page": d["page_id"], "asset": old.get("asset"),
                              "tag": "PhotoFrame " + d["sent_hash"].split(":")[-1][:12]}]
                    prior.extend(old.get("prior", [])[:3])
                ts = int(now.timestamp())
                watch = {"accepted": ts, "next": ts + 90, "state": "waiting",
                         "page": pending["page_id"], "slot": playlist,
                         "tag": "PhotoFrame " + digest[:12], "asset": pending.get("asset"), "prior": prior}
                if checkpoint(**slots, sole_deploy_v2=True, delivery_watch=watch, downlink={"accepted": True, "result_type": shape}, pending=None, page_id=pending["page_id"], mode=mode, sent_hash=identity, last_sent=now.isoformat()):
                    self.retry = self.failures = 0
                    self.error = ""
        except Exception as exc:
            with self.lock:
                if active():
                    self.failures += 1
                    self.retry = time.monotonic() + min(1800, 60 * 2 ** min(5, self.failures-1))
                    self.error = stage + " · " + (str(exc) if isinstance(exc, DeliveryError) else "일시 오류")
        finally:
            with self.lock:
                self.busy = False

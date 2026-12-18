"""Recurring E1002 delivery using only the already-verified owner slot."""
from pathlib import Path
from urllib.parse import urlencode, urlsplit
import hashlib, json, re, time
from seeed import (DeliveryError, V2, E1002_DITHER, E1002_RESOLUTION, PAGE_PROFILE,
                   _asset_id, _page_meta, _epoch, rows_for, request, upload)
from seeed_art_canary import RECEIPT, as_list, normalized, write_receipt
from seeed_membership import _num
from seeed_workspace_scratch import _put

class Guard(Exception):
    pass

def require(v):
    if not v:
        raise Guard()

def settings_receipt(app):
    path=app.path.parent/RECEIPT
    if not path.exists():
        return None
    r=json.loads(path.read_text())
    require(isinstance(r,dict) and _num(r.get("source")) and _num(r.get("playlist"))
            and _num(r.get("position"),zero=True) is not None and _num(r.get("device"))
            and re.fullmatch(r"PhotoFrame [a-f0-9]{12}",str(r.get("source_tag")))
            and re.fullmatch(r"[a-f0-9]{64}",str(r.get("asset"))))
    return r

def pulse(app, r):
    d=app.data
    key, mac, device=d["key"], d["mac"], str(d["device_id"])
    info=[x for x in rows_for(key) if str(x.get("id"))==device]
    require(len(info)==1 and (info[0].get("mac_address") or info[0].get("macAddress"))==mac)
    link=request(key,V2+"page/deployed-devices?"+urlencode({"page_id":r["source"],"type":"img"}))
    rows=link.get("devices") if isinstance(link,dict) else None
    require(isinstance(rows,list) and len(rows)==1)
    m=rows[0]
    if isinstance(m,dict):
        m=m.get("mac_address") or m.get("macAddress")
    require(m==mac)
    endpoint=V2+"device/playlist?"+urlencode({"mac_address":mac,"type":"all"})
    p,rs=as_list(request(key,endpoint))
    require(_num(p.get("id") or p.get("playlist_id"))==r["playlist"] and len(rs)==2)
    sorts=[_num(row.get("sort"),zero=True) for row in rs]
    require(all(x is not None for x in sorts) and len(set(sorts))==len(rs) and sorts[0]==r["position"])
    a=_page_meta(rs[0])
    require(_num(a.get("source_page_id"))==r["source"] and _num(a.get("id")))
    def asset(id, snapshot):
        q={"page_id":id}
        if snapshot:q["kind"]="snapshot"
        readback=request(key,V2+"page/detail?"+urlencode(q))
        require(isinstance(readback,dict))
        out=_page_meta(readback)
        require(_num(out.get("id"))==_num(id) and out.get("type")=="img"
                and str(out.get("dither"))==str(E1002_DITHER)
                and out.get("resolution")==E1002_RESOLUTION
                and (_num(out.get("source_page_id"))==r["source"] if snapshot
                     else out.get("kind")!="snapshot" and not out.get("source_page_id")
                     and out.get("name")==r["source_tag"]))
        require(_asset_id(out.get("data")))
        return out
    source=asset(r["source"],False)
    snap=asset(a["id"],True)
    manual=hashlib.sha256(json.dumps(normalized(rs[1:]),ensure_ascii=False,
                   sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {"manual":manual,"workspace":_asset_id(source["data"]),"snapshot":_asset_id(snap["data"]),
            "pending_deploy":p.get("pending_deploy"),"source_url":source["data"],
            "last_seen":_epoch(info[0].get("last_seen"))}

def save(app,r):
    write_receipt(app.path.parent,r)

def finish(app,r,p,o,now):
    require(p["asset"]==o["workspace"]==o["snapshot"] and p["manual"]==o["manual"]
            and p["phase"]=="deploy_issued")
    r.update(asset=p["asset"],identity=p["identity"],mode=p["mode"],assigned_at=p["deploy_at"],
             confirmed_at=int(now.timestamp()), manual=p["manual"], last_automatic=True)
    r.pop("pending",None)
    save(app,r)
    app.data.update(sent_hash=p["identity"],last_sent=now.isoformat(),mode=p["mode"],
                    downlink={"accepted":True,"result_type":"scoped"})
    previous=app.data.get("delivery_watch") or {}
    previous.update(state="matched",next=0,accepted=r["assigned_at"],
                    post_contact=bool(o.get("last_seen",0)>r["assigned_at"]))
    app.data["delivery_watch"]=previous
    app.save()
    app.retry=app.failures=0
    app.error=""

def maybe_offer(app,png,mode,now,digest,identity):
    """Caller holds the existing Seeed lock. Return True to avoid legacy sends."""
    d=app.data
    try:
        r=settings_receipt(app)
        if r is None or str(r["device"])!=str(d.get("device_id")):
            return False
        stored=r.get("identity")
        p=r.get("pending")
        if not p and identity in (stored,d.get("sent_hash")):
            return True
        require(mode in ("info","art") and not d.get("pending") and bool(d.get("mac")))
        app.busy=True
        obs=pulse(app,r)
        if p:
            require(isinstance(p,dict) and p.get("phase") in ("prepared","put_issued","deploy_issued")
                    and p.get("manual")==obs["manual"] and _asset_id(p.get("url"))==p.get("asset"))
            if p["phase"]=="deploy_issued":
                finish(app,r,p,obs,now)
                return True
        else:
            require(obs["pending_deploy"] is False
                    and obs["snapshot"]==obs["workspace"]==r["asset"])
            url=upload(d["key"],d["mac"],digest,png)
            new=_asset_id(url)
            require(new and new!=r["asset"] and urlsplit(url).netloc==urlsplit(obs["source_url"]).netloc)
            p={"identity":identity,"mode":mode,"url":url,"asset":new,"manual":obs["manual"],"phase":"prepared"}
            r["pending"]=p
            save(app,r)
        if p["phase"]=="prepared":
            check=pulse(app,r)
            require(check["manual"]==p["manual"] and check["workspace"]==check["snapshot"]==r["asset"]
                    and check["pending_deploy"] is False)
            p["phase"]="put_issued"
            save(app,r)
            _put(d["key"],{"id":r["source"],"type":"img","data":p["url"],"thumbnail":p["url"],
                           "dither":E1002_DITHER,"resolution":E1002_RESOLUTION})
        check=pulse(app,r)
        require(check["manual"]==p["manual"] and check["workspace"]==p["asset"]
                and check["snapshot"] in (r["asset"],p["asset"]))
        p.update(phase="deploy_issued",deploy_at=int(time.time()))
        save(app,r)
        request(d["key"],V2+"device/deploy",{"mode":"refresh","page_ids":[r["source"]],"mac_addresses":[d["mac"]]})
        finish(app,r,p,pulse(app,r),now)
        return True
    except Exception:
        # An ambiguous PUT/POST is read back on the next tick, never blindly replayed.
        app.failures+=1
        app.retry=time.monotonic()+min(300,30*2**min(4,app.failures-1))
        app.error="자동 적용 확인 대기 · 기존 액자 목록 보존"
        return True
    finally:
        app.busy=False

def read_status(app):
    """Admin-only readback. No image, hash, device ID, URLs, or user data."""
    with app.lock:
        try:
            r=settings_receipt(app)
            if r is None or str(r["device"])!=str(app.data.get("device_id")):
                return {"state":"not_configured"}
            result={"state":"owned_slot_ready","pending":bool(r.get("pending")),
                    "last_automatic":r.get("last_automatic") is True,
                    "assigned_at":r.get("assigned_at"),"confirmed_at":r.get("confirmed_at"),
                    "mode":r.get("mode") if r.get("mode") in ("art","info") else None,
                    "device_render_verified":False}
            if app.data.get("enabled") is not True:
                return {**result,"state":"disabled"}
            obs=pulse(app,r)
            result.update(snapshot_matches=obs["snapshot"]==r["asset"],
                workspace_matches=obs["workspace"]==r["asset"],
                original_manual_unchanged=bool(r.get("manual") and obs["manual"]==r["manual"]),
                last_device_contact=obs["last_seen"],
                contact_after_assignment=bool(obs["last_seen"] and _num(r.get("assigned_at"))
                                              and obs["last_seen"]>r["assigned_at"]))
            return result
        except Exception:
            return {"state":"readback_inconclusive","device_render_verified":False}

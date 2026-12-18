"""Guarded replacement of exactly one already deployed app-owned photo.
No image upload, playlist replacement, manual item edit, or device settings.
"""
from urllib.parse import urlsplit, urlencode
from pathlib import Path
import copy, json, os, time
from seeed import V2, E1002_DITHER, E1002_RESOLUTION, DeliveryError, _page_meta, _asset_id, _epoch, devices, request
from seeed_membership import _inspect, _num, _records
from seeed_workspace_scratch import _put

CONFIRM={"confirm":"apply-current-open-art-to-one-existing-item"}
MARKER="seeed-directed-open-art-v1.attempt"
RECEIPT="seeed-owned-slot-v1.json"

class Unsafe(Exception):
    pass

def insist(ok, reason):
    if not ok:
        raise Unsafe(reason)

def as_list(r):
    p=r.get("playlist",r) if isinstance(r,dict) else None
    insist(isinstance(p,dict) and isinstance(p.get("pages"),list)
           and all(isinstance(x,dict) for x in p["pages"]),"invalid_device_list")
    rows=sorted(p["pages"],key=lambda x:_num(x.get("sort"),zero=True)
                if _num(x.get("sort"),zero=True) is not None else -1)
    return p, rows

def normalized(x):
    if isinstance(x,dict):
        return {k:normalized(v) for k,v in x.items()}
    if isinstance(x,list):
        return [normalized(v) for v in x]
    return _asset_id(x) or x if isinstance(x,str) and x.startswith("https://") else x

def write_receipt(directory, value):
    dst=directory/RECEIPT
    tmp=directory/(RECEIPT+".next")
    f=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    with os.fdopen(f,"w") as fp:
        json.dump(value,fp)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(tmp,dst)

def apply_open_art(app, payload):
    if payload != CONFIRM:
        raise ValueError("기존 PhotoFrame 항목 하나에만 현재 명화를 보냅니다.")
    step="validate_local"
    did_put=False
    did_send=False
    with app.lock:
        try:
            d=copy.deepcopy(app.data)
            insist(not app.busy and d.get("enabled") is True and d.get("mode")=="art" and not d.get("pending"),
                   "not_ready_open_art")
            age=time.time()-_epoch(d.get("last_sent"))
            insist(0<=age<=4500,"not_recent_open_art")
            key,mac,device=d["key"],d["mac"],str(d["device_id"])
            target_id=_num(d["page_id"])
            records=_records(d)
            insist(target_id in records and records[target_id][0]=="latest" and len(records)>1,
                   "not_enough_owned_history")
            step="validate_device_scope"
            insist(devices(key).get(device,{}).get("mac")==mac,"device_mismatch")
            endpoint=V2+"device/playlist?"+urlencode({"mac_address":mac,"type":"all"})
            p,rows=as_list(request(key,endpoint))
            report=_inspect(d,p)
            insist(report.get("state")=="snapshot_matches" and report.get("pending_deploy") is False
                   and report.get("order_unambiguous") is True and report.get("row_ids_unique") is True
                   and report.get("page_ids_unique") is True and report.get("known_sources")==1
                   and report.get("position")==1 and len(rows)==2,"device_guard_inconclusive")
            baseid=_num(p.get("id") or p.get("playlist_id"))
            old=_page_meta(rows[0])
            source=_num(old.get("source_page_id"))
            sort=_num(rows[0].get("sort"),zero=True)
            manual=normalized(rows[1:])
            insist(baseid and source in records and source!=target_id and sort is not None,
                   "source_identity_missing")
            def workspace(id):
                r=request(key,V2+"page/detail?"+urlencode({"page_id":id}))
                insist(isinstance(r,dict),"unknown_workspace_shape")
                m=_page_meta(r)
                insist(_num(m.get("id"))==id and m.get("kind")!="snapshot" and not m.get("source_page_id")
                       and m.get("type")=="img" and str(m.get("dither"))==str(E1002_DITHER)
                       and m.get("resolution")==E1002_RESOLUTION,"workspace_identity_mismatch")
                return m
            def link_scope():
                r=request(key,V2+"page/deployed-devices?"+urlencode({"page_id":source,"type":"img"}))
                linked=r.get("devices") if isinstance(r,dict) else None
                insist(isinstance(linked,list) and len(linked)==1,"linked_device_count_mismatch")
                m=linked[0]
                if isinstance(m,dict):
                    m=m.get("mac_address") or m.get("macAddress")
                insist(m==mac,"linked_device_mismatch")
            link_scope()
            step="validate_both_assets"
            a,b=workspace(source),workspace(target_id)
            orig_url,new_url=a.get("data"),b.get("data")
            insist(a.get("name")==records[source][1] and _asset_id(orig_url)==records[source][2]
                   and b.get("name")==records[target_id][1] and _asset_id(new_url)==records[target_id][2]
                   and _asset_id(orig_url)!=_asset_id(new_url)
                   and urlsplit(orig_url).netloc==urlsplit(new_url).netloc,
                   "workspace_asset_mismatch")
            same, ordered=as_list(request(key,endpoint))
            insist(_num(same.get("id") or same.get("playlist_id"))==baseid
                   and same.get("pending_deploy") is False and normalized(ordered)==normalized(rows)
                   and app.data==d,"concurrent_device_or_settings_change")
            directory=app.path.parent
            step="reserve_one_attempt"
            try:
                mark=os.open(directory/MARKER,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            except FileExistsError:
                return {"state":"already_attempted"}
            os.close(mark)
            step="replace_owned_workspace_photo"
            _put(key,{"id":source,"type":"img","data":new_url,"thumbnail":new_url,
                      "dither":E1002_DITHER,"resolution":E1002_RESOLUTION})
            did_put=True
            fresh=workspace(source)
            insist(fresh.get("name")==a.get("name") and _asset_id(fresh.get("data"))==records[target_id][2],
                   "source_replacement_not_verified")
            step="check_manual_item_before_deploy"
            same,ordered=as_list(request(key,endpoint))
            first=_page_meta(ordered[0]) if ordered else {}
            insist(_num(same.get("id") or same.get("playlist_id"))==baseid and len(ordered)==2
                   and _num(first.get("source_page_id"))==source
                   and _num(ordered[0].get("sort"),zero=True)==sort
                   and normalized(ordered[1:])==manual,"manual_item_check_failed")
            link_scope()
            step="deploy_only_owned_photo"
            request(key,V2+"device/deploy",{"mode":"refresh","page_ids":[source],"mac_addresses":[mac]})
            did_send=True
            step="verify_device_assignment"
            after,changed=as_list(request(key,endpoint))
            new=_page_meta(changed[0]) if changed else {}
            manual_ok=(len(changed)==2 and _num(after.get("id") or after.get("playlist_id"))==baseid
                       and _num(changed[0].get("sort"),zero=True)==sort and normalized(changed[1:])==manual)
            insist(manual_ok,"manual_item_postcheck_failed")
            new_asset=records[target_id][2]
            source_kept=_num(new.get("source_page_id"))==source
            new_asset_in_list=source_kept and any(_asset_id(new.get(f))==new_asset
                                      for f in ("data","image_url","url","thumbnail"))
            snapshot_ok=False
            if source_kept and _num(new.get("id")):
                snapshot=request(key,V2+"page/detail?"+urlencode({"page_id":new["id"],"kind":"snapshot"}))
                snap=_page_meta(snapshot) if isinstance(snapshot,dict) else {}
                snapshot_ok=(_num(snap.get("source_page_id"))==source
                     and any(_asset_id(snap.get(f))==new_asset for f in ("data","image_url","url"))
                     and str(snap.get("dither"))==str(E1002_DITHER)
                     and snap.get("resolution")==E1002_RESOLUTION)
            if snapshot_ok:
                write_receipt(directory,{"source":source,"playlist":baseid,"device":device,
                    "source_tag":a.get("name"),"asset":new_asset,
                    "position":sort,"assigned_at":int(time.time())})
            return {"state":"latest_assignment_verified" if snapshot_ok else "accepted_assignment_not_confirmed",
                    "manual_unchanged":manual_ok,"target_asset_in_list":new_asset_in_list,
                    "device_snapshot_verified":snapshot_ok,"device_render_verified":False}
        except Unsafe as ex:
            return {"state":"stopped_by_guard","stage":step,"reason":str(ex),
                    "workspace_put_accepted":did_put,"deploy_accepted":did_send}
        except Exception as ex:
            r={"state":"transport_or_format_inconclusive","stage":step,
               "workspace_put_accepted":did_put,"deploy_accepted":did_send}
            if type(getattr(ex,"code",None)) is int:
                r["status_code"]=ex.code
            return r

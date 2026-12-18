"""Opt-in Seeed workspace capability probe. NEVER deploys or deletes anything.

To run after separate approval from the owner, use the existing add-on's
approved shell, with this file on stdin:
    PYTHONPATH=/app python -B - --execute-owner-workspace-scratch

Creates exactly one neutral new workspace photo (and two synthetic uploaded
PNGs), then checks if the same API key can PUT the newly created owner photo.
It does not use a device MAC, a device or playlist API, browser credentials,
Kidsnote data, or an existing real photo. A successful probe does NOT prove
API-key support for page-scoped deployment.
"""
import binascii
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import struct
import sys
from urllib.parse import urlencode, urlsplit
import zlib

import seeed


FLAG = "--execute-owner-workspace-scratch"
PAGE = seeed.V2 + "page"
UPLOAD = "/api/v1/oss/file/upload"
DITHER = 3
RESOLUTION = "800x480"


class Blocked(Exception):
    def __init__(self, reason, code=None):
        super().__init__(reason)
        self.code = code


def neutral_png(second=False):
    """Draw a white frame with only simple primary-color geometry, no text."""
    def chunk(kind, data):
        field = kind + data
        return struct.pack(">I", len(data)) + field + struct.pack(">I", binascii.crc32(field))
    white, color = b"\xff\xff\xff", b"\xe5\x39\x35" if second else b"\x00\x4c\xff"
    output = []
    for y in range(480):
        row = b"\0" + white*800
        if 180 <= y < 300:
            row = b"\0" + white*340 + color*120 + white*340
        output.append(row)
    header = struct.pack(">2I5B", 800, 480, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"".join(output),9)) + chunk(b"IEND", b""))


def _put(key, payload):
    """Use the official Workspace image editor method, with API-key only.

    For a Workspace photo the UI omits kind. Snapshot mode is intentionally
    absent. This method is reachable only after fresh scratch ownership and
    lack of deployment were checked by GET.
    """
    conn = http.client.HTTPSConnection(seeed.HOST, timeout=12)
    try:
        conn.request("PUT", PAGE, json.dumps(payload).encode(),
                     {"api-key":key,"Accept":"application/json","Content-Type":"application/json"})
        r = conn.getresponse()
        if not 200 <= r.status < 300:
            raise Blocked("upstream_http_rejection",r.status)
        data = json.loads(r.read(1024*1024))
        if not isinstance(data, dict):
            raise Blocked("invalid_put_reply")
        code = str(data.get("code"))
        if code not in ("0","200") or data.get("result") is False:
            raise Blocked("upstream_put_rejection",int(code) if re.fullmatch(r"[0-9]{1,6}",code) else None)
        return data.get("result")
    except (OSError,ValueError,http.client.HTTPException):
        raise Blocked("put_delivery_unknown") from None
    finally:
        conn.close()


def _safe_asset(result):
    if isinstance(result,dict):
        for container in (result,result.get("data")):
            if not isinstance(container,dict):
                continue
            for field in ("file_url","image_url","url","object_url","path"):
                value=container.get(field)
                if isinstance(value,str) and len(value)<=8192 and "\\" not in value and not re.search(r"[\r\n]",value):
                    try:
                        parts=urlsplit(value)
                        if (parts.scheme=="https" and parts.hostname and parts.port in (None,443)
                                and parts.path not in ("", "/") and not parts.username and not parts.password and not parts.fragment):
                            return value
                    except ValueError:
                        pass
    raise Blocked("invalid_upload_reply")


def _assert_workspace_state(key, page_id, name, expected_url):
    id_str=str(page_id)
    if not re.fullmatch(r"[1-9][0-9]{0,18}",id_str):
        raise Blocked("invalid_created_id")
    detail=seeed.request(key,PAGE+"/detail?"+urlencode({"page_id":page_id}))
    obj=seeed._page_meta(detail) if isinstance(detail,dict) else {}
    expected_asset=seeed._asset_id(expected_url)
    if (str(obj.get("id")) != id_str or obj.get("name")!=name
            or obj.get("kind")=="snapshot" or obj.get("source_page_id") not in (0,"0",None)
            or obj.get("type")!="img" or str(obj.get("dither"))!=str(DITHER)
            or obj.get("resolution")!=RESOLUTION
            or not expected_asset or seeed._asset_id(obj.get("data"))!=expected_asset):
        raise Blocked("scratch_workspace_readback_mismatch")
    deployments=seeed.request(key,PAGE+"/deployed-devices?"+urlencode({"page_id":page_id,"type":"img"}))
    # An unexpected response or omitted devices field is NOT evidence of zero.
    if not isinstance(deployments,dict) or deployments.get("devices")!=[]:
        raise Blocked("scratch_not_proven_undeployed")


def run(key, tag=None):
    if not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,256}",key):
        return {"state":"no_local_key"}
    tag=secrets.token_hex(12) if tag is None else tag
    if not re.fullmatch(r"[a-f0-9]{24}",str(tag)):
        return {"state":"invalid_tag"}
    name=f"PhotoFrame scratch {tag}"
    out={"scratch_tag":name,"physical_display_verified":False,
         "scoped_deploy_tested":False,"created_workspace_page":False}
    stage="first_synthetic_upload"
    try:
        def upload(index):
            return _safe_asset(seeed.request(key,UPLOAD,{"filename":f"photo-scratch-{tag}-{index}.png",
                                                        "type":"image"},neutral_png(index==2)))
        first=upload(1)
        stage="create_undeployed_workspace_photo"
        out["created_workspace_page"]=None  # An interrupted create can be ambiguous; never retry.
        new=seeed.request(key,PAGE,{"pages":[{"type":"img","name":name,"data":first,
                                            "thumbnail":first,"dither":DITHER,"resolution":RESOLUTION}]})
        # A singleton result with a conventional server-generated exact id only.
        ids=new.get("ids") if isinstance(new,dict) else None
        if ids is not None and (not isinstance(ids,list) or len(ids)!=1):
            raise Blocked("ambiguous_created_id")
        page_id=seeed.get_id(new,"page_id")
        out["created_workspace_page"]=True
        stage="verify_exact_scratch_undeployed"
        _assert_workspace_state(key,page_id,name,first)
        stage="second_synthetic_upload"
        second=upload(2)
        old_asset,new_asset=seeed._asset_id(first),seeed._asset_id(second)
        if (not old_asset or not new_asset or old_asset==new_asset or urlsplit(first).hostname!=urlsplit(second).hostname):
            raise Blocked("expected_two_distinct_same_origin_assets")
        stage="guard_recheck_before_workspace_put"
        _assert_workspace_state(key,page_id,name,first)
        stage="workspace_put"
        changed=_put(key,{"id":page_id,"type":"img","data":second,
                          "thumbnail":second,"dither":DITHER,"resolution":RESOLUTION})
        if isinstance(changed,dict) and "id" in changed and str(changed["id"])!=str(page_id):
            raise Blocked("workspace_put_id_changed")
        stage="verify_updated_scratch_undeployed"
        _assert_workspace_state(key,page_id,name,second)
        return {**out,"state":"workspace_put_verified"}
    except (Blocked,seeed.DeliveryError) as exc:
        known=("upstream_http_rejection","invalid_put_reply","upstream_put_rejection",
               "put_delivery_unknown","invalid_upload_reply","invalid_created_id",
               "scratch_workspace_readback_mismatch","scratch_not_proven_undeployed",
               "ambiguous_created_id","expected_two_distinct_same_origin_assets","workspace_put_id_changed")
        report={**out,"state":"not_verified","stage":stage,
                "reason":str(exc) if isinstance(exc,Blocked) and str(exc) in known else "seeed_api_rejected"}
        if type(exc.code) is int and 0<exc.code<=999999:
            report["code"]=exc.code
        return report


CONFIRM = "create-one-undeployed-neutral-photo"
MARKER = "seeed-workspace-scratch-v1.attempt"
ADMIN_STATES = {"no_local_key","not_verified","workspace_put_verified"}
ADMIN_STAGES = {"first_synthetic_upload","create_undeployed_workspace_photo","verify_exact_scratch_undeployed",
                "second_synthetic_upload","guard_recheck_before_workspace_put","workspace_put",
                "verify_updated_scratch_undeployed"}


def admin_once(directory, supplied):
    """One guarded request per persistent add-on directory, even after restart.

    Caller must already have passed Supervisor admin ingress + CSRF checks.
    Marker is claimed atomically *before* requests. Do not reset after timeouts.
    No self-call, worker, external input URLs, page ids, token, or logs.
    """
    if supplied != {"confirm":CONFIRM}:
        raise ValueError("Seeed 테스트 사진 1장 생성을 명시적으로 확인해 주세요.")
    key=seeed.Seeed(directory).data.get("key")
    if not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,256}",key):
        return {"state":"no_local_key"}
    # The persisted transport tag identifies only the scratch item, and never
    # appears in this endpoint's response. No ID of a page or device is stored.
    tag=secrets.token_hex(12)
    marker=directory/MARKER
    try:
        fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    except FileExistsError:
        return {"state":"already_attempted"}
    try:
        with os.fdopen(fd,"w") as f:
            f.write(tag+"\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            result=run(key,tag)
        except Exception:
            return {"state":"not_verified"}
        created=result.get("created_workspace_page")
        out={"state":result.get("state") if result.get("state") in ADMIN_STATES else "not_verified",
             "created_workspace_page":created if type(created) is bool else None,
             "scoped_deploy_tested":False}
        if result.get("stage") in ADMIN_STAGES:
            out["stage"]=result["stage"]
        if type(result.get("code")) is int and 0<result["code"]<=999999:
            out["code"]=result["code"]
        return out
    except OSError:
        return {"state":"not_verified"}


def main(argv):
    # No writes even if this standalone diagnostic is invoked accidentally.
    if argv != [FLAG]:
        print('{"state":"not_executed","reason":"explicit_workspace_scratch_flag_required"}')
        return
    try:
        directory=Path(os.getenv("PHOTOFRAME_DATA_DIR","/data"))
        key=seeed.Seeed(directory).data.get("key")
        print(json.dumps(run(key),ensure_ascii=False))
    except Exception:
        print('{"state":"not_verified","reason":"local_exception_redacted"}')


if __name__=="__main__":
    main(sys.argv[1:])

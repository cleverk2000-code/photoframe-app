"""HA ingress administration, scheduled frame generation, and token-scoped read-only panel."""
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo
import copy,hmac,json,logging,os,re,secrets,threading,time
from urllib.parse import urlsplit,parse_qs

from PIL import Image

from control import DEFAULT,DEFAULT_TIMES,to_time,at,daily,programmed,next_transition,slot_index,slots_today,schedule_rows,parse_ts,sync_plan,validate_schedule,weather_display,DAILY_WORD_COUNT
from render import render_art,render_info,native_art_png
from sources import Sources,merge_weather,weather_for_day
from seeed import Seeed
from seeed_membership import direct_scope
from seeed_art_canary import apply_open_art
from seeed_owned_auto import read_status
from chicago import CATALOG
from commons_art import CommonsArt, media_url
from aic_probe import probe as probe_aic
from curation import import_bundle
from kids_crypto import make_private, open_sealed, public_key, public_pem, seal
from kids_review import checked_summaries, local_label, review
from dot_queue import DotQueue
from dot_relay import ensure_deploy_key, push_signal

LOG=logging.getLogger("photoframe")
HERE=Path(__file__).parent
DATA=Path(os.environ.get("PHOTOFRAME_DATA_DIR","/data"))
ADMINTOKEN=secrets.token_urlsafe(24)
NO_BODY_LIMIT=32768
INFO_COLOR_PROFILE=3
KR_HOLIDAY_ENTITY='calendar.daehanmingug'
KST=ZoneInfo('Asia/Seoul')
WEATHER_METRICS_PROFILE=1
ENTITY=r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$"

def load(path,default):
    try:return json.loads(path.read_text())
    except (OSError,ValueError):return copy.deepcopy(default)

def persist(p,value):
    fd=os.open(str(p)+".tmp",os.O_CREAT|os.O_WRONLY|os.O_TRUNC,0o600)
    with os.fdopen(fd,"w") as out:json.dump(value,out,ensure_ascii=False)
    os.replace(str(p)+".tmp",p)

def safe_error(ex):
    return type(ex).__name__

class App:
    def __init__(self,path=DATA,source=None):
        self.path=Path(path);self.path.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self.condition=threading.Event()
        self.source=source or Sources(self.path)
        self.commons=CommonsArt(self.path)
        self.commons_thread=None
        self.commons_attempt={}

        self.seeed=Seeed(self.path)
        self.cfg=copy.deepcopy(DEFAULT);self.cfg.update(load(self.path/"settings.json",{}))
        self.cloud=dict(account_id=self.cfg.pop("cloud_account",""),token=self.cfg.pop("cloud_token",""),model=self.cfg.pop("cloud_model",DEFAULT["cloud_model"]))
        self.cloud.update(load(self.path/"cloud.json",{}))
        self.state=load(self.path/"state.json",{})
        self.panel_key=load(self.path/"panel-key.json",None) or secrets.token_urlsafe(32)
        persist(self.path/"panel-key.json",self.panel_key)
        self._digest_secret=hmac.digest(self.panel_key.encode("ascii"),b"PhotoFrame private digest version 1","sha256")
        self._kids_submit_key=None
        self.digest_lock=threading.Lock()
        self.dot_queue=DotQueue(self.path)
        self.dot_relay=load(self.path/"dot-relay.json",{})
        self.dot_worker=threading.Lock()
        self.digest_since=parse_ts(self.state.get("digest_since")) or self.local_now()
        self.state["digest_since"]=self.digest_since.isoformat()
        self.kids_approved=load(self.path/"kids-approved.json",{})
        self.cache=load(self.path/"content.json",{})
        self.curation=load(self.path/"curation.json",{})
        if self.cache.get("kids_privacy_profile")!=1:
            self.cache.pop("children",None)
            self.cache.pop("kid_check",None)
            self.cache["kids_privacy_profile"]=1
        if self.cache.get("weather_metrics_profile")!=WEATHER_METRICS_PROFILE:
            self.cache.pop("weather_check",None)
            self.cache.pop("weather_fetched_day",None)
            self.cache["weather_metrics_profile"]=WEATHER_METRICS_PROFILE
        stored_words=self.cache.get("words") or []
        if 0<len(stored_words)!=DAILY_WORD_COUNT:
            self.cache.pop("word_attempt",None)
        self.pending=set();self.frames={};self.frame_errors={};self.work_running=False

    def local_now(self):
        return datetime.now(ZoneInfo(self.cfg["timezone"]))

    def desired(self,n=None):
        now=n or self.local_now()
        mode,quiet=programmed(now,self.cfg["schedule"])
        ov=self.state.get("override",{})
        expiry=parse_ts(ov.get("until"))
        if expiry and expiry>now and ov.get("mode") in ("art","info"):return ov["mode"]
        # Preserve the weekend art program across the overnight hold instead of
        # inheriting an old information mode when the next daily list is prepared.
        if quiet:return mode if mode=="art" else (self.state.get("published_mode") or mode)
        return mode

    def mode_change(self,mode):
        with self.lock:
            n=self.local_now()
            if mode=="auto":self.state.pop("override",None)
            elif mode in ("art","info"):self.state["override"]={"mode":mode,"until":next_transition(n,self.cfg["schedule"]).isoformat()}
            else:raise ValueError("모드가 올바르지 않습니다.")
            persist(self.path/"state.json",self.state);self.condition.set()

    def config_save(self,payload):
        with self.lock:
            c=copy.deepcopy(self.cfg); cloud=dict(self.cloud)
            bools=("dot_art_enabled","digest_enabled","dither","ai_crop","gpt_text_position","sync_enabled","cloud_art","cloud_words","cloud_kids","weather_public_seoul")
            for k in bools:
                if k in payload:
                    if not isinstance(payload[k],bool):raise ValueError("켜기/끄기 값이 잘못되었습니다.")
                    c[k]=payload[k]
            for k in ("words_provider","art_provider"):
                if k in payload:
                    if payload[k] not in ("gpt","cloudflare"):raise ValueError("추천 모델을 확인하세요.")
                    c[k]=payload[k]
            if "kids_summary_provider" in payload:
                if payload["kids_summary_provider"] not in ("gpt","local"):raise ValueError("키즈노트 요약 방식을 확인하세요.")
                c["kids_summary_provider"]=payload["kids_summary_provider"]
            if "schedule" in payload:
                c["schedule"]={k:str(payload["schedule"].get(k,c["schedule"][k])) for k in DEFAULT_TIMES}
                validate_schedule(c["schedule"])
            for k,lo,hi in (("age",3,18),("title_size",14,34),("description_size",10,19),("sync_window",1,60)):
                if k in payload:
                    v=int(payload[k])
                    if v<lo or v>hi:raise ValueError("숫자가 설정 가능한 범위를 벗어났습니다.")
                    c[k]=v
            if "sr" in payload:
                v=float(payload["sr"])
                if not 0<=v<=15:raise ValueError("SR 점수를 확인하세요.")
                c["sr"]=round(v,1)
            if "art_style" in payload:
                c["art_style"]=payload["art_style"]
                if c["art_style"] not in ("white_outline","black_on_white"):raise ValueError("해설 스타일을 확인하세요.")
            for k in ("digest_time","dot_art_time"):
                if k in payload:
                    to_time(payload[k])
                    c[k]=payload[k]
            if "sync_time" in payload:
                to_time(payload["sync_time"]);c["sync_time"]=payload["sync_time"]
            for k,prefix in (("sync_button","button."),("sync_sensor","sensor."),("weather_entity","weather.")):
                if k in payload:
                    v=str(payload[k]).strip()
                    if v and (not re.fullmatch(ENTITY,v) or not v.startswith(prefix)):raise ValueError("HA 엔티티 ID를 확인하세요.")
                    c[k]=v
            if c["sync_enabled"] and not(c["sync_button"] and c["sync_sensor"]):raise ValueError("동기화 버튼 및 백업 상태 센서를 모두 입력하세요.")
            if "archive" in payload:
                arch=Path(str(payload["archive"])).resolve()
                if not arch.is_relative_to(Path("/media")) and not arch.is_relative_to(Path("/share")):raise ValueError("보관함은 /media 또는 /share 아래에서 선택하세요.")
                c["archive"]=str(arch)
            if "child_map" in payload:
                v=payload["child_map"]
                if not isinstance(v,dict) or len(v)>8 or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}",i) and isinstance(n,str) and 1<=len(n.strip())<=24 for i,n in v.items()):
                    raise ValueError("아이 ID와 표시 이름을 확인하세요.")
                c["child_map"]={i:n.strip() for i,n in v.items()}
            if "cloud_account" in payload:
                aid=str(payload["cloud_account"]).strip()
                if aid and not re.fullmatch(r"[a-fA-F0-9]{32}",aid):raise ValueError("Cloudflare Account ID는 32자리입니다.")
                cloud["account_id"]=aid
            if "cloud_token" in payload:
                token=str(payload["cloud_token"]).strip()
                if token and not re.fullmatch("[A-Za-z0-9_.-]{10,200}",token):raise ValueError("API Token 형식을 확인하세요.")
                if token:cloud["token"]=token
            if payload.get("forget_token") is True:cloud["token"]=""
            if c["cloud_kids"] and not payload.get("cloud_kids_consent") and not self.cfg["cloud_kids"]:
                raise ValueError("일반 알림장 내용의 외부 전송 설정을 확인하세요.")
            if (c["age"],c["sr"])!=(self.cfg["age"],self.cfg["sr"]):
                self.cache.pop("word_day",None)
            if (c["archive"],c["child_map"],c["kids_summary_provider"])!=(self.cfg["archive"],self.cfg["child_map"],self.cfg["kids_summary_provider"]):
                self.cache.pop("kid_check",None)
            if (c["weather_entity"],c["weather_public_seoul"])!=(self.cfg["weather_entity"],self.cfg["weather_public_seoul"]):
                for key in ("weather_check","weather_forecast","weather"):self.cache.pop(key,None)
            if any(self.cfg[k]!=c[k] for k in ("digest_enabled","digest_time","kids_summary_provider")):
                self.digest_since=self.local_now()
                self.state["digest_since"]=self.digest_since.isoformat()
                self.state.pop("digest_retry",None)
            self.cfg=c;self.cloud=cloud
            persist(self.path/"settings.json",c);persist(self.path/"cloud.json",cloud)
            self.condition.set()

    def snapshot(self):
        with self.lock:
            now=self.local_now(); programmed_mode,quiet=programmed(now,self.cfg["schedule"]);desired=self.desired(now)
            _,a,b,_=daily(now,self.cfg["schedule"]);ov=self.state.get("override",{})
            expiry=parse_ts(ov.get("until"))
            safe=copy.deepcopy(self.cfg)
            safe.update(cloud_account=self.cloud["account_id"],token_set=bool(self.cloud["token"]))
            payload={"settings":safe,"session":ADMINTOKEN,"mode":desired,
                "scheduled_mode":programmed_mode,"quiet":quiet,"manual":bool(expiry and expiry>now),
                "published_mode":self.state.get("published_mode"),"published_at":self.state.get("published_at"),
                "published_art_id":self.state.get("published_art_id"),
                "next_transition":next_transition(now,self.cfg["schedule"]).isoformat(),"now":now.isoformat(),
                "art_start":a.strftime("%H:%M"),"art_end":b.strftime("%H:%M"),"slot_times":[s.isoformat() for s in slots_today(now,self.cfg["schedule"])],
                "schedule_rows":schedule_rows(now,self.cfg["schedule"]),
                "artwork":self.cache.get("artworks",[]),"candidates":self.cache.get("candidates",[]),
                "words":self.cache.get("words",[])[:DAILY_WORD_COUNT],"working":self.work_running,
                "sync":self.state.get("sync",{}),"status_errors":dict(self.frame_errors),
                "seeed":self.seeed.status(),"panel_path":f"/panel/{self.panel_key}"}
            # Report source availability without exporting the underlying note text.
            children = self.cache.get("children") or []
            payload["frame_counts"] = {k:sum(bool(row.get(k)) for row in children[:2]) for k in ("report","notice","supply")}
            payload["frame_counts"].update(children=len(children[:2]),weather=bool(self.cache.get("weather")))
            payload["weather_screen"]={**self.state.get("weather_screen",{})}
            result=self.state.get("cloud_test")
            payload["cloud_test"]=result if result in ("success","failed") else "not_run"
            payload["cloud_test_at"]=self.state.get("cloud_test_at")
            payload["cloud_test_details"]={**self.state.get("cloud_test_details",{})}
            payload["art_day"]=self.cache.get("art_day")
            policy=self.curation_policy(now)
            payload.update(curation=policy["stage"],curated_once=policy["once"],
                           holidays=policy["holidays"])
            payload["info_profile"]=self.state.get("info_color_profile")
            payload["dot_jobs"]=self.dot_jobs_status()
            payload["kids_digest_status"]={**self.cache.get("kids_digest_status",{})}
            payload["art_status"]={**getattr(self.source,"art_status",{})}
            payload["art_busy"]=self.work_running or "art" in self.pending
            if self.cache.get("art_day") and self.cache["art_day"]!=now.date().isoformat():
                payload["artwork"],payload["candidates"]=[],[]
            if self.cache.get("art_attempt") and not self.cache.get("artworks"):
                if not payload["candidates"]:
                    payload["status_errors"]["art_candidates"]="catalog_empty"
                else:
                    payload["status_errors"]["art_select"]="selection_empty"
            for key in ("artwork","candidates"):
                source_rows=payload[key]
                payload[key]=[{k:i.get(k) for k in ("id","title","artist","year","description_ko","description_en","reason","source_url","subject_box","title_side","caption_side","protected_boxes") if k in i} for i in payload[key]]
                for row,item in zip(payload[key],source_rows):
                    image_url=item.get("image_url")
                    if isinstance(image_url,str) and (media_url(image_url) or re.fullmatch(r"https://www\.artic\.edu/iiif/2/[0-9a-f-]{32,36}/full/843,/0/default\.jpg",image_url)):
                        row["image_url"]=image_url
            return payload

    def queue(self,job):
        with self.lock:
            self.pending.add(job);self.condition.set()

    def providers(self):
        return {"words":self.cfg["words_provider"],"art":self.cfg["art_provider"]}

    def request_commons(self,target):
        key=target.date().isoformat()
        with self.lock:
            if self.commons_thread and self.commons_thread.is_alive():
                return False
            if time.monotonic()-self.commons_attempt.get(key,-1e9)<900:
                return False
            self.commons_attempt.update({key:time.monotonic()})
            self.commons_attempt={k:v for k,v in self.commons_attempt.items() if time.monotonic()-v<86400*2}
            def refresh():
                try:
                    self.commons.prepare(key,self.source._get)
                except Exception as exc:
                    LOG.warning("commons artwork intake failed: %s",safe_error(exc))
            self.commons_thread=threading.Thread(target=refresh,name="commons-art",daemon=True)
            self.commons_thread.start()
            return True

    def candidate_rows(self,target):
        return self.commons.cached(target.date()).get("rows",[])

    def curation_policy(self,n=None):
        now=(n or self.local_now()).astimezone(KST)
        today=now.date().isoformat()
        tomorrow=now+timedelta(days=1)
        c=self.cfg
        configured=bool(c["sync_enabled"] and c["sync_button"] and c["sync_sensor"])
        def status(key):
            value=self.curation.get(key,{})
            fp=value.get("fingerprint")
            result="empty"
            if fp:
                if fp==self.cache.get("curation_applied_"+key):result="applied"
                elif value.get("date")!=today:result="expired"
                elif key=="stage":result="waiting_sync" if configured else "sync_not_configured"
                else:result="queued"
            return {"status":result,"date":value.get("date"),"art_date":value.get("art_date"),
                    "words":len(value.get("words",[])),"artworks":len(value.get("artworks",[])),
                    "slots":value.get("slots",0),"activated_at":self.cache.get("curation_at_"+key) if result=="applied" else None}
        stage=self.curation.get("stage",{})
        prepared={k for k in ("words","artworks") if stage.get("date")==today and stage.get(k)}
        providers=self.providers()
        needed=[k for k in ("words","artworks") if providers["art" if k=="artworks" else k]=="gpt" and k not in prepared]
        holidays=self.cache.get("holiday_dates",[])
        month=today[:7]
        slots=len(slots_today(tomorrow,c["schedule"]))
        pack=self.commons.cached(tomorrow.date())
        rows=pack.get("rows",[])
        ready=bool(rows and len(rows)>=slots)
        return {"session":ADMINTOKEN,"date":today,"art_date":tomorrow.date().isoformat(),
                "age":c["age"],"sr":c["sr"],"providers":providers,
                "request":{"due":now.hour>=17 and bool(needed),
                           "needed":needed,"prepared":sorted(prepared)},
                "slots":slots,"candidate_ids":[r["id"] for r in rows] if ready else sorted(CATALOG),
                "candidate_source":"wikimedia_commons" if ready else "embedded",
                "candidate_pool":pack.get("pool",0),"candidates_verified":len(rows),
                "candidate_artworks":[{k:r[k] for k in ("id","title","artist","year","image_url","source_url","commons_page","license")} for r in rows] if ready else [],
                "sync":{"configured":configured,"status":self.state.get("sync",{}).get("status")},
                "stage":status("stage"),"once":status("once"),
                "holidays":{"source":KR_HOLIDAY_ENTITY,
                            "month":month,"ready":self.cache.get("holiday_month")==month,
                            "count":len(holidays) if self.cache.get("holiday_month")==month else 0,
                            "christmas":month+"-25" in holidays if month.endswith("-12") else False}}

    def save_curation(self,payload,stage):
        with self.lock:
            n=self.local_now().astimezone(KST)
            target=n+timedelta(days=1) if stage else n
            key="stage" if stage else "once"
            public_rows=self.candidate_rows(target)
            row=import_bundle(payload,n,target,self.cfg["schedule"],stage=stage,providers=self.providers(),public_rows=public_rows)
            existing=self.curation.get(key,{})
            if existing.get("fingerprint")!=row["fingerprint"]:
                if existing.get("date")==row["date"]:
                    raise ValueError("오늘 준비한 추천이 이미 있습니다.")
                row["received_at"]=n.isoformat()
                self.curation[key]=row
                persist(self.path/"curation.json",self.curation)
                self.pending.add("curation");self.condition.set()
            return self.curation_policy(n)[key]

    def release_curation(self,n,c,*,stage=False):
        key="stage" if stage else "once"
        row=self.curation.get(key,{})
        n=n.astimezone(KST)
        today=n.date().isoformat()
        if row.get("date")!=today or row.get("fingerprint")==self.cache.get("curation_applied_"+key):
            return False
        if stage:
            if not(c["sync_enabled"] and c["sync_button"] and c["sync_sensor"]):return False
            state=self.state.get("sync",{})
            sync=parse_ts(state.get("last_success_at"))
            received=parse_ts(row.get("received_at"))
            planned=at(n.date(),c["sync_time"],n.tzinfo)
            span=timedelta(minutes=c["sync_window"])
            # Require a fresh timestamp observed after staging. Finishings may
            # arrive after the button window, but never hours/days later.
            if (state.get("date")!=today or not sync or not received or
                not max(planned-span,received)<=sync<=min(n,planned+span+timedelta(hours=1))):
                return False
        if row.get("words") and (not stage or c["words_provider"]=="gpt"):
            words=row["words"]
            self.cache.update(words=words,word_day=today,word_attempt=n.timestamp(),
                curated_words_until=(n+timedelta(days=int(stage))).date().isoformat(),
                word_history=(self.cache.get("word_history",[])+words)[-90:])
        if row.get("artworks") and (not stage or c["art_provider"]=="gpt"):
            if stage:
                self.cache["curated_art_pending"]={"date":row["art_date"],"artworks":row["artworks"]}
            else:self.publish_curated_art(row["artworks"],n,c)
        self.cache["curation_applied_"+key]=row["fingerprint"]
        self.cache["curation_at_"+key]=n.isoformat()
        return True

    def publish_curated_art(self,works,n,c):
        count=len(slots_today(n,c["schedule"]))
        picked=works[:count]
        if len(picked)<count:
            other={item['id']:item for item in self.cache.get("artworks",[]) if item.get("id") not in {x['id'] for x in picked}}
            picked+=list(other.values())[:count-len(picked)]
        if len(picked)<count:return False
        day=n.date().isoformat()
        self.cache.update(artworks=picked,candidates=works,art_day=day,art_slots=count,curated_art_day=day,
                          art_attempt=n.timestamp(),art_catalog_version=1,
                          art_history=(self.cache.get("art_history",[])+[x['id'] for x in picked])[-75:])
        return True

    def refresh_holidays(self,n):
        month=n.strftime("%Y-%m")
        attempts=self.cache.get("holiday_attempt",{})
        if (attempts.get("month")==month and
            n.timestamp()-attempts.get("at",0)<(21600 if self.cache.get("holiday_month")==month else 900)):return
        start=n.replace(day=1,hour=0,minute=0,second=0,microsecond=0)
        end=(start+timedelta(days=32)).replace(day=1)
        self.cache["holiday_attempt"]={"month":month,"at":n.timestamp()}
        ok,rows=self.guarded("holiday",lambda:self.source.holiday_dates(KR_HOLIDAY_ENTITY,start,end))
        if ok and isinstance(rows,list):
            self.cache.update(holiday_month=month,holiday_dates=rows[:31])

    def current_kids_review(self,c,*,with_text=False):
        if c["kids_summary_provider"]!="gpt" and not with_text:
            return {"status":"local_only","revision":"","entries":[]}
        status,rows=self.source.kids_latest_review(c["archive"],c["child_map"])
        return review(self._digest_secret,status,rows,c["child_map"].values(),with_text=with_text)

    def kids_status(self,r):
        entries=r["entries"]
        pending=sum(self.kids_approved.get(x["key"],{}).get("digest")!=x["digest"] for x in entries)
        return {"status":r["status"],"ready":r["status"]=="ready","has_updates":bool(pending),
                "pending_count":pending,"entry_count":len(entries),
                "last_sync_at":self.state.get("sync",{}).get("last_success_at"),
                "last_summary_at":self.cache.get("kids_summary_at"),
                "panel_revision":self.cache.get("kids_panel_revision")}

    def kids_submit_key(self):
        with self.lock:
            if self._kids_submit_key is None:self._kids_submit_key=make_private()
            return self._kids_submit_key

    def kids_metadata(self):
        with self.lock:
            inspected=self.current_kids_review(self.cfg)
            return {**inspected,**self.kids_status(inspected),"session":ADMINTOKEN,
                    "submit_key_pem":public_pem(self.kids_submit_key()),"key_scope":"process"}

    def kids_export(self,data):
        if set(data)!={"public_key_pem","challenge"}:raise ValueError("보안 요청 형식을 확인하세요.")
        key=public_key(data["public_key_pem"])
        with self.lock:
            if self.cfg["kids_summary_provider"]!="gpt":raise ValueError("GPT 요약이 꺼져 있습니다.")
            checked=self.current_kids_review(self.cfg,with_text=True)
            status=self.kids_status(checked)
            checked["entries"]=[row for row in checked["entries"] if self.kids_approved.get(row["key"],{}).get("digest")!=row["digest"]]
            return seal(key,{**checked,**status},"export",data["challenge"])

    def save_kids(self,data):
        if set(data)!={"envelope"}:raise ValueError("요약은 암호화된 요청으로만 받을 수 있습니다.")
        decoded=open_sealed(self.kids_submit_key(),data["envelope"],"submit")
        with self.lock:
            if self.cfg["kids_summary_provider"]!="gpt":raise ValueError("GPT 요약이 꺼져 있습니다.")
            return self.apply_summaries(decoded)

    def apply_summaries(self,decoded,origin="gpt"):
        with self.lock:
            latest=self.current_kids_review(self.cfg)
            accept=checked_summaries(decoded,latest)
            if accept is None:return {"status":"stale","accepted":0}
            current={row["key"]:row["digest"] for row in latest["entries"]}
            keep={key:row for key,row in self.kids_approved.items() if isinstance(row,dict) and current.get(key)==row.get("digest")}
            if origin=="device":
                accept={k:dict(row,origin="device") for k,row in accept.items() if k not in keep}
            merged={**keep,**accept}
            changed=merged!=self.kids_approved
            if changed:
                persist(self.path/"kids-approved.json",merged)
                self.kids_approved=merged
                self.cache["kids_summary_at"]=self.local_now().isoformat()
                self.pending.add("kids-summary");self.condition.set()
            return {"status":"accepted" if changed else "unchanged","accepted":len(accept),
                    "revision":latest["revision"],"pending_count":len(current)-len(merged)}

    def dot_jobs_status(self):
        with self.lock:
            return {"linked":self.dot_relay.get("active") is True,
                    "jobs":self.dot_queue.public_state(self.local_now().astimezone(KST))}

    def dot_admin(self,data):
        action=data.get("action")
        if action=="public_key" and set(data)=={"action"}:
            return {"public_key":ensure_deploy_key(self.path)}
        if action=="configure" and set(data)=={"action","repository","branch"}:
            repository,branch=data["repository"],data["branch"]
            if (not isinstance(repository,str) or not re.fullmatch(r"[A-Za-z0-9-]+/photoframe-dot-signal",repository)
                or branch!="photoframe-dot-wake"):
                raise ValueError("전용 비공개 신호 저장소와 브랜치를 확인하세요.")
            with self.lock:
                if self.dot_relay and (self.dot_relay.get("repository"), self.dot_relay.get("branch"))!=(repository,branch):
                    raise ValueError("이미 설정된 신호 저장소를 먼저 정리하세요.")
                if self.dot_relay.get("active") is True:
                    return {"status":"already_linked"}
                self.dot_relay={"repository":repository,"branch":branch,"active":False}
                persist(self.path/"dot-relay.json",self.dot_relay)
            probe=self.dot_queue.enqueue("probe",self.local_now().astimezone(KST))
            self.kick_dot_worker()
            return probe
        if action=="claim" and set(data)=={"action","id"}:
            return self.dot_queue.claim(data["id"],self.local_now().astimezone(KST))
        if action=="finish" and set(data)=={"action","id","status"}:
            result=self.dot_queue.finish(data["id"],data["status"])
            if result.get("kind")=="probe" and result.get("status")=="done":
                with self.lock:
                    self.dot_relay["active"]=True
                    persist(self.path/"dot-relay.json",self.dot_relay)
                self.condition.set()
            return result
        if action=="enqueue" and set(data)=={"action","kind"} and data["kind"] in ("kids","art"):
            return self.request_dot(data["kind"])
        raise ValueError("요청 형식이 올바르지 않습니다.")

    def request_dot(self,kind,daily=None):
        with self.lock:
            if self.dot_relay.get("active") is not True:return {"status":"not_linked"}
            provider=self.cfg["kids_summary_provider" if kind=="kids" else "art_provider"]
            if provider!="gpt":return {"status":"disabled"}
        row=self.dot_queue.enqueue(kind,self.local_now().astimezone(KST),daily)
        self.kick_dot_worker()
        return row

    def run_due_digest(self,now):
        now=now.astimezone(KST)
        with self.lock:
            if self.dot_relay.get("active") is not True:return
            c=self.cfg
            for kind,time_key,enabled in (("kids","digest_time",c["digest_enabled"] and c["child_map"]),
                                         ("art","dot_art_time",c["dot_art_enabled"])):
                if not enabled:continue
                due=at(now.date(),c[time_key],KST)
                if not due<=now<=due+timedelta(minutes=90):continue
                if kind=="kids" and c["sync_enabled"]:
                    synced=parse_ts(self.state.get("sync",{}).get("last_success_at"))
                    if not synced or synced.astimezone(KST).date()!=now.date():continue
                self.request_dot(kind,daily=due.date().isoformat())

    def kick_dot_worker(self):
        with self.lock:
            repo=self.dot_relay.get("repository")
            branch=self.dot_relay.get("branch")
        if not repo or not branch or not self.dot_worker.acquire(False):return
        def send():
            try:
                while nonce:=self.dot_queue.next_signal(self.local_now().astimezone(KST)):
                    self.dot_queue.signalled(nonce,push_signal(self.path,repo,branch,nonce))
            finally:self.dot_worker.release()
        threading.Thread(target=send,name="dot-signal",daemon=True).start()

    def refresh_kids(self,n,c):
        ok,children=self.guarded("kidsnote",lambda:self.source.kids(c["archive"],c["child_map"],{},False,private_panel=True))
        if not ok or not isinstance(children,list) or not c["child_map"]:return False
        local=c["kids_summary_provider"]=="local"
        ok,inspected=self.guarded("kids_digest",lambda:self.current_kids_review(c,with_text=local))
        if not ok or inspected["status"]=="unavailable":
            self.cache["kids_digest_status"]={"status":"unavailable","ready":False}
            return False
        by_slot={row["slot"]:row for row in children}
        accepted=on_device=0
        for entry in inspected["entries"]:
            target=by_slot.get(entry["child"])
            if target is None:continue
            approved=self.kids_approved.get(entry["key"],{})
            if local:target[entry["kind"]]=local_label(entry)
            elif approved.get("digest")==entry["digest"]:
                target[entry["kind"]]=approved["summary"]
                accepted+=1
                on_device+=int(approved.get("origin")=="device")
            else:target[entry["kind"]]="새 내용 요약 대기"
        for child in children:child.pop("slot",None)
        self.cache.update(children=children,kid_check=n.timestamp(),kids_panel_revision=inspected["revision"])
        self.cache["kids_digest_status"]={**self.kids_status(inspected),"approved_shown":accepted,"device_shown":on_device}
        return True

    def guarded(self,name,fn):
        try:
            r=fn();self.frame_errors.pop(name,None);return True,r
        except Exception as exc:
            self.frame_errors[name]=safe_error(exc);LOG.warning("%s failed: %s",name,safe_error(exc));return False,None

    def sync(self,n,c):
        if not(c["sync_enabled"] and c["sync_sensor"] and c["sync_button"]):return
        planned=at(n.date(),c["sync_time"],n.tzinfo)
        if abs((n-planned).total_seconds())>max(c["sync_window"]*60,90)+7200:return
        ok,st=self.guarded("sync_status",lambda:self.source.sync_status(c["sync_sensor"]))
        if not ok:return
        raw=(st or {}).get("attributes",{})
        sync=self.state.get("sync",{})
        if sync.get("date")!=n.date().isoformat():sync={"date":n.date().isoformat()}
        fresh=raw.get("last_success_at") and raw.get("last_success_at")!=self.cache.get("last_sync_success")
        if fresh:
            self.cache["last_sync_success"]=raw["last_success_at"]
            self.cache.pop("kid_check",None)
        sync["last_success_at"]=raw.get("last_success_at")
        action=sync_plan(n,c,sync,st)
        sync["status"]=action
        self.state["sync"]=sync
        if action=="press":
            # Reserve the attempt before calling HA so a restart cannot repeat it.
            sync.update(attempts=sync.get("attempts",0)+1,attempt_at=n.isoformat(),accepted=False)
            persist(self.path/"state.json",self.state)
            ok,_=self.guarded("sync_button",lambda:self.source.press_sync(c["sync_button"]))
            sync.update(accepted=ok,status="requested" if ok else "retry_wait")

    def refresh_weather_view(self,n):
        day,tomorrow=weather_display(n)
        self.cache["weather"]={**weather_for_day(self.cache.get("weather_forecast") or {},day),"tomorrow":tomorrow}

    def update_content(self,n,c,cloud,inbox):
        day=n.date().isoformat()
        self.sync(n,c)
        self.release_curation(n,c,stage=True)
        pending_art=self.cache.get("curated_art_pending") or {}
        if pending_art.get("date","")<=day:
            if pending_art.get("date")==day and c["art_provider"]=="gpt":
                self.publish_curated_art(pending_art["artworks"],n,c)
            self.cache.pop("curated_art_pending",None)
        self.refresh_holidays(n)
        has_cloud=bool(cloud.get("account_id") and cloud.get("token"))
        due=lambda key,t: n.timestamp() - self.cache.get(key,0)>t
        if c["weather_entity"]:
            previous=self.cache.get("weather_forecast") or {}
            incoming=None
            if due("weather_check",3600) or self.cache.get("weather_fetched_day")!=day:
                self.cache["weather_check"]=n.timestamp()
                self.cache["weather_fetched_day"]=day
                ok,value=self.guarded("weather",lambda:self.source.weather(c["weather_entity"],public_seoul=c["weather_public_seoul"]))
                if ok:incoming=value
            cache=merge_weather(previous,incoming,n.date())
            self.cache["weather_forecast"]=cache
            self.refresh_weather_view(n)
        if c["child_map"] and (due("kid_check",1800) or "kids" in inbox or "kids-summary" in inbox):
            self.refresh_kids(n,c)
        word_count=len(self.cache.get("words") or [])
        upgrade_words=0<word_count!=DAILY_WORD_COUNT
        hold_words=self.cache.get("curated_words_until","")>=day and (c["words_provider"]=="gpt" or self.curation_policy(n)["once"]["status"]=="applied")
        if not hold_words and (((upgrade_words or (n.hour>=7 and self.cache.get("word_day")!=day)) and due("word_attempt",3600)) or "words" in inbox):
            self.cache["word_attempt"]=n.timestamp()
            history=self.cache.get("word_history",[])
            ok,words=self.guarded("words",lambda:self.source.words(c["age"],c["sr"],cloud,history,has_cloud and c["words_provider"]=="cloudflare"))
            if ok and len(words or [])==DAILY_WORD_COUNT:
                self.cache.update(words=words,word_day=day,word_history=(history+words)[-90:])
        # A day's list is independent of the panel mode and the Kidsnote schedule.
        count=len(slots_today(n,c["schedule"]))
        needs_art=(self.cache.get("art_day")!=day or self.cache.get("art_slots")!=count)
        initialized=self.cache.get("art_catalog_version")==1
        if self.cache.get("curated_art_day")!=day and ("art" in inbox or (needs_art and (not initialized or due("art_attempt",1800)))):
            self.update_art(n,c,cloud)

        if "cloud_test" in inbox:self.check_cloud(cloud)

    def check_cloud(self,cloud):
        ok,details=self.guarded("cloud_test",lambda:self.source.cloud_test(cloud,details=True))
        details=details if ok and isinstance(details,dict) else {"category":"unexpected"}
        outcome="success" if details.get("category")=="success" else "failed"
        with self.lock:
            self.state.update(cloud_test=outcome,cloud_test_at=self.local_now().isoformat(),cloud_test_details=details)

    def update_art(self,n,c,cloud):
        day=n.date().isoformat()
        count=len(slots_today(n,c["schedule"]))
        self.cache.update(art_attempt=n.timestamp(),art_catalog_version=1)
        ok,candidates=self.guarded("art_candidates",lambda:self.source.art_candidates(22))
        if not ok or not candidates:
            self.frame_errors["art_candidates"]="catalog_empty"
            return
        recent=self.cache.get("art_history",[])
        use_ai=c["art_provider"]=="cloudflare" and cloud.get("account_id") and cloud.get("token")
        if use_ai:
            ok,items=self.guarded("art_select",lambda:self.source.cloud_art_select(candidates,count,cloud,recent,ai_crop=c["ai_crop"]))
        else:
            ok,items=self.guarded("art_select",lambda:self.source.art_select(candidates,count,{},recent,ai_crop=c["ai_crop"]))
        if ok and items:
            # Update the selected records and their inspected candidates together.
            self.cache.update(candidates=candidates,artworks=items,art_day=day,art_slots=count,
                art_history=(recent+[str(i["id"]) for i in items if "id" in i])[-75:])
        else:
            self.frame_errors["art_select"]="selection_empty"

    def draw(self, n, c, *, curated=False):
        mode=self.desired(n)
        _,quiet=programmed(n,c["schedule"])
        ov=parse_ts(self.state.get("override",{}).get("until"))
        color_upgrade=mode=="info" and self.state.get("published_mode")=="info" and self.state.get("info_color_profile")!=INFO_COLOR_PROFILE
        weather_day,show_tomorrow=weather_display(n)
        weather_key=(weather_day.isoformat(),show_tomorrow)
        before_weather=self.state.get("weather_screen") or {}
        weather_boundary=mode=="info" and bool(c.get("weather_entity")) and (
            (before_weather.get("date"),before_weather.get("tomorrow"))!=weather_key or
            not isinstance(before_weather.get("period_metrics"),dict))
        if quiet and not(ov and ov>n) and "panel" in self.frames and not (color_upgrade or weather_boundary or curated):
            return
        shown_art_id=None
        if mode=="info":
            self.state["holiday_ready_on_frame"]=self.cache.get("holiday_month")==n.strftime("%Y-%m")
            ok,png=self.guarded("render_info",lambda:render_info(self.cache,c,n))
            if not ok:return False
        else:
            rows=self.cache.get("artworks",[])
            art_day=self.cache.get("art_day")
            if not rows or (art_day and art_day!=n.date().isoformat()):
                self.frame_errors["render_art"]="selection_empty"
                return False
            item=rows[slot_index(n,c["schedule"]) % len(rows)]
            if not isinstance(item,dict) or not item.get("id"):
                self.frame_errors["render_art"]="art_id_missing"
                return False
            local=self.path/"art-image.bin"
            ident=str(item["id"])+":"+str(item.get("image_url",""))
            if ident!=self.cache.get("downloaded_art") or not local.is_file():
                ok,data=self.guarded("art_image",lambda:self.source.art_image(item))
                if not ok or not data:return False
                # Verify original bytes before marking a new image as cached.
                def verified_art():
                    with Image.open(BytesIO(data)) as source:source.verify()
                    return True
                ok,_=self.guarded("art_image",verified_art)
                if not ok:return False
                local.write_bytes(data);self.cache["downloaded_art"]=ident
            def validated_render():
                raw=local.read_bytes()
                with Image.open(BytesIO(raw)) as source:source.load()
                return render_art(raw,item,c)
            ok,png=self.guarded("render_art",validated_render)
            if not ok:
                self.cache.pop("downloaded_art",None)
                return False
            shown_art_id=str(item["id"])
        if mode=="info":
            self.state["info_color_profile"]=INFO_COLOR_PROFILE
            shown=self.cache.get("weather") or {}
            is_current=shown.get("date")==weather_key[0]
            self.state["weather_screen"]={"date":weather_key[0],"tomorrow":show_tomorrow,
                "label":"※내일날씨" if show_tomorrow else "오늘 날씨",
                **{k:is_current and (shown.get(k) or {}).get("temp") is not None for k in ("am","pm")},
                **{k:is_current and shown.get(k) is not None for k in ("high","low")},
                "days":len(shown.get("days") or []) if is_current else 0}
            if is_current:
                self.state["weather_screen"]["period_metrics"]={
                    key: {"rain":period.get("rain") is not None,"humidity":period.get("humidity") is not None,
                          "feels_like":period.get("feels_like") is not None,
                          "feels_estimate":period.get("feels_estimate") is True,
                          "rain_source":period.get("rain_source") if period.get("rain_source") in ("ha","open_meteo_seoul") else None}
                    for key in ("am","pm") for period in [shown.get(key) or {}]}

        self.state["published_art_id"]=shown_art_id
        if png==self.frames.get("panel"):return True
        self.frames["panel"]=png
        self.state.update(published_mode=mode,published_at=n.isoformat())
        out=self.path/"panel.png.tmp";out.write_bytes(png);os.replace(out,self.path/"panel.png")
        return True

    def tick(self, boot=False):
        with self.lock:
            cfg=copy.deepcopy(self.cfg);cloud=dict(self.cloud);inbox=set(self.pending);self.pending.clear()
            self.work_running=True
        try:
            if boot and (self.path/"panel.png").is_file():
                legacy_art=(self.state.get("published_mode")=="art" and not self.state.get("published_art_id"))
                if not legacy_art:self.frames["panel"]=(self.path/"panel.png").read_bytes()
            n=self.local_now()
            if self.release_curation(n,cfg):
                if "kids-summary" in inbox:self.refresh_kids(n,cfg)
                self.refresh_holidays(n)
                self.draw(n,cfg,curated=True)
                return
            if inbox=={"kids-summary"} and not boot:
                if self.refresh_kids(n,cfg):self.draw(n,cfg,curated=True)
                return
            if inbox=={"cloud_test"} and not boot:
                # Test only the fixed public prompt, with no content refresh or upload.
                self.check_cloud(cloud)
                return
            if inbox=={"art"} and self.desired(n)=="info" and not boot:
                # Explicit catalog refresh must not trigger Kidsnote, redraw or a Seeed upload.
                if self.cache.get("curated_art_day")!=n.date().isoformat():self.update_art(n,cfg,cloud)
                return
            self.update_content(n,cfg,cloud,inbox)
            keys={k:cfg.get(k) for k in ("schedule","title_size","description_size","art_style","dither","ai_crop","gpt_text_position")}
            now=self.local_now()
            if cfg["weather_entity"]:
                self.refresh_weather_view(now)
            current=self.desired(now)
            # Rendering is intentionally coalesced into a short check cycle.
            fingerprint=json.dumps([now.date().isoformat(),current,programmed(now,cfg["schedule"])[1],slot_index(now,cfg["schedule"]) if current=="art" else None,keys,self.cache.get("children"),self.cache.get("weather"),self.cache.get("words"),self.cache.get("holiday_dates"),self.cache.get("artworks") if current=="art" else None],sort_keys=True,default=str)
            if fingerprint!=getattr(self,"last_fingerprint",None) or "force" in inbox:
                if self.draw(now,cfg) is not False:self.last_fingerprint=fingerprint
                else:self.last_fingerprint=None
            if getattr(self,"last_fingerprint",None) == fingerprint and not self.condition.is_set() and time.monotonic() >= getattr(self,"send_after",0):
                frame=self.frames.get("panel")
                mode=self.state.get("published_mode")
                if frame and mode=="art" and self.seeed.status()["enabled"]:
                    if getattr(self,"_wire_art_original",None)!=frame:
                        self._wire_art_png=native_art_png(frame)
                        self._wire_art_original=frame
                    frame=self._wire_art_png
                self.seeed.offer(frame, mode, self.local_now())
        finally:
            with self.lock:
                persist(self.path/"content.json",self.cache);persist(self.path/"state.json",self.state)
                self.work_running=False

    def loop(self):
        first=True
        # Allow read-only startup diagnostics. Persistent delivery preference and sent digest stay intact.
        if self.seeed.status()["enabled"]:self.send_after=time.monotonic()+90
        while True:
            self.condition.clear()
            try:
                now=self.local_now().astimezone(KST)
                if (self.cfg["art_provider"]=="gpt" and (now.hour==16 and now.minute>=35 or now.hour in (17,18))):
                    target=now+timedelta(days=1)
                    if len(self.candidate_rows(target))<18:self.request_commons(target)
                self.run_due_digest(now)
                self.kick_dot_worker()
                self.tick(boot=first)
            except Exception as exc:LOG.warning("worker failed: %s",safe_error(exc))
            first=False
            if not self.pending:self.condition.wait(30)

class Handler(BaseHTTPRequestHandler):
    server_version="PhotoFrame"
    def log_message(self,*args):pass  # Never log URL keys or per-request data.
    @property
    def app(self):return self.server.app
    def send_bytes(self,b,kind,status=200):
        self.send_response(status);self.send_header("Content-Type",kind);self.send_header("Content-Length",str(len(b)))
        self.send_header("Cache-Control","no-store");self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:self.wfile.write(b)
        except (BrokenPipeError,ConnectionResetError):pass
    def obj(self,x,status=200):
        self.send_bytes(json.dumps(x,ensure_ascii=False).encode(),"application/json; charset=UTF-8",status)
    def reject(self,status=404):self.obj({"error":"not_found" if status==404 else "forbidden"},status)
    def png(self):
        data=self.app.frames.get("panel")
        if not data:self.obj({"status":"preparing"},503);return
        self.send_bytes(data,"image/png")
    def from_ingress(self):
        # HA documents 172.30.32.2 for Supervisor ingress; local test access is explicit.
        return self.client_address[0] == "172.30.32.2" or (os.getenv("PHOTOFRAME_DEV")=="1" and self.client_address[0]=="127.0.0.1")
    def do_GET(self):
        path=urlsplit(self.path).path
        if self.server.panel:
            bits=path.strip("/").split("/")
            if len(bits) not in (2,3) or bits[0]!="panel" or not hmac.compare_digest(bits[1],self.app.panel_key):return self.reject()
            if len(bits)==3:
                if bits[2]=="screen.png":return self.png()
                if bits[2]=="panel.css":
                    return self.send_bytes(b"html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#fff}img{display:block;width:100%;height:100%;object-fit:contain}","text/css; charset=UTF-8")
                return self.reject()
            page=f'<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PhotoFrame</title><link rel="stylesheet" href="/panel/{self.app.panel_key}/panel.css"><img alt="" width="800" height="480" src="/panel/{self.app.panel_key}/screen.png"></html>'
            # Entire document holds one image, no secrets beyond its read-only URL.
            return self.send_bytes(page.encode(),"text/html; charset=UTF-8")
        if not self.from_ingress():return self.reject(403)
        if path=="/api/state":return self.obj(self.app.snapshot())
        if path=="/api/curation-policy":return self.obj(self.app.curation_policy())
        if path=="/api/commons-art-preview.png":
            now=self.app.local_now().astimezone(KST)+timedelta(days=1)
            for row in self.app.candidate_rows(now):
                try:
                    raw=self.app.commons.image(row)
                    if raw:
                        return self.send_bytes(render_art(raw,row,self.app.cfg),"image/png")
                except (OSError,ValueError):
                    continue
            return self.reject(404)
        if path=="/api/commons-art-status":
            now=self.app.local_now().astimezone(KST)
            rows={}
            for delta in (0,1):
                day=(now+timedelta(days=delta)).date()
                batch=self.app.commons.cached(day)
                works=batch.get("rows",[])
                rows[day.isoformat()]={"pool":batch.get("pool",0),"sampled":batch.get("sampled",0),
                    "ids":[r["id"] for r in works],"images_cached":sum(self.app.commons.image(r) is not None for r in works)}
            return self.obj(rows)
        if path=="/api/dot-jobs":return self.obj(self.app.dot_jobs_status())
        if path=="/api/kids-digest":return self.obj(self.app.kids_metadata())
        if path=="/api/preview.png":return self.png()
        fixed={"/":("index.html","text/html"),"/app.js":("app.js","text/javascript"),"/style.css":("style.css","text/css")}
        if path in fixed:
            file,m=fixed[path];return self.send_bytes((HERE/"web"/file).read_bytes(),m+"; charset=UTF-8")
        return self.reject()
    def do_POST(self):
        if self.server.panel or not self.from_ingress():return self.reject(403)
        if not hmac.compare_digest(self.headers.get("X-PhotoFrame-Request",""),ADMINTOKEN):return self.reject(403)
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=NO_BODY_LIMIT:raise ValueError("잘못된 요청 크기입니다.")
            if self.headers.get_content_type()!="application/json":raise ValueError("JSON이 필요합니다.")
            data=json.loads(self.rfile.read(length));assert isinstance(data,dict)
            path=urlsplit(self.path).path
            if path=="/api/art-candidate-probe":
                if set(data)-{"seed"}:raise ValueError("테스트 번호만 제출할 수 있습니다.")
                return self.obj(probe_aic(self.app.source._get,data.get("seed")))
            if path=="/api/commons-art-prepare":
                if set(data)!={"target"} or data["target"] not in ("today","tomorrow"):
                    raise ValueError("오늘 또는 내일만 준비할 수 있습니다.")
                target=self.app.local_now().astimezone(KST)+timedelta(days=int(data["target"]=="tomorrow"))
                return self.obj({"date":target.date().isoformat(),"queued":self.app.request_commons(target)})
            if path=="/api/dot-jobs":return self.obj(self.app.dot_admin(data))
            if path=="/api/kids-digest/run":
                if data:raise ValueError("요약 요청은 빈 객체여야 합니다.")
                return self.obj(self.app.request_dot("kids"))
            if path=="/api/kids-digest/export":return self.obj(self.app.kids_export(data))
            if path=="/api/kids-digest":
                result=self.app.save_kids(data)
                return self.obj(result,409 if result["status"]=="stale" else 200)
            if path in ("/api/curated-once","/api/curated-stage"):
                return self.obj(self.app.save_curation(data,path.endswith("stage")))
            if path=="/api/config":self.app.config_save(data)
            elif path=="/api/seeed-devices":return self.obj({"devices":self.app.seeed.options(data.get("key"))})
            elif path=="/api/seeed-diagnose":return self.obj(self.app.seeed.diagnose())
            elif path=="/api/seeed-owned-auto-check":return self.obj(read_status(self.app.seeed))
            elif path=="/api/seeed-art-canary":return self.obj(apply_open_art(self.app.seeed,data))
            elif path=="/api/seeed-direct-scope":return self.obj(direct_scope(self.app.seeed.path.parent,data))
            elif path=="/api/seeed-workspace-scratch":
                from seeed_workspace_scratch import admin_once
                return self.obj(admin_once(self.app.path,data))
            elif path=="/api/seeed-playlist-check":return self.obj(self.app.seeed.verify_playlist(refresh=data.get("refresh") is True))
            elif path=="/api/seeed-rotate":
                if data.get("confirm") is not True:raise ValueError("앱 전용 목록 전환을 확인하세요.")
                return self.obj(self.app.seeed.activate_playlist_rotation())
            elif path=="/api/seeed":
                self.app.seeed.configure(data)
                self.app.condition.set()
            elif path=="/api/mode":self.app.mode_change(data.get("mode"))
            elif path=="/api/words":self.app.queue("words")
            elif path=="/api/art":self.app.queue("art")
            elif path=="/api/cloud-test":self.app.queue("cloud_test")
            else:return self.reject()
            return self.obj({"ok":True})
        except (ValueError,TypeError,AttributeError,AssertionError) as exc:
            return self.obj({"error":str(exc) if type(exc) is ValueError and not isinstance(exc,json.JSONDecodeError) else "입력값을 확인하세요."},400)
        except Exception as exc:
            LOG.warning("admin operation failed: %s",safe_error(exc));return self.obj({"error":"앱 설정을 처리하지 못했습니다."},500)

def launch(app,host,port,panel):
    s=ThreadingHTTPServer((host,port),Handler);s.app=app;s.panel=panel
    threading.Thread(target=s.serve_forever,daemon=True).start();return s

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    app=App(); launch(app,"0.0.0.0",8099,False);launch(app,"0.0.0.0",8100,True)
    LOG.info("PhotoFrame running; open the HA app for setup.")
    app.loop()

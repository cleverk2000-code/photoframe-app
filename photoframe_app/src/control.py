"""Deterministic display and sync scheduling. All instants are timezone-aware."""
from datetime import datetime, timedelta, time
import re
from zoneinfo import ZoneInfo

DAILY_WORD_COUNT=4

DEFAULT_TIMES = {"morning":"07:00","weekday_start":"09:00","weekday_end":"17:30",
                 "weekend_start":"09:00","weekend_end":"18:30","quiet":"22:00"}
DEFAULT = {"schedule": DEFAULT_TIMES, "timezone":"Asia/Seoul", "age":7,"sr":3.2,
           "title_size":25,"description_size":14,"art_style":"white_outline","dither":True,"ai_crop":True,"gpt_text_position":True,
           "digest_enabled":True,"digest_time":"19:50","dot_art_enabled":True,"dot_art_time":"17:00",
           "sync_enabled":False,"sync_time":"19:00","sync_window":30,"sync_button":"",
           "sync_sensor":"","weather_entity":"","weather_public_seoul":True,"archive":"/media/Kidsnote","child_map":{},
           "cloud_account":"","cloud_token":"","cloud_model":"@cf/ibm-granite/granite-4.0-h-micro",
           "words_provider":"gpt","art_provider":"gpt","kids_summary_provider":"gpt",
           "cloud_art":True,"cloud_words":True,"cloud_kids":False}

def to_time(s):
    if not re.fullmatch(r"[0-2]\d:[0-5]\d", str(s)): raise ValueError("시간은 HH:MM 형식이어야 합니다.")
    return time.fromisoformat(s)

def at(day, value, tz):
    return datetime.combine(day, to_time(value), tzinfo=tz)

def daily(now, schedule):
    """Wake, first daily artwork slot, last slot boundary, and quiet start.
    Saturday keeps art at the quiet boundary; Sunday resumes art at wake.
    The saved weekend start/end keys remain compatible with existing settings.
    """
    m=at(now.date(),schedule["morning"],now.tzinfo)
    q=at(now.date(),schedule["quiet"],now.tzinfo)
    if now.weekday()==5:
        return [m,at(now.date(),schedule["weekend_start"],now.tzinfo),q,q]
    if now.weekday()==6:
        return [m,m,at(now.date(),schedule["weekend_end"],now.tzinfo),q]
    return [m,at(now.date(),schedule["weekday_start"],now.tzinfo),
            at(now.date(),schedule["weekday_end"],now.tzinfo),q]

def programmed(now, schedule):
    m,a,b,q=daily(now,schedule)
    # The weekend art period crosses midnight without a mode transition.
    if now.weekday()==5:art=now>=a
    elif now.weekday()==6:art=now<b
    else:art=a<=now<b
    return ("art" if art else "info", not m<=now<q)

def next_transition(now,schedule):
    boundaries=sorted(set((*daily(now,schedule),*daily(now+timedelta(days=1),schedule))))
    for t in boundaries:
        if t>now:return t
    raise AssertionError("missing next transition")

def slot_index(now,schedule):
    _,a,_,_=daily(now,schedule)
    first=(a.hour*60+a.minute)//60
    index=max(0,now.hour-first)
    # Holding Saturday's final artwork overnight must not wrap to the first.
    if now.weekday()==5:
        index=min(index,len(slots_today(now,schedule))-1)
    return index

def schedule_rows(now,schedule):
    """Build the UI from the exact same timetable used by the scheduler."""
    midnight=now.replace(hour=0,minute=0,second=0,microsecond=0)
    monday=midnight-timedelta(days=now.weekday())
    rows=[]
    for offset,key,label in ((0,"weekday","평일"),(5,"saturday","토요일"),(6,"sunday","일요일")):
        day=monday+timedelta(days=offset)
        end=day+timedelta(days=1)
        bounds=sorted(set([day,*daily(day,schedule),end]))
        segments=[]
        for start,stop in zip(bounds,bounds[1:]):
            mode,quiet=programmed(start,schedule)
            segments.append({"start":start.strftime("%H:%M"),"end":"24:00" if stop==end else stop.strftime("%H:%M"),
                             "minutes":int((stop-start).total_seconds()/60),"mode":mode,"quiet":quiet})
        current=(now.weekday()<5 if offset==0 else now.weekday()==offset)
        rows.append({"key":key,"label":label,"current":current,"segments":segments})
    return rows

def slots_today(now,schedule):
    _,a,b,_=daily(now,schedule)
    return [a]+[a.replace(hour=h,minute=0) for h in range(a.hour+1,24) if a<a.replace(hour=h,minute=0)<b]

def parse_ts(s):
    if not s:return None
    try:
        dt=datetime.fromisoformat(s.replace("Z","+00:00"))
        return dt if dt.tzinfo else None
    except (TypeError,ValueError,AttributeError):return None

def sync_plan(now,c,state,observed):
    """Exactly one requested job plus one eligible retry, never outside the window."""
    if not(c["sync_enabled"] and c["sync_button"] and c["sync_sensor"]):return "disabled"
    planned=at(now.date(),c["sync_time"],now.tzinfo)
    span=timedelta(minutes=c["sync_window"])
    if now<planned:return "waiting"
    if now>planned+span:return "window_closed"
    if not isinstance(observed,dict) or observed.get("state") in (None,"unavailable","unknown"):return "waiting_status"
    attrs=observed.get("attributes") or {}
    success=parse_ts(attrs.get("last_success_at"))
    if success and planned-span<=success<=now:return "success"
    status=str(observed.get("state","")).lower()
    if attrs.get("running") or status in {"running","syncing","in_progress","queued","starting"}:return "running"
    if status in {"cooldown","rate_limited"} or attrs.get("retry_after") or attrs.get("cooldown_remaining_seconds"):return "cooldown"
    until=parse_ts(attrs.get("cooldown_until"))
    if until and now<until:return "cooldown"
    attempts=state.get("attempts",0)
    if not attempts:return "press"
    attempt_at=parse_ts(state.get("attempt_at"))
    finished=parse_ts(attrs.get("finished_at"))
    if state.get("accepted"):
        if not finished or not attempt_at or finished<attempt_at:return "requested"
        if status not in {"error","failed","failure","partial"}:return "requested"
    if attempts>=2:return "exhausted"
    if attempt_at and now-attempt_at<timedelta(minutes=15):return "retry_wait"
    return "press"

def validate_schedule(sc):
    for k in DEFAULT_TIMES:to_time(sc[k])
    # Saturday can begin at the exact wake boundary: no information interval
    # is necessary. Sunday ends on a separate day; keep its existing bounds.
    morning=to_time(sc["morning"])
    quiet=to_time(sc["quiet"])
    if not morning<=to_time(sc["weekend_start"])<quiet:
        raise ValueError("토요일 명화 시작은 아침 갱신 재개와 같거나 이후, 야간 갱신 중단 이전으로 설정하세요.")
    for keys in (("morning","weekday_start","weekday_end","quiet"),
                 ("morning","weekend_end","quiet")):
        bounds=[to_time(sc[v]) for v in keys]
        if any(a>=b for a,b in zip(bounds,bounds[1:])):raise ValueError("평일 명화 시간과 일요일 종료는 아침과 야간 사이로 설정하세요.")

def weather_display(now):
    kst=now.astimezone(ZoneInfo("Asia/Seoul"))
    tomorrow=kst.hour>=22
    return kst.date()+timedelta(days=int(tomorrow)), tomorrow

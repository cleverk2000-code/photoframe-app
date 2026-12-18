"""Deterministic display and sync scheduling. All instants are timezone-aware."""
from datetime import datetime, timedelta, time
import re
from zoneinfo import ZoneInfo

DAILY_WORD_COUNT=4

DEFAULT_TIMES = {"morning":"07:00","weekday_start":"09:00","weekday_end":"17:30",
                 "weekend_start":"09:00","weekend_end":"18:30","quiet":"22:00"}
DEFAULT = {"schedule": DEFAULT_TIMES, "timezone":"Asia/Seoul", "age":7,"sr":3.2,
           "title_size":25,"description_size":14,"art_style":"white_outline","dither":True,"ai_crop":True,"gpt_text_position":True,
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
    k = "weekend" if now.weekday()>=5 else "weekday"
    return [at(now.date(),schedule[a],now.tzinfo) for a in ("morning",k+"_start",k+"_end","quiet")]

def programmed(now, schedule):
    m,a,b,q=daily(now,schedule)
    return ("art" if a<=now<b else "info", not m<=now<q)

def next_transition(now,schedule):
    for t in (*daily(now,schedule),*daily(now+timedelta(days=1),schedule)):
        if t>now:return t
    raise AssertionError("missing next transition")

def slot_index(now,schedule):
    _,a,_,_=daily(now,schedule)
    first=(a.hour*60+a.minute)//60
    return max(0,now.hour-first)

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
    for k in ("weekday","weekend"):
        keys=("morning",k+"_start",k+"_end","quiet")
        bounds=[to_time(sc[v]) for v in keys]
        if any(a>=b for a,b in zip(bounds,bounds[1:])):raise ValueError("아침 → 명화 시작 → 명화 종료 → 야간 순서로 시간을 설정하세요.")

def weather_display(now):
    kst=now.astimezone(ZoneInfo("Asia/Seoul"))
    tomorrow=kst.hour>=22
    return kst.date()+timedelta(days=int(tomorrow)), tomorrow

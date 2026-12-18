"""Local-only identifiers and strict synthetic/approved summary validation."""
import hashlib, hmac, html, json, re

_HEX=re.compile(r"[a-f0-9]{64}")
_REFERENCE=re.compile(r"https?://\S+|www\.\S+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|\b0\d{1,2}[- .]\d{3,4}[- .]\d{4}\b",re.I)
_PRIVATE=re.compile(r"주민등록번호|개인\s*연락처|상세\s*주소|전화\s*번호")
_PRIORITY=re.compile(r"준비물|지참|행사|마감|휴원|등록|신청|제출|까지|[0-9]{1,2}[월일시]")
_ACTIVITY={"미술":"미술 활동","그림":"그림 활동","책":"독서 활동","동요":"동요","바깥놀이":"바깥놀이","산책":"산책","체육":"신체 활동","종이접기":"종이접기"}
_NOTICE={"휴원":"휴원 안내","행사":"행사 안내","준비물":"준비물 안내","신청":"신청 안내","제출":"제출 안내","일정":"일정 안내"}

def digest(secret,*parts):
    data=json.dumps(parts,separators=(",",":"),ensure_ascii=False).encode("utf-8")
    return hmac.new(secret,data,hashlib.sha256).hexdigest()

def excerpt(raw,names):
    text=html.unescape(raw)
    text=re.sub(r"<(?:script|style)[^>]*>.*?</(?:script|style)\s*>","",text,flags=re.I|re.S)
    text=re.sub(r"<br\s*/?>|</(?:p|div|li)\s*>","\n",text,flags=re.I)
    text=_REFERENCE.sub("[개인정보 제외]",re.sub(r"<[^>]*>"," ",text))
    for name in names:
        if isinstance(name,str) and len(name)>=2:text=text.replace(name,"[아이]")
    lines=[" ".join(s.split())[:550] for s in text.splitlines() if s.strip() and not _PRIVATE.search(s)]
    if sum(len(s)+1 for s in lines)>1500:
        priority=[i for i,s in enumerate(lines) if _PRIORITY.search(s)]
        keep=set(priority+[0,1])
        lines=[s for i,s in enumerate(lines) if i in keep]
    return "\n".join(lines)[:1200].strip()

def review(secret,status,rows,names,*,with_text=False):
    entries=[]
    for row in rows[:4]:
        key=digest(secret,"key",row["identity"])
        value=digest(secret,"content",row["identity"],row["raw"])
        text=excerpt(row["raw"],names)
        if not text:continue
        output=dict(key=key,digest=value,child=row["slot"],kind=row["kind"])
        if with_text:output["text"]=text
        entries.append(output)
    if status=="ready" and not entries:status="no_entries"
    revision=digest(secret,"revision",[(r["key"],r["digest"]) for r in entries])
    return {"status":status,"revision":revision,"entries":entries}

def checked_summaries(payload,current):
    if not isinstance(payload,dict) or set(payload)!={"revision","summaries"}:
        raise ValueError("요약 요청 형식을 확인하세요.")
    if current["status"]!="ready" or payload["revision"]!=current["revision"]:return None
    rows=payload["summaries"]; by_key={x["key"]:x for x in current["entries"]}
    if not isinstance(rows,list) or not 1<=len(rows)<=len(by_key):raise ValueError("요약 항목 수를 확인하세요.")
    accepted={}
    for row in rows:
        if not isinstance(row,dict) or set(row)!={"key","digest","summary"}:raise ValueError("요약 형식을 확인하세요.")
        key,version,summary=row["key"],row["digest"],row["summary"]
        if (not isinstance(key,str) or not _HEX.fullmatch(key) or key in accepted or
            not isinstance(version,str) or not _HEX.fullmatch(version)):
            raise ValueError("여러 아이의 요약을 섞거나 중복할 수 없습니다.")
        if key not in by_key or by_key[key]["digest"]!=version:return None
        if (not isinstance(summary,str) or not 1<=len(summary)<=84 or
            re.search(r"[<>\x00-\x1f\x7f]",summary) or _REFERENCE.search(summary) or _PRIVATE.search(summary) or not summary.strip()):
            raise ValueError("공개해도 되는 짧은 요약 문장만 입력하세요.")
        accepted[key]={"digest":version,"summary":" ".join(summary.split())}
    return accepted

def local_label(entry):
    terms=_NOTICE if entry["kind"]=="notice" else _ACTIVITY
    return " · ".join([value for key,value in terms.items() if key in entry.get("text","")][:2])

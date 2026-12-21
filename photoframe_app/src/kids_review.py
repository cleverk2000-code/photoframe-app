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

# Extract short, actionable clauses on the device. No external model or full
# note is needed. Skip sensitive material instead of copying it to the panel.
_SENSITIVE=re.compile(r"개인정보 제외|주민|계좌|은행|비밀|비번|인증|카드번호|\d(?:[- .]?\d){6}|질병|처방|투약|진단|약물|장애|상담|병원|발열|체온|결석|건강|알레르기|사고|상처|배변|(?:[가-힣]+[로길동] )\d+")
_ACTION=re.compile(r"준비물|납부|신청|마감|취소|연기|변경|휴원|휴강|제출|지참|참석|보내|확인|준비|챙겨|모집|고지서")
_DATE=re.compile(r"\d{1,2}\s*(?:월|일|시|[./]\d)|내일|오늘|까지|기한|이번 주|다음 주")
_GREETING=re.compile(r"^(?:안녕|반갑|감사|고맙|수고|즐거운 하루|좋은 하루|사랑합니다|학부모님|어머님|아버님)|(?:어린이집|유치원|학교|학원|입니다)[.!~ ]*$")

def concise(entry):
    text=entry["text"]
    choices=[]
    for idx,part in enumerate(re.split(r"[\n!?。]+|(?<!\d)\.(?:\s+|$)|(?<=요)\s+(?=\S)",text)):
        if re.search(r"\d{2,}[- ]\d{2,}|\d[\d,]*\s*원|(?:님|선생|원장)\s*[:：]",part):continue
        if _SENSITIVE.search(part) or _REFERENCE.search(part) or _PRIVATE.search(part):continue
        part=re.sub(r"\[아이\](?:이?는|이가|가|와|의|도|이)?", "",part)
        part=re.sub(r"[^가-힣A-Za-z0-9 .,·/:()~%+-]"," ",part)
        part=" ".join(part.split()).strip("-~.,: ")
        if len(part)<3 or re.fullmatch(r"[0-9.,: ]+",part):continue
        if _GREETING.search(part) and not (_ACTION.search(part) or _DATE.search(part) or _PRIORITY.search(part)):continue
        if re.fullmatch(r"(?:확인|참고)\s*(?:부탁드립니다|바랍니다|해주세요|해 주세요)",part):continue
        part=re.sub(r"(?:을|를)?\s*(?:보내드립니다|전달드립니다|안내드립니다|부탁드립니다|부탁드려요|해주시기 바랍니다|해 주시기 바랍니다)$","",part)
        part=re.sub(r"(?:해|하여)\s*주시면\s*감사하겠습니다$","",part)
        part=re.sub(r"^확인\s*부탁드리며[, ]*","",part).strip()
        if len(part)<2:continue
        score=4*bool(_ACTION.search(part))+3*bool(_DATE.search(part))+2*bool(_PRIORITY.search(part))
        choices.append((-score,idx,part))
    if not choices:return ""
    best=sorted(choices)[:2]
    if len(best)>1 and (best[1][0]==0 or best[1][2] in best[0][2]):best.pop()
    line=" · ".join(row[2] for row in sorted(best,key=lambda row:row[1]))
    if len(line)>26:
        line=best[0][2]
        if len(line)>26:
            # Never truncate a date, negation or instruction into a different meaning.
            label=local_label(entry)
            topics=re.findall(r"생일잔치|체험학습|방학|방과후|현장학습|견학|체육대회|운동회|발표회|등원|하원|급식|방과 후|소풍|준비물|교재비|수강료|신청|제출|납부|휴원|행사|환경|독서|미술|체육|음악|공연|안전교육|영어|숲놀이|요리|놀이터|과학|겨울|여름|동화|놀이|블록",line)
            line=" · ".join(dict.fromkeys(topics))[:24].strip(" ·") or label
    return line

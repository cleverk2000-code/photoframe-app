"""Validate private CSRF-protected submissions of public curator content."""
import hashlib
import json
import re

from chicago import CATALOG, archive
from commons_art import media_url
from control import DAILY_WORD_COUNT, slots_today
from focal import subject_box
from sources import Sources


def brief(value, limit):
    if (not isinstance(value,str) or not 1<=len(value)<=limit or
        re.search(r"[<>\x00-\x1f\x7f]",value) or not value.strip()):
        raise ValueError("명화 설명의 형식이나 길이를 확인하세요.")
    return ' '.join(value.split())


def decode_words(data):
    if not isinstance(data,list) or len(data)!=DAILY_WORD_COUNT:
        raise ValueError("영어 단어 네 개가 필요합니다.")
    words=[]
    used=set()
    for item in data:
        if not isinstance(item,dict) or set(item)!={"word","definition"}:
            raise ValueError("단어와 영어 설명을 확인하세요.")
        word,definition=item["word"],item["definition"]
        if (not isinstance(word,str) or not re.fullmatch(r"[a-z]{2,24}",word) or word in used or
            not isinstance(definition,str) or not re.fullmatch(r"[A-Za-z .',-]{3,74}",definition) or
            not definition.strip()):
            raise ValueError("서로 다른 영어 단어 네 개와 짧은 설명이 필요합니다.")
        used.add(word)
        words.append({"word":word,"definition":" ".join(definition.split())})
    return words


def decode_art(data,target,schedule,public_rows=()):
    count=len(slots_today(target,schedule))
    if not isinstance(data,list) or not count<=len(data)<=max(len(CATALOG),len(public_rows)):
        raise ValueError("실제 시간대를 채울 서로 다른 공개 작품이 필요합니다.")
    known={x['id']:x for x in archive(target.date(), Sources()._art_item)}
    known.update({r["id"]:r for r in public_rows if media_url(r.get("image_url"))})
    works=[]
    seen=set()
    for item in data:
        if (not isinstance(item,dict) or not {"id","description_ko","description_en"}<=set(item) or
            set(item)-{"id","description_ko","description_en","subject_box","title_side","caption_side","protected_boxes"}):
            raise ValueError("허용된 명화 ID와 한영 설명을 확인하세요.")
        ident=item["id"]
        if not isinstance(ident,str) or ident not in known or ident in seen:
            raise ValueError("허용된 시카고 미술관 작품만 한 번씩 넣을 수 있습니다.")
        seen.add(ident)
        work=dict(known[ident],description_ko=brief(item["description_ko"],230),
                  description_en=brief(item["description_en"],270),reason="GPT 선정 · 시카고 미술관")
        if not re.search(r"[가-힣]",work["description_ko"]) or not re.search(r"[A-Za-z]",work["description_en"]):
            raise ValueError("한국어와 영어 설명을 각각 입력하세요.")
        if item.get("subject_box") is not None:
            region=subject_box(item["subject_box"])
            if region is None:
                raise ValueError("주 장면 범위는 0~1의 올바른 네 좌표여야 합니다.")
            work["subject_box"]=list(region)
        for key in ("title_side", "caption_side"):
            if key in item:
                if item[key] not in ("left", "right"):
                    raise ValueError("제목과 해설 위치는 각각 왼쪽 또는 오른쪽이어야 합니다.")
                work[key] = item[key]
        if "protected_boxes" in item:
            boxes = item["protected_boxes"]
            if not isinstance(boxes,list) or len(boxes)>8 or any(subject_box(x) is None for x in boxes):
                raise ValueError("피사체 보호 범위는 올바른 0~1 좌표 상자 8개 이하여야 합니다.")
            work["protected_boxes"] = [list(subject_box(x)) for x in boxes]
        works.append(work)
    return works,count


def import_bundle(payload,today,target,schedule,*,stage=False,providers=None,public_rows=()):
    allowed={"date","words","artworks"}|({"art_date"} if stage else set())
    if not isinstance(payload,dict) or set(payload)-allowed or payload.get("date")!=today.date().isoformat():
        raise ValueError("한국 시간 오늘 날짜와 허용된 입력만 사용할 수 있습니다.")
    if stage and payload.get("art_date")!=target.date().isoformat():
        raise ValueError("명화 자동 준비 날짜는 한국 시간 내일이어야 합니다.")
    if not stage and not {"words","artworks"}<=set(payload):
        raise ValueError("단어와 명화를 함께 넣어주세요.")
    if stage and not ({"words","artworks"} & set(payload)):
        raise ValueError("단어 또는 명화가 필요합니다.")
    fields={}
    if "words" in payload:
        if stage and providers["words"]!="gpt":raise ValueError("단어 GPT 선정을 켜야 합니다.")
        fields["words"]=decode_words(payload["words"])
    if "artworks" in payload:
        if stage and providers["art"]!="gpt":raise ValueError("명화 GPT 선정을 켜야 합니다.")
        fields["artworks"],fields["slots"]=decode_art(payload["artworks"],target,schedule,public_rows)
    fields.update(date=today.date().isoformat(),art_date=target.date().isoformat())
    stamp=json.dumps(fields,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()
    fields["fingerprint"]=hashlib.sha256(stamp).hexdigest()
    return fields

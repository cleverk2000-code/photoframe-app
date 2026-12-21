"""Verified, independently published public-domain Chicago artwork copies."""
from datetime import date, timedelta
from hashlib import sha256
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import random
import re
import time
from urllib.parse import quote, unquote, urlencode, urlsplit, urlunsplit

from PIL import Image, ImageOps

INDEX = 'https://commons.wikimedia.org/wiki/Paintings_in_the_Art_Institute_of_Chicago'
API = 'https://commons.wikimedia.org/w/api.php?'
WANTED = 18
MAX_SCAN = 56
MAX_IMAGE = 6_500_000
MAX_PIXELS = 16_000_000
AGENT = 'PhotoFrame-HA/0.1.29 (https://github.com/cleverk2000-code/photoframe-app)'


class RatePause(RuntimeError):
    pass


def media_url(value, *, strip_query=False):
    try:
        if not isinstance(value, str) or len(value) > 900:
            return None
        u = urlsplit(value)
        if (u.scheme != 'https' or u.netloc != 'upload.wikimedia.org' or u.fragment
                or (u.query and not strip_query)):
            return None
        match = re.fullmatch(r'/wikipedia/commons/([a-f0-9])/([a-f0-9]{2})/([^/]+\.jpe?g)', u.path, re.I)
        if not match or not match[2].startswith(match[1]):
            return None
        filename = unquote(match[3])
        if not re.fullmatch(r"[^/\\?#%\x00-\x1f\x7f]+\.jpe?g", filename, re.I):
            return None
        return urlunsplit((u.scheme, u.netloc, u.path, '', ''))
    except ValueError:
        return None


class Rows(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = {}
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row, self.cell = [], None
        elif tag == 'td' and self.row is not None:
            self.cell = [[], []]
            self.row.append(self.cell)
        elif tag == 'a' and self.cell is not None:
            self.cell[1].append(dict(attrs).get('href') or '')

    def handle_data(self, data):
        if self.cell is not None:
            self.cell[0].append(data)

    def handle_endtag(self, tag):
        if tag == 'td':
            self.cell = None
        if tag != 'tr' or self.row is None:
            return
        row, self.row, self.cell = self.row, None, None
        if len(row) != 6:
            return
        ids = [m[1] for path in row[5][1]
               if (m := re.fullmatch(r'https://www\.artic\.edu/artworks/([1-9][0-9]{0,8})', path))]
        files = [unquote(path[6:]).replace('_', ' ') for path in row[2][1]
                 if path.startswith('/wiki/File:')]
        # Only museum-labelled digital reproductions, not gallery snapshots.
        if len(ids) != 1 or len(files) != 1 or not re.fullmatch(
            r'File:[^/\\|#?\x00-\x1f]{0,220}Art Institute of Chicago[^/\\|#?\x00-\x1f]{0,20}\.jpe?g',
            files[0], re.I
        ):
            return
        def label(i, n):
            return ' '.join(''.join(row[i][0]).split())[:n]
        title, artist, year = label(0,180), label(1,160), label(3,48)
        if not title or title == 'No/unknown value':
            return
        self.rows.setdefault(ids[0], dict(id=ids[0], title=title,
            artist=artist if artist != 'No/unknown value' else '', year=year if year != 'No/unknown value' else '',
            file=files[0], source_url='https://www.artic.edu/artworks/'+ids[0]))


def info_url(rows):
    return API + urlencode(dict(action='query', format='json', formatversion=2, prop='imageinfo',
        iiprop='url|mime|size|extmetadata', iiextmetadatafilter='LicenseShortName|Copyrighted|AttributionRequired',
        titles='|'.join(row['file'] for row in rows), maxlag=5))


def open_reproduction(row, info):
    if not isinstance(info,dict) or info.get('mime')!='image/jpeg':
        return None
    fields=info.get('extmetadata') or {}
    if not isinstance(fields,dict):
        return None
    def field(name):
        value=fields.get(name,{})
        return value.get('value') if isinstance(value,dict) else None
    if (field('LicenseShortName') not in ('CC0', 'CC0 1.0', 'Public domain', 'PDM', 'Public Domain')
        or field('Copyrighted') not in (None,'False','false')
        or field('AttributionRequired') not in (None,'False','false')):
        return None
    size,w,h=[info.get(x) for x in ('size','width','height')]
    if (not all(type(v) is int and v>0 for v in (size,w,h)) or size>MAX_IMAGE
            or w*h>MAX_PIXELS or w<800 or h<480 or not .55<=w/h<=3.5):
        return None
    url=media_url(info.get('url'),strip_query=True)
    if not url or unquote(urlsplit(url).path.rsplit('/',1)[1]).replace('_',' ') != row['file'][5:]:
        return None
    return dict(row,image_url=url, license=field('LicenseShortName'),
                commons_page='https://commons.wikimedia.org/wiki/'+quote(row['file'].replace(' ','_'),safe=':'))


def encode_jpeg(raw):
    with Image.open(BytesIO(raw)) as im:
        if im.format!='JPEG' or im.width*im.height>MAX_PIXELS or im.width<800 or im.height<480:
            raise ValueError('invalid painting dimensions')
        im.draft('RGB',(1450,1000))
        image=ImageOps.exif_transpose(im).convert('RGB')
        image.thumbnail((1650,1400), Image.Resampling.LANCZOS)
        out=BytesIO()
        image.save(out,'JPEG',quality=90,optimize=True)
        return out.getvalue()


def write_atomic(path,data):
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_bytes(data)
    os.replace(tmp,path)


class CommonsArt:
    def __init__(self, path):
        self.path=Path(path)/'commons-art'

    def _json(self,name,default):
        try:
            return json.loads((self.path/name).read_text())
        except (OSError,ValueError):
            return default

    def _key(self,day):
        return date.fromisoformat(str(day)).isoformat()

    def cached(self, day):
        return self._json(self._key(day)+'.json',{})

    def _img(self,url):
        return self.path/(sha256(url.encode()).hexdigest()+'.jpg')

    def image(self,item):
        url=media_url(item.get('image_url'))
        if not url:
            return None
        try:
            return self._img(url).read_bytes()
        except OSError:
            return None

    def prepare(self, day, get, *, blocked_ids=(), delay=time.sleep):
        key=self._key(day)
        current=self.cached(key)
        if len(current.get('rows',[]))>=WANTED:
            return current
        self.path.mkdir(parents=True,exist_ok=True)
        if self._json('rate.json',{}).get('until',0)>time.time():
            return dict(current,reason='rate_paused')
        def request(url,**kw):
            diagnostic={}
            try:
                return get(url,diagnostic=diagnostic,user_agent=AGENT,**kw)
            except (OSError,RuntimeError) as error:
                if diagnostic.get('http_status')==429 or getattr(error,'status',None)==429:
                    retry=diagnostic.get('retry_after','')
                    try:
                        wait=int(retry) if retry.isdigit() else parsedate_to_datetime(retry).timestamp()-time.time()
                    except (TypeError,ValueError,OverflowError):
                        wait=900
                    write_atomic(self.path/'rate.json',json.dumps(dict(until=time.time()+max(60,wait))).encode())
                    raise RatePause() from None
                raise
        index=self._json('index.json',{})
        catalog=index.get('rows',[])
        if not catalog or time.time()-index.get('at',0)>86400*5:
            try:
                raw=request(INDEX,raw=True,cap=6_000_000,timeout=12)
                parser=Rows()
                parser.feed(raw.decode('utf-8'))
                if len(parser.rows)<40:
                    raise ValueError('short catalog')
                catalog=list(parser.rows.values())
                write_atomic(self.path/'index.json',json.dumps(dict(at=time.time(),rows=catalog),ensure_ascii=False).encode())
            except (RuntimeError,OSError,ValueError):
                if not catalog:
                    return dict(source='commons',pool=0,rows=[],reason='index_unavailable')
        # Different target dates draw independently; never excludes any past day's selections.
        candidates=[r for r in catalog if r['id'] not in blocked_ids]
        random.Random('Chicago Commons v1 '+key).shuffle(candidates)
        ready={row['id']:row for row in current.get('rows',[]) if self.image(row)}
        started=time.monotonic()
        sampled=0
        limited=False
        for offset in range(0,min(MAX_SCAN,len(candidates)),14):
            group=[row for row in candidates[offset:offset+14] if row['id'] not in ready]
            if not group:
                continue
            try:
                out=request(info_url(group),timeout=10,cap=900_000)
                files={page.get('title'):page['imageinfo'][0] for page in out.get('query',{}).get('pages',[])
                       if page.get('imagerepository')=='local' and page.get('imageinfo')}
            except RatePause:
                limited=True
                break
            except (RuntimeError,OSError,ValueError,AttributeError,KeyError,TypeError):
                break
            sampled+=len(group)
            for row in group:
                candidate=open_reproduction(row,files.get(row['file']))
                if not candidate:
                    continue
                try:
                    if not self.image(candidate):
                        delay(1.5)
                        raw=request(candidate['image_url'],raw=True,cap=MAX_IMAGE,timeout=6)
                        write_atomic(self._img(candidate['image_url']),encode_jpeg(raw))
                    ready[row['id']]=candidate
                except RatePause:
                    limited=True
                    break
                except (RuntimeError,OSError,ValueError,Image.DecompressionBombError):
                    pass
                if len(ready)>=WANTED or time.monotonic()-started>155:
                    break
            if limited or len(ready)>=WANTED or time.monotonic()-started>155:
                break
            delay(.5)
        result=dict(source='commons',pool=len(candidates),sampled=sampled,rows=list(ready.values()))
        if limited:result['reason']='rate_paused'
        if len(ready)>=len(current.get('rows',[])) and (ready or limited):
            write_atomic(self.path/(key+'.json'),json.dumps(result,ensure_ascii=False).encode())
        if len(ready)>=WANTED:
            cutoff=(date.fromisoformat(key)-timedelta(days=7)).isoformat()
            keep=set()
            for path in self.path.glob('????-??-??.json'):
                if path.stem<cutoff:
                    path.unlink(missing_ok=True)
                else:
                    keep.update(self._img(row["image_url"]).name for row in self.cached(path.stem).get("rows",[]) if media_url(row.get("image_url")))
            for path in self.path.glob('*.jpg'):
                if path.name not in keep and time.time()-path.stat().st_mtime>86400*7:
                    path.unlink(missing_ok=True)
        return result

from datetime import datetime
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
from urllib.parse import parse_qs,urlsplit
from PIL import Image

from commons_art import CommonsArt, Rows, media_url, open_reproduction, INDEX
from main import App
from render import render_art


class CommonsIntake(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a=CommonsArt(self.tmp.name)
        self.now=datetime(2026,12,21,17,0,tzinfo=ZoneInfo('Asia/Seoul'))
        out=io.BytesIO()
        Image.new('RGB',(1000,700),(80,70,55)).save(out,'JPEG')
        self.jpg=out.getvalue()

    @staticmethod
    def row(i):
        return f'<tr><td>Landscape {i}</td><td>Test Artist</td><td><a href="/wiki/File:Art_Institute_of_Chicago_{i}.jpg">Art</a></td><td>1890</td><td>1.{i}</td><td><a href="https://www.artic.edu/artworks/{i}">{i}</a></td></tr>'

    @staticmethod
    def info(title,license='CC0'):
        return dict(url='https://upload.wikimedia.org/wikipedia/commons/a/ab/'+title[5:].replace(' ','_')+'?utm_source=test',
            mime='image/jpeg',size=10000,width=1000,height=700,
            extmetadata={'LicenseShortName':{'value':license},'Copyrighted':{'value':'False'}})

    def getter(self,url,**kw):
        if url==INDEX:
            return ('<table>'+''.join(self.row(i) for i in range(100,220))+'</table>').encode()
        if url.startswith('https://commons.wikimedia.org/w/api.php?'):
            titles=parse_qs(urlsplit(url).query)['titles'][0].split('|')
            return {'query':{'pages':[dict(title=t,imagerepository='local',imageinfo=[self.info(t)]) for t in titles]}}
        self.assertIsNotNone(media_url(url))
        return self.jpg

    def test_two_days_stable_random_and_decode(self):
        x=self.a.prepare('2026-12-21',self.getter,delay=lambda _:None)
        y=self.a.prepare('2026-12-22',self.getter,delay=lambda _:None)
        self.assertEqual([x['pool'],len(x['rows']),len(y['rows'])],[120,18,18])
        self.assertEqual(len({r['id'] for r in x['rows']}),18)
        self.assertNotEqual(x['rows'],y['rows'])
        self.assertEqual(x,self.a.prepare('2026-12-21',lambda *_:self.fail(),delay=lambda _:None))
        app=App(self.tmp.name)
        target=self.now.date().isoformat()
        next_day='2026-12-22'
        policy=app.curation_policy(self.now)
        self.assertEqual(policy['candidate_source'],'wikimedia_commons')
        self.assertEqual(policy['candidates_verified'],18)
        works=[dict(id=r['id'],description_ko='고요한 풍경입니다.',description_en='A quiet landscape.') for r in y['rows'][:policy['slots']]]
        with patch.object(app,'local_now',return_value=self.now):
            app.save_curation(dict(date=target,art_date=next_day,artworks=works),True)
        staged=app.curation['stage']['artworks']
        px=app.source.art_image(staged[0])
        self.assertEqual(px,self.a.image(staged[0]))
        self.assertTrue(px and px.startswith(b'\xff\xd8'))
        with Image.open(io.BytesIO(render_art(px,staged[0],app.cfg))) as im:
            self.assertEqual(im.size,(800,480))
        self.assertNotIn('artworks',app.cache)
        self.assertNotIn('published_mode',app.state)

    def test_rejects_missing_license_and_arbitrary_hosts(self):
        p=Rows();p.feed(self.row(123))
        row=p.rows['123'];title=row['file']
        self.assertIsNone(open_reproduction(row,self.info(title,'CC BY-SA 4.0')))
        self.assertIsNone(open_reproduction(row,dict(self.info(title),url='https://upload.wikimedia.org.evil.example/file.jpg')))
        self.assertIsNone(open_reproduction(row,dict(self.info(title),width=20_000)))
        self.assertIsNone(media_url('https://upload.wikimedia.org/wikipedia/commons/a/ab/name%2Fbad.jpg'))
        self.assertIsNone(media_url('https://upload.wikimedia.org/wikipedia/commons/a/ab/test.jpg?x=1'))
        with self.assertRaises(ValueError):
            self.a.cached('../other')

    def test_rate_limit_stops_requests_and_respects_retry_after(self):
        attempts=[]
        def fake(url,**kw):
            attempts.append(url)
            if media_url(url):
                kw['diagnostic'].update(http_status=429,retry_after='600')
                raise RuntimeError('429')
            return self.getter(url,**kw)
        first=self.a.prepare('2026-12-22',fake,delay=lambda _:None)
        self.assertEqual(first.get('reason'),'rate_paused')
        self.assertEqual(len(attempts),3)
        self.a.prepare('2026-12-23',fake,delay=lambda _:None)
        self.assertEqual(len(attempts),3)

    def test_fallback_is_explicit_when_unavailable(self):
        app=App(self.tmp.name)
        cur=app.curation_policy(self.now)
        self.assertEqual(cur['candidate_source'],'embedded')
        self.assertEqual(len(cur['candidate_ids']),16)
        self.assertEqual(cur['candidate_artworks'],[])

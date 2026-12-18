import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'photoframe_app'/'src'))
from focal import subject_box
from sources import KST, Sources, SourceError

NOW=dt.datetime(2026,12,16,10,tzinfo=KST)
class DataTests(unittest.TestCase):
    def test_weather_wrap_and_korea_time(self):
        s=Sources()
        def fake(path,body):
            if body['type']=='daily':
                rows=[dict(datetime='2026-12-15T15:00:00Z',condition='sunny',temperature=7,templow=-3)]
            else:
                rows=[dict(datetime='2026-12-16T00:00:00Z',condition='rainy',temperature=2,precipitation_probability=50),
                      dict(datetime='2026-12-16T06:00:00Z',condition='sunny',temperature=6,precipitation_probability=0)]
            return {'service_response':{'weather.home':{'forecast':rows}}}
        s._ha=fake
        with patch('sources._now',return_value=NOW):
            weather=s.weather('weather.home')
        self.assertEqual((weather['am']['temp'],weather['pm']['rain'],weather['high']), (2,0,7))
        self.assertEqual(weather['days'][0]['date'],'2026-12-16')

    def test_kids_retains_right_notice_and_exact_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def add(at,**obj):
                p=root/at
                p.mkdir(parents=True)
                (p/'meta.json').write_text(json.dumps(obj))
            add('children/1/reports/100',date_written='2026-12-16',center=30,cls=40,
                content='그림책을 읽었어요.\n12월 17일 물통을 챙겨 주세요.')
            add('centers/30/notices/150',date_written='2026-12-16',cls=40,content='금요일 행사를 안내합니다.')
            add('centers/30/notices/151',date_written='2026-12-16',cls=99,content='다른 반 행사 안내')
            add('centers/30/notices/152',date_written='2026-12-16',content='범위 모르는 행사 안내')
            with patch('sources._now',return_value=NOW):
                row=Sources().kids(tmp,{'1':'아이'}, {'token':'never-sent'},True)[0]
            self.assertEqual(row['due'],'2026-12-17')
            self.assertEqual(row['notice'],'금요일 행사를 안내합니다.')
            self.assertIn('그림책 읽기',row['report'])

    def test_opt_in_uses_only_fixed_labels_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'children/12345/reports/100'
            p.mkdir(parents=True)
            (p/'meta.json').write_text(json.dumps(
                {'content':'그림책 읽기. 비공개이름과 건강기록 010-9090-1234', 'date_written':'2026-12-16'}))
            s=Sources()
            with patch.object(s,'_cloud_json',return_value=['건강기록','그림책 읽기']) as cloud:
                first=s.kids(tmp,{'12345':'비공개이름'},{'token':'fake'},True)
                second=s.kids(tmp,{'12345':'비공개이름'},{'token':'fake'},True)
                self.assertEqual(first,second)
                self.assertEqual(cloud.call_count,1)
                prompt=cloud.call_args.args[1]
                for secret in ('12345','비공개이름','건강기록','010-9090-1234','2026-12-16'):
                    self.assertNotIn(secret,prompt)
                self.assertNotIn('건강기록',first[0]['report'])
                self.assertIn('그림책 읽기',first[0]['report'])

    def test_external_and_fallback_art(self):
        s=Sources()
        item=s._art_item(dict(id=28560,title='The Bedroom',artist_title='Van Gogh',date_display='1889',
              image_id='a'*32,is_public_domain=True,description='<p>An illustrated room.</p>'))
        with self.assertRaises(SourceError):
            s.art_image({'image_url':item['image_url'].replace('www.artic.edu','www.artic.edu.evil.net')})
        with patch.object(s,'_get',return_value=b'\xff\xd8\xfftest'):
            self.assertEqual(s.art_image(item),b'\xff\xd8\xfftest')
        self.assertEqual(s.art_select([item],1,{},[])[0]['description_en'],'An illustrated room.')
        with patch.object(s,'_art_sheet',return_value=(b'sheet',[item])), patch.object(s,'_cloud_json',return_value=[{'id':'not-present'},{'id':'28560','description_ko':'방을 그린 그림입니다.'}]) as cloud:
            self.assertEqual(s.art_select([item],1,{'token':'fake'},[])[0]['description_ko'],'방을 그린 그림입니다.')
            prompt=cloud.call_args.args[1]
            self.assertEqual(prompt[1]['image_url']['url'],'data:image/jpeg;base64,c2hlZXQ=')
        with patch.object(s,'_art_sheet',return_value=(b'sheet',[item])), patch.object(s,'_cloud_json',return_value=[]):
            self.assertEqual(s.art_select([item],1,{'token':'fake'},[]),[])

    def test_subject_box_response_is_validated_and_bound_to_image(self):
        s=Sources()
        def item(ident):
            return s._art_item(dict(id=ident,title='A painting',image_id='a'*32,is_public_domain=True))
        displayed=[item(28560),item(20684)]
        box=[0.1,0.2,0.6,0.7]
        picks=[dict(id='not_displayed',subject_box=box),dict(id='28560',subject_box=box),
               dict(id='20684',subject_box=[False,0,1,1])]
        with patch.object(s,'_art_sheet',return_value=(b'sheet',displayed)), patch.object(s,'_cloud_json',return_value=picks) as cloud:
            result=s.art_select(displayed,2,{'token':'fake'},[])
            self.assertEqual(cloud.call_count,1)
            self.assertIn('PAINTING ITSELF',cloud.call_args.args[1][0]['text'])
        with patch.object(s,'_art_sheet',return_value=(b'sheet',displayed)), patch.object(s,'_cloud_json',return_value=picks) as cloud:
            disabled=s.art_select(displayed,2,{'token':'fake'},[],ai_crop=False)
            self.assertEqual(cloud.call_count,1)
            self.assertNotIn('subject_box',cloud.call_args.args[1][0]['text'])
            self.assertTrue(all('subject_box' not in item for item in disabled))
        self.assertEqual(result[0]['subject_box'],box)
        self.assertNotIn('subject_box',result[1])
        self.assertNotIn('subject_box',displayed[0])
        self.assertNotIn('subject_box',s.art_select(displayed,1,{},[])[0])
        for bad in ([0, 0, 1, 2],[0, 0, float('inf'), 1],[0, '.2', 1, 1],
                    [.1, .2, .1, .6],[.2, .3, .1, .6],{'left':0},None):
            self.assertIsNone(subject_box(bad))

    def test_contact_sheet_bounded_and_labeled(self):
        import io
        from PIL import Image
        thumb=io.BytesIO()
        Image.new('RGB',(256,128),'red').save(thumb,'JPEG')
        s=Sources()
        item=s._art_item(dict(id=28560,title='The Bedroom',artist_title='Van Gogh',date_display='1889',
              image_id='a'*32,is_public_domain=True,description='<p>An illustrated room.</p>'))
        with patch.object(s,'_get',return_value=thumb.getvalue()) as fetch:
            sheet, displayed=s._art_sheet([item]*17)
        self.assertEqual(len(displayed),12)
        self.assertEqual(fetch.call_count,12)
        self.assertIn('/256,/',fetch.call_args.args[0])
        with Image.open(io.BytesIO(sheet)) as image:
            self.assertEqual(image.size,(800,510))

    def test_words_unique_and_review(self):
        s=Sources()
        rows=s.words(7,3.2,{},[{'word':'shelter','definition':'a safe place'}],False)
        self.assertEqual(len({x['word'] for x in rows}),4)
        self.assertEqual(rows[-1]['word'],'shelter')

    def test_paths_and_credentials_never_disclosed(self):
        with self.assertRaises(SourceError) as e:
            Sources().cloud_test({'account_id':'fake','token':'fake-secret'})
        self.assertNotIn('fake-secret',str(e.exception))
        with self.assertRaises(SourceError):
            Sources().press_sync('switch.anything')

if __name__=='__main__': unittest.main()

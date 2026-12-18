"""Regress the blank museum view and active night-time delivery path without sending data."""
import datetime as dt
from io import BytesIO
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from PIL import Image
from chicago import CATALOG, local_image
from main import App, launch
from render import INFO_PALETTE,native_art_png,render_art
from control import DEFAULT
from sources import Sources,SourceError

TZ=ZoneInfo("Asia/Seoul")
def clock(day,hour):return dt.datetime(2026,12,day,hour,47,tzinfo=TZ)
def denied(req,*args,**kwargs):
    raise HTTPError(req.full_url,403,"forbidden",{},None)


class ChicagoTest(unittest.TestCase):
    def test_real_bundle_verified_offline_native_e6(self):
        source=Sources()
        with patch.object(source._opener,'open',side_effect=denied) as call:
            candidates=source.art_candidates(22)
            self.assertEqual((source.art_status["search"],source.art_status["batch"]),(403,403))
            self.assertEqual(len(candidates),16)
            self.assertEqual(len(CATALOG),len(candidates))
            images=set()
            for item in candidates:
                raw=source.art_image(item)
                self.assertTrue(item['description_ko'] and item['description_en'])
                self.assertTrue(item['source_url'].startswith('https://www.artic.edu/artworks/'))
                with Image.open(BytesIO(raw)) as pic:
                    pic.load()
                    self.assertGreaterEqual(pic.width,500)
                png=native_art_png(render_art(raw,item,DEFAULT))
                with Image.open(BytesIO(png)) as pic:
                    self.assertEqual(pic.size,(800,480))
                    self.assertTrue({col for _,col in pic.convert('RGB').getcolors()} <= set(INFO_PALETTE))
                images.add(png)
            self.assertEqual(len(images),16)
            self.assertEqual(call.call_count,2)
            self.assertIsNone(local_image({'id':'../etc/passwd','image_url':'no'}))

    def test_daily_and_manual_ingress_in_quiet_or_info_no_publish(self):
        for hour,day,count in [(23,16,9),(0,17,9),(19,19,10)]:
            with self.subTest(hour=hour), TemporaryDirectory() as folder, patch.dict(os.environ,{"PHOTOFRAME_DEV":"1"}):
                app=App(folder)
                now=clock(day,hour)
                app.local_now=lambda:now
                app.cache['art_attempt']=now.timestamp()-1 # previous single-art version
                with patch('sources._now',return_value=now),patch.object(app.source._opener,'open',side_effect=denied):
                    app.tick()
                    initial=app.snapshot()
                    self.assertEqual(initial['mode'],'info')
                    self.assertEqual(len(initial['slot_times']),count)
                    self.assertEqual(len({x['id'] for x in initial['artwork']}),count)
                    server=launch(app,"127.0.0.1",0,False)
                    base=f"http://127.0.0.1:{server.server_port}/api/"
                    try:
                        with urlopen(Request(base+'art',data=b'{}',headers={
                            "Content-Type":"application/json","X-PhotoFrame-Request":initial['session']})) as resp:
                            self.assertIn(resp.status,[200,202])
                        with patch.object(app,'draw') as draw,patch.object(app.seeed,'offer') as offer,patch.object(app,'sync') as sync:
                            app.tick()
                            draw.assert_not_called();offer.assert_not_called();sync.assert_not_called()
                        with urlopen(base+'state') as resp: final=json.load(resp)
                        self.assertEqual(len({x['id'] for x in final['artwork']}),count)
                        self.assertNotEqual(initial['artwork'],final['artwork'])
                        self.assertEqual(initial['published_at'],final['published_at'])
                        self.assertEqual(initial['published_mode'],final['published_mode'])
                        self.assertEqual(initial["settings"]["schedule"],final["settings"]["schedule"])
                        self.assertEqual(final["art_day"],now.date().isoformat())
                    finally:
                        server.shutdown();server.server_close()

    def test_aic_primary_and_iiif_fallback_match(self):
        s=Sources()
        with patch.object(s,'_get',return_value={'data':list(CATALOG.values())}) as req:
            records=s.art_candidates(22)
            self.assertTrue(all(call.args[0].startswith('https://api.artic.edu/') for call in req.call_args_list))
            self.assertEqual(s.art_status["live"],16)
        with patch.object(s._opener,'open',side_effect=denied):
            self.assertEqual(s.art_image(records[0]),local_image(records[0]))
            self.assertEqual(s.art_status["iiif"],403)
        with self.assertRaises(SourceError):
            s.art_image(dict(records[0],image_url='https://www.artic.edu.evil.example/foo'))

    def test_rotation_and_model_rejections(self):
        s=Sources()
        with patch.object(s._opener,'open',side_effect=denied),patch('sources._now',return_value=clock(16,23)):
            first=s.art_candidates(22)
        with patch.object(s._opener,'open',side_effect=denied),patch('sources._now',return_value=clock(17,0)):
            second=s.art_candidates(22)
        self.assertNotEqual(first[0]['id'],second[0]['id'])
        with patch.object(s,'_cloud_json',return_value=[]) as ai:
            picked=s.art_select(first,10,{'token':'test'},[])
            self.assertEqual(len(set(x['id'] for x in picked)),10)
            self.assertFalse(set(x['id'] for x in first[:6]) & set(x['id'] for x in picked))
            ai.assert_called_once()
        with patch.object(s,'_cloud_json') as ai:
            s.art_select(first,10,{},[])
            ai.assert_not_called()

    def test_art_cloud_telemetry_is_counts_only(self):
        s=Sources()
        with patch.object(s._opener,'open',side_effect=denied):
            records=s.art_candidates(22)
        cloud={'account_id':'f'*32,'token':'not-a-real-credential'}
        reply=[{'id':records[0]['id'],'description_ko':'하늘빛이 예뻐요.',
                'subject_box':[.1,.2,.7,.8]}]
        with patch.object(s,'_get',return_value={'choices':[{'message':{'content':json.dumps(reply)}}]}) as send:
            selection=s.art_select(records,9,cloud,[])
            send.assert_called_once()
        self.assertEqual(len(selection),9)
        self.assertTrue(s.art_status['cloud_requested'] and s.art_status['cloud_response'])
        self.assertEqual(s.art_status['cloud_result'],'ok')
        self.assertEqual(s.art_status['cloud_accepted'],1)
        self.assertEqual(s.art_status['cloud_crops'],1)
        for secret in (cloud["account_id"],cloud["token"],reply[0]['description_ko']):
            self.assertNotIn(secret,str(s.art_status))
        s=Sources()
        with patch.object(s._opener,'open',side_effect=denied):
            selection=s.art_select(records,9,cloud,[])
        self.assertEqual(len(selection),9)
        self.assertTrue(s.art_status['cloud_requested'])
        self.assertFalse(s.art_status['cloud_response'])
        self.assertEqual(s.art_status['cloud_result'],403)
        self.assertEqual(s.art_status['cloud_accepted'],0)

    def test_cloud_check_only_fixed_text_never_pushes_or_reveals_keys(self):
        with TemporaryDirectory() as folder:
            app=App(folder)
            app.cloud={'account_id':'f'*32,'token':'nonsecret-fixture'}
            self.assertEqual(app.snapshot()['cloud_test'],'not_run')
            app.queue('cloud_test')
            with patch.object(app.source,'_get',return_value={'result':{'response':'OK'}}) as call, patch.object(app.seeed,'offer') as offer,patch.object(app,'update_content') as update:
                app.tick()
                call.assert_called_once()
                self.assertEqual(call.call_args.kwargs['payload']['messages'],[{'role':'user','content':'Reply with the one English word OK. This is a connectivity test.'}])
                offer.assert_not_called()
                update.assert_not_called()
            status=app.snapshot()
            self.assertEqual(status['cloud_test'],'success')
            self.assertTrue(status['cloud_test_at'])
            self.assertNotIn('nonsecret-fixture',str(status))
            app.queue('cloud_test')
            with patch.object(app.source._opener,'open',side_effect=denied):
                app.tick()
            self.assertEqual(app.snapshot()['cloud_test'],'failed')

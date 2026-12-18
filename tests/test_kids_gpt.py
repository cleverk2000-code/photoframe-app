from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from urllib import error, request
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image
from kids_crypto import make_private, open_sealed, public_key, public_pem, seal
from main import App,launch
from render import _label,render_info

KST=ZoneInfo("Asia/Seoul")
NOW=datetime(2026,12,17,6,30,tzinfo=KST)

def note(folder,kind,ident,body,**meta):
    path=folder/kind/str(ident)
    path.mkdir(parents=True,exist_ok=True)
    (path/"meta.json").write_text(json.dumps(dict(content=body,**meta),ensure_ascii=False),encoding="utf-8")

class KidsGPT(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root=Path(self.folder.name)
        self.archive=root/"archive"
        note(self.archive,"children/123/reports",81,"옛 내용은 제외",date_written="2026-12-15",center=20,cls=25)
        note(self.archive,"children/123/reports",82,"첫아이 그림 활동. 문의 010-2222-3333 https://secret.invalid/test",
             date_written="2026-12-16",center=20,cls=25)
        note(self.archive,"children/456/reports",83,"둘째아이 바깥놀이",date_written="2026-12-16",center=20,cls=26)
        note(self.archive,"centers/20/notices",91,"다른 반 원문",date_written="2026-12-17",cls=99)
        note(self.archive,"centers/20/notices",92,"12월 18일 10시 독서 행사",date_written="2026-12-16",cls=25)
        self.app=App(root/"app")
        self.app.cfg.update(archive=str(self.archive),child_map={"123":"첫아이","456":"둘째아이"})
        self.app.state.update(published_mode="info")
        self.app.frames["panel"]=render_info({"words":[{"word":"distant","definition":"far away"}]},self.app.cfg,NOW)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ,{"PHOTOFRAME_DEV":"1"}).start()
        patch.object(self.app,"local_now",return_value=NOW).start()
        self.server=launch(self.app,"127.0.0.1",0,False)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin=f"http://127.0.0.1:{self.server.server_address[1]}/api/"

    def call(self,route,value=None,csrf=None):
        headers={}
        if value is not None:
            headers["Content-Type"]="application/json"
            if csrf:headers["X-PhotoFrame-Request"]=csrf
        req=request.Request(self.origin+route,headers=headers,data=None if value is None else json.dumps(value).encode())
        with request.urlopen(req,timeout=5) as result:
            body=result.read()
            return json.loads(body) if result.headers.get_content_type()=="application/json" else body

    def test_route_metadata_envelope_exact_approval_and_png(self):
        meta=self.call("kids-digest")
        self.assertEqual(meta["status"],"ready")
        self.assertEqual(meta["pending_count"],3)
        self.assertTrue(meta["has_updates"])
        self.assertIn("submit_key_pem",meta)
        self.assertNotIn("text",meta["entries"][0])
        self.assertNotIn("secret.invalid",str(meta))
        self.assertNotIn("123",meta["entries"][0]["child"])
        with self.assertRaises(error.HTTPError) as e:
            self.call("kids-digest/export",{})
        self.assertEqual(e.exception.code,403)
        private=make_private()
        sealed=self.call("kids-digest/export",dict(public_key_pem=public_pem(private),challenge="1"*32),meta["session"])
        self.assertNotIn("그림 활동",str(sealed))
        opened=open_sealed(private,sealed,"export")
        self.assertEqual(opened["revision"],meta["revision"])
        self.assertEqual({(v["child"],v["kind"]) for v in opened["entries"]},{("1","report"),("1","notice"),("2","report")})
        self.assertNotIn("옛 내용",str(opened))
        self.assertNotIn("다른 반 원문",str(opened))
        self.assertNotIn("010-2222-3333",str(opened))
        self.assertNotIn("첫아이",str(opened))
        by_slot={("1","report"):"그림 활동을 했어요",("1","notice"):"12월 18일 10시 독서 행사",("2","report"):"바깥놀이를 했어요"}
        approved=[dict(key=row["key"],digest=row["digest"],summary=by_slot[(row["child"],row["kind"])]) for row in opened["entries"]]
        payload=dict(envelope=seal(public_key(meta["submit_key_pem"]),dict(revision=meta["revision"],summaries=approved),"submit","2"*32))
        self.assertEqual(self.call("kids-digest",payload,meta["session"])["accepted"],3)
        before=self.call("preview.png")
        with patch.object(self.app.seeed,"offer") as push:
            self.app.tick()
            push.assert_not_called()
        afterward=self.call("preview.png")
        self.assertNotEqual(before,afterward)
        self.assertEqual(Image.open(io.BytesIO(afterward)).size,(800,480))
        state=self.call("state")
        self.assertEqual(state["kids_digest_status"]["approved_shown"],3)
        self.assertEqual(state["mode"],"info")
        self.assertNotIn("다른 반 원문",str(state))
        self.assertEqual(self.call("kids-digest",payload,meta["session"])["status"],"unchanged")
        self.assertFalse(self.call("kids-digest")["has_updates"])

    def test_stale_rejection_and_tampered_ciphertext(self):
        meta=self.call("kids-digest")
        row=meta["entries"][0]
        note(self.archive,"children/123/reports",82,"새로 바뀐 알림",date_written="2026-12-16",center=20,cls=25)
        old=dict(revision=meta["revision"],summaries=[dict(key=row["key"],digest=row["digest"],summary="그림 활동")])
        env=seal(public_key(meta["submit_key_pem"]),old,"submit","0"*32)
        with self.assertRaises(error.HTTPError) as e:
            self.call("kids-digest",{"envelope":env},meta["session"])
        self.assertEqual(e.exception.code,409)
        env["challenge"]="a"*32
        with self.assertRaises(error.HTTPError) as e:
            self.call("kids-digest",{"envelope":env},meta["session"])
        self.assertEqual(e.exception.code,400)
        self.assertFalse(self.app.kids_approved)

class WordBaseline(unittest.TestCase):
    def test_same_line_words_and_definitions_share_font_baseline(self):
        words=[{"word":"glide","definition":"to move smoothly and quietly"},
               {"word":"young","definition":"not old"},
               {"word":"quickly","definition":"with great speed"},
               {"word":"float","definition":"to stay on top of water"}]
        with patch("render._label",wraps=_label) as labels:
            render_info({"words":words},{},NOW)
        lines={call.args[3]:call for call in labels.call_args_list if call.args[3] in
               {part for row in words for part in row.values()}}
        for row in words:
            word,definition=lines[row["word"]],lines[row["definition"]]
            self.assertEqual(word.args[2],definition.args[2])
            self.assertEqual(word.kwargs["anchor"],"ls")
            self.assertEqual(definition.kwargs["anchor"],"ls")
            self.assertEqual(word.args[1],23)
            self.assertEqual(definition.args[1],163)

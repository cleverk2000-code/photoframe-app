import io
import sys
import unittest
from pathlib import Path
from PIL import Image, ImageChops
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"photoframe_app/src"))
from render import render_art, _visible_boxes

class TestPosition(unittest.TestCase):
    def test_render_corners(self):
        asset=io.BytesIO()
        Image.new("RGB",(800,480),(121,141,161)).save(asset,format="PNG")
        def png(row, **settings):
            return Image.open(io.BytesIO(render_art(asset.getvalue(),row,{"dither":False,**settings}))).convert("RGB")
        base=png({})
        quadrants=((0,0,400,240),(400,0,800,240),(0,240,400,480),(400,240,800,480))
        def changed(im):
            return tuple(bool(ImageChops.difference(im.crop(box),base.crop(box)).getbbox()) for box in quadrants)
        row={"id":"14655","title":"Two Sisters","description_en":"A caption to test."}
        self.assertEqual(changed(png(row)),(False,True,True,False))
        self.assertEqual(changed(png(row,gpt_text_position=False)),(False,True,False,True))
        for row,want in [
            ({"protected_boxes":[[.8,.01,.99,.2],[.60,.81,.74,.998]]},(True,False,True,False)),
            ({"protected_boxes":[[.44,.4,.56,.6]],"title_side":"left","caption_side":"left"},(False,True,False,True)),
            ({"title_side":"left","caption_side":"right"},(True,False,False,True))]:
            self.assertEqual(changed(png({"title":"Title","description_en":"A caption.",**row})),want)
    def test_covered_geometry(self):
        self.assertEqual(_visible_boxes([[.25,.25,.75,.75]],(1000,1000),None),[(200,40,600,440)])
        self.assertEqual(_visible_boxes([[.25,.25,.75,.75]],(800,480),None),[(200,120,600,360)])

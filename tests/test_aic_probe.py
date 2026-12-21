from io import BytesIO
import unittest
from PIL import Image
import aic_probe as probe

def catalog():
    return {"pagination":{"total":1937},"data":[
        {"id":i,"artwork_type_title":"Painting","is_public_domain":True,
         "image_id":"00000000-0000-0000-0000-%012x"%i}
         for i in range(1,31)
    ]}
def jpeg():
    b=BytesIO()
    Image.new("RGB",(12,8)).save(b,"JPEG")
    return b.getvalue()
class Restricted(RuntimeError):
    status=403
class TestAicProbe(unittest.TestCase):
    def test_random_sample_and_jpegs(self):
        calls=[]
        def get(url,**kw):
            calls.append((url,kw))
            return catalog() if url==probe.SEARCH else jpeg()
        result=probe._check(get,123,sleep=lambda _:None)
        self.assertEqual((result["candidates"],result["images_ok"]),(30,12))
        self.assertEqual(result["catalog_matches"],1937)
        self.assertEqual(calls[0][1]["payload"]["query"]["function_score"]["random_score"]["seed"],123)
        self.assertTrue(all(url.startswith(probe.IIIF+"/") for url,_ in calls[1:]))
    def test_stops_access_errors(self):
        def get(url,**kw):
            if url==probe.SEARCH:return catalog()
            raise Restricted
        r=probe._check(get,1,sleep=lambda _:None)
        self.assertEqual((r["images_attempted"],r["images_ok"]),(3,0))
        self.assertEqual(r["image_statuses"],{"403":3})
        self.assertEqual(r["stop"],"repeated_access_restriction")
    def test_bad_or_non_public_records_ignored(self):
        doc=catalog()
        doc["data"][0]["is_public_domain"]=False
        doc["data"][1]["image_id"]="https://other.example/image"
        doc["data"][2]["id"]=4
        doc["data"][2]["image_id"]=doc["data"][3]["image_id"]
        r=probe._check(lambda url,**_:doc if url==probe.SEARCH else b'not jpeg',1,sleep=lambda _:None)
        self.assertEqual(r["candidates"],27)
        self.assertEqual(r["images_ok"],0)
        self.assertEqual(r["images_attempted"],12)
    def test_invalid_seed_and_catalog_failure(self):
        with self.assertRaises(ValueError):probe.probe(lambda *a:None,True)
        def fail(*a,**kw):raise Restricted
        r=probe._check(fail,1,sleep=lambda _:None)
        self.assertEqual((r["search_status"],r["images_attempted"]),(403,0))

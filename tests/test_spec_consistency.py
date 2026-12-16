import hashlib
import unittest
from copy import deepcopy
from tests.test_sku_window import Client, PID, sw

class Consistency(unittest.TestCase):
    def pair(self):
        c=Client()
        for doc in [c.online,c.edit]:
            for r in doc["skuList"]:
                a=r["saleAttrs"][0]
                a.update(attrId="100",attrName="颜色",indexId=1,attrValuesSeqNo=1,
                         mappingId="" if doc is c.online else a["attrValues"])
        return c

    def test_same_id_echo(self):
        c=self.pair()
        before=deepcopy(c.online)
        self.assertEqual(sw._facts(c,PID,"11")["count"],2)
        self.assertEqual(c.online,before)

    def test_no_other_drift_allowed(self):
        for change in ({"mappingId":"412"},{"attrValues":"412","mappingId":"412"},
                       {"mappingId":None},{"attrValueAlias":"另一款"},{"attrValuesSeqNo":2}):
            c=self.pair()
            c.edit["skuList"][0]["saleAttrs"][0].update(change)
            with self.assertRaises(ValueError):sw._facts(c,PID,"11")
        c=self.pair()
        c.edit['skuList'][1]['priceInfo']['jdPrice']=111
        with self.assertRaises(ValueError):sw._facts(c,PID,"11")
        c=self.pair()
        c.online['skuList'][0]['saleAttrs'][0].pop('mappingId')
        with self.assertRaises(ValueError):sw._facts(c,PID,"11")

    def test_filename_bound(self):
        from PIL import Image
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for ext in ('jpg','png'):
                p=Path(d)/('spec.'+ext)
                Image.new('RGB',(500,500),'blue').save(p)
                full,blob=sw._asset(str(p))
                self.assertEqual(full,hashlib.sha256(p.read_bytes()).hexdigest())
                self.assertTrue(blob['name'].endswith('.'+ext))
                self.assertLessEqual(len(blob['name'].encode()),64)
                self.assertEqual(blob['buffer'],p.read_bytes())

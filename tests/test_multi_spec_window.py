"""Exercise the full census, individual staging, one save, and read-only recovery."""
from unittest import TestCase
from unittest.mock import patch
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path
from copy import deepcopy
from tests.test_sku_window import Client,ID,PID,ORIG,TARGET
from heideng_merchant import sku_window as sw
from heideng_merchant.safety import read_json

OLD2='jfs/spec/green.jpg'
NEW2='jfs/spec/new2.jpg'


class Changes(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.c=Client()
        self.req=dict(ID,productId=PID,items=[
            dict(skuId='11',expectedCurrent=ORIG,image='orange'),
            dict(skuId='12',expectedCurrent=OLD2,image='green')])
        self.values={'11':ORIG,'12':OLD2}
        self.edits=[]
        self.saves=0
        self.lose=False
        self.shift=False
        p=patch.object(sw,'_asset',side_effect=lambda v:(v*12,{'name':v}))
        p.start()
        self.addCleanup(p.stop)

    @contextmanager
    def show(self,client,pid,category):
        self.assertIs(client,self.c)
        yield self

    def controls(self,sid,key):
        self.assertEqual(key,self.values[sid])

    def inspect_row(self,sid,expected):
        self.controls(sid,expected)
        return str(sid)+str(bool(self.shift and self.edits and sid=='11'))

    def dismiss(self):
        pass

    def stage(self,sid,before,blob):
        self.controls(sid,before)
        self.edits.append(sid)
        self.values[sid]={'11':TARGET,'12':NEW2}[sid]
        return self.values[sid]

    def save(self,sid,key):
        self.controls(sid,key)
        self.saves+=1
        for doc in (self.c.online,self.c.edit):
            for r in doc['material']['ggtImages']:
                r['imageUrl']=self.values[r['uuid']]
        if self.lose:raise TimeoutError()

    def batch(self,mode,fp=None):
        return sw.batch(self.c,self.req,self.root,mode=mode,fingerprint=fp,open_editor=self.show)

    def test_one_save_and_reuse(self):
        plan=self.batch('check')
        self.assertEqual((self.edits,self.saves),([],0))
        result=self.batch('confirm',plan['fingerprint'])
        self.assertEqual(result['status'],'verified')
        self.assertEqual(result['expectedSpecs'],self.values)
        self.assertEqual(self.batch('reconcile')['status'],'verified')
        self.assertEqual((self.edits,self.saves),(['11','12'],1))

    def test_bad_census(self):
        orig=deepcopy(self.req['items'])
        for rows in [orig[:1],orig+orig,orig+[dict(orig[1],skuId='13')],
                     [orig[0],dict(orig[1],keep=True)],[orig[0],dict(orig[1],expectedCurrent=ORIG)]]:
            self.req['items']=rows
            with self.assertRaises(ValueError):self.batch('check')
        self.assertFalse(self.edits)

    def test_known_sibling_preserved(self):
        self.req['items'][1]=dict(skuId='12',expectedCurrent=OLD2,keep=True)
        fp=self.batch('check')['fingerprint']
        self.batch('confirm',fp)
        self.assertEqual(self.edits,['11'])
        self.assertEqual(self.values['12'],OLD2)

    def test_mutated_asset_or_fields(self):
        fp=self.batch('check')['fingerprint']
        self.req['items'][0]['image']='wrong'
        with self.assertRaises(ValueError):self.batch('confirm',fp)
        self.assertFalse(self.edits)
        self.shift=True
        fp=self.batch('check')['fingerprint']
        with self.assertRaises(ValueError):self.batch('confirm',fp)
        self.assertFalse(self.saves)

    def test_unknown_only_reads(self):
        self.lose=True
        fp=self.batch('check')['fingerprint']
        with self.assertRaises(TimeoutError):self.batch('confirm',fp)
        with self.assertRaises(ValueError):self.batch('confirm',fp)
        self.assertEqual(self.batch('reconcile')['status'],'verified')
        self.assertEqual(self.saves,1)

    def test_only_exact_shared_head_eligible(self):
        self.lose=True
        for d in (self.c.online,self.c.edit):
            d['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/head/previous.jpg'
        fp=self.batch('check')['fingerprint']
        with self.assertRaises(TimeoutError):self.batch('confirm',fp)
        for d in (self.c.online,self.c.edit):
            d['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/head/new.jpg'
        r=self.batch('reconcile')
        self.assertTrue(r['restoreFingerprint'])
        self.assertFalse(r['onlineSpecVerified'])
        for d in (self.c.online,self.c.edit):d['skuList'][1]['priceInfo']['jdPrice']=12
        self.assertNotIn('restoreFingerprint',self.batch('reconcile'))

    def test_batch_restores_one_public_slot_only(self):
        from heideng_merchant import spec_preservation as keep
        from types import SimpleNamespace
        import json
        self.c.row=dict(ID,shopName='合成')
        self.c.exe='mock'
        self.c.env={}
        for d in (self.c.online,self.c.edit):
            d['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/head/before.jpg'
        fp=self.batch('check')['fingerprint']
        self.lose=True
        with self.assertRaises(TimeoutError):self.batch('confirm',fp)
        for d in (self.c.online,self.c.edit):
            d['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/head/new.jpg'
        restore=self.batch('reconcile')['restoreFingerprint']
        req=dict(self.req,skuId='11',expectedCurrent=ORIG)
        def apply(argv,**kwargs):
            ops=json.loads(argv[argv.index('--body')+1])['patchOperationList']
            self.assertEqual(len(ops),1)
            element=json.loads(ops[0]['value'])
            self.assertEqual(element['componentCode'],'WareSkuImg')
            self.assertEqual(len(element['value']),1)
            for doc in (self.c.online,self.c.edit):
                doc['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/head/before.jpg'
            return SimpleNamespace(returncode=0,stdout='{"success":true}')
        with patch.object(keep.subprocess,'run',side_effect=apply) as p:
            with self.assertRaises(ValueError):
                keep.restore(self.c,dict(req,items=[]),self.root,self.root/'gallery',restore)
            keep.restore(self.c,req,self.root,self.root/'gallery',restore)
            self.assertEqual(self.batch('reconcile')['status'],'verified')
            self.assertEqual(p.call_count,1)

    def test_interrupted_upload_only_allows_readback(self):
        fp=self.batch('check')['fingerprint']
        with patch.object(self,'stage',side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):self.batch('confirm',fp)
        self.assertEqual(self.batch('reconcile')['status'],'awaiting-readback')
        with self.assertRaises(ValueError):self.batch('confirm',fp)
        self.assertEqual(self.saves,0)

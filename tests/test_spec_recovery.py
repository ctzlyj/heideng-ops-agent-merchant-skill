"""Only synthetic editor and read-back fixtures. No credentials or business calls."""
import json
import unittest
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from tests.test_sku_window import Client, Workbench, PID, ID, ORIG, TARGET
from heideng_merchant import sku_window as sw, spec_preservation as keep, image_evidence as audit


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir=Path(tmp.name)
        self.gallery=self.dir/'gallery'
        self.client=Client()
        self.ui=Workbench(self.client)
        image=self.dir/'asset.png'
        Image.new('RGB',(500,500),'blue').save(image)
        self.req=dict(ID,shopName='合成',productId=PID,skuId='11',expectedCurrent=ORIG,image=str(image))
        self.client.row={**ID,'shopName':'合成'}
        self.client.exe='mock'
        self.client.env={}
        for doc in [self.client.edit,self.client.online]:
            doc['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/original.jpg'
        self.client.profile=ID['profile']

    def work(self,mode,fp=None):
        return sw._operate(self.client,self.req,self.dir,mode=mode,fingerprint=fp,open_editor=self.ui.open)

    def drift(self):
        ticket=self.work('check')['fingerprint']
        save=self.ui.save
        def side_effect(sid,target):
            save(sid,target)
            for doc in [self.client.online,self.client.edit]:
                doc['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/head/new.jpg'
        self.ui.save=side_effect
        return self.work('confirm',ticket)

    def test_restore_is_exact_explicit_and_one_shot(self):
        result=self.drift()
        self.assertFalse(result['onlineSpecVerified'])
        fp=result['restoreFingerprint']
        def apply(argv,**kwargs):
            self.assertEqual(argv[argv.index('--method')+1],'PATCH')
            body=json.loads(argv[argv.index('--body')+1])
            self.assertEqual(len(body['patchOperationList']),1)
            component=json.loads(body['patchOperationList'][0]['value'])
            self.assertEqual(component['componentCode'],'WareSkuImg')
            self.assertEqual(len(component['value']),1)
            attrs={p['key']:p['value'] for p in component['value'][0]['properties']}
            self.assertEqual((attrs['colorId'],attrs['imgUrl'],attrs['orderSort']),
                             ('0000000000','jfs/original.jpg','1'))
            for doc in [self.client.online,self.client.edit]:
                doc['material']['mainImages'][0]['imageInfoList'][0]['imgUrl']='jfs/original.jpg'
            return SimpleNamespace(returncode=0,stdout='{"success":true}')
        with patch.object(keep.subprocess,'run',side_effect=apply) as fake:
            keep.restore(self.client,self.req,self.dir,self.gallery,fp)
            with self.assertRaises(ValueError):
                keep.restore(self.client,self.req,self.dir,self.gallery,fp)
            self.assertEqual(fake.call_count,1)
        self.assertTrue(self.work('reconcile')['onlineSpecVerified'])
        self.assertEqual(self.client.online['material']['ggtImages'][0]['imageUrl'],TARGET)

    def test_extra_change_or_wrong_receipt_prevents_repair(self):
        fp=self.drift()['restoreFingerprint']
        with patch.object(keep.subprocess,'run') as fake:
            with self.assertRaises(ValueError):
                keep.restore(self.client,self.req,self.dir,self.gallery,'1'*64)
            for d in [self.client.online,self.client.edit]:
                d['skuList'][1]['priceInfo']['jdPrice']=13
            with self.assertRaises(ValueError):
                keep.restore(self.client,self.req,self.dir,self.gallery,fp)
            self.assertNotIn('restoreFingerprint',self.work('reconcile'))
            fake.assert_not_called()

    def test_pending_review_reads_only_never_resubmits(self):
        fp=self.work('check')['fingerprint']
        save=self.ui.save
        def pending(sid,target):
            save(sid,target)
            self.client.edit['applyInfo']['draftComputeStatus']=1
        self.ui.save=pending
        with patch.object(sw.time,'sleep'):
            result=self.work('confirm',fp)
        self.assertEqual(result['status'],'awaiting-readback')
        self.client.edit['applyInfo']['draftComputeStatus']=2
        self.assertEqual(self.work('reconcile')['status'],'verified')
        self.assertEqual((self.ui.uploads,self.ui.saves),(1,1))

    def test_explicit_live_selection_is_required(self):
        selected=dict(ID,productId=PID,skuId='11',pageUrl='https://item.jd.com/11.html',
                      gallery=['jfs/head/new.jpg'],options=[dict(name='橙',src=ORIG)])
        req=dict(ID,products=[dict(productId=PID,skuIds=['11'],targets=[
              dict(skuId='11',slot='spec',expected=ORIG)])],inspectBuyer=True,clickOptions=True)
        with patch('heideng_merchant.image_workbench.buyer_pages',return_value=([selected],None)):
            self.assertEqual(audit.run('image-audit',req,self.client)['status'],'partial')
            selected['selectedOption']=ORIG
            self.assertEqual(audit.run('image-audit',req,self.client)['status'],'checked')
        with self.assertRaises(ValueError):
            audit.run('image-audit',dict(req,inspectBuyer=False),self.client)

    def test_blocked_cli_returns_safe_receipt(self):
        request=self.dir/'test.json'
        request.write_text('{}')
        with patch.object(sw,'ReadClient',side_effect=ValueError('缺少原规格价格')), patch('builtins.print') as report:
            code=sw.handle(SimpleNamespace(input=request,check_only=True,reconcile=False,fingerprint=None),self.dir)
        self.assertEqual(code,2)
        self.assertEqual(json.loads(report.call_args.args[0])['reason'],'缺少原规格价格')

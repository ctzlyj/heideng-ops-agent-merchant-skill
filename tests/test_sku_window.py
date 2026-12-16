"""Offline exercise of exact UI ownership, no-write planning and lost response recovery."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image
from heideng_merchant import sku_window as sw, image_evidence as proof
from heideng_merchant.image_workbench import check_url

ID = dict(profile='test', shopId='101', venderId='201')
PID='39'
ORIG='jfs/spec/old.jpg'
TARGET='jfs/spec/new.jpg'


def data():
    return dict(productInfo=dict(productId=39,productName='fixture',categoryDetail=dict(lastCategoryId=41)),
        skuList=[dict(skuId=n,uuid=str(n),productId=39,priceInfo=dict(jdPrice=10),skuEnableStatus=1,
                    outerId='item'+str(n),saleAttrs=[dict(dim=1,attrValues=str(400+n),attrValueAlias=text)],
                    stockNum=3,logo='jfs/head/new.jpg') for n,text in [(11,'橙'),(12,'绿')]],
        material=dict(ggtImages=[dict(uuid='11',imageUrl=ORIG),dict(uuid='12',imageUrl='jfs/spec/green.jpg')],
                      mainImages=[dict(uuid=str(g),imageInfoList=[dict(orderSort=1,imgUrl='jfs/head/new.jpg')])
                                  for g in ('0000000000',411,412)]))


class Client:
    def __init__(self):
        self.row=ID
        self.profile='test'
        self.checked=True
        self.online=data()
        self.edit=deepcopy(self.online)
        self.edit['applyInfo']=dict(applyId=PID,bossAuditStatus=-1,draftComputeStatus=2)
        self.edit['skuList'][0]['priceInfo']['lineationPriceInfo']={}

    def verify(self):
        return 'fixture'

    def get(self,skill,path,p):
        assert set(p)<=set(['applyId','productId','scene'])
        return {'data':deepcopy(self.online if 'products/' in path else self.edit)}


class Workbench:
    def __init__(self,client):
        self.client=client
        self.uploads=self.saves=0
        self.lose=None

    def controls(self,sid,before):
        assert sid=='11' and before==ORIG

    def stage(self,sid,before,blob):
        self.uploads+=1
        assert blob['mimeType']=='image/png'
        if self.lose=='upload':
            raise TimeoutError()
        if self.lose=='drift':
            self.client.online['skuList'][1]['priceInfo']['jdPrice']=50
        return TARGET

    def save(self,sid,expected):
        self.saves+=1
        assert sid=='11' and expected==TARGET
        for doc in (self.client.online,self.client.edit):
            doc['material']['ggtImages'][0]['imageUrl']=TARGET
        if self.lose=='save':
            raise TimeoutError()

    @contextmanager
    def open(self,client,pid,category):
        assert client is self.client and pid==PID and category=='41'
        yield self


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.image=self.tmp/'image.png'
        Image.new('RGB',(500,500),'teal').save(self.image)
        self.client=Client()
        self.ui=Workbench(self.client)
        self.req=dict(ID,productId=PID,skuId='11',image=str(self.image),expectedCurrent=ORIG)

    def op(self,mode='check',fingerprint=None):
        return sw._operate(self.client,self.req,self.tmp,mode=mode,fingerprint=fingerprint,open_editor=self.ui.open)

    def test_read_only_then_authorized_effect_reconciled_without_duplicate(self):
        plan=self.op()
        self.assertEqual((plan['platformWrites'],self.ui.uploads,self.ui.saves),(0,0,0))
        self.assertEqual(plan['slot'],'SkuGgtImage')
        r=self.op('confirm',plan['fingerprint'])
        self.assertEqual((r['status'],r['consumerPageStatus']),('verified','unchecked'))
        self.assertEqual(self.op('confirm',plan['fingerprint'])['status'],'verified')
        self.assertEqual((self.ui.uploads,self.ui.saves),(1,1))
        self.assertEqual(self.client.online['skuList'],data()['skuList'])
        self.assertEqual(self.client.online['material']['mainImages'],data()['material']['mainImages'])

    def test_unknown_save_recovers_only_original(self):
        self.ui.lose='save'
        fp=self.op()['fingerprint']
        with self.assertRaises(TimeoutError):
            self.op('confirm',fp)
        self.assertEqual(self.op('reconcile')['status'],'verified')
        self.assertEqual((self.ui.uploads,self.ui.saves),(1,1))

    def test_unknown_upload_blocks_even_with_fingerprint(self):
        self.ui.lose='upload'
        fp=self.op()['fingerprint']
        with self.assertRaises(TimeoutError):
            self.op('confirm',fp)
        self.assertEqual(self.op('confirm',fp)['status'],'awaiting-readback')
        self.req['skuId']='12'
        with self.assertRaises(ValueError):
            self.op()
        self.assertEqual((self.ui.uploads,self.ui.saves),(1,0))

    def test_no_prior_expired_or_changed_payload(self):
        with self.assertRaises(ValueError):
            self.op('confirm','0'*64)
        fp=self.op()['fingerprint']
        with patch.object(sw.time,'time',return_value=sw.time.time()+905),self.assertRaises(ValueError):
            self.op('confirm',fp)
        Image.new('RGB',(500,500),'blue').save(self.image)
        with self.assertRaises(ValueError):
            self.op('confirm',fp)
        self.assertEqual(self.ui.uploads,0)

    def test_price_drift_after_upload_cannot_save(self):
        self.ui.lose='drift'
        fp=self.op()['fingerprint']
        with self.assertRaises(ValueError):
            self.op('confirm',fp)
        self.assertEqual((self.ui.uploads,self.ui.saves),(1,0))

    def test_wrong_original_stale_identity_or_pending_application(self):
        self.req['expectedCurrent']='jfs/head/new.jpg'
        with self.assertRaises(ValueError):
            self.op()
        self.req['expectedCurrent']=ORIG
        self.client.edit['applyInfo']['draftComputeStatus']=1
        with self.assertRaises(ValueError):
            self.op()
        self.client.edit['applyInfo']['draftComputeStatus']=2
        self.client.edit['skuList'][0]['uuid']='12'
        with self.assertRaises(ValueError):
            self.op()
        self.assertEqual(self.ui.saves,0)

    def test_check_product_url(self):
        u='https://wares-jdm.jd.com/popPublish/?productId=39&categoryId=41'
        check_url(u,'39','41')
        for bad in (u.replace('39','99'),u+'&categoryId=42',u.replace('jd.com','jd.com.invalid')):
            with self.assertRaises(ValueError):
                check_url(bad,'39','41')

    def test_realistic_nonoverlapping_slots_and_front_coverage(self):
        front=[dict(ID,productId='39',skuId='11',pageUrl='https://item.jd.com/11.html',
             gallery=['jfs/head/new.jpg'],options=[dict(name='橙',src=ORIG),dict(name='绿',src='jfs/spec/green.jpg')])]
        cases=[dict(skuId='11',slot='spec',expected=TARGET),dict(skuId='11',slot='gallery',expected='jfs/head/new.jpg')]
        req=dict(ID,products=[dict(productId='39',skuIds=['11'],targets=cases)],inspectBuyer=True)
        with patch('heideng_merchant.image_workbench.buyer_pages',return_value=(front,None)):
            r=proof.run('image-audit',req,self.client)
        self.assertEqual((r['status'],r['skuCount'],r['buyerPages'],r['buyerOptions'],r['targetsMatched']),
                         ('partial',2,1,2,1))
        self.assertEqual(r['products'][0]['targets'][0]['buyer'],'different')
        self.assertEqual(r['products'][0]['targets'][1]['buyer'],'match')
        self.assertEqual(r['products'][0]['items'][1]['galleryDisplay'],'unknown')

    def test_no_page_or_slot_evidence_cannot_be_verified(self):
        self.client.online['material'].pop('ggtImages')
        r=proof.run('image-audit',dict(ID,products=[dict(productId=PID,skuIds=['11'],
                 targets=[dict(skuId='11',slot='spec',expected='jfs/head/new.jpg')])]),self.client)
        self.assertEqual(r['status'],'partial')
        self.assertEqual(r['products'][0]['targets'][0]['online'],'unknown')
        self.assertEqual(r['targetsMatched'],0)

    def test_archived_pages_are_never_current_approval(self):
        selected=dict(ID,productId=PID,skuId='11',pageUrl='https://item.jd.com/11.html',
            capturedAt='2020-01-02T03:04:05Z',options=[dict(name='橙',src=ORIG)])
        req=dict(ID,products=[dict(productId=PID,skuIds=['11'],capturedPages=[selected],
                                targets=[dict(skuId='11',slot='spec',expected=ORIG)])])
        r=proof.run('image-audit',req,self.client)
        self.assertEqual((r['status'],r['historicalInput'],r['targetsMatched']),('partial',True,1))
        with self.assertRaises(ValueError):
            proof.run('image-audit',dict(req,inspectBuyer=True),self.client)

    def test_full_identity_changed_or_approval_missing_never_writes(self):
        for k,v in [('applyId','99'),('bossAuditStatus',1),('draftComputeStatus',None),('violationCount',1)]:
            with patch.dict(self.client.edit['applyInfo'],{k:v}), self.assertRaises(ValueError):
                self.op()
        self.assertEqual((self.ui.uploads,self.ui.saves),(0,0))

    def test_gallery_logo_only_is_not_a_spec_binding(self):
        for doc in (self.client.online,self.client.edit):
            doc['material'].pop('ggtImages')
        with self.assertRaises(ValueError):
            self.op()
        self.assertEqual((self.ui.uploads,self.ui.saves),(0,0))

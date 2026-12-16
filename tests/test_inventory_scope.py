"""Completeness is measured against the authoritative SKU inventory, even with one entry URL."""
from unittest import TestCase, mock
from heideng_merchant import image_evidence as ev, buyer_browser as bb, sku_window as sw
from tests.test_sku_window import Client, PID, ORIG, ID
from tests.test_buyer_browser import FakeBrowser, SHOP, SRC

GREEN='jfs/spec/green.jpg'


def target(sid, key):
    return dict(skuId=sid,slot='spec',expected=key)


class Live(Client):
    def __init__(self):
        super().__init__()
        self.buyer_reader=self
        self.args=[]

    def pages(self,c,identity,ids,labels):
        self.args.append(list(ids))
        options=[dict(name='橙',src=ORIG),dict(name='绿',src=GREEN)]
        return [dict(identity,skuId=s,pageUrl=f'https://item.jd.com/{s}.html',options=options,
                     selectedOption=ORIG if s=='11' else GREEN) for s in ids],None


class AllOptions(TestCase):
    def audit(self,targets,all_specs=True):
        self.c=Live()
        row=dict(productId=PID,skuIds=['11'],allSpecs=all_specs,targets=targets)
        return ev.run('image-audit',dict(ID,inspectBuyer=True,clickOptions=True,products=[row]),self.c)

    def test_unspecified_siblings_not_complete(self):
        a=self.audit([target('11',ORIG)])
        self.assertEqual(a['status'],'partial')
        self.assertEqual(a['products'][0]['specCoverage']['missing'],['12'])
        self.assertEqual(self.c.args,[['11','12']])
        self.assertFalse(a['allSpecsVerified'])

    def test_single_mode_remains_narrow(self):
        a=self.audit([target('11',ORIG)],False)
        self.assertEqual(self.c.args,[['11']])
        self.assertEqual(a['status'],'checked')
        self.assertFalse(a['allSpecsVerified'])

    def test_no_inference_from_other_slots(self):
        a=self.audit([target('11',ORIG),dict(skuId='12',slot='gallery',expected='jfs/head/new.jpg')])
        self.assertFalse(a['allSpecsVerified'])
        b=self.audit([target('11',ORIG),target('12',GREEN)])
        self.assertTrue(b['allSpecsVerified'])
        self.assertEqual(b['status'],'checked')
        self.assertEqual(b['platformWrites'],0)

    def test_bool_only(self):
        with self.assertRaises(ValueError):
            self.audit([], 'yes')


class Footer(FakeBrowser):
    shop_name=SHOP
    def call(self,*args):
        if args[0]=='wheel':
            self.calls.append('wheel')
            return dict(tab_id=23)
        arg=super().call(*args)
        if args[0]=='cooperate':
            arg['observation_id']='ob1'
        if args[0]=='read' and args[2]==bb.OPTIONS:
            arg['items'].append(dict(ref='@e8',values=dict(name='红色',src=SRC)))
        if args[:2]==('evaluate',bb._LAYOUT):
            arg['value'].append([True,True,True,SRC,460,720,'红色'])
        if args[:2]==('evaluate',bb._LAYOUT) and 'wheel' not in self.calls:
            arg['value'][0][1]=False
            arg['value'][0][4]=690
        return arg


class VisibleOption(TestCase):
    def test_bottom_overlay(self):
        b=Footer()
        with mock.patch.object(bb.time,'sleep'):
            pages,reason=b.pages(b,{},['123'],{'123':'蓝色'})
        self.assertIsNone(reason)
        self.assertEqual(b.calls.count('click'),1)
        self.assertEqual(b.calls.count('wheel'),1)
        self.assertTrue(pages[0]['selectedOption'])

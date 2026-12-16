"""Synthetic buyer checks. No network or personal browser required."""
import unittest
import json
import subprocess
from unittest.mock import patch
from types import SimpleNamespace
from heideng_merchant import image_workbench as wb
from heideng_merchant import buyer_browser as bb

URL='https://item.jd.com/123.html'
SHOP='合成店'
SRC='https://img11.360buyimg.com/n0/s50x50_jfs/sample/blue.jpg.avif'
ITEM=dict(ref='@e7',values={'name':'蓝色','src':SRC})
HEAD=dict(ref='@e1',values={'name':SHOP})


class BrowserTests(unittest.TestCase):
    def test_redirect_and_denial(self):
        for addr,code in [('https://cfe.m.jd.com/verify','challenge'),
                          ('https://cfe.m.jd.com.example/verify','redirect'),
                          ('https://pc-frequent-pro.pf.jd.com/x','limited'),
                          ('https://passport.jd.com/x','login'),
                          ('https://item.jd.com/124.html','redirect'),
                          ('https://item.jd.com.evil.example/123.html','redirect'),
                          ('https://item.jd.com/123.html?sku=456','redirect')]:
            with self.subTest(code=code),self.assertRaises(bb.BuyerStop) as ex:
                bb.check_page(addr,URL)
            self.assertEqual(ex.exception.code,code)
        with self.assertRaises(bb.BuyerStop) as ex:
            bb.check_page(URL,URL,'暂时无法展示该商品的信息，请稍后重试')
        self.assertEqual(ex.exception.code,'limited')

    def test_missing_buyer_never_opens_merchant(self):
        with patch.object(wb,'workspace',side_effect=AssertionError('merchant browser opened')):
            pages,reason=wb.buyer_pages(SimpleNamespace(checked=True),{},['123'])
            self.assertFalse(pages)
            self.assertIn('买家浏览器',reason)

    def test_guarded_option(self):
        self.assertEqual(bb.unique([ITEM],'蓝色','ambiguous')['ref'],'@e7')
        for rows in [[ITEM,ITEM],[],[ITEM,dict(ref='@e2',values={'name':' 蓝色 '})]]:
            with self.assertRaises(bb.BuyerStop):
                bb.unique(rows,'蓝色','ambiguous')

    def test_no_implicit_profile_or_session(self):
        for val in ['','--bad','https://example.com','../file','agent profile','x;id',None]:
            with self.assertRaises(ValueError):
                bb.BuyerSession(val)

    def test_partial_counts(self):
        def invoke(*args):
            if '456' in args:
                raise bb.BuyerStop('limited')
            return {'skuId':'123'}
        session=bb.BuyerSession('testbrowser')
        with patch.object(session,'page',side_effect=invoke) as call:
            pages,reason=session.pages(SimpleNamespace(shop_name=SHOP),{},['123','456','789'])
            self.assertEqual(pages,[{'skuId':'123'}])
            self.assertEqual(call.call_count,2)
            self.assertIn('受限',reason)

    def test_no_session_on_ambiguous_browser(self):
        session=bb.BuyerSession('testbrowser')
        with patch.object(session,'call',return_value=[]) as run:
            with self.assertRaises(bb.BuyerStop):session.start()
            self.assertEqual(run.call_count,1)


class FakeBrowser(bb.BuyerSession):
    """Model new private task windows and guards using the existing browser contract."""
    def __init__(self,**overrides):
        super().__init__('testbrowser')
        self.calls=[]
        self.conf=dict(loaded=True,covered=False,echo='e7',wrong_after=False,
                       switched=False,dup=False,selected=True,store=SHOP)
        self.conf.update(overrides)
        self.opened=set()

    def call(self,*args):
        self.calls.append(args[0])
        op=args[0]
        if op=='browsers':
            return [{'instance_id':self.instance,'extension_protocol_version':'2.0'}]
        if op=='session':
            return dict(session_id='session'+str(len(self.calls)),browser_instance_id=self.instance)
        if op=='close':
            return {'closed':True}
        if op=='open':
            assert self.session not in self.opened
            self.opened.add(self.session)
            self.current=args[1]
            return dict(tab_id=23,url=self.current)
        if op=='cooperate':
            return dict(control_policy='target',tab_id=23,observation={},context_id='ctx')
        if op=='read':
            sel=args[2]
            if sel=='.top-name':
                items=[dict(ref='@e1',values={'name':self.conf['store']})]
            elif sel==bb.SELECTED:
                items=[ITEM] if self.conf['selected'] else []
            else:
                items=[ITEM]* (2 if self.conf['dup'] else 1)
            location=self.current
            if self.conf['wrong_after'] and 'click' in self.calls:
                location='https://passport.jd.com/'
            return dict(page_url=location,tab_id=33 if self.conf['switched'] else 23,items=items)
        assert args[args.index('--context')+1]=='ctx'
        guard=json.loads(args[args.index('--expect')+1])
        assert guard[0]['equals']==SHOP
        if op=='click':
            assert args[1]=='@e7' and [v['equals'] for v in guard[1:]]==['蓝色',SRC]
            return dict(tab_id=23,used_ref=self.conf['echo'])
        if op=='scroll-to':
            return dict(tab_id=23,used_ref='e7')
        if op=='evaluate':
            if args[1]==bb._GALLERY:
                return dict(tab_id=23,value=[SRC])
            assert args[1]==bb._LAYOUT
            return dict(tab_id=23,value=[[True,not self.conf['covered'],self.conf['loaded'],SRC,80,720,'蓝色']])
        raise AssertionError(op)


class WindowTests(unittest.TestCase):
    def check(self,session,ids=('123',)):
        with patch.object(bb.time,'sleep'):
            return session.pages(SimpleNamespace(shop_name=SHOP),{},list(ids),{s:'蓝色' for s in ids})

    def test_two_products_are_checked_in_separate_owned_windows(self):
        reader=FakeBrowser()
        pages,reason=self.check(reader,('123','456'))
        self.assertIsNone(reason)
        self.assertEqual([p['skuId'] for p in pages],['123','456'])
        self.assertEqual([p['selectedOption'] for p in pages],['jfs/sample/blue.jpg']*2)
        self.assertEqual(reader.calls.count('click'),2)
        self.assertTrue(reader.close())
        self.assertEqual(reader.calls.count('close'),2)
        self.assertEqual(len(reader.opened),2)

    def test_stop_before_input(self):
        for change,why in [({'covered':True},'covered'),({'loaded':False},'image'),
                ({'store':'另一店'},'shop'),({'dup':True},'ambiguous'),({'switched':True},'context')]:
            with self.subTest(why=why):
                reader=FakeBrowser(**change)
                self.assertEqual(self.check(reader)[0],[])
                self.assertEqual(reader.stop,why)
                self.assertNotIn('click',reader.calls)

    def test_no_replay_after_click(self):
        for change,why in [({'echo':'e8'},'context'),({'selected':False},'selected'),
                           ({'wrong_after':True},'login')]:
            with self.subTest(why=why):
                reader=FakeBrowser(**change)
                self.assertEqual(self.check(reader,('123','456'))[0],[])
                self.assertEqual(reader.stop,why)
                self.assertEqual(reader.calls.count('click'),1)
                self.assertEqual(reader.calls.count('open'),1)

    def test_timeout_does_not_expose_process_arguments(self):
        with patch.object(bb,'_binary',return_value='bsk'),patch.object(
                bb.subprocess,'run',side_effect=subprocess.TimeoutExpired('private-sample',40)):
            with self.assertRaises(bb.BuyerStop) as caught:
                bb.BuyerSession('example').start()
        self.assertEqual(caught.exception.code,'timeout')
        self.assertNotIn('private',str(caught.exception))

    def test_slow_badge_does_not_reload_the_page(self):
        reader=FakeBrowser()
        inspect=reader.inspect
        attempts=[]
        def delay(*args,**kwargs):
            attempts.append(1)
            if len(attempts)<3:
                raise bb.BuyerStop('shop')
            return inspect(*args,**kwargs)
        with patch.object(reader,'inspect',side_effect=delay):
            pages,why=self.check(reader)
        self.assertEqual(len(pages),1)
        self.assertIsNone(why)
        self.assertEqual(reader.calls.count('open'),1)
        self.assertEqual(reader.calls.count('click'),1)

    def test_redirect_after_dom_ready_stops_all_remaining_checkpoints(self):
        reader=FakeBrowser()
        original=reader.call
        def moved(*args):
            obj=original(*args)
            if args[0]=='read':
                obj['page_url']='https://pc-frequent-pro.pf.jd.com/'
            return obj
        with patch.object(reader,'call',side_effect=moved):
            self.assertEqual(self.check(reader,('123','456'))[0],[])
            self.assertEqual(self.check(reader,('789',))[0],[])
        self.assertEqual(reader.stop,'limited')
        self.assertNotIn('click',reader.calls)
        self.assertEqual(reader.calls.count('open'),1)

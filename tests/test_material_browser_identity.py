"""Browser writes require the current official shop, not a matching seller number or array entry."""
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import test_mature_materials as fixtures


class MaterialPageIdentityTests(unittest.TestCase):
    def setUp(self):
        fixtures.MatureMaterialsTests.setUp(self)
        self.addCleanup(fixtures.MatureMaterialsTests.tearDown,self)
        import pop_browser
        self.b = pop_browser
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,{'HEIDENG_MERCHANT_HOME':str(self.home)}))
        self.url = 'https://api.m.jd.com/api?functionId=gmall.vender.data.get'
        self.shop = {'shopName':'样例灯具店','shopId':'101','venderId':'901'}
        self.page = Mock(url=self.b.WARE_LIST_URL)
        self.events = defaultdict(list)
        self.page.on.side_effect = lambda event,handler:self.events[event].append(handler)

    def emit(self, event, item):
        for handler in self.events[event]:
            handler(item)

    def deliver(self, data, *, url=None, other_frame=False, navigate=False):
        url = url or self.url
        request = SimpleNamespace(url=url,frame=Mock() if other_frame else self.page.main_frame,resource_type='xhr',post_data=None)
        response = SimpleNamespace(request=request,url=url,status=200,json=Mock(return_value=data))
        self.emit('request',request)
        if navigate:
            self.emit('framenavigated',self.page.main_frame)
        self.emit('response',response)
        return response

    def test_same_identity_object_wrong_type_collision_and_arrays(self):
        observed = self.b._observe_identity(self.page,self.shop['shopName'],self.shop['shopId'])
        for data in ({'data':{**self.shop,'shopId':'202','venderId':'101'}},
                     {'data':{'shopName':self.shop['shopName'],'venderId':'101'}},
                     {'data':{'shopId':'101','shopName':'另一家店'}},
                     {'data':{'shopBaseInfo':{'shopId':'101'},'shopName':self.shop['shopName']}},
                     {'data':[self.shop]}, {'data':{'shops':[self.shop]}}, {'data':{'product':self.shop}}):
            with self.subTest(data=data):
                self.page.url = 'https://passport.shop.jd.com/login/index.action'
                self.emit('framenavigated',self.page.main_frame)
                self.page.url = self.b.WARE_LIST_URL
                self.emit('framenavigated',self.page.main_frame)
                self.deliver(data)
                self.assertFalse(self.b._has_shop_identity(self.page,observed))
        self.page.url = 'https://passport.shop.jd.com/login/index.action'
        self.emit('framenavigated',self.page.main_frame)
        self.page.url = self.b.WARE_LIST_URL
        self.emit('framenavigated',self.page.main_frame)
        self.deliver({'code':200,'data':{'shopBaseInfo':self.shop}})
        self.assertTrue(self.b._has_shop_identity(self.page,observed))
        self.deliver({'data':{**self.shop,'shopId':'202'}})
        self.assertFalse(self.b._has_shop_identity(self.page,observed))

    def test_foreign_old_document_and_unrelated_responses_are_not_read(self):
        evidence = self.b._observe_identity(self.page,self.shop['shopName'],self.shop['shopId'])
        for controls in ({'url':'https://foreign.invalid/?functionId=gmall.vender.data.get'},
                         {'url':'https://api.m.jd.com/api?method=product.list&description=gmall.vender.data.get'},
                         {'other_frame':True},{'navigate':True}):
            with self.subTest(controls=controls):
                response = self.deliver({'data':self.shop},**controls)
                response.json.assert_not_called()
                self.assertFalse(self.b._has_shop_identity(self.page,evidence))
        current = 'https://sff.jd.com/api?method=LoginFacadeService'
        self.deliver({'data':{'shops':[self.shop]}},url=current)
        self.assertFalse(self.b._has_shop_identity(self.page,evidence))
        self.deliver({'data':{'currentShop':self.shop}},url=current)
        self.assertTrue(self.b._has_shop_identity(self.page,evidence))
        self.emit('framenavigated',self.page.main_frame)
        self.assertTrue(self.b._has_shop_identity(self.page,evidence))

    def test_vendor_identity_api_and_legacy_query_parameters(self):
        for parameter in ('method', 'functionId', 'api'):
            for method in ('gmall.vender.data.get', 'dsm.gmall.vender.data.get'):
                with self.subTest(parameter=parameter, method=method):
                    url = f'https://api.m.jd.com/api?{parameter}={method}'
                    self.assertEqual(self.b._identity_method(url), 'vendor-identity')

    def test_vendor_basic_info_identifies_current_shop_and_rejects_conflicts(self):
        url = 'https://api.m.jd.com/api?api=dsm.gmall.vender.data.get'
        evidence = self.b._observe_identity(self.page, self.shop['shopName'], self.shop['shopId'])
        data = {'venderData': {'venderBasicInfo': self.shop}}
        self.deliver({'data': data}, url=url)
        self.assertTrue(self.b._has_shop_identity(self.page, evidence))
        data['currentShop'] = {**self.shop, 'shopId': '202'}
        self.deliver({'data': data}, url=url)
        self.assertFalse(self.b._has_shop_identity(self.page, evidence))

    def test_repair_batch_fills_the_visible_search_input(self):
        def go(url, **kwargs):
            self.page.url = url
            self.emit('framenavigated', self.page.main_frame)
            self.deliver(
                {'data': {'venderData': {'venderBasicInfo': self.shop}}},
                url='https://api.m.jd.com/api?api=dsm.gmall.vender.data.get',
            )

        hidden_input, visible_input = Mock(), Mock()
        hidden_input.fill.side_effect = AssertionError('repair must skip the hidden search input')
        self.page.goto.side_effect = go
        self.page.locator.side_effect = lambda selector: Mock(
            first=visible_input if selector.endswith(':visible') else hidden_input
        )
        sku = '1234567890'
        self.page.evaluate.side_effect = [['11'], True, True, 0, [sku], True]
        context = Mock(pages=[self.page])
        with (
            patch.object(self.b, '_playwright', return_value=lambda: nullcontext(Mock())),
            patch.object(self.b, '_open', return_value=context),
        ):
            result = self.b.submit_jingmai_repair_batch(
                str(self.home / 'profile'), {'11': [sku]}, 'white-main', expected_shop_name=self.shop['shopName'],
                expected_shop_id=self.shop['shopId'], receipt_path=self.home / 'receipt.json',
                wait_ms=0, preview_timeout=0, dry_run=True,
            )
        self.page.locator.assert_called_once_with('input[placeholder*="多个可"]:visible')
        visible_input.fill.assert_called_once_with('11')
        hidden_input.fill.assert_not_called()
        self.assertEqual(result['expectedSkuIds'], [sku])

    def test_wrong_shop_blocks_real_title_drawer_and_both_cutout_starts(self):
        def go(url,**kwargs):
            self.page.url = url
            self.emit('framenavigated',self.page.main_frame)
            self.deliver({'data':{'shopName':'样例灯具店','venderId':'101','shopId':'202'}})
        self.page.goto.side_effect = go
        context=Mock(pages=[self.page])
        self.enterContext(patch.object(self.b,'_open',return_value=context))
        self.enterContext(patch.object(self.b,'_playwright',return_value=lambda:nullcontext(Mock())))
        receipt = self.home/'receipt.json'
        profile = str(self.home/'profile')
        options = {'receipt_path':receipt,'expected_shop_name':self.shop['shopName'],
                   'expected_shop_id':self.shop['shopId'],'wait_ms':0}
        workbook = self.home/'titles.xlsx'
        agent = fixtures.MatureMaterialsTests.agent(self)
        workbook.write_bytes(agent._short_title_workbook_bytes([('22','家用实用陶瓷花瓶')]))
        from pop_title_session import BrowserWait
        for action, kind in ((lambda:self.b.import_short_titles(profile,str(workbook),**options),BrowserWait),
                             (lambda:self.b.submit_batch_cutout(profile,**options),RuntimeError),
                             (lambda:self.b.submit_jingmai_repair_batch(profile,{'11':['22']},'white-main',**options),RuntimeError)):
            self.events.clear()
            with self.assertRaises(kind) as blocked:
                action()
            if kind is BrowserWait:
                self.assertEqual(blocked.exception.status,'browser-shop-mismatch')
            else:
                self.assertIn('identity',str(blocked.exception))
            self.page.locator.assert_not_called()
            self.page.expect_response.assert_not_called()
            self.page.evaluate.assert_not_called()
            self.assertFalse(receipt.exists())

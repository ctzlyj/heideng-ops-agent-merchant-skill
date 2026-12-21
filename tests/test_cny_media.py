"""Offline contracts. Network calls and paid submissions are replaced with fakes."""
from decimal import Decimal
import io,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from heideng_merchant import image_models as images

class Yuan(unittest.TestCase):
    def test_dynamic_formula_per_group_and_display(self):
        from heideng_merchant.media_catalog import tier_prices
        expr=('let size = lower(string(param("size") ?? "")); let pixels = size matches "^[0-9]{2,5}x[0-9]{2,5}$" ? '
              'int(split(size, "x")[0]) * int(split(size, "x")[1]) : 0; let image_count = param("n") == nil || param("n") <= 0 ? 1 : param("n"); '
              'image_count * (size == "4k" || pixels > 4700000 ? tier("image_4k", 25000) : size == "2k" || pixels > 2000000 ? '
              'tier("image_2k", 18000) : tier("image_1k", 15000))')
        row=dict(billing_mode='tiered_expr',billing_expr=expr,enable_groups=['default'],
                 image_request_billing='submitted_attempt',max_images_per_request=1,
                 supported_endpoint_types=['image-edit','image-generation'])
        status=dict(quota_display_type='CNY',quota_per_unit=500000,usd_exchange_rate=4)
        self.assertEqual(tier_prices(row,status,{'default':1}),{'1K':'0.06','2K':'0.072','4K':'0.1'})
        self.assertEqual(tier_prices(row,status,{'default':2})['1K'],'0.12')
        for r,s in [(dict(row,billing_expr=expr+' * 2'),status),(row,dict(status,quota_display_type='USD')),
                    (dict(row,image_request_billing='usage'),status)]:
            with self.assertRaises(ValueError):tier_prices(r,s,{'default':1})

    def test_price_change_stops_before_reservation(self):
        from heideng_merchant.fee_consent import confirm_fee,budget_balance
        from heideng_merchant.image_budget import reserve_request
        from tests.fee_consent import synthetic_rates
        scope={'model':'gpt-image-2.6','imageSizes':{'x':'1K','y':'4K'}}
        quote=dict(scope=scope,units=['x','y'])
        with tempfile.TemporaryDirectory()as d,patch.dict(os.environ,{'HEIDENG_MERCHANT_HOME':d}),patch(
                'heideng_merchant.media_catalog.image_rates',side_effect=synthetic_rates)as lookup,patch(
                'heideng_merchant.fee_consent._ask_merchant',return_value=True):
            root=Path(d)
            grant=confirm_fee(quote,root,root/'fee.json',max_requests=3)
            self.assertEqual((grant['estimatedAmount'],grant['maxAmount']),('0.17','0.28'))
            reserve_request(root,grant,scope=scope,units=['x','y'],request_id='x')
            balance=budget_balance(grant,root)
            self.assertEqual((balance['reservedAmountCny'],balance['remainingAmountCny']),('0.06','0.22'))
            self.assertIsNone(balance['actualAmount'])
            rates=synthetic_rates()
            rates['gpt-image-2.6']['4K']='0.12'
            lookup.side_effect=None
            lookup.return_value=rates
            with self.assertRaisesRegex(ValueError,'变化'):
                reserve_request(root,grant,scope=scope,units=['x','y'],request_id='y')
            self.assertEqual(budget_balance(grant,root)['remainingRequests'],2)

    def test_receipt_uses_yuan_once(self):
        from heideng_merchant.media_catalog import settled_cny
        self.assertEqual(settled_cny(dict(settlement='settled',currency='CNY',amount_cny='0.067',charged_quota=80)),'0.067')
        self.assertIsNone(settled_cny(dict(settlement='uncertain',charged_quota=80)))
        self.assertIsNone(settled_cny(dict(settlement='settled',currency='USD',amount_cny=1)))
        self.assertEqual(settled_cny(dict(settlement='refunded',charged_quota=0)),'0')
    def test_default_does_not_rotate(self):
        from heideng_merchant import lts4ai_client as adapter
        self.assertEqual(adapter.DEFAULT_MODEL,'gpt-image-2.6')
        self.assertEqual({images.model_for(i) for i in range(50)},{'gpt-image-2.6'})
        self.assertEqual(images.model_scope(),{'model':'gpt-image-2.6'})
        self.assertEqual(images.model_scope(['gpt-image-2.5']),{'model':'gpt-image-2.5'})

    def test_mixed_and_rework(self):
        costs={'a':'0.0666672','b':'0.111112','c':'0.0888896'}
        self.assertEqual(images.totals(costs,['a','b'],3),('0.1777792','0.2888912'))
        for value in (True,0,-1,'NaN','Infinity'):
            with self.assertRaises(ValueError):images.totals({'x':value},['x'],1)
        for ids,limit in [(['a','a'],2),(['a'],True),(['a','b'],1)]:
            with self.assertRaises(ValueError):images.totals(costs,ids,limit)

    def test_unknown_budget_format_fails_closed(self):
        from heideng_merchant.fee_consent import confirm_fee
        with tempfile.TemporaryDirectory()as t,patch('heideng_merchant.fee_consent._ask_merchant')as m:
            with self.assertRaises(ValueError):
                confirm_fee({'units':['a'],'scope':{'imageSize':'1024x1024'},'creditCostsByUnit':{'a':3}},
                            Path(t),Path(t)/'approval.json',max_requests=1)
            m.assert_not_called()

    def test_video_selection(self):
        from heideng_merchant.media_catalog import video_menu
        tier=dict(available=True,currency='CNY',resolution='720p',min_seconds=3,max_seconds=10,amount_cny=.16,points=9)
        row=dict(billing='per_second',tiers=[tier,dict(tier,available=False),dict(tier,currency='USD')])
        menu=video_menu({'models':{'a':row,'b':dict(row,billing='per_request')}},None)
        self.assertEqual(len(menu),2)
        self.assertEqual([m['unit'] for m in menu],['秒','次'])
        self.assertNotIn('points',str(menu))
        self.assertEqual(video_menu({'models':{'a':row}},set()),[])
        self.assertEqual(menu[0]['amount_cny'],'0.16')

import json
import unittest
from collections import Counter
from unittest.mock import patch

from heideng_merchant.desk_routes import _CATALOG, lookup


class RouteTests(unittest.TestCase):
    def test_round_trip_exact_names_and_access(self):
        self.assertEqual(len(_CATALOG), 193)
        counts = Counter()
        for name, (idx, label) in _CATALOG.items():
            with self.subTest(name=name):
                result = lookup(name)
                self.assertTrue(result["readOnly"])
                self.assertFalse(result["writeAllowed"] or result["executed"])
                self.assertEqual(result["status"], "matched")
                record, = result["matches"]
                self.assertEqual(record["action"], label)
                self.assertEqual(record["apiName"], name)
                self.assertEqual(record["method"], name.split(".")[0])
                self.assertEqual(record["access"], "读" if name.startswith("GET.") else "写")
                self.assertTrue(record["conditions"] and record["nextStep"])
                self.assertTrue(record["skill"].startswith("jdo-"))
                if idx <= 189:
                    counts[record["access"]] += 1
        self.assertEqual(counts, {"读": 114, "写": 75})

    def test_domain_aliases_are_specific(self):
        mapping = {
            "查一下 SKU 列表": "GET.sp-product.v0.skus",
            "帮我查一下库存": "GET.sp-product.v0.sku-stocks",
            "商品信息分": "GET.sp-product.v0.health-infos",
            "商品上下架": "PUT.sp-product.v0.product-states.batch",
            "查下架商品": "GET.sp-product.v0.products",
            "下架商品": "PUT.sp-product.v0.product-states.batch",
            "价格星级": "GET.sp-product.v0.price-stars",
            "查订单": "GET.sp-order.v0.orders",
            "改库存": "PUT.sp-product.v0.sku-stocks.batch",
            "改SKU价格": "PATCH.sp-product.v0.product-applies._applyId",
            "查素材空间": "GET.sp-product.v0.media-zones",
            "图片列表": "GET.sp-product.v0.media-zones._zoneId.images",
            "查物流轨迹": "GET.sp-order.v0.waybill-traces",
            "查客服绩效": "GET.sp-support.v0.dongdong-waiter-performance",
            "售后审核": "PATCH.sp-aftercare.v0.afs-orders._afsOrderId",
            "活动上报": "POST.sp-marketing.v0.marketingactivities",
            "新建广告单元": "POST.ads-bidding.v0.ads-groups",
            "查询模板": None,
            "订单出库": "POST.sp-order.v0.orders._orderId.shipments",
            "修改运单号": "PUT.sp-order.v0.orders._orderId.shipments",
        }
        for term, api in mapping.items():
            with self.subTest(term=term):
                self.assertEqual([m["apiName"] for m in lookup(term)["matches"]], [api] if api else [])

    def test_risky_operations_never_invoked(self):
        with patch("builtins.open", side_effect=AssertionError), patch("subprocess.run", side_effect=AssertionError):
            for term in ("运单预检", "申请单号", "发货", "打单", "合单校验", "发品校验", "删除视频"):
                response = lookup(term)
                self.assertEqual(response["matches"][0]["access"], "写")
                self.assertFalse(response["executed"])
                self.assertFalse(response["writeAllowed"])
            self.assertEqual(lookup("面单模板")["matches"][0]["access"], "读")

    def test_unrelated_and_untrusted_inputs_do_not_infer_or_echo(self):
        for text in ("促销报名", "活动报名", "发券", "店铺提现", "订单退款", "退款统计", "商品评价",
                     "自动打单", "批量打印并发货", "广告托管", "品牌黑标", "SKU启用", "会员促销",
                     "sp-product.v0.products", "GET.sp-product.v0.products.extra", "secret-field=private",
                     "GET.sp-product.v0.products?fake=123"):
            with self.subTest(query=text):
                result = lookup(text)
                self.assertEqual(result["matches"], [])
                self.assertEqual(result["status"], "unmatched")
                self.assertNotIn(text, json.dumps(result, ensure_ascii=False))
        for bad in ("", "  ", None, [], {}, "Z" * 161):
            with self.assertRaises(ValueError):
                lookup(bad)

    def test_fulfillment_boundaries_and_local_fields(self):
        def first(term):
            return lookup(term)["matches"][0]
        self.assertIn("供应链", first("GET.sp-chain.v1.refund-orders")["conditions"])
        self.assertIn("供应商", first("销退单")["conditions"])
        self.assertIn("服务商", first("活动上报")["conditions"])
        self.assertIn("实际合并", first("合单条件")["conditions"])
        self.assertIn("设备", first("打印面单")["conditions"])
        self.assertIn("stockRfID", first("改库存")["fields"])
        self.assertEqual(first("上架商品")["fields"], ["productIdList", "statusType"])
        self.assertEqual(first("核店")["skill"], "jdo-seller-info")
        self.assertEqual(first("价格星级")["skill"], "jdo-product-price")
        self.assertEqual(first("客服评价")["skill"], "jdo-support-data")
        self.assertEqual(first("上架记录")["skill"], "jdo-product-update")

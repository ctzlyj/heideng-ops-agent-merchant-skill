import json
import unittest

from heideng_merchant.safety import SafetyError
from heideng_merchant.shop_catalog import run


SHOP = {"shopId": "101", "venderId": "202"}
ITEM = "920001"
SKU = "940001"
ONE = dict(SHOP, productIds=[ITEM])


class Fake:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, skill, path, params):
        self.calls.append((skill, path, params))
        data = self.responses.pop(0)
        if isinstance(data, Exception):
            raise data
        return data


def page(rows, n=1, total=None):
    return {"success": True, "data": rows,
            "paginationData": {"currentPage": n, "totalItems": len(rows) if total is None else total}}


def product(pid=ITEM, sid=SKU, title="蓝色 T恤 L码", head="jfs/secret.jpg"):
    return {"success": True, "data": {
        "productInfo": {"productId": pid, "productName": title, "categoryDetail": {"lastCategoryId": "88"},
                        "brandInfo": {"brandId": "91"}},
        "material": {"mainImages": [{"uuid": "g", "imageInfoList": [
            {"orderSort": 2, "imgUrl": "jfs/secondary.jpg"}, {"orderSort": 1, "imgUrl": head}]}]},
        "skuList": [{"productId": pid, "skuId": sid}]}}


def sku(pid=ITEM, sid=SKU, color="蓝色", size="L"):
    return {"productId": pid, "skuId": sid, "skuStatus": 103, "skuImage": "jfs/secret.jpg",
            "saleAttributeDTOList": [{"attrbuteValueAlias": [color]}, {"attributeValueAlias": [size]}]}


def result(*responses, action="catalog", req=ONE):
    return run(action, req, Fake(*responses))


class CatalogTests(unittest.TestCase):
    def test_bounded_sample_uses_native_keys_and_preserves_among_products_duplicates(self):
        other, third = "920002", "920003"
        client = Fake(page([{"productId": x, "productStatus": 103} for x in (ITEM, other, third)], total=100),
                      product(), page([sku()]), product(other, "940002", "蓝色T恤　L码"),
                      page([sku(other, "940002", color="黑色", size="S")]),
                      product(third, "940003", "衬衫", "jfs/other.jpg"), page([sku(third, "940003")]))
        out = run("catalog", dict(SHOP, limit=3), client)
        self.assertEqual(out["status"], "checked")
        self.assertTrue(out["readOnly"])
        self.assertFalse(out["writeAllowed"])
        self.assertEqual(out["sameTitle"], [["P1", "P2"]])
        self.assertEqual(out["sameFirstImageRef"], [["P1", "P2"]])
        self.assertEqual(out["listingCandidates"], [["P1", "P2"]])
        self.assertEqual(out["products"][0]["groups"][0]["slotCount"], 2)
        self.assertEqual(out["products"][0]["active"][0]["conflicts"], [])
        self.assertEqual(out["products"][1]["active"][0]["conflicts"], ["color", "size"])
        self.assertEqual(out["products"][2]["active"][0]["compared"], [])
        self.assertEqual(out["onSaleProductTotal"], 100)
        self.assertEqual(client.calls[0][2]["pageSize"], 3)
        self.assertEqual(client.calls[2][2]["skuStatusList"], [103])
        self.assertNotIn("secret", json.dumps(out))
        self.assertNotIn("蓝色", json.dumps(out, ensure_ascii=False))

    def test_first_image_reference_not_secondary_or_title_alone(self):
        a = product(head="//img10.360buyimg.com/n1/jfs/hero.jpg?cache=secret")
        a["data"]["material"]["mainImages"].append(
            {"uuid": "a2", "imageInfoList": [{"orderSort": 1, "imgUrl": "jfs/hero.jpg"}]})
        b = product("22", "222", "另一款", "https://img11.360buyimg.com/imgzone/jfs/hero.jpg#x")
        c = product("33", "333", head="jfs/unrelated.jpg")
        out = result(a, page([sku()]), b, page([sku("22", "222")]), c, page([sku("33", "333")]),
                     req=dict(SHOP, productIds=[ITEM, "22", "33"]))
        self.assertEqual(out["status"], "checked")
        self.assertEqual(out["sameTitle"], [["P1", "P3"]])
        self.assertEqual(out["sameFirstImageRef"], [["P1", "P2"]])
        self.assertEqual(out["listingCandidates"], [])
        self.assertEqual(out["products"][0]["uniqueFirstImages"], 1)
        self.assertEqual(len(out["products"][0]["sharedFirstGroups"][0]), 2)
        self.assertNotIn("hero.jpg", json.dumps(out))
        for bad in ("", "javascript:alert(3)", "https://fixture@img14.360buyimg.com/jfs/a.png",
                    "https://untrusted.example/jfs/a.png", "../file", "https://[bad"):
            self.assertIn("P1:slots", result(product(head=bad), page([sku()]))["gaps"])

    def test_partial_incomplete_scope_and_malformed_fields(self):
        for response in [page([sku("920004")]), page([dict(sku(), skuStatus=104)]),
                         page([sku(), sku()]), page([sku()], total=8), page([sku()], n=2),
                         page([dict(sku(), venderId="303")]), {"success": False, "data": [sku()]},
                         {"success": True, "data": [sku()]}, page([None]), page([sku(sid="44442")])]:
            with self.subTest(response=response):
                self.assertEqual(result(product(), response)["status"], "partial")
        bad = product()
        bad["data"]["material"]["mainImages"][0]["imageInfoList"][0]["orderSort"] = 1
        out = result(bad, page([sku()]))
        self.assertIn("P1:slots", out["gaps"])
        self.assertEqual(len(out["products"][0]["active"]), 1)
        out = result(ValueError("secret"), page([sku()]))
        self.assertIn("P1:detail", out["gaps"])
        self.assertNotIn("secret", json.dumps(out))
        self.assertEqual(result(product("33"), page([sku()]))["status"], "partial")

    def test_full_sku_pages_with_changed_or_repeated_tail(self):
        many = [sku(sid=str(90000 + n)) for n in range(101)]
        detail = product()
        detail["data"]["skuList"] = many
        first = page(many[:100], total=101)
        client = Fake(detail, first, page(many[100:], 2, 101))
        out = run("catalog", ONE, client)
        self.assertEqual(len(out["products"][0]["active"]), 101)
        self.assertEqual(client.calls[-1][2]["page"], 2)
        for bad in (page(many[:1], 2, 101), page([], 2, 101), page(many[100:], 2, 102)):
            out = result(detail, first, bad)
            self.assertEqual(out["status"], "partial")
            self.assertEqual(len(out["products"][0]["active"]), 100)

    def test_quality_negative_and_positive_factor_and_star_recheck(self):
        row = {"productId": ITEM, "skuId": SKU, "healthScore": 91}
        issue = {"improvementDetail": {"troubleCode": "cateAuditQuality", "troubleName": "secret"}}
        detail = {"success": True, "data": dict(row, improvementList=[issue])}
        stars = page([{"skuId": SKU, "priceStar": "3.5"}])
        no_matches = {"success": True, "paginationData": {"totalItems": 0}}
        client = Fake(no_matches, page([{"penaltyId": "8831", "illegalReason": "secret"}]), page([row]),
                      detail, no_matches, page([row]), detail, stars, stars)
        out = run("quality", SHOP, client)
        self.assertEqual(out["status"], "checked")
        self.assertEqual(out["violations"]["total"], 0)
        self.assertEqual(out["cateAuditQuality"]["sample"][0]["factors"], ["cateAuditQuality"])
        self.assertEqual(out["stars"][0]["star"], 3.5)
        self.assertEqual(client.calls[-1][2]["skuIdList"], SKU)
        self.assertNotIn("secret", json.dumps(out))

    def test_quality_targeted_no_leak_or_fallback(self):
        row = {"productId": ITEM, "skuId": SKU, "healthScore": 100}
        client = Fake(page([sku()]), page([row]), page([]))
        out = run("quality", ONE, client)
        self.assertIsNone(out["stars"][0]["star"])
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["selected"][0]["health"][0]["score"], 100)
        self.assertEqual(client.calls[1][2]["productId"], ITEM)
        self.assertFalse(any("penalty" in path for _, path, _ in client.calls))
        self.assertNotIn("violations", out)
        out = result(page([sku()]), page([dict(row, productId="99")]), page([]), action="quality")
        self.assertEqual(out["selected"][0]["health"], [])

    def test_application_only_correlated_evidence(self):
        req = dict(ONE, applyIds=["97433"])
        proof = product()
        proof["data"]["applyInfo"] = {"applyId": 97433, "draftComputeStatus": "2"}
        out = result(proof, action="applications", req=req)
        self.assertEqual(out["applications"][0]["stage"], "audit-passed")
        self.assertNotIn("online", json.dumps(out))
        for change in [{"applyId": "8"}, {"applyId": "97433", "shopId": "8"}, {}]:
            proof["data"]["applyInfo"] = change
            out = result(proof, action="applications", req=req)
            self.assertEqual(out["status"], "partial")
            self.assertFalse(out["applications"][0]["matched"])

    def test_invalid_scope_never_issues_an_unfiltered_call(self):
        for change in [{"productIds": []}, {"productIds": [ITEM, ITEM]}, {"limit": True}, {"limit": 11},
                       {"shopId": "ABC"}, {"venderId": "0"}, {"productIds": ["../x"]}, {"limit": 0}]:
            with self.assertRaises(ValueError):
                run("catalog", {**SHOP, **change}, Fake())

    def test_authentication_or_rate_stop_propagates(self):
        with self.assertRaises(SafetyError):
            run("quality", SHOP, Fake(SafetyError("desk-check-auth-or-rate")))

    def test_empty_and_partial_are_not_checked(self):
        self.assertEqual(result(page([]), req=SHOP)["status"], "empty")
        self.assertEqual(result(*([page([])] * 6), req=SHOP, action="quality")["status"], "empty")
        out = result(page([sku()]), page([{"skuId": SKU, "productId": ITEM, "healthScore": 100}]),
                     page([{"skuId": SKU, "spuId": "222", "priceStar": 5}]), action="quality")
        self.assertIsNone(out["stars"][0]["star"])
        self.assertFalse(out["complete"])

    def test_filter_mismatch_and_changed_star_require_review(self):
        health = {"productId": ITEM, "skuId": SKU, "healthScore": 95}
        issue = {"improvementDetail": {"troubleCode": "hasMainVideo"}}
        detail = {"success": True, "data": dict(health, improvementList=[issue])}
        out = result(page([]), page([]), page([health]), detail, page([]), page([]),
                     page([{"skuId": SKU, "priceStar": 5}]), page([{"skuId": SKU, "priceStar": 3}]),
                     req=SHOP, action="quality")
        self.assertIn("cateAuditQuality:factor-unconfirmed", out["gaps"])
        self.assertIn("stars:unknown-or-changed", out["gaps"])
        self.assertIsNone(out["stars"][0]["star"])

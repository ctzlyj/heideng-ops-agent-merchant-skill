"""No shop, files, session, model or service needed."""
import copy
import json
import unittest

from heideng_merchant.shop_content import run


def request(*rows, **options):
    return dict(shopId="101", venderId="202", rows=list(rows), **options)


def sku(code="0001", size="S", stock=3, **changes):
    product = dict(skuId=code, title="轻便外套", itemNo="A1", price="99.00", stock=stock,
                   spec={"颜色": "蓝", "尺码": size}, history="clear", writeStatus="none")
    return dict(product, **changes)


def review(code, **changes):
    return dict(dict(reviewId=code, skuId="404", rating="差评", replied=False, appeal="未申诉"), **changes)


class ShopContentTests(unittest.TestCase):
    def test_copy_rule_reloads_and_preserves_source(self):
        data = request(sku(), sku("0002", "M", 0))
        saved = copy.deepcopy(data)
        out = run("copy-check", data)
        self.assertEqual(data, saved)
        self.assertEqual(out["items"][0]["shortTitle"], "蓝色 轻便外套 S码")
        self.assertNotEqual(out["items"][0]["skuRef"], out["items"][1]["skuRef"])
        rule = json.loads(json.dumps(out["rule"]))
        rule["order"] = ["品名", "尺码", "颜色"]
        changed = run("copy-check", dict(data, rule=rule))
        self.assertEqual(changed["items"][0]["shortTitle"], "轻便外套 S码 蓝色")
        self.assertEqual(changed["items"][1]["shortTitle"], "轻便外套 M码 蓝色")
        self.assertTrue(changed["readOnly"])
        self.assertFalse(changed["writeAllowed"])
        self.assertFalse(changed["sent"])

    def test_copy_does_not_claim_missing_or_ineligible_fields(self):
        out = run("copy-check", request(sku(title="衣", spec={"材质": "棉"})))
        row = out["items"][0]
        self.assertIsNone(row["shortTitle"])
        self.assertNotIn("蓝", str(row))
        self.assertIn("短标题长度", row["issues"])
        for rule in ({"min": False}, {"max": 50}, {"order": ["品名", "品名"]},
                     {"order": ["尺码"]}, {"separator": "https://example.org"}):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                run("copy-check", request(sku(), rule=rule))

    def test_conflict_negative_control_and_ambiguous_size(self):
        out = run("copy-check", request(sku(candidateTitle="红色 轻便外套 XXL码"),
                                        sku("2", "M", candidateTitle="蓝色 M码"),
                                        sku("3", "L", candidateTitle="蓝色 XL码")))
        self.assertEqual(out["items"][0]["conflicts"], ["颜色", "尺码"])
        self.assertEqual(out["items"][1]["conflicts"], [])
        self.assertEqual(out["items"][2]["conflicts"], ["尺码"])
        self.assertEqual(out["conflictCount"], 2)

    def test_copy_uses_dictionary_and_distinguishes_folding(self):
        out = run("copy-check", request(sku(sellingPoints=["折叠收纳", "第一", "限时包邮"]),
                                        sku("2", "XXL", title="红色 特价 XL码", spec={"颜色": "蓝", "尺码": "XXL"})))
        self.assertEqual(set(out["items"][0]["terms"]), {"第一", "包邮"})
        self.assertIn("特价", out["items"][1]["terms"])
        self.assertIsNone(out["items"][1]["longTitle"])
        self.assertEqual(out["blockedTermCount"], 2)

    def test_dictionary_and_unknown_operation_cannot_be_turned_off(self):
        from heideng_merchant.shop_content import _terms
        words = sorted(_terms())
        rows = [sku(str(i + 1), candidateTitle=f"蓝色 {w}外套 S码") for i, w in enumerate(words)]
        result = run("copy-check", request(*rows))
        self.assertGreaterEqual(len(words), 28)
        for word, row in zip(words, result["items"]):
            self.assertIn(word, row["terms"])
            self.assertIsNone(row["shortTitle"])
        proposal = run("copy-check", request(sku(), sku("2", "M", 0),
                                              sku("3", itemNo="B", writeStatus="unknown", applyId="X"),
                                              sku("4", itemNo="C", price="0.00")))
        self.assertEqual(proposal["needsReview"], 2)
        self.assertIn("回查原申请", proposal["items"][2]["issues"])
        self.assertIn("核对价格", proposal["items"][3]["issues"])
        self.assertTrue(proposal["items"][1]["shortTitle"])

    def test_short_title_length_counts_han_not_fullwidth_digits(self):
        out = run("copy-check", request(sku(title="外套（３）")))
        self.assertEqual(out["items"][0]["weightedLength"], 16)

    def test_same_short_title_in_two_valid_rows_blocks_both(self):
        out = run("copy-check", request(sku(), sku("2")))
        self.assertEqual([v["shortTitle"] for v in out["items"]], [None, None])
        self.assertTrue(all("短标题重复" in v["issues"] for v in out["items"]))

    def test_qa_zero_stock_unknown_price_missing_and_ambiguous(self):
        data = request(sku(), sku("2", "M", 0), sku("3", "S", itemNo="A2", writeStatus="unknown"),
                       sku("4", "L", price="0.00"),
                       queries=[{"skuId": "2", "field": "stock"}, {"skuId": "0001", "field": "材质"},
                                {"spec": {"颜色": "蓝", "尺码": "S"}}, {"skuId": "1"},
                                {"itemNo": "A1", "spec": {"尺码": "S"}, "field": "price"}])
        out = run("catalog-qa", data)
        self.assertEqual(out["recommendedRows"], [1])
        self.assertEqual([v["status"] for v in out["answers"]], ["known", "unknown", "ambiguous", "not-found", "known"])
        self.assertEqual(out["answers"][0]["value"], 0)
        self.assertEqual(out["answers"][-1]["value"], "99.00")
        self.assertEqual(out["answers"][2]["rows"], [1, 3])

    def test_qa_does_not_substitute_unknown_stock_or_identifier(self):
        row = sku()
        del row["stock"]
        out = run("catalog-qa", request(row))
        self.assertEqual(out["recommendedRows"], [])
        self.assertEqual(out["answers"][0]["status"], "unknown")
        for query in ({}, {"skuId": "0001", "shopId": "999"}, {"size": "XS"}, {"skuId": 1},
                      {"skuId": "0001", "spec": {}, "field": "token"}):
            with self.subTest(query=query), self.assertRaises(ValueError):
                run("catalog-qa", request(sku(), queries=[query]))

    def test_invalid_input_has_no_side_effect(self):
        for data in (request(sku(), sku()), request(sku(shopId="303")), request(sku(stock=True)),
                     request(sku(title="token=abc")), request(sku(title="电话 13800000000")),
                     request(sku(title="https://example.org")), request(sku(title="=A2"))):
            with self.subTest(data=data), self.assertRaises(ValueError):
                run("copy-check", data)
        with self.assertRaises(ValueError):
            run("publish", request(sku()))

    def test_review_summary_has_stable_id_no_contact_or_repeat(self):
        data = request(review("R1", appeal="审核中", buyer="私人姓名", phone="13800000000"),
                       review("R2", rating="中评", replied=True, hasImage=True),
                       review("R3", rating="好评", replied=True),
                       review("R4", rating="好评", followUp=True))
        out = run("review-desk", data)
        self.assertEqual(out["inspected"], 4)
        self.assertEqual(out["counts"], {"差评": 1, "中评": 1, "好评": 2})
        self.assertEqual([v["row"] for v in out["items"]], [1, 2, 4])
        self.assertEqual(out["items"][0]["appealAction"], "track-original")
        self.assertTrue(out["items"][0]["replyDraft"])
        self.assertIsNone(out["items"][1]["replyDraft"])
        self.assertEqual(out["draftCount"], 2)
        self.assertFalse(out["sent"])
        self.assertNotIn("私人姓名", str(out))
        self.assertNotIn("13800000000", str(out))
        self.assertNotIn("R1", str(out))
        again = run("review-desk", request(*reversed(data["rows"])))
        self.assertEqual(out["items"][0]["taskRef"], again["items"][-1]["taskRef"])

    def test_review_rejects_ambiguous_or_duplicate_ids(self):
        for data in (request(review("R1"), review("R1", replied=True)),
                     request(review("R1", replied=0)), request(review("R1", appeal="未知")),
                     request(review("R1", venderId="777"))):
            with self.subTest(data=data), self.assertRaises(ValueError):
                run("review-desk", data)

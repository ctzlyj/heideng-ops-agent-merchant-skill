"""Synthetic snapshots. No CLI, network, file writes or credentials."""
import copy
import json
import unittest

from heideng_merchant.desk_changes import run


def request(*rows):
    return dict(shopId="103", venderId="202", rows=list(rows))


def row(field="stock", before=10, desired=0, **extra):
    return dict(dict(productId="1000077", skuId="000201", field=field,
                     before=before, desired=desired), **extra)


class ChangeChecks(unittest.TestCase):
    def test_local_cli_route_and_disjoint_formats(self):
        from heideng_merchant.desk import execute
        out = execute("changes", request(row(observed=0, restored=10),
                                        row("categoryId", "123", "124")), None)
        self.assertEqual(out["summary"]["byStage"], {"restored":1, "preflight":1})
        self.assertFalse(out["summary"]["allChangedRowsMatched"])
        self.assertFalse(out["platformVerified"])

    def test_preflight_zero_price_normalization_and_privacy(self):
        data = request(row(), row("price", "29.80", "29.8"), row("title", "旧文案", "新文案"))
        original = copy.deepcopy(data)
        result = run(data)
        self.assertEqual(original, data)
        self.assertEqual(result["status"], "checked")
        self.assertEqual(result["summary"]["changed"], 2)
        self.assertEqual(result["summary"]["observedMatches"], 0)
        self.assertEqual(result["items"][0]["stage"], "preflight")
        self.assertEqual(result["items"][1]["status"], "unchanged")
        self.assertTrue(result["readOnly"])
        self.assertFalse(result["writeAllowed"] or result["submitted"] or result["rollbackPerformed"])
        public = json.dumps(result, ensure_ascii=False)
        for private in ('"1000077"', '"000201"', "29.80", "旧文案", "新文案", '"desired":', '"before":'):
            self.assertNotIn(private, public)
        self.assertEqual(result["items"][0]["skuRef"], result["items"][1]["skuRef"])

    def test_restore_and_unresolved(self):
        data = request(row(observed=0, restored=10), row("price", 8, 9, observed=9),
                       row("itemNo", "A1", "A2", observed=None),
                       row("shortTitle", "旧样例", "新样例", observed="新样例", restored="其他样例"),
                       row("skuStatus", 104, 103, observed=103, restored=None))
        out = run(data)
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["summary"]["restoredMatches"], 1)
        self.assertEqual(out["summary"]["unknown"], 2)
        self.assertEqual(out["recheckFirst"], [3, 5])
        self.assertEqual([v["status"] for v in out["items"]],
                         ["restored-match", "restore-missing", "unknown", "restore-mismatch", "unknown"])
        self.assertFalse(out["complete"])

    def test_drift_remains_visible_even_if_current_value_matches_original(self):
        result = run(request(row(observed=7, restored=10)))
        self.assertTrue(result["items"][0]["restoredMatches"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["items"][0]["status"], "observed-mismatch")
        another = run(request(row(before=0, desired=1, observed=1, restored=0)))
        self.assertEqual(another["summary"]["restoredMatches"], 1)
        self.assertTrue(another["summary"]["allChangedRowsMatched"])
        self.assertTrue(another["complete"])

    def test_identity_and_target_uniqueness(self):
        bad = [request(), request(row(), row("stockNum")), request(row(), row(productId="11")),
               request(row("title","旧","新"), row("title","旧","新",skuId="202")),
               request(row(venderId="300")), request(row(shopId=999)),
               request(row(skuId=None)), request(row(productId="../999")), request(row(skuId=True)),
               request(row(),row(skuId="201")), request(row(unknown=True)),
               dict(request(row()), profile="PRIVATE"), dict(request(row()), shopId=None)]
        for case in bad:
            with self.assertRaises(ValueError) as err:
                run(case)
            self.assertNotIn("PRIVATE", str(err.exception))

    def test_invalid_values_and_wrong_stage(self):
        for case in (row("price", 0, 1), row("price", "5.111", 2), row("price", "1e2", 8),
                     row("price", 1.12, 2), row("price", "NaN", 5), row(before=True),
                     row(desired="0"), row(observed=False), row(observed=-1), row(restored=10),
                     row(observed=None, restored=10), row(stage="restored"), row(stage="mystery"),
                     row(observed=0, stage="preflight"), row("status", 103, 2),
                     row("skuStatus", 103, 101), row("title", "原文", ""),
                     row("itemNo", "原货号", "=CMD()"), row("barcode", "000456", 123),
                     row("attributes", {"颜色":"蓝"}, {"颜色":{"指令":"x"}}),
                     row("regionLimit", ["1"], ["2","2"]), row("madeUp", 0, 3)):
            with self.subTest(case=case), self.assertRaises(ValueError):
                run(request(case))

    def test_multiple_fields_only_use_relevant_comparison(self):
        data = request(row("purchaseLimit", 3, 1), row("regionLimit", ["3","2"], ["2","3"]),
                       row("attributes", {"色":"蓝","版型":"宽"}, {"版型":"宽","色":"蓝"}),
                       row("itemNo","00012","12"), row("barcode","000123","000124"),
                       row("promiseId","111","222"), row("freightTemplateId","41","42"),
                       row("shipFrom","北京","上海"), row("spec",{"尺码":"S"},{"尺码":"M"}),
                       row("warranty","一年","两年"), row("afterService","换新","退款"),
                       row("status",105,103,observed=103,restored=105))
        out = run(data)
        self.assertEqual(out["summary"]["changed"], 10)
        self.assertEqual(out["items"][3]["status"], "planned")
        self.assertTrue(out["complete"])
        self.assertEqual(out["summary"]["restoredMatches"], 1)


if __name__ == "__main__":
    unittest.main()

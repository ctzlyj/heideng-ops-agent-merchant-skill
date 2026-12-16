"""Local worksheet checks. No installation, store or browser required."""
import json
import unittest
from decimal import localcontext
from pathlib import Path

from heideng_merchant.desk_math import worksheet


CASES = json.loads(Path(__file__).with_name("desk_cases.json").read_text(encoding="utf8"))


def request(kind, inputs, **changes):
    scope = dict(shopId="001", venderId="002", currency="CNY", period=["2026-01-01", "2026-01-10"])
    return dict(kind=kind, inputs=inputs, scope=dict(scope, **changes))


class DeskMathTests(unittest.TestCase):
    def test_case_count(self):
        self.assertEqual(len(CASES), 12)
        self.assertTrue(all(len(rows) == 4 for rows in CASES.values()))

    def test_shop_and_dates(self):
        data = CASES["budget"][0]["input"]
        a = worksheet(request("budget", data))
        b = worksheet(request("budget", data, shopId="1"))
        self.assertNotEqual(a["scopeSha256"], b["scopeSha256"])
        self.assertEqual(worksheet(request("budget", data)), a)
        for patch in [dict(shopId=1), dict(venderId="0"), dict(currency="USD"), dict(period=[]),
                      dict(period=["2026-01-11", "2026-01-10"]), dict(period=["2026-02-29"]*2),
                      dict(period=["20260101", "2026-01-01"]), dict(timezone="UTC")]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                worksheet(request("budget", data, **patch))
        with self.assertRaises(ValueError):
            worksheet(request("marketing", CASES["marketing"][0]["input"], period=["2026-01-03"]*2))

    def test_malformed_or_mixed_scope_and_missing_fields(self):
        for bad in [None, 1, [], {}, {"kind": "budget", "inputs": {}}, request([], {}),
                    request("no-such-worksheet", {}), request("plan", None),
                    request("refund", {"refunds": [{"id":"r", "amount":"1", "status":"paid", "shopId":"33"}]}),
                    request("adviser", dict(CASES["adviser"][0]["input"], currency="USD"))]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                worksheet(bad)
        for kind, cases in CASES.items():
            for k in cases[0]["input"]:
                d = cases[0]["input"].copy()
                del d[k]
                with self.subTest(kind=kind, field=k), self.assertRaises(ValueError):
                    worksheet(request(kind, d))

    def test_money_format_and_precision(self):
        base = CASES["budget"][0]["input"]
        for value in [False, 2, 3.11, None, "1.", ".99", "1.123", "1e2", "1,999", "-0", "+3", " NaN", "１", "2"*90]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                worksheet(request("budget", dict(base, spent=value)))
        with localcontext() as ctx:
            ctx.prec = 3
            data = dict(CASES["discount"][0]["input"], price="0.03", quantity=1, rate="0.5", coupon="0")
            self.assertEqual(worksheet(request("discount", data))["result"], {"total":"0.02", "applied":False})
            data = dict(CASES["bid"][0]["input"], clicks=3, conversionRevenue="1.00", targetRoi="1")
            self.assertEqual(worksheet(request("bid", data))["result"]["ceiling"], "0.33")
            data = dict(CASES["adviser"][0]["input"], clicks=1, impressions=32)
            self.assertEqual(worksheet(request("adviser", data))["result"]["ctr"], "0.0313")

    def test_duplicate_keys_and_invalid_forms(self):
        for kind, values in [
            ("refund", {"refunds":[{"id":v,"amount":"1","status":"paid"} for v in ("41",41)]}),
            ("refund", {"refunds":[{"id":"X","amount":"1","status":"unknown"}]}),
            ("pack", {"lines":[{"order":"A","sku":v,"quantity":1} for v in ("1","１")]}),
            ("pack", {"lines":[{"order":"A","sku":"B","quantity":True}]}),
            ("pack", {"lines":[]}), ("freight", {"shipments":[None]}),
            ("discount", dict(CASES["discount"][0]["input"], rate=0.9)),
            ("discount", dict(CASES["discount"][0]["input"], rate="1.1")),
            ("plan", dict(CASES["plan"][0]["input"], enabled=1)),
            ("parcel", dict(CASES["parcel"][0]["input"], delivered=0)),
            ("bid", dict(CASES["bid"][1]["input"], targetRoi="0")),
        ]:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                worksheet(request(kind, values))

    def test_privacy_and_midnight(self):
        marker = "private-order-812"
        data = {"lines":[{"order":marker, "sku":"01", "quantity":1}]}
        self.assertNotIn(marker, json.dumps(worksheet(request("pack", data))))
        with self.assertRaises(ValueError) as caught:
            worksheet(request("pack", {"lines":data["lines"]*2}))
        self.assertNotIn(marker, str(caught.exception))
        for hour, active in (("21:59",False),("22:00",True),("00:00",True),("01:59",True),("02:00",False)):
            d = dict(CASES["plan"][0]["input"], asOf=hour, enabled=False)
            self.assertEqual(worksheet(request("plan", d))["result"], dict(inWindow=active, shouldRun=False))


def case_test(kind, row):
    def test(self):
        data = request(kind, row["input"])
        if row.get("error"):
            with self.assertRaises(ValueError):
                worksheet(data)
            return
        result = worksheet(data)
        self.assertEqual(result["status"], "checked")
        self.assertEqual(result["source"], "local-input")
        self.assertIs(result["readOnly"], True)
        self.assertIs(result["writeAllowed"], False)
        self.assertEqual(result["kind"], kind)
        self.assertEqual(result["result"], row["expected"])
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
    return test


for name, samples in CASES.items():
    for number, sample in enumerate(samples, 1):
        setattr(DeskMathTests, f"test_{name}_{number}", case_test(name, sample))

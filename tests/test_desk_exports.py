import csv
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from heideng_merchant.desk_exports import export
from heideng_merchant.desk_client import shop_key
from heideng_merchant.safety import SafetyError
from heideng_merchant import shop_reports, shop_catalog
from tests.test_shop_reports import Fake, SCOPE, page, order, account, batch, kpi
from tests.test_shop_catalog import ONE, product, sku


def reports(action="orders", req=SCOPE, fail=False):
    sample = page(order(), order(1, orderStatus="TRADE_CANCELED", paymentInfo={}, skuItemInfoList=[]))
    client = Fake(sample, ValueError("private") if fail else page(account()), batch(kpi()))
    report = shop_reports.run(action, req, client)
    return dict(report, identityChecked=True, shop=shop_key(req))


def catalog():
    response = shop_catalog.run("catalog", ONE, Fake(product(title="=SECRET()"), page(sku())))
    return dict(response, identityChecked=True, shop=shop_key(ONE))


class ExportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)

    def check_files(self, receipt):
        self.assertRegex(receipt["batch"], "^[0-9a-f]{32}$")
        out = {}
        for item in receipt["files"]:
            path = self.state / "desk-exports" / receipt["batch"] / item["name"]
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(sha256(raw).hexdigest(), item["sha256"])
            self.assertNotIn(b"SECRET", raw)
            self.assertNotIn(b"PRIVATE", raw)
            self.assertNotIn(b"123456789000", raw)
            self.assertNotIn(b"jfs/", raw)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
            self.assertEqual(len(rows), item["rows"] + 1)
            self.assertTrue(all(not c.startswith(("=", "@", "-", "+")) for r in rows for c in r))
            out[item["name"]] = rows[1:]
        return out

    def test_catalog_allowlist_and_readback(self):
        receipt = export(self.state, "catalog", catalog())
        self.assertEqual(set(receipt), {"batch", "files"})
        out = self.check_files(receipt)
        self.assertEqual(set(out), {"products.csv", "skus.csv", "galleries.csv"})
        self.assertEqual(out["products.csv"][0][-3:], ["1", "1", "1"])
        self.assertEqual(out["skus.csv"][0][4], "103")
        self.assertEqual(out["galleries.csv"][0][-2], "2")
        self.assertEqual(len({rows[0][2] for rows in out.values()}), 1)

    def test_order_separation_and_cancelled_nulls(self):
        report = reports()
        out = self.check_files(export(self.state, "orders", report))
        self.assertEqual(out["orders.csv"][0][-5:], ["1", "2", "是", "是", "是"])
        self.assertEqual(out["orders.csv"][1][-5:], ["", "", "否", "否", "是"])
        self.assertNotIn("123456789000", json.dumps(report["orders"]["records"]))
        alternate = reports(req=dict(SCOPE, shopId="777"))
        self.assertNotEqual(report["orders"]["records"][0]["orderRef"],
                            alternate["orders"]["records"][0]["orderRef"])

    def test_daily_uses_complete_segments_only(self):
        full = export(self.state, "daily", reports("daily"))
        self.assertEqual(set(self.check_files(full)), {"orders.csv", "service.csv"})
        partial = export(self.state, "daily", reports("daily", fail=True))
        self.assertEqual(set(self.check_files(partial)), {"orders.csv"})
        self.assertNotEqual(full["batch"], partial["batch"])
        incomplete = reports("daily")
        incomplete["orders"]["complete"] = False
        self.assertEqual(set(self.check_files(export(self.state, "daily", incomplete))), {"service.csv"})

    def test_invalid_inputs_fail_before_directory_creation(self):
        original = reports()
        for change in (dict(identityChecked=1), dict(writeAllowed=True), dict(readOnly=False),
                       dict(shop="0"*16), dict(date="=SECRET"), dict(window={})):
            with self.assertRaises(ValueError):
                export(self.state, "orders", dict(original, **change))
        for key, value in (("orderRef", "=SECRET"), ("status", "+secret"),
                           ("units", -1), ("hasWaybill", "@secret")):
            data = reports()
            data["orders"]["records"][0][key] = value
            with self.assertRaises(ValueError):
                export(self.state, "orders", data)
        with self.assertRaises(ValueError):
            export(self.state, "workflow", original)
        with self.assertRaises(ValueError):
            export(self.state, "catalog", dict(catalog(), complete=False))
        self.assertFalse((self.state / "desk-exports").exists())

    def test_same_batch_never_overwrites(self):
        data = reports()
        with patch("heideng_merchant.desk_exports.uuid.uuid4") as new_id:
            new_id.return_value.hex = "a"*32
            first = export(self.state, "orders", data)
            with self.assertRaises(FileExistsError):
                export(self.state, "orders", data)
            self.check_files(first)

    def test_no_receipt_on_readback_failure_or_link(self):
        with patch.object(Path, "read_bytes", return_value=b"\xef\xbb\xbfBAD"):
            with self.assertRaises(ValueError):
                export(self.state, "orders", reports())
        with patch("heideng_merchant.safety.is_linked", side_effect=lambda p: p.name == "desk-exports"):
            with self.assertRaises(SafetyError):
                export(self.state, "orders", reports())

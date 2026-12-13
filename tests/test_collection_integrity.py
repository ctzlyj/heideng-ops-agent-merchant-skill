"""Synthetic, offline coverage of the collection package, verification and delivery stages."""
from contextlib import redirect_stdout
from hashlib import sha256
import importlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ("mature/collection/scripts" if (ROOT / "heideng_merchant").is_dir() else "scripts")


class CollectionIntegrity(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output = home / "output"
        output.mkdir()
        self.enterContext(patch.dict(os.environ, HEIDENG_MERCHANT_HOME=str(home), JD_COLLECTOR_ROOT=str(output),
                                     HEIDENG_COLLECTION_ROOT=str(output)))
        for key in ("JD_COLLECTOR_STATE_DIR", "HEIDENG_COLLECTION_STATE_DIR", "JD_COLLECTOR_PRIOR_RECEIPTS"):
            os.environ.pop(key, None)
        self.enterContext(patch.object(sys, "argv", ["fixture", "--root", str(output)]))
        self.enterContext(patch.object(sys, "path", [str(SCRIPTS), *sys.path]))
        self.enterContext(patch.dict(sys.modules))
        for script in SCRIPTS.glob("*.py"):
            sys.modules.pop(script.stem, None)
        self.enterContext(patch("requests.get", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("network forbidden")))
        self.pack = importlib.import_module("package_live")
        self.verify = importlib.import_module("verify_batch")
        self.deliver = importlib.import_module("deliver_batch")
        self.stage = self.pack.STAGE
        self.save = self.pack.atomic_json
        self.enterContext(redirect_stdout(StringIO()))
        self.save(self.stage/"keyword_tasks.json", {"samples": [{"pid":"101", "row":2}, {"pid":"103", "row":3}]})
        url = "https://example.invalid/fixture.jpg"
        image = BytesIO()
        Image.new("RGB", (3,3), "blue").save(image, format="JPEG")
        self.pack.CACHE.mkdir(parents=True, exist_ok=True)
        (self.pack.CACHE / (sha256(url.encode()).hexdigest()+".jpg")).write_bytes(image.getvalue())
        options = [{"dim":1, "buttons":[{"no":i, "skuList":[sku], "text":sku}
                                        for i,sku in enumerate(("101","102"),1)]}]
        for sku in ("101","102","103"):
            spu = "501" if sku != "103" else "502"
            row = dict(ok=True, login=True, responseSku=sku, title="Test "+spu, pp="9.99", realSpuId=spu,
                       colorSize=options if sku != "103" else [], carousel=[{"u":url,"v":[]}])
            self.save(self.stage/"data"/(sku+".json"), dict(source="live_native_page", data=row))
            self.save(self.stage/"details_ordered"/(spu+".json"), [])

    def package(self):
        self.pack.main()
        return self.pack.load(self.stage/"package_report.json")

    def test_workbook_failure_does_not_lose_next_product(self):
        self.isolate_failure("write_workbook")

    def test_finalization_failure_does_not_lose_next_product(self):
        self.isolate_failure("finalize")

    def isolate_failure(self, method):
        original = getattr(self.pack, method)
        def fail_first(plan):
            if "101" in Path(plan.get("output") or plan["temp"]).parts:
                raise ValueError("BROKEN_FIXTURE")
            return original(plan)
        with patch.object(self.pack, method, side_effect=fail_first):
            report = self.package()
        self.assertEqual([r["state"] for r in report], ["MATERIAL_ERROR", "COMPLETE"])
        self.assertFalse((self.stage/"receipts/101.json").exists())
        self.assertEqual(self.verify.run()["counts"], {"PACKAGING_PENDING":1,"VERIFIED":1})
        self.assertTrue(self.verify_after_resume()["complete"])

    def verify_after_resume(self):
        self.package()
        return self.verify.run()

    def test_corrupt_metadata_never_leaves_the_old_green_report(self):
        self.assertTrue(self.verify_after_resume()["complete"])
        (self.stage/"packages/101/package_metadata.json").write_text("{", encoding="utf8")
        self.verify.run()
        report = self.pack.load(self.stage/"independent_validation.json")
        self.assertFalse(report["complete"])
        self.assertEqual(report["counts"], {"VALIDATION_ERROR":1,"VERIFIED":1})
        self.assertEqual([r["pid"] for r in self.deliver.verified_items(report,self.stage,self.pack.ROOT)],["103"])

    def test_truncated_workbook_and_metadata_cannot_match_by_prefix(self):
        self.assertTrue(self.verify_after_resume()["complete"])
        path = self.stage/"packages/101/package_metadata.json"
        meta = self.pack.load(path)
        meta["variants"].pop()
        self.save(path,meta)
        workbook = Path(meta["finalFolder"])/"商品信息.xlsx"
        book = load_workbook(workbook)
        book.active.delete_rows(3)
        book.save(workbook)
        book.close()
        row = self.verify.run()["results"][0]
        self.assertEqual((row["state"],row["error"]), ("VALIDATION_ERROR","WORKBOOK_SKU_COUNT_MISMATCH"))

    def test_source_price_wins_over_matching_workbook_and_metadata(self):
        self.assertTrue(self.verify_after_resume()["complete"])
        path = self.stage/"packages/101/package_metadata.json"
        meta = self.pack.load(path)
        meta["arrivalPrices"]["101"] = "88"
        self.save(path, meta)
        workbook = Path(meta["finalFolder"])/"商品信息.xlsx"
        book = load_workbook(workbook)
        book.active.cell(2,8).value = 88
        book.save(workbook)
        book.close()
        self.pack.verify_table(workbook,meta)
        report = self.verify.run()
        self.assertFalse(report["complete"])
        self.assertEqual(report["results"][0]["error"], "FULL_ROW_CONTENT_MISMATCH")
        self.assertEqual(report["results"][1]["state"], "VERIFIED")

    def test_intact_workbook_does_not_excuse_changed_metadata(self):
        self.assertTrue(self.verify_after_resume()["complete"])
        path = self.stage/"packages/101/package_metadata.json"
        source = self.pack.load(path)
        for key, value in (("arrivalPrices","88"), ("priceSources","different-source")):
            with self.subTest(field=key):
                changed = dict(source)
                changed[key] = dict(source[key], **{"101":value})
                self.save(path,changed)
                row = self.verify.run()["results"][0]
                self.assertEqual(row["error"],"SKU_METADATA_MISMATCH")
                self.assertFalse(row["complete"])

    def test_foreign_spu_and_incomplete_axis_do_not_supply_prices(self):
        path = self.stage/"data/102.json"
        record = self.pack.load(path)
        record["data"]["realSpuId"] = "502"
        self.save(path,record)
        self.assertNotEqual(self.package()[0]["state"], "COMPLETE")
        self.assertFalse(self.verify.run()["complete"])
        self.assertFalse((self.stage/"receipts/101.json").exists())
        record["data"]["realSpuId"] = "501"
        self.save(path,record)
        source = self.stage/"data/101.json"
        record = self.pack.load(source)
        record["data"]["colorSize"].append({"dim":2, "buttons":[
            {"no":1,"skuList":["101","102","104"],"text":"bundle"}]})
        self.save(source,record)
        self.assertNotEqual(self.package()[0]["state"], "COMPLETE")
        self.assertFalse(self.verify.run()["complete"])

    def test_a_contradictory_verified_row_is_not_deliverable(self):
        report = self.verify_after_resume()
        report["results"][0]["complete"] = False
        coverage = self.deliver.batch_coverage(report,self.stage)
        self.assertFalse(coverage["complete"])
        self.assertEqual(coverage["verifiedProducts"],1)
        self.assertEqual([r["pid"] for r in self.deliver.verified_items(report,self.stage,self.pack.ROOT)],["103"])

    def test_changed_metadata_or_workbook_requires_verification_before_delivery(self):
        report = self.verify_after_resume()
        folder = Path(report["results"][0]["folder"])
        for file in (self.stage/"packages/101/package_metadata.json", folder/"商品信息.xlsx"):
            with self.subTest(file=file.name):
                original = file.read_bytes()
                file.write_bytes(original+b" ")
                with self.assertRaisesRegex(ValueError, "PACKAGE_CHANGED_SINCE_VERIFICATION"):
                    self.deliver.verified_items(report,self.stage,self.pack.ROOT)
                file.write_bytes(original)
        self.assertEqual(len(self.deliver.verified_items(report,self.stage,self.pack.ROOT)), 2)

    def test_other_products_receipt_cannot_prove_coverage(self):
        self.assertTrue(self.verify_after_resume()["complete"])
        path = self.stage/"receipts/101.json"
        receipt = self.pack.load(path)
        for change in (dict(state="PENDING"), dict(sourceSku="103")):
            self.save(path, dict(receipt, **change))
            self.assertEqual(self.verify.run()["counts"], {"VALIDATION_ERROR":1, "VERIFIED":1})

    def test_empty_scope_is_not_success(self):
        self.save(self.stage/"keyword_tasks.json", {})
        self.assertFalse(self.verify.run()["complete"])


if __name__ == "__main__":
    unittest.main()

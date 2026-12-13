"""Synthetic receipts at the actual photo listing publication and recovery boundary."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mature/listing/scripts"))
import photo_listing as photo


class PhotoRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = self.root / ".publish"
        self.state = self.root / "state.json"
        store = dict(shopId="111", venderId="222", shopName="Sample", profile="sample-shop")
        self.manifest = dict(schemaVersion=photo.SCHEMA_VERSION, store=store, timings={}, title="Sample")
        photo.atomic_json(self.root / "manifest.json", self.manifest)
        photo.atomic_json(self.root / "listing.json", {"product": {"itemNumber":"TEST-01"}})
        photo.atomic_json(self.runtime / "publish-body.json", {"schema":"[]"})
        self.prepared = dict(itemNumber="TEST-01", reviewDigest="approved",
                             listingSha256=photo.sha(self.root / "listing.json"),
                             bodySha256=photo.sha(self.runtime / "publish-body.json"))
        photo.atomic_json(self.runtime / "prepared.json", self.prepared)
        photo.atomic_json(self.runtime / "validation-response.json", {"success":True,"data":{}})
        self.enterContext(patch.object(photo, "verify_store", return_value=store))
        self.enterContext(patch.object(photo, "check_review", side_effect=lambda path, digest:photo.read_manifest(path)))
        self.enterContext(patch.object(photo.cli, "check_publish_body"))
        self.lookup = self.enterContext(patch.object(photo.pipeline,"find_existing_product",return_value=None))
        self.listed = self.enterContext(patch.object(photo.pipeline,"list_products",return_value=[]))
        self.write = self.enterContext(patch.object(photo.cli,"run_jdo_large"))
        self.get = self.enterContext(patch.object(photo.cli,"get",side_effect=AssertionError("unexpected query")))
        self.enterContext(patch.object(photo.cli,"run_jdo",side_effect=AssertionError("network forbidden")))

    def submit(self):
        return photo.publish_package(self.root, confirm="PUBLISH_TO_JD", digest="approved")

    def rejection(self, **extra):
        response = dict(success=False, errorList=[{"code":"1010300506","message":"synthetic"}], **extra)
        with self.assertRaises(photo.cli.JdoError) as caught:
            photo.cli.parse_response(json.dumps(response), method="POST", url="/rest/sp-product/v0/product-applies")
        return caught.exception

    def test_empty_search_after_lost_response_never_clears_unknown(self):
        self.write.side_effect = TimeoutError()
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        original = self.state.read_bytes()
        self.assertEqual(photo.load(self.state)["status"], "UNKNOWN")
        with self.assertRaises(photo.ReconcileRequired):
            photo.confirm_not_created(self.root,reason="empty seller catalogue")
        self.assertEqual(self.state.read_bytes(),original)
        self.lookup.return_value={"itemNum":"TEST-01","productId":321}
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        self.write.assert_called_once()
        self.assertNotIn("productId",photo.read_manifest(self.root))

    def test_numeric_error_or_issued_id_is_not_proof_of_rejection(self):
        for failure in [photo.cli.JdoError("1010300506 timeout"), self.rejection(data={"applyId":901}),
                        self.rejection(partial=True)]:
            with self.subTest(failure=failure):
                self.state.unlink(missing_ok=True)
                self.write.side_effect = failure
                with self.assertRaises(photo.ReconcileRequired):
                    self.submit()
                self.assertEqual(photo.load(self.state)["status"],"UNKNOWN")

    def test_legacy_absence_cannot_reopen_submission(self):
        photo.atomic_json(self.state, dict(status="REJECTED_CONFIRMED",itemNumber="TEST-01"))
        photo.atomic_json(self.runtime / "no-product-evidence.json", dict(previousStatus="UNKNOWN",matches=[]))
        self.write.side_effect = TimeoutError()
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        self.write.assert_not_called()

    def test_bound_explicit_refusal_can_be_checked_before_a_corrected_submission(self):
        self.write.side_effect = self.rejection()
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        self.assertEqual(photo.load(self.state)["status"],"REJECTED")
        self.listed.return_value = [{"productId":999,"productName":"Sample","itemNum":"TEST-01"}]
        with self.assertRaises(photo.ReconcileRequired):
            photo.confirm_not_created(self.root,reason="checked")
        self.assertEqual(photo.load(self.state)["status"],"REJECTED")
        self.listed.return_value = []
        photo.confirm_not_created(self.root,reason="permission fixed")
        self.assertEqual(photo.load(self.state)["status"],"REJECTED_CONFIRMED")
        self.assertTrue(self.listed.call_args.kwargs.get("require_success"))
        self.assertEqual(self.write.call_count,1)
        self.write.side_effect = TimeoutError()
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        self.assertEqual(self.write.call_count,2)
        self.assertEqual(photo.load(self.state)["status"],"UNKNOWN")

    def test_apply_only_receipt_uses_original_application(self):
        self.write.return_value = {"success":True,"data":{"applyId":901}}
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        self.assertEqual(str(photo.load(self.state).get("applyId")),"901")
        self.get.side_effect = None
        self.get.return_value = {"success":True,"data":{"applyInfo":{"applyId":901,"draftComputeStatus":2},
                                                      "productInfo":{"productId":321}}}
        with patch.object(photo,"verify_package",return_value={"status":"VERIFIED"}) as verify:
            self.submit()
            verify.assert_called_once()
        self.assertEqual(str(self.get.call_args.args[2]["applyId"]),"901")
        self.write.assert_called_once()
        saved=photo.read_manifest(self.root)
        self.assertEqual((saved["productId"],saved["applyId"]),(321,"901"))

    def test_mixed_result_is_not_success_and_is_not_replayed(self):
        self.write.return_value = {"success":True,"data":{"productId":321,"applyId":901,"complete":False}}
        with patch.object(photo,"verify_package",return_value={"status":"VERIFIED"}) as check:
            for _ in range(2):
                with self.assertRaises(photo.ReconcileRequired):
                    self.submit()
            check.assert_not_called()
        self.write.assert_called_once()
        self.assertNotIn("productId",photo.read_manifest(self.root))

    def test_recovery_rejects_a_receipt_from_a_changed_request(self):
        self.write.return_value = {"success":True,"data":{"applyId":901}}
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        photo.atomic_json(self.runtime/"publish-body.json", {"schema":"different"})
        with self.assertRaises(photo.ReconcileRequired):
            photo.reconcile_package(self.root)
        self.get.assert_not_called()
        self.write.assert_called_once()

    def test_missing_refusal_or_changed_shop_cannot_authorize_retry(self):
        self.write.side_effect = self.rejection()
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        photo.confirm_not_created(self.root,reason="permission fixed")
        self.manifest["store"]["shopId"] = "333"
        photo.atomic_json(self.root/"manifest.json",self.manifest)
        with self.assertRaises(photo.ReconcileRequired):
            self.submit()
        self.write.assert_called_once()

    def test_other_application_cannot_reject_or_verify_this_one(self):
        self.manifest.update(productId=321, applyId="901")
        photo.atomic_json(self.root/"manifest.json",self.manifest)
        for pid, apply_id, code in [(321,902,3),(321,902,2),(322,901,2),(321,None,2),(321,901,None)]:
            with self.subTest(product=pid,apply=apply_id,code=code):
                self.get.side_effect = [dict(success=True,data=dict(
                    applyInfo=dict(applyId=apply_id,draftComputeStatus=code),productInfo=dict(productId=pid)))]
                with self.assertRaises(photo.ReconcileRequired):
                    photo.verify_package(self.root,attempts=1,interval=0)
                self.assertEqual(self.get.call_args.args[2]["applyId"],"901")
                self.assertEqual(photo.read_manifest(self.root),self.manifest)
        self.write.assert_not_called()

    def test_matching_original_rejection_is_reported(self):
        self.manifest.update(productId=321, applyId="901")
        photo.atomic_json(self.root/"manifest.json",self.manifest)
        self.get.side_effect = [dict(success=True,data=dict(
            applyInfo=dict(applyId=901,draftComputeStatus=3),productInfo=dict(productId=321)))]
        with self.assertRaises(ValueError):
            photo.verify_package(self.root,attempts=1,interval=0)
        self.assertEqual(self.get.call_args.args[2]["applyId"],"901")
        self.assertEqual(photo.read_manifest(self.root)["status"],"PRODUCT_APPLY_REJECTED")
        self.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()

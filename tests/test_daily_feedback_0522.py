"""Synthetic TDD regressions for daily feedback batch 1333-1535 (v0.5.22)."""
import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import requests
from PIL import Image

from heideng_merchant.state import FileLock
from tests.test_daily_feedback_0512 import load_refresh
from tests.test_mature_listing import module as listing_module

ROOT = Path(__file__).resolve().parents[1]


class DailyFeedback0522Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_file_lock_retries_transient_permission_error_on_open_and_serializes_threads(self):
        lock_path = self.tmp / "uploads.lock"
        original_open = Path.open
        attempts = {"count": 0}

        def flaky_open(path_obj, *args, **kwargs):
            if Path(path_obj).resolve() == lock_path.resolve():
                attempts["count"] += 1
                if attempts["count"] <= 2:
                    err = PermissionError(13, "synthetic sharing violation")
                    err.winerror = 32
                    raise err
            return original_open(path_obj, *args, **kwargs)

        with patch.object(Path, "open", flaky_open):
            with FileLock(lock_path, timeout=1.0):
                self.assertTrue(lock_path.exists())
        self.assertGreaterEqual(attempts["count"], 3)

        # Verify concurrent threads share the same lock cleanly without PermissionError
        counter = {"value": 0}

        def worker():
            for _ in range(15):
                with FileLock(lock_path, timeout=2.0):
                    cur = counter["value"]
                    counter["value"] = cur + 1

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for fut in [pool.submit(worker) for _ in range(6)]:
                fut.result()
        self.assertEqual(counter["value"], 90)

    def test_run_jdo_large_prefers_official_cli_body_file_before_python312_bridge(self):
        cli = listing_module("jdo_listing_mvp")
        probe = listing_module("jdo_bridge_probe")
        cli._BODY_FILE_SUPPORT.clear()

        big_body = json.dumps({"note": "x" * 35000})
        self.assertTrue(probe.needs_bridge(big_body))

        fake_exe = self.tmp / "jdo-cli.exe"
        fake_exe.write_bytes(b"fake-cli")
        observed_calls = []

        def fake_subprocess(cmd, **kwargs):
            observed_calls.append(cmd)
            if cmd[1:] == ["invoke", "--help"]:
                return NS(
                    returncode=0,
                    stdout=b"options:\n  --body BODY\n  --body-file PATH|-\n",
                    stderr=b"",
                )
            self.assertIn("--body-file", cmd)
            self.assertNotIn("--body", cmd)
            body_file = Path(cmd[cmd.index("--body-file") + 1])
            self.assertEqual(body_file.read_text(encoding="utf-8"), big_body)
            return NS(
                returncode=0,
                stdout=json.dumps({"success": True, "data": {"ok": True}}).encode("utf-8"),
                stderr=b"",
            )

        with patch.dict(os.environ, {"JDO_CLI_PATH": str(fake_exe)}), \
             patch.object(cli, "active_jdo_profile", return_value="merchant-test"), \
             patch.object(cli, "recheck_verified_jdo_store"), \
             patch.object(probe, "find_bridge_python", side_effect=AssertionError("should not need 3.12 bridge")), \
             patch.object(cli.subprocess, "run", side_effect=fake_subprocess):
            reply = cli.run_jdo_large(
                url="/rest/sp-product/v0/product-schemas/validations",
                method="POST",
                body_text=big_body,
                skill_id="jdo-product-publish",
                yes=True,
            )
        self.assertEqual(reply["data"], {"ok": True})
        self.assertTrue(any("--body-file" in c for c in observed_calls))

        # Older CLI without --body-file falls back to the 3.12 bridge as before
        cli._BODY_FILE_SUPPORT.clear()
        with patch.dict(os.environ, {"JDO_CLI_PATH": str(fake_exe)}), \
             patch.object(cli, "active_jdo_profile", return_value="merchant-test"), \
             patch.object(cli, "recheck_verified_jdo_store"), \
             patch.object(cli.subprocess, "run", return_value=NS(returncode=0, stdout=b"  --body BODY\n", stderr=b"")), \
             patch.object(probe, "find_bridge_python", return_value=None):
            with self.assertRaises(cli.JdoError):
                cli.run_jdo_large(
                    url="/rest/sp-product/v0/product-schemas/validations",
                    method="POST",
                    body_text=big_body,
                    skill_id="jdo-product-publish",
                    yes=True,
                )

    def test_collect_source_handles_d3_desc_404_with_status_and_optional_fallback(self):
        mover = listing_module("jd_product_mover")

        item_only = {
            "item": {
                "venderID": "10",
                "category": [1, 2, 35381],
                "brandName": "",
                "image": ["jfs/main1.jpg", "jfs/main2.jpg"],
                "newColorSize": [
                    {"skuId": "100001234567", "1": "黑色", "imagePath": "jfs/sku1.jpg"},
                    {"skuId": "100001234568", "1": "白色", "imagePath": "jfs/main1.jpg"},
                ],
                "saleProp": {"1": "颜色"},
            }
        }
        item_info = {
            "product": {
                "skuId": "100001234567",
                "popPid": "90001",
                "venderId": "10",
                "skuName": "合成测试商品",
                "brandId": -1,
                "imageurl": "jfs/sku1.jpg",
            },
            "priceFloor": {"ext": {"jdPrice": "68.00"}},
        }
        page_html = (
            f"<html><script>window._itemOnly = ({json.dumps(item_only)});"
            f"window._itemInfo = ({json.dumps(item_info)});</script></html>"
        )

        client = mover.HttpClient(timeout=5, retries=4)
        desc_attempts = {"count": 0}

        def fake_get(url, timeout=None, headers=None):
            if "d.3.cn/desc/" in url:
                desc_attempts["count"] += 1
                resp = requests.Response()
                resp.status_code = 404
                resp.url = url
                resp._content = b"Not Found"
                return resp
            resp = requests.Response()
            resp.status_code = 200
            resp.url = url
            resp._content = page_html.encode("utf-8")
            return resp

        with patch.object(client.session, "get", side_effect=fake_get), \
             patch.object(mover.time, "sleep", side_effect=AssertionError("404 must not backoff-retry")):
            no_fb = mover.collect_source("https://item.jd.com/100001234567.html", client)
            self.assertEqual(desc_attempts["count"], 1)
            self.assertEqual(no_fb["detailSourceStatus"], "unavailable-http-404")
            self.assertEqual(no_fb["detailImageUrls"], [])

            with_fb = mover.collect_source(
                "https://item.jd.com/100001234567.html",
                client,
                detail_fallback="main-images",
            )
            self.assertEqual(with_fb["detailSourceStatus"], "fallback-main-images")
            self.assertEqual(len(with_fb["detailImageUrls"]), 3)
            self.assertIn("https://img10.360buyimg.com/n1/s800x800_jfs/sku1.jpg", with_fb["detailImageUrls"])

    def test_compare_preupload_qa_includes_detail_only_refresh_products_and_slots(self):
        compare = load_refresh("compare")
        run = self.tmp / "run-detail-qa"
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        (run / "job.json").write_text(
            json.dumps({"shopName": "合成细节店", "venderId": 77, "profile": "pop-synth", "scope": "detail"}),
            encoding="utf-8",
        )
        Image.new("RGB", (800, 1200), (200, 180, 160)).save(run / "sources/dsrc1.img", format="PNG")
        Image.new("RGB", (1024, 1536), (120, 160, 210)).save(run / "generated/dgen1.png", format="PNG")
        Image.new("RGB", (800, 800), (190, 190, 190)).save(run / "sources/dsrc2.img", format="PNG")
        Image.new("RGB", (2048, 2048), (110, 150, 200)).save(run / "generated/dgen2.png", format="PNG")
        (run / "plan-batch.json").write_text(
            json.dumps({
                "scopes": ["detail"],
                "products": [{
                    "productId": 3001,
                    "title": "合成纯详情测试商品",
                    "positions": [],
                    "detailImages": [
                        {"key": "dgen1", "sourceKey": "dsrc1", "currentUrl": "jfs/old1.jpg"},
                        {"key": "dgen2", "sourceKey": "dsrc2", "currentUrl": "jfs/old2.jpg"},
                    ],
                }],
            }),
            encoding="utf-8",
        )

        compare.main(["compare.py", str(run), "--qa-checklist"])
        qa = json.loads((run / "comparisons/preupload-qa.json").read_text(encoding="utf-8"))
        self.assertEqual(qa["comparedProducts"], 1)
        self.assertEqual(qa["comparedSlots"], 2)
        self.assertEqual(len(qa["slots"]), 2)
        self.assertTrue(any(s.endswith("3001-detail-compare.png") for s in qa["comparisonSheets"]))
        self.assertEqual([s["group"] for s in qa["slots"]], ["detail", "detail"])
        self.assertEqual(qa["slots"][0]["beforeSize"], [800, 1200])
        self.assertEqual(qa["slots"][0]["afterSize"], [1024, 1536])

    def test_verify_detail_patch_respects_mobile_desc_use_flag_zero_without_relaxing_enabled_check(self):
        load_refresh("_common")
        detail_patch = load_refresh("detail_patch_update")
        url_map = {"jfs/old1.jpg": "https://img10.360buyimg.com/imgzone/jfs/new1.jpg"}
        before = {
            "productInfo": {
                "productId": 5001,
                "productDetailDesc": {
                    "desc": '<p><img src="https://img10.360buyimg.com/imgzone/jfs/old1.jpg"/></p>',
                    "mobileDesc": '<p><img src="https://img10.360buyimg.com/imgzone/jfs/old1.jpg"/></p>',
                    "mobileDescUseFlag": 0,
                },
            }
        }
        after_omitted_mobile = {
            "productInfo": {
                "productId": 5001,
                "productDetailDesc": {
                    "desc": '<p><img src="https://img10.360buyimg.com/imgzone/jfs/new1.jpg"/></p>',
                    "mobileDescUseFlag": 0,
                },
            }
        }
        self.assertEqual(detail_patch.verify_detail_patch(before, after_omitted_mobile, url_map), [])

        # When mobileDescUseFlag is enabled (1), missing mobileDesc in readback MUST still fail
        before_enabled = {
            "productInfo": {
                "productId": 5001,
                "productDetailDesc": {
                    **before["productInfo"]["productDetailDesc"],
                    "mobileDescUseFlag": 1,
                },
            }
        }
        self.assertIn("mobileDesc disappeared", detail_patch.verify_detail_patch(before_enabled, after_omitted_mobile, url_map))

    def test_generate_unit_quote_only_works_before_batch_quote_exists_and_still_guards_execution(self):
        gen = load_refresh("generate")
        common = load_refresh("_common")
        run = self.tmp / "run-unit-quote"
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        common.save_json(run / "job.json", {"profile": "pop-synth", "venderId": 12, "shopName": "合成图店", "productIds": [901]})
        Image.new("RGB", (64, 64), (100, 120, 140)).save(run / "sources/u1.img", format="PNG")
        Image.new("RGB", (64, 64), (140, 120, 100)).save(run / "sources/u2.img", format="PNG")
        common.save_json(
            run / "plan-batch.json",
            {
                "tasks": {
                    "u1": {"key": "u1", "sourceKey": "u1", "productId": 901, "scope": "detail", "currentUrl": "jfs/u1.jpg"},
                    "u2": {"key": "u2", "sourceKey": "u2", "productId": 901, "scope": "detail", "currentUrl": "jfs/u2.jpg"},
                },
                "products": [{"productId": 901, "title": "合成商品", "positions": []}],
            },
        )
        common.save_json(run / "host-prompts.json", {"u1": "设计第一张样张图"})

        # Before image-quote.json exists, --unit u1 without --quote-only still blocks
        with self.assertRaisesRegex(ValueError, "沿用原批次"):
            gen.main(["generate.py", str(run), "--unit", "u1"])

        # Before image-quote.json exists, --unit u1 --quote-only succeeds and writes scoped quote
        gen.main(["generate.py", str(run), "--unit", "u1", "--quote-only"])
        quote = common.load_json(run / "image-quote.json")
        self.assertEqual(quote["units"], ["u1"])
        self.assertEqual(quote["newImageCount"], 1)

        # Once image-quote.json exists with both u1 and u2, --unit u1 preserves the full quote
        common.save_json(run / "host-prompts.json", {"u1": "设计第一张样张图", "u2": "设计第二张"})
        (run / "image-quote.json").unlink()
        gen.main(["generate.py", str(run), "--quote-only"])
        full_quote_bytes = (run / "image-quote.json").read_bytes()
        gen.main(["generate.py", str(run), "--unit", "u1", "--quote-only"])
        self.assertEqual((run / "image-quote.json").read_bytes(), full_quote_bytes)

    def test_docs_cover_sku_pagination_drift_and_headless_persistent_browser_policy(self):
        catalog_doc = (ROOT / "references/shop-catalog.md").read_text(encoding="utf-8")
        self.assertIn("sp-product.v0.skus", catalog_doc)
        self.assertIn("productIdList", catalog_doc)
        self.assertIn("totalItems", catalog_doc)

        exec_doc = (ROOT / "references/execution-policy.md").read_text(encoding="utf-8")
        conn_doc = (ROOT / "references/experience-connection.md").read_text(encoding="utf-8")
        self.assertIn("无头", exec_doc)
        self.assertIn("焦点", exec_doc)
        self.assertIn("无头", conn_doc)


if __name__ == "__main__":
    unittest.main()

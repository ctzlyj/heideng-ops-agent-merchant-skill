"""Synthetic regression tests for daily feedback batch (0.5.10)."""
from copy import deepcopy
from decimal import Decimal
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant import gallery_patch as gallery
from heideng_merchant import pop_gallery
from tests.gallery_fixture import apply_patch, detail
from tests.test_mature_listing import module as load_listing_module

ROOT = Path(__file__).resolve().parents[1]
REFRESH_SCRIPTS = ROOT / "mature" / "refresh" / "scripts"
LISTING_SCRIPTS = ROOT / "mature" / "listing" / "scripts"


def load_refresh(name: str):
    if str(REFRESH_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(REFRESH_SCRIPTS))
    sys.modules.pop(name, None)
    return importlib.import_module(name)


class DailyFeedback0510Tests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        env = patch.dict(os.environ, {"HEIDENG_MERCHANT_HOME": str(self.tmp)})
        env.start()
        self.addCleanup(env.stop)

    def test_pop_gallery_prior_result_tolerates_untouched_group_drift_and_exposes_reconcile(self):
        shop = {"venderId": 5, "shopId": 6, "profile": "pop-test", "shopName": "样例店"}
        live = detail()
        original = deepcopy(live)
        api = Mock(STATE_ROOT=self.tmp)
        api.JdoError = ValueError
        api.run_jdo_large.side_effect = lambda **kw: apply_patch(live, kw["body_path"])
        read = Mock(side_effect=lambda pid: deepcopy(live))
        bodies = self.tmp / "bodies"
        bodies.mkdir()

        # Simulate prior submitted receipt where blue/1 succeeded, then platform drifted untouched red/1.
        root = pop_gallery.location(api, shop, 41)
        state = pop_gallery.snapshot(original, 41)
        changes = {"blue": {1: ("shared", "new-blue-1")}}
        req1 = {"mode": "refresh", "mapping": {"shared": "new-blue-1"}, "run": str(bodies),
                "positions": [1], "maxPosition": 1, "selectedSlots": [["blue", 1, "shared"]]}
        # First apply patch to live, then force current.json back to 'submitted' and drift untouched group 'red'
        res1 = pop_gallery.submit(api, read, root, 41, state, changes, {"replaced": 1}, req1, shop, bodies)
        self.assertTrue(res1["ok"])
        current = json.loads((root / "current.json").read_text(encoding="utf-8"))
        current["status"] = "submitted"
        (root / "current.json").write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        # Platform drifts untouched group 'red' slot 1 to an older URL
        live["material"]["mainImages"][1]["imageInfoList"][0]["imgUrl"] = "drifted-old-red"

        # 1) Read-only reconcile_gallery should succeed because touched slot blue/1 IS online!
        rec = gallery.reconcile_gallery(api, read, shop, 41)
        self.assertTrue(rec["ok"], rec)
        self.assertEqual(rec["status"], "verified-in-edit-detail")
        self.assertTrue(rec.get("untouchedGalleryDrift"))

        # 2) Even if current.json was still 'submitted', a new frozen_patch should recover (not prior-edit-pending)
        current["status"] = "submitted"
        (root / "current.json").write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        new_baseline = deepcopy(live)
        bodies2 = self.tmp / "bodies2"
        bodies2.mkdir()
        res2 = gallery.frozen_patch(
            api, read, shop, 41, new_baseline, {"new-blue-1": "restored-blue-1"},
            [1], 1, bodies2, lambda u: u,
            selected_slots=[{"group": "blue", "position": 1, "url": "new-blue-1"}],
        )
        self.assertTrue(res2["ok"], res2)
        self.assertNotEqual(res2.get("status"), "prior-edit-pending")

        # 3) Safety guard: if a TOUCHED slot did NOT match, reconcile MUST still fail!
        current["status"] = "submitted"
        (root / "current.json").write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
        live["material"]["mainImages"][0]["imageInfoList"][0]["imgUrl"] = "still-old-blue"
        rec_fail = gallery.reconcile_gallery(api, read, shop, 41)
        self.assertFalse(rec_fail["ok"])
        self.assertEqual(rec_fail["status"], "awaiting-readback")

    def test_compare_validates_missing_fields_and_defaults_optional_metadata(self):
        compare = load_refresh("compare")
        run = self.tmp / "run-compare"
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        (run / "job.json").write_text(json.dumps({"shopName": "样例店", "venderId": 5, "profile": "pop-test"}), encoding="utf-8")
        # 1) Missing positions -> clear structured SystemExit, not bare KeyError
        (run / "plan-batch.json").write_text(json.dumps({
            "products": [{"productId": 1001, "title": "测试商品"}]
        }), encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx:
            compare.main(["compare.py", str(run)])
        self.assertIn("positions", str(ctx.exception))

        # 2) Simplified plan omitting optional group/position/title -> succeeds with defaults
        Image.new("RGB", (64, 64), "red").save(run / "sources" / "src1.img", format="PNG")
        Image.new("RGB", (64, 64), "green").save(run / "generated" / "gen1.png", format="PNG")
        (run / "plan-batch.json").write_text(json.dumps({
            "products": [{
                "productId": 1001,
                "positions": [{"key": "gen1", "sourceKey": "src1"}],
            }]
        }), encoding="utf-8")
        compare.main(["compare.py", str(run)])
        self.assertTrue((run / "comparisons" / "1001-compare.png").is_file())

    def test_build_plan_isolates_single_product_read_failure_as_partial_success(self):
        build_plan = load_refresh("build_plan")
        run = self.tmp / "run-plan"
        run.mkdir(parents=True)
        (run / "job.json").write_text(json.dumps({
            "shopName": "样例店", "venderId": 5, "profile": "pop-test",
            "productIds": [101, 102, 103], "scopes": ["main"],
        }), encoding="utf-8")

        def fake_detail(cli, pid):
            if int(pid) == 102:
                raise RuntimeError("HTTP 503 接口传输状态异常，操作结果待回查。")
            d = detail()
            d["productInfo"]["productId"] = int(pid)
            d["productInfo"]["title"] = f"商品{pid}"
            return d

        fake_cli = Mock()
        fake_cli.get.return_value = {"data": []}
        with patch.object(build_plan.common, "connect", return_value=fake_cli), \
             patch.object(build_plan.common, "verify_identity", return_value={"venderId": 5, "shopName": "样例店", "profile": "pop-test"}), \
             patch.object(build_plan.common, "apply_detail", side_effect=fake_detail):
            build_plan.main(["build_plan.py", str(run)])

        plan = json.loads((run / "plan-batch.json").read_text(encoding="utf-8"))
        self.assertEqual([p["productId"] for p in plan["products"]], [101, 103])
        self.assertEqual(len(plan.get("failedReads") or []), 1)
        self.assertEqual(plan["failedReads"][0]["productId"], 102)
        self.assertEqual(plan["failedReads"][0]["status"], "pending-recheck")
        self.assertTrue((run / "plan-read-failures.json").is_file())

    def test_parse_response_surfaces_business_error_on_non_2xx(self):
        cli = load_listing_module("jdo_listing_mvp")
        raw = 'HTTP 503: {"success":false,"errorList":[{"code":"5001001","message":"销售属性值名称必填"}]}'
        with self.assertRaises(cli.JdoError) as ctx:
            cli.parse_response(raw, method="POST", url="/rest/sp-product/v0/product-applies")
        self.assertIn("5001001", str(ctx.exception))
        self.assertIn("销售属性值名称必填", str(ctx.exception))
        self.assertEqual(getattr(ctx.exception, "platform_codes", []), ["5001001"])
        self.assertFalse(getattr(ctx.exception, "no_partial_results", False))

    def test_safe_sale_alias_replaces_slashes_and_build_listing_supports_3_to_4_dimensions(self):
        mover = load_listing_module("jd_product_mover")
        cli = load_listing_module("jdo_listing_mvp")
        self.assertEqual(mover.safe_sale_alias("胡桃木/金框"), "胡桃木+金框")
        self.assertEqual(mover.safe_sale_alias("A ／ B"), "A+B")

        source = {
            "schemaVersion": "jd-mover/v1",
            "collectedAt": "2026-12-22T10:00:00Z",
            "sourceUrl": "https://item.jd.com/10001.html",
            "sourceSku": "10001",
            "sourceSpu": "90001",
            "categoryIds": [1, 2, 35381],
            "title": "现代极简挂画客厅摆件",
            "sourceBrandName": "",
            "saleProperties": {"p1": "颜色", "p2": "尺寸", "p3": "外框类型", "p4": "组合形式"},
            "mainImages": ["主图/1.png"],
            "detailImages": ["详情图/1.png"],
            "variants": [
                {
                    "sourceSku": "10001",
                    "sourcePrice": "120.00",
                    "sourceAttributes": {"颜色": "黑/金", "尺寸": "40×60cm", "外框类型": "铝合金", "组合形式": "单幅"},
                    "skuImage": "SKU图/1.png",
                },
                {
                    "sourceSku": "10002",
                    "sourcePrice": "180.00",
                    "sourceAttributes": {"颜色": "黑/金", "尺寸": "50×70cm", "外框类型": "实木框", "组合形式": "三联"},
                    "skuImage": "SKU图/1.png",
                },
            ],
        }
        rules = {
            "category": {"id": 35381, "name": "装饰画"},
            "pricing": {"mode": "source-price"},
            "productDefaults": {
                "brandId": -1, "brandName": "无品牌", "sevenDayReturnCode": "1",
                "sevenDayReturnLabel": "支持", "freightTemplateId": "", "freightTemplateLabel": "",
                "mainImageMode": "multi_set", "stock": 10,
            },
            "categoryAttributes": [],
            "skuAttributes": {},
            "vendorSku": {"defaultPrefix": "GEN", "rules": []},
        }
        reference = {
            "category": {"id": 35381},
            "brands": [{"brandId": -1}],
            "media": {"defaultCategoryId": 1, "categories": [{"categoryId": 1}]},
            "componentCatalog": [
                {"path": "root/SKUS/VenderCategoryValue", "componentCode": "sale-prop-1", "title": "颜色"},
                {"path": "root/SKUS/VenderCategoryValue", "componentCode": "sale-prop-2", "title": "尺寸"},
                {"path": "root/SKUS/VenderCategoryValue", "componentCode": "sale-prop-3", "title": "外框类型"},
                {"path": "root/SKUS/VenderCategoryValue", "componentCode": "sale-prop-4", "title": "组合形式"},
            ],
        }
        listing = mover.build_listing(source, self.tmp, rules, reference, 10000)
        self.assertEqual(listing["product"]["saleDimensionCodes"], ["sale-prop-1", "sale-prop-2", "sale-prop-3", "sale-prop-4"])
        self.assertEqual(len(listing["skus"][0]["saleValues"]), 4)
        self.assertEqual(listing["skus"][0]["saleValues"][0]["alias"], "黑+金")
        errors, _ = cli.validate_manifest(self.tmp / "listing.json", listing, reference, planned=True)
        self.assertEqual(errors, [])

    def test_collect_source_degrades_gracefully_without_optional_browser_source_read(self):
        mover = load_listing_module("jd_product_mover")
        client = Mock()
        # Mock mobile page + price + desc responses with no mainVideoId
        item_only = {
            "item": {
                "venderID": "10",
                "category": [1, 2, 35381],
                "brandName": "",
                "image": ["jfs/a.jpg"],
                "newColorSize": [{"skuId": "100001234567", "1": "黑色", "imagePath": "jfs/a.jpg"}],
                "saleProp": {"1": "颜色"},
            }
        }
        item_info = {
            "product": {
                "skuId": "100001234567",
                "popPid": "90001",
                "venderId": "10",
                "skuName": "测试商品",
                "brandId": -1,
                "imageurl": "jfs/a.jpg",
            },
            "priceFloor": {"ext": {"jdPrice": "88.00"}},
        }
        page_html = (
            f"window._itemOnly = ({json.dumps(item_only)});\n"
            f"window._itemInfo = ({json.dumps(item_info)});\n"
        )
        client.get_text.side_effect = [
            page_html,
            'showdesc({"content": "<img src=\'https://img10.360buyimg.com/d1.jpg\'/>"})',
        ]
        with patch.dict(sys.modules, {"browser_source_read": None}):
            data = mover.collect_source("https://item.jd.com/100001234567.html", client)
        self.assertIsNone(data["video"])
        self.assertEqual(data["sourceSku"], "100001234567")

    def test_universal_pricing_does_not_inject_private_010_015_defaults(self):
        cli = load_listing_module("jdo_listing_mvp")
        sp = load_listing_module("source_pricing")
        # Without explicit rates, defaults must be 0 (direct source price), not 0.10 / 0.15 / 0.15
        plan = sp.component_source_plan("100.00", {"roundingMode": "component"})
        self.assertEqual(plan.jd_price, Decimal("100.00"))
        self.assertEqual(plan.target_final_price, Decimal("100.00"))

        manifest = {
            "category": {"id": 1},
            "source": {"pricing": {"targetArrivalMultiplier": "1"}},
            "product": {"productKey": "P1", "title": "通用商品", "brandId": -1},
            "skus": [{
                "skuKey": "S1", "jdPrice": 100.0, "sourcePrice": 100.0, "stock": 5,
                "styleAlias": "黑", "styleMappingId": "m1", "styleOrder": 1,
                "sizeAlias": "均码", "sizeMappingId": "m2", "sizeOrder": 1,
                "skuAttributes": [],
            }],
            "images": [
                {"imageKey": "I1", "role": "spu_main", "order": 1, "localPath": "a.png", "mediaCategoryId": 1},
                {"imageKey": "I2", "role": "sku_main", "skuKey": "S1", "order": 1, "localPath": "a.png", "mediaCategoryId": 1},
                {"imageKey": "I3", "role": "detail", "order": 1, "localPath": "a.png", "mediaCategoryId": 1},
            ],
        }
        ref = {"category": {"id": 1}, "brands": [{"brandId": -1}], "componentCatalog": [], "media": {"defaultCategoryId": 1, "categories": [{"categoryId": 1}]}}
        errors, _ = cli.validate_manifest(self.tmp / "listing.json", manifest, ref, planned=True)
        self.assertEqual(errors, [])

    def test_brand_pagination_merges_identical_cross_page_duplicates(self):
        le = load_listing_module("listing_eligibility")
        page1 = [{"brandId": i, "brandName": f"品牌{i}"} for i in range(1, 21)]
        # Page 2 overlaps brandId=20 (identical) and includes target brandId=21
        page2 = [{"brandId": 20, "brandName": "品牌20"}, {"brandId": 21, "brandName": "目标品牌"}]

        def fake_get(skill, path, params):
            if params["page"] == 1:
                return {"success": True, "data": page1, "paginationData": {"totalItems": 22, "totalPages": 2, "currentPage": 1, "pageSize": 20}}
            return {"success": True, "data": page2, "paginationData": {"totalItems": 22, "totalPages": 2, "currentPage": 2, "pageSize": 20}}

        rows = le._brand_rows(le._Reads(fake_get), 33, 2, name="目标品牌")
        self.assertTrue(any(r["brandId"] == 21 for r in rows))
        self.assertEqual(len([r for r in rows if r["brandId"] == 20]), 1)

        # Conflicting duplicate across pages MUST still raise EvidenceError!
        def fake_conflict(skill, path, params):
            if params["page"] == 1:
                return {"success": True, "data": page1, "paginationData": {"totalItems": 22, "totalPages": 2, "currentPage": 1, "pageSize": 20}}
            return {"success": True, "data": [{"brandId": 20, "brandName": "冲突品牌"}, {"brandId": 21, "brandName": "目标品牌"}],
                    "paginationData": {"totalItems": 22, "totalPages": 2, "currentPage": 2, "pageSize": 20}}

        with self.assertRaises(le.EvidenceError):
            le._brand_rows(le._Reads(fake_conflict), 33, 2, name="目标品牌")

    def test_pipeline_optional_freight_and_batch_failure_isolation(self):
        pipe = load_listing_module("jd_product_pipeline")
        cfg = {"store": {"venderId": 10, "shopName": "新店", "profile": "new-shop"}, "business": {}}
        # Optional freight allowed when reference does not require WareTransport
        pipe.validate_store_config(cfg, profile="new-shop", require_freight=False)
        merged = pipe.effective_rules({"productDefaults": {}}, cfg, reference={"componentCatalog": []})
        self.assertNotIn("freightTemplateId", merged["productDefaults"])

        # Batch mode isolates single-item failure and continues remaining URLs
        urls_file = self.tmp / "urls.txt"
        urls_file.write_text("https://item.jd.com/100001234567.html\nhttps://item.jd.com/100001234568.html\n", encoding="utf-8")
        dec_file = self.tmp / "decisions.json"
        dec_file.write_text(json.dumps({
            "decisions": [
                {"sourceSku": "100001234567", "decision": "PROCEED", "reason": "ok"},
                {"sourceSku": "100001234568", "decision": "PROCEED", "reason": "ok"},
            ]
        }), encoding="utf-8")
        seen = []
        def fake_run(a):
            seen.append(a.url)
            if "100001234567" in a.url:
                raise pipe.PipelineError("boom 100001234567")
            return {"ok": True, "url": a.url}

        argv = ["jd_product_pipeline.py", "batch", "--input", str(urls_file),
                "--profile", "new-shop", "--preflight-decisions", str(dec_file)]
        with patch.object(sys, "argv", argv), patch.object(pipe, "run_pipeline", side_effect=fake_run):
            rc = pipe.main()
        self.assertEqual(rc, 2)
        self.assertEqual(len(seen), 2)


if __name__ == "__main__":
    unittest.main()

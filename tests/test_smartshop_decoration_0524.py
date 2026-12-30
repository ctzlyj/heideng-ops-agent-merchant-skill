"""Comprehensive unit, DOM, and CLI tests for v0.5.24 JD SmartShop POP headless decoration."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from heideng_merchant import cli, decoration, decoration_dom
from heideng_merchant.safety import SafetyError

ROOT = Path(__file__).resolve().parents[1]


class SmartShopDecorationWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "deco-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_step1_dual_mode_and_msite_parity_routing(self):
        # Autonomous mode plans 6-8 floors ending with <=7-char dynamic smart shelf
        auto = decoration.resolve_benchmark_capture_plan("mobile", None, shop_name="测试旗舰店")
        self.assertEqual(auto["mode"], "autonomous-design")
        self.assertGreaterEqual(len(auto["plannedFloors"]), 6)
        shelf = auto["plannedFloors"][-1]
        self.assertEqual(shelf["moduleType"], "smart-products")
        self.assertLessEqual(len(shelf["title"]), 7)

        # Decorating MOBILE with a benchmark PC URL MUST still route to real M-site 2-step warm-up + dual scroll
        m_from_pc = decoration.resolve_benchmark_capture_plan(
            "mobile",
            "https://mall.jd.com/index-10008888.html",
        )
        self.assertEqual(m_from_pc["mode"], "benchmark-replica")
        self.assertEqual(m_from_pc["capturePlatform"], "mobile-msite")
        self.assertTrue(m_from_pc["forbidPcTemplateForMobile"])
        self.assertEqual(m_from_pc["benchmark"]["shopId"], "10008888")
        self.assertEqual(m_from_pc["benchmark"]["warmupUrl"], "https://shop.m.jd.com/?shopId=10008888")
        self.assertEqual(m_from_pc["benchmark"]["targetUrl"], "https://shop.m.jd.com/shop/home?shopId=10008888")
        self.assertEqual(m_from_pc["benchmark"]["warmupWaitSeconds"], 3.0)
        self.assertEqual(m_from_pc["benchmark"]["dualScrollContainers"], ["window", "taro-scroll-view-core"])

        # Decorating MOBILE with a JD item URL + HTML resolves shopId and still routes to M-site
        m_from_item = decoration.resolve_benchmark_capture_plan(
            "mobile",
            "https://item.jd.com/10099887766.html",
            benchmark_html='<script>window.pageConfig={shopId:"10203040"};</script>',
        )
        self.assertEqual(m_from_item["capturePlatform"], "mobile-msite")
        self.assertEqual(m_from_item["benchmark"]["shopId"], "10203040")

        # Only independent PC-1920 target captures PC benchmark page
        pc_plan = decoration.resolve_benchmark_capture_plan("pc-1920", "https://shop.m.jd.com/?shopId=10008888")
        self.assertEqual(pc_plan["capturePlatform"], "pc-1920")
        self.assertEqual(pc_plan["benchmark"]["targetUrl"], "https://mall.jd.com/index-10008888.html")

        # Strip .avif and resize suffixes
        self.assertEqual(
            decoration.strip_avif_url("//img30.360buyimg.com/imgzone/jfs/t1/99/1/22.jpg.avif!q80"),
            "https://img30.360buyimg.com/imgzone/jfs/t1/99/1/22.jpg",
        )

    def test_step2_headless_zero_focus_graceful_flush_and_permission_routing(self):
        with self.assertRaisesRegex(SafetyError, "decoration-requires-headless-zero-focus"):
            decoration.headless_launch_options("mobile", headless=False)
        opts = decoration.headless_launch_options("mobile", headless=True)
        self.assertTrue(opts["headless"])
        self.assertIn("--headless=new", opts["args"])

        # Graceful CloseMainWindow flush targets ONLY main process of matching profile_dir, waits 3s, never force-kills
        target_profile = self.run_dir / "shop-profile-a"
        other_profile = self.run_dir / "other-profile-b"
        target_profile.mkdir()
        other_profile.mkdir()
        fake_procs = [
            {"ProcessId": 101, "Name": "chrome.exe", "CommandLine": f'chrome.exe --user-data-dir="{target_profile}"'},
            {"ProcessId": 102, "Name": "chrome.exe", "CommandLine": f'chrome.exe --user-data-dir="{target_profile}" --type=renderer'},
            {"ProcessId": 201, "Name": "chrome.exe", "CommandLine": f'chrome.exe --user-data-dir="{other_profile}"'},
        ]
        closed, slept = [], []
        receipt = decoration.graceful_flush_foreground_browser(
            target_profile,
            wait_seconds=3.0,
            process_lister=lambda: fake_procs,
            window_closer=lambda pid: closed.append(pid) or True,
            sleeper=lambda s: slept.append(s),
        )
        self.assertEqual(closed, [101])
        self.assertEqual(slept, [3.0])
        self.assertFalse(receipt["forceKilled"])

        # Sub-account noOperateAuth is blocked immediately
        sub_block = decoration.evaluate_smartshop_access("https://smartshop.jd.com/noOperateAuth?from=decorate")
        self.assertFalse(sub_block["ok"])
        self.assertEqual(sub_block["status"], "blocked-subaccount-no-operate-auth")

        # hideTabPlatform=True -> auto mobile-sync without asking user
        no_pc = decoration.evaluate_smartshop_access(
            "https://smartshop.jd.com/decorate/index",
            {"indexPageData": {"hideTabPlatform": True}},
        )
        self.assertTrue(no_pc["ok"])
        self.assertFalse(no_pc["independentPcAllowed"])
        self.assertFalse(no_pc["askUserForPcChoice"])
        self.assertEqual(no_pc["route"], "mobile-sync")

        # hideTabPlatform=False -> asks user whether to customize independent 1920px PC
        has_pc = decoration.evaluate_smartshop_access(
            "https://smartshop.jd.com/decorate/index",
            {"indexPageData": {"hideTabPlatform": False}},
        )
        self.assertTrue(has_pc["ok"])
        self.assertTrue(has_pc["independentPcAllowed"])
        self.assertTrue(has_pc["askUserForPcChoice"])
        self.assertEqual(has_pc["status"], "needs-pc-mode-decision")

    def test_step3_onsale_instock_sku_gate_and_imgzone_watermark_free_lock(self):
        products = [
            {
                "skuId": "10001",
                "title": "世界冠军同款主推品",
                "productStatus": 103,
                "stockNum": 58,
                "imageUrl": "https://img14.360buyimg.com/n0/jfs/t1/12345/6/7890/abc.jpg.avif",
                "endorsementAssets": ["champion-portrait", "screen-silk-print"],
            },
            {"skuId": "10002", "title": "下架商品", "productStatus": 104, "stockNum": 20, "imageUrl": "jfs/t1/off.jpg"},
            {"skuId": "10003", "title": "无货商品", "productStatus": 103, "stockNum": 0, "imageUrl": "jfs/t1/zero.jpg"},
        ]
        eligible, rejected = decoration.filter_eligible_skus(products)
        self.assertEqual([s["skuId"] for s in eligible], ["10001"])
        self.assertEqual(
            eligible[0]["primaryImgzoneUrl"],
            "https://img14.360buyimg.com/imgzone/jfs/t1/12345/6/7890/abc.jpg",
        )
        self.assertTrue(eligible[0]["endorsementLock"]["requiresOriginalReference"])
        self.assertEqual({r["reason"] for r in rejected}, {"not-on-sale", "out-of-stock"})

        with self.assertRaisesRegex(SafetyError, "watermarked-thumbnail-forbidden"):
            decoration.audit_reference_urls(["https://img12.360buyimg.com/n1/s450x450_jfs/t1/1/2/3.jpg"])

    def test_step4_channel_priority_slice_limits_and_visual_qa_gate(self):
        ref_img = self.run_dir / "ref.jpg"
        Image.new("RGB", (64, 64), "white").save(ref_img, "JPEG")
        designs = {"hero": {"prompt": "首焦海报", "referenceImages": [str(ref_img)], "size": "1024x1536"}}

        # Missing product reference image is rejected (no pure text-to-image SKU hallucination)
        with self.assertRaisesRegex(SafetyError, "on-sale-product-reference-image-required"):
            decoration.resolve_generation_channel(None, host_has_reference_edit=True, designs={"hero": {"prompt": "x"}})

        # Priority 1: Host built-in reference edit, concurrency clamped <= 6, Heideng ¥0
        host_ch = decoration.resolve_generation_channel(
            None,
            host_has_reference_edit=True,
            concurrency=12,
            designs=designs,
        )
        self.assertEqual(host_ch["channel"], "host-builtin")
        self.assertEqual(host_ch["fee"], "free")
        self.assertEqual(host_ch["maxConcurrency"], 6)
        self.assertTrue(host_ch["suppressRmbQuoteDialog"])

        # Intranet override suppresses external RMB quote popup
        intra_ch = decoration.resolve_generation_channel(
            None,
            host_has_reference_edit=False,
            intranet_override=True,
            concurrency=8,
            designs=designs,
        )
        self.assertEqual(intra_ch["channel"], "intranet-gateway")
        self.assertTrue(intra_ch["suppressRmbQuoteDialog"])
        self.assertEqual(intra_ch["maxConcurrency"], 6)

        # Public fallback produces LTS4AI RMB quote
        lts_ch = decoration.resolve_generation_channel(
            None,
            host_has_reference_edit=False,
            intranet_override=False,
            designs=designs,
            run_dir=self.run_dir,
            shop={"shopId": "88", "venderId": "88", "shopName": "测试店"},
        )
        self.assertEqual(lts_ch["channel"], "lts4ai-quoted")
        self.assertFalse(lts_ch["suppressRmbQuoteDialog"])
        self.assertTrue((self.run_dir / "image-quote.json").is_file())

        # Slice width/height/bytes & container aspect ratio validation (Pitfalls 13 & 14)
        self.assertTrue(decoration.validate_slice_spec("mobile", 1125, 1600, 800_000)["ok"])
        self.assertTrue(decoration.validate_slice_spec("pc-1920", 1920, 900, 1_200_000)["ok"])
        with self.assertRaisesRegex(ValueError, "height-exceeded"):
            decoration.validate_slice_spec("mobile", 1125, 1880, 500_000)
        with self.assertRaisesRegex(ValueError, "bytes-exceeded"):
            decoration.validate_slice_spec("mobile", 1125, 1200, 2_000_000)
        # 1073x468 container holding a 16:9 image crops bottom subtitles -> rejected!
        with self.assertRaisesRegex(ValueError, "container-aspect-ratio-mismatch"):
            decoration.validate_slice_spec(
                "mobile",
                1125,
                1200,
                500_000,
                container_width=1073,
                container_height=468,
                image_width=16,
                image_height=9,
            )

        # Visual QA gate blocks before QA, blocks on failure or modified file, passes when all 4 checks pass
        slice_file = self.run_dir / "F02.jpg"
        Image.new("RGB", (1125, 600), "navy").save(slice_file, "JPEG")
        with self.assertRaisesRegex(SafetyError, "visual-qa-required-before-upload"):
            decoration.require_visual_qa_passed(self.run_dir, {"F02": slice_file})

        decoration.record_visual_qa(
            self.run_dir,
            "F02",
            {
                "noPlatformWatermark": True,
                "noProductDeformationOrGarbledText": True,
                "noContainerCrop": True,
                "noOrphanSingleCharLine": False,
            },
            slice_path=slice_file,
        )
        with self.assertRaisesRegex(SafetyError, "visual-qa-failed-or-stale"):
            decoration.require_visual_qa_passed(self.run_dir, {"F02": slice_file})

        decoration.record_visual_qa(
            self.run_dir,
            "F02",
            {k: True for k in decoration.VISUAL_QA_CHECKS},
            slice_path=slice_file,
        )
        self.assertTrue(decoration.require_visual_qa_passed(self.run_dir, {"F02": slice_file})["ok"])

        # Modifying slice after QA invalidates approval
        Image.new("RGB", (1125, 600), "darkred").save(slice_file, "JPEG")
        with self.assertRaisesRegex(SafetyError, "file-changed-after-qa"):
            decoration.require_visual_qa_passed(self.run_dir, {"F02": slice_file})

    def test_step5_to_7_hotspot_geometry_preview_gate_and_new_shop_pcsync_loop(self):
        self.assertEqual(len(decoration.WORKFLOW_STEPS), 7)
        self.assertEqual(len(decoration.PITFALL_REGISTRY), 24)
        self.assertEqual([p["id"] for p in decoration.PITFALL_REGISTRY], list(range(1, 25)))

        # Pitfall 19: narrow hotspot (<32px at 0.3x) expands to >=44px; 4-col card (>64px at 0.3x) insets by 8px
        narrow = decoration.compute_safe_hotspot_drag_box(
            {"x": 100, "y": 50, "width": 70, "height": 80},
            source_width=1125,
            source_height=900,
            canvas_width=337.5,
            canvas_height=270.0,
        )
        self.assertGreaterEqual(narrow["width"], 44.0)
        self.assertGreaterEqual(narrow["height"], 44.0)

        col_card = decoration.compute_safe_hotspot_drag_box(
            {"x": 280, "y": 40, "width": 260, "height": 300},
            source_width=1125,
            source_height=900,
            canvas_width=337.5,
            canvas_height=270.0,
        )
        # Raw startX = 280 * 0.3 = 84.0; raw width = 78.0 (>64) -> inset by 8px => startX = 92.0, width = 62.0 >= 44
        self.assertAlmostEqual(col_card["startX"], 92.0, places=1)
        self.assertAlmostEqual(col_card["width"], 62.0, places=1)

        # Pitfall 22: 1920x110 ultra-flat PC shop-sign hotspot stretches vertically across canvas
        flat = decoration.compute_safe_hotspot_drag_box(
            {"x": 100, "y": 10, "width": 400, "height": 60},
            source_width=1920,
            source_height=110,
            canvas_width=576.0,
            canvas_height=33.0,
            ultra_flat_banner=True,
        )
        self.assertAlmostEqual(flat["height"], 31.0, places=1)

        # Pitfall 20: Smart shelf title <= 7 chars & virtual .png placeholder filter
        self.assertEqual(decoration.validate_smart_shelf_title("热销爆款精选"), "热销爆款精选")
        with self.assertRaisesRegex(ValueError, "7 字上限"):
            decoration.validate_smart_shelf_title("超长八字以上货架标题")
        self.assertTrue(decoration.is_virtual_preview_placeholder_url("https://m.360buyimg.com/babel/virtual_subsidy.png"))
        self.assertFalse(decoration.is_virtual_preview_placeholder_url("https://img10.360buyimg.com/imgzone/jfs/t1/real.jpg"))
        self.assertFalse(decoration.is_virtual_preview_placeholder_url("https://img10.360buyimg.com/imgzone/jfs/t1/real.jpg.avif"))

        # Step 6: Preview confirmation gate blocks unconfirmed publish
        gate = decoration.create_preview_gate(
            self.run_dir,
            shop={"shopId": "106989551", "venderId": "106989551"},
            platform_kind="mobile",
            draft_page_id="draft-99",
            draft_title="新首页草稿",
            preview_screenshots=[str(self.run_dir / "p1.png")],
            qr_code_path=str(self.run_dir / "qr.png"),
            unpublished_list_screenshot=str(self.run_dir / "list.png"),
            skipped_virtual_png_count=1,
            reloaded_floors=["轮播图", "图片热区", "智能商品"],
        )
        self.assertFalse(gate["publishAllowed"])
        with self.assertRaisesRegex(SafetyError, "preview-token-mismatch"):
            decoration.verify_publish_authorization(
                self.run_dir,
                confirm_word="PREVIEW_CONFIRMED",
                preview_token="wrong-token",
                source_ref="确认发布",
            )
        verified_gate = decoration.verify_publish_authorization(
            self.run_dir,
            confirm_word="PREVIEW_CONFIRMED",
            preview_token=gate["previewToken"],
            source_ref="预览效果没问题，确认发布上线",
        )
        self.assertEqual(verified_gate["draftPageId"], "draft-99")

        # Step 7 (Pitfall 8): New-shop 3-step PC sync unlock & 2nd publish vs independent PC sync-OFF protection
        new_shop_seq = decoration.plan_pc_sync_publish_sequence(
            platform_kind="mobile",
            has_independent_pc_page=False,
            sync_switch_initially_disabled=True,
            want_sync_to_pc=True,
        )
        self.assertEqual(new_shop_seq["mode"], "new-shop-unlock-and-republish")
        self.assertEqual(new_shop_seq["publishCount"], 2)
        self.assertEqual(len(new_shop_seq["steps"]), 3)

        indep_pc_seq = decoration.plan_pc_sync_publish_sequence(
            platform_kind="mobile",
            has_independent_pc_page=True,
            sync_switch_initially_disabled=False,
            want_sync_to_pc=True,
        )
        self.assertEqual(indep_pc_seq["mode"], "keep-sync-off-protect-independent-pc")
        self.assertIs(indep_pc_seq["expectedSyncSwitch"], False)

    def test_cli_and_standalone_script_entrypoints(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--state", str(self.run_dir / "state"), "decoration", "pitfalls"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["count"], 24)
        self.assertEqual(len(out["steps"]), 7)

        # Standalone script entry scripts/smartshop_decorate.py
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/smartshop_decorate.py"), "--state", str(self.run_dir / "state"), "pitfalls"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["count"], 24)

    def test_headless_dom_guards_and_html_slice_compositor(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed in current test interpreter")

        # 1. Test HTML 1125px slice rendering + live DOM getBoundingClientRect hotspot extraction
        html_doc = """<!doctype html>
        <html><head><style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { width: 1125px; background: #111; }
        .grid { width: 1125px; height: 520px; display: grid; grid-template-columns: 1fr 1fr; gap: 24px; padding: 24px; }
        .card { background: #222; color: #fff; height: 472px; border-radius: 16px; padding: 20px; }
        </style></head><body>
        <div class="grid" data-slice-root="1">
          <div class="card" data-hotspot="1" data-sku="1000111" data-label="主推A">商品A</div>
          <div class="card" data-hotspot="1" data-sku="1000222" data-label="主推B">商品B</div>
        </div></body></html>"""
        try:
            slices = decoration_dom.render_html_slices_headless(
                self.run_dir,
                [{"sliceId": "F04_grid", "platform": "mobile", "height": 520, "html": html_doc}],
            )
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                self.skipTest("Chromium binary not downloaded")
            raise

        self.assertEqual(len(slices), 1)
        s0 = slices[0]
        self.assertEqual(s0["width"], 1125)
        self.assertEqual(s0["height"], 520)
        self.assertLess(s0["byteSize"], decoration.MAX_SLICE_BYTES)
        self.assertEqual(len(s0["hotspots"]), 2)
        self.assertEqual(s0["hotspots"][0]["url"], "https://item.m.jd.com/product/1000111.html")
        self.assertGreater(s0["hotspots"][1]["pixelRect"]["x"], 550)

        # 2. Test DOM pitfall guards #15, #16, #17, #23, #24 in headless Chromium
        opts = decoration.headless_launch_options("pc-1920", headless=True)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=opts["args"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                page.set_content(
                    """<!doctype html><html><body style="margin:0;overflow:hidden">
                    <div class="J_editorGuideOverlay" style="position:fixed;inset:0;z-index:9999"><button class="skip">跳过</button></div>
                    <button class="J_openLayoutModule" onclick="document.querySelector('.J_layoutModule').style.left='1100px'">set</button>
                    <div class="J_layoutModule" style="display:block;position:fixed;top:0;left:1440px;width:300px;height:900px">drawer</div>
                    <div class="left-scroll" style="height:860px;overflow-y:auto;width:240px">
                      <div style="height:1900px">spacer</div>
                      <div class="module-list-item" style="height:60px">图片热区</div>
                    </div>
                    <div class="canvas-color-picker popup" style="display:block"><input id="navc" type="text" value="#ffffff"/></div>
                    <div class="J_moduleConfigContainer" style="display:block">
                      <div class="config-row">宽度<input id="w_inp" value="990"/></div>
                      <div class="config-row">下边距<input id="mb_inp" value="10"/></div>
                    </div>
                    </body></html>"""
                )
                # Pitfall 15: remove .J_editorGuideOverlay
                self.assertEqual(decoration_dom.dismiss_new_shop_guide_overlay(page), 1)
                self.assertEqual(page.locator(".J_editorGuideOverlay").count(), 0)

                # Pitfall 16: .J_layoutModule has display:block at left=1440 -> pseudo-visible! Must report False, then True after open
                self.assertFalse(decoration_dom.is_floor_drawer_open(page))
                self.assertTrue(decoration_dom.ensure_floor_drawer_open(page))

                # Pitfall 17: scroll 2512px left library so bottom module enters [120, 820] viewport
                box = decoration_dom.scroll_left_module_into_viewport(page, "图片热区")
                self.assertTrue(80 <= box["top"] <= 880, box)

                # Pitfalls 23 & 24: PC color picker native setter + popup hide & 1920 zero-seam
                decoration_dom.pc_set_nav_color_and_close_picker(page, "#1a1a1a")
                self.assertEqual(page.locator("#navc").input_value(), "#1a1a1a")
                self.assertFalse(page.locator(".canvas-color-picker.popup").is_visible())

                panel = decoration_dom.active_config_panel(page)
                decoration_dom.pc_enforce_1920_zero_gap(panel)
                self.assertEqual(page.locator("#w_inp").input_value(), "1920")
                self.assertEqual(page.locator("#mb_inp").input_value(), "0")
            finally:
                browser.close()

    def test_calibrated_7_live_dom_selectors_0525(self):
        # Calibration 1: /jdm/smartshop/list routes & XHR FuseDecoratePageService.indexPageData parser
        self.assertEqual(
            decoration_dom.smartshop_list_url("mobile"),
            "https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home",
        )
        self.assertEqual(
            decoration_dom.smartshop_list_url("pc-1920"),
            "https://shop.jd.com/jdm/smartshop/list?platform=pc&tab=home",
        )
        self.assertEqual(
            decoration_dom.parse_index_page_xhr_payload({"code": 0, "data": {"data": {"hideTabPlatform": False}}}),
            {"hideTabPlatform": False},
        )

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed in current test interpreter")

        sample_img = self.run_dir / "F01_hero.jpg"
        Image.new("RGB", (120, 80), "teal").save(sample_img, "JPEG")

        opts = decoration.headless_launch_options("pc-1920", headless=True)
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=opts["args"])
            except Exception as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("Chromium binary not downloaded")
                raise
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})

                # Calibration 1 & 7 on list page: real routed XHR response listener + .jd-switch toggle + secondary confirm modal
                captured_xhr = decoration_dom.attach_index_page_data_listener(page)
                page.route(
                    "**/FuseDecoratePageService.indexPageData*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body='{"code":0,"data":{"data":{"hideTabPlatform":false}}}',
                    ),
                )
                page.route(
                    "https://shop.jd.com/jdm/smartshop/list*",
                    lambda route: route.fulfill(status=200, content_type="text/html", body="<!doctype html><html><body>ok</body></html>"),
                )
                page.goto("https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home")
                page.evaluate("() => fetch('https://shop.jd.com/api/FuseDecoratePageService.indexPageData').then(r => r.json())")
                decoration_dom.drain_index_page_data(page, captured_xhr)
                self.assertEqual(captured_xhr, {"hideTabPlatform": False})

                page.set_content(
                    """<!doctype html><html><body>
                    <table class="jd-table"><tbody><tr><td>未发布草稿</td><td>
                      <span class="jd-switch" onclick="this.classList.toggle('jd-switch-checked');document.getElementById('swModal').style.display='block'"></span>
                    </td></tr></tbody></table>
                    <div id="swModal" class="J_modalOverlay" style="display:none;width:300px;height:120px">
                      <button class="J_btnOK" onclick="window.__swConfirmed=true;this.parentElement.style.display='none'">确定</button>
                    </div>
                    <taro-scroll-view-core id="taroBox" style="display:block;height:120px;overflow-y:auto">
                      <div style="height:900px">tall</div>
                    </taro-scroll-view-core>
                    </body></html>"""
                )
                list_state = decoration_dom.wait_smartshop_list_ready(page, captured_index_data=captured_xhr)
                self.assertEqual(list_state["indexPageData"], {"hideTabPlatform": False})
                self.assertTrue(decoration_dom.set_list_sync_to_pc_switch(page, enabled=True, captured_index_data=captured_xhr))
                self.assertTrue(page.evaluate("() => Boolean(window.__swConfirmed)"))

                # Calibration 2: custom WebComponent tag <taro-scroll-view-core> (no leading dot) scrolls cleanly
                taro_top = page.evaluate(
                    """() => {
                        document.querySelectorAll('taro-scroll-view-core').forEach(el => { el.scrollTop += 320; });
                        return document.getElementById('taroBox').scrollTop;
                    }"""
                )
                self.assertEqual(taro_top, 320)

                # Calibrations 3, 4, 5, 6, 7 in editor & preview DOM
                page.set_content(
                    """<!doctype html><html><body style="margin:0">
                    <button class="cd-icons-quiNav" onclick="document.querySelector('.J_layoutModule').style.left='1100px'">nav</button>
                    <dl class="J_layoutModule" style="position:fixed;top:0;left:1440px;width:300px;height:800px">
                      <dd data-module-floorid="fl-101">图片热区
                        <i data-type="set" onclick="document.getElementById('pcModal').classList.add('show')">set</i>
                        <i data-type="remove" onclick="window.__removed='fl-101'">rm</i>
                      </dd>
                    </dl>
                    <script>
                      window._ModuleBarV2 = {state: {floorDatas: {floors: [{moduleName: '轮播图'}, {moduleName: '图片热区'}, {moduleName: '智能商品'}]}}};
                    </script>
                    <div class="left-lib" style="height:840px;overflow-y:auto;width:220px">
                      <div style="height:1750px">spacer</div>
                      <div class="J_dragItem" data-tpl-id="349378" style="height:56px">图片热区</div>
                      <div class="J_dragItem" data-tpl-id="392367" style="height:56px">轮播图</div>
                      <div class="J_dragItem" data-tpl-id="349500" style="height:56px">智能商品</div>
                    </div>

                    <!-- Mobile active config panel -->
                    <div class="J_moduleConfigContainer" style="display:block;padding:12px">
                      <input placeholder="标题" value="" />
                      <label><input id="hideMb" type="checkbox"/>隐藏下边距</label>
                      <button class="J_addImgBtn" onclick="window.__addedFrame=true">+帧</button>
                      <button class="J_openImgCenter" onclick="document.getElementById('galModal').style.display='block'">图库</button>
                      <label onclick="window.__manualMode=true">手动录入商品</label>
                      <button class="J_edit-item" onclick="document.getElementById('skuModal').style.display='block'">选品</button>
                      <button class="cd-btn-ok J_btnOK" onclick="window.__floorSaved=(window.__floorSaved||0)+1">保存楼层</button>
                    </div>

                    <!-- Gallery modal (.J_sourceList li + input.J_fileUpload + .J_btnOK) -->
                    <div id="galModal" class="J_modalOverlay" style="display:none;width:500px;height:300px">
                      <input class="J_fileUpload" type="file" onchange="window.__uploadedFile=this.files[0].name" />
                      <ul class="J_sourceList"><li title="F01_hero.jpg" onclick="window.__pickedLi='F01_hero'">F01_hero.jpg</li></ul>
                      <button class="J_btnOK" onclick="this.parentElement.style.display='none'">确定</button>
                    </div>

                    <!-- .cd-link-tool SKU search & radio flow -->
                    <div class="cd-link-tool" style="display:block;width:420px;height:200px">
                      <ul><li onclick="window.__skuTab=true">商品详情</li></ul>
                      <input class="J_searchInput" type="text" />
                      <button class="J_searchBtn" onclick="window.__searchedSku=document.querySelector('.J_searchInput').value">搜索</button>
                      <input class="cd-simulink-radio" type="radio" onclick="window.__radioChecked=true" />
                      <button class="J_btnOK" onclick="window.__linkConfirmed=true">确定</button>
                    </div>

                    <!-- Smart products SKU batch modal -->
                    <div id="skuModal" class="J_modalOverlay" style="display:none;width:500px;height:260px">
                      <ul><li onclick="window.__skuEntryTab=true">SKU录入</li></ul>
                      <textarea class="J_sku-textarea"></textarea>
                      <button onclick="window.__submittedSkus=document.querySelector('.J_sku-textarea').value">提交</button>
                      <button class="J_my-confirm-ok" onclick="window.__skuConfirmed=true;this.parentElement.style.display='none'">确认</button>
                    </div>

                    <!-- PC 1920 centered modal (.cd-module-form-wrap.show + input[type=file][data-action=_replaseImg]) -->
                    <style>#pcModal { display:none; } #pcModal.show { display:block; width:460px; height:220px; }</style>
                    <div id="pcModal" class="cd-module-form-wrap">
                      <ul><li onclick="window.__pcHotTab=true">热区</li></ul>
                      <div class="J_imgWap" style="width:120px;height:60px">
                        <div class="J_imgHandle">
                          <input type="file" data-action="_replaseImg" onchange="window.__pcReplacedFile=this.files[0].name" />
                        </div>
                      </div>
                    </div>

                    <!-- 3-click editor publish -->
                    <button onclick="document.getElementById('pubNow').style.display='inline-block'">发布店铺</button>
                    <button id="pubNow" class="J_publishNow" style="display:none" onclick="document.getElementById('pubModal').style.display='block'">立即发布</button>
                    <div id="pubModal" class="J_modalOverlay" style="display:none;width:300px;height:120px">
                      <button class="J_btnOK" onclick="window.__published3Click=true;this.parentElement.style.display='none'">确定</button>
                    </div>

                    <!-- Nested preview/m child iframe -->
                    <iframe src="https://shop.jd.com/jdm/smartshop/preview/m?pageId=1" style="width:375px;height:300px"
                      srcdoc="<!doctype html><html><body style='margin:0'><taro-scroll-view-core style='display:block;height:260px;overflow-y:auto'><img src='https://m.360buyimg.com/virtual_top.png' style='display:block;width:360px;height:140px'/><img src='https://img10.360buyimg.com/imgzone/jfs/t1/real_floor.jpg' style='display:block;width:360px;height:400px'/></taro-scroll-view-core></body></html>">
                    </iframe>
                    </body></html>""",
                    wait_until="load",
                )

                # Calibration 3: .cd-icons-quiNav + window._ModuleBarV2.state.floorDatas.floors + hide label + .cd-btn-ok.J_btnOK
                self.assertTrue(decoration_dom.ensure_floor_drawer_open(page))
                self.assertEqual(decoration_dom.read_module_bar_floors(page), ["轮播图", "图片热区", "智能商品"])
                panel = decoration_dom.active_config_panel(page)
                self.assertTrue(decoration_dom.hide_floor_bottom_margin(panel))
                self.assertTrue(page.locator("#hideMb").is_checked())

                # Calibration 4: .J_dragItem[data-tpl-id="349378"] scroll + .J_openImgCenter / input.J_fileUpload / .J_sourceList li
                drag_box = decoration_dom.scroll_left_module_into_viewport(page, "hotspot")
                self.assertTrue(80 <= drag_box["top"] <= 880)
                decoration_dom.upload_file_to_gallery_and_select(page, panel, sample_img, add_carousel_frame=True)
                self.assertEqual(page.evaluate("() => window.__uploadedFile"), "F01_hero.jpg")
                self.assertEqual(page.evaluate("() => window.__pickedLi"), "F01_hero")

                # Calibration 5: .cd-link-tool SKU search + radio & smart-products textarea.J_sku-textarea
                decoration_dom.bind_sku_in_cd_link_tool(page, "1000889911")
                self.assertEqual(page.evaluate("() => window.__searchedSku"), "1000889911")
                self.assertTrue(page.evaluate("() => Boolean(window.__radioChecked && window.__linkConfirmed)"))

                decoration_dom.configure_smart_products_manual_skus(page, panel, "热销精选", ["100011", "100022"])
                self.assertEqual(page.evaluate("() => window.__submittedSkus"), "100011\n100022")
                self.assertTrue(page.evaluate("() => Boolean(window.__skuConfirmed && window.__floorSaved >= 1)"))

                # Calibration 6: PC dd i[data-type='set'] -> .cd-module-form-wrap.show & input[type=file][data-action=_replaseImg]
                pc_panel = decoration_dom.pc_open_floor_config_modal(page, "fl-101")
                self.assertTrue(decoration_dom.pc_switch_shop_sign_to_hotspot_tab(pc_panel))
                mode = decoration_dom.pc_replace_or_upload_single_image(page, pc_panel, sample_img)
                self.assertEqual(mode, "in-place-file-input-_replaseImg")
                self.assertEqual(page.evaluate("() => window.__pcReplacedFile"), "F01_hero.jpg")

                # Calibration 7: preview/m child iframe alignment & 3-click editor publish
                prev_res = decoration_dom.export_official_preview_and_qr(page, self.run_dir / "prev-out")
                self.assertEqual(prev_res["skippedVirtualPngCount"], 1)
                self.assertGreaterEqual(prev_res["alignedTopPx"], 130.0)

                decoration_dom.trigger_editor_three_step_publish(page)
                self.assertTrue(page.evaluate("() => Boolean(window.__published3Click)"))
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

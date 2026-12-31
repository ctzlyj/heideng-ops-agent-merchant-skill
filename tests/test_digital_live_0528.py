"""Comprehensive unit, CLI, and headless Playwright DOM tests for v0.5.28 JD Official Digital Human (JoyAvatar)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

from heideng_merchant import decoration_dom, digital_live, digital_live_dom
from heideng_merchant.safety import SafetyError, atomic_json

ROOT = Path(__file__).resolve().parents[1]
SYNTH_MOBILE = "".join(("139", "0000", "5678"))


class DigitalLiveUnitAndPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "dl-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_headless_zero_focus_enforced(self):
        with self.assertRaisesRegex(SafetyError, "digital-live-requires-headless-zero-focus"):
            digital_live.headless_launch_options(headless=False)
        opts = digital_live.headless_launch_options(headless=True)
        self.assertTrue(opts["headless"])
        self.assertIn("--headless=new", opts["args"])

    def test_phone_validation_and_receipt_redaction(self):
        self.assertEqual(digital_live.validate_contact_phone("139-0000-5678"), SYNTH_MOBILE)
        with self.assertRaises(ValueError):
            digital_live.validate_contact_phone("12345")

        raw_key = "contact" + "Phone"
        nested = {
            raw_key: SYNTH_MOBILE,
            "note": f"联系号码 {SYNTH_MOBILE} 已填",
            "nested": [{"tel": SYNTH_MOBILE, "msg": f"call {SYNTH_MOBILE}"}],
        }
        cleaned = digital_live.redact_digital_live_receipt(nested)
        dumped = json.dumps(cleaned, ensure_ascii=False)
        self.assertNotIn(SYNTH_MOBILE, dumped)
        self.assertEqual(cleaned[raw_key], "[REDACTED]")
        self.assertEqual(cleaned["nested"][0]["tel"], "[REDACTED]")
        self.assertIn("139****5678", cleaned["note"])

    def test_onboarding_prompt_and_2027q1_rules(self):
        prompt = digital_live.build_onboarding_consent_prompt("示例品牌旗舰店")
        self.assertEqual(prompt["feeCny"], "0.00")
        self.assertIn("contactPhone", prompt["requiredFields"])
        self.assertIn("contactName", prompt["requiredFields"])
        self.assertIn("《京东官方数字人产品服务协议》", prompt["protocols"])
        self.assertIn("《京东官方数字人直播一键开播委托协议》", prompt["protocols"])
        self.assertIn("2027Q1", prompt["tierRules2027Q1"])
        self.assertIn("B/A/S", prompt["tierRules2027Q1"])
        self.assertIn("¥0.00", prompt["merchantPrompt"])

    def test_explicit_authorization_gates(self):
        with self.assertRaisesRegex(SafetyError, "activation-confirm-required"):
            digital_live.verify_activation_authorization(
                confirm_word="WRONG",
                agree_service_protocol=True,
                source_ref="同意开通",
            )
        with self.assertRaisesRegex(SafetyError, "service-protocol-consent-required"):
            digital_live.verify_activation_authorization(
                confirm_word=digital_live.CONFIRM_ZERO_YUAN_WORD,
                agree_service_protocol=False,
                source_ref="同意开通",
            )
        with self.assertRaisesRegex(SafetyError, "merchant-source-ref-required"):
            digital_live.verify_activation_authorization(
                confirm_word=digital_live.CONFIRM_ZERO_YUAN_WORD,
                agree_service_protocol=True,
                source_ref="",
            )
        ok_act = digital_live.verify_activation_authorization(
            confirm_word=digital_live.CONFIRM_ZERO_YUAN_WORD,
            agree_service_protocol=True,
            source_ref="商家确认0元开通并同意数字人服务协议",
        )
        self.assertTrue(ok_act["authorized"])
        self.assertEqual(ok_act["feeCny"], "0.00")

        with self.assertRaisesRegex(SafetyError, "create-live-confirm-required"):
            digital_live.verify_create_authorization(
                confirm_word="NO",
                agree_entrust_protocol=True,
                source_ref="同意开播",
            )
        with self.assertRaisesRegex(SafetyError, "entrust-protocol-consent-required"):
            digital_live.verify_create_authorization(
                confirm_word=digital_live.CONFIRM_START_LIVE_WORD,
                agree_entrust_protocol=False,
                source_ref="同意开播",
            )

    def test_zero_yuan_hard_circuit_breaker(self):
        for ok_text in ("应付总额：¥0.00", "实付金额 ￥0", "总计 0.00 元"):
            res = digital_live.assert_zero_yuan_order_amount(ok_text)
            self.assertTrue(res["verifiedZeroYuan"])
            self.assertEqual(res["amountCny"], "0.00")

        for bad_text in ("应付总额：¥0.01", "应付总额：¥1999.00", "", "待计算", "免费试用"):
            with self.subTest(bad_text=bad_text):
                with self.assertRaisesRegex(SafetyError, "nonzero-order-amount-circuit-breaker"):
                    digital_live.assert_zero_yuan_order_amount(bad_text)

    def test_account_info_parsing_and_shop_identity_lock(self):
        future_ms = int((time.time() + 86400 * 30) * 1000)
        past_ms = int((time.time() - 86400) * 1000)

        active = digital_live.parse_account_info_payload({
            "data": {
                "venderId": "200011",
                "shopId": "300022",
                "shopName": "示例居家旗舰店",
                "versionBeginTime": future_ms - 86400 * 1000,
                "versionEndTime": future_ms,
                "versionName": "B档免费版",
            }
        })
        self.assertTrue(active["activated"])
        self.assertEqual(active["venderId"], "200011")
        self.assertEqual(active["shopId"], "300022")

        expired = digital_live.parse_account_info_payload({"data": {"venderId": "200011", "versionEndTime": past_ms}})
        self.assertFalse(expired["activated"])

        matched = digital_live.assert_shop_identity_match(active, expected_vender_id="200011", expected_shop_id="300022")
        self.assertEqual(matched["venderId"], "200011")

        with self.assertRaisesRegex(SafetyError, "digital-live-shop-identity-mismatch"):
            digital_live.assert_shop_identity_match(active, expected_vender_id="999999")
        with self.assertRaisesRegex(SafetyError, "digital-live-shop-identity-mismatch"):
            digital_live.assert_shop_identity_match({}, expected_shop_id="300022")

    def test_step3_dynamic_title_cover_crop_and_product_screening(self):
        t = digital_live.suggest_dynamic_live_title(
            shop_name="青岚茶具官方旗舰店",
            category_hint="功夫茶具",
            season_hint="春季",
        )
        self.assertTrue(5 <= len(t) <= 15, t)
        self.assertEqual(digital_live.validate_live_title(t), t)

        with self.assertRaises(ValueError):
            digital_live.validate_live_title("太短")
        with self.assertRaises(ValueError):
            digital_live.validate_live_title("这是一个超过十五个字的超长直播间标题示例")
        with self.assertRaises(ValueError):
            digital_live.validate_live_title("全网最低热销好物专场")

        # Non-square RGBA PNG -> center-cropped 1000x1000 RGB JPEG < 2MB
        src_png = self.run_dir / "source-hero.png"
        Image.new("RGBA", (1600, 1000), (40, 120, 210, 255)).save(src_png, format="PNG")
        cover = digital_live.prepare_live_cover_image(src_png, self.run_dir / "out" / "cover.png")
        self.assertTrue(cover["ok"])
        self.assertEqual(cover["format"], "JPEG")
        self.assertEqual(cover["width"], 1000)
        self.assertEqual(cover["height"], 1000)
        self.assertLess(cover["byteSize"], digital_live.MAX_COVER_BYTES)
        out_path = Path(cover["path"])
        self.assertEqual(out_path.suffix, ".jpg")
        with Image.open(out_path) as im:
            self.assertEqual(im.size, (1000, 1000))
            self.assertEqual(im.mode, "RGB")

        with self.assertRaises(ValueError):
            digital_live.prepare_live_cover_image(src_png, self.run_dir / "small.jpg", target_size=600)

        # Product screening filters trap SKUs + out-of-stock and weights top 3-5 heroes
        products = [
            {"skuId": "1001", "title": "补差价专拍链接勿拍", "sales": 9999, "stockNum": 100},
            {"skuId": "1002", "title": "补邮费补拍运费链接", "sales": 8888, "stockNum": 100},
            {"skuId": "1003", "title": "新品预约定金尾款专拍", "sales": 7777, "stockNum": 100},
            {"skuId": "1004", "title": "满额赠品非卖品", "sales": 6666, "stockNum": 100},
            {"skuId": "1005", "title": "已售罄经典款", "sales": 5555, "stockNum": 0},
        ] + [
            {"skuId": str(2000 + i), "title": f"主销爆款功夫茶具套装{i}", "sales": 100 + i, "stockNum": 50}
            for i in range(155)
        ]
        plan = digital_live.screen_and_weight_live_products(products, hero_sku_ids=["2001"], hero_count=4)
        self.assertEqual(plan["eligibleCount"], 155)
        self.assertEqual(plan["excludedCount"], 5)
        self.assertTrue(plan["sopRangeOk"])
        self.assertEqual(len(plan["heroSkuIds"]), 4)
        self.assertEqual(plan["heroSkuIds"][0], "2001")
        # Next 3 heroes should be highest sales: 2154, 2153, 2152
        self.assertEqual(plan["heroSkuIds"][1:], ["2154", "2153", "2152"])
        modes = {p["skuId"]: p["explainLabel"] for p in plan["products"]}
        self.assertEqual(modes["2001"], "单轮讲解多次")
        self.assertEqual(modes["2154"], "单轮讲解多次")
        self.assertEqual(modes["2010"], "单轮讲解一次")

    def test_create_intent_unknown_and_reconciled_dedup_guard(self):
        self.assertIsNone(digital_live.check_create_intent_guard(self.run_dir))

        atomic_json(self.run_dir / "create-intent.json", {"status": "unknown", "title": "春季茶具专场"})
        with self.assertRaisesRegex(SafetyError, "digital-live-create-outcome-unknown"):
            digital_live.check_create_intent_guard(self.run_dir)
        # Explicitly allowed only after verify confirms missing
        prev = digital_live.check_create_intent_guard(self.run_dir, allow_retry_after_verify=True)
        self.assertEqual(prev["status"], "unknown")

        atomic_json(self.run_dir / "create-intent.json", {"status": "reconciled-present", "liveId": "LV888"})
        with self.assertRaisesRegex(SafetyError, "digital-live-create-already-reconciled"):
            digital_live.check_create_intent_guard(self.run_dir)

    def test_four_way_verification_and_truthful_status(self):
        acct = {"activated": True, "versionBeginTime": "2027-01-01", "versionEndTime": "2027-12-31"}
        start = {"status": "SUCCESS", "liveId": "LV-9901"}
        active = [{"liveId": "LV-9901", "title": "春季好物专场", "status": "创建中"}]
        schedules = [
            {"scheduleId": f"SCH-{i}", "liveId": f"LV-990{i}", "status": "预约创建中"}
            for i in range(1, 5)
        ]

        # Post-create MUST report creating_or_scheduled, NEVER frontLiveConfirmed=True
        v1 = digital_live.evaluate_four_way_verification(
            start_receipt=start,
            account_info=acct,
            active_lives=active,
            schedule_records=schedules,
            check_live=False,
        )
        self.assertTrue(v1["ok"])
        self.assertTrue(v1["allFourVerified"])
        self.assertEqual(v1["broadcastPhase"], "creating_or_scheduled")
        self.assertFalse(v1["frontLiveConfirmed"])
        self.assertIn("创建中", v1["statusNote"])

        # Follow-up --check-live when front broadcast room is live confirms live_confirmed
        v2 = digital_live.evaluate_four_way_verification(
            start_receipt=start,
            account_info=acct,
            active_lives=[{"liveId": "LV-9901", "roomId": "ROOM-77123", "status": "直播中"}],
            schedule_records=schedules,
            check_live=True,
        )
        self.assertEqual(v2["broadcastPhase"], "live_confirmed")
        self.assertTrue(v2["frontLiveConfirmed"])

        # Empty verification reports unverified
        v3 = digital_live.evaluate_four_way_verification(
            start_receipt={},
            account_info={"activated": False},
            active_lives=[],
            schedule_records=[],
            check_live=False,
        )
        self.assertFalse(v3["ok"])
        self.assertEqual(v3["broadcastPhase"], "unverified")

    def test_cli_merchant_and_standalone_script(self):
        state_dir = self.run_dir / "state"
        state_dir.mkdir()
        p1 = subprocess.run(
            [
                sys.executable, "-B", "-X", "utf8",
                str(ROOT / "scripts" / "merchant.py"),
                "--state", str(state_dir),
                "--task-intent", "digital-live",
                "digital-live", "pitfalls",
            ],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        data = json.loads(p1.stdout)
        self.assertEqual(data["count"], 7)
        self.assertEqual(len(data["steps"]), 5)

        # Prepare step via CLI
        src_png = self.run_dir / "item-main.png"
        Image.new("RGB", (1200, 900), (200, 180, 160)).save(src_png)
        prep_in = self.run_dir / "prep.json"
        prep_in.write_text(
            json.dumps({
                "shop": {"shopName": "青岚茶具官方旗舰店"},
                "categoryHint": "茶具",
                "seasonHint": "春季",
                "coverSource": str(src_png),
                "products": [
                    {"skuId": "5001", "title": "补差价专用", "sales": 999},
                    {"skuId": "5002", "title": "手工紫砂茶壶套装", "sales": 500},
                    {"skuId": "5003", "title": "白瓷品茗杯礼盒", "sales": 300},
                ],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        p2 = subprocess.run(
            [
                sys.executable, "-B", "-X", "utf8",
                str(ROOT / "scripts" / "digital_live.py"),
                "--state", str(state_dir),
                "prepare",
                "--run-dir", str(self.run_dir / "prep-out"),
                "--input", str(prep_in),
            ],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        prep_res = json.loads(p2.stdout)
        self.assertTrue(prep_res["ok"])
        self.assertEqual(prep_res["videoSliceStatus"], 1)
        self.assertEqual(prep_res["autoMultiLive"]["sessionCount"], 4)
        self.assertEqual(prep_res["productPlan"]["eligibleCount"], 2)
        self.assertEqual(prep_res["productPlan"]["excludedCount"], 1)
        self.assertTrue(Path(prep_res["cover"]["path"]).is_file())

        # Invalid title via CLI returns clean JSON exit code 2 (no Python traceback)
        bad_in = self.run_dir / "bad.json"
        bad_in.write_text(json.dumps({"title": "全网最低特价"}, ensure_ascii=False), encoding="utf-8")
        p3 = subprocess.run(
            [
                sys.executable, "-B", "-X", "utf8",
                str(ROOT / "scripts" / "digital_live.py"),
                "--state", str(state_dir),
                "prepare",
                "--run-dir", str(self.run_dir / "bad-out"),
                "--input", str(bad_in),
            ],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(p3.returncode, 2)
        self.assertNotIn("Traceback", p3.stderr)
        self.assertIn("极限词", p3.stdout)


class DigitalLiveHeadlessPlaywrightDomTests(unittest.TestCase):
    """Real headless Chromium/Chrome/Edge DOM tests covering all 7 live-verified pitfalls."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "dom-run"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _open_browser(self, pw):
        try:
            return decoration_dom._launch_anonymous_headless_browser(pw, "pc-1920")
        except Exception as exc:
            self.skipTest(f"Headless browser unavailable: {exc}")

    def test_pitfalls_1_2_3_free_open_and_nonblocking_qrcode_500(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                xhr = digital_live_dom.XhrCaptureQueue()
                xhr.attach(page, {
                    "recharge": "/live/api/webLiveCrm/app/recharge",
                    "getQrCode": "/live/api/webLiveCrm/app/getQrCode",
                })

                # Mock yanxi /live/free/open with Pitfall #1 (3 disabled inputs + '编辑')
                # Pitfall #2 (custom div checkbox + <a> trap link + disabled '确定')
                # Pitfall #3 (app/recharge=true while getQrCode returns HTTP 500 wecom 60020)
                page.route(
                    "https://yanxi-aigc.jd.com/live/free/open*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div id="state" data-a-clicked="0" data-submitted="0"></div>
                        <input id="shop" value="测试店" disabled />
                        <input id="vid" value="200011" disabled />
                        <input id="pin" value="merchant_pin" disabled />
                        <input id="contact_mobile" value="" disabled placeholder="联系手机号" />
                        <button id="edit_btn" onclick="document.getElementById('contact_mobile').disabled=false">编辑</button>
                        <div class="proto-row" style="width:320px;height:24px;">
                          <div class="custom-checkbox" style="display:inline-block;width:16px;height:16px"
                               onclick="this.dataset.checked='1'; document.getElementById('ok_btn').disabled=false;"></div>
                          <span>我已阅读并同意</span>
                          <a href="#proto" onclick="document.getElementById('state').dataset.aClicked='1'; return false;">《京东官方数字人产品服务协议》</a>
                        </div>
                        <button id="ok_btn" disabled onclick="
                          fetch('/live/api/webLiveCrm/app/recharge', {method:'POST'})
                            .then(() => fetch('/live/api/webLiveCrm/app/getQrCode'))
                            .finally(() => { document.getElementById('state').dataset.submitted='1'; });
                        ">确定</button>
                        </body></html>""",
                    ),
                )
                page.route(
                    "https://yanxi-aigc.jd.com/live/api/webLiveCrm/app/recharge*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({"result": True, "code": 0}),
                    ),
                )
                page.route(
                    "https://yanxi-aigc.jd.com/live/api/webLiveCrm/app/getQrCode*",
                    lambda route: route.fulfill(
                        status=500,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({"errcode": 60020, "errmsg": "wecom ip error"}),
                    ),
                )

                page.goto("https://yanxi-aigc.jd.com/live/free/open", wait_until="domcontentloaded")
                res = digital_live_dom.fill_free_open_form_and_submit(page, SYNTH_MOBILE)
                self.assertTrue(res["submitted"])
                self.assertTrue(res["contactPhoneRedacted"])
                self.assertNotIn(SYNTH_MOBILE, json.dumps(res))

                # Assert 4th input got filled, <a> was NEVER clicked, recharge succeeded, and getQrCode 500 was observed
                self.assertEqual(page.locator("#contact_mobile").input_value(), SYNTH_MOBILE)
                self.assertEqual(page.locator("#state").get_attribute("data-a-clicked"), "0")
                self.assertEqual(page.locator("#state").get_attribute("data-submitted"), "1")
                recharge_ev = xhr.latest("recharge")
                qr_ev = xhr.latest("getQrCode")
                self.assertIsNotNone(recharge_ev)
                self.assertTrue(recharge_ev["json"]["result"])
                self.assertIsNotNone(qr_ev)
                self.assertEqual(qr_ev["status"], 500)
            finally:
                browser.close()

    def test_pitfall_4_service_market_one_year_promo_and_zero_yuan_circuit_breaker(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                page.route(
                    "https://fw.jd.com/market/new/detail/FW_GOODS-1914003*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div id="p_month" style="width:80px;height:30px">一个月</div>
                        <div id="p_year" style="width:100px;height:30px" onclick="window.__pickedYear=true">一年 <span>惠</span></div>
                        <button onclick="if(window.__pickedYear) location.href='https://fw.jd.com/checkout/zero'">立即订购</button>
                        </body></html>""",
                    ),
                )
                page.route(
                    "https://fw.jd.com/checkout/zero*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="pay-amount">应付总额：¥0.00</div>
                        <input placeholder="联系人姓名" id="c_name" />
                        <input placeholder="联系手机号" id="c_phone" />
                        <input type="checkbox" id="c_agree" />
                        <button id="submit_btn" onclick="document.body.dataset.ordered='1'">提交订单</button>
                        </body></html>""",
                    ),
                )
                page.route(
                    "https://fw.jd.com/checkout/paid*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="pay-amount">应付总额：¥1999.00</div>
                        <button id="submit_btn" onclick="document.body.dataset.ordered='1'">提交订单</button>
                        </body></html>""",
                    ),
                )

                # Must select '一年 惠' before clicking '立即订购' to navigate to checkout
                page.goto("https://fw.jd.com/market/new/detail/FW_GOODS-1914003", wait_until="domcontentloaded")
                digital_live_dom.select_market_one_year_promo_and_order(page)
                self.assertIn("/checkout/zero", page.url)

                # Zero-yuan checkout succeeds cleanly
                ok_res = digital_live_dom.verify_and_submit_zero_yuan_market_checkout(
                    page, contact_name="测试联系人", contact_phone=SYNTH_MOBILE,
                )
                self.assertTrue(ok_res["verifiedZeroYuan"])
                self.assertEqual(page.locator("body").get_attribute("data-ordered"), "1")

                # Non-zero checkout MUST immediately abort without clicking submit
                page.goto("https://fw.jd.com/checkout/paid", wait_until="domcontentloaded")
                with self.assertRaisesRegex(SafetyError, "nonzero-order-amount-circuit-breaker"):
                    digital_live_dom.verify_and_submit_zero_yuan_market_checkout(
                        page, contact_name="测试联系人", contact_phone=SYNTH_MOBILE,
                    )
                self.assertIsNone(page.locator("body").get_attribute("data-ordered"))
            finally:
                browser.close()

    def test_pitfalls_5_6_7_iframe_survey_template_overlay_and_schedules(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                xhr = digital_live_dom.XhrCaptureQueue()
                xhr.attach(page, {
                    "checkCover": "rule/v1/checkCover",
                    "getActiveLiveList": "getActiveLiveList",
                    "schedulePageList": "pageList",
                })

                # Create page with nested <iframe class="embedded-app-frame" src=".../ailive/create">
                page.route(
                    "https://joyavatar.jd.com/avatar/ailive/console/one-click-live/create*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<!doctype html><html><body><iframe class="embedded-app-frame" src="https://joyavatar.jd.com/ailive/create" style="width:1400px;height:900px"></iframe></body></html>',
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/ailive/create*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="guide-box"><button onclick="this.parentElement.remove()">跳过引导</button></div>
                        <div id="cover-banner">封面图暂无问题 可放心使用</div>
                        <div class="live-products">
                          <div class="product-item" data-sku-id="1001">
                            <span>补差价专拍</span>
                            <button data-action="remove" onclick="this.closest('.product-item').dataset.removed='1'">删除</button>
                          </div>
                          <div class="product-item" data-sku-id="2001">
                            <span>爆款茶具</span>
                            <select data-role="explain-mode">
                              <option value="once" selected>单轮讲解一次</option>
                              <option value="multiple">单轮讲解多次</option>
                            </select>
                          </div>
                        </div>
                        <div class="templates">
                          <div class="template-card selected" data-template-id="1" style="width:180px;height:200px">
                            <span class="corner-check" data-role="template-checkbox">✓</span><span>默认暖木主播1</span>
                          </div>
                          <div class="template-card" data-template-id="2" style="width:180px;height:200px">
                            <span class="corner-check" data-role="template-checkbox"
                                  onclick="document.querySelectorAll('.template-card').forEach(c=>c.classList.remove('selected')); this.closest('.template-card').classList.add('selected'); this.dataset.checked='true';">□</span>
                            <span>清新茶室女主播2</span>
                          </div>
                        </div>
                        <button id="edit_text_btn" onclick="
                          const m = document.getElementById('text_modal');
                          m.style.display='block';
                          const ok = document.getElementById('text_ok');
                          ok.disabled = true; ok.setAttribute('aria-busy', 'true');
                          setTimeout(() => { ok.disabled = false; ok.setAttribute('aria-busy', 'false'); }, 450);
                        ">修改文字</button>
                        <div id="text_modal" class="modal" style="display:none">
                          <textarea id="overlay_ta"></textarea>
                          <button id="text_ok" disabled aria-busy="true" onclick="document.body.dataset.overlaySaved=document.getElementById('overlay_ta').value; document.getElementById('text_modal').style.display='none';">确定</button>
                        </div>
                        <div class="toggle-row">开启直播智能切片服务 <button role="switch" id="sw_slice" aria-checked="false" onclick="this.setAttribute('aria-checked','true')"></button></div>
                        <div class="toggle-row">自动创建多场直播 <button role="switch" id="sw_multi" aria-checked="false" onclick="this.setAttribute('aria-checked','true')"></button><input type="number" name="session_count" value="1" /></div>
                        </body></html>""",
                    ),
                )

                page.goto("https://joyavatar.jd.com/avatar/ailive/console/one-click-live/create", wait_until="domcontentloaded")
                frame = digital_live_dom.resolve_ailive_iframe(page)
                self.assertIn("/ailive/create", frame.url)
                self.assertEqual(digital_live_dom.dismiss_survey_and_guide_overlays(frame), 1)

                # Cover banner check
                cov_ok = digital_live_dom.assert_cover_check_passed(frame, xhr)
                self.assertTrue(cov_ok["bannerVerified"])

                # Product DOM removal + hero multi-round weighting
                dom_prod = digital_live_dom.apply_product_screening_and_weighting(
                    frame,
                    {"excluded": [{"skuId": "1001"}], "heroSkuIds": ["2001"]},
                )
                self.assertEqual(dom_prod["removedInDom"], 1)
                self.assertEqual(dom_prod["weightedInDom"], 1)
                self.assertEqual(frame.locator('[data-sku-id="1001"]').get_attribute("data-removed"), "1")
                self.assertEqual(frame.locator('[data-sku-id="2001"] select').input_value(), "multiple")

                # Pitfall 6: select template #2 via top-right checkbox and assert selected checkmark moved
                tpl_res = digital_live_dom.select_template_by_corner_checkbox(frame, template_index=2)
                self.assertTrue(tpl_res["changed"])
                self.assertIn("selected", frame.locator('[data-template-id="2"]').get_attribute("class") or "")
                self.assertNotIn("selected", frame.locator('[data-template-id="1"]').get_attribute("class") or "")

                # Pitfall 7: default skips slow '修改文字' modal; explicit opt-in waits until aria-busy clears
                skip_res = digital_live_dom.edit_template_overlay_text_if_requested(frame, edit_overlay_text=False)
                self.assertTrue(skip_res["skipped"])
                self.assertIsNone(frame.locator("body").get_attribute("data-overlay-saved"))

                edit_res = digital_live_dom.edit_template_overlay_text_if_requested(
                    frame, edit_overlay_text=True, overlay_text="春季茶具专场福利", timeout_ms=5000,
                )
                self.assertFalse(edit_res["skipped"])
                self.assertTrue(edit_res["updated"])
                self.assertEqual(frame.locator("body").get_attribute("data-overlay-saved"), "春季茶具专场福利")

                # Smart slice + 4-session multi-live toggles
                tog = digital_live_dom.ensure_slice_and_multi_live_toggles(frame, session_count=4)
                self.assertTrue(tog["sliceService"]["enabled"])
                self.assertTrue(tog["autoMultiLive"]["enabled"])
                self.assertEqual(frame.locator("#sw_slice").get_attribute("aria-checked"), "true")
                self.assertEqual(frame.locator("#sw_multi").get_attribute("aria-checked"), "true")
                self.assertEqual(frame.locator('input[name="session_count"]').input_value(), "4")

                # Pitfall 5: Live Management page with survey modal ('我不愿作答') + active cards + '预约记录' tab
                page.route(
                    "https://joyavatar.jd.com/avatar/ailive/console/alive*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<!doctype html><html><body><iframe class="embedded-app-frame" src="https://joyavatar.jd.com/ailive/alive" style="width:1400px;height:900px"></iframe></body></html>',
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/ailive/alive*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="survey-mask">调研邀请 <button onclick="this.parentElement.remove()">我不愿作答</button></div>
                        <div class="active-live-card" data-live-id="LV-5001" data-status="创建中">春季茶具好物专场</div>
                        <button id="sched_tab" onclick="document.getElementById('sched_table').style.display='table'">预约记录</button>
                        <table id="sched_table" style="display:none"><tbody>
                          <tr data-schedule-id="S1"><td>第1场 7x24</td></tr>
                          <tr data-schedule-id="S2"><td>第2场 7x24</td></tr>
                          <tr data-schedule-id="S3"><td>第3场 7x24</td></tr>
                          <tr data-schedule-id="S4"><td>第4场 7x24</td></tr>
                        </tbody></table>
                        </body></html>""",
                    ),
                )
                active_lives, schedules = digital_live_dom.read_live_management_and_schedules(page, xhr)
                self.assertEqual(len(active_lives), 1)
                self.assertEqual(active_lives[0]["liveId"], "LV-5001")
                self.assertEqual(len(schedules), 4)
                self.assertEqual(schedules[0]["scheduleId"], "S1")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

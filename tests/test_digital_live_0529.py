"""Comprehensive regression tests for v0.5.29 digital-live live-verification fixes (all 10 findings)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from heideng_merchant import decoration_dom, digital_live, digital_live_dom
from heideng_merchant.safety import SafetyError

ROOT = Path(__file__).resolve().parents[1]
SYNTH_MOBILE = "".join(("139", "0000", "5678"))


class DigitalLive0529UnitTests(unittest.TestCase):
    def test_finding_1_no_blocking_time_sleep_in_playwright_loops(self):
        import ast

        src = (ROOT / "heideng_merchant" / "digital_live_dom.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        sleep_lines = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "time"
                and node.func.attr == "sleep"
            ):
                sleep_lines.append(node.lineno)
        # Only _pump_wait fallback may call time.sleep; zero Playwright loops may block the sync event loop
        self.assertEqual(len(sleep_lines), 1, f"Unexpected time.sleep AST calls at lines: {sleep_lines}")

    def test_finding_4_popup_blocking_disabled_in_headless_args(self):
        opts = digital_live.headless_launch_options(headless=True)
        self.assertIn("--headless=new", opts["args"])
        self.assertIn("--disable-popup-blocking", opts["args"])

    def test_finding_2_shop_identity_payload_parser(self):
        from_jlive = digital_live.parse_shop_identity_payload({
            "code": 200,
            "data": {"shopInfo": {"venderId": 500123, "shopId": 500123, "shopName": "示例测试店"}},
        })
        self.assertEqual(from_jlive, {"venderId": "500123", "shopId": "500123", "shopName": "示例测试店"})

        from_crm = digital_live.parse_shop_identity_payload({
            "code": "200",
            "data": {"venderId": "600999", "shopId": "600888", "venderName": "示例商家"},
        })
        self.assertEqual(from_crm, {"venderId": "600999", "shopId": "600888", "shopName": "示例商家"})

    def test_finding_7_choose_product_list_parser(self):
        rows = digital_live.parse_product_list_payload({
            "code": "200",
            "data": {
                "chooseProductList": [
                    {"skuId": "1001", "skuName": "补差价专拍", "stockNum": 99},
                    {"skuId": "2001", "skuName": "主推爆款商品", "stockNum": 50},
                ]
            },
        })
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["skuId"], "2001")

    def test_finding_8_valid_name_and_check_cover_real_contracts(self):
        # validName real contract: boolean data=true/false
        bad = digital_live.parse_valid_name_payload({"code": "200", "data": False, "msg": "标题含敏感词"})
        self.assertFalse(bad["valid"])
        self.assertTrue(bad["explicitlyRejected"])

        ok = digital_live.parse_valid_name_payload({"code": "200", "data": True})
        self.assertTrue(ok["valid"])
        self.assertFalse(ok["explicitlyRejected"])

        # checkCover real contract: code=200 & data.hit=false => passed
        cov_ok = digital_live.parse_check_cover_payload({"code": "200", "data": {"hit": False}})
        self.assertTrue(cov_ok["passed"])
        self.assertFalse(cov_ok["explicitlyFailed"])

        cov_hit = digital_live.parse_check_cover_payload({"code": "200", "data": {"hit": True, "msg": "含违规文案"}})
        self.assertFalse(cov_hit["passed"])
        self.assertTrue(cov_hit["explicitlyFailed"])

    def test_finding_9_expired_date_string_and_four_way_extractors(self):
        # Expired date string MUST NOT be misclassified as activated=True
        expired = digital_live.parse_account_info_payload({
            "data": {"venderId": "500123", "versionEndTime": "2020-01-01 00:00:00"}
        })
        self.assertFalse(expired["activated"])

        active = digital_live.parse_account_info_payload({
            "data": {"venderId": "500123", "versionEndTime": "2099-12-31 23:59:59"}
        })
        self.assertTrue(active["activated"])

        # getActiveLiveList (data.result) + queryStatusList (nested oneClickStart)
        a1, _ = digital_live.extract_active_lives_from_payload({
            "code": "200",
            "data": {"result": [{"liveId": "LV-101", "status": "CREATING"}]},
        })
        a2, embedded = digital_live.extract_active_lives_from_payload({
            "code": "200",
            "data": {
                "result": [{
                    "liveId": "LV-101",
                    "oneClickStart": {
                        "liveId": "LV-101",
                        "liveName": "春季热销精选专场",
                        "statusDesc": "创建中",
                        "videoSliceStatus": 1,
                        "scheduleList": [
                            {"scheduleId": "SCH-1", "liveStartTime": "2027-01-01 08:00:00", "liveEndTime": "2027-01-08 08:00:00"}
                        ],
                    },
                }]
            },
        })
        merged = digital_live_dom._merge_active_lives(a1, a2)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["title"], "春季热销精选专场")
        self.assertEqual(merged[0]["videoSliceStatus"], 1)
        self.assertEqual(len(embedded), 1)
        self.assertEqual(embedded[0]["startTime"], "2027-01-01 08:00:00")

        # schedule/v2/processCreate liveStartTime / liveEndTime mapping
        scheds = digital_live.extract_schedules_from_payload({
            "code": "200",
            "data": {
                "result": [
                    {
                        "id": "SC-1",
                        "liveId": "LV-101",
                        "liveName": "第1场7x24",
                        "liveStartTime": "2027-01-01 08:00:00",
                        "liveEndTime": "2027-01-08 08:00:00",
                        "statusDesc": "预约创建中",
                    }
                ]
            },
        })
        self.assertEqual(len(scheds), 1)
        self.assertEqual(scheds[0]["startTime"], "2027-01-01 08:00:00")
        self.assertEqual(scheds[0]["endTime"], "2027-01-08 08:00:00")

    def test_finding_10_2027q1_policy_disclosure_complete(self):
        prompt = digital_live.build_onboarding_consent_prompt("示例旗舰店")
        rules = prompt["tierRules2027Q1"]
        for must_have in ("B 档", "30 天", "直播整体 GMV", "真人有效开播时长", "直播广告消耗", "公域展示权", "专属流量池", "收回免费数字人权限"):
            self.assertIn(must_have, rules)

    def test_finding_3_direct_api_recharge_zero_yuan_redacted_and_identity_checked(self):
        fake_sess = MagicMock()
        fake_sess.xhr = digital_live_dom.XhrCaptureQueue()
        resp_vender = MagicMock(status=200)
        resp_vender.json.return_value = {"code": 200, "data": {"venderId": "700111", "shopId": "700111", "shopName": "示例店"}}
        resp_recharge = MagicMock(status=200)
        resp_recharge.json.return_value = {"result": True, "code": 0}
        fake_sess.context.request.get.return_value = resp_vender
        fake_sess.context.request.post.return_value = resp_recharge

        res = digital_live_dom.direct_api_recharge_zero_yuan(
            fake_sess,
            contact_phone=SYNTH_MOBILE,
            contact_name="测试联系人",
            expected_vender_id="700111",
            expected_shop_id="700111",
        )
        self.assertTrue(res["rechargeConfirmed"])
        self.assertTrue(res["contactPhoneRedacted"])
        self.assertNotIn(SYNTH_MOBILE, json.dumps(res))

        # Cross-shop identity mismatch must block recharge immediately
        fake_sess.context.request.post.reset_mock()
        with self.assertRaisesRegex(SafetyError, "digital-live-shop-identity-mismatch"):
            digital_live_dom.direct_api_recharge_zero_yuan(
                fake_sess,
                contact_phone=SYNTH_MOBILE,
                contact_name="测试联系人",
                expected_vender_id="999999",
            )
        fake_sess.context.request.post.assert_not_called()


class DigitalLive0529HeadlessPlaywrightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "dl-0529"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _open_browser(self, pw):
        try:
            return decoration_dom._launch_anonymous_headless_browser(pw, "pc-1920")
        except Exception as exc:
            self.skipTest(f"Headless browser unavailable: {exc}")

    def test_findings_1_2_3_event_pump_nopermission_and_bg_cta(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                xhr = digital_live_dom.XhrCaptureQueue()
                xhr.attach(page, {
                    "getShopInfo": "getShopInfo",
                    "getAccountInfo": "/live/api/webLiveMgmt/liveAccount/v1/getAccountInfo",
                })

                # Finding 1: async delayed XHR must be delivered during _fetch_account_info wait (pumped via wait_for_timeout)
                page.route(
                    "https://joyavatar.jd.com/avatar/ailive/console/home*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body><script>
                        setTimeout(() => {
                          fetch('/live/api/webLiveMgmt/liveAccount/v1/getAccountInfo', {method:'POST'});
                        }, 350);
                        </script></body></html>""",
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/live/api/webLiveMgmt/liveAccount/v1/getAccountInfo*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({"code": "200", "data": {"venderId": "800123", "shopId": "800123", "versionEndTime": "2099-12-31 23:59:59"}}),
                    ),
                )

                fake_sess = MagicMock()
                fake_sess.page = page
                fake_sess.xhr = xhr
                fake_sess.context.request = None  # Force page XHR fallback path
                acct = digital_live_dom._fetch_account_info(fake_sess, wait_seconds=3.0)
                self.assertTrue(acct["activated"])
                self.assertEqual(acct["venderId"], "800123")

                # Finding 3: textless CSS background-image hero CTA click + error.html detection
                page.route(
                    "https://yanxi-aigc.jd.com/free-list*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="hero-cta-btn" style="width:220px;height:60px;cursor:pointer;background-image:url('data:image/gif;base64,R0lGODlhAQABAAAAACw=')"
                             onclick="document.body.dataset.bgClicked='1'"></div>
                        </body></html>""",
                    ),
                )
                page.goto("https://yanxi-aigc.jd.com/free-list", wait_until="domcontentloaded")
                cta = digital_live_dom.click_free_list_cta_if_present(page, timeout_ms=3000)
                self.assertTrue(cta["clicked"])
                self.assertEqual(cta["mode"], "background-image-hero-cta")
                self.assertEqual(page.locator("body").get_attribute("data-bg-clicked"), "1")

                page.route(
                    "https://yanxi-aigc.jd.com/error.html*",
                    lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8", body="<html><body>err</body></html>"),
                )
                page.goto("https://yanxi-aigc.jd.com/error.html", wait_until="domcontentloaded")
                with self.assertRaisesRegex(SafetyError, "redirected-to-error"):
                    digital_live_dom.click_free_list_cta_if_present(page, timeout_ms=2000)
            finally:
                browser.close()

    def test_findings_4_5_vue_spa_confirm_order_and_elementui_jmtrade_checkout(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                xhr = digital_live_dom.XhrCaptureQueue()
                xhr.attach(page, {"confirmOrder": "confirmOrder"})

                # Finding 4: Vue SPA renders .sale-value ('一年 惠') & '立即订购' asynchronously after 450ms;
                # clicking '立即订购' returns confirmOrder payUrl without navigating (simulating headless popup block)
                page.route(
                    "https://fw.jd.com/market/new/detail/FW_GOODS-1914003*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body><div id="app">loading...</div><script>
                        setTimeout(() => {
                          document.getElementById('app').innerHTML = `
                            <div class="sale-value" style="width:90px;height:32px" onclick="this.classList.add('is-check')">一个月</div>
                            <div class="sale-value" id="sv_year" style="width:110px;height:32px" onclick="this.classList.add('is-check')">一年 <span>惠</span></div>
                            <button id="buy_btn" onclick="if(document.getElementById('sv_year').classList.contains('is-check')) fetch('/api/confirmOrder', {method:'POST'});">立即订购</button>
                          `;
                        }, 450);
                        </script></body></html>""",
                    ),
                )
                page.route(
                    "https://fw.jd.com/api/confirmOrder*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({"code": 200, "data": {"payUrl": "https://jmtrade.jd.com/settlement/zero"}}),
                    ),
                )

                # Finding 5: Real ElementUI jmtrade checkout page (5 updated selectors)
                page.route(
                    "https://jmtrade.jd.com/settlement/zero*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="summary">
                          <div class="row"><span>总金额</span><span class="el-tooltip settlement__price">￥1999.00</span></div>
                          <div class="row"><span>促销立减</span><span class="el-tooltip settlement__price">-￥1999.00</span></div>
                          <div class="row"><span>应付总额</span><span class="el-tooltip settlement__price">￥0.00</span></div>
                        </div>
                        <div class="el-form-item"><label class="el-form-item__label">联系人姓名</label><input class="el-input__inner" id="el_name" placeholder="请输入" /></div>
                        <div class="el-form-item"><label class="el-form-item__label">联系方式</label><input class="el-input__inner" id="el_phone" placeholder="请输入" /></div>
                        <div class="agree-row">
                          <label class="el-checkbox" id="el_cb_wrap">
                            <span class="el-checkbox__inner" style="display:inline-block;width:14px;height:14px"
                                  onclick="document.getElementById('el_cb_wrap').classList.add('is-checked'); document.getElementById('el_cb_orig').checked=true;"></span>
                            <input type="checkbox" class="el-checkbox__original" id="el_cb_orig" style="display:none" />
                          </label>
                          <span>我已阅读并同意《服务订购协议》</span>
                        </div>
                        <div class="settlement__button" style="width:160px;height:40px" onclick="document.body.dataset.elSubmitted='1'">同意协议并付款</div>
                        </body></html>""",
                    ),
                )
                page.route(
                    "https://jmtrade.jd.com/settlement/nonzero*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="row"><span>应付总额</span><span class="el-tooltip settlement__price">￥1999.00</span></div>
                        <div class="settlement__button" onclick="document.body.dataset.elSubmitted='1'">同意协议并付款</div>
                        </body></html>""",
                    ),
                )

                page.goto("https://fw.jd.com/market/new/detail/FW_GOODS-1914003", wait_until="domcontentloaded")
                checkout_page = digital_live_dom.select_market_one_year_promo_and_order(page, xhr, timeout_ms=5000)
                self.assertIn("jmtrade.jd.com/settlement/zero", checkout_page.url)

                res = digital_live_dom.verify_and_submit_zero_yuan_market_checkout(
                    checkout_page, contact_name="测试联系人", contact_phone=SYNTH_MOBILE, timeout_ms=5000,
                )
                self.assertTrue(res["verifiedZeroYuan"])
                self.assertTrue(res["agreementChecked"])
                self.assertEqual(checkout_page.locator("#el_name").input_value(), "测试联系人")
                self.assertEqual(checkout_page.locator("#el_phone").input_value(), SYNTH_MOBILE)
                self.assertEqual(checkout_page.locator("body").get_attribute("data-el-submitted"), "1")

                # Non-zero ElementUI settlement__price MUST trip circuit breaker
                page.goto("https://jmtrade.jd.com/settlement/nonzero", wait_until="domcontentloaded")
                with self.assertRaisesRegex(SafetyError, "nonzero-order-amount-circuit-breaker"):
                    digital_live_dom.verify_and_submit_zero_yuan_market_checkout(
                        page, contact_name="测试联系人", contact_phone=SYNTH_MOBILE, timeout_ms=3000,
                    )
                self.assertIsNone(page.locator("body").get_attribute("data-el-submitted"))
            finally:
                browser.close()

    def test_findings_6_7_8_9_antd_templates_sku_search_checkcover_and_readback(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                xhr = digital_live_dom.XhrCaptureQueue()
                xhr.attach(page, {
                    "checkCover": "rule/v1/checkCover",
                    "getActiveLiveList": "getActiveLiveList",
                    "queryStatusList": "queryStatusList",
                    "scheduleProcess": "schedule/v2/processCreate",
                })

                # Findings 6, 7, 8 on /ailive/create
                page.route(
                    "https://joyavatar.jd.com/ailive/create-antd*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div id="cover_msg">封面图暂无问题 可放心使用</div>
                        <script>
                          setTimeout(() => fetch('/rule/v1/checkCover', {method:'POST'}), 200);
                          window.__items = [
                            {sku: '1001', title: '补差价专拍', mode: 'once', removed: false},
                            {sku: '2001', title: '头部爆品A', mode: 'once', removed: false},
                            {sku: '2002', title: '常规款B', mode: 'once', removed: false}
                          ];
                          function renderProducts(q) {
                            const list = document.getElementById('prod_list');
                            const filtered = window.__items.filter(it => !it.removed && (!q || it.sku.includes(q)));
                            list.innerHTML = filtered.map(it => `
                              <div class="custom-row">
                                <span>SKU:${it.sku} ${it.title}</span>
                                <input type="radio" class="ant-radio-input" name="r_${it.sku}" value="multiple" ${it.mode==='multiple'?'checked':''}
                                       onchange="window.__items.find(x=>x.sku==='${it.sku}').mode='multiple'" />
                                <input type="radio" class="ant-radio-input" name="r_${it.sku}" value="once" ${it.mode==='once'?'checked':''} />
                                <button onclick="window.__items.find(x=>x.sku==='${it.sku}').removed=true; renderProducts(document.getElementById('sku_q').value);">删除</button>
                              </div>
                            `).join('');
                          }
                          function pickTpl(n) {
                            for (let i = 1; i <= 7; i++) {
                              document.getElementById('tpl_' + i).checked = (i === n);
                            }
                          }
                        </script>
                        <div class="tpl-grid">
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_1" type="checkbox" class="ant-checkbox-input" checked onclick="pickTpl(1)" /></span>模板1</label>
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_2" type="checkbox" class="ant-checkbox-input" onclick="pickTpl(2)" /></span>模板2</label>
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_3" type="checkbox" class="ant-checkbox-input" onclick="pickTpl(3)" /></span>模板3</label>
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_4" type="checkbox" class="ant-checkbox-input" onclick="pickTpl(4)" /></span>模板4</label>
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_5" type="checkbox" class="ant-checkbox-input" onclick="pickTpl(5)" /></span>模板5</label>
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_6" type="checkbox" class="ant-checkbox-input" onclick="pickTpl(6)" /></span>模板6</label>
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="tpl_7" type="checkbox" class="ant-checkbox-input" onclick="pickTpl(7)" /></span>模板7</label>
                        </div>
                        <div class="entrust-row">
                          <label class="ant-checkbox-wrapper"><span class="ant-checkbox"><input id="entrust_cb" type="checkbox" class="ant-checkbox-input" /></span>我已阅读并同意《一键开播委托协议》</label>
                        </div>
                        <div class="sku-box">
                          <input id="sku_q" placeholder="请输入SKU ID搜索" oninput="renderProducts(this.value)" />
                          <div id="prod_list"></div>
                        </div>
                        <script>renderProducts('');</script>
                        </body></html>""",
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/rule/v1/checkCover*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({"code": "200", "data": {"hit": False}}),
                    ),
                )

                page.goto("https://joyavatar.jd.com/ailive/create-antd", wait_until="domcontentloaded")
                page.wait_for_timeout(400)

                # Finding 8: checkCover code=200 & data.hit=false => apiVerified=True
                cov = digital_live_dom.assert_cover_check_passed(page, xhr, timeout_ms=4000)
                self.assertTrue(cov["apiVerified"])
                self.assertTrue(cov["bannerVerified"])

                # Finding 6: AntD template checkbox #5 selected, #1 cleared, bottom protocol checkbox untouched
                tpl = digital_live_dom.select_template_by_corner_checkbox(page, template_index=5)
                self.assertEqual(tpl["mode"], "antd-checkbox")
                self.assertEqual(tpl["total"], 7)
                self.assertEqual(tpl["selectedIndex"], 5)
                self.assertTrue(page.locator("#tpl_5").is_checked())
                self.assertFalse(page.locator("#tpl_1").is_checked())
                self.assertFalse(page.locator("#entrust_cb").is_checked())

                # Finding 7: Paginated SKU search screening + ant-radio-input[value="multiple"] weighting + clear search
                dom_res = digital_live_dom.apply_product_screening_and_weighting(
                    page,
                    {"excluded": [{"skuId": "1001"}], "heroSkuIds": ["2001"]},
                )
                self.assertEqual(dom_res["mode"], "sku-search-paginated")
                self.assertEqual(dom_res["removedInDom"], 1)
                self.assertEqual(dom_res["weightedInDom"], 1)
                self.assertEqual(page.locator("#sku_q").input_value(), "")
                items_state = page.evaluate("() => window.__items")
                self.assertTrue(items_state[0]["removed"])
                self.assertEqual(items_state[1]["mode"], "multiple")

                # Finding 9: Four-way readback with data.result, nested oneClickStart, and exact leaf '预约记录' tab
                page.route(
                    "https://joyavatar.jd.com/avatar/ailive/console/alive*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<!doctype html><html><body><iframe class="embedded-app-frame" src="https://joyavatar.jd.com/ailive/alive-0529" style="width:1400px;height:900px"></iframe></body></html>',
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/ailive/alive-0529*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="""<!doctype html><html><body>
                        <div class="outer-wrapper">
                          <div class="tabs">
                            <div role="tab" class="ant-tabs-tab">活跃直播</div>
                            <div role="tab" class="ant-tabs-tab" onclick="fetch('/schedule/v2/processCreate', {method:'POST'})">预约记录</div>
                          </div>
                        </div>
                        <script>
                          setTimeout(() => {
                            fetch('/api/getActiveLiveList', {method:'POST'});
                            fetch('/api/queryStatusList', {method:'POST'});
                          }, 200);
                        </script>
                        </body></html>""",
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/api/getActiveLiveList*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({"code": "200", "data": {"result": [{"liveId": "LV-9001"}]}}),
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/api/queryStatusList*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({
                            "code": "200",
                            "data": {
                                "result": [{
                                    "liveId": "LV-9001",
                                    "oneClickStart": {
                                        "liveId": "LV-9001",
                                        "liveName": "春季爆款7x24专场",
                                        "statusDesc": "创建中",
                                        "videoSliceStatus": 1,
                                    },
                                }]
                            },
                        }),
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/schedule/v2/processCreate*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({
                            "code": "200",
                            "data": {
                                "result": [
                                    {"id": f"SC-{i}", "liveId": f"LV-900{i}", "liveName": f"第{i}场", "liveStartTime": f"2027-01-0{i} 08:00:00", "liveEndTime": f"2027-01-0{i+1} 08:00:00", "statusDesc": "预约创建中"}
                                    for i in range(1, 5)
                                ]
                            },
                        }),
                    ),
                )

                active_lives, schedules = digital_live_dom.read_live_management_and_schedules(page, xhr)
                self.assertEqual(len(active_lives), 1)
                self.assertEqual(active_lives[0]["liveId"], "LV-9001")
                self.assertEqual(active_lives[0]["title"], "春季爆款7x24专场")
                self.assertEqual(active_lives[0]["status"], "创建中")
                self.assertEqual(active_lives[0]["videoSliceStatus"], 1)
                self.assertEqual(len(schedules), 4)
                self.assertEqual(schedules[0]["startTime"], "2027-01-01 08:00:00")
                self.assertEqual(schedules[0]["endTime"], "2027-01-02 08:00:00")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

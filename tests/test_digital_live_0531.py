"""Regressions for v0.5.31 digital-live last-mile patches (full 5-step zero-workaround run)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from heideng_merchant import decoration_dom, digital_live, digital_live_dom

SYNTH_MOBILE = "".join(("139", "0000", "5678"))
SYNTH_PIN = "jd_p1"


class DigitalLive0531UnitTests(unittest.TestCase):
    def test_recharge_payload_parser_checks_nested_data_result(self):
        self.assertTrue(digital_live.parse_recharge_payload({"code": "200", "data": {"result": True, "crmAppId": "C1"}}))
        self.assertTrue(digital_live.parse_recharge_payload({"result": True, "code": 0}))
        # Code 200 with data.result == False MUST be rejected!
        self.assertFalse(digital_live.parse_recharge_payload({"code": "200", "data": {"result": False}}))
        self.assertFalse(digital_live.parse_recharge_payload({"code": "500", "data": {"result": True}}))
        self.assertFalse(digital_live.parse_recharge_payload({"result": False}))

    def test_shop_identity_preserves_pin_and_vender_type_and_receipt_redacts_pin(self):
        parsed = digital_live.parse_shop_identity_payload({
            "code": "200",
            "data": dict(venderId="700555", shopId="700555", shopName="示例店铺", mainPin=SYNTH_PIN, venderType=0),
        })
        self.assertEqual(parsed["venderId"], "700555")
        self.assertEqual(parsed["pin"], SYNTH_PIN)
        self.assertEqual(parsed["venderType"], 0)

        redacted = digital_live.redact_digital_live_receipt(dict(pin=SYNTH_PIN, mainPin=SYNTH_PIN, shopName="示例店铺"))
        self.assertEqual(redacted["pin"], "[REDACTED]")
        self.assertEqual(redacted["mainPin"], "[REDACTED]")
        self.assertEqual(redacted["shopName"], "示例店铺")

    def test_direct_api_recharge_sends_source_pin_vender_type_and_checks_data_result(self):
        fake_sess = MagicMock()
        fake_sess.xhr = digital_live_dom.XhrCaptureQueue()
        resp_vender = MagicMock(status=200)
        resp_vender.json.return_value = {
            "code": "200",
            "data": dict(venderId="700555", shopId="700555", shopName="示例店铺", mainPin=SYNTH_PIN, venderType=0),
        }
        resp_recharge = MagicMock(status=200)
        resp_recharge.json.return_value = {"code": "200", "data": {"result": True, "crmAppId": "CRM-1"}}
        fake_sess.context.request.get.return_value = resp_vender
        fake_sess.context.request.post.return_value = resp_recharge

        res = digital_live_dom.direct_api_recharge_zero_yuan(
            fake_sess,
            contact_phone=SYNTH_MOBILE,
            contact_name="测试联系人",
            expected_vender_id="700555",
            expected_shop_id="700555",
        )
        self.assertTrue(res["rechargeConfirmed"])
        sent_body = fake_sess.context.request.post.call_args.kwargs["data"]
        self.assertEqual(sent_body["source"], "jd_live_new_link")
        self.assertEqual(sent_body["venderId"], "700555")
        self.assertEqual(sent_body["venderType"], 0)
        self.assertEqual(sent_body["pin"], SYNTH_PIN)
        self.assertEqual(sent_body["phone"], SYNTH_MOBILE)
        # Returned receipt MUST NOT expose raw phone or pin
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(SYNTH_MOBILE, dumped)
        self.assertNotIn(SYNTH_PIN, dumped)

        # If server returns code=200 with data.result=false, rechargeConfirmed MUST be False
        resp_fail = MagicMock(status=200)
        resp_fail.json.return_value = {"code": "200", "data": {"result": False}}
        fake_sess.context.request.post.return_value = resp_fail
        res_fail = digital_live_dom.direct_api_recharge_zero_yuan(
            fake_sess,
            contact_phone=SYNTH_MOBILE,
            contact_name="测试联系人",
            expected_vender_id="700555",
        )
        self.assertFalse(res_fail["rechargeConfirmed"])

    def test_poll_account_info_until_activated_absorbs_async_entitlement_delay(self):
        fake_sess = MagicMock()
        fake_sess.page = MagicMock()
        fake_sess.xhr = digital_live_dom.XhrCaptureQueue()
        r_pending = MagicMock(status=200)
        r_pending.json.return_value = {"code": "200", "data": {"venderId": "700555"}}
        r_ready = MagicMock(status=200)
        r_ready.json.return_value = {
            "code": "200",
            "data": {
                "venderId": "700555",
                "shopId": "700555",
                "versionBeginTime": "2026-12-31 17:00:00",
                "versionEndTime": "2099-12-31 23:59:59",
            },
        }
        # First call inside _fetch_account_info returns pending, next poll returns pending, 3rd poll returns active
        fake_sess.context.request.post.side_effect = [r_pending, r_pending, r_ready]
        with patch.object(digital_live_dom, "_pump_wait"):
            info = digital_live_dom._poll_account_info_until_activated(fake_sess, max_wait_seconds=10.0, interval_ms=10)
        self.assertTrue(info["activated"])
        self.assertEqual(info["versionBeginTime"], "2026-12-31 17:00:00")
        self.assertEqual(info["versionEndTime"], "2099-12-31 23:59:59")
        self.assertEqual(fake_sess.context.request.post.call_count, 3)


class DigitalLive0531HeadlessPlaywrightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "dl-0531"
        self.run_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _open_browser(self, pw):
        try:
            return decoration_dom._launch_anonymous_headless_browser(pw, "pc-1920")
        except Exception as exc:
            self.skipTest(f"Headless browser unavailable: {exc}")

    def test_long_ai_script_product_rows_5_of_5_weighted_and_delayed_create_form(self):
        from playwright.sync_api import sync_playwright

        # Each product row embeds a realistic 620-character AI narration script preview (>450 chars!)
        ai_script = (
            "欢迎来到品牌官方直播间，这款产品采用严选工艺打造，手感细腻耐用，日常居家送礼都十分合适，"
            "今天直播间专属福利价直接下单即可享受快速发货与完善售后保障，库存有限建议喜欢的朋友直接点击下方一号链接抢购。"
        ) * 7
        self.assertGreater(len(ai_script), 600)

        with sync_playwright() as pw:
            browser = self._open_browser(pw)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                xhr = digital_live_dom.XhrCaptureQueue()
                xhr.attach(page, {
                    "getProductList": "oneClickStart/v1/getProductList",
                    "validName": "live/v1/validName",
                    "checkCover": "rule/v1/checkCover",
                    "start": "oneClickStart/v2/start",
                    "getActiveLiveList": "getActiveLiveList",
                    "scheduleProcess": "schedule/v2/processCreate",
                })

                # Delayed React form inside /ailive/ iframe: iframe mounts at 0ms, title input renders at 650ms!
                page.route(
                    "https://joyavatar.jd.com/avatar/ailive/console/one-click-live/create*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<!doctype html><html><body><iframe class="embedded-app-frame" src="https://joyavatar.jd.com/ailive/create-delayed" style="width:1400px;height:900px"></iframe></body></html>',
                    ),
                )
                items_json = json.dumps(
                    [{"sku": "9000", "title": "补差价专拍链接", "script": ai_script, "mode": "once", "removed": False}]
                    + [{"sku": f"900{i}", "title": f"爆款商品{i}", "script": ai_script, "mode": "once", "removed": False} for i in range(1, 6)],
                    ensure_ascii=False,
                )
                page.route(
                    "https://joyavatar.jd.com/ailive/create-delayed*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body=f"""<!doctype html><html><body><div id="root">loading...</div><script>
                        window.__items = {items_json};
                        function renderRows(q) {{
                          const box = document.getElementById('plist');
                          if (!box) return;
                          const rows = window.__items.filter(it => !it.removed && (!q || it.sku.includes(q)));
                          box.innerHTML = rows.map(it => `
                            <div class="prod-card">
                              <div class="meta">SKU:${{it.sku}} ${{it.title}}</div>
                              <div class="ai-script">${{it.script}}</div>
                              <div class="radios">
                                <label class="ant-radio-wrapper"><span class="ant-radio ${{it.mode==='multiple'?'ant-radio-checked':''}}"><input type="radio" class="ant-radio-input" name="m_${{it.sku}}" value="multiple" ${{it.mode==='multiple'?'checked':''}} onchange="window.__items.find(x=>x.sku==='${{it.sku}}').mode='multiple'; renderRows(document.getElementById('q_sku').value);" /></span>单轮讲解多次</label>
                                <label class="ant-radio-wrapper"><span class="ant-radio ${{it.mode==='once'?'ant-radio-checked':''}}"><input type="radio" class="ant-radio-input" name="m_${{it.sku}}" value="once" ${{it.mode==='once'?'checked':''}} /></span>单轮讲解一次</label>
                                <label class="ant-radio-wrapper"><span class="ant-radio"><input type="radio" class="ant-radio-input" name="m_${{it.sku}}" value="onlyBag" /></span>仅挂袋</label>
                              </div>
                              <button class="del-btn" onclick="window.__items.find(x=>x.sku==='${{it.sku}}').removed=true; renderRows(document.getElementById('q_sku').value);">删除</button>
                            </div>
                          `).join('');
                        }}
                        setTimeout(() => {{
                          document.getElementById('root').innerHTML = `
                            <input id="title_inp" maxlength="15" placeholder="请输入直播间标题" onblur="fetch('/live/v1/validName', {{method:'POST'}})" />
                            <input id="cover_inp" type="file" onchange="fetch('/rule/v1/checkCover', {{method:'POST'}}).then(() => {{ document.getElementById('cov_ok').textContent='封面图暂无问题 可放心使用'; }})" />
                            <div id="cov_ok"></div>
                            <input id="q_sku" placeholder="请输入SKU ID搜索" oninput="renderRows(this.value)" />
                            <div id="plist"></div>
                            <div class="toggles">
                              <div>开启直播智能切片服务 <button role="switch" aria-checked="true"></button></div>
                              <div>自动创建多场直播 <button role="switch" aria-checked="true"></button><input type="number" name="count" value="4" /></div>
                            </div>
                            <label><input type="checkbox" class="ant-checkbox-input" />我已阅读并同意《一键开播委托协议》</label>
                            <button onclick="fetch('/oneClickStart/v2/start', {{method:'POST'}})">一键创建</button>
                          `;
                          renderRows('');
                          setTimeout(() => fetch('/oneClickStart/v1/getProductList', {{method:'POST'}}), 150);
                        }}, 650);
                        </script></body></html>""",
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/oneClickStart/v1/getProductList*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json; charset=utf-8",
                        body=json.dumps({
                            "code": "200",
                            "data": {
                                "chooseProductList": [
                                    {"skuId": "9000", "skuName": "补差价专拍链接", "sales": 999, "stockNum": 10},
                                ] + [
                                    {"skuId": f"900{i}", "skuName": f"爆款商品{i}", "sales": 500 - i * 10, "stockNum": 50}
                                    for i in range(1, 6)
                                ]
                            },
                        }),
                    ),
                )
                page.route(
                    "https://joyavatar.jd.com/live/v1/validName*",
                    lambda route: route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps({"code": "200", "data": True})),
                )
                page.route(
                    "https://joyavatar.jd.com/rule/v1/checkCover*",
                    lambda route: route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps({"code": "200", "data": {"hit": False}})),
                )
                page.route(
                    "https://joyavatar.jd.com/oneClickStart/v2/start*",
                    lambda route: route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps({"code": "200", "data": {"liveId": "LV-0531"}})),
                )
                page.route(
                    "https://joyavatar.jd.com/avatar/ailive/console/alive*",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body='<!doctype html><html><body><div class="active-live-card" data-live-id="LV-0531" data-status="创建中">春季精选专场</div><div role="tab">预约记录</div><table><tbody><tr data-schedule-id="S1"><td>第1场</td></tr></tbody></table></body></html>',
                    ),
                )

                # Run full run_headless_create with a mocked session wrapping our real headless page!
                cover_jpg = self.run_dir / "cover.jpg"
                Image.new("RGB", (1000, 1000), (80, 140, 200)).save(cover_jpg, format="JPEG")
                fake_sess = MagicMock()
                fake_sess.__enter__.return_value = fake_sess
                fake_sess.__exit__.return_value = None
                fake_sess.page = page
                fake_sess.xhr = xhr
                resp_acct = MagicMock(status=200)
                resp_acct.json.return_value = {
                    "code": "200",
                    "data": {"venderId": "700555", "shopId": "700555", "versionEndTime": "2099-12-31 23:59:59"},
                }
                fake_sess.context.request.post.return_value = resp_acct

                with patch.object(digital_live_dom, "DigitalLiveHeadlessSession", return_value=fake_sess):
                    receipt = digital_live_dom.run_headless_create(
                        run_dir=self.run_dir,
                        profile_dir=self.run_dir,
                        spec={
                            "title": "春季精选好物专场",
                            "cover": {"path": str(cover_jpg)},
                            "productPlan": {
                                "heroSkuIds": ["9001", "9002", "9003", "9004", "9005"],
                                "excluded": [{"skuId": "9000", "reason": "trap-keyword:补差价"}],
                            },
                        },
                        expected_vender_id="700555",
                        expected_shop_id="700555",
                        auth_ref="商家授权一键开播",
                    )

                self.assertTrue(receipt["ok"])
                self.assertTrue(receipt["coverCheck"]["apiVerified"])
                dom_act = receipt["productPlanSummary"]["domActions"]
                self.assertEqual(dom_act["mode"], "sku-search-paginated")
                self.assertEqual(dom_act["removedInDom"], 1)
                self.assertEqual(dom_act["weightedInDom"], 5)
                self.assertEqual(receipt["startReceipt"]["liveId"], "LV-0531")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

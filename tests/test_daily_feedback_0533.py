"""Synthetic TDD regression tests for daily feedback batch 2322-2442 (v0.5.33)."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant import decoration_dom, fee_consent, host_connection_controller as controller, reviewed_batch
from heideng_merchant.safety import SafetyError, atomic_json, read_json
from tests.fee_consent import synthetic_rates
from tests.test_mature_materials import SOURCE, load as load_materials

ROOT = Path(__file__).resolve().parents[1]


class DailyFeedback0533Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_connection_default_channel_falls_back_to_installed_msedge_for_fresh_profile_only(self):
        # 1. Fresh profile with channel=None: default chrome missing -> auto-fallback to msedge
        launched_channels: list[str | None] = []
        fake_page = Mock(url="about:blank")
        fake_page.is_closed.return_value = False
        fake_ctx = Mock(pages=[fake_page])

        def fake_launch(profile_dir, **kwargs):
            ch = kwargs.get("channel")
            launched_channels.append(ch)
            if ch == "chrome":
                raise RuntimeError("Executable doesn't exist at C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe")
            return fake_ctx

        launcher = Mock()
        launcher.return_value.start.return_value.chromium.launch_persistent_context.side_effect = fake_launch

        with patch.dict(os.environ, {"HEIDENG_MERCHANT_HOME": str(self.state)}), \
             patch.object(controller.HostConnectionController, "_default_channel", return_value="chrome"), \
             patch("playwright.sync_api.sync_playwright", launcher):
            ctrl = controller.HostConnectionController(state=self.state)
            ctrl._launch(None)
            self.assertEqual(launched_channels, ["chrome", "msedge"])
            self.assertEqual(ctrl.channel, "msedge")
            self.assertEqual(ctrl.channel_reason, "installed-browser-fallback")
            saved = read_json(ctrl._state_path, {})
            self.assertEqual(saved.get("browserChannel"), "msedge")

        # 2. Explicit channel='chrome' MUST NOT silently fall back to msedge
        launched_channels.clear()
        with patch.dict(os.environ, {"HEIDENG_MERCHANT_HOME": str(self.state / "explicit")}), \
             patch("playwright.sync_api.sync_playwright", launcher):
            ctrl_exp = controller.HostConnectionController(state=self.state / "explicit")
            with self.assertRaises(controller.BrowserStartError) as failed:
                ctrl_exp._launch("chrome")
            self.assertEqual(failed.exception.kind, "browser_channel_missing")
            self.assertEqual(launched_channels, ["chrome"])

        # 3. Existing saved Chrome profile MUST NOT silently open under Edge
        reused_state = self.state / "reused"
        reused_prof = reused_state / "browser-profiles" / "connection-existing"
        reused_prof.mkdir(parents=True)
        ctrl_reuse = controller.HostConnectionController(state=reused_state)
        atomic_json(ctrl_reuse._state_path, {
            "contextId": "ctx-existing",
            "profileDir": str(reused_prof.resolve()),
            "browserChannel": "chrome",
            "shopIdentity": ctrl_reuse.shop_identity,
        })
        launched_channels.clear()
        with patch.dict(os.environ, {"HEIDENG_MERCHANT_HOME": str(reused_state)}), \
             patch("playwright.sync_api.sync_playwright", launcher):
            with self.assertRaises(controller.BrowserStartError) as failed:
                ctrl_reuse._launch(None)
            self.assertEqual(failed.exception.kind, "browser_channel_missing")
            self.assertEqual(launched_channels, ["chrome"])

    def test_wait_smartshop_list_ready_handles_mid_navigation_context_destroyed_and_login_redirect(self):
        # Case A: Transient SSO navigation destroys first evaluate context, then list page mounts cleanly
        calls = {"eval": 0, "pumps": 0}

        class FakeNavPage:
            def __init__(self):
                self.url = "https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home"

            def evaluate(self, script, *args):
                # _page_body_text_snippet evaluates a short innerText snippet
                if "innerText" in script:
                    return ""
                calls["eval"] += 1
                if calls["eval"] == 1:
                    raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
                return {
                    "ready": True,
                    "skeletonVisible": False,
                    "rows": 2,
                    "buttons": 1,
                    "newPageButtons": 1,
                    "switches": 1,
                    "indexPageData": {"hideTabPlatform": True},
                }

            def wait_for_timeout(self, ms):
                calls["pumps"] += 1

        page_ok = FakeNavPage()
        state = decoration_dom.wait_smartshop_list_ready(page_ok, timeout_ms=3000)
        self.assertTrue(state["ready"])
        self.assertEqual(calls["eval"], 2)
        self.assertGreaterEqual(calls["pumps"], 1)

        # Case B: Navigation redirects to login wall mid-evaluate -> fails fast with login-expired SafetyError
        class FakeLoginRedirectPage:
            def __init__(self):
                self.url = "https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home"

            def evaluate(self, script, *args):
                if "innerText" in script:
                    return ""
                # Simulate mid-evaluate redirect to JD login page
                self.url = "https://passport.shop.jd.com/login/index.action"
                raise RuntimeError("Execution context was destroyed, most likely because of a navigation")

            def wait_for_timeout(self, ms):
                pass

        with self.assertRaisesRegex(SafetyError, "smartshop-login-expired-relogin-required"):
            decoration_dom.wait_smartshop_list_ready(FakeLoginRedirectPage(), timeout_ms=3000)

    def test_reviewed_material_batch_reports_missing_merchant_key_as_blocked_not_reconciliation(self):
        parent = self.root / "plan"
        parent.mkdir()
        review_path = self.root / "review.json"
        seller = dict(shopName="合成测试店", shopId="810", venderId="990", active=True, isPop=True, success=True)

        with patch.dict(os.environ, {"HEIDENG_MERCHANT_HOME": str(self.state)}, clear=False), \
             patch.object(sys, "path", [str(SOURCE / "scripts"), *sys.path]), \
             patch("heideng_merchant.media_catalog.key_for", return_value=None), \
             patch("heideng_merchant.media_catalog.image_rates", side_effect=synthetic_rates), \
             patch.object(fee_consent, "_ask_merchant", return_value=True):
            os.environ.pop("HEIDENG_MERCHANT_LTS4AI_API_KEY", None)
            agent = load_materials("test_0533_reviewed_agent", SOURCE / "scripts/jd_material_agent.py")
            client = Mock()
            client.seller_info.side_effect = lambda: dict(seller)
            client.skus.return_value = [dict(skuId="11001", productId="510", skuStatus=103, status=103)]
            client.sku_materials.return_value = [dict(skuId="11001", materials=[])]
            client.resolve_category.return_value = 123

            img = self.root / "src.png"
            Image.new("RGB", (128, 128), (20, 60, 120)).save(img)
            digest = hashlib.sha256(img.read_bytes()).hexdigest()
            rows = (agent.SourceRow("11001", "合成测试店", "510"),)
            jobs = (agent.SpuJob(
                "510", "11001", "合成测试店", ("11001",), (("11001", "合成测试店"),),
                needs_white=False, needs_selling_points=False, needs_selling_image=False,
                needs_transparent=False, needs_scenes=True, scene_orders=(2,),
                image_kinds=("scene2",), target_slots={"11001": ["scene2"]},
            ),)
            prepared = agent.PreparedSource(
                "jdo-pop", "合成测试店", ("sku", "title", "spu", "score"), rows, jobs, 1, 1, 0,
                coverage=dict(imageReviewTargets=[dict(productId="510", skuIds=["11001"], slot="scene2", references={"11001": "fixture-ref"})]),
            )
            wb = agent._write_jdo_source(prepared, parent / "source.xlsx")
            plan_path = agent.write_pop_auto_maintain_plan(prepared, {}, {}, seller, parent, wb, target_spu_id=None)
            groups = [dict(
                groupId="g0-0", spuId="510", skuIds=["11001"], slots=["scene2"],
                referencePath=img.name, referenceSha256=digest,
                review=dict(
                    appearance="blue", components="frame", quantity="one",
                    slotApplicability={"scene2": "visible"},
                    skuReferences={"11001": dict(path=img.name, sha256=digest, sourceUrl="fixture-ref")},
                ),
            )]
            atomic_json(review_path, dict(parentPlanHash=read_json(plan_path)["planHash"], groups=groups))

            base_args = [
                "reviewed-material-batch", "--profile", "fixture",
                "--expected-shop-name", "合成测试店", "--parent-dir", str(parent),
            ]
            parser = agent.build_parser()
            with patch.object(agent, "JdoClient", return_value=client):
                quote = reviewed_batch.run(parser.parse_args(base_args + ["--review-file", str(review_path)]), agent)
                # 1. Quote exposes merchantImageKeyConfigured=False and keyNotice upfront
                self.assertIs(quote.get("merchantImageKeyConfigured"), False)
                self.assertTrue(quote.get("keyNotice"))

                # Approve fee quote
                from heideng_merchant import cli
                import contextlib, io
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli.main(["--state", str(self.state), *quote["confirmArguments"]])
                self.assertEqual(rc, 0, buf.getvalue())

                # 2. Executing without merchant key raises SafetyError('merchant-lts4ai-key-required...') inside child ->
                #    MUST report status='blocked' + errorCode='merchant-lts4ai-key-required', NOT 'needs-reconciliation'!
                with patch.object(
                    agent,
                    "run_auto_maintain",
                    side_effect=SafetyError("merchant-lts4ai-key-required：实际生图需要商家自己的Key"),
                ):
                    result = reviewed_batch.run(parser.parse_args(quote["nextArguments"]), agent)
                self.assertEqual(result["status"], "blocked", result)
                self.assertEqual(result.get("errorCode"), "merchant-lts4ai-key-required")
                self.assertEqual(result["groups"][0]["status"], "blocked")
                self.assertEqual(result["groups"][0].get("paidRequests"), 0)
                self.assertEqual(result["groups"][0].get("platformWrites"), 0)

                # 3. Unknown runtime/network error MUST STILL report 'needs-reconciliation' (never weakened!)
                with patch.object(
                    agent,
                    "run_auto_maintain",
                    side_effect=RuntimeError("unexpected upstream disconnect"),
                ):
                    unknown_res = reviewed_batch.run(parser.parse_args(quote["nextArguments"]), agent)
                self.assertEqual(unknown_res["status"], "needs-reconciliation")


if __name__ == "__main__":
    unittest.main()

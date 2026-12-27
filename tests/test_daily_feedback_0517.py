"""TDD regressions for 0.5.17 daily feedback triage (no live network or shop data)."""
import json
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from heideng_merchant import feedback as fb
from heideng_merchant import host_connection_controller as hcc
from heideng_merchant.safety import atomic_json
from tests.test_daily_feedback_0512 import load_connection_modules


class DailyFeedback0517Tests(unittest.TestCase):
    def test_confirm_and_check_oauth_block_detect_20033_on_open_oauth_and_passport(self):
        with tempfile.TemporaryDirectory() as d:
            ctrl = hcc.HostConnectionController(state=d, shop_identity={"shopName": "合成测试店"})
            ctrl.context_id = "ctx-20033"
            ctrl.profile = ctrl.home / "browser-profiles/p20033"
            ctrl.channel = "chrome"
            ctrl.context = Mock(pages=[])
            page = Mock(url="https://open-oauth.jd.com/oauth2/to_login?client_id=1")
            page.is_closed.return_value = False
            ctrl.page = page

            # 1) passport.jd.com/oauth/ showing 20033 allowlist error must be caught immediately by _confirm()
            page.url = "https://passport.jd.com/oauth/authorize?client_id=1"
            page_20033 = "错误码 20033：京麦 CLI 仅开放给部分受邀商家公测，请按指引报名。"
            with patch.object(ctrl, "_launch"), \
                 patch.object(ctrl, "_observe", return_value={"loggedIn": True, "challenge": ""}), \
                 patch.object(hcc, "_page_text", return_value=page_20033):
                out = ctrl._confirm()
            self.assertEqual(out.get("oauthBlocked"), "permission")
            self.assertEqual(out.get("oauthErrorCode"), "20033")
            self.assertIn("未开白", out.get("challenge", ""))

            # 2) check_oauth_block detects 20033 on both open-oauth.jd.com and passport.jd.com, skipping callback URL
            for blocked_url in ("https://open-oauth.jd.com/oauth2/to_login?client_id=1", "https://passport.jd.com/error?code=20033"):
                page.url = blocked_url
                with patch.object(hcc, "_page_text", return_value="提示：店铺不在受邀公测白名单内（20033）"):
                    blocked = ctrl.check_oauth_block()
                self.assertEqual(blocked, {"oauthBlocked": "permission", "oauthErrorCode": "20033"})

            page.url = "http://127.0.0.1:9001/callback?code=ok"
            with patch.object(hcc, "_page_text", side_effect=AssertionError("must not read callback page")):
                self.assertEqual(ctrl.check_oauth_block(), {})

    def test_browser_auth_job_aborts_20033_immediately_without_callback_unknown_overwrite(self):
        _, sl, _, browser_auth, _, _ = load_connection_modules(self)
        adapters = __import__("browser_adapters")

        with tempfile.TemporaryDirectory() as d:
            ctrl = hcc.HostConnectionController(state=d, shop_identity={"shopName": "合成测试店"})
            ctrl.context_id = "ctx-abort"
            ctrl.profile = ctrl.home / "browser-profiles/p-abort"
            ctrl.channel = "chrome"
            ctrl.context = Mock(pages=[])
            page = Mock(url="https://open-oauth.jd.com/oauth2/to_login?client_id=1")
            page.is_closed.return_value = False
            ctrl.page = page

            with patch.dict("os.environ", {"HEIDENG_MERCHANT_HOME": d}), patch.object(ctrl, "_launch"):
                browser = adapters.BuiltinBrowser({"shopName": "合成测试店"})
                browser.controller = ctrl
                browser._context_id = "ctx-abort"

                fake_login = Mock()
                fake_login.url = "https://open-oauth.jd.com/oauth2/to_login?client_id=1"
                fake_login.status = "waiting"
                fake_login.native_receipt_seen = False
                fake_login.proc = Mock()
                fake_login.proc.poll.return_value = None
                fake_login._done.wait.return_value = False
                fake_login._monitor_thread = None

                job = browser_auth.BrowserAuthJob(
                    "fixture-20033", "合成测试店", "",
                    browser=browser, login_factory=lambda *a, **kw: fake_login,
                    poll_interval=0.001, oauth_timeout=1,
                )

                with patch.object(sl, "mark_auth_pending", return_value=True), \
                     patch.object(ctrl, "_open_login", return_value=ctrl._result()), \
                     patch.object(ctrl, "_observe", return_value=ctrl._result({"loggedIn": True, "identity": {"shopName": "合成测试店", "venderId": "101"}, "challenge": ""})), \
                     patch.object(ctrl, "_open_oauth", return_value=ctrl._result()), \
                     patch.object(hcc, "_page_text", return_value="错误码 20033：仅开放给部分受邀商家公测"):
                    job.run()
                    # Shutdown settle must NOT overwrite permission with callback_unknown
                    job._shutdown_requested.set()
                    job._settle_shutdown()

                self.assertEqual(job.status, "failed")
                self.assertEqual(job.error_kind, "permission")
                self.assertIn("20033", job.message)
                fake_login.cancel.assert_called_once()
                fake_login._done.wait.assert_not_called()

    def test_browser_auth_job_detects_delayed_20033_during_oauth_wait_loop(self):
        _, sl, _, browser_auth, _, _ = load_connection_modules(self)
        browser = Mock()
        browser.observe.return_value = {"loggedIn": True, "identity": {"shopName": "合成测试店", "venderId": "102"}, "challenge": ""}
        browser.confirm.return_value = {"challenge": "请在当前京东授权页完成页面要求的操作"}
        browser.check_oauth_block.side_effect = [{}, {"oauthBlocked": "permission", "oauthErrorCode": "20033"}]

        fake_login = Mock()
        fake_login.url = "https://open-oauth.jd.com/oauth2/to_login?client_id=1"
        fake_login.status = "waiting"
        fake_login.native_receipt_seen = False
        fake_login._done.wait.return_value = False

        job = browser_auth.BrowserAuthJob(
            "fixture-delay", "合成测试店", "",
            browser=browser, login_factory=lambda *a, **kw: fake_login,
            poll_interval=0.001, oauth_timeout=10,
        )
        clock = {"t": 0.0}

        def tick():
            clock["t"] += 0.6
            return clock["t"]

        with patch.object(sl, "mark_auth_pending", return_value=True), \
             patch.object(browser_auth.time, "monotonic", side_effect=tick):
            job.run()

        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error_kind, "permission")
        self.assertIn("20033", job.message)
        fake_login.cancel.assert_called_once()

    def test_login_job_classifies_20033_and_callback_wait_timeout_clearly(self):
        _, sl, _, _, server, _ = load_connection_modules(self)
        self.assertEqual(sl.classify_error("错误码 20033：店铺不在受邀公测白名单"), "permission")
        self.assertEqual(sl.classify_error('{"ok": false, "venderId": "20033"}'), "other")

        job = server.LoginJob("fixture-20033", "合成测试店")
        job.proc = Mock(returncode=1)
        job._raw_output = ['{"ok": false, "error": "错误码 20033：不在白名单"}']
        job._stderr = []
        job._collect_login()
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.error_kind, "permission")
        self.assertIn("20033", job.message)

        job2 = server.LoginJob("fixture-cb-timeout", "合成测试店")
        job2.proc = Mock(returncode=1)
        job2._raw_output = ['{"ok": false, "stage": "callback_wait", "codeReceived": false, "error": "timeout"}']
        job2._stderr = []
        job2._collect_login()
        self.assertEqual(job2.status, "failed")
        self.assertEqual(job2.error_kind, "callback_unknown")
        self.assertIn("20033", job2.message)

    def test_reconcile_original_paused_sets_stage_and_permission_ensure_shop_includes_hint(self):
        _, sl, pop, _, _, cli = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        shop = "合成对账店"
        pending = {
            "jobId": "job-paused-1",
            "profile": "hm-paused-1",
            "query": shop,
            "shopName": shop,
            "authorizationRequestId": "b" * 32,
            "outcome": "callback_unknown",
            "processRunning": False,
        }
        sl.save_pending(pending)
        pop.index_pending(sl, pending)

        reconciled = cli._reconcile_original(pending, shop, shop, "")
        self.assertEqual(reconciled["status"], "paused")
        self.assertEqual(reconciled["stage"], "paused")

        with tempfile.TemporaryDirectory() as d:
            state = fb._base(d).parent
            atomic_json(state / "updates/settings.json", {"host": "workbuddy", "target": str(fb.ROOT)})
            fb.enable(state)
            with patch.object(fb, "launch", return_value=True):
                args = NS(command="run", capability="connection", arguments=["ensure-shop", "--shop", shop])
                fb.watch(state, args, lambda: (fb.connection_result(reconciled, "builtin"), 1)[1])
            ev = fb.pending(state)[-1]
            self.assertEqual(ev["substage"], "paused")

        # cmd_ensure_shop on permission failure preserves hint & nextAction
        snap = {
            "id": "job-perm-1",
            "profile": "hm-perm-1",
            "status": "failed",
            "stage": "waiting_oauth",
            "errorKind": "permission",
            "message": "授权页返回平台错误码 20033",
            "cleanupComplete": True,
        }
        args_perm = NS(shop=shop, profile=None, no_auth=False, no_open=False, no_wait=False,
                       resume=False, fresh=False, browser_config=None, timeout=60)
        with patch.object(cli, "_cmd_ensure_shop", return_value={"ok": False, "status": "error", "errorKind": "permission"}), \
             patch.object(cli, "close_embedded_server", return_value=snap):
            res = cli.cmd_ensure_shop(args_perm)
        self.assertEqual(res["errorKind"], "permission")
        self.assertIn("20033", res["message"])
        self.assertTrue(res.get("hint"))
        self.assertIn("20033", res.get("nextAction", ""))


if __name__ == "__main__":
    unittest.main()

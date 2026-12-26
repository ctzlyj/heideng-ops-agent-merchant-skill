"""TDD regressions for 0.5.16 daily feedback triage (no live network or shop data)."""
import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from heideng_merchant import feedback as fb
from heideng_merchant import host_connection_controller as hcc
from heideng_merchant import mature_runtime
from heideng_merchant import merchant_experience
from heideng_merchant.safety import SafetyError, atomic_json

ROOT = Path(__file__).resolve().parents[1]


def _load_connection_module(name, rel):
    import importlib.util
    import sys

    app = str(ROOT / "mature/connection/app")
    if app not in sys.path:
        sys.path.insert(0, app)
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DailyFeedback0516Tests(unittest.TestCase):
    def test_builtin_oauth_errors_and_callback_tab_preserve_context(self):
        adapters = _load_connection_module("conn_adapters_0516", "mature/connection/app/browser_adapters.py")
        with tempfile.TemporaryDirectory() as d:
            ctrl = hcc.HostConnectionController(state=d, shop_identity={"shopName": "合成店铺"})
            ctrl.context_id = "ctx-0516"
            ctrl.profile = Path(d) / "browser-profiles/p1"
            ctrl.channel = "chrome"
            ctrl.channel_reason = "explicit-request"
            ctrl.context = Mock(pages=[])
            page = Mock(url="https://shop.jd.com/jdm/home")
            page.is_closed.return_value = False
            ctrl.page = page

            with patch.dict("os.environ", {"HEIDENG_MERCHANT_HOME": d}), patch.object(ctrl, "_launch"):
                browser = adapters.BuiltinBrowser({"shopName": "合成店铺"})
                browser.controller = ctrl
                browser._context_id = "ctx-0516"

                # 1) _open_oauth when _observe momentarily reports loggedIn=False must raise login_required, NOT context_mismatch
                with patch.object(ctrl, "_observe", return_value={"loggedIn": False, "identity": {}, "challenge": ""}):
                    with self.assertRaises(adapters.BrowserError) as err1:
                        browser.open_oauth("https://open-oauth.jd.com/oauth2/to_login?client_id=1")
                    self.assertEqual(err1.exception.kind, "login_required")

                # 2) _confirm on unexpected non-JD URL must raise browser_error, NOT context_mismatch
                page.url = "https://www.example.com/unexpected"
                with patch.object(ctrl, "_observe", return_value={"loggedIn": True, "identity": {"shopName": "合成店铺"}, "challenge": ""}):
                    with self.assertRaises(adapters.BrowserError) as err2:
                        browser.confirm()
                    self.assertEqual(err2.exception.kind, "browser_error")

                # 3) _confirm when OAuth bounces to passport.shop.jd.com returns challenge, not context_mismatch
                browser._oauth_confirm_handled = False
                page.url = "https://passport.shop.jd.com/login/index.action"
                with patch.object(ctrl, "_observe", return_value={"loggedIn": False, "identity": {}, "challenge": ""}):
                    res3 = browser.confirm()
                self.assertIn("challenge", res3)

                # 4) _observe must NOT switch away from 127.0.0.1:9001 callback page to a background workspace tab
                cb_page = Mock(url="http://127.0.0.1:9001/callback?code=abc")
                cb_page.is_closed.return_value = False
                ws_page = Mock(url="https://shop.jd.com/jdm/home")
                ws_page.is_closed.return_value = False
                ctrl.page = cb_page
                ctrl.context = Mock(pages=[ws_page, cb_page])
                ctrl.oauth_identity = {"shopName": "合成店铺"}
                with patch("heideng_merchant.host_connection_controller.page_identity", return_value={"shopName": "合成店铺"}):
                    obs = ctrl._observe()
                self.assertTrue(obs["loggedIn"])
                self.assertIs(ctrl.page, cb_page)
                browser._oauth_confirm_handled = False
                res4 = browser.confirm()
                self.assertEqual(res4, {"status": "ok"})

    def test_security_challenge_substage_propagates_and_login_completed_navigates_from_aq(self):
        browser_auth = _load_connection_module("conn_auth_0516", "mature/connection/app/browser_auth.py")
        linker = _load_connection_module("conn_linker_0516", "mature/connection/scripts/linker.py")

        # 1) BrowserAuthJob sets substage on challenge so wait_job preserves the real security prompt
        browser = Mock()
        calls = {"n": 0}
        seen_substages = []

        def observe_seq():
            calls["n"] += 1
            if calls["n"] == 2:
                seen_substages.append(job.substage)
                job._cancelled.set()
            return {"loggedIn": False, "identity": {}, "challenge": "account-risk-blocked"}

        browser.observe.side_effect = observe_seq
        job = browser_auth.BrowserAuthJob("fixture", "合成灯具店", browser=browser, poll_interval=0.001)
        with patch.object(browser_auth.sl, "mark_auth_pending"):
            job.run()
        self.assertEqual(seen_substages, ["account-risk-blocked"])
        self.assertEqual(job.substage, "account-risk-blocked")

        # wait_job emits the real message (not generic LOGIN_HINT) when substage is populated
        buf = io.StringIO()
        api_seq = [
            (200, {"job": {"id": "j1", "profile": "p1", "stage": "waiting_login", "substage": "account-risk-blocked",
                           "status": "waiting", "message": "请在京东商城 App 完成账号安全验证，再回到本页面继续；不会重复发起授权。"}}),
            (200, {"job": {"id": "j1", "profile": "p1", "stage": "ready", "substage": "", "status": "success",
                           "message": "已连接：合成灯具店"}}),
        ]
        with patch.object(linker, "api", side_effect=api_seq), redirect_stdout(buf):
            linker.wait_job(10, interval=0.001, job_id="j1", profile="p1")
        events = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
        self.assertIn("账号安全验证", events[0]["message"])

        # 2) HostConnectionController.check_workspace_after_login navigates from aq.jd.com to WORKSPACE_URL
        with tempfile.TemporaryDirectory() as d:
            ctrl = hcc.HostConnectionController(state=d, shop_identity={"shopName": "合成灯具店"})
            ctrl.context_id = "ctx-aq"
            ctrl.profile = Path(d) / "browser-profiles/aq"
            ctrl.channel = "chrome"
            page = Mock(url="https://aq.jd.com/certified?t=1")
            page.is_closed.return_value = False

            def goto_ws(url, **kw):
                page.url = url

            page.goto.side_effect = goto_ws
            ctrl.page = page
            ctrl.context = Mock(pages=[page])
            with patch("heideng_merchant.host_connection_controller.page_identity", return_value={"shopName": "合成灯具店"}):
                out = ctrl.check_workspace_after_login()
            page.goto.assert_called_once_with(hcc.WORKSPACE_URL, wait_until="domcontentloaded", timeout=10000)
            self.assertTrue(out["loggedIn"])
            self.assertEqual(out["identity"]["shopName"], "合成灯具店")

    def test_mature_runtime_runs_without_lease_when_updates_settings_absent(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            # No updates/settings.json created (simulates embedded base like caixiao 2.0.6)
            with patch("heideng_merchant.mature_runtime.source_path", return_value=(ROOT / "mature/connection/scripts/linker.py", {})), \
                 patch("heideng_merchant.mature_runtime.child_environment", return_value={}), \
                 patch("heideng_merchant.runtime_dependencies.runtime_python", return_value=Path("python")), \
                 patch("heideng_merchant.mature_runtime.subprocess.run", return_value=Mock(returncode=0)) as run_proc:
                rc = mature_runtime.run("connection", ["--help"], state=state, package_root=ROOT)
            self.assertEqual(rc, 0)
            run_proc.assert_called_once()

            # Existing empty/corrupt settings.json must still raise SafetyError!
            atomic_json(state / "updates/settings.json", {})
            with patch("heideng_merchant.mature_runtime.source_path", return_value=(ROOT / "mature/connection/scripts/linker.py", {})), \
                 patch("heideng_merchant.mature_runtime.child_environment", return_value={}), \
                 patch("heideng_merchant.runtime_dependencies.runtime_python", return_value=Path("python")), \
                 patch("heideng_merchant.mature_runtime.subprocess.run", return_value=Mock(returncode=0)):
                with self.assertRaisesRegex(SafetyError, "automatic-updates-not-configured"):
                    mature_runtime.run("connection", ["--help"], state=state, package_root=ROOT)

    def test_cutout_and_download_errors_have_closed_diagnostic_classification(self):
        dl_err = RuntimeError("HTTPSConnectionPool(host='github.com', port=443): Max retries exceeded")
        self.assertEqual(fb.reason_for(dl_err), "transport")
        self.assertEqual(merchant_experience.error_summary(dl_err)["kind"], "retryable-environment")

        cutout_err = RuntimeError("Pinned local cutout model missing; run prepare-cutout --download")
        self.assertEqual(fb.reason_for(cutout_err), "dependency")
        self.assertEqual(merchant_experience.error_summary(cutout_err)["kind"], "environment-preparation")

    def test_experience_connection_tiers_readonly_browser_confirmation(self):
        text = (ROOT / "references/experience-connection.md").read_text(encoding="utf-8")
        self.assertIn("官方开放接口无覆盖", text)
        self.assertIn("最小化模式", text)
        self.assertIn("用完即关", text)


if __name__ == "__main__":
    unittest.main()

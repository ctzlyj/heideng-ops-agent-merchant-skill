"""Synthetic regression tests for daily feedback batch 507-912 (v0.5.12)."""
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant import host_connection_controller as hcc
from heideng_merchant import refresh_selection
from tests.test_mature_connection import SOURCE as CONN_SOURCE
from tests.test_mature_listing import module as load_listing_module

ROOT = Path(__file__).resolve().parents[1]
REFRESH_SCRIPTS = ROOT / "mature" / "refresh" / "scripts"


def load_refresh(name: str):
    if str(REFRESH_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(REFRESH_SCRIPTS))
    sys.modules.pop(name, None)
    return importlib.import_module(name)


def load_connection_modules(test_case):
    tmp = Path(test_case.enterContext(tempfile.TemporaryDirectory())).resolve()
    test_case.enterContext(patch.dict(os.environ, {
        "HEIDENG_MERCHANT_HOME": str(tmp),
        "JDO_HOME": str(tmp / "official"),
        "JINGMAI_LINKER_HOME": str(tmp / "connector"),
    }))
    test_case.enterContext(patch.object(sys, "path", [str(CONN_SOURCE / "app"), str(CONN_SOURCE / "scripts"), *sys.path]))
    test_case.enterContext(patch.dict(sys.modules, {}))
    for mod_name in ("shoplib", "browser_auth", "browser_adapters", "server", "linker", "pop_connection", "redaction"):
        sys.modules.pop(mod_name, None)
    import browser_auth, linker, pop_connection, server, shoplib
    return tmp, shoplib, pop_connection, browser_auth, server, linker


class DailyFeedback0512Tests(unittest.TestCase):
    def test_process_is_owned_uses_win32_snapshot_without_powershell_timeout(self):
        _, sl, *_ = load_connection_modules(self)
        if os.name != "nt":
            self.skipTest("Windows Win32 snapshot verification")
        # Must verify real current PID -> PPID without invoking slow PowerShell!
        with patch.object(sl.subprocess, "run", side_effect=subprocess.TimeoutExpired(["powershell"], 5)):
            self.assertTrue(sl.process_is_owned(os.getpid(), os.getppid()))
            self.assertTrue(sl.process_is_owned(os.getpid(), os.getpid()))
            self.assertFalse(sl.process_is_owned(os.getpid(), 999999999))
        # Fallback path when Win32 snapshot is unavailable must use timeout >= 20s
        seen_timeouts = []

        def fake_run(cmd, **kwargs):
            seen_timeouts.append(kwargs.get("timeout"))
            return subprocess.CompletedProcess(cmd, 0, str(os.getppid()).encode(), b"")

        with patch.object(sl, "_win32_parent_pids", return_value=None), \
             patch.object(sl.subprocess, "run", side_effect=fake_run):
            self.assertTrue(sl.process_is_owned(os.getpid(), os.getppid()))
        self.assertTrue(seen_timeouts and all(t >= 20 for t in seen_timeouts), seen_timeouts)

    def test_confirmed_shop_name_resume_releases_mismatch_handoff_and_preserves_browser(self):
        _, sl, pop, _, _, cli = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        spoken = "口述简称"
        official = "官方完整店名"

        # Step 1: initial dispatch creates original.json and pending record
        def first_api(route, payload=None):
            if route == "/api/connect":
                return 200, {
                    "ok": True,
                    "profile": "hm-spoken-task1",
                    "authorizationRequestedProfile": payload["profile"],
                    "jobId": "job-mismatch-1",
                    "authorizationRequestId": payload["authorizationRequestId"],
                }
            raise AssertionError(route)

        first = pop.dispatch(
            sl, first_api,
            {"profile": "hm-spoken", "shopName": spoken, "venderId": ""},
            {"query": spoken, "shopName": spoken, "venderId": ""},
        )
        self.assertTrue(first["ok"])
        # Step 2: browser identity mismatch marks profile rejected and pending closed with outcome=mismatch
        sl.mark_auth_pending("hm-spoken-task1", "job-mismatch-1", "", spoken)
        sl.mark_auth_rejected("hm-spoken-task1")
        pending = sl.load_pending()
        sl.save_pending({**pending, "stage": "mismatch", "outcome": "mismatch", "processRunning": False})

        args = NS(
            shop=spoken, profile=None, no_auth=False, no_open=False, no_wait=False,
            resume=True, fresh=False, browser_config=None, timeout=60,
            confirmed_shop_name=official,
        )
        dispatched_payloads = []

        def second_api(route, payload=None):
            if route == "/api/connect":
                dispatched_payloads.append(payload)
                return 200, {
                    "ok": True,
                    "profile": "hm-official-task2",
                    "authorizationRequestedProfile": payload["profile"],
                    "jobId": "job-confirmed-2",
                    "authorizationRequestId": payload["authorizationRequestId"],
                    "stage": "waiting_login",
                }
            raise AssertionError(route)

        # Safety negative: if CLI is not idle, MUST NOT release or dispatch!
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(sl, "resolve", return_value={"status": "needs_auth", "shopName": spoken, "suggestedProfile": "hm-spoken-2"}), \
             patch.object(cli, "_lost_job", return_value=True), \
             patch.object(cli, "_cli_idle", return_value=False), \
             patch.object(cli, "ensure_embedded_server"), \
             patch.object(cli, "api", side_effect=second_api):
            blocked = cli._cmd_ensure_shop(args, wait_timeout=60)
        self.assertEqual(blocked["errorKind"], "result_unknown")
        self.assertEqual(dispatched_payloads, [])

        # Happy path: CLI idle + lost job + no valid credentials -> releases old mismatch handoff and proceeds!
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(sl, "resolve", return_value={"status": "needs_auth", "shopName": spoken, "suggestedProfile": "hm-spoken-2"}), \
             patch.object(cli, "_lost_job", return_value=True), \
             patch.object(cli, "_cli_idle", return_value=True), \
             patch.object(cli, "ensure_embedded_server"), \
             patch.object(cli, "wait_job", return_value={"ok": True, "status": "awaiting_auth", "job": {"id": "job-confirmed-2", "status": "waiting", "stage": "waiting_login"}}), \
             patch.object(cli, "api", side_effect=second_api):
            resumed = cli._cmd_ensure_shop(args, wait_timeout=60)
        self.assertEqual(resumed["status"], "awaiting_auth", resumed)
        self.assertEqual(len(dispatched_payloads), 1)
        self.assertEqual(dispatched_payloads[0]["shopName"], official)
        self.assertEqual(dispatched_payloads[0]["browserConfig"]["confirmedShopName"], official)
        self.assertEqual(dispatched_payloads[0]["browserConfig"]["shopIdentity"]["shopName"], spoken)

    def test_callback_unknown_exact_resume_releases_only_when_verified_auth_missing(self):
        _, sl, pop, _, _, cli = load_connection_modules(self)
        sl.profiles_dir().mkdir(parents=True, exist_ok=True)
        shop = "测试未知回调店"

        def first_api(route, payload=None):
            return 200, {
                "ok": True,
                "profile": "hm-cb-task1",
                "authorizationRequestedProfile": payload["profile"],
                "jobId": "job-cb-1",
                "authorizationRequestId": payload["authorizationRequestId"],
            }

        pop.dispatch(sl, first_api, {"profile": "hm-cb", "shopName": shop, "venderId": ""}, {"query": shop, "shopName": shop, "venderId": ""})
        sl.mark_auth_pending("hm-cb-task1", "job-cb-1", "", shop)
        (sl.profiles_dir() / "hm-cb-task1.json").write_text("{}", encoding="utf-8")
        pending = {**sl.load_pending(), "stage": "paused", "outcome": "callback_unknown", "processRunning": False}
        sl.save_pending(pending)

        # Invariant: pop_connection.release_lost MUST still reject callback_unknown!
        self.assertFalse(pop.release_lost(sl, pending, lambda: True))

        # Bare ensure-shop without --job-id stays paused and tells host how to reconcile exact task
        bare_args = NS(shop=shop, profile=None, no_auth=False, no_open=False, no_wait=True,
                       resume=False, fresh=False, browser_config=None, timeout=60)
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(sl, "resolve", return_value={"status": "needs_auth", "shopName": shop}):
            bare = cli._cmd_ensure_shop(bare_args)
        self.assertEqual(bare["status"], "paused")
        self.assertEqual(bare["errorKind"], "callback_unknown")
        self.assertIn("--job-id", bare.get("nextAction", ""))

        exact_args = NS(shop=shop, profile="hm-cb-task1", job_id="job-cb-1", resume=True, fresh=False, no_auth=False)

        # Unsafe cases MUST NOT release: network error, live identity returned, CLI busy, no_auth=True
        for verify_effect, cli_idle, no_auth in [
            (sl.VerifyError("network", "offline"), True, False),
            (sl.VerifyError("permission", "denied"), True, False),
            (sl.VerifyError("local_cli_timeout", "slow"), True, False),
            ({"shopName": shop, "venderId": "123", "shopId": "456"}, True, False),
            (sl.VerifyError("auth_missing", "empty"), False, False),
            (sl.VerifyError("auth_missing", "empty"), True, True),
        ]:
            with self.subTest(verify_effect=repr(verify_effect), cli_idle=cli_idle, no_auth=no_auth):
                test_args = NS(**{**vars(exact_args), "no_auth": no_auth})
                side = verify_effect if isinstance(verify_effect, Exception) else None
                ret = None if isinstance(verify_effect, Exception) else verify_effect
                with patch.object(cli, "_env_blockers", return_value=None), \
                     patch.object(cli, "_connector_job_absent", return_value=True), \
                     patch.object(cli, "_cli_idle", return_value=cli_idle), \
                     patch.object(sl, "verify_profile", side_effect=side, return_value=ret):
                    out = cli._cmd_ensure_shop(test_args)
                self.assertEqual(out["status"], "paused", out)
                self.assertFalse(out.get("retryAllowed"))

        # Safe case: CLI idle + connector idle + no native completion + official verify_profile -> auth_missing!
        with patch.object(cli, "_env_blockers", return_value=None), \
             patch.object(cli, "_connector_job_absent", return_value=True), \
             patch.object(cli, "_cli_idle", return_value=True), \
             patch.object(sl, "verify_profile", side_effect=sl.VerifyError("auth_missing", "empty")):
            released = cli._cmd_ensure_shop(exact_args)
        self.assertEqual(released["status"], "released", released)
        self.assertTrue(released["ok"])
        self.assertTrue(released["retryAllowed"])
        self.assertEqual(pop.pending_for_query(sl, shop), {})

    def test_observe_finds_logged_in_workspace_tab_despite_risk_or_closed_original_page(self):
        # Case A: original tab stays on aq.jd.com/certified while logged-in workbench is in another tab
        risk_page = Mock(url="https://aq.jd.com/certified/index")
        risk_page.is_closed.return_value = False
        work_page = Mock(url="https://shop.jd.com/jdm/home")
        work_page.is_closed.return_value = False
        ctrl = Mock(page=risk_page, context=Mock(pages=[risk_page, work_page]), oauth_identity=None,
                    external_shop=False, _next_login_activation=float("inf"))
        ctrl._result.side_effect = lambda value: value

        with patch.object(hcc, "page_identity", side_effect=lambda p: {"shopName": "目标店铺", "shopId": "99"} if p is work_page else {}):
            res = hcc.HostConnectionController._observe(ctrl)
        self.assertTrue(res["loggedIn"], res)
        self.assertEqual(res["challenge"], "")
        self.assertEqual(res["identity"]["shopName"], "目标店铺")
        self.assertIs(ctrl.page, work_page)

        # Case B: original risk tab was closed, workbench tab is open; check_workspace_after_login also recovers
        closed_risk = Mock(url="https://aq.jd.com/certified/index")
        closed_risk.is_closed.return_value = True
        ctrl2 = hcc.HostConnectionController(Path(self.enterContext(tempfile.TemporaryDirectory())))
        ctrl2.context = Mock(pages=[closed_risk, work_page])
        ctrl2.page = closed_risk
        ctrl2.profile = Path(ctrl2.root)
        ctrl2._result = lambda value=None: dict(ok=True, **(value or {}))
        with patch.object(hcc, "page_identity", side_effect=lambda p: {"shopName": "目标店铺"} if p is work_page else {}):
            res2 = ctrl2.check_workspace_after_login()
        self.assertIsNotNone(res2)
        self.assertTrue(res2["loggedIn"], res2)
        self.assertIs(ctrl2.page, work_page)

    def test_cancel_cleanup_already_closed_browser_and_embedded_httpd_finally_and_oauth_permission(self):
        # A) HostConnectionController._close treats already-closed browser idempotently
        ctrl = hcc.HostConnectionController(Path(self.enterContext(tempfile.TemporaryDirectory())))
        ctrl.context = Mock()
        ctrl.context.close.side_effect = RuntimeError("Target page, context or browser has been closed")
        pw1 = ctrl._playwright = Mock()
        res = ctrl._close()
        self.assertEqual(res, {"ok": True})
        pw1.stop.assert_called_once()
        self.assertIsNone(ctrl.context)
        self.assertIsNone(ctrl._playwright)

        # Non-closed close error still raises
        ctrl2 = hcc.HostConnectionController(Path(self.enterContext(tempfile.TemporaryDirectory())))
        ctrl2.context = Mock()
        ctrl2.context.close.side_effect = RuntimeError("unexpected-io-failure")
        pw2 = ctrl2._playwright = Mock()
        with self.assertRaises(RuntimeError):
            ctrl2._close()
        pw2.stop.assert_called_once()
        self.assertIsNone(ctrl2._playwright)

        # B) close_embedded_server MUST call httpd.shutdown() and server_close() when worker has stopped,
        # while still preserving the safety invariant of not stopping httpd if worker liveness is alive/unknown!
        _, _, _, _, _, cli = load_connection_modules(self)
        stopped_worker = Mock()
        stopped_worker.is_alive.return_value = False
        fake_job = Mock(status="cancelled")
        fake_job.shutdown.return_value = False
        fake_job._worker_thread = stopped_worker
        fake_job.cleanup_issues = ["browser_close:RuntimeError"]
        fake_httpd = Mock()
        fake_httpd.RequestHandlerClass.manager.current.return_value = fake_job
        fake_thread = Mock()
        cli._EMBEDDED_HTTPD = fake_httpd
        cli._EMBEDDED_THREAD = fake_thread
        with self.assertRaises(RuntimeError) as ctx:
            cli.close_embedded_server()
        fake_httpd.shutdown.assert_called_once()
        fake_httpd.server_close.assert_called_once()
        self.assertIsNone(cli._EMBEDDED_HTTPD)
        self.assertIsNone(cli._EMBEDDED_THREAD)
        self.assertIn("browser_close:RuntimeError", str(ctx.exception))

        # Safety invariant: alive worker must NOT stop httpd
        alive_worker = Mock()
        alive_worker.is_alive.return_value = True
        fake_job2 = Mock(status="cancelled", _worker_thread=alive_worker, cleanup_issues=["worker_alive"])
        fake_job2.shutdown.return_value = False
        fake_httpd2 = Mock()
        fake_httpd2.RequestHandlerClass.manager.current.return_value = fake_job2
        cli._EMBEDDED_HTTPD = fake_httpd2
        cli._EMBEDDED_THREAD = Mock()
        with self.assertRaises(RuntimeError):
            cli.close_embedded_server()
        fake_httpd2.shutdown.assert_not_called()
        cli._EMBEDDED_HTTPD = cli._EMBEDDED_THREAD = None

        # C) _confirm detects unwhitelisted / no-permission OAuth page banner immediately
        ctrl3 = hcc.HostConnectionController(Path(self.enterContext(tempfile.TemporaryDirectory())))
        ctrl3.page = Mock(url="https://passport.jd.com/oauth/authorize?client_id=1")
        with patch.object(ctrl3, "_launch"), \
             patch.object(ctrl3, "_observe", return_value={"loggedIn": True, "challenge": ""}), \
             patch.object(hcc, "_page_text", return_value="提示：当前店铺未开白，无权限使用该应用"), \
             patch.object(ctrl3, "_result", side_effect=lambda extra=None: {"ok": True, **(extra or {})}):
            out = ctrl3._confirm()
        self.assertIn("未开白", out.get("challenge", ""))

    def test_compare_equalizes_before_after_display_size_without_touching_originals(self):
        compare = load_refresh("compare")
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = tmp / "run-eq"
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        (run / "job.json").write_text(json.dumps({"shopName": "木桶店", "venderId": 5, "profile": "pop-test"}), encoding="utf-8")
        before_path = run / "sources" / "src1.img"
        after_path = run / "generated" / "gen1.png"
        Image.new("RGB", (1536, 1536), (200, 100, 50)).save(before_path, format="PNG")
        Image.new("RGB", (1024, 1024), (50, 150, 200)).save(after_path, format="PNG")
        before_bytes = before_path.read_bytes()
        after_bytes = after_path.read_bytes()
        (run / "plan-batch.json").write_text(json.dumps({
            "products": [{
                "productId": 1001,
                "title": "实木椭圆泡澡桶",
                "positions": [{"key": "gen1", "sourceKey": "src1", "group": "0000000000", "position": 1}],
            }]
        }), encoding="utf-8")

        compare.main(["compare.py", str(run)])
        out = run / "comparisons" / "1001-compare.png"
        self.assertTrue(out.is_file())
        with Image.open(out) as canvas:
            # Both 1536x1536 and 1024x1024 must be aligned to 1024x1024 display size!
            expected_w = compare.MARGIN * 2 + 1024 * 2 + compare.GAP
            expected_h = compare.TITLE_H + compare.ROW_LABEL_H + 1024 + compare.GAP + compare.MARGIN
            self.assertEqual(canvas.size, (expected_w, expected_h))
        # Original files remain byte-for-byte untouched
        self.assertEqual(before_path.read_bytes(), before_bytes)
        self.assertEqual(after_path.read_bytes(), after_bytes)

    def test_download_sources_writes_reference_context_and_run_all_preupload_qa(self):
        dl = load_refresh("download_sources")
        run_all = load_refresh("run_all")
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = tmp / "run-ref"
        (run / "sources").mkdir(parents=True)
        (run / "products" / "1001").mkdir(parents=True)
        (run / "job.json").write_text(json.dumps({
            "shopName": "木桶店", "venderId": 5, "profile": "pop-test",
            "productIds": [1001], "scope": "main", "mainPositions": [1],
        }), encoding="utf-8")
        # Cached slot 1 source
        Image.new("RGB", (64, 64), "brown").save(run / "sources" / "src1.img", format="PNG")
        (run / "plan-batch.json").write_text(json.dumps({
            "products": [{"productId": 1001, "title": "实木加高椭圆泡澡桶", "positions": [
                {"key": "gen1", "sourceKey": "src1", "url": "jfs/pos1.jpg", "group": "0000000000", "position": 1}
            ]}],
            "tasks": {"gen1": {
                "key": "gen1", "sourceKey": "src1", "productId": 1001, "scope": "main",
                "currentUrl": "jfs/pos1.jpg", "absoluteUrl": "https://img10.360buyimg.com/imgzone/jfs/pos1.jpg",
            }},
        }), encoding="utf-8")
        (run / "products" / "1001" / "before-apply.json").write_text(json.dumps({
            "productInfo": {"productId": 1001, "productName": "实木加高椭圆泡澡桶"},
            "skuList": [
                {"skuId": 301, "skuName": "碳化木 120×65×70cm 带盖椭圆桶", "length": 1200, "width": 650, "height": 700,
                 "saleAttrs": [{"dim": 1, "attrValues": "120×65×70cm加高椭圆"}]},
            ],
            "material": {"mainImages": [{"uuid": "0000000000", "imageInfoList": [
                {"orderSort": 1, "imgUrl": "jfs/pos1.jpg"},
                {"orderSort": 2, "imgUrl": "jfs/pos2-side.jpg"},
                {"orderSort": 3, "imgUrl": "jfs/pos3-top.jpg"},
            ]}]},
        }), encoding="utf-8")

        dl.main(["download_sources.py", str(run)])
        ctx_path = run / "reference-context.json"
        self.assertTrue(ctx_path.is_file())
        ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
        prod = ctx["products"]["1001"]
        self.assertEqual(len(prod["siblingCarouselUrls"]), 2)
        self.assertEqual(prod["siblingCarouselUrls"][0]["url"], "jfs/pos2-side.jpg")
        self.assertTrue(any("120" in json.dumps(s, ensure_ascii=False) for s in prod["skuDimensions"]))

        # Optional --reference-angles downloads sibling angle photos into reference-angles/
        buf = io.BytesIO()
        Image.new("RGB", (40, 40), "tan").save(buf, format="PNG")
        fake_resp = Mock(status_code=200, content=buf.getvalue())
        fake_resp.raise_for_status = Mock()
        with patch.object(dl.requests, "get", return_value=fake_resp):
            dl.main(["download_sources.py", str(run), "--reference-angles", "2"])
        angles = sorted((run / "sources" / "reference-angles").glob("1001-*.img"))
        self.assertEqual(len(angles), 2)

        # run_all --preupload-qa maps cleanly to ['compare'] without dispatching upload/generate
        steps, _, _, _ = run_all.parse_args(["run_all.py", str(run), "--preupload-qa"])
        self.assertEqual(steps, ["compare"])

    def test_actionable_error_messages_for_carousel_selection_redo_and_missing_python312(self):
        # 1) --main-selection with non-1 positions tells host to omit --main-selection
        args = NS(
            main_selection="all-groups", scope="main", sku_id=[], from_main_run=None,
            copy_batch_report=None, exclude_source_product=[], max_images=None,
            approved_sample=None, approved_prompt_file=None, image_prompts_file=None,
            reuse_approved_prompt=False, use_host_design=False,
        )
        job = {"profile": "p", "venderId": 1, "shopName": "s", "productIds": [1001], "mainPositions": [2, 3, 4, 5]}
        with self.assertRaises(ValueError) as ctx1:
            refresh_selection.configure(job, args)
        self.assertIn("省略 --main-selection", str(ctx1.exception))

        # 2) --main-selection with missing products mentions --products
        job2 = {"profile": "p", "venderId": 1, "shopName": "s", "productIds": [], "mainPositions": [1]}
        with self.assertRaises(ValueError) as ctx2:
            refresh_selection.configure(job2, args)
        self.assertIn("--products", str(ctx2.exception))

        # 3) generate.py redo hint mentions new_job.py while keeping original message prefix
        gen = load_refresh("generate")
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = tmp / "run-redo"
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        (run / "job.json").write_text(json.dumps({"shopName": "店", "venderId": 1, "profile": "p"}), encoding="utf-8")
        (run / "plan-batch.json").write_text(json.dumps({
            "products": [{"productId": 1001, "title": "品", "positions": [{"key": "k1", "sourceKey": "s1", "url": "jfs/a.jpg", "group": "0000000000", "position": 1}]}],
            "tasks": {"k1": {"key": "k1", "sourceKey": "s1", "productId": 1001, "scope": "main", "currentUrl": "jfs/a.jpg", "absoluteUrl": "https://img10.360buyimg.com/imgzone/jfs/a.jpg"}},
        }), encoding="utf-8")
        out_img = run / "generated" / "k1.png"
        Image.new("RGB", (32, 32), "blue").save(out_img)
        from heideng_merchant.safety import file_sha
        (run / "internal-generation.json").write_text(json.dumps({
            "k1": {"status": "succeeded", "attempts": 1, "prompt": "旧提示词", "outputSha256": file_sha(out_img)}
        }), encoding="utf-8")
        (run / "host-prompts.json").write_text(json.dumps({"k1": "新提示词"}), encoding="utf-8")
        with self.assertRaises(ValueError) as ctx3:
            gen.main(["generate.py", str(run), "--quote-only"])
        self.assertIn("图片已有原请求回执；修改设计须作为明确的重做任务", str(ctx3.exception))
        self.assertIn("new_job.py", str(ctx3.exception))

        # 4) jdo_bridge_probe clearly distinguishes missing local Python 3.12 from platform throttling
        probe = load_listing_module("jdo_bridge_probe")
        st = probe.bridge_status(exe="jdo-cli.exe", python=None, runtime_ok=None)
        self.assertFalse(st["available"])
        self.assertIn("并非京东平台限流", st["userMessage"])
        self.assertIn("HEIDENG_MERCHANT_PYTHON312", st["userMessage"])


if __name__ == "__main__":
    unittest.main()

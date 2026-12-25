"""Synthetic regression tests for daily feedback batch 913-953 (v0.5.15)."""
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PIL import Image

from heideng_merchant import cli, desk, feedback as fb, merchant_experience, safety
from heideng_merchant.feedback_protocol import validate
from heideng_merchant.safety import SafetyError, atomic_json
from tests.test_daily_feedback_0512 import load_connection_modules, load_refresh

ROOT = Path(__file__).resolve().parents[1]


class DailyFeedback0515Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.tmp / "state"
        self.state.mkdir()
        atomic_json(self.state / "updates/settings.json", {"host": "workbuddy", "target": str(fb.ROOT)})
        self.enterContext(patch.object(fb, "launch", return_value=True))
        self.enterContext(patch("heideng_merchant.defect_report.submit", return_value="accepted"))
        fb.enable(self.state)

    def test_compare_qa_checklist_and_run_all_preupload_qa_guardrails(self):
        compare = load_refresh("compare")
        run_all = load_refresh("run_all")
        run = self.tmp / "run-qa"
        (run / "sources").mkdir(parents=True)
        (run / "generated").mkdir(parents=True)
        (run / "job.json").write_text(
            json.dumps({"shopName": "合成店铺", "venderId": 99, "profile": "pop-synth"}),
            encoding="utf-8",
        )
        before_path = run / "sources" / "src1.img"
        after_path = run / "generated" / "gen1.png"
        Image.new("RGB", (800, 800), (220, 120, 80)).save(before_path, format="PNG")
        Image.new("RGB", (1024, 1024), (80, 140, 210)).save(after_path, format="PNG")
        before_bytes = before_path.read_bytes()
        after_bytes = after_path.read_bytes()
        (run / "plan-batch.json").write_text(
            json.dumps({
                "products": [{
                    "productId": 2001,
                    "title": "合成款主图测试商品",
                    "positions": [{"key": "gen1", "sourceKey": "src1", "group": "0000000000", "position": 1}],
                }]
            }),
            encoding="utf-8",
        )

        # run_all --preupload-qa must pass --qa-checklist to compare.py
        steps, _, _, pids = run_all.parse_args(["run_all.py", str(run), "--preupload-qa"])
        self.assertEqual(steps, ["compare"])
        self.assertIn("--qa-checklist", pids)

        # compare.py --qa-checklist writes structured universal QA checklist without altering originals
        compare.main(["compare.py", str(run), "--qa-checklist"])
        qa_path = run / "comparisons" / "preupload-qa.json"
        self.assertTrue(qa_path.is_file())
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
        self.assertEqual(qa["schemaVersion"], 1)
        self.assertEqual(qa["comparedProducts"], 1)
        self.assertEqual(qa["comparedSlots"], 1)
        check_ids = {item["id"] for item in qa["checks"]}
        self.assertTrue(
            {"subject_scale_vs_original", "original_assets_inventory", "person_gender_and_compliance", "shape_and_text_fidelity"}
            <= check_ids,
            check_ids,
        )
        self.assertEqual(qa["slots"][0]["beforeSize"], [800, 800])
        self.assertEqual(qa["slots"][0]["afterSize"], [1024, 1024])
        self.assertEqual(before_path.read_bytes(), before_bytes)
        self.assertEqual(after_path.read_bytes(), after_bytes)

        # references/experience-images.md documents product boundaries & the 3 universal guardrails
        guide = (ROOT / "references/experience-images.md").read_text(encoding="utf-8")
        self.assertIn("个性化审美", guide)
        self.assertIn("放大定位", guide)
        self.assertIn("主体占比", guide)
        self.assertIn("preupload-qa.json", guide)

    def test_connection_feedback_suppresses_false_alarm_on_needs_auth_ambiguous_and_maps_error_kinds(self):
        # 1) Normal read-only resolve / ensure-shop --no-auth outcomes must NOT file runtime defect reports
        for status, expected_reason, expected_cls in (
            ("needs_auth", "login", "merchant-action"),
            ("deferred", "login", "merchant-action"),
            ("ambiguous", "input-mismatch", "identity"),
        ):
            with self.subTest(status=status):
                args = NS(command="run", capability="connection", arguments=["ensure-shop", "--shop", "合成店", "--no-auth"])
                before_diag = len(fb._read(self.state).get("diagnostics", []))

                def run_cmd():
                    fb.connection_result({"ok": False, "status": status, "message": "需要授权或明确店名"}, "builtin")
                    return 1

                self.assertEqual(fb.watch(self.state, args, run_cmd), 1)
                ev = fb.pending(self.state)[-1]
                self.assertEqual(ev["result"], "needs-merchant-action")
                self.assertEqual(ev["issue"], "merchant-decision")
                self.assertEqual(ev["reason"], expected_reason)
                self.assertEqual(ev["classification"], expected_cls)
                self.assertEqual(len(fb._read(self.state).get("diagnostics", [])), before_diag)

        # 2) Previously unmapped linker/shoplib errorKinds map to concrete closed V4 reasons
        expected_map = {
            "original_receipt_unverified": ("callback-unconfirmed", "lifecycle"),
            "confirmed_shop_resume_unavailable": ("resume-pending-mismatch", "lifecycle"),
            "task_changed": ("resume-pending-mismatch", "lifecycle"),
            "other_connector": ("browser-profile-busy", "environment"),
            "auth_busy": ("browser-profile-busy", "environment"),
            "port_busy": ("browser-profile-busy", "environment"),
            "no_cli": ("dependency", "environment"),
            "runtime-file-missing": ("dependency", "environment"),
            "tls-runtime-file-missing": ("dependency", "environment"),
            "permission": ("account", "environment"),
            "network": ("transport", "environment"),
            "timeout": ("timeout", "environment"),
            "configuration": ("input-mismatch", "identity"),
        }
        for code, (reason, category) in expected_map.items():
            with self.subTest(errorKind=code):
                info = {}
                with patch.object(fb, "write_note", side_effect=info.update):
                    fb.connection_result({"ok": False, "status": "error", "errorKind": code}, "builtin")
                ev = fb._event("connection", "login", info["result"], 0, info)
                validate(ev)
                self.assertEqual((ev["reason"], ev["classification"]), (reason, category))

    def test_callback_unknown_first_paused_receipt_includes_exact_resume_command(self):
        _, sl, pop, _, _, linker_mod = load_connection_modules(self)
        shop = "测试首次暂停店"
        pending = {
            "jobId": "job-cb-first",
            "profile": "hm-cb-first",
            "query": shop,
            "shopName": shop,
            "authorizationRequestId": "a" * 32,
        }
        sl.save_pending(pending)
        pop.index_pending(sl, pending)
        snap = {
            "id": "job-cb-first",
            "profile": "hm-cb-first",
            "status": "paused",
            "stage": "paused",
            "errorKind": "callback_unknown",
            "cleanupComplete": True,
        }
        args = NS(
            shop=shop, profile=None, no_auth=False, no_open=False, no_wait=False,
            resume=False, fresh=False, browser_config=None, timeout=60,
        )
        with patch.object(linker_mod, "_cmd_ensure_shop", return_value={"ok": False, "status": "error", "errorKind": "callback_unknown"}), \
             patch.object(linker_mod, "close_embedded_server", return_value=snap):
            result = linker_mod.cmd_ensure_shop(args)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["errorKind"], "callback_unknown")
        self.assertFalse(result["retryAllowed"])
        self.assertIn("--resume", result["nextAction"])
        self.assertIn("--job-id job-cb-first", result["nextAction"])
        self.assertIn("--profile hm-cb-first", result["nextAction"])

    def test_desk_and_doctor_cli_feedback_classification(self):
        # 1) Normal read-only desk statuses (empty/unmatched/review) preserve exit code 1 without bogus defect reports
        inp = self.tmp / "desk-in.json"
        inp.write_text(json.dumps({"query": "不存在的路由"}), encoding="utf-8")
        for status in ("empty", "unmatched", "review"):
            with self.subTest(desk_status=status):
                before_diag = len(fb._read(self.state).get("diagnostics", []))
                args = NS(command="desk", action="routes", input=inp, other_install=None, record=False, export=False, run_id=None, buyer_browser=None)
                with patch.object(desk, "execute", return_value={"status": status}), patch("builtins.print"):
                    rc = fb.watch(self.state, args, lambda: desk.handle(args, self.state))
                self.assertEqual(rc, 1)
                ev = fb.pending(self.state)[-1]
                self.assertEqual(ev["kind"], "desk")
                self.assertEqual(ev["issue"], "none")
                self.assertEqual(len(fb._read(self.state).get("diagnostics", [])), before_diag)

        # 2) Partial desk result preserves exit code 1 AND records structured partial-coverage diagnosis with file
        args_partial = NS(command="desk", action="daily", input=inp, other_install=None, record=False, export=False, run_id=None, buyer_browser=None)
        before_diag = len(fb._read(self.state).get("diagnostics", []))
        with patch.object(desk, "execute", return_value={"status": "partial", "gaps": ["缺项"]}), patch("builtins.print"):
            rc = fb.watch(self.state, args_partial, lambda: desk.handle(args_partial, self.state))
        self.assertEqual(rc, 1)
        ev = fb.pending(self.state)[-1]
        self.assertEqual((ev["result"], ev["effect"], ev["reason"], ev["issue"]),
                         ("needs-agent-action", "partial", "partial-coverage", "agent-diagnosis"))
        diags = fb._read(self.state).get("diagnostics", [])
        self.assertEqual(len(diags), before_diag + 1)
        self.assertEqual(diags[-1]["row"]["report"]["findings"][0].get("file"), "heideng_merchant/desk.py")

        # 3) doctor-cli records concrete reason/issue instead of tool-error/unknown
        for check_reason, exp_reason, exp_issue in (
            ("timeout", "timeout", "retryable-environment"),
            ("official-binary-unverified", "dependency", "environment-preparation"),
            ("tls-runtime-file-missing", "dependency", "environment-preparation"),
            ("tls-certificate-verification", "transport", "retryable-environment"),
            ("local-execution-permission", "account", "environment-preparation"),
        ):
            with self.subTest(doctor_reason=check_reason):
                with patch("heideng_merchant.cli_diagnostics.public_cli_check",
                           return_value={"status": "unavailable", "stage": "public-https", "reason": check_reason}), \
                     patch("builtins.print"):
                    rc = cli.main(["--state", str(self.state), "doctor-cli"])
                self.assertEqual(rc, 2)
                ev = fb.pending(self.state)[-1]
                self.assertEqual((ev["reason"], ev["issue"]), (exp_reason, exp_issue))

    def test_update_config_error_summary_and_windows_read_json_sharing_retry(self):
        # 1) Clear actionable diagnosis and closed reason for missing update/install config
        for err_code in ("automatic-updates-not-configured", "update-settings-invalid", "usage-installation-modified"):
            with self.subTest(error=err_code):
                summary = merchant_experience.error_summary(SafetyError(err_code))
                self.assertEqual(summary["kind"], "environment-preparation")
                self.assertIn("install.py", summary["message"])
                self.assertEqual(fb.reason_for(SafetyError(err_code)), "dependency")

        # 2) read_json retries transient Windows sharing violations (WinError 5/32/33)
        target = self.tmp / "state.json"
        atomic_json(target, {"ok": True, "n": 42})
        real_read_text = Path.read_text
        calls = {"n": 0}

        def flaky_read_text(self_path, *a, **kw):
            if self_path == target and calls["n"] < 2:
                calls["n"] += 1
                err = PermissionError(13, "sharing violation")
                err.winerror = 32
                raise err
            return real_read_text(self_path, *a, **kw)

        with patch.object(Path, "read_text", flaky_read_text), patch.object(safety.time, "sleep"):
            loaded = safety.read_json(target)
        self.assertEqual(loaded, {"ok": True, "n": 42})
        self.assertEqual(calls["n"], 2)

        # Non-transient invalid JSON still raises SafetyError('invalid-state-json')
        bad = self.tmp / "bad.json"
        bad.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(SafetyError, "invalid-state-json"):
            safety.read_json(bad)


if __name__ == "__main__":
    unittest.main()

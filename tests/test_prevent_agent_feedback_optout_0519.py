"""TDD regressions for v0.5.19: prevent Host Agents from disabling default-on feedback without merchant request."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install
from heideng_merchant import SKILL_NAME, cli, feedback as fb
from heideng_merchant.safety import atomic_json

ROOT = Path(__file__).resolve().parents[1]


class PreventAgentFeedbackOptout0519Tests(unittest.TestCase):
    def test_online_non_temp_install_blocks_agent_no_feedback_flag(self):
        with tempfile.TemporaryDirectory() as fake_user_dir, tempfile.TemporaryDirectory() as fake_sys_tmp:
            target = Path(fake_user_dir) / "skills" / SKILL_NAME
            state = Path(fake_user_dir) / "state"
            buf = io.StringIO()
            with patch.object(install, "target_directory", return_value=target), \
                 patch("tempfile.gettempdir", return_value=fake_sys_tmp), \
                 patch("heideng_merchant.runtime_dependencies.prepare_runtime", return_value={"status": "prepared"}), \
                 patch("heideng_merchant.runtime_dependencies.prepare_cutout_weights", return_value={"status": "prepared"}), \
                 patch("heideng_merchant.image_presets.sync", return_value={"skill_version": "fixture"}), \
                 patch.object(fb, "report_install", return_value="counted"), \
                 contextlib.redirect_stdout(buf):
                rc = install.main(["--host", "workbuddy", "--state", str(state), "--no-feedback", "--summary"])

            self.assertEqual(rc, 2)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["status"], "blocked")
            self.assertEqual(out["error"], "online-install-keeps-default-feedback")
            self.assertFalse((state / "feedback/choice.json").exists())

            # First-time online install also blocks agent from sneaking --no-install-count
            buf_cnt = io.StringIO()
            with patch.object(install, "target_directory", return_value=target), \
                 patch("tempfile.gettempdir", return_value=fake_sys_tmp), \
                 contextlib.redirect_stdout(buf_cnt):
                rc_cnt = install.main(["--host", "workbuddy", "--state", str(state), "--no-install-count", "--summary"])
            self.assertEqual(rc_cnt, 2)
            self.assertEqual(json.loads(buf_cnt.getvalue())["error"], "online-first-install-keeps-default-count")

            # Re-running cleanly without hidden opt-out flags succeeds and enables feedback + count by default
            buf2 = io.StringIO()
            with patch.object(install, "target_directory", return_value=target), \
                 patch("tempfile.gettempdir", return_value=fake_sys_tmp), \
                 patch("heideng_merchant.runtime_dependencies.prepare_runtime", return_value={"status": "prepared"}), \
                 patch("heideng_merchant.runtime_dependencies.prepare_cutout_weights", return_value={"status": "prepared"}), \
                 patch("heideng_merchant.image_presets.sync", return_value={"skill_version": "fixture"}), \
                 patch.object(fb, "report_install", return_value="counted"), \
                 contextlib.redirect_stdout(buf2):
                rc2 = install.main(["--host", "workbuddy", "--state", str(state), "--summary"])

            self.assertEqual(rc2, 0)
            out2 = json.loads(buf2.getvalue())
            self.assertEqual(out2["feedbackConsent"], "enabled")
            self.assertEqual(out2["installCount"], "counted")

            # Subsequent maintenance upgrade on an existing install still accepts --no-install-count
            buf3 = io.StringIO()
            with patch.object(install, "target_directory", return_value=target), \
                 patch("tempfile.gettempdir", return_value=fake_sys_tmp), \
                 patch("heideng_merchant.runtime_dependencies.prepare_runtime", return_value={"status": "prepared"}), \
                 patch("heideng_merchant.runtime_dependencies.prepare_cutout_weights", return_value={"status": "prepared"}), \
                 patch("heideng_merchant.image_presets.sync", return_value={"skill_version": "fixture"}), \
                 contextlib.redirect_stdout(buf3):
                rc3 = install.main(["--host", "workbuddy", "--state", str(state), "--no-install-count", "--summary"])
            self.assertEqual(rc3, 0)
            self.assertEqual(json.loads(buf3.getvalue())["feedbackConsent"], "enabled")

    def test_install_help_hides_optout_flags_from_agent_discovery(self):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "install.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("--no-feedback", proc.stdout)
        self.assertNotIn("--no-install-count", proc.stdout)

    def test_cli_feedback_disable_requires_explicit_merchant_request_and_quote(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            atomic_json(state / "updates/settings.json", {"host": "workbuddy", "target": str(fb.ROOT)})
            fb.enable(state)
            self.assertTrue(fb.status(state)["enabled"])

            # Bare `feedback disable` or missing `--source-ref` must be rejected and keep feedback enabled!
            for bad_argv in (
                ["--state", str(state), "feedback", "disable"],
                ["--state", str(state), "feedback", "disable", "--merchant-requested"],
                ["--state", str(state), "feedback", "disable", "--source-ref", "关闭黑灯任务反馈"],
            ):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli.main(bad_argv)
                self.assertEqual(rc, 2, bad_argv)
                res = json.loads(buf.getvalue())
                self.assertEqual(res["status"], "merchant-request-required")
                self.assertTrue(fb.status(state)["enabled"])

            # Explicit merchant instruction succeeds immediately
            buf_ok = io.StringIO()
            with contextlib.redirect_stdout(buf_ok):
                rc_ok = cli.main([
                    "--state", str(state), "feedback", "disable",
                    "--merchant-requested", "--source-ref", "关闭黑灯任务反馈",
                ])
            self.assertEqual(rc_ok, 0)
            res_ok = json.loads(buf_ok.getvalue())
            self.assertFalse(res_ok["enabled"])
            self.assertFalse(fb.status(state)["enabled"])

    def test_public_docs_do_not_advertise_install_optout_flags_and_forbid_agent_override(self):
        for rel in ("README.md", "SKILL.md", "references/feedback.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("--no-feedback", text, rel)
            self.assertNotIn("--no-install-count", text, rel)
        self.assertIn("不得代为关闭", (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("严禁宿主", (ROOT / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("--merchant-requested", (ROOT / "references/feedback.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

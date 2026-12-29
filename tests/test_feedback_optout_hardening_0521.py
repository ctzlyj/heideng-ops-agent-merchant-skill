"""TDD regressions for v0.5.21: close --offline/--home --no-feedback bypasses & surface feedback status reasons."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install
from heideng_merchant import SKILL_NAME, VERSION, feedback as fb
from heideng_merchant.safety import atomic_json

ROOT = Path(__file__).resolve().parents[1]


class FeedbackOptoutHardening0521Tests(unittest.TestCase):
    def test_offline_and_explicit_home_in_non_temp_dir_cannot_bypass_no_feedback_block(self):
        with tempfile.TemporaryDirectory() as fake_user_dir, tempfile.TemporaryDirectory() as fake_sys_tmp:
            cases = (
                ("offline+no-feedback", lambda h, s: ["--host", "workbuddy", "--state", str(s), "--offline", "--no-feedback", "--summary"]),
                ("home+no-feedback", lambda h, s: ["--host", "workbuddy", "--home", str(h), "--no-feedback", "--summary"]),
                ("home+offline+no-feedback", lambda h, s: ["--host", "workbuddy", "--home", str(h), "--offline", "--no-feedback", "--summary"]),
                ("offline+no-install-count", lambda h, s: ["--host", "workbuddy", "--state", str(s), "--offline", "--no-install-count", "--summary"]),
                ("home+no-install-count", lambda h, s: ["--host", "workbuddy", "--home", str(h), "--no-install-count", "--summary"]),
                ("temp-state-real-target+no-feedback", lambda h, s: ["--host", "workbuddy", "--state", str(Path(fake_sys_tmp) / "s"), "--no-feedback", "--summary"]),
            )
            for idx, (label, make_argv) in enumerate(cases):
                with self.subTest(case=label):
                    fake_home = Path(fake_user_dir) / f"case-{idx}"
                    fake_home.mkdir(parents=True)
                    state = fake_home / ".heideng-merchant"
                    target = fake_home / ".workbuddy/skills" / SKILL_NAME
                    buf = io.StringIO()
                    with patch.object(install, "target_directory", return_value=target), \
                         patch.object(install, "install_source", side_effect=AssertionError("bypassed opt-out guard")), \
                         patch("tempfile.gettempdir", return_value=fake_sys_tmp), \
                         contextlib.redirect_stdout(buf):
                        rc = install.main(make_argv(fake_home, state))
                    self.assertEqual(rc, 2, buf.getvalue())
                    out = json.loads(buf.getvalue())
                    self.assertEqual(out["status"], "blocked")
                    self.assertIn(out["error"], ("online-install-keeps-default-feedback", "online-first-install-keeps-default-count"))
                    self.assertFalse((state / "feedback/choice.json").exists())

    def test_feedback_status_exposes_exact_reason_for_disabled_or_ineligible_states(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            # 1) No updates/settings.json -> not-installed-via-installer
            s1 = base / "no-installer"
            s1.mkdir()
            st1 = fb.status(s1)
            self.assertFalse(st1["enabled"])
            self.assertEqual(st1["reason"], "not-installed-via-installer")

            # 2) host='joycode' -> host-excluded
            s2 = base / "joycode"
            atomic_json(s2 / "updates/settings.json", {"host": "joycode", "target": str(fb.ROOT)})
            st2 = fb.status(s2)
            self.assertFalse(st2["enabled"])
            self.assertEqual(st2["reason"], "host-excluded")

            # 3) target points to another directory -> state-target-mismatch
            s3 = base / "mismatch"
            atomic_json(s3 / "updates/settings.json", {"host": "workbuddy", "target": str(base / "other-target")})
            st3 = fb.status(s3)
            self.assertFalse(st3["enabled"])
            self.assertEqual(st3["reason"], "state-target-mismatch")

            # 4) Explicit choice='no' -> merchant-disabled
            s4 = base / "disabled"
            atomic_json(s4 / "updates/settings.json", {"host": "workbuddy", "target": str(fb.ROOT)})
            fb.disable(s4)
            st4 = fb.status(s4)
            self.assertFalse(st4["enabled"])
            self.assertEqual(st4["reason"], "merchant-disabled")

            # 5) Enabled -> reason='enabled'
            fb.enable(s4)
            st5 = fb.status(s4)
            self.assertTrue(st5["enabled"])
            self.assertEqual(st5["reason"], "enabled")

            # 6) Corrupt updates/settings.json never crashes status -> updater-settings-corrupt
            s6 = base / "corrupt"
            (s6 / "updates").mkdir(parents=True)
            (s6 / "updates/settings.json").write_text("{", encoding="utf-8")
            st6 = fb.status(s6)
            self.assertFalse(st6["enabled"])
            self.assertEqual(st6["reason"], "updater-settings-corrupt")

    def test_windows_drive_letter_casing_does_not_block_feedback_eligibility_or_initialize(self):
        if os.name != "nt":
            self.skipTest("Windows path casing test")
        with tempfile.TemporaryDirectory() as d:
            root = (Path(d) / "skills" / SKILL_NAME).resolve()
            root.mkdir(parents=True)
            state = (Path(d) / "state").resolve()
            state.mkdir(parents=True)
            # Flip drive letter case in settings.json and .merchant-install.json
            def flip_drive(p: Path) -> str:
                s = str(p)
                return (s[0].lower() if s[0].isupper() else s[0].upper()) + s[1:]

            atomic_json(state / "updates/settings.json", {"host": "workbuddy", "target": flip_drive(root)})
            atomic_json(root / ".merchant-install.json", {
                "skill": SKILL_NAME, "version": VERSION, "stateRoot": flip_drive(state),
            })
            self.assertTrue(fb._eligible(state, root))
            self.assertEqual(fb.initialize(state, root), "enabled")
            self.assertEqual(fb.status_reason(state, root), "enabled")


if __name__ == "__main__":
    unittest.main()

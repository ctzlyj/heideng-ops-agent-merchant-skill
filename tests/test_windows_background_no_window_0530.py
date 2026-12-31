"""Regressions for v0.5.30: eliminate Win11 DefTerm 0x800700e8 popups from DETACHED_PROCESS conflict."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from heideng_merchant import fee_wait, feedback, safety, update_client
from heideng_merchant.state import FileLock

ROOT = Path(__file__).resolve().parents[1]
DETACHED_PROCESS = 0x00000008
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WindowsSilentBackgroundLaunchTests(unittest.TestCase):
    def test_safety_flags_strip_detached_and_new_console(self):
        with patch.object(safety, "os", wraps=os) as fake_os:
            fake_os.name = "nt"
            flags = safety.windows_no_window_flags(DETACHED_PROCESS | CREATE_NEW_CONSOLE)
            self.assertEqual(flags & DETACHED_PROCESS, 0)
            self.assertEqual(flags & CREATE_NEW_CONSOLE, 0)
            self.assertTrue(flags & CREATE_NO_WINDOW)
            self.assertTrue(flags & CREATE_NEW_PROCESS_GROUP)
            self.assertEqual(flags & CREATE_BREAKAWAY_FROM_JOB, 0)

            brk = safety.windows_no_window_flags(DETACHED_PROCESS, breakaway=True)
            self.assertEqual(brk & DETACHED_PROCESS, 0)
            self.assertTrue(brk & CREATE_NO_WINDOW)
            self.assertTrue(brk & CREATE_NEW_PROCESS_GROUP)
            self.assertTrue(brk & CREATE_BREAKAWAY_FROM_JOB)

            kw = safety.background_subprocess_kwargs()
            self.assertNotIn("start_new_session", kw)
            self.assertEqual(kw["creationflags"] & DETACHED_PROCESS, 0)
            self.assertTrue(kw["creationflags"] & CREATE_NO_WINDOW)
            self.assertTrue(kw["creationflags"] & CREATE_NEW_PROCESS_GROUP)
            if hasattr(subprocess, "STARTUPINFO"):
                self.assertEqual(kw["startupinfo"].wShowWindow, subprocess.SW_HIDE)

        with patch.object(safety, "os", wraps=os) as fake_posix:
            fake_posix.name = "posix"
            self.assertEqual(safety.windows_no_window_flags(DETACHED_PROCESS), 0)
            self.assertEqual(safety.background_subprocess_kwargs(), {"start_new_session": True})

    def test_background_python_prefers_sibling_pythonw_on_windows(self):
        with tempfile.TemporaryDirectory() as td:
            scripts = Path(td) / "Scripts"
            scripts.mkdir()
            py = scripts / "python.exe"
            py.write_bytes(b"")
            with patch.object(safety, "os", wraps=os) as fake_os:
                fake_os.name = "nt"
                # Falls back to python.exe when pythonw.exe is absent
                self.assertEqual(safety.background_python(py), str(py))
                # Uses sibling pythonw.exe when present
                pyw = scripts / "pythonw.exe"
                pyw.write_bytes(b"")
                self.assertEqual(safety.background_python(py), str(pyw))

    def test_feedback_launch_uses_no_window_and_coalesces_when_sender_lock_busy(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            state.mkdir()
            with patch.object(feedback.subprocess, "Popen") as popen:
                self.assertTrue(feedback.launch(state, "send", "a" * 32))
                popen.assert_called_once()
                argv = popen.call_args.args[0]
                kw = popen.call_args.kwargs
                self.assertIn("feedback_worker.py", argv[3])
                if os.name == "nt":
                    flags = kw.get("creationflags", 0)
                    self.assertTrue(flags & CREATE_NO_WINDOW)
                    self.assertTrue(flags & CREATE_NEW_PROCESS_GROUP)
                    self.assertEqual(flags & DETACHED_PROCESS, 0)
                    self.assertEqual(flags & CREATE_NEW_CONSOLE, 0)
                else:
                    self.assertTrue(kw.get("start_new_session"))

            # When an active worker already holds sender.lock, launch coalesces without spawning a duplicate worker
            with FileLock(state / "feedback" / "sender.lock", timeout=1):
                with patch.object(feedback.subprocess, "Popen") as popen_busy:
                    self.assertFalse(feedback.launch(state, "send", "a" * 32))
                    popen_busy.assert_not_called()

    def test_update_client_maybe_schedule_avoids_detached_process(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            upd = state / "updates"
            upd.mkdir(parents=True)
            sample_settings = {"enabled": True, "target": str(ROOT), "nextCheckAt": 0, "scheduledUntil": 0}
            (upd / "settings.json").write_text(json.dumps(sample_settings), encoding="utf-8")
            with patch("heideng_merchant.update_client.active_usage", return_value=False), \
                 patch("heideng_merchant.update_client.settings", return_value=dict(sample_settings)), \
                 patch("heideng_merchant.update_client.save_settings"), \
                 patch("heideng_merchant.update_cleanup.due", return_value=False), \
                 patch("heideng_merchant.runtime_dependencies.runtime_python", return_value=Path(sys.executable)), \
                 patch.object(update_client.subprocess, "Popen") as popen:
                update_client.maybe_schedule(state)
                popen.assert_called_once()
                kw = popen.call_args.kwargs
                if os.name == "nt":
                    flags = kw.get("creationflags", 0)
                    self.assertTrue(flags & CREATE_NO_WINDOW)
                    self.assertTrue(flags & CREATE_NEW_PROCESS_GROUP)
                    self.assertEqual(flags & DETACHED_PROCESS, 0)
                else:
                    self.assertTrue(kw.get("start_new_session"))

    def test_fee_wait_start_uses_no_window_with_breakaway_and_no_sw_hide(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            state.mkdir()
            fake_child = MagicMock()
            fake_child.stdin = MagicMock()
            with patch.object(fee_wait.subprocess, "Popen", return_value=fake_child) as popen:
                child = fee_wait._start(state, "fee-wait-test", "proof-abc")
                self.assertIs(child, fake_child)
                kw = popen.call_args.kwargs
                if os.name == "nt":
                    flags = kw.get("creationflags", 0)
                    self.assertTrue(flags & CREATE_NO_WINDOW)
                    self.assertTrue(flags & CREATE_NEW_PROCESS_GROUP)
                    self.assertTrue(flags & CREATE_BREAKAWAY_FROM_JOB)
                    self.assertEqual(flags & DETACHED_PROCESS, 0)
                    # Native fee dialog must NOT be suppressed via SW_HIDE
                    self.assertNotIn("startupinfo", kw)
                else:
                    self.assertTrue(kw.get("start_new_session"))

            # WinError 5 on breakaway still falls back to _FOREGROUND
            if os.name == "nt":
                err = OSError("access denied")
                err.winerror = 5
                with patch.object(fee_wait.subprocess, "Popen", side_effect=err):
                    self.assertIs(fee_wait._start(state, "fee-wait-test", "proof-abc"), fee_wait._FOREGROUND)

    def test_refresh_start_job_avoids_detached_process(self):
        start_job = _load_module("test_refresh_start_job_0530", ROOT / "mature/refresh/scripts/start_job.py")
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run"
            run_dir.mkdir()
            fake_proc = MagicMock(pid=43210)
            sys_path_orig = list(sys.path)
            sys.path.insert(0, str(ROOT / "mature/refresh/scripts"))
            try:
                with patch.object(start_job.subprocess, "Popen", return_value=fake_proc) as popen:
                    start_job.main(["start_job.py", str(run_dir), "report.py", "report.log"])
                popen.assert_called_once()
                kw = popen.call_args.kwargs
                self.assertEqual(kw.get("stdin"), subprocess.DEVNULL)
                if os.name == "nt":
                    flags = kw.get("creationflags", 0)
                    self.assertTrue(flags & CREATE_NO_WINDOW)
                    self.assertTrue(flags & CREATE_NEW_PROCESS_GROUP)
                    self.assertEqual(flags & DETACHED_PROCESS, 0)
                else:
                    self.assertTrue(kw.get("start_new_session"))
            finally:
                sys.path[:] = sys_path_orig

    def test_no_window_wrappers_strip_detached_and_new_console_bits(self):
        for rel in ("mature/listing/scripts/win_no_window.py", "mature/refresh/scripts/no_window.py"):
            with self.subTest(rel=rel):
                mod = _load_module("mod_" + Path(rel).stem + "_0530", ROOT / rel)
                if sys.platform == "win32":
                    out = mod._hidden_kwargs({"creationflags": DETACHED_PROCESS | CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP})
                    flags = out["creationflags"]
                    self.assertEqual(flags & DETACHED_PROCESS, 0)
                    self.assertEqual(flags & CREATE_NEW_CONSOLE, 0)
                    self.assertTrue(flags & CREATE_NO_WINDOW)
                    self.assertTrue(flags & CREATE_NEW_PROCESS_GROUP)
                    self.assertEqual(out["startupinfo"].wShowWindow, subprocess.SW_HIDE)

    def test_repo_wide_no_production_detached_process_launch(self):
        # Verify no production code launches background processes with DETACHED_PROCESS
        allow_strip_files = {
            "heideng_merchant/safety.py",
            "mature/listing/scripts/win_no_window.py",
            "mature/refresh/scripts/no_window.py",
            "heideng_merchant/win_key_dialog.py",  # Win32 dialog WS_TABSTOP style, not process creationflags
        }
        pat = re.compile(r"DETACHED_PROCESS|creationflags[^\n]*0x0*8\b|flags[^\n]*0x0*8\b")
        offenders = []
        for root_dir in ("heideng_merchant", "scripts", "mature", "workbuddy-jd-connector"):
            base = ROOT / root_dir
            if not base.exists():
                continue
            for p in sorted(base.rglob("*.py")):
                rel = p.relative_to(ROOT).as_posix()
                if rel in allow_strip_files:
                    continue
                for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if line.lstrip().startswith("#"):
                        continue
                    if pat.search(line):
                        offenders.append(f"{rel}:{lineno}: {line.strip()}")
        self.assertEqual(offenders, [], f"Found DETACHED_PROCESS usage in production code: {offenders}")

    @unittest.skipUnless(os.name == "nt", "Windows 11 real silent worker launch check")
    def test_live_windows_background_worker_spawns_without_terminal_or_errors(self):
        # Spawn a burst of real short-lived background workers via safety.background_python + background_subprocess_kwargs
        def _wt_pids() -> set[str]:
            proc = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq WindowsTerminal.exe", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            pids = set()
            for row in proc.stdout.splitlines():
                parts = [c.strip('"') for c in row.split(",")]
                if len(parts) >= 2 and parts[0].lower() == "windowsterminal.exe":
                    pids.add(parts[1])
            return pids

        before_wt = _wt_pids()
        with tempfile.TemporaryDirectory() as td:
            markers = []
            procs = []
            py = safety.background_python(sys.executable)
            kw = safety.background_subprocess_kwargs()
            for i in range(5):
                marker = Path(td) / f"done-{i}.txt"
                markers.append(marker)
                code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ok-{i}', encoding='utf-8')"
                p = subprocess.Popen(
                    [py, "-I", "-B", "-c", code],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    **kw,
                )
                procs.append(p)
            for p in procs:
                self.assertEqual(p.wait(timeout=15), 0)
            for i, m in enumerate(markers):
                self.assertEqual(m.read_text(encoding="utf-8"), f"ok-{i}")
        time.sleep(0.3)
        after_wt = _wt_pids()
        self.assertEqual(after_wt - before_wt, set(), f"Unexpected WindowsTerminal.exe spawned: {after_wt - before_wt}")


if __name__ == "__main__":
    unittest.main()

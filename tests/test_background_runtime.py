"""Synthetic startup in a disposable process. Never use a live merchant profile."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from heideng_merchant import runtime_dependencies as runtime
from heideng_merchant.safety import SafetyError

ROOT = Path(__file__).resolve().parents[1]
# Only the test child has an invalid standard handle. The runner stays untouched.
PROBE = """
import ctypes,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from heideng_merchant import runtime_dependencies as runtime
from heideng_merchant.mature_runtime import preflight
from heideng_merchant.safety import SafetyError
k=ctypes.WinDLL('kernel32',use_last_error=True)
k.SetStdHandle.argtypes=(ctypes.c_uint32,ctypes.c_void_p)
assert k.SetStdHandle(0xfffffff6,0x3fffffc)
state=Path(sys.argv[2])
with patch.object(runtime,'prepare_runtime',side_effect=AssertionError('unnecessary installer')):
    assert not runtime.ensure_core(state,Path(sys.argv[1]))['prepared']
    try:
        preflight('materials',['auto-maintain','--profile','sample','--expected-shop-name','sample',
            '--output-dir',str(state/'example'),'--confirm','AUTO_MAINTAIN'],state=state)
    except SafetyError as error:
        assert 'plan-auto-maintain' in str(error),str(error)
    else:raise AssertionError('no plan must fail')
print('checked')
"""


class BackgroundRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform=='win32','Win32 standard handles')
    def test_real_isolated_background_and_foreground(self):
        for flags in (0,subprocess.CREATE_NO_WINDOW):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as tmp:
                proc=subprocess.run([sys.executable,'-I','-B','-X','utf8','-c',PROBE,str(ROOT),tmp],
                    stdin=subprocess.DEVNULL,capture_output=True,encoding='utf8',errors='replace',
                    creationflags=flags,timeout=50,env=runtime.clean_environment(Path(tmp)/'user'))
                self.assertEqual(proc.returncode,0,proc.stderr)
                self.assertIn('checked',proc.stdout)
                self.assertFalse((Path(tmp)/'secrets').exists())

    def test_probe_failure_cannot_trigger_pip(self):
        for failure,reason in ((OSError('sensitive diagnostic'),'probe-start'),
                               (subprocess.TimeoutExpired(['private'],30),'probe-timeout'),
                               (SimpleNamespace(returncode=1,stderr=b'private'),'probe-failed')):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp, \
                 patch.object(runtime.subprocess,'run',side_effect=[failure]), \
                 patch.object(runtime,'prepare_runtime') as install:
                with self.assertRaisesRegex(SafetyError,reason) as caught:
                    runtime.ensure_core(Path(tmp),ROOT)
                self.assertNotIn('private',str(caught.exception))
                install.assert_not_called()

    def test_missing_dependency_gets_one_repair_and_recheck(self):
        for second in (0,42):
            with self.subTest(second=second),tempfile.TemporaryDirectory() as tmp, \
                 patch.object(runtime.subprocess,'run',side_effect=[
                    SimpleNamespace(returncode=42),SimpleNamespace(returncode=second)]) as run, \
                 patch.object(runtime,'prepare_runtime') as install:
                if second:
                    with self.assertRaisesRegex(SafetyError,'dependencies-unavailable'):
                        runtime.ensure_core(Path(tmp),ROOT)
                else:
                    self.assertTrue(runtime.ensure_core(Path(tmp),ROOT)['prepared'])
                install.assert_called_once()
                self.assertEqual(run.call_count,2)
                for event in run.call_args_list:
                    self.assertEqual(event.kwargs['stdin'],subprocess.DEVNULL)
                    self.assertNotIn('HEIDENG_MERCHANT_LTS4AI_API_KEY',event.kwargs['env'])

    def test_key_setup_is_local_and_idempotent(self):
        from heideng_merchant import cli, merchant_key_ui as ui
        from io import StringIO
        import contextlib
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(ui,'read_key',side_effect=[None,'fixture','fixture','fixture']), \
             patch.object(ui,'prompt_key',return_value='fixture') as ask, \
             patch.object(cli,'run',side_effect=AssertionError('task')), \
             patch('webbrowser.open',side_effect=AssertionError('browser')), \
             patch('socket.socket.connect',side_effect=AssertionError('network')), \
             patch('socket.socket.bind',side_effect=AssertionError('server')), \
             contextlib.redirect_stdout(StringIO()) as buf:
            for action in ('setup','setup','status'):
                self.assertEqual(cli.main(['--state',tmp,'key',action]),0)
            ask.assert_called_once()
            self.assertNotIn('fixture',buf.getvalue())
            for line in buf.getvalue().splitlines():
                data=json.loads(line)
                self.assertTrue(data['configured'])
                self.assertFalse(data['businessExecuted'])

    def test_prepare_core_command_has_no_business_or_key_step(self):
        from heideng_merchant import cli, merchant_key_ui
        from io import StringIO
        import contextlib
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli,'run') as business, \
                patch.object(merchant_key_ui,'read_key') as key, \
                patch.object(runtime,'ensure_core',return_value=dict(status='ready',prepared=False,businessExecuted=False)) as core, \
                contextlib.redirect_stdout(StringIO()) as buf:
            self.assertEqual(cli.main(['--state',tmp,'prepare-core']),0)
            self.assertFalse(json.loads(buf.getvalue())['paidCalls'])
            self.assertEqual(core.call_args.args[0],Path(tmp))
            business.assert_not_called()
            key.assert_not_called()

    def test_non_interactive_pip_and_import_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            (state/'runtime-venv').mkdir()
            for codes,reason in (([42,0,0,0],None),([42,1],'pip-bootstrap-failed'),
                                 ([0,1],'dependency-install-failed'),([0,0,1],'dependency-import-failed')):
                with self.subTest(reason=reason),patch.object(runtime,'runtime_python',return_value=Path(sys.executable)), \
                        patch.object(runtime,'requirements_for_sources',return_value=['Pillow']), \
                        patch.object(runtime.subprocess,'run',side_effect=[SimpleNamespace(returncode=i) for i in codes]) as sub:
                    if reason:
                        with self.assertRaisesRegex(SafetyError,reason):
                            runtime.prepare_runtime(state,ROOT)
                    else:
                        self.assertEqual(runtime.prepare_runtime(state,ROOT)['status'],'prepared')
                        self.assertIn('ensurepip',sub.call_args_list[1].args[0])
                        self.assertIn('--no-input',sub.call_args_list[2].args[0])
                    self.assertEqual(len(codes),sub.call_count)
                    for event in sub.call_args_list:
                        self.assertEqual(event.kwargs['stdin'],subprocess.DEVNULL)
                        self.assertNotIn('HEIDENG_MERCHANT_LTS4AI_API_KEY',event.kwargs['env'])

    def test_cancel_or_unsaved_does_not_report_success(self):
        from heideng_merchant import cli, merchant_key_ui as ui
        from io import StringIO
        import contextlib
        for value in (None,'fixture'):
            with self.subTest(cancel=value is None),tempfile.TemporaryDirectory() as tmp, \
                 patch.object(ui,'read_key',return_value=None),patch.object(ui,'prompt_key',return_value=value), \
                 contextlib.redirect_stdout(StringIO()) as buf:
                self.assertEqual(cli.main(['--state',tmp,'key','setup']),2)
                self.assertFalse(json.loads(buf.getvalue().splitlines()[-1])['configured'])
                self.assertNotIn('fixture',buf.getvalue())

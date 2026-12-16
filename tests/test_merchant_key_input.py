import os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from heideng_merchant.safety import SafetyError

class MerchantKeyTests(unittest.TestCase):
    def test_ui_unavailable_never_opens_browser_or_runs_business(self):
        from heideng_merchant import merchant_key_ui as ui
        for exc in (ImportError('no tk'), OSError('no display'), RuntimeError('synthetic-secret')):
            with self.subTest(error=type(exc).__name__), tempfile.TemporaryDirectory() as temp, \
                    patch.dict(os.environ, {}, clear=True), patch.object(ui, 'read_key', return_value=None), \
                    patch.object(ui, '_prompt_native_window', side_effect=exc), \
                    patch('heideng_merchant.win_key_dialog.prompt_windows', side_effect=exc), \
                    patch('webbrowser.open') as web, patch('socket.socket.bind') as bind, \
                    patch.object(ui, 'store_key') as store:
                action = Mock()
                with self.assertRaises(SafetyError) as caught:
                    ui.with_key(action, state=Path(temp))
                self.assertNotIn('synthetic-secret', str(caught.exception))
                action.assert_not_called()
                store.assert_not_called()
                web.assert_not_called()
                bind.assert_not_called()

    def test_native_submission_and_cancel_do_not_echo_credentials(self):
        import io
        from contextlib import redirect_stdout
        from heideng_merchant import merchant_key_ui as ui
        root = Path('fixture-state')
        for value in ('native-fixture', None):
            def prompt(*, on_visible):
                on_visible()
                return value, bool(value)
            out = io.StringIO()
            with self.subTest(cancel=value is None), redirect_stdout(out), \
                    patch.object(ui, '_prompt_native_window', side_effect=prompt) as tk, \
                    patch('heideng_merchant.win_key_dialog.prompt_windows', side_effect=prompt) as win, \
                    patch('webbrowser.open') as page, patch.object(ui, 'store_key') as store:
                self.assertEqual(ui.prompt_key(root), value)
            self.assertEqual((win.call_count, tk.call_count), (1, 0) if os.name == 'nt' else (0, 1))
            page.assert_not_called()
            self.assertIn('native-window', out.getvalue())
            self.assertNotIn('native-fixture', out.getvalue())
            if value:
                store.assert_called_once_with(root, value)
            else:
                store.assert_not_called()

    def test_native_password_template_has_a_masked_field_and_cancel_default(self):
        from heideng_merchant.win_key_dialog import _template
        import struct
        data = _template()
        self.assertIn(struct.pack('<II', 0x500100a0, 0x200), data)
        self.assertNotIn(b'\\0', data)
        self.assertIn(('Microsoft YaHei UI' + chr(0)).encode('utf-16-le'), data)
        self.assertIn('取消'.encode('utf-16-le'), data)
        self.assertNotIn(b'http:', data)

    def test_preflight_failure_never_opens_key_input_or_runs_business(self):
        from heideng_merchant import merchant_key_ui as ui
        action=Mock();preflight=Mock(side_effect=SafetyError('runtime-unavailable'))
        with patch.object(ui,'prompt_key') as prompt:
            with self.assertRaises(SafetyError):ui.with_key(action,preflight=preflight)
        prompt.assert_not_called();action.assert_not_called()

    def test_saved_merchant_key_skips_repeat_prompt_but_environment_is_restored(self):
        from heideng_merchant import merchant_key_ui as ui
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{},clear=True),patch.object(ui,'read_key',return_value='fixture-only'),patch.object(ui,'prompt_key') as prompt:
            value=ui.with_key(lambda: os.environ['HEIDENG_MERCHANT_LTS4AI_API_KEY'],state=Path(d))
            self.assertEqual(value,'fixture-only');prompt.assert_not_called();self.assertNotIn('HEIDENG_MERCHANT_LTS4AI_API_KEY',os.environ)

    def test_runtime_preflight_runs_no_business_entry_and_injects_no_key(self):
        from heideng_merchant.mature_runtime import preflight
        with tempfile.TemporaryDirectory() as d,patch('heideng_merchant.mature_runtime.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='{}',stderr='')) as run:
            preflight('materials',['auto-maintain','--profile','fixture'],state=Path(d))
        self.assertIn('runtime_preflight.py',' '.join(run.call_args.args[0]))
        self.assertNotIn('HEIDENG_MERCHANT_LTS4AI_API_KEY',run.call_args.kwargs['env'])

    def test_missing_core_is_transparently_prepared_before_task_without_key_or_login(self):
        from heideng_merchant.runtime_dependencies import ensure_core
        with tempfile.TemporaryDirectory() as d,patch('heideng_merchant.runtime_dependencies.subprocess.run',side_effect=[SimpleNamespace(returncode=42),SimpleNamespace(returncode=0)]) as probe,patch('heideng_merchant.runtime_dependencies.prepare_runtime',return_value={'status':'prepared'}) as prepare:
            result=ensure_core(Path(d),Path(__file__).resolve().parents[1])
        self.assertEqual(result['status'],'ready');prepare.assert_called_once()
        self.assertNotIn('HEIDENG_MERCHANT_LTS4AI_API_KEY',probe.call_args.kwargs['env'])

    @unittest.skipUnless(os.name=='nt','Windows DPAPI test only')
    def test_windows_storage_is_os_protected_and_never_plaintext(self):
        from heideng_merchant.merchant_key_store import read_key,store_key,forget_key
        with tempfile.TemporaryDirectory() as d:
            state=Path(d);store_key(state,'fixture-only-not-a-real-api-key')
            self.assertEqual(read_key(state),'fixture-only-not-a-real-api-key')
            for p in state.rglob('*'):
                if p.is_file():self.assertNotIn(b'fixture-only-not-a-real-api-key',p.read_bytes())
            forget_key(state);self.assertIsNone(read_key(state))

if __name__=='__main__':unittest.main()

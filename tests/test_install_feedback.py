"""Exercise the normal installer with a disposable target and mocked network."""
import contextlib,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import install
from heideng_merchant import SKILL_NAME,feedback

class InstallFeedback(unittest.TestCase):
    def test_success_only_and_no_install_dialog(self):
        with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as ctx:
            target=Path(d)/'skills'/SKILL_NAME
            state=Path(d)/'state'
            ctx.enter_context(patch.object(install,'target_directory',return_value=target))
            ctx.enter_context(patch('heideng_merchant.runtime_dependencies.prepare_runtime',return_value={'status':'prepared'}))
            ctx.enter_context(patch('heideng_merchant.runtime_dependencies.prepare_cutout_weights',return_value={'status':'prepared'}))
            ctx.enter_context(patch('heideng_merchant.image_presets.sync',return_value={'skill_version':'fixture'}))
            spawn=ctx.enter_context(patch.object(feedback,'launch'))
            count=ctx.enter_context(patch.object(feedback,'report_install',return_value='counted'))
            def run(*extra):
                buf=io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc=install.main(['--host','codex','--state',str(state),'--summary',*extra])
                self.assertEqual(rc,0)
                return json.loads(buf.getvalue())
            first=run()
            self.assertEqual((first['status'],first['installCount'],first['feedbackConsent']),('installed','counted','enabled'))
            self.assertEqual(run()['installCount'],'off')
            for args in (['--no-install-count'],['--offline'],[]):
                receipt={'status':'installed','version':first['version']}
                if not args:receipt['previousVersion']='0.5.0'
                with patch.object(install,'install_source',return_value=receipt):
                    self.assertEqual(run(*args)['installCount'],'off')
            count.assert_called_once()
            spawn.assert_not_called()
            self.assertEqual(feedback._read(state)['choice'],'anonymous')
            self.assertFalse(feedback.pending(state))
            self.assertEqual(run('--no-feedback')['feedbackConsent'],'off')
            self.assertEqual(run()['feedbackConsent'],'off')

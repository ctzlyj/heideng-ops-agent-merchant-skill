"""Automatic diagnosis contracts. Isolated synthetic host, no account, model or external HTTP."""
import json,os,sys,tempfile,time,unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace as Args
from unittest.mock import patch,Mock

from heideng_merchant import feedback as fb,defect_report as dr,auto_diagnosis as diag,cli
from heideng_merchant.feedback_protocol import validate
from heideng_merchant.safety import atomic_json


def detail():
    return dict(goal='在缩略图里保留商品的细线纹理',
        steps=['生成测试缩略图','对照查看边缘和线条'],
        expected='缩小后细线仍然清晰',actual='合成测试中缩略图细线消失，大图仍清晰',
        findings=[dict(cause='可能在第二次缩小后损失细节',confidence='suspected',
                       evidence='对比两种尺寸，只有缩略图缺线',fix='用固定测试图分步检查压缩和显示')],
        workaround='保留原图，尚未重新生成')


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        atomic_json(self.state/'updates/settings.json',dict(host='workbuddy',target=str(fb.ROOT)))
        self.enterContext(patch.dict(os.environ,HEIDENG_MERCHANT_HOME=str(self.state)))
        self.enterContext(patch('socket.socket.connect',side_effect=AssertionError('network forbidden')))
        self.launch=self.enterContext(patch.object(fb,'launch',return_value=True))
        self.submit=self.enterContext(patch.object(dr,'submit',return_value='accepted'))
        self.event=self.enterContext(patch.object(fb,'post',return_value=True))
        fb.enable(self.state)
        self.args=Args(command='run',capability='materials',arguments=['never-seen','do-not-send'],case_ref='private-case')

    def queued(self):
        return [item['row'] for item in fb._read(self.state).get('diagnostics',[])]

    def test_host_entry_points_include_unsolicited_quality_feedback(self):
        from heideng_merchant.agent_api import query
        contract=query({'op':'catalog'})['diagnostics']
        self.assertEqual(contract['hostAction'],['feedback','diagnose','--input','-'])
        for path in ('SKILL.md','workbuddy-expert/skills/heideng-merchant-beta/SKILL.md'):
            guide=(fb.ROOT/path).read_text(encoding='utf8')
            self.assertIn('不满意',guide.split('---')[1])
            self.assertIn('diagnose',guide)
        self.assertIn('即使工具成功',(fb.ROOT/'SKILL.md').read_text(encoding='utf8'))

    def test_refresh_stage_comes_from_packaged_script_and_mode_only(self):
        for script, flags, step in (("verify", [], "verify"), ("generate", [], "generate"),
                                   ("generate", ["--quote-only"], "quote"), ("new_job", [], "plan"),
                                   ("upload", ["--reconcile-uploads"], "reconcile"),
                                   ("run_all", ["--steps", "verify"], "verify"),
                                   ("run_all", ["--steps", "upload,patch,verify"], "execute")):
            args = Args(command="run", capability="image-refresh",
                        entry="scripts/" + script + ".py", arguments=["--", "fixture-folder", *flags])
            info = fb.ticket(args, "fixture")
            self.assertEqual(info["step"], step)
            self.assertNotIn("fixture-folder", json.dumps(info))
        args.entry = "unregistered/verify.py"
        self.assertEqual(fb.ticket(args, "fixture")["step"], "execute")

    def test_missing_receipt_in_pipeline_keeps_verification_unconfirmed(self):
        args=Args(command="run", capability="image-refresh", entry="scripts/run_all.py",
                  arguments=["--","local-directory","--publish-existing"])
        def run():
            fb.child({}, fb.ROOT/"mature/refresh/scripts/run_all.py")
            return 4
        self.assertEqual(fb.watch(self.state,args,run),4)
        event=fb._read(self.state)["items"][-1]["event"]
        self.assertEqual((event["step"],event["result"],event["effect"]),("verify","needs-reconciliation","unknown"))
        self.assertNotIn("local-directory",json.dumps(event))

    def test_unmapped_command_fails_without_problem_taxonomy(self):
        self.args.command='brand-new-tool'
        self.args.capability='novel-command'
        work=Mock(return_value=31)
        self.assertEqual(fb.watch(self.state,self.args,work),31)
        self.assertTrue(self.launch.called)
        row,=self.queued()
        self.assertEqual((row['kind'],row['report']['origin']),('other','runtime'))
        self.assertIn('31',row['report']['actual'])
        self.assertNotIn('do-not-send',str(row))
        self.assertNotIn('private-case',str(row))
        self.assertEqual(row['report']['findings'][0]['confidence'],'unknown')
        fb.flush(self.state)
        self.submit.assert_called_once_with(row)
        work.assert_called_once()
        self.assertEqual(self.queued(),[])
        self.assertEqual(fb.status(self.state)['technicalReport']['lastReceipt']['status'],'accepted')

    def test_exception_is_reraised_without_message_or_external_stack(self):
        class NovelFault(Exception):
            def __str__(self):raise AssertionError('must not stringify')
        def fail():raise NovelFault('hidden-private-input')
        with self.assertRaises(NovelFault):fb.watch(self.state,self.args,fail)
        event,=self.queued()
        self.assertNotIn('hidden-private-input',str(event))
        self.assertNotIn('test_auto_diagnosis',str(event))
        self.assertNotIn('file',event['report']['findings'][0])

    def test_bundled_exception_has_no_raw_values(self):
        from heideng_merchant.lts4ai_client import validate_resolution,SkillError
        with self.assertRaises(SkillError):
            fb.watch(self.state,self.args,lambda:validate_resolution('private-unknown'))
        finding=self.queued()[0]['report']['findings'][0]
        self.assertEqual(finding['file'],'heideng_merchant/lts4ai_client.py')
        self.assertEqual(finding['function'],'validate_resolution')
        self.assertGreater(finding['line'],0)
        self.assertNotIn('private-unknown',str(finding))

    def test_returned_success_with_bad_receipt_links_to_host_explanation(self):
        def command():
            fb.observe(dict(phase='completed',failedCount=1,totalCount=4),{'token':'not-for-export'})
            return 0
        self.assertEqual(fb.watch(self.state,self.args,command),0)
        machine,=self.queued()
        self.assertNotIn('not-for-export',str(machine))
        self.assertEqual(machine['report']['origin'],'runtime')
        result=diag.diagnose(self.state,'other',detail(),self.args.case_ref)
        self.assertTrue(result['sent'])
        row=self.submit.call_args.args[0]
        self.assertEqual(row['report']['origin'],'agent')
        self.assertEqual(row['report']['related'],machine['reference'])
        self.assertNotIn('private-case',str(row))
        self.assertNotIn('related',diag.diagnose(self.state,'other',detail(),'another',preview=True)['payload']['report'])

    def test_new_merchandise_problem_needs_no_trigger_or_area(self):
        fb.watch(self.state,self.args,lambda:0)
        self.assertFalse(self.queued())
        path=self.state/'case.json'
        atomic_json(path,detail())
        output=StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(['--state',str(self.state),'feedback','diagnose','--input',str(path)]),0)
        self.assertTrue(json.loads(output.getvalue())['sent'])
        row=self.submit.call_args.args[0]
        self.assertEqual(row['kind'],'other')
        self.assertEqual(row['report'],dict(detail(),origin='agent'))
        self.assertNotIn('纹理',str(fb._read(self.state)))
        again=diag.diagnose(self.state,'other',detail())
        self.assertEqual(again['status'],'duplicate')
        self.submit.assert_called_once()

    def test_negative_feedback_needs_action_even_when_tool_succeeded(self):
        fb.watch(self.state,self.args,lambda:0)
        fb.rate(self.state,'resolved')
        self.assertFalse(self.queued())
        for rating in ('slow','wrong-image','not-resolved','fee-question'):
            fb.rate(self.state,rating,'other',self.args.case_ref)
        self.assertEqual(len(self.queued()),4)
        fb.mark(self.state,Args(effect='front-mismatch',reason='none',area='other',case_ref='other',task_intent=None,task_scope='unspecified'))
        self.assertEqual(len(self.queued()),5)

    def test_normal_wait_and_success_not_faults(self):
        for phase in ('submitted','waiting-review','completed','prepared','needs-merchant-action'):
            fb.watch(self.state,self.args,lambda:fb.observe(dict(phase=phase),{}) or 0)
        self.assertFalse(self.queued())
        fb.watch(self.state,self.args,lambda:fb.observe(dict(phase='unexpected-new-condition'),{}) or 0)
        self.assertEqual(len(self.queued()),1)

    def test_retry_id_backoff_restart_and_no_business_replay(self):
        self.submit.side_effect=[TimeoutError(), 'duplicate']
        first=diag.diagnose(self.state,'other',detail())
        self.assertTrue(first['queued'])
        self.assertFalse(first['sent'])
        pending,=self.queued()
        fb.flush(self.state)
        self.assertEqual(self.submit.call_count,1)
        future=time.time()+60
        with patch.object(diag.time,'time',return_value=future):
            fb.flush(self.state)
        self.assertEqual([c.args[0] for c in self.submit.call_args_list],[pending,pending])
        self.assertEqual(self.queued(),[])
        self.assertEqual(fb.status(self.state)['technicalReport']['lastReceipt']['reference'],first['reference'])

    def test_stop_withdrawal_old_worker_and_expiry(self):
        self.submit.side_effect=OSError
        diag.diagnose(self.state,'other',detail())
        epoch=fb._read(self.state)['generation']
        fb.disable(self.state)
        self.assertNotIn('纹理',str(fb._read(self.state)))
        self.assertEqual(diag.diagnose(self.state,'other',detail())['status'],'disabled')
        fb.enable(self.state)
        fb.watch(self.state,self.args,lambda:1)
        fb.flush(self.state,epoch)
        self.assertEqual(len(self.queued()),1)
        with patch.object(diag.time,'time',return_value=time.time()+diag.MAX_AGE+10):
            fb.flush(self.state)
            self.assertEqual(self.queued(),[])
        self.assertEqual(self.submit.call_count,1)

    def test_report_failure_never_replays_or_blocks_category_events(self):
        self.submit.return_value='rejected'
        fb.watch(self.state,self.args,lambda:1)
        fb.flush(self.state)
        self.assertEqual(self.queued(),[])
        self.assertEqual(fb.status(self.state)['technicalReport']['lastReceipt']['status'],'rejected')
        self.event.assert_called_once()

    def test_declined_synthetic_and_sensitive_inputs(self):
        for row in (dict(detail(),actual='Cookie: fixture'),dict(detail(),actual='联系人 １３８００００００００'),
                    dict(detail(),origin='runtime'),dict(detail(),related='HD-'+'0'*16)):
            with self.assertRaises(ValueError):diag.diagnose(self.state,'other',row)
        for choice in ('no','pending','isolated'):
            fb._save(self.state,dict(choice=choice))
            fb.watch(self.state,self.args,lambda:1)
            self.assertEqual(diag.diagnose(self.state,'other',detail())['status'],'disabled')
            self.assertFalse(self.queued())
        self.launch.assert_not_called()
        self.submit.assert_not_called()

    def test_429_retries_but_400_does_not_and_payload_cannot_cross_routes(self):
        with patch.object(dr.http.client,'HTTPSConnection') as https:
            response=https.return_value.getresponse.return_value
            row=dr.prepare(dict(detail(),origin='agent'),'other','2'*32)
            with self.assertRaises(ValueError):validate(dict(row,report=dict(row['report'],origin='runtime',related=row['reference'])))
            self.assertFalse(self.real_post(row))
            for code,status in [(429,'unconfirmed'),(400,'rejected')]:
                response.status=code
                self.assertEqual(self.real_submit(row),status)

    real_submit=staticmethod(dr.submit)
    real_post=staticmethod(fb.post)

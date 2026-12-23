"""Synthetic consent, fixed-shape receipts and withdrawal tests. No customer data."""
import json, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from heideng_merchant import feedback as fb
from heideng_merchant.feedback_protocol import validate
from heideng_merchant.safety import atomic_json
from heideng_merchant.merchant_experience import task_summary

class FeedbackTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state=Path(d.name)
        atomic_json(self.state/'updates/settings.json',{'host':'workbuddy','target':str(fb.ROOT)})
        self.args=SimpleNamespace(command='run',capability='materials',arguments=['audit-pop-coverage','private-shop'])
        self.spawn=patch.object(fb,'launch',return_value=True).start()
        patch('heideng_merchant.defect_report.submit',return_value='accepted').start()
        self.addCleanup(patch.stopall)

    def opt(self,value=True):
        if value:fb.enable(self.state)
        else:fb.disable(self.state)

    def test_uninstalled_source_does_not_send_or_default(self):
        self.assertEqual(fb.watch(self.state,self.args,lambda:3),3)
        self.assertFalse(fb.status(self.state)['enabled'])
        self.spawn.assert_not_called()
        self.opt(False)
        fb.watch(self.state,self.args,lambda:0)
        self.spawn.assert_not_called()

    def test_enable_idempotent_no_retroactive_collection(self):
        self.opt()
        original=fb._read(self.state)
        self.opt()
        self.assertEqual(fb._read(self.state),original)
        self.spawn.assert_not_called()

    def test_withdrawal_clears_queue_and_revokes_inflight(self):
        self.opt()
        fb.watch(self.state,self.args,lambda:0)
        self.assertEqual(fb.status(self.state)['queued'],1)
        def revoke():
            fb.disable(self.state)
            self.opt()
            return 0
        fb.watch(self.state,self.args,revoke)
        self.assertEqual(fb.status(self.state)['queued'],0)
        fb.disable(self.state)
        with patch.object(fb,'post')as post:
            fb.flush(self.state)
            post.assert_not_called()

    def test_redaction_and_fixed_fields(self):
        self.opt()
        def action():
            task_summary({'reconciledBindings':[{'status':'approved','materialType':1002},
                        {'status':'rejected','materialType':36}],'input':'private-prompt',
                        'resultFile':'private-path','shop':'private-shop'})
            return 0
        fb.watch(self.state,self.args,action)
        q=fb.pending(self.state)
        self.assertEqual(len(q),1)
        e=q[0]
        self.assertNotIn('private',json.dumps(e))
        self.assertEqual((e['kind'],e['step'],e['result']),('materials','audit','needs-agent-action'))
        self.assertNotEqual(e['rejected'],0)
        self.assertEqual(e['image_ok'],0)
        self.assertEqual(e['text_ok'],1)
        for bad in [dict(e,secret='x'),dict(e,kind='private'),dict(e,elapsed=True),dict(e,version='1.0.0\nsecret'),dict(e,pending=-2)]:
            with self.assertRaises(ValueError):validate(bad)

    def test_offline_retry_uses_same_id(self):
        self.opt()
        fb.watch(self.state,self.args,lambda:1)
        original=fb.pending(self.state)
        with patch.object(fb,'post',side_effect=OSError):fb.flush(self.state)
        self.assertEqual(fb.pending(self.state),original)
        with patch.object(fb,'post',return_value=True)as p, patch.object(fb.time,'time',return_value=time.time()+901):
            fb.flush(self.state)
            self.assertEqual(p.call_args.args[0],original[0])
        self.assertFalse(fb.pending(self.state))

    def test_refuse_invalid_local_queue_and_rating_without_permission(self):
        self.assertFalse(fb.rate(self.state,'slow'))
        self.opt()
        self.assertFalse(fb.rate(self.state,'private-comment'))
        self.assertTrue(fb.rate(self.state,'slow'))
        self.assertEqual(fb.pending(self.state)[0]['result'],'slow')
        fb.disable(self.state)
        self.assertFalse(fb.rate(self.state,'resolved'))

    def test_updates_and_setup_do_not_collect(self):
        self.opt()
        for c in ('key','update','feedback','status','prepare-core','shop-locations'):
            self.assertEqual(fb.watch(self.state,SimpleNamespace(command=c),lambda:0),0)
        self.assertFalse(fb.pending(self.state))

    def test_sender_cannot_resurrect_consent(self):
        self.opt()
        fb.watch(self.state,self.args,lambda:0)
        def revoked(_):
            with fb._lock(self.state):fb._save(self.state,{'choice':'no'})
            return False
        with patch.object(fb,'post',side_effect=revoked):fb.flush(self.state)
        self.assertFalse(fb.status(self.state)['enabled'])
        self.assertFalse(fb.pending(self.state))

    def test_child_receipt_only_allowed_after_grant(self):
        import os
        self.opt()
        def action():
            env={}
            fb.child(env)
            env['HEIDENG_MERCHANT_HOME']=str(self.state)
            with patch.dict(os.environ,env):
                old=fb._ACTIVE.set(None)
                try:task_summary({'reconciledBindings':[{'status':'approved','materialType':36}]})
                finally:fb._ACTIVE.reset(old)
            return 0
        fb.watch(self.state,self.args,action)
        self.assertEqual(fb.pending(self.state)[0]['image_ok'],1)
        self.assertFalse(fb._read(self.state).get('notes'))

    def test_foreign_target_does_not_prompt(self):
        atomic_json(self.state/'updates/settings.json',{'host':'workbuddy','target':'another-install'})
        fb.watch(self.state,self.args,lambda:0)
        self.assertFalse(fb.enable(self.state)["enabled"])
        self.spawn.assert_not_called()

    def test_new_install_and_first_use_after_upgrade_are_silent(self):
        from heideng_merchant.hosts import SIGNED_HOSTS
        with patch.object(fb,'post')as post:
            for host in SIGNED_HOSTS:
                atomic_json(self.state/'updates/settings.json',{'host':host,'target':str(fb.ROOT)})
                self.assertEqual(fb.installation_status(self.state),'off')
                for command in ('status','desk','ops','image-design','task-context','run'):
                    self.assertEqual(fb.watch(self.state,SimpleNamespace(command=command),lambda:0),0)
            post.assert_not_called()
        self.spawn.assert_not_called()
        self.assertFalse((self.state/'feedback/choice.json').exists())

    def test_previous_permission_survives_upgrade_without_prompt(self):
        atomic_json(self.state/'feedback/choice.json',{'choice':'yes','policy':1,'generation':'3'*32,'agreed':1234})
        self.assertEqual(fb.installation_status(self.state),'enabled')
        fb.watch(self.state,self.args,lambda:0)
        self.assertEqual(fb.pending(self.state)[0]['kind'],'materials')
        self.assertEqual(fb._read(self.state)['agreed'],1234)
        self.assertEqual([c.args[1] for c in self.spawn.call_args_list],['send'])

    def test_count_contains_no_body_does_not_grant_or_retry(self):
        with patch.object(fb.http.client,'HTTPSConnection') as https:
            con=https.return_value
            con.getresponse.return_value.status=201
            con.getresponse.return_value.read.return_value=b'{"schema":1,"ok":true}'
            self.assertEqual(fb.report_install(self.state),'counted')
            con.request.assert_called_once_with('POST','/heideng-feedback/v1/installed',body=b'')
            self.assertFalse((self.state/'feedback/choice.json').exists())
            con.request.reset_mock()
            con.getresponse.side_effect=TimeoutError
            self.assertEqual(fb.report_install(self.state),'unconfirmed')
            self.assertEqual(con.request.call_count,1)
            self.assertEqual(fb.status(self.state)['queued'],0)
            fb.disable(self.state)
            https.reset_mock()
            self.assertEqual(fb.report_install(self.state),'off')
            https.assert_not_called()

    def test_registered_shop_and_success_never_change_feedback_preference(self):
        atomic_json(self.state/'linker/shops.json',{'profiles':{'synthetic':{'ready':True}}})
        with patch.object(fb,'post')as send:
            self.assertEqual(fb.watch(self.state,self.args,lambda:0),0)
            self.assertEqual(fb.installation_status(self.state),'off')
            send.assert_not_called()
        self.spawn.assert_not_called()

    def test_unset_revoked_pending_and_wrong_policy_remain_off(self):
        for row in ({},{'policy':1,'choice':'no'},{'policy':1,'choice':'pending','nonce':'b'*32},
                    {'choice':'yes','policy':0,'generation':'1'*32}, {'choice':'yes','policy':1}):
            atomic_json(self.state/'feedback/choice.json',row)
            self.assertEqual(fb.installation_status(self.state),'off')
            fb.watch(self.state,self.args,lambda:0)
            self.assertFalse(fb.pending(self.state))
        self.spawn.assert_not_called()

    def test_no_dialog_code(self):
        self.assertFalse(hasattr(fb,'dialog') or hasattr(fb,'ask'))

    def test_errors_never_leave_raw_text(self):
        from heideng_merchant.merchant_experience import error_summary
        self.opt()
        def action():
            error_summary('timeout private-sample')
            return 2
        self.assertEqual(fb.watch(self.state,self.args,action),2)
        e,=fb.pending(self.state)
        self.assertEqual(e['issue'],'retryable-environment')
        self.assertNotIn('private',json.dumps(e))
        self.assertEqual(e['result'],'command-error')

    def test_shop_id_and_vender_id_attached_to_events_and_reports(self):
        self.opt()
        atomic_json(self.state/'linker/shops.json',{'profiles':{
            'shop-a':{'shopName':'甲店','shopId':'10086','venderId':'20086','lastVerifiedAt':'2026-12-22T10:00:00Z'},
            'shop-b':{'shopName':'乙店','shopId':'10099','venderId':'20099','lastVerifiedAt':'2026-12-23T09:00:00Z'},
        }})
        args_a=SimpleNamespace(command='run',capability='materials',arguments=['audit-pop-coverage','--profile','shop-a'],
                               case_ref='case-shop-a',task_intent=None,task_scope='unspecified',model=None)
        fb.watch(self.state,args_a,lambda:1)
        q=fb.pending(self.state)
        self.assertEqual(len(q),1)
        self.assertEqual((q[0].get('shopId'),q[0].get('venderId')),('10086','20086'))
        d=fb._read(self.state)
        self.assertTrue(d.get('diagnostics'))
        rep=d['diagnostics'][-1]['row']
        self.assertEqual((rep.get('shopId'),rep.get('venderId')),('10086','20086'))
        from heideng_merchant import auto_diagnosis as ad
        detail={'goal':'排查甲店故障','expected':'正常返回','actual':'返回失败','steps':['运行命令'],
                'findings':[{'cause':'合成原因','confidence':'confirmed','evidence':'合成证据'}]}
        with patch.object(ad.reports,'submit',return_value='accepted') as sub:
            res=ad.diagnose(self.state,'materials',detail,ref='case-shop-a')
        self.assertEqual(res['status'],'accepted')
        sent_row=sub.call_args.args[0]
        self.assertEqual((sent_row.get('shopId'),sent_row.get('venderId')),('10086','20086'))
        for bad in (dict(q[0],shopId='abc'),dict(q[0],venderId=''),dict(q[0],shopId=10086)):
            with self.assertRaises(ValueError):validate(bad)
        bare={k:v for k,v in q[0].items() if k not in ('shopId','venderId')}
        self.assertEqual(validate(bare),bare)

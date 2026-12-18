"""Synthetic consent, fixed-shape receipts and withdrawal tests. No customer data."""
import json, tempfile, unittest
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
        patch.object(fb,'desktop_target',return_value=True).start()
        self.addCleanup(patch.stopall)

    def opt(self,value=True):
        fb.offer(self.state,manual=True)
        with patch.object(fb,'ask',return_value=value):
            fb.dialog(self.state, self.spawn.call_args.args[-1])

    def test_no_data_before_consent_decline_and_no_repeat(self):
        self.assertEqual(fb.watch(self.state,self.args,lambda:3),3)
        self.assertEqual(fb.status(self.state)['queued'],0)
        self.assertEqual(self.spawn.call_count,1)
        with patch.object(fb,'ask',return_value=False):
            fb.dialog(self.state,self.spawn.call_args.args[-1])
        fb.watch(self.state,self.args,lambda:0)
        self.assertEqual(self.spawn.call_count,1)
        self.assertFalse(fb.status(self.state)['enabled'])

    def test_opt_in_does_not_include_earlier_work_or_reopen(self):
        self.opt()
        self.assertEqual(fb.status(self.state)['queued'],0)
        fb.offer(self.state)
        self.assertEqual(self.spawn.call_count,1)
        self.assertTrue(fb.status(self.state)['enabled'])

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

    def test_stale_dialog_cannot_enable(self):
        fb.offer(self.state)
        nonce=self.spawn.call_args.args[-1]
        fb.disable(self.state)
        with patch.object(fb,'ask',return_value=True):fb.dialog(self.state,nonce)
        self.assertFalse(fb.status(self.state)['enabled'])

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
        with patch.object(fb,'post',return_value=True)as p:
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
        with patch.object(fb,'desktop_target',return_value=False):
            fb.watch(self.state,self.args,lambda:0)
        self.spawn.assert_not_called()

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

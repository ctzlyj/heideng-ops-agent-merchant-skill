"""Synthetic card and native dialog decisions through the WorkBuddy fee entry points."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import ctypes
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from heideng_merchant import fee_consent, fee_wait
from heideng_merchant.safety import atomic_json, read_json
from scripts.merchant import main

ROOT = Path(fee_consent.__file__).resolve().parents[1]


from tests.fee_consent import offline_prices as setUpModule

class FeeWaitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root/'state'
        self.quote = self.root/'quote.json'
        self.output = self.root/'one/approval.json'
        atomic_json(self.quote, {'scope':{'imageSize':'1K','task':'fixture local','shop':'A & B <shop>'},'units':['cover']})
        self.args = ['--state',str(self.state),'confirm-image-fee','--quote',str(self.quote),
                     '--output',str(self.output),'--max-requests','1']

    def cli(self, args):
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = main(args)
        return code, json.loads(stdout.getvalue())

    @contextmanager
    def chat(self, capabilities=None, version='2025-11-25', *, real_launcher=None):
        # Exercise the same stdio process, form messages, and ledger as a source-installed connector.
        if real_launcher:
            args = [str(real_launcher/'scripts/workbuddy_fee_mcp.py'),'--state',str(self.state)]
        else:
            # Inject the host transport at the OS boundary only. The shipped CLI has no override.
            fixture = self.root/'desktop-transport.py'
            fixture.write_text(
                f"import sys\nsys.path.insert(0,{str(ROOT)!r})\nfrom pathlib import Path\n"
                "from scripts.workbuddy_fee_mcp import serve\nfrom tests.fee_consent import synthetic_rates\nimport heideng_merchant.media_catalog as catalog\ncatalog.image_rates=synthetic_rates\n"
                "sys.stdin.reconfigure(encoding='utf-8')\nsys.stdout.reconfigure(encoding='utf-8')\n"
                f"serve(sys.stdin,sys.stdout,Path({str(self.state)!r}),verify_host=lambda:True)\n",encoding='utf8')
            args = [str(fixture)]
        proc = subprocess.Popen([sys.executable, '-I', '-B', *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                encoding='utf-8')
        received = Queue()
        def read_messages():
            for line in proc.stdout:
                received.put(json.loads(line))
        reader = threading.Thread(target=read_messages,daemon=True)
        reader.start()
        def send(**message):
            proc.stdin.write(json.dumps({'jsonrpc':'2.0',**message},ensure_ascii=False)+'\n')
            proc.stdin.flush()
        def receive():
            return received.get(timeout=10)
        def call(call_id, **overrides):
            arguments = {'quote':str(self.quote),'output':str(self.output),'max_requests':1,**overrides}
            send(id=call_id,method='tools/call',params={'name':'confirm_image_fee','arguments':arguments})
            return receive()
        try:
            send(id=1,method='initialize',params={'protocolVersion':version,
                'capabilities':{'elicitation':{'form':{}}} if capabilities is None else capabilities})
            self.assertEqual(receive()['result']['protocolVersion'],version)
            send(method='notifications/initialized')
            send(id=2,method='tools/list')
            self.assertEqual(receive()['result']['tools'][0]['name'],'confirm_image_fee')
            yield send, receive, call
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                reader.join(timeout=5)
                proc.stdout.close()
            self.assertEqual(proc.returncode,0)

    def test_chat_fee_uses_original_quote_and_only_in_band_merchant_response(self):
        atomic_json(self.quote, {'scope':{'task':'fixture','shop':'synthetic shop','model':'gpt-image-2.6','imageSize':'1K'},
                    'units':['cover'],'unitAmountsCny':{'cover':'0.06'}})
        with self.chat() as (send, receive, call):
            self.assertEqual(call(3,approved=True)['error']['code'],-32602)
            self.assertEqual(call(4,state=str(self.root/'elsewhere'))['error']['code'],-32602)
            form = call(5)
            self.assertEqual(form['method'],'elicitation/create')
            self.assertEqual(form['params']['mode'],'form')
            self.assertIn('¥0.06',form['params']['message'])
            self.assertIn('synthetic shop',form['params']['message'])
            self.assertIn('gpt-image-2.6',form['params']['message'])
            fields = form['params']['requestedSchema']['properties']
            self.assertEqual(set(fields), {'approve'})
            self.assertEqual(fields['approve']['type'], 'boolean')
            self.assertNotIn('default',fields['approve'])
            self.assertNotIn('url',form['params'])
            pending = json.loads(call(6)['result']['content'][0]['text'])
            self.assertEqual(pending['status'],'awaiting-merchant')
            self.assertIn(pending['requestId'],form['params']['message'])
            send(id='unrelated-response',result={'action':'accept','content':{'approve':True}})
            self.assertFalse(self.output.exists())
            send(id=form['id'],result={'action':'accept','content':{'approve':True}})
            response = receive()
            self.assertEqual(response['id'],5)
            grant = json.loads(response['result']['content'][0]['text'])
            self.assertEqual((grant['status'],grant['remainingAmountCny']),('approved','0.06'))
            self.assertEqual(read_json(self.output)['approvalRef'],grant['approvalRef'])
            code, status = self.cli(['--state',str(self.state),'image-fee-status','--request-id',pending['requestId']])
            self.assertEqual((code,status['approvalRef']),(0,grant['approvalRef']))
            self.assertEqual(json.loads(call(7)['result']['content'][0]['text'])['approvalRef'],grant['approvalRef'])
            self.assertEqual(read_json(fee_consent.verified_receipt(read_json(self.output),self.state))['attempts'],{})
        with self.chat({}) as (_, _, call):
            self.assertEqual(json.loads(call(8)['result']['content'][0]['text'])['approvalRef'],grant['approvalRef'])

    def test_chat_fee_decline_cancel_malformed_and_changed_quote_leave_no_approval(self):
        with self.chat({'elicitation':{}},'2025-06-18') as (send, receive, call):
            cases = [({'action':'decline'},'declined'),({'action':'cancel'},'cancelled'),
                     ({'action':'accept','content':{'approve':'yes'}},'response-unverified'),
                     ({'action':'accept','content':{'approve':False}},'declined')]
            for n,(answer,expected) in enumerate(cases,10):
                form = call(n,new_request=True)
                self.assertNotIn('mode',form['params'])
                send(id=form['id'],result=answer)
                self.assertEqual(json.loads(receive()['result']['content'][0]['text'])['status'],expected)
                self.assertFalse(self.output.exists())
            form = call(20,new_request=True)
            self.quote.write_text('{}',encoding='utf-8')
            send(id=form['id'],result={'action':'accept','content':{'approve':True}})
            self.assertEqual(json.loads(receive()['result']['content'][0]['text'])['status'],'quote-changed')
        self.assertFalse(self.output.exists())

    def test_chat_fee_preserves_unrelated_files_and_cancelled_parent_request(self):
        with self.chat() as (send, receive, call):
            unrelated = self.root/'operator-notes.json'
            unrelated.write_text('{"notes":"preserve me"}',encoding='utf8')
            self.assertTrue(call(3,output=str(unrelated))['result']['isError'])
            self.assertEqual(unrelated.read_text(encoding='utf8'),'{"notes":"preserve me"}')
            self.assertEqual(call(4,output=str(self.root.parent/'other-job.json'))['error']['code'],-32602)
            form = call(5)
            pending = json.loads(call(6)['result']['content'][0]['text'])
            send(method='notifications/cancelled',params={'requestId':5})
            send(id=form['id'],result={'action':'accept','content':{'approve':True}})
            send(id=7,method='ping')
            self.assertEqual(receive()['id'],7)
            self.assertEqual(fee_wait.status(self.state,pending['requestId'])['status'],'cancelled')
            self.assertFalse(self.output.exists())

    def test_chat_fee_unavailable_transport_and_disconnect_leave_no_approval(self):
        with self.chat(real_launcher=ROOT) as (_, _, call):
            result = json.loads(call(8)['result']['content'][0]['text'])
            self.assertEqual((result['status'],result['reason']),('chat-unavailable','registered-host-unverified'))
        for caps in ({}, {'elicitation':{'url':{}}}):
            with self.chat(caps) as (_, _, call):
                self.assertEqual(json.loads(call(8)['result']['content'][0]['text'])['status'],'chat-unavailable')
        self.assertFalse((self.state/'fee-waits').exists())
        with self.chat() as (_, _, call):
            self.assertEqual(call(9)['method'],'elicitation/create')
            pending = json.loads(call(10)['result']['content'][0]['text'])
        self.assertEqual(fee_wait.status(self.state,pending['requestId'])['status'],'interrupted')
        self.assertFalse(self.output.exists())

    def test_registered_stdio_connector_manually_launched_cannot_present_or_sign(self):
        installed = self.root/'.workbuddy/skills/heideng-ops-agent-merchant'
        shutil.copytree(ROOT/'heideng_merchant',installed/'heideng_merchant',ignore=shutil.ignore_patterns('__pycache__'))
        (installed/'scripts').mkdir()
        script = installed/'scripts/workbuddy_fee_mcp.py'
        shutil.copyfile(ROOT/'scripts/workbuddy_fee_mcp.py',script)
        atomic_json(installed/'.merchant-install.json',{'stateRoot':str(self.state)})
        atomic_json(self.root/'.workbuddy/mcp.json',{'mcpServers':{'heideng-fee':{
            'command':sys.executable,'args':['-I','-B',str(script),'--state',str(self.state)]}}})
        with self.chat(real_launcher=installed) as (_, _, call):
            result = json.loads(call(8)['result']['content'][0]['text'])
            self.assertEqual((result['status'],result['reason']),('chat-unavailable','registered-host-unverified'))
            self.assertFalse(self.output.exists())
            self.assertFalse((self.state/'fee-consents').exists())

    def test_list_and_handshake_never_wait_for_launcher_verification(self):
        from scripts.workbuddy_fee_mcp import FeeSession
        from unittest.mock import Mock
        verify = Mock(return_value=False)
        session = FeeSession(self.state,lambda _:None,verify)
        def send(**values):
            return session.handle({'jsonrpc':'2.0', **values})
        send(id=1, method='initialize',params={'protocolVersion':'2025-11-25','capabilities':{'elicitation':{}}})
        send(method='notifications/initialized')
        self.assertIn('tools',send(id=2,method='tools/list')['result'])
        verify.assert_not_called()
        args = {'quote':str(self.quote),'output':str(self.output),'max_requests':1}
        for n in (3,4):
            reply = send(id=n,method='tools/call',params={'name':'confirm_image_fee','arguments':args})
            self.assertEqual(json.loads(reply['result']['content'][0]['text'])['reason'],'registered-host-unverified')
        verify.assert_called_once_with()
        self.assertFalse(self.output.exists())

    def test_no_web_implementation_or_host_instructions(self):
        for name in ('heideng_merchant/fee_wait.py', 'heideng_merchant/fee_consent.py',
                     'heideng_merchant/merchant_key_ui.py', 'heideng_merchant/win_key_dialog.py',
                     'scripts/fee_wait_worker.py', 'scripts/workbuddy_fee_mcp.py'):
            text = (ROOT/name).read_text(encoding='utf8')
            self.assertNotRegex(text, r'webbrowser|http[.]server|HTTPServer|127[.]0[.]0[.]1|keyInputUrl|os[.]startfile')
        for name in ('SKILL.md', 'references/execution-policy.md', 'references/experience-images.md',
                     'references/experience-listing.md', 'references/experience-materials.md'):
            text = (ROOT/name).read_text(encoding='utf8')
            self.assertIn('confirm-image-fee --ui native', text)
            self.assertNotRegex(text, r'--ui page|打开确认页|本机安全输入页|本机页面核对')
        self.assertIn('生图费用和密钥一律不开网页', (ROOT/'SKILL.md').read_text(encoding='utf8'))

    def test_worker_launch_failure_stops_at_original_decision(self):
        with patch.object(fee_wait, '_start', side_effect=OSError('no desktop')) as start, \
                patch('webbrowser.open') as web:
            _, result = self.cli(self.args)
            self.assertEqual(result['status'], 'ui-unavailable')
            self.assertFalse(result['businessExecuted'])
            self.assertEqual(self.cli(self.args)[1]['requestId'], result['requestId'])
            start.assert_called_once()
            web.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_no_web_even_if_a_host_requests_the_old_ui(self):
        from heideng_merchant.cli import build_parser
        parser = build_parser()
        self.assertEqual(parser.parse_args(self.args).ui, 'native')
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            parser.parse_args([*self.args, '--ui', 'page'])
        with patch.object(fee_wait, '_start') as start, self.assertRaises(ValueError):
            fee_consent.confirm_fee(read_json(self.quote), self.state, self.output,
                                    max_requests=1, mode='page')
        start.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_default_goes_to_desktop_no_browser_no_http(self):
        proofs = {}
        def capture(state, rid, proof):
            proofs[rid] = proof

        with patch.object(fee_wait, '_start', side_effect=capture) as start, \
                patch('webbrowser.open', side_effect=AssertionError('browser opened')) as web, \
                patch('socket.socket.bind', side_effect=AssertionError('listener started')) as listen, \
                patch.object(fee_consent, '_ask_merchant', return_value=False) as ask:
            code, pending = self.cli(self.args)
            rid = pending['requestId']
            self.assertEqual((code, pending['status']), (0, 'awaiting-merchant'))
            self.assertEqual(pending['inputSurface'], 'native-window')
            self.assertNotIn('已打开', pending['nextAction'])
            self.assertNotIn(proofs[rid], json.dumps(pending))
            self.assertEqual(self.cli([*self.args, '--ui', 'native'])[1]['requestId'], rid)
            fee_wait.serve(self.state, rid, proofs[rid])
            self.assertEqual(self.cli(self.args)[1]['status'], 'declined')
            self.assertFalse(self.output.exists())
        ask.assert_called_once()
        start.assert_called_once()
        web.assert_not_called()
        listen.assert_not_called()

    def test_forged_proof_rejected_without_window(self):
        proofs = []
        def capture(state, rid, proof):
            proofs.append(proof)
            return None
        with patch.object(fee_wait, '_start', side_effect=capture), \
                patch.object(fee_consent, '_ask_merchant', return_value=True) as ask:
            code, out = self.cli(self.args)
            self.assertEqual((code, out['status']), (0, 'awaiting-merchant'))
            rid = out['requestId']
            with self.assertRaises(ValueError):
                fee_wait.serve(self.state, rid, proofs[-1] + 'forged')
        ask.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assertNotEqual(fee_wait.status(self.state, rid)['status'], 'approved')

    def test_ui_failure_and_unverified_response_not_reshown(self):
        cases = [({'side_effect': RuntimeError('no display')}, 'ui-unavailable'),
                 ({'return_value': 'True'}, 'response-unverified')]
        for i, (kw, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                proofs = []
                def capture(state, rid, proof):
                    proofs.append(proof)
                    return None
                args = list(self.args) + (['--new-request'] if i else [])
                with patch.object(fee_wait, '_start', side_effect=capture), \
                        patch.object(fee_consent, '_ask_merchant', **kw) as ask:
                    code, out = self.cli(args)
                    self.assertEqual((code, out['status']), (0, 'awaiting-merchant'))
                    rid = out['requestId']
                    fee_wait.serve(self.state, rid, proofs[-1])
                    self.assertEqual(fee_wait.status(self.state, rid)['status'], expected)
                    fee_wait.serve(self.state, rid, proofs[-1])
                self.assertEqual(ask.call_count, 1)
                self.assertEqual(fee_wait.status(self.state, rid)['status'], expected)
                self.assertFalse(self.output.exists())

    def test_desktop_polling_cannot_sign_and_same_quote_opens_once(self):
        proofs = {}
        def capture(state, rid, proof):
            proofs[rid] = proof
        with patch.object(fee_wait, '_start', side_effect=capture) as start:
            code, waiting = self.cli(self.args)
            rid = waiting['requestId']
            second = self.root/'two/approved.json'
            args = [str(second) if a == str(self.output) else a for a in self.args]
            self.assertEqual(self.cli(args)[1]['requestId'], rid)
            self.assertEqual((code, waiting['status']), (0, 'awaiting-merchant'))
            def answer(message, *, expires_at):
                self.assertIn('A & B <shop>', message)
                self.assertIn('最多发送 1 次', message)
                self.assertEqual(expires_at, waiting['expiresAt'])
                poll_args = ['--state', str(self.state), 'image-fee-status', '--request-id', rid]
                p = subprocess.run([sys.executable, '-B', str(ROOT/'scripts/merchant.py'), *poll_args],
                                   capture_output=True, text=True, encoding='utf-8', timeout=20, check=True)
                self.assertNotIn(proofs[rid], p.stdout)
                self.assertEqual(json.loads(p.stdout)['status'], 'awaiting-merchant')
                self.assertFalse(self.output.exists())
                with self.assertRaisesRegex(ValueError, '本次费用确认窗口'):
                    fee_wait.finish(self.state, rid, 'approved', rid)
                self.assertFalse((self.state/'fee-consents').exists())
                return True
            with patch.object(fee_consent, '_ask_merchant', side_effect=answer) as ask:
                fee_wait.serve(self.state, rid, proofs[rid])
                fee_wait.serve(self.state, rid, proofs[rid])
                ask.assert_called_once()
            found = fee_wait.status(self.state, rid)
            self.assertEqual(found['status'], 'approved')
            grant = read_json(self.output)
            self.assertEqual(found['approvalRef'], grant['approvalRef'])
            self.assertEqual(read_json(fee_consent.verified_receipt(grant, self.state))['attempts'], {})
            self.assertEqual(self.cli(args)[1]['status'], 'approved')
            self.assertEqual(read_json(second), grant)
            start.assert_called_once()

    def test_card_unavailable_then_desktop_only_once(self):
        with self.chat({'elicitation': {'url': {}}}) as (_, _, call):
            unavailable = json.loads(call(8)['result']['content'][0]['text'])
        self.assertEqual(unavailable['status'], 'chat-unavailable')
        self.assertIn('--ui native', unavailable['nextAction'])
        with patch.object(fee_wait, '_start', return_value=None) as start:
            pending = self.cli(self.args)[1]
            with self.chat() as (_, _, call):
                existing = json.loads(call(9)['result']['content'][0]['text'])
            self.assertEqual(existing['requestId'], pending['requestId'])
            self.assertEqual(existing['inputSurface'], 'native-window')
            start.assert_called_once()
            self.assertFalse(self.output.exists())

    def test_pending_card_prevents_desktop_and_decline_does_not_fall_back(self):
        with self.chat() as (send, receive, call), patch.object(fee_wait, '_start') as start:
            form = call(11)
            self.assertEqual(form['method'], 'elicitation/create')
            pending = self.cli(self.args)[1]
            self.assertEqual(pending['inputSurface'], 'chat-form')
            self.assertIn(pending['requestId'], form['params']['message'])
            send(id=form['id'], result={'action':'decline'})
            self.assertEqual(json.loads(receive()['result']['content'][0]['text'])['status'], 'declined')
            self.assertEqual(self.cli(self.args)[1]['status'], 'declined')
            start.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_expired_denied_or_changed_quote_never_becomes_a_grant(self):
        original = {}
        def capture(_state,rid,proof):
            original[rid] = proof
        with patch.object(fee_wait,'_start',side_effect=capture) as start:
            first = self.cli(self.args)[1]
            rid = first['requestId']
            self.assertEqual(fee_wait.finish(self.state,rid,'declined',original[rid])['status'],'declined')
            self.assertEqual(self.cli(self.args)[1]['status'],'declined')
            second = self.cli([*self.args,'--new-request'])[1]
            with patch.object(fee_wait.time,'time',return_value=second['expiresAt']+1):
                self.assertEqual(fee_wait.status(self.state,second['requestId'])['status'],'expired')
            third = self.cli([*self.args,'--new-request'])[1]
            self.quote.write_text('{}',encoding='utf8')
            self.assertEqual(fee_wait.finish(self.state,third['requestId'],'approved',original[third['requestId']])['status'],'quote-changed')
            self.assertEqual(start.call_count,3)
            self.assertFalse(self.output.exists())
            self.assertFalse((self.state/'fee-consents').exists())

    def test_native_uses_persisted_deadline_and_rejects_late_yes(self):
        for result in (None, True):
            now = 1000.25
            proofs = {}
            def launch(state, rid, proof):
                proofs[rid] = proof
            def late(_message, *, expires_at):
                nonlocal now
                self.assertEqual(expires_at, 1015)
                now = expires_at
                return result
            with self.subTest(answer=result), patch.object(fee_wait.time, 'time', side_effect=lambda:now), \
                    patch.object(fee_wait, '_start', side_effect=launch), \
                    patch.object(fee_consent, '_ask_merchant', side_effect=late) as dialog:
                _, receipt = self.cli([*self.args, '--ui', 'native', '--wait-seconds', '15', '--new-request'])
                rid = receipt['requestId']
                fee_wait.serve(self.state, rid, proofs[rid])
                self.assertEqual(self.cli(self.args)[1]['status'], 'expired')
                self.assertEqual(self.cli(self.args)[1]['requestId'], rid)
                dialog.assert_called_once()
                self.assertFalse(self.output.exists())
                self.assertFalse((self.state/'fee-consents').exists())

    def test_windows_dialog_uses_native_timeout_and_never_turns_it_into_approval(self):
        native = Mock(side_effect=[32000, 6, 7])
        user32 = SimpleNamespace(MessageBoxTimeoutW=native)
        with patch.object(fee_consent, 'os', SimpleNamespace(name='nt')), \
                patch.object(ctypes, 'windll', SimpleNamespace(user32=user32), create=True), \
                patch.object(fee_consent.time, 'time', return_value=1000.25):
            for expected in (None, True, False):
                with self.subTest(expected=expected):
                    self.assertIs(fee_consent._ask_merchant('fixture', expires_at=1002), expected)
                    self.assertEqual(native.call_args.args[-1], 1750)
            self.assertIsNone(fee_consent._ask_merchant('expired', expires_at=1000))
            self.assertEqual(native.call_count, 3)

    def legacy_page(self, *, decided=None):
        # Emulate the on-disk 0.4.55 record. No current mode creates page requests.
        proofs = {}
        def capture(state, rid, proof):
            proofs[rid] = proof
        with patch.object(fee_wait, '_start', side_effect=capture):
            rid = self.cli(self.args)[1]['requestId']
        path, index = fee_wait._source(self.state, rid)
        record, pointer = read_json(path), read_json(index)
        record['body']['mode'] = 'page'
        pointer['requestSha256'] = fee_wait._digest(record['body'])
        if decided == 'declined':
            record['status'] = decided
        elif decided == 'committed':
            approval = record['body']['approval']
            atomic_json(fee_consent._receipt_path(self.state, approval['approvalRef']),
                        dict(approval=approval, attempts={}, waitId=rid, requestSha256=pointer['requestSha256']))
        atomic_json(path, record)
        atomic_json(index, pointer)
        return rid, proofs[rid]

    def test_default_retires_old_page_before_one_native_dialog(self):
        old, old_proof = self.legacy_page()
        proofs = {}
        def capture(state, rid, proof):
            proofs[rid] = proof
        with patch.object(fee_wait, '_start', side_effect=capture) as start:
            rid = self.cli(self.args)[1]['requestId']
            self.assertNotEqual(old, rid)
            stale = fee_wait.finish(self.state, old, 'approved', old_proof)
            self.assertEqual(stale['status'], 'superseded')
            self.assertEqual(stale['replacementRequestId'], rid)
            self.assertFalse(self.output.exists())
            self.assertEqual(self.cli([*self.args, '--ui', 'native'])[1]['requestId'], rid)
            with patch.object(fee_consent, '_ask_merchant', return_value=True) as ask:
                fee_wait.serve(self.state, rid, proofs[rid])
                ask.assert_called_once()
            self.assertEqual(self.cli(self.args)[1]['approvalRef'], read_json(self.output)['approvalRef'])
            start.assert_called_once()

    def test_legacy_wait_migrates_to_card_and_no_desktop(self):
        old, old_proof = self.legacy_page()
        with self.chat() as (send, receive, call), patch.object(fee_wait, '_start') as start:
            form = call(12)
            self.assertEqual(form['method'], 'elicitation/create')
            self.assertEqual(fee_wait.finish(self.state,old,'approved',old_proof)['status'], 'superseded')
            send(id=form['id'],result={'action':'decline'})
            self.assertEqual(json.loads(receive()['result']['content'][0]['text'])['status'],'declined')
            start.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_legacy_proof_cannot_approve_and_changed_quote_cannot_take_over(self):
        rid, proof = self.legacy_page()
        self.assertEqual(fee_wait.finish(self.state,rid,'approved',proof)['status'], 'ui-unavailable')
        self.quote.write_bytes(self.quote.read_bytes() + b'\n')
        with patch.object(fee_wait, '_start') as start:
            self.assertEqual(self.cli(self.args)[1]['requestId'], rid)
            start.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_desktop_preserves_prior_refusal(self):
        rid, _ = self.legacy_page(decided='declined')
        with patch.object(fee_wait, '_start') as start:
            self.assertEqual(self.cli(self.args)[1]['status'], 'declined')
            start.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_recover_already_committed_legacy_decision_without_dialog(self):
        rid, _ = self.legacy_page(decided='committed')
        with patch.object(fee_wait, '_start') as start:
            code, result = self.cli(self.args)
            self.assertEqual((code, result['status'], result['requestId']), (0, 'approved', rid))
            self.assertEqual(read_json(self.output)['approvalRef'], result['approvalRef'])
            start.assert_not_called()

    def test_exhausted_original_export_needs_a_new_personal_decision(self):
        proofs = {}
        def capture(_state,rid,proof):
            proofs[rid] = proof
        with patch.object(fee_wait,'_start',side_effect=capture) as start:
            original = self.cli(self.args)[1]['requestId']
            granted = fee_wait.finish(self.state,original,'approved',proofs[original])
            self.assertEqual(granted['remainingRequests'],1)
            first = read_json(self.output)
            with patch.dict(os.environ,{'HEIDENG_MERCHANT_HOME':str(self.state)}):
                fee_consent.charge_attempt(first,directory=self.root,fingerprint='original-request',intent='reserved')
            original_ledger = fee_consent.verified_receipt(first,self.state)
            original_bytes = original_ledger.read_bytes()
            exhausted = self.cli(self.args)[1]
            self.assertEqual((exhausted['status'],exhausted['remainingRequests'],exhausted['priorApprovalRef']),
                             ('budget-exhausted',0,first['approvalRef']))
            self.assertEqual(fee_wait.status(self.state,original)['budgetStatus'],'exhausted')
            extra = self.cli([*self.args,'--new-request'])[1]
            self.assertEqual(extra['status'],'awaiting-merchant')
            self.assertEqual(extra['priorApprovalRef'],first['approvalRef'])
            self.assertEqual(self.cli(self.args)[1]['requestId'], extra['requestId'])
            self.assertNotEqual(extra['requestId'],original)
            self.assertEqual(read_json(self.output),first)
            approved = fee_wait.finish(self.state,extra['requestId'],'approved',proofs[extra['requestId']])
            self.assertNotEqual(approved['approvalRef'],first['approvalRef'])
            self.assertEqual(approved['remainingRequests'],1)
            next_ledger = read_json(fee_consent.verified_receipt(read_json(self.output),self.state))
            self.assertEqual(next_ledger['priorApprovalRef'],first['approvalRef'])
            self.assertEqual(original_ledger.read_bytes(),original_bytes)
            self.assertEqual(start.call_count,2)

    def test_parallel_hosts_share_one_request_and_reject_changed_terms_on_disk(self):
        quote = read_json(self.quote)
        with patch.object(fee_wait,'_start',return_value=None) as start:
            def submit(_):
                return fee_consent.confirm_fee(quote,self.state,self.output,max_requests=1,quote_path=self.quote,
                                               mode='desktop',quote_digest=sha256(self.quote.read_bytes()).hexdigest())
            with ThreadPoolExecutor(4) as pool:
                replies = list(pool.map(submit,range(4)))
            self.assertEqual(len({r['requestId'] for r in replies}),1)
            start.assert_called_once()
            rid = replies[0]['requestId']
            path = self.state/'fee-waits'/(rid+'.json')
            rec = read_json(path)
            rec['body']['approval']['maxRequests'] = 200
            atomic_json(path,rec)
            with self.assertRaisesRegex(ValueError,'范围或原任务'):
                fee_wait.status(self.state,rid)
            self.assertFalse(self.output.exists())

    def test_detached_waiter_survives_the_requesting_cli_and_closes_on_expiry(self):
        # Use a real detached process with a synthetic desktop callback and no networking.
        scripts = self.root/'fixture-package/scripts'
        scripts.mkdir(parents=True)
        marker = self.root/'native-dialog'
        phase = self.root/'worker-stage'
        expire = self.root/'advance-fixture-clock'
        (scripts/'fee_wait_worker.py').write_text(
            "import pathlib,socket,sys,time,webbrowser\n"
            f"phase=pathlib.Path({str(phase)!r})\nphase.write_text('starting')\n"
            f"sys.path.insert(0,{str(ROOT)!r})\n"
            "try:\n"
            " from heideng_merchant import fee_wait,fee_consent\n"
            " def unexpected(*a,**kw): raise AssertionError('unexpected network or browser')\n"
            " socket.socket.bind=socket.socket.connect=webbrowser.open=unexpected\n"
            f" def dialog(message, *, expires_at):\n  pathlib.Path({str(marker)!r}).write_text('native')\n"
            f"  while not pathlib.Path({str(expire)!r}).exists() and time.time()<expires_at: time.sleep(.02)\n"
            "  return None\n"
            " fee_consent._ask_merchant=dialog\n"
            " phase.write_text('serving')\n"
            " fee_wait.serve(pathlib.Path(sys.argv[2]),sys.argv[4],sys.stdin.buffer.readline(128).decode().strip())\n"
            " phase.write_text('finished')\n"
            "except Exception as exc:\n phase.write_text(phase.read_text() + '/' + type(exc).__name__)\n raise\n",
            encoding='utf8')
        locator = self.root/'fixture-package/heideng_merchant/fee_wait.py'
        runner = self.root/'host.py'
        runner.write_text(
            f"import sys\nsys.path.insert(0,{str(ROOT)!r})\nfrom heideng_merchant import fee_wait\n"
            f"fee_wait.__file__={str(locator)!r}\nfrom scripts.merchant import main\nraise SystemExit(main())\n",
            encoding='utf8')
        response = subprocess.run([sys.executable,'-B',str(runner),*self.args,'--wait-seconds','120'],
                                  check=True,capture_output=True,text=True,encoding='utf8',timeout=45)
        waiting = json.loads(response.stdout)
        self.assertEqual(waiting['status'],'awaiting-merchant',response.stdout)
        until = time.monotonic()+30
        while not marker.exists() and time.monotonic()<until:
            if phase.is_file():
                worker_stage = phase.read_text()
                if worker_stage == 'finished' or '/' in worker_stage:
                    break
            time.sleep(.05)
        self.assertTrue(marker.exists(), 'detached worker did not open its form; stage=' +
                        (phase.read_text() if phase.is_file() else 'not-started'))
        self.assertEqual(marker.read_text(), 'native')
        self.assertEqual(fee_wait.status(self.state,waiting['requestId'])['status'], 'awaiting-merchant')
        expire.touch()
        until = time.monotonic()+10
        while fee_wait.status(self.state,waiting['requestId'])['status']=='awaiting-merchant' and time.monotonic()<until:
            time.sleep(.1)
        self.assertEqual(fee_wait.status(self.state,waiting['requestId'])['status'],'expired')
        wait_record = read_json(self.state/'fee-waits'/(waiting['requestId']+'.json'))
        if sys.platform == 'win32':
            until = time.monotonic()+5
            while fee_wait.process_alive(wait_record['workerPid']) and time.monotonic()<until:
                time.sleep(.05)
            self.assertIs(fee_wait.process_alive(wait_record['workerPid']),False)
        self.assertFalse(self.output.exists())
        self.assertFalse((self.state/'fee-consents').exists())


if __name__ == '__main__':
    unittest.main()

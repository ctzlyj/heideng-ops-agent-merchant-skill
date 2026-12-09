"""A merchant-owned browser decides a synthetic quote while the normal host command returns."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
import ctypes
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib import error, parse, request

from heideng_merchant import fee_consent, fee_wait
from heideng_merchant.safety import atomic_json, read_json
from scripts.merchant import main

ROOT = Path(fee_consent.__file__).resolve().parents[1]


class FeeWaitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root/'state'
        self.quote = self.root/'quote.json'
        self.output = self.root/'one/approval.json'
        atomic_json(self.quote, {'scope':{'task':'fixture local','shop':'A & B <shop>'},'units':['cover']})
        self.args = ['--state',str(self.state),'confirm-image-fee','--quote',str(self.quote),
                     '--output',str(self.output),'--max-requests','1']
        self.opener = request.build_opener(request.ProxyHandler({}))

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
                "from scripts.workbuddy_fee_mcp import serve\n"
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
        atomic_json(self.quote, {'scope':{'task':'fixture','shop':'synthetic shop','model':'gpt-image-2.6'},
                    'units':['cover'],'creditCostsByUnit':{'cover':3}})
        with self.chat() as (send, receive, call):
            self.assertEqual(call(3,approved=True)['error']['code'],-32602)
            self.assertEqual(call(4,state=str(self.root/'elsewhere'))['error']['code'],-32602)
            form = call(5)
            self.assertEqual(form['method'],'elicitation/create')
            self.assertEqual(form['params']['mode'],'form')
            self.assertIn('3 积分',form['params']['message'])
            self.assertIn('synthetic shop',form['params']['message'])
            self.assertIn('gpt-image-2.6',form['params']['message'])
            self.assertNotIn('default',form['params']['requestedSchema']['properties']['approve'])
            pending = json.loads(call(6)['result']['content'][0]['text'])
            self.assertEqual(pending['status'],'awaiting-merchant')
            self.assertIn(pending['requestId'],form['params']['message'])
            send(id='unrelated-response',result={'action':'accept','content':{'approve':True}})
            self.assertFalse(self.output.exists())
            send(id=form['id'],result={'action':'accept','content':{'approve':True}})
            response = receive()
            self.assertEqual(response['id'],5)
            grant = json.loads(response['result']['content'][0]['text'])
            self.assertEqual((grant['status'],grant['remainingCredits']),('approved',3))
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

    def test_original_command_returns_and_original_page_alone_delivers_usable_grant(self):
        screens = Queue()
        def launch(state,rid,proof):
            def open_screen(url):
                screens.put(url)
                return True
            self.worker = threading.Thread(target=fee_wait.serve,args=(state,rid,proof),kwargs={'opener':open_screen})
            self.worker.start()
        with patch.object(fee_wait,'_start',side_effect=launch) as start:
            code, waiting = self.cli(self.args)
            self.assertEqual((code,waiting['status']), (0,'awaiting-merchant'))
            rid = waiting['requestId']
            second = self.root/'two/approved.json'
            args = [str(second) if a == str(self.output) else a for a in self.args]
            self.assertEqual(self.cli(args)[1]['requestId'],rid)
            start.assert_called_once()
            url = screens.get(timeout=10)
            try:
                split = parse.urlsplit(url)
                self.assertEqual(split.hostname,'127.0.0.1')
                origin = f'http://{split.netloc}'
                document = self.opener.open(url,timeout=4).read().decode()
                self.assertIn('A &amp; B &lt;shop&gt;',document)
                self.assertIn('最多发送 1 次',document)
                token = re.search('name="csrf" value="([^"]+)"', document).group(1)
                poll_args = ['--state',str(self.state),'image-fee-status','--request-id',rid]
                observed = subprocess.run([sys.executable,'-B',str(ROOT/'scripts/merchant.py'),*poll_args],
                                          capture_output=True,text=True,encoding='utf-8',timeout=20,check=True)
                self.assertNotIn(url, observed.stdout)
                self.assertNotIn(token, observed.stdout)
                self.assertEqual(json.loads(observed.stdout)['status'],'awaiting-merchant')
                self.assertFalse(self.output.exists())
                self.assertFalse((self.state/'fee-consents').exists())
                with self.assertRaisesRegex(ValueError,'本次费用确认窗口'):
                    fee_wait.finish(self.state,rid,'approved',rid)
                form = parse.urlencode({'decision':'approved','csrf':token}).encode()
                with self.assertRaises(error.HTTPError) as bad:
                    self.opener.open(request.Request(url,data=form,headers={'Origin':'https://example.invalid'}),timeout=4)
                self.assertEqual(bad.exception.code,403)
                self.assertFalse(self.output.exists())
                with self.opener.open(request.Request(url,data=form,headers={'Origin':origin}),timeout=4) as accepted:
                    self.assertIn('已批准',accepted.read().decode())
            finally:
                self.worker.join(5)
            self.assertFalse(self.worker.is_alive())
            found = self.cli(poll_args)[1]
            self.assertEqual(found['status'],'approved')
            grant = read_json(self.output)
            self.assertEqual(found['approvalRef'],grant['approvalRef'])
            self.assertEqual(read_json(fee_consent.verified_receipt(grant,self.state))['attempts'],{})
            self.assertEqual(self.cli(args)[1]['status'],'approved')
            self.assertEqual(read_json(second),grant)
            start.assert_called_once()
            self.assertEqual(self.cli(poll_args)[1]['approvalRef'],grant['approvalRef'])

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

    def test_native_uses_persisted_deadline_and_timeout_returns_expired_receipt(self):
        with patch.object(fee_wait.time, 'time', return_value=1000.25), \
                patch.object(fee_consent, '_ask_merchant', return_value=None) as dialog:
            args = [*self.args, '--ui', 'native']
            code, receipt = self.cli(args)
            self.assertEqual((code, receipt['status'], receipt['expiresAt']), (0, 'expired', 1300))
            self.assertEqual(dialog.call_args.kwargs, {'expires_at':1300})
            self.assertEqual(self.cli(args)[1]['requestId'], receipt['requestId'])
            dialog.assert_called_once()
            self.assertFalse(self.output.exists())
            self.assertFalse((self.state/'fee-consents').exists())

    def test_late_native_yes_still_cannot_approve(self):
        now = 1000.25

        def late_reply(_message, *, expires_at):
            nonlocal now
            now = expires_at
            return True

        with patch.object(fee_wait.time, 'time', side_effect=lambda: now), \
                patch.object(fee_consent, '_ask_merchant', side_effect=late_reply):
            code, receipt = self.cli([*self.args, '--ui', 'native', '--wait-seconds', '15'])
        self.assertEqual((code, receipt['status'], receipt['expiresAt']), (0, 'expired', 1015))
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

    def test_explicit_native_retires_pending_page_before_showing_one_dialog(self):
        proofs = {}
        opened = threading.Event()
        def start(state, rid, proof):
            proofs[rid] = proof
            def opener(_url):
                opened.set()
                return True
            self.worker = threading.Thread(target=fee_wait.serve, args=(state, rid, proof),
                                           kwargs={'opener':opener}, daemon=True)
            self.worker.start()

        with patch.object(fee_wait, '_start', side_effect=start) as open_page:
            old = self.cli(self.args)[1]['requestId']
            self.assertEqual(self.cli(self.args)[1]['requestId'], old)
            self.assertTrue(opened.wait(5))

            def approve_native(_message, *, expires_at):
                stale = fee_wait.finish(self.state, old, 'approved', proofs[old])
                self.assertEqual(stale['status'], 'superseded')
                self.assertFalse(self.output.exists())
                # Other callers keep watching the new request while its dialog is open.
                waiting = self.cli(self.args)[1]
                self.assertEqual(waiting['requestId'], stale['replacementRequestId'])
                self.assertEqual(waiting['status'], 'awaiting-merchant')
                self.assertEqual(waiting['expiresAt'], expires_at)
                return True

            with patch.object(fee_consent, '_ask_merchant', side_effect=approve_native) as dialog:
                code, result = self.cli([*self.args, '--ui', 'native'])
                self.assertEqual((code, result['status']), (0, 'approved'))
                self.assertEqual(self.cli([*self.args, '--ui', 'native'])[1]['approvalRef'], result['approvalRef'])
                dialog.assert_called_once()
            self.assertEqual(read_json(self.output)['approvalRef'], result['approvalRef'])
            open_page.assert_called_once()
            self.worker.join(5)
            self.assertFalse(self.worker.is_alive())

    def test_native_preserves_old_decisions_and_only_replaces_the_same_quote(self):
        proofs = {}
        def start(_state, rid, proof):
            proofs[rid] = proof

        with patch.object(fee_wait, '_start', side_effect=start), patch.object(fee_consent, '_ask_merchant') as dialog:
            original = self.cli(self.args)[1]['requestId']
            old_bytes = self.quote.read_bytes()
            self.quote.write_bytes(old_bytes + b'\n')
            self.assertEqual(self.cli([*self.args, '--ui', 'native'])[1]['requestId'], original)
            self.quote.write_bytes(old_bytes)
            fee_wait.finish(self.state, original, 'declined', proofs[original])
            self.assertEqual(self.cli([*self.args, '--ui', 'native'])[1]['status'], 'declined')
            dialog.assert_not_called()

    def test_native_recovers_an_already_recorded_page_approval_without_new_dialog(self):
        proofs = {}
        def start(_state, rid, proof):
            proofs[rid] = proof
        def interrupt_output(path, content):
            if path == self.output:
                raise OSError('synthetic interruption after approval ledger')
            return atomic_json(path, content)

        with patch.object(fee_wait, '_start', side_effect=start):
            original = self.cli(self.args)[1]['requestId']
        with patch.object(fee_wait, 'atomic_json', side_effect=interrupt_output), self.assertRaises(OSError):
            fee_wait.finish(self.state, original, 'approved', proofs[original])
        with patch.object(fee_consent, '_ask_merchant') as dialog:
            code, result = self.cli([*self.args, '--ui', 'native'])
            self.assertEqual((code, result['status'], result['requestId']), (0, 'approved', original))
            self.assertEqual(read_json(self.output)['approvalRef'], result['approvalRef'])
            dialog.assert_not_called()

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
                                               mode='page',quote_digest=sha256(self.quote.read_bytes()).hexdigest())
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
        # Real Popen, private stdin and server. Replace only the desktop browser opener so CI never displays a tab.
        scripts = self.root/'fixture-package/scripts'
        scripts.mkdir(parents=True)
        marker = self.root/'opened-port'
        phase = self.root/'worker-stage'
        expire = self.root/'advance-fixture-clock'
        (scripts/'fee_wait_worker.py').write_text(
            "import pathlib,socket,sys,time\nfrom urllib.parse import urlsplit\n"
            f"phase=pathlib.Path({str(phase)!r})\nphase.write_text('starting')\n"
            f"sys.path.insert(0,{str(ROOT)!r})\n"
            "try:\n"
            " from heideng_merchant import fee_wait\n"
            " def unexpected_dns(*a,**kw): raise AssertionError('unexpected name lookup')\n"
            " socket.getfqdn=unexpected_dns\n"
            f" class WorkerClock:\n  def time(self): return time.time() + (300 if pathlib.Path({str(expire)!r}).exists() else 0)\n"
            " fee_wait.time=WorkerClock()\n"
            f" def opened(url):\n  port_file=pathlib.Path({str(marker)!r})\n"
            "  ready=port_file.with_suffix('.tmp')\n  ready.write_text(str(urlsplit(url).port))\n  ready.replace(port_file)\n  return True\n"
            " phase.write_text('serving')\n"
            " fee_wait.serve(pathlib.Path(sys.argv[2]),sys.argv[4],sys.stdin.buffer.readline(128).decode().strip(),opener=opened)\n"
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
        port = marker.read_text()
        # Even a local process that knows the port receives no decision form at the public root.
        with self.assertRaises(error.HTTPError) as no_form:
            self.opener.open('http://127.0.0.1:'+port+'/',timeout=2)
        self.assertEqual(no_form.exception.code,404)
        # Wall-clock startup varies by runner. Advance only the child clock after observing the real listener.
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

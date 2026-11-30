"""A merchant-owned browser decides a synthetic quote while the normal host command returns."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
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

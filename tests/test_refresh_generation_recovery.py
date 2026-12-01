"""Paid refresh dispatch with synthetic images, real local consent ledgers and a fake provider."""
from contextlib import redirect_stdout
from collections import Counter
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from tests.fee_consent import signed_fixture
from tests.test_mature_refresh import load, SOURCE


class RefreshGenerationRecoveryTests(unittest.TestCase):
    def setUp(self):
        from heideng_merchant.mature_image import ImageDeliveryError
        self.error = ImageDeliveryError
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = root/'batch'
        (self.run/'sources').mkdir(parents=True)
        self.state = root/'merchant'
        self.enterContext(patch.dict(os.environ, {'HEIDENG_MERCHANT_HOME':str(self.state),
                                                 'HEIDENG_MERCHANT_LTS4AI_API_KEY':'fixture-only'}))
        self.common = load('_common', SOURCE/'scripts/_common.py')
        self.gen = load('fixture_refresh_hd006', SOURCE/'scripts/generate.py')
        self.enterContext(redirect_stdout(StringIO()))
        with BytesIO() as stream:
            Image.new('RGB',(16,20),'blue').save(stream,format='PNG')
            self.image = stream.getvalue()
        self.calls = []

    def prepare(self, names, maximum):
        self.keys = names
        tasks = {}
        for i, key in enumerate(names):
            tasks[key] = {'key':key,'productId':100+i,'scope':'main'}
            (self.run/'sources'/(key+'.img')).write_bytes(self.image)
        self.common.save_json(self.run/'plan-batch.json', {'tasks':tasks, 'products':[]})
        self.common.save_json(self.run/'job.json',{'profile':'fixture-pop','shopName':'Sample','venderId':9,
                                                   'productIds':[row['productId'] for row in tasks.values()],
                                                   'concurrency':1})
        self.common.save_json(self.run/'host-prompts.json', {k:k for k in names})
        self.call('--quote-only')
        quote = self.common.load_json(self.run/'image-quote.json')
        self.approval = signed_fixture({**quote, 'billing':'requests', 'maxRequests':maximum})
        self.common.save_json(self.run/'fee-approval.json',self.approval)

    def call(self, *flags):
        self.gen.main(['generate.py', str(self.run), *flags])

    def transport(self, responses):
        def send(*, prompt, **_):
            self.calls.append(prompt)
            value = responses[prompt].pop(0)
            if isinstance(value, BaseException):
                raise value
            return self.image
        self.enterContext(patch.object(self.gen.PinnedClient,'edit_image',side_effect=send))
        self.enterContext(patch.object(self.gen.PinnedClient,'last_receipt',
                                       side_effect=lambda:{'httpStatus':200,'requestId':'ok-'+self.calls[-1]}))

    def ledger(self):
        return self.common.load_json(self.run/'internal-generation.json') or {}

    def central(self):
        return self.common.load_json(self.state/'fee-consents'/(self.approval['approvalRef']+'.json'))

    def test_unknown_and_refused_slots_do_not_abort_independent_images(self):
        self.prepare(['a','b','c','d'],5)
        self.transport({'a':[True], 'b':[self.error('upstream',http_status=504,request_id='known-b')],
                        'c':[self.error('content-rejected','rejected',http_status=400)], 'd':[True]})
        with self.assertRaises(SystemExit):
            self.call()
        rows = self.ledger()
        self.assertEqual(self.calls,['a','b','c','d'])
        self.assertEqual([rows[k]['status'] for k in self.keys],['succeeded','unknown','rejected','succeeded'])
        self.assertEqual((rows['b']['category'],rows['b']['httpStatus'],rows['b']['requestId']),('upstream',504,'known-b'))
        self.assertEqual(rows['d']['requestId'],'ok-d')
        self.assertEqual(len(self.central()['attempts']),4)
        with self.assertRaises(SystemExit):
            self.call()
        self.call('--status')
        self.assertEqual(len(self.calls),4)

    def test_proven_nonacceptance_uses_one_additional_reserved_attempt_after_independent_images(self):
        self.prepare(['a','b'],3)
        self.transport({'a':[self.error('rate-limited','not-submitted',http_status=429,
                                        safe_retry=True,request_id='busy-a'), True], 'b':[True]})
        self.call()
        self.assertEqual(self.calls,['a','b','a'])
        history = self.ledger()['a']['attemptHistory']
        self.assertEqual([r['status'] for r in history],['not-submitted','succeeded'])
        first, second = [r['reservationId'] for r in history]
        self.assertNotEqual(first,second)
        receipt = self.central()
        self.assertEqual(len(receipt['attempts']),3)
        self.assertEqual(receipt['attempts'][second]['retryOf'],first)
        self.assertEqual(history[0]['requestId'],'busy-a')
        self.call()
        self.assertEqual(len(self.calls),3)

    def test_no_spare_budget_preserves_safe_failure_without_an_extra_dispatch(self):
        self.prepare(['a','b'],2)
        self.transport({'a':[self.error('rate-limited','not-submitted',safe_retry=True)], 'b':[True]})
        for _ in range(2):
            with self.assertRaises(SystemExit):
                self.call()
        self.assertEqual(self.calls,['a','b'])
        self.assertEqual(self.ledger()['a']['status'],'not-submitted')
        self.assertEqual(len(self.central()['attempts']),2)

    def test_shared_capacity_contract_through_merchant_generation(self):
        from tests.pop_image_concurrency_contract import check_capacity
        from heideng_merchant import mature_runtime
        from scripts.merchant import main as merchant
        root = self.run.parent
        skills = root/'skills'
        repo = Path(__file__).resolve().parents[1]
        subprocess.run([sys.executable,str(repo/'install.py'),'--offline','--no-auto-update',
                        '--skills-dir',str(skills),'--state',str(self.state)], check=True,capture_output=True)
        installed = skills/'heideng-ops-agent-merchant'
        original_run = subprocess.run

        def run_case(limits, expected_peak):
            self.run = root/f'capacity-{expected_peak}'
            (self.run/'sources').mkdir(parents=True)
            keys = [f'capacity-{expected_peak}-{i:02}' for i in range(16)]
            self.prepare(keys,len(keys))
            job = self.common.load_json(self.run/'job.json')
            self.common.save_json(self.run/'job.json',{**job,**limits})
            active = peak = calls = 0
            lock = threading.Lock()
            overlap = threading.Event()

            png = self.image
            class Provider(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    nonlocal active, peak, calls
                    self.rfile.read(int(self.headers['Content-Length']))
                    with lock:
                        calls += 1
                        active += 1
                        peak = max(peak,active)
                        if active >= expected_peak:
                            overlap.set()
                    try:
                        if not overlap.wait(8):
                            self.send_error(503)
                            return
                        self.send_response(200)
                        self.send_header('Content-Type','image/png')
                        self.end_headers()
                        self.wfile.write(png)
                    finally:
                        with lock:
                            active -= 1

            server = ThreadingHTTPServer(('127.0.0.1',0),Provider)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever,daemon=True).start()
            def local_provider(cmd, **options):
                # Keep the installed dispatcher, child environment and ledger. Bind only the SDK origin to the fixture.
                if len(cmd) > 4 and Path(cmd[3]).name == 'mature_entry.py':
                    setup = ("import runpy,sys;sys.argv=sys.argv[1:];"
                             f"sys.path.insert(0,{str(installed)!r});from heideng_merchant import mature_image;"
                             f"mature_image.ENDPOINT='http://127.0.0.1:{server.server_port}/v1';"
                             "runpy.run_path(sys.argv[0],run_name='__main__')")
                    cmd = [*cmd[:3],'-c',setup,*cmd[3:]]
                return original_run(cmd, **options)
            with patch.object(mature_runtime,'PACKAGE_ROOT',installed), patch.object(subprocess,'run',side_effect=local_provider):
                code = merchant(['--state',str(self.state),'run','--entry','scripts/generate.py','image-refresh',
                                 '--',str(self.run),*(arg for key in keys[::2] for arg in ('--unit',key))])
                self.assertEqual(code,0)
            self.assertEqual(len(self.central()['attempts']),calls)
            return peak,calls

        check_capacity(run_case)

    def test_account_pause_is_durable_and_only_exact_resume_starts_the_other_slot(self):
        self.prepare(['a','b'],2)
        self.transport({'a':[self.error('authentication','unknown',http_status=401)], 'b':[True]})
        with self.assertRaises(SystemExit):
            self.call()
        state = self.gen.generation_status(self.run)
        self.assertEqual(state['counts'],{'unknown':1,'not-started':1})
        pause = state['pause']
        self.assertEqual(pause['category'],'authentication')
        with self.assertRaises(SystemExit):
            self.call()
        with self.assertRaises(ValueError):
            self.call('--resume-stop-id','wrong')
        self.call('--quote-only')
        self.assertEqual(self.calls,['a'])
        with self.assertRaises(SystemExit):
            self.call('--resume-stop-id',pause['stopId'])
        self.assertEqual(self.calls,['a','b'])
        self.assertEqual(self.ledger()['b']['status'],'succeeded')

    def test_progress_uses_receipts_without_rehashing_or_another_dispatch(self):
        self.prepare(['a','b','c','d'],4)
        job = self.common.load_json(self.run/'job.json')
        self.common.save_json(self.run/'job.json',{**job,'concurrency':8,'concurrentImageRequests':2})
        def send(*, prompt, **_):
            self.calls.append(prompt)
            return self.image
        with patch.object(self.gen.PinnedClient,'edit_image',side_effect=send), \
                patch.object(self.gen.PinnedClient,'last_receipt',return_value={'httpStatus':200}):
            with redirect_stdout(StringIO()) as out:
                self.call('--unit','a','--unit','c')
        self.assertIn('"event": "first-image-ready"',out.getvalue())
        ledger = self.ledger()
        self.assertEqual(ledger['a']['model'],ledger['c']['model'])
        self.assertCountEqual(self.calls,['a','c'])
        self.assertEqual(len(self.central()['attempts']),2)
        with patch.object(self.gen,'local_output',side_effect=AssertionError('progress read generated bytes')), \
                redirect_stdout(StringIO()) as out:
            self.call('--progress')
        summary = json.loads(out.getvalue())
        self.assertEqual(summary['configuredConcurrency'],2)
        self.assertEqual(summary['counts'],{'succeeded':2,'not-started':2})
        self.assertEqual(summary['httpStatuses'],{'200':2})
        self.assertEqual(summary['byModel'][ledger['a']['model']]['timedSuccessCount'],2)
        self.assertIn(summary['firstSuccess']['key'],('a','c'))
        self.assertGreaterEqual(summary['lastCompletionAt'],summary['firstDispatchAt'])
        self.assertEqual(summary['awaitingFinalReceipt'],0)

    def test_explicit_stop_is_idempotent_and_legacy_uncertain_receipts_survive_resume(self):
        self.prepare(['a','b'],2)
        self.common.save_json(self.run/'internal-generation.json',{'a':{'status':'unknown','attempts':1}})
        self.transport({'b':[True]})
        self.call('--stop')
        pause = self.gen.generation_status(self.run)['pause']
        self.call('--stop')
        self.assertEqual(pause,self.gen.generation_status(self.run)['pause'])
        with self.assertRaises(SystemExit):
            self.call()
        self.assertFalse(self.calls)
        with self.assertRaises(SystemExit):
            self.call('--resume-stop-id',pause['stopId'])
        self.assertEqual(self.calls,['b'])
        self.assertNotIn('requestId',self.ledger()['a'])

    def test_missing_input_is_reported_once_and_only_valid_sibling_uses_approval(self):
        self.prepare(['a','b'],2)
        (self.run/'sources/a.img').unlink()
        self.transport({'b':[True]})
        with self.assertRaises(SystemExit):
            self.call()
        self.assertEqual(self.calls,['b'])
        self.assertEqual(self.ledger()['a']['attempts'],0)
        self.assertEqual(self.ledger()['a']['status'],'not-submitted')

    def test_single_unit_uses_original_quote_and_never_replays_uncertain_or_other_slots(self):
        self.prepare(['a','b','c'],3)
        quote = (self.run/'image-quote.json').read_bytes()
        self.transport({'a':[self.error('upstream',http_status=504,recovery_id='r-original')], 'b':[True]})
        with self.assertRaises(SystemExit):
            self.call('--unit','a')
        with self.assertRaises(SystemExit):
            self.call('--unit','a')
        self.call('--unit','b')
        self.call('--unit','b')
        with self.assertRaisesRegex(ValueError,'原计划'):
            self.call('--unit','other')
        self.assertEqual((self.run/'image-quote.json').read_bytes(),quote)
        self.assertEqual(self.calls,['a','b'])
        self.assertEqual(len(self.central()['attempts']),2)
        self.assertEqual(self.ledger()['a']['recoveryId'],'r-original')
        self.assertNotIn('c',self.ledger())

    def test_wrong_selected_unit_does_not_clear_the_batch_stop(self):
        self.prepare(['a','b'],2)
        self.call('--stop')
        pause = self.gen.generation_status(self.run)['pause']
        with self.assertRaisesRegex(ValueError,'原计划'):
            self.call('--resume-stop-id',pause['stopId'],'--unit','outside')
        self.assertEqual(self.gen.generation_status(self.run)['pause'],pause)
        self.assertFalse(self.central()['attempts'])

    def test_single_slot_does_not_require_unrelated_source_and_keeps_original_fee_scope(self):
        self.prepare(['a','b'],2)
        quote = (self.run/'image-quote.json').read_bytes()
        (self.run/'sources/b.img').unlink()
        self.transport({'a':[True]})
        self.call('--unit','a')
        self.assertEqual(self.calls,['a'])
        self.assertEqual((self.run/'image-quote.json').read_bytes(),quote)
        self.assertNotIn('b',self.ledger())

    def test_status_filters_product_and_checks_local_files_without_mutating_the_original_ledger(self):
        self.prepare(['a','b','c'],3)
        self.transport({'a':[True],'b':[True],'c':[True]})
        self.call()
        original = (self.run/'internal-generation.json').read_bytes()
        (self.run/'generated/a.png').unlink()
        (self.run/'generated/b.png').write_bytes(b'changed-output')
        with redirect_stdout(StringIO()) as result:
            self.call('100','101','--status')
        state = json.loads(result.getvalue())
        self.assertEqual((state['scopeCount'],state['counts']), (2,{'local-output-unverified':2}))
        self.assertEqual(state['localOutputs'],{'missing':1,'digest-mismatch':1})
        self.assertEqual(state['recordedCounts'],{'succeeded':2})
        with redirect_stdout(StringIO()) as result:
            self.call('102','--status','--unit','c')
        self.assertEqual(json.loads(result.getvalue())['localOutputs'],{'verified':1})
        with self.assertRaises(ValueError):
            self.call('102','--status','--unit','a')
        self.assertEqual((self.run/'internal-generation.json').read_bytes(),original)
        self.assertEqual(self.calls,['a','b','c'])

    def test_confirmed_unaccepted_rate_limit_keeps_original_receipt_when_another_grant_is_used(self):
        self.prepare(['a'],1)
        self.transport({'a':[self.error('rate-limited','not-submitted',http_status=429,safe_retry=True), True]})
        with self.assertRaises(SystemExit):
            self.call()
        first_grant = self.approval
        self.call('--quote-only')
        quote = self.common.load_json(self.run/'image-quote.json')
        self.approval = signed_fixture({**quote, 'billing':'requests', 'maxRequests':1})
        self.assertNotEqual(first_grant['approvalRef'],self.approval['approvalRef'])
        self.common.save_json(self.run/'fee-approval.json',self.approval)
        self.call('--unit','a')
        hist = self.ledger()['a']['attemptHistory']
        self.assertEqual([row['approvalRef'] for row in hist],[first_grant['approvalRef'],self.approval['approvalRef']])
        self.assertEqual(len(self.central()['attempts']),1)
        self.assertEqual(self.central()['attempts'][hist[1]['reservationId']]['retryOf'],hist[0]['reservationId'])

    def test_sixty_slots_use_original_http_receipts_and_only_retry_confirmed_nonacceptance(self):
        from heideng_merchant.mature_image import MerchantImageClient
        keys = [f'slot{i:02}' for i in range(60)]
        self.prepare(keys,61)
        job = self.common.load_json(self.run/'job.json')
        self.common.save_json(self.run/'job.json',{**job,'concurrency':4})
        calls, lock, png = Counter(), threading.Lock(), self.image
        class LocalImages(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                envelope = b'Content-Type: '+self.headers['Content-Type'].encode()+b'\r\n\r\n'+body
                message = BytesParser(policy=policy.default).parsebytes(envelope)
                key = next(part.get_content() for part in message.iter_parts()
                           if part.get_param('name', header='content-disposition') == 'prompt')
                with lock:
                    calls[key] += 1
                    n = calls[key]
                status, mime, result, headers = 200, 'image/png', png, {}
                if key == keys[0] and n == 1:
                    status, mime, result = 429,'application/json',b'{"error":{}}'
                    headers['X-Lts4ai-Upstream-Submission'] = 'not_submitted'
                elif key == keys[1]:
                    status, mime, result = 429,'application/json',b'{"error":{}}'
                elif key == keys[2]:
                    status, mime = 504,'application/json'
                    result = json.dumps({'error':{'code':'LTS4AI_IMAGE_OUTCOME_UNKNOWN','outcome':'unknown',
                                        'upstream_request_id':'up-slot02','recovery_id':'recovery-slot02'}}).encode()
                elif key == keys[3]:
                    status, mime = 400,'application/json'
                    result = b'{"error":{"code":"IMAGE_CONTENT_REJECTED","outcome":"rejected"}}'
                self.send_response(status)
                self.send_header('Content-Type',mime)
                self.send_header('X-Request-Id',f'trace-{key}-{n}')
                for name,value in headers.items():
                    self.send_header(name,value)
                self.end_headers()
                self.wfile.write(result)

        server = ThreadingHTTPServer(('127.0.0.1',0),LocalImages)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        def local_client(key, model):
            client = MerchantImageClient(key,model=model)
            client.client.api_root = f'http://127.0.0.1:{server.server_port}/v1'
            return client
        with patch.object(self.gen,'MerchantImageClient',side_effect=local_client), \
                patch('heideng_merchant.fee_consent._ask_merchant',side_effect=AssertionError('duplicate fee prompt')):
            with self.assertRaises(SystemExit):
                self.call()
            with self.assertRaises(SystemExit):
                self.call()
        self.assertEqual(calls,Counter({key:2 if key==keys[0] else 1 for key in keys}))
        rows = self.ledger()
        self.assertEqual(Counter(row['status'] for row in rows.values()),{'succeeded':57,'unknown':2,'rejected':1})
        self.assertEqual(rows[keys[2]]['upstreamRequestId'],'up-slot02')
        self.assertEqual(rows[keys[2]]['recoveryId'],'recovery-slot02')
        for key, row in rows.items():
            self.assertEqual(row['requestId'],f'trace-{key}-{calls[key]}')
        first, second = rows[keys[0]]['attemptHistory']
        receipts = self.central()['attempts']
        self.assertEqual((len(receipts),receipts[second['reservationId']]['retryOf']), (61,first['reservationId']))

    def test_quota_pause_drains_inflight_work_and_leaves_queued_slots_unreserved(self):
        keys = [f'lane{i:02}' for i in range(12)]
        self.prepare(keys,12)
        job = self.common.load_json(self.run/'job.json')
        self.common.save_json(self.run/'job.json',{**job,'concurrency':4})
        first_four, paused = threading.Barrier(4), threading.Event()
        original = self.gen.pause
        def pause(run, reason):
            record = original(run, reason)
            paused.set()
            return record
        def request(*, prompt, **_):
            self.calls.append(prompt)
            first_four.wait(10)
            if prompt == keys[0]:
                raise self.error('quota','unknown',http_status=429)
            self.assertTrue(paused.wait(10))
            return self.image
        with patch.object(self.gen,'pause',side_effect=pause), \
                patch.object(self.gen.PinnedClient,'edit_image',side_effect=request), \
                patch.object(self.gen.PinnedClient,'last_receipt',return_value={}):
            with self.assertRaises(SystemExit):
                self.call()
            with self.assertRaises(SystemExit):
                self.call()
        self.assertCountEqual(self.calls,keys[:4])
        self.assertEqual(len(self.central()['attempts']),4)
        state = self.gen.generation_status(self.run)
        self.assertEqual(state['pause']['category'],'quota')
        self.assertEqual(state['counts'], {'unknown':1,'succeeded':3,'not-started':8})


if __name__ == '__main__':
    unittest.main()

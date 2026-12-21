"""Only synthetic HTTP errors and image bytes are used in this provider contract."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

from PIL import Image
from heideng_merchant.mature_image import MerchantImageClient, ImageDeliveryError
from heideng_merchant.safety import SafetyError


class ImageDeliveryReceipts(unittest.TestCase):
    def setUp(self):
        self.client = MerchantImageClient('fixture-private')
        self.responses = {}
        self.calls = []
        responses, calls = self.responses, self.calls
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                key = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['prompt']
                calls.append(key)
                status, headers, data = responses[key]
                self.send_response(status)
                for name,value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)
        server = ThreadingHTTPServer(('127.0.0.1',0), Endpoint)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.client.client.api_root = f'http://127.0.0.1:{server.server_port}/v1'

    def failure(self, name, status, error, extra=None):
        self.responses[name] = status, {'Content-Type':'application/json','X-Request-Id':'req-'+name,
                                        **(extra or {})}, json.dumps({'error':error}).encode()
        with self.assertRaises(ImageDeliveryError) as exc:
            self.client.edit(prompt=name,images=[])
        self.assertEqual(1,self.calls.count(name))
        self.assertNotIn('fixture-private',str(exc.exception))
        return exc.exception

    def test_original_gateway_receipt_never_triggers_duplicate_billing(self):
        self.client.client.retries = 2
        unknown = self.failure('late',504,{'code':'LTS4AI_IMAGE_OUTCOME_UNKNOWN','outcome':'unknown',
            'upstream_request_id':'original-abc','recovery_id':'existing-1','message':'fixture-private'})
        self.assertEqual((unknown.category,unknown.http_status,unknown.disposition,unknown.safe_retry),
                         ('upstream',504,'unknown',False))
        self.assertEqual((unknown.request_id,unknown.upstream_request_id,unknown.recovery_id),
                         ('req-late','original-abc','existing-1'))
        self.assertEqual(unknown.diagnostics, {'providerCode':'LTS4AI_IMAGE_OUTCOME_UNKNOWN'})
        limited = self.failure('limited',429,{}, {'Retry-After':'4'})
        self.assertEqual((limited.category,limited.disposition,limited.retry_after,limited.safe_retry),
                         ('rate-limited','unknown',4,False))
        unsent = self.failure('unsent',429,{}, {'X-Lts4ai-Upstream-Submission':'not_submitted','Retry-After':'4'})
        self.assertEqual((unsent.disposition,unsent.safe_retry),('not-submitted',True))
        contradictory = self.failure('conflict',504,{'outcome':'unknown'}, {'X-Lts4ai-Upstream-Submission':'not_submitted'})
        self.assertFalse(contradictory.safe_retry)
        rejected = self.failure('refused',400,{'code':'IMAGE_CONTENT_REJECTED','outcome':'rejected',
                                                'upstream_request_id':'sk-fixture-private'})
        self.assertEqual((rejected.category,rejected.disposition,rejected.upstream_request_id),
                         ('content-rejected','rejected',None))
        exhausted = self.failure('quota',429,{'code':'insufficient_quota'})
        self.assertEqual((exhausted.category,exhausted.safe_retry),('quota',False))
        terminal = self.failure('upstream-rejection',502,{'code':'IMAGE_UPSTREAM_RETRY_EXHAUSTED','outcome':'rejected'})
        self.assertEqual((terminal.category,terminal.disposition,terminal.safe_retry),('upstream','rejected',False))

    def test_parallel_success_receipts_remain_attached_to_their_own_image(self):
        image = BytesIO()
        Image.new('RGB',(1024,1024),'blue').save(image,format='PNG')
        for key in ('one','two'):
            self.responses[key] = 200,{'Content-Type':'image/png','X-Request-Id':'fixture-'+key},image.getvalue()
        barrier = threading.Barrier(2)
        def produce(key):
            self.client.edit(prompt=key, images=[])
            barrier.wait(5)
            return self.client.last_receipt()['requestId']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(produce,('one','two'))), ['fixture-one','fixture-two'])
        self.responses['bad-bytes'] = 200,{'Content-Type':'image/png','X-Request-Id':'original-image'},b'fixture'
        with self.assertRaises(ImageDeliveryError) as exc:
            self.client.edit(prompt='bad-bytes',images=[])
        self.assertEqual((exc.exception.category,exc.exception.disposition,exc.exception.request_id),
                         ('invalid-result','unknown','original-image'))

    def test_connection_phase_distinguishes_no_dispatch_from_response_timeout(self):
        for cause,disposition,safe,reason in [(socket.gaierror('fixture'),'not-submitted',True,'dns'),
                                       (TimeoutError('fixture'),'unknown',False,'timeout'),
                                       (ConnectionResetError('fixture'),'unknown',False,'connection-reset')]:
            with patch('urllib.request.OpenerDirector.open',side_effect=urllib.error.URLError(cause)), self.assertRaises(ImageDeliveryError) as exc:
                self.client.edit(prompt='fixture',images=[])
            self.assertEqual((exc.exception.disposition,exc.exception.safe_retry),(disposition,safe))
            self.assertEqual(exc.exception.diagnostics, {'transportPhase':'before-response-headers','transportReason':reason})

    def test_incomplete_body_after_200_preserves_original_id_and_never_replays(self):
        self.responses['truncated'] = 200, {'Content-Length':'99', 'X-Request-Id':'original-reply'}, b'short'
        with self.assertRaises(ImageDeliveryError) as exc:
            self.client.edit(prompt='truncated',images=[])
        error = exc.exception
        self.assertEqual((error.http_status,error.request_id,error.disposition,error.safe_retry),
                         (200,'original-reply','unknown',False))
        self.assertEqual(error.diagnostics, {'transportPhase':'reading-response-body','transportReason':'incomplete-response'})
        self.assertEqual(self.calls, ['truncated'])

    def test_gateway_retry_after_date_survives_without_granting_a_replay(self):
        from email.utils import formatdate
        with patch('heideng_merchant.image_concurrency.time.time',return_value=1700000000):
            limited = self.failure('date',429,{}, {'Retry-After':formatdate(1700090000,usegmt=True)})
        self.assertEqual((limited.retry_after,limited.disposition,limited.safe_retry),(90000,'unknown',False))


class ImageOperations(unittest.TestCase):
    operation = "27c5188d-436e-47c6-b062-31d378eae4c0"

    def setUp(self):
        from unittest.mock import patch
        self.enterContext(patch('heideng_merchant.media_catalog.fetch',return_value={'success':True,
            'data':{'quota_display_type':'CNY','quota_per_unit':500000,'usd_exchange_rate':5}}))
        self.client = MerchantImageClient('fixture-private')
        self.calls = []
        self.get_status, self.get_result, self.post_status = 200, 200, 200
        self.result = self.images_json()
        self.status = {
            'operation_id': self.operation, 'request_id': 'gateway-original', 'acceptance': 'accepted',
            'settlement': 'settled', 'charged_quota': 4500, 'recovery': 'available', 'client_received':'unknown',
            'size_bytes': len(self.result), 'sha256': hashlib.sha256(self.result).hexdigest(),
        }
        fixture = self
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                fixture.calls.append(('GET',self.path,self.headers))
                result = self.path.endswith('/result')
                self.send_response(fixture.get_result if result else fixture.get_status)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(fixture.result if result else json.dumps(fixture.status).encode())

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                fixture.calls.append(('POST',self.path,self.headers))
                self.send_response(fixture.post_status)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(fixture.result)

        server = ThreadingHTTPServer(('127.0.0.1',0),Endpoint)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.client.client.api_root = f'http://127.0.0.1:{server.server_port}/v1'

    @staticmethod
    def images_json(size=(1024,1024)):
        png = BytesIO()
        Image.new('RGB',size,'blue').save(png,format='PNG')
        return json.dumps({'data':[{'b64_json':base64.b64encode(png.getvalue()).decode()}]}).encode()

    def recover(self):
        return self.client.recover(self.operation, size='1024x1024')

    def test_tracked_single_generate_edit_and_read_only_result(self):
        original = base64.b64decode(json.loads(self.result)['data'][0]['b64_json'])
        self.assertEqual(self.client.edit(prompt='test',images=[],operation_id=self.operation),original)
        timing = self.client.last_receipt()['operationTimingMs']
        self.assertLessEqual(timing['headersAfterMs'],timing['bodyAfterMs'])
        self.assertLessEqual(timing['bodyAfterMs'],timing['decodedAfterMs'])
        with tempfile.TemporaryDirectory() as directory:
            ref = Path(directory)/'blue.png'
            ref.write_bytes(original)
            other = "f24dc72e-f0f0-4c33-bf5f-9ba8df215c83"
            self.assertEqual(self.client.edit(prompt='edit',images=[ref],operation_id=other),original)
        receipt, data = self.recover()
        self.assertEqual(data,original)
        self.assertEqual((receipt['request_id'],receipt['httpStatus'],receipt['actualAmount']),
                         ('gateway-original',200,'0.045'))
        self.assertNotIn('charged_quota',receipt)
        self.assertEqual(self.calls[0][2]['X-LTS4AI-Operation-ID'],self.operation)
        self.assertEqual(self.calls[1][2]['X-LTS4AI-Operation-ID'],other)
        op_url = '/v1/images/operations/'+self.operation
        self.assertEqual([(m,url) for m,url,_ in self.calls],
                         [('POST','/v1/images/generations'),('POST','/v1/images/edits'),
                          ('GET',op_url),('GET',op_url+'/result')])
        self.assertTrue(all(h.get('Authorization')=='Bearer fixture-private' for _,_,h in self.calls))

    def test_integrity_length_digest_json_and_decoded_canvas(self):
        original = self.result
        cases = [
            (original[:-1], original, {'code':'response_length_mismatch',
                                       'expectedBytes':len(original), 'observedBytes':len(original)-1}),
            (original+b'  ', original, {'code':'response_length_exceeded',
                                        'limitBytes':len(original), 'observedBytesAtLeast':len(original)+1}),
            (b' '+original[1:], original, {'code':'response_sha256_mismatch',
                                           'observedSha256':hashlib.sha256(b' '+original[1:]).hexdigest()}),
            (b'fixture-private', None, {'code':'invalid_result_json'}),
            (b'{"data":[{"url":"https://invalid.test/fixture-private"}]}', None, {'code':'invalid_images_envelope'}),
            (b'{"data":[{"b64_json":"not-base64"}]}', None, {'code':'invalid_image_base64'}),
            (b'{"data":[{"b64_json":"YWJj"}]}', None, {'code':'image_decode_failed'}),
            (self.images_json((512,512)), None, {'code':'image_dimensions_mismatch',
                                                 'expectedSize':'1024x1024', 'observedSize':'512x512'}),
        ]
        for raw, retained, expected in cases:
            with self.subTest(reason=expected['code']):
                retained = raw if retained is None else retained
                self.result = raw
                self.status.update(size_bytes=len(retained),sha256=hashlib.sha256(retained).hexdigest())
                receipt, data = self.recover()
                self.assertIsNone(data)
                self.assertEqual((receipt['reason'], receipt['localValidation']),
                                 ('result_integrity_failed', expected))
                self.assertEqual((receipt['acceptance'], receipt['settlement']), ('accepted', 'settled'))
                self.assertNotIn('providerReason',receipt)
                self.assertNotIn('fixture-private',str(receipt))
        self.assertTrue(all(c[0]=='GET' for c in self.calls))

    def test_gateway_integrity_reason_is_distinct_from_a_local_rejection(self):
        self.get_result = 410
        self.result = b'{"error":{"code":"result_integrity_failed","message":"fixture-private"}}'
        receipt, data = self.recover()
        self.assertIsNone(data)
        self.assertEqual((receipt['httpStatus'],receipt['reason'],receipt['providerReason']),
                         (410,'result_integrity_failed','result_integrity_failed'))
        self.assertNotIn('localValidation',receipt)
        self.assertNotIn('fixture-private',str(receipt))
        self.assertEqual([c[0] for c in self.calls],['GET','GET'])

    def test_wrong_size_on_first_response_records_the_actual_canvas_without_another_post(self):
        self.result = self.images_json((720,960))
        with self.assertRaises(ImageDeliveryError) as caught:
            self.client.edit(prompt='test',images=[],operation_id=self.operation)
        self.assertEqual(caught.exception.diagnostics['localValidation'],{
            'code':'image_dimensions_mismatch','expectedSize':'1024x1024','observedSize':'720x960'})
        self.assertFalse(caught.exception.safe_retry)
        self.assertEqual([c[0] for c in self.calls],['POST'])

    def test_status_binding_pending_unavailable_and_missing_evidence(self):
        self.status.update(operation_id="abcd", settlement='settled',charged_quota=9999)
        receipt, data = self.recover()
        self.assertIsNone(data)
        self.assertEqual(receipt['acceptance'], 'unknown')
        self.assertNotIn('charged_quota',receipt)
        self.status.update(operation_id=self.operation, recovery='accepted',settlement='unknown')
        receipt, data = self.recover()
        self.assertIsNone(data)
        self.assertEqual(receipt['recovery'],'accepted')
        self.assertNotIn('charged_quota',receipt)
        self.status.update(recovery='unavailable',reason='producer_outcome_unknown')
        receipt, _ = self.recover()
        self.assertEqual(receipt['reason'],'producer_outcome_unknown')
        for code in (401,403,404,503):
            self.get_status = code
            self.status = {'error':{'code':'operation_not_found','message':'fixture-private'}}
            receipt, data = self.recover()
            self.assertIsNone(data)
            self.assertEqual((receipt['httpStatus'],receipt['acceptance']), (code,'unknown'))
            self.assertNotIn('fixture-private',str(receipt))
        self.assertTrue(all(m=='GET' and not url.endswith('/result') for m,url,_ in self.calls))

    def test_result_changes_between_status_and_get(self):
        for code, payload, expected in ((202, {'recovery':'accepted'}, 'accepted'),
                                        (410, {'error':{'code':'result_expired'}}, 'unavailable')):
            self.get_result, self.result = code, json.dumps(payload).encode()
            receipt, data = self.recover()
            self.assertIsNone(data)
            self.assertEqual((receipt['httpStatus'],receipt['recovery'],receipt['settlement']),
                             (code,expected,'settled'))
            if code==410:
                self.assertEqual(receipt['reason'],'result_expired')
        self.assertTrue(all(m=='GET' for m,_,_ in self.calls))

    def test_invalid_operation_and_recovery_only_cannot_post(self):
        for op in ('../another-task',self.operation.upper()):
            with self.assertRaises(ImageDeliveryError):
                self.client.edit(prompt='test',images=[],operation_id=op)
        with patch.dict(os.environ,{'HEIDENG_MERCHANT_BETA_IMAGE_BLOCKED':'quota-exhausted'}):
            probe = MerchantImageClient('fixture-private',recovery_only=True)
            probe.client.api_root = self.client.client.api_root
            receipt, data = probe.recover(self.operation, size='1024x1024')
            self.assertEqual(receipt['recovery'],'available')
            self.assertTrue(data)
            with self.assertRaises(SafetyError):
                probe.edit(prompt='test', images=[], operation_id=self.operation)
        self.post_status = 202
        with self.assertRaises(ImageDeliveryError):
            self.client.edit(prompt='test',images=[],operation_id=self.operation)
        self.assertEqual([m for m,_,_ in self.calls], ['GET','GET','POST'])

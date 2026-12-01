"""Only synthetic HTTP errors and image bytes are used in this provider contract."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import socket
import threading
import unittest
from unittest.mock import patch
import urllib.error

from PIL import Image
from heideng_merchant.mature_image import MerchantImageClient, ImageDeliveryError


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
        Image.new('RGB',(4,4),'blue').save(image,format='PNG')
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

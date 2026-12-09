"""Short-lived local fee decisions. A polling client can observe, never approve."""
from hashlib import sha256
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import hmac
import json
import os
from pathlib import Path
import re
import secrets
from socketserver import TCPServer
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs
from uuid import uuid4

from .safety import atomic_json, file_sha, read_json, safe_join
from .state import FileLock, process_alive


class _LocalFeeServer(HTTPServer):
    def server_bind(self):
        # The page uses its numeric loopback origin. Starting it does not need reverse DNS.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _file(state, request_id):
    if not isinstance(request_id,str) or not re.fullmatch(r'fee-wait-[0-9a-f]{32}', request_id):
        raise ValueError('费用确认单号无效，请用原命令返回的 requestId')
    return safe_join(Path(state), 'fee-waits/'+request_id+'.json')


def _digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _source(state, request_id):
    path = _file(state,request_id)
    record = read_json(path,{})
    key = record.get('key')
    if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{64}',key):
        raise ValueError('没有可核对的原费用确认单')
    return path, safe_join(Path(state), 'fee-decisions/'+key+'.json')


def _public(record):
    reply = {'status':record['status'], 'requestId':record['id'], 'expiresAt':record['body']['expiresAt'],
             'businessExecuted':False}
    if record['body'].get('priorApprovalRef'):
        reply['priorApprovalRef'] = record['body']['priorApprovalRef']
    if record['status'] == 'approved':
        reply.update(approvalRef=record['body']['approval']['approvalRef'],output=record['body']['output'])
    elif record['status'] == 'awaiting-merchant':
        where = '原 WorkBuddy 会话的费用卡片' if record['body']['mode'] == 'chat' else '已打开的本机费用窗口'
        reply.update(nextAction=f'在{where}选择，随后查询同一 requestId。', pollAfterSeconds=2)
    elif record['status'] == 'response-unverified':
        reply['nextAction'] = '宿主返回的表单决定无法核实，本次尚未批准。先核对原费用单。'
    elif record['status'] == 'superseded':
        reply.update(nextAction='原网页等待单已作废，请在原生费用确认窗口选择。',
                     replacementRequestId=record['replacementRequestId'])
    elif record['status'] in ('ui-unavailable','interrupted','expired','cancelled'):
        reply['nextAction'] = '原单未批准。商家仍要确认时可用原报价 --new-request；桌面原生方式可加 --ui native。'
    elif record['status'] in ('quote-changed','output-changed'):
        reply['nextAction'] = '原报价或交付路径已变化；请核对原任务、现有批准记录与当前报价。'
    return reply


def _verify_binding(index, record, request_id):
    if (index.get('requestId') != request_id or record.get('id') != request_id or
            not hmac.compare_digest(str(index.get('requestSha256','')), _digest(record['body']))):
        raise ValueError('费用确认范围或原任务已变化，请核对原报价')


def _start(state, request_id, proof):
    worker = Path(__file__).resolve().parents[1]/'scripts/fee_wait_worker.py'
    args = [sys.executable,'-I','-B',str(worker),'--state',str(Path(state).resolve()),'--request-id',request_id]
    # Keep desktop/session information for opening a browser, without forwarding API keys or a custom browser command.
    names = {'SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','PATH','PATHEXT','HOME','USERPROFILE','APPDATA','LOCALAPPDATA',
             'PROGRAMFILES','PROGRAMFILES(X86)','DISPLAY','WAYLAND_DISPLAY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS',
             'LANG','LC_ALL','SYSTEMDRIVE'}
    environment = {k:v for k,v in os.environ.items() if k.upper() in names}
    config = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  env=environment, cwd=worker.parent, close_fds=True)
    if os.name != 'nt':
        child = subprocess.Popen(args,**config,start_new_session=True)
    else:
        flags = 0x00000008 | subprocess.CREATE_NEW_PROCESS_GROUP       # detached, no inherited console
        try:
            child = subprocess.Popen(args,**config,creationflags=flags | 0x01000000)
        except OSError as exc:
            if getattr(exc,'winerror',None) != 5:
                raise
            child = subprocess.Popen(args,**config,creationflags=flags)
    # Only the child receives the one-use issuing capability, even if the CLI is interrupted.
    with child.stdin:
        child.stdin.write(proof.encode('ascii')+b'\n')
    return child


def begin_locked(state, index, approval, lines, quote_path, quote_digest, output, *, mode, new_request, seconds,
                 prior_approval=None, can_present=True, replace_pending_page=False):
    """Caller holds the existing per-quote/terms lock through record creation and one worker launch."""
    if mode not in ('page','native','chat') or type(seconds) is not int or not 1 <= seconds <= 900:
        raise ValueError('确认方式或等待时限无效')
    pointer = read_json(index,{})
    previous_id = pointer.get('requestId')
    origin = str(Path(quote_path).resolve()) if quote_path else None
    replacing = False
    if previous_id:
        previous_path = _file(state,previous_id)
        previous = read_json(previous_path,{})
        _verify_binding(pointer,previous,previous_id)
        current = _advance(state,previous_path,index,previous)
        if current['status'] == 'approved' and not pointer.get('approvalRef'):
            return previous_id, None  # The original approval completed during recovery.
        replacing = (replace_pending_page and mode == 'native' and previous['body']['mode'] == 'page'
                     and origin is not None and quote_digest is not None
                     and (previous['body']['quote'], previous['body']['quoteSha256']) == (origin, quote_digest)
                     and current['status'] in ('awaiting-merchant','ui-unavailable','interrupted','expired','superseded'))
        if not replacing and (current['status'] == 'awaiting-merchant' or
                              (not new_request and current['status'] != 'approved')):
            return previous_id, None
    if not can_present:
        return None, None
    rid = 'fee-wait-'+uuid4().hex
    path = _file(state,rid)
    destination = Path(output).resolve()
    body = {'approval':approval, 'message':'\n\n'.join(lines), 'output':str(destination),
            'outputSha256':file_sha(destination) if destination.exists() else None,
            'quote':origin,
            'quoteSha256':quote_digest,
            'expiresAt':int(time.time())+seconds,'mode':mode}
    if prior_approval:
        body['priorApprovalRef'] = prior_approval
    record = {'id':rid,'key':index.stem,'body':body,'status':'awaiting-merchant'}
    if mode == 'chat':
        record['workerPid'] = os.getpid()
    atomic_json(path,record)
    if replacing:
        # Retire the original issuing capability before publishing the new one.
        atomic_json(previous_path,{**previous,'status':'superseded','replacementRequestId':rid})
    proof = secrets.token_urlsafe(32)
    atomic_json(index,{'requestId':rid,'requestSha256':_digest(body),'decisionVerifier':sha256(proof.encode()).hexdigest()})
    if mode == 'page':
        try:
            worker = _start(state,rid,proof)
            if worker is not None:
                record['workerPid'] = worker.pid
                atomic_json(path,record)
        except (OSError, subprocess.SubprocessError):
            record['status'] = 'ui-unavailable'
            atomic_json(path,record)
    return rid, proof


def _advance(state, path, index, record, action=None, proof=None):
    from .fee_consent import _receipt_path, verified_receipt, budget_balance
    if record['status'] != 'awaiting-merchant':
        if record['status'] == 'approved':
            ledger = read_json(verified_receipt(record['body']['approval'],state))
            if ledger.get('waitId') != record['id'] or ledger.get('requestSha256') != _digest(record['body']):
                raise ValueError('批准记录与原确认单不一致')
            return {**_public(record), **budget_balance(record['body']['approval'],state)}
        return _public(record)
    pointer = read_json(index,{})
    _verify_binding(pointer,record,record['id'])
    if action is not None and not _valid_proof(pointer,proof):
        raise ValueError('请在本次费用确认窗口操作')
    body = record['body']
    approval = body['approval']
    receipt = _receipt_path(state,approval['approvalRef'])
    if receipt.exists():
        # Complete an interrupted local delivery of a decision the merchant already made.
        existing = read_json(verified_receipt(approval,state))
        if existing.get('waitId') != record['id'] or existing.get('requestSha256') != pointer['requestSha256']:
            raise ValueError('批准记录与原确认单不一致')
        action = 'approved'
    elif time.time() >= body['expiresAt']:
        action = 'expired'
    elif not action and record.get('workerPid') and process_alive(record['workerPid']) is False:
        action = 'interrupted'
    if action:
        if action == 'approved':
            destination = Path(body['output'])
            out_lock = safe_join(Path(state),'fee-output-locks/'+sha256(str(destination).encode()).hexdigest()+'.lock')
            with FileLock(out_lock):
                present = file_sha(destination) if destination.is_file() else None
                already_delivered = receipt.exists() and present and read_json(destination,{}) == approval
                if destination.resolve() != destination or (not already_delivered and present != body['outputSha256']):
                    action = 'output-changed'
                elif not receipt.exists() and body['quoteSha256'] and (
                        not Path(body['quote']).is_file() or file_sha(body['quote']) != body['quoteSha256']):
                    action = 'quote-changed'
                else:
                    if not receipt.exists():
                        ledger = {'approval':approval,'attempts':{}, 'waitId':record['id'],
                                  'requestSha256':pointer['requestSha256']}
                        if body.get('priorApprovalRef'):
                            ledger['priorApprovalRef'] = body['priorApprovalRef']
                        atomic_json(receipt,ledger)
                    atomic_json(destination,approval)
                    atomic_json(index,{**pointer,'approvalRef':approval['approvalRef']})
        record['status'] = action
        atomic_json(path,record)
    result = _public(record)
    if record['status'] == 'approved':
        result.update(budget_balance(approval,state))
    return result


def status(state, request_id):
    path, index = _source(state,request_id)
    with FileLock(index.with_suffix('.lock')):
        return _advance(state,path,index,read_json(path))


def _valid_proof(pointer, proof):
    return isinstance(proof,str) and hmac.compare_digest(
        sha256(proof.encode()).hexdigest(),str(pointer.get('decisionVerifier','')))


def finish(state, request_id, action, proof):
    if action not in ('approved','declined','expired','cancelled','ui-unavailable','interrupted','response-unverified'):
        raise ValueError('无效费用决定')
    path, index = _source(state,request_id)
    with FileLock(index.with_suffix('.lock')):
        return _advance(state,path,index,read_json(path),action,proof)


def serve(state, request_id, proof, *, opener=None):
    """Open one person-facing form. The browser-only capability never enters CLI output, logs or disk."""
    import webbrowser
    path, index = _source(state,request_id)
    with FileLock(path.with_suffix('.worker.lock'),timeout=0):
        with FileLock(index.with_suffix('.lock')):
            record = read_json(path)
            if _advance(state,path,index,record)['status'] != 'awaiting-merchant':
                return
            if record['body']['mode'] != 'page':
                return
            if not _valid_proof(read_json(index,{}),proof):
                raise ValueError('本地窗口与原确认单不符')
        capability = '/decision/'+secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        finished = threading.Event()
        unavailable = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(2)

            def log_message(self, *_):
                pass

            def send(self, code, content):
                body = content.encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type','text/html; charset=utf-8')
                self.send_header('Content-Length',str(len(body)))
                self.send_header('Cache-Control','no-store')
                self.send_header('Referrer-Policy','no-referrer')
                self.send_header('Content-Security-Policy',"default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
                self.send_header('X-Frame-Options','DENY')
                self.end_headers()
                self.wfile.write(body)

            def intended(self):
                return self.headers.get('Host') == host and hmac.compare_digest(self.path.encode(),capability.encode())

            def do_GET(self):
                if not self.intended():
                    return self.send(HTTPStatus.NOT_FOUND,'此链接无效。')
                paragraphs = ''.join('<p>'+escape(s)+'</p>' for s in record['body']['message'].split('\n\n'))
                self.send(200, '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
                          'content="width=device-width,initial-scale=1"><title>确认本次生图费用</title><main>'
                          '<h1>确认本次生图费用</h1>'+paragraphs+'<form method="post" action="'+capability+'">'
                          '<input type="hidden" name="csrf" value="'+csrf+'">'
                          '<button type="submit" name="decision" value="declined">暂不批准</button> '
                          '<button type="submit" name="decision" value="approved">批准本次费用</button></form></main></html>')

            def do_POST(self):
                if (not self.intended() or self.headers.get('Origin') != origin or
                        self.headers.get_content_type() != 'application/x-www-form-urlencoded'):
                    return self.send(403,'此请求无效。')
                try:
                    size = int(self.headers.get('Content-Length',0))
                    if not 0 < size <= 1024:
                        raise ValueError()
                    fields = parse_qs(self.rfile.read(size).decode(),strict_parsing=True)
                    if set(fields) != {'csrf','decision'} or any(len(v)!=1 for v in fields.values()):
                        raise ValueError()
                    decision = fields['decision'][0]
                    if not hmac.compare_digest(fields['csrf'][0],csrf) or decision not in ('approved','declined'):
                        raise ValueError()
                except (UnicodeError,ValueError,TypeError):
                    return self.send(403,'此请求无效。')
                try:
                    result = finish(state,request_id,decision,proof)
                except (OSError,ValueError,RuntimeError):
                    finished.set()
                    return self.send(409,'原确认记录有变化，请回到任务核对该单。')
                finished.set()
                self.send(200, {'approved':'本次费用已批准。','declined':'已记录暂不批准。'}.get(result['status'],'本次费用未获批准，请回原任务核对。'))

        with _LocalFeeServer(('127.0.0.1',0), Handler) as server:
            server.timeout = .25
            host = f'127.0.0.1:{server.server_port}'
            origin = 'http://'+host
            def open_browser():
                try:
                    if not (opener or webbrowser.open)(origin+capability):
                        unavailable.set()
                except Exception:
                    unavailable.set()
            threading.Thread(target=open_browser,daemon=True).start()
            while not finished.is_set() and time.time() < record['body']['expiresAt'] and not unavailable.is_set():
                if read_json(path,{}).get('status') == 'superseded':
                    break
                server.handle_request()
        if unavailable.is_set():
            finish(state,request_id,'ui-unavailable',proof)
        else:
            status(state,request_id)

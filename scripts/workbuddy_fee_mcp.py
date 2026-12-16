"""A merchant confirms the existing image quote through the connected host's MCP form."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import queue
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from heideng_merchant import VERSION, fee_consent, fee_wait
from heideng_merchant.safety import SafetyError
from heideng_merchant.state import installed_state
from heideng_merchant.workbuddy_fee_peer import trusted_launcher


VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
TOOL = {
    'name': 'confirm_image_fee',
    'description': '请商家在当前会话确认原任务的生图报价，返回原费用单。仅确认预算，不接收密钥。没有可信表单时仅可使用桌面原生窗口。',
    'inputSchema': {
        'type':'object', 'additionalProperties':False, 'required':['quote','output','max_requests'],
        'properties':{
            'quote':{'type':'string','description':'原任务报价 JSON 的本机绝对路径'},
            'output':{'type':'string','description':'原任务费用回执的本机绝对路径'},
            'max_requests':{'type':'integer','minimum':1},
            'units':{'type':'array','items':{'type':'string'},'minItems':1},
            'billing':{'type':'string','enum':['credits','requests','amount']},
            'currency':{'type':'string'}, 'max_amount':{'type':'number','exclusiveMinimum':0},
            'unit_price_upper_bound':{'type':'number','exclusiveMinimum':0}, 'price_evidence':{'type':'string'},
            'new_request':{'type':'boolean','description':'商家明确要求对原报价重新确认或追加额度'},
        }
    }
}


@dataclass
class PendingForm:
    caller: object
    request_id: str
    proof: str
    expires_at: int


def tool_result(call_id, receipt, *, failed=False):
    return {'jsonrpc':'2.0','id':call_id,'result':{
        'content':[{'type':'text','text':json.dumps(receipt, ensure_ascii=False)}], 'isError':failed}}


def error(call_id, code, message):
    return {'jsonrpc':'2.0','id':call_id,'error':{'code':code,'message':message}}


class FeeSession:
    def __init__(self, state, send, verify_host):
        self.state = state
        self.send = send
        self.version = None
        self.ready = False
        self.can_ask = False
        self.verify_host = verify_host
        self.host_verified = None
        self.pending = {}

    def open_form(self, caller, request_id, proof, summary, expires_at):
        form_id = 'fee-form-' + uuid4().hex
        self.pending[form_id] = PendingForm(caller,request_id,proof,expires_at)
        params = {
            'message':f'确认本次 LTS4AI 生图预算（确认单 {request_id}）\n\n{summary}',
            'requestedSchema':{'type':'object','properties':{
                'approve':{'type':'boolean','title':'我同意本次范围和费用上限'}}, 'required':['approve']}
        }
        if self.version == '2025-11-25':
            params['mode'] = 'form'
        self.send({'jsonrpc':'2.0','id':form_id,'method':'elicitation/create','params':params})

    def decide(self, form_id, decision):
        form = self.pending.pop(form_id)
        try:
            receipt = fee_wait.finish(self.state,form.request_id,decision,form.proof)
        except (OSError,ValueError,KeyError,SafetyError):
            return tool_result(form.caller,{'status':'needs-reconciliation','requestId':form.request_id,
                'businessExecuted':False,'nextAction':'请核对原确认单。'},failed=True)
        return tool_result(form.caller, receipt)

    def reply_to_form(self, message):
        answer = message.get('result')
        decision = 'response-unverified'
        if 'error' not in message and isinstance(answer,dict):
            action = answer.get('action')
            if action == 'accept' and isinstance(answer.get('content'),dict):
                value = answer['content'].get('approve')
                if type(value) is bool and set(answer['content']) == {'approve'}:
                    decision = 'approved' if value else 'declined'
            elif action in ('decline','cancel'):
                decision = 'declined' if action == 'decline' else 'cancelled'
        return self.decide(message['id'],decision)

    def confirm(self, call_id, args):
        schema = TOOL['inputSchema']
        if (not isinstance(args,dict) or not set(schema['required']) <= args.keys() <= schema['properties'].keys()
                or type(args['max_requests']) is not int or args['max_requests'] < 1
                or type(args.get('new_request',False)) is not bool):
            return error(call_id,-32602,'Invalid fee arguments')
        if any(not isinstance(args[k],str) or not Path(args[k]).is_absolute() for k in ('quote','output')):
            return error(call_id,-32602,'请指定原报价与本次费用回执的绝对路径')
        quote, output = (Path(args[k]).resolve() for k in ('quote','output'))
        billing = args.get('billing','requests')
        if (quote == output or not output.is_relative_to(quote.parent)
                or billing not in ('requests','credits','amount')):
            return error(call_id,-32602,'报价文件、回执路径或计费方式无效')
        if output.exists():
            existing = json.loads(output.read_bytes())
            if not isinstance(existing, dict):
                raise ValueError('已有文件并非原费用回执')
            fee_consent.verified_receipt(existing,self.state)
        data = quote.read_bytes()
        price = (dict(currency=args.get('currency'),maxAmount=args.get('max_amount'),
                      unitPriceUpperBound=args.get('unit_price_upper_bound'),priceEvidence=args.get('price_evidence'))
                 if billing == 'amount' else None)
        def present(request_id, proof, summary, expires_at):
            self.open_form(call_id,request_id,proof,summary,expires_at)
        if self.can_ask and self.host_verified is None:
            self.host_verified = self.verify_host() is True
        result = fee_consent.confirm_fee(json.loads(data.decode('utf-8-sig')),self.state,output,
            max_requests=args['max_requests'], billing=billing, price=price, selected_units=args.get('units'),
            new_request=args.get('new_request',False),quote_path=quote, quote_digest=sha256(data).hexdigest(),
            mode='chat',present_chat=present if self.can_ask and self.host_verified else None)
        if any(form.caller == call_id for form in self.pending.values()):
            return None
        if 'units' in result:
            result = {'status':'approved','approvalRef':result['approvalRef'],'output':str(output),
                      **fee_consent.budget_balance(result,self.state),'businessExecuted':False}
        if result.get('status') == 'chat-unavailable':
            result['reason'] = 'registered-host-unverified' if self.can_ask else 'host-form-unavailable'
        return tool_result(call_id,result)

    def handle(self, message):
        if not isinstance(message,dict) or message.get('jsonrpc') != '2.0':
            return error(None,-32600,'Invalid request')
        call_id = message.get('id')
        if 'id' in message and type(call_id) not in (str,int):
            return error(None,-32600,'Invalid id')
        method = message.get('method')
        params = message.get('params',{})
        if not isinstance(params,dict):
            return error(call_id,-32602,'Invalid params')
        if method is None:
            return self.reply_to_form(message) if call_id in self.pending else None
        if call_id is None:
            if method == 'notifications/initialized' and self.version:
                self.ready = True
            if method == 'notifications/cancelled':
                for form_id, form in list(self.pending.items()):
                    if form.caller == params.get('requestId'):
                        self.decide(form_id,'cancelled')
            return None
        if method == 'initialize' and not self.version:
            requested = params.get('protocolVersion')
            caps = params.get('capabilities',{})
            if not isinstance(requested,str) or not isinstance(caps,dict):
                return error(call_id,-32602,'Invalid initialize')
            self.version = requested if requested in VERSIONS else VERSIONS[0]
            elicitation = caps.get('elicitation')
            self.can_ask = (self.version in VERSIONS[:2] and isinstance(elicitation,dict) and
                            (not elicitation or isinstance(elicitation.get('form'),dict)))
            result = {'protocolVersion':self.version,'capabilities':{'tools':{}},
                      'serverInfo':{'name':'heideng-fee','version':VERSION}}
        elif method == 'ping':
            result = {}
        elif not self.ready:
            return error(call_id,-32002,'MCP session is not initialized')
        elif method == 'tools/list':
            result = {'tools':[TOOL]}
        elif method == 'tools/call' and params.get('name') == TOOL['name']:
            if any(form.caller == call_id for form in self.pending.values()):
                return error(call_id,-32600,'Duplicate active request')
            return self.confirm(call_id,params.get('arguments'))
        else:
            return error(call_id,-32601,'Method not found')
        return {'jsonrpc':'2.0','id':call_id,'result':result}


def serve(source, destination, state, *, verify_host):
    def send(message):
        destination.write(json.dumps(message,ensure_ascii=False,allow_nan=False)+'\n')
        destination.flush()
    session = FeeSession(state,send,verify_host)
    incoming = queue.Queue()
    def read():
        try:
            for line in source:
                incoming.put(line)
        finally:
            incoming.put(None)
    threading.Thread(target=read,daemon=True).start()
    try:
        while True:
            now = time.time()
            for form_id, form in list(session.pending.items()):
                if form.expires_at <= now:
                    send(session.decide(form_id,'cancelled'))  # The ledger records expiry under its original lock.
            ends = [form.expires_at for form in session.pending.values()]
            try:
                line = incoming.get(timeout=max(0,min(ends)-time.time()) if ends else None)
            except queue.Empty:
                continue
            if line is None:
                break
            try:
                request = json.loads(line)
            except ValueError:
                send(error(None,-32700,'Parse error'))
                continue
            try:
                reply = session.handle(request)
            except (ValueError,TypeError,KeyError,OSError,SafetyError):
                call_id = request.get('id') if isinstance(request,dict) else None
                reply = tool_result(call_id,{'status':'needs-reconciliation','businessExecuted':False,
                                      'nextAction':'请核对原任务报价、确认单、回执位置及预算范围。'},failed=True)
            if reply is not None:
                send(reply)
    finally:
        for form_id in list(session.pending):
            session.decide(form_id,'interrupted')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state',type=Path,default=None)
    args = parser.parse_args()
    if args.state is not None and not args.state.is_absolute():
        parser.error('--state needs an absolute state directory')
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    state = args.state or installed_state(ROOT)
    serve(sys.stdin,sys.stdout,state,verify_host=lambda:trusted_launcher(ROOT,state))

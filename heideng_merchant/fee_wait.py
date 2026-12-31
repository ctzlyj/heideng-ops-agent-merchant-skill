"""Short-lived local fee decisions. A polling client can observe, never approve."""
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from uuid import uuid4

from .safety import atomic_json, file_sha, read_json, safe_join
from .state import FileLock, process_alive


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
    for name in ('presentation','diagnostic','consentSource'):
        if name in record:reply[name]=record[name]
    grant=record['body']['approval']
    if grant.get('currency')=='CNY':
        reply.update(currency='CNY',estimatedAmount=grant.get('estimatedAmount'),maxAmount=grant['maxAmount'],actualAmount=None)
    if record['body'].get('priorApprovalRef'):
        reply['priorApprovalRef'] = record['body']['priorApprovalRef']
    if record['status'] == 'approved':
        reply.update(approvalRef=record['body']['approval']['approvalRef'],output=record['body']['output'])
    elif record['status'] == 'awaiting-merchant':
        chat = record['body']['mode'] == 'chat'
        instruction = ('请在原 WorkBuddy 会话的费用卡片核对。' if chat else
                       '已请求桌面原生弹窗，尚未确认是否可见。请商家本人在桌面核对。')
        reply.update(inputSurface='chat-form' if chat else 'native-window',
                     nextAction=instruction+'按原 requestId 查结果，不得另开网页、代点或重复申请。', pollAfterSeconds=2)
    elif record['status'] == 'response-unverified':
        reply['nextAction'] = '商家的费用决定无法核实，本次尚未批准。先核对原费用单。'
    elif record['status'] == 'superseded':
        reply.update(nextAction='旧确认单已作废，请核对接替它的确认单。',
                     replacementRequestId=record['replacementRequestId'])
    elif record['status'] in ('ui-unavailable','interrupted','expired','cancelled'):
        reply['nextAction'] = '原单未批准，暂停付费操作。禁止网页确认或代签。商家明确要求重开时才可用原报价 --new-request。'
    elif record['status'] in ('quote-changed','output-changed'):
        reply['nextAction'] = '原报价或交付路径已变化；请核对原任务、现有批准记录与当前报价。'
    return reply


def _verify_binding(index, record, request_id):
    if (index.get('requestId') != request_id or record.get('id') != request_id or
            not hmac.compare_digest(str(index.get('requestSha256','')), _digest(record['body']))):
        raise ValueError('费用确认范围或原任务已变化，请核对原报价')


_FOREGROUND = object()


def _start(state, request_id, proof):
    worker = Path(__file__).resolve().parents[1]/'scripts/fee_wait_worker.py'
    args = [sys.executable,'-I','-B',str(worker),'--state',str(Path(state).resolve()),'--request-id',request_id]
    # Pass only the desktop session environment. The proof travels through private stdin.
    names = {'SYSTEMROOT','WINDIR','TEMP','TMP','TMPDIR','PATH','PATHEXT','HOME','USERPROFILE','APPDATA','LOCALAPPDATA',
             'PROGRAMFILES','PROGRAMFILES(X86)','DISPLAY','WAYLAND_DISPLAY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS',
             'LANG','LC_ALL','SYSTEMDRIVE'}
    environment = {k:v for k,v in os.environ.items() if k.upper() in names}
    config = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  env=environment, cwd=worker.parent, close_fds=True)
    if os.name != 'nt':
        child = subprocess.Popen(args,**config,start_new_session=True)
    else:
        from .safety import windows_no_window_flags
        # Keep CREATE_NO_WINDOW + CREATE_NEW_PROCESS_GROUP + CREATE_BREAKAWAY_FROM_JOB without DETACHED_PROCESS
        # and without SW_HIDE so no console/Terminal spawns while the native fee dialog still displays normally.
        flags = windows_no_window_flags(detached_group=True, breakaway=True)
        try:
            child = subprocess.Popen(args,**config,creationflags=flags)
        except OSError as exc:
            if getattr(exc,'winerror',None) != 5:
                raise
            # A worker in the original host job dies when its owner returns.
            # Carry the same proof into the foreground after the decision lock is released.
            return _FOREGROUND
    # Only the child receives the one-use issuing capability, even if the CLI is interrupted.
    with child.stdin:
        child.stdin.write(proof.encode('ascii')+b'\n')
    return child


def begin_locked(state, index, approval, lines, quote_path, quote_digest, output, *, mode, new_request, seconds,
                 prior_approval=None, can_present=True, case_ref=None, grant_task=False, task_budget_cny=None):
    """Caller holds the existing per-quote/terms lock through record creation and one worker launch."""
    foreground=mode=='foreground'
    if foreground:mode='desktop'
    if mode not in ('desktop','native','chat') or type(seconds) is not int or not 1 <= seconds <= 900:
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
        # Only migrate an undecided legacy request for the exact same frozen quote.
        replacing = (previous['body']['mode'] == 'page'
                     and origin is not None and quote_digest is not None
                     and (previous['body']['quote'], previous['body']['quoteSha256']) == (origin, quote_digest)
                     and current['status'] in ('awaiting-merchant','ui-unavailable','interrupted','expired','superseded'))
        if not replacing and (current['status'] == 'awaiting-merchant' or
                              (not new_request and current['status'] != 'approved')):
            return previous_id, None
    if not can_present:
        return None, None
    safe_join(Path(state).resolve(), 'fee-waits').mkdir(exist_ok=True)
    rid = 'fee-wait-'+uuid4().hex
    path = _file(state,rid)
    destination = Path(output).resolve()
    now = time.time()
    body = {'approval':approval, 'message':'\n\n'.join(lines), 'output':str(destination),
            'outputSha256':file_sha(destination) if destination.exists() else None,
            'quote':origin,
            'quoteSha256':quote_digest,
            'expiresAt':int(now)+seconds,'mode':mode}
    if prior_approval:
        body['priorApprovalRef'] = prior_approval
    if case_ref:
        body['caseRef'] = case_ref
    if grant_task:
        body['grantTask'] = True
    if task_budget_cny is not None:
        body['taskBudgetCny'] = str(task_budget_cny)
    record = {'id':rid,'key':index.stem,'body':body,'status':'awaiting-merchant','createdAt':now}
    if new_request:
        record['newRequest'] = True
    if mode in ('chat', 'native'):
        record['workerPid'] = os.getpid()
    atomic_json(path,record)
    if replacing:
        # Retire the original issuing capability before publishing the new one.
        atomic_json(previous_path,{**previous,'status':'superseded','replacementRequestId':rid})
    proof = secrets.token_urlsafe(32)
    atomic_json(index,{'requestId':rid,'requestSha256':_digest(body),'decisionVerifier':sha256(proof.encode()).hexdigest()})
    if mode == 'desktop':
        try:
            worker = _FOREGROUND if foreground else _start(state,rid,proof)
            if worker is _FOREGROUND:
                record.update(workerPid=os.getpid(),presentation='foreground',
                              diagnostic='requested-foreground' if foreground else 'breakaway-denied')
                atomic_json(path,record)
            elif worker is not None:
                record.update(workerPid=worker.pid,presentation='worker')
                atomic_json(path,record)
        except (OSError, subprocess.SubprocessError):
            record.update(status='ui-unavailable',diagnostic='worker-launch-failed')
            atomic_json(path,record)
    return rid, proof


def _advance(state, path, index, record, action=None, proof=None, ledger_meta=None):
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
    elif body['mode'] == 'page':
        # Never accept a fresh browser decision, even with an old worker's proof.
        # An approval already committed to the original ledger is recovered above.
        action = 'ui-unavailable'
    elif time.time() >= body['expiresAt']:
        action = 'expired'
    elif not action and record.get('workerPid') and process_alive(record['workerPid']) is False:
        action = 'interrupted'
        record['diagnostic']='owner-exited-before-decision'
    if action:
        if action=='ui-unavailable':record['diagnostic']='native-window-unavailable'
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
                        if isinstance(ledger_meta, dict):
                            for mk, mv in ledger_meta.items():
                                if mk not in ('approval', 'attempts', 'waitId', 'requestSha256'):
                                    ledger[mk] = mv
                        atomic_json(receipt,ledger)
                    atomic_json(destination,approval)
                    atomic_json(index,{**pointer,'approvalRef':approval['approvalRef']})
                    if isinstance(ledger_meta, dict) and ledger_meta.get('consentSource'):
                        record['consentSource'] = ledger_meta['consentSource']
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


def finish(state, request_id, action, proof, *, ledger_meta=None):
    if action not in ('approved','declined','expired','cancelled','ui-unavailable','interrupted','response-unverified'):
        raise ValueError('无效费用决定')
    path, index = _source(state,request_id)
    with FileLock(index.with_suffix('.lock')):
        return _advance(state,path,index,read_json(path),action,proof,ledger_meta=ledger_meta)


def _native_action(decision):
    from .fee_consent import _parse_native_decision
    return _parse_native_decision(decision)[0]


def serve(state, request_id, proof):
    from . import fee_consent
    from .media_catalog import money
    path, index = _source(state, request_id)
    with FileLock(path.with_suffix('.worker.lock'), timeout=0):
        with FileLock(index.with_suffix('.lock')):
            record = read_json(path, {})
            pointer = read_json(index, {})
            _verify_binding(pointer, record, request_id)
            body = record['body']
            if body.get('mode') != 'desktop':
                raise ValueError('仅异步桌面模式由后台确认进程处理')
            if not _valid_proof(pointer, proof):
                raise ValueError('请在本次费用确认窗口操作')
            if _advance(state, path, index, record)['status'] != 'awaiting-merchant':
                return
            message, expires_at = body['message'], body['expiresAt']
            approval = body['approval']
            scope = approval.get('scope') or {}
            case_ref = body.get('caseRef')
            grant_task = bool(body.get('grantTask'))
            task_budget_cny = body.get('taskBudgetCny')
            created_at = record.get('createdAt')
            new_request = bool(record.get('newRequest'))
            quote_key = record.get('key')
            required_amount = money(approval['maxAmount'])
        # Serialize all native dialogs in this state root so a single task never stacks
        # multiple popups on screen, and re-check grants/declines right after acquiring the lock.
        dialog_timeout = max(1.0, float(expires_at) - time.time())
        with FileLock(safe_join(Path(state), 'fee-dialog.lock'), timeout=dialog_timeout):
            if time.time() >= expires_at:
                return finish(state, request_id, 'expired', proof)
            if fee_consent._was_burst_declined(state, case_ref=case_ref, scope=scope,
                                               created_at=created_at, new_request=new_request):
                return finish(state, request_id, 'declined', proof)
            if not scope.get('possibleDuplicateCharge'):
                auto_hit = (
                    fee_consent._try_consume_task_grant(
                        state, case_ref=case_ref, scope=scope, approval_ref=approval['approvalRef'],
                        amount=required_amount, quote_key=quote_key,
                    )
                    or fee_consent._try_consume_small_amount(
                        state, approval['approvalRef'], required_amount, quote_key=quote_key,
                    )
                )
                if auto_hit:
                    return finish(state, request_id, 'approved', proof, ledger_meta=auto_hit)
            remember_opt, task_opt, task_cap = fee_consent._dialog_options_for(
                state, approval, case_ref=case_ref, grant_task=grant_task,
                task_budget_cny=task_budget_cny, exclude_wait_id=request_id,
            )
            try:
                decision = fee_consent._invoke_ask_merchant(
                    message, expires_at=expires_at,
                    remember_option=remember_opt, task_option=task_opt,
                )
            except Exception:
                # A GUI toolkit failure must never authorize work or open another surface.
                action, opts = 'ui-unavailable', {}
            else:
                action, opts = fee_consent._parse_native_decision(decision)
            result = finish(state, request_id, action, proof)
            if result['status'] == 'approved':
                if opts.get('rememberSmallAmount'):
                    fee_consent._save_small_amount_preference(
                        state, initial_approval_ref=approval['approvalRef'],
                        initial_amount=required_amount, quote_key=quote_key,
                    )
                if opts.get('coverTask') or grant_task or task_budget_cny is not None:
                    fee_consent._save_task_grant(
                        state, case_ref=case_ref, scope=scope,
                        max_amount=task_cap or max(fee_consent.TASK_GRANT_DEFAULT_CNY, required_amount),
                        source='native-dialog', initial_approval_ref=approval['approvalRef'],
                        initial_amount=required_amount, quote_key=quote_key,
                    )
            elif result['status'] == 'declined':
                fee_consent._record_burst_decline(state, case_ref=case_ref, scope=scope)
            return result

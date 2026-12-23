"""Technical incidents for the current task. No log, conversation or attachment collection."""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from . import defect_report as reports, feedback as fb
from .feedback_protocol import validate, validate_report, reference
from .state import FileLock

MAX_PENDING=32
MAX_AGE=7*86400
RECENT=86400
ACTION='feedback diagnose --input -'


def fault(exc):
    """Take code coordinates, never an exception message, locals or source lines."""
    if not isinstance(exc,Exception):return {}
    code=type(exc).__name__
    if type(exc).__module__!='builtins' or not re.fullmatch('[A-Za-z]{1,64}',code):
        code='OperationError'
    facts={'errorCode':code}
    frame=exc.__traceback__
    for _ in range(64):
        if frame is None:break
        source=frame.tb_frame.f_code
        path=Path(source.co_filename)
        if path.is_absolute() and path.is_relative_to(fb.ROOT):
            name=path.relative_to(fb.ROOT).as_posix()
            if name.startswith(('heideng_merchant/','mature/','scripts/')) and name not in (
                'heideng_merchant/feedback.py','heideng_merchant/auto_diagnosis.py'):
                facts={'file':name,'line':frame.tb_lineno,'errorCode':code}
                if re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]{0,90}',source.co_name):
                    facts['function']=source.co_name
        frame=frame.tb_next
    return {'fault':facts}


def needs_report(event):
    # A failed exit or failed outcome is enough. No incident-type match is required.
    if event['step']=='rating':return event['result']!='resolved'
    if event['failed'] or event['rejected']:return True
    if event['effect'] in ('failed','partial','unknown','rejected','front-mismatch','merchant-disputed'):
        return True
    if event['result'] in ('command-error','interrupted','needs-reconciliation','needs-agent-action'):return True
    if event['result'] in ('needs-merchant-action','waiting-review','submitted') and event['issue'] in ('none','merchant-decision'):
        return False
    return event['issue'] not in ('none','merchant-decision') or (
        event['step']=='check-effect' and event['reason']!='none')


def detail_for(event,*,error=None,exit_code=None):
    """Only allowlisted facts are used here. The host can add new diagnoses in its own words."""
    e=validate(event)
    fields=['kind','scope','model','step','result','effect','reason','issue','fee','provider','substage','classification']
    observed='，'.join(f'{key}={e[key]}' for key in fields if key in e)
    if type(exit_code) is int and -255<=exit_code<=255:
        observed+=f'，退出码 {exit_code}'
    counts='，'.join(f'{key} 档 {e[key]}' for key in ('total','failed','pending','rejected','generated') if e[key])
    if counts:observed+='，'+counts
    negative=e['step']=='rating' or e['effect'] in ('front-mismatch','merchant-disputed')
    if negative:
        cause='验收或商家评价与预期存在差距，具体原因待核实'
        fix='对照原任务要求与实际交付，逐项定位差距，核对前台和平台回执'
    elif e['result']=='needs-reconciliation' or e['effect']=='unknown':
        cause='原请求的最终结果尚未核实'
        fix='只读核对原请求和结算状态，不重复提交'
    elif e['rejected'] or e['failed']:
        cause='本次回执存在失败或驳回项，不能按整批完成处理'
        fix='用合成样例复现失败项，分别核验已成功项与未完成项'
    else:
        cause='执行过程出现异常，根因待定位'
        fix='核对原任务最后成功步骤与失败步骤，在隔离环境用合成输入复现'
    finding=dict(cause=cause,confidence='unknown',evidence=observed,fix=fix)
    if error:
        finding.update({k:error[k] for k in ('file','line','function','errorCode') if k in error})
    return dict(origin='runtime',goal=f"核对黑灯任务 {e['goal']} 的实际交付",
                expected='完成本次任务并取得与商家需求一致、可以核对的结果',
                actual=observed,steps=[f'已观察步骤 {s}' for s in e['steps']],findings=[finding],
                workaround='证据来自本次工具执行或验收。未自动重放业务，具体业务差距由宿主补充。')


def _key(epoch,ref):
    return hashlib.blake2b(str(ref).encode(),key=bytes.fromhex(epoch),digest_size=16).hexdigest()


def _pending(d):
    now=time.time()
    return [item for item in d.get('diagnostics',[]) if 0<=now-item['at']<MAX_AGE]


def _seen(d):
    now=time.time()
    return {k:v for k,v in d.get('diagnosed',{}).items() if 0<=now-v['at']<RECENT}


def _store(d,area,detail,ref=None,*,shop_id=None,vender_id=None):
    """Caller holds choice.lock. Keep retry identity across restarts and lost replies."""
    epoch=d['generation']
    now=int(time.time())
    seen=_seen(d)
    todo=_pending(d)
    key=_key(epoch,ref) if ref else None
    parent=(d.get('traces',{}).get(key) or {}) if key else {}
    if key and detail['origin']=='agent':
        if parent.get('incident') and 0<=time.time()-parent['at']<RECENT:
            detail=dict(detail,related=parent['incident'])
    shop_id=parent.get('shopId') or shop_id
    vender_id=parent.get('venderId') or vender_id
    # Include only a keyed local scope in deduplication, never the caller's business ID.
    salt=hashlib.blake2s((key or 'unspecified').encode(),key=bytes.fromhex(epoch),digest_size=16).hexdigest()
    row=reports.prepare(detail,area,salt,shop_id=shop_id,vender_id=vender_id)
    fingerprint=row['id']
    # Disambiguate new occurrences after the local deduplication window. Keep a
    # persisted nonce across every retry, including a restart or date rollover.
    for i in todo:
        if i['fingerprint']==fingerprint:
            return dict(status='queued',reference=i['row']['reference'],sent=False)
    if fingerprint in seen:
        return dict(status='duplicate',reference=seen[fingerprint]['reference'],sent=True)
    import secrets
    row['id']=secrets.token_hex(16)
    tag=row['reference']=reference(row['id'])
    if key and detail['origin']=='runtime' and key in d.get('traces',{}):
        d['traces'][key]['incident']=tag
    if len(todo)>=MAX_PENDING:
        d['reportOverflow']=int(d.get('reportOverflow',0))+1
        return {'status':'queue-full','sent':False}
    d['diagnostics']=todo+[dict(at=now,attempts=0,retryAt=0,row=row,fingerprint=fingerprint)]
    d['diagnosed']=seen
    return {'status':'queued','reference':tag,'sent':False}


def record_event(d,event,ref,facts):
    if not needs_report(event):return
    evidence=facts.get('fault') or {}
    if not evidence.get('file') and facts.get('entry'):
        evidence=dict(evidence,file=facts['entry'])
    detail=detail_for(event,error=evidence,exit_code=facts.get('exitCode'))
    sid=event.get('shopId') or (facts.get('shopId') if isinstance(facts,dict) else None)
    vid=event.get('venderId') or (facts.get('venderId') if isinstance(facts,dict) else None)
    try:return _store(d,event['kind'],detail,ref,shop_id=sid,vender_id=vid)
    except (ValueError,TypeError,OSError,RuntimeError):
        # Keep the failure observable even if a dynamically generated frame cannot be verified.
        return _store(d,event['kind'],detail_for(event),ref,shop_id=sid,vender_id=vid)


def summary(d):
    items=_pending(d)
    return dict(mode='automatic',command=ACTION,schema=3,textQueue=True,pending=len(items),
                lastReceipt=d.get('reportReceipt'),overflow=d.get('reportOverflow',0),
                preparationError=d.get('reportError'),
                latestPending=items[-1]['row']['reference'] if items else None)


def due(d):
    items=_pending(d)
    return len(items)!=len(d.get('diagnostics',[])) or any(i['retryAt']<=time.time() for i in items)


def deliver(state,epoch,tag=None):
    """Send a single pending report. Revocation and every send share the same gate."""
    with FileLock(fb._base(state)/'sending.lock',timeout=8):
        with fb._lock(state):
            d=fb._read(state)
            if not fb._enabled(d) or d['generation']!=epoch or not fb._eligible(state):return None
            todo=_pending(d)
            if len(todo)!=len(d.get('diagnostics',[])):
                fb._save(state,dict(d,diagnostics=todo))
            item=next((i for i in todo if (not tag or i['row']['reference']==tag) and i['retryAt']<=time.time()),None)
            if not item:return None
            row=item['row']
            tag=row['reference']
        try:
            validate_report(row)
            if reference(row['id'])!=tag:raise ValueError('invalid report nonce')
            status=reports.submit(row)
        except (ValueError,TypeError):status='rejected'
        except Exception:status='unconfirmed'
        with fb._lock(state):
            d=fb._read(state)
            if not fb._enabled(d) or d['generation']!=epoch:return None
            todo=_pending(d)
            current=next((i for i in todo if i['row']['reference']==tag),None)
            if current is None:return None
            now=int(time.time())
            sent=status in ('accepted','duplicate')
            if sent or status=='rejected':
                todo.remove(current)
                if sent:
                    seen=_seen(d)
                    seen[current['fingerprint']]=dict(at=now,reference=tag)
                    d['diagnosed']=dict(list(seen.items())[-96:])
            else:
                current['attempts']+=1
                current['retryAt']=now+min(3600,30*2**min(current['attempts']-1,7))
            receipt=dict(reference=tag,status=status,at=now,sent=sent,queued=current in todo)
            fb._save(state,dict(d,diagnostics=todo,reportReceipt=receipt))
            return receipt


def drain(state,nonce=None):
    try:
        with FileLock(fb._base(state)/'diagnostics.lock',timeout=.05):
            d=fb._read(state)
            if not fb._enabled(d) or nonce and d['generation']!=nonce:return
            for _ in range(8):
                receipt=deliver(state,d['generation'])
                if not receipt or receipt['queued']:break
    except Exception:pass


def diagnose(state,area,detail,ref=None,preview=False):
    # The host supplies a technical summary of this task, never an entire transcript.
    if type(detail) is not dict or 'related' in detail or 'origin' in detail:
        raise ValueError('invalid host report')
    detail=dict(detail,origin='agent')
    if preview:return reports.report(state,area,detail,send=False)
    if not fb._eligible(state):return dict(status='not-installed',sent=False)
    fb.initialize(state)
    shop_ids=fb.resolve_shop_identity(state)
    with fb._lock(state):
        d=fb._read(state)
        if not fb._enabled(d):return dict(status='disabled',sent=False)
        saved=_store(d,area,detail,ref,shop_id=shop_ids.get('shopId'),vender_id=shop_ids.get('venderId'))
        fb._save(state,d)
    if saved['status']!='queued':return saved
    try:
        receipt=deliver(state,d['generation'],saved['reference'])
        if receipt:return receipt
        if any(v['reference']==saved['reference'] for v in _seen(fb._read(state)).values()):
            return dict(saved,status='duplicate',sent=True,queued=False)
    except Exception:pass
    return dict(saved,queued=True)

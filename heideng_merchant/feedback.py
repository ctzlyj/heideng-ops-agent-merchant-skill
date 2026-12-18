"""Opt-in task feedback and a separate, empty installation count request."""
from __future__ import annotations
import contextvars, http.client, json, os, re, secrets, subprocess, sys, time
from pathlib import Path
from . import VERSION
from .feedback_protocol import KINDS, RESULTS, RATINGS, validate, duration, volume
from .safety import atomic_json, read_json, is_linked
from .state import FileLock

ROOT=Path(__file__).resolve().parents[1]
HOST='image.ctzlyj.com'
PATH='/heideng-feedback/v1/events'
CONSENT=1
TTL=7*86400
_ACTIVE=contextvars.ContextVar('feedback',default=None)
NOTICE="""是否自愿参加黑灯任务反馈计划？默认不参加，拒绝不影响使用或自动更新。

同意后，仅对今后通过黑灯执行的任务，自动发送版本、系统类型、操作与步骤类别、耗时及数量区间、审核和异常分类、费用状态及主动评价。黑灯维护者及其维护助手用于每天排查问题、测试和改进版本。
不发送聊天、账号、店铺或商品标识、订单、图片、路径、密钥及错误原文。

通过 HTTPS 发送到黑灯在腾讯云北京的专用服务（image.ctzlyj.com）。每条使用随机去重号，无固定设备标识。服务端保存约14天，离线待发最多7天。可随时说“关闭黑灯任务反馈”停止后续发送并清空待发，已发送记录到期清理。"""

def _base(state):
    root=Path(state)/'feedback'
    if is_linked(root):raise ValueError('unsafe feedback directory')
    root.mkdir(exist_ok=True,parents=True)
    return root

def _lock(state,wait=5):
    return FileLock(_base(state)/'choice.lock',timeout=wait)

def _read(state):
    data=read_json(_base(state)/'choice.json',{})
    if not isinstance(data,dict):raise ValueError('invalid local preference')
    if data.get('policy')!=CONSENT:return {}
    return data

def _save(state,data):
    atomic_json(_base(state)/'choice.json',dict(data,policy=CONSENT))

def _enabled(d):
    return d.get('choice')=='yes' and bool(re.fullmatch('[a-f0-9]{32}',str(d.get('generation',''))))

def _eligible(state,root=ROOT):
    reg=read_json(Path(state)/'updates/settings.json',{})
    from .hosts import SIGNED_HOSTS
    return reg.get('host') in SIGNED_HOSTS and reg.get('target')==str(root)

def _queue(d):
    now=time.time()
    return [p for p in d.get('items',[]) if 0<=now-p['at']<TTL and validate(p['event'])] if _enabled(d) else []

def pending(state):
    return [r['event'] for r in _queue(_read(state))]

def status(state):
    d=_read(state)
    return {'enabled':_enabled(d),'choice':d.get('choice','not-offered'),'queued':len(_queue(d)),
            'lastSend':d.get('lastSend','none'),'policy':CONSENT,'notice':NOTICE}

def disable(state):
    with _lock(state,10):
        _save(state,{'choice':'no'})
    # Do not race a previously authorized in-flight transmission. No new send
    # can start between our revocation and the worker's generation check.
    try:
        with FileLock(_base(state)/'sending.lock',timeout=8):pass
    except Exception:
        return {'enabled':False,'queued':0,'status':'disabled-inflight-may-finish'}
    return {'enabled':False,'queued':0,'status':'disabled'}

def ask():
    if os.name=='nt':
        import ctypes
        # Yes / No / Cancel. No is the default; closing never grants consent.
        return ctypes.windll.user32.MessageBoxW(None,NOTICE,'黑灯 · 自愿任务反馈',0x03|0x100|0x40|0x10000)==6
    if sys.platform=='darwin':
        code='on run argv\nset r to display dialog (item 1 of argv) with title "黑灯 · 自愿任务反馈" buttons {"不参加", "同意反馈"} default button "不参加" cancel button "不参加"\nreturn button returned of r\nend run'
        result=subprocess.run(['/usr/bin/osascript','-e',code,NOTICE],capture_output=True,timeout=300)
        return result.returncode==0 and result.stdout.decode('utf8').strip()=='同意反馈'
    return False

def launch(state,action,nonce,root=ROOT):
    flags={'creationflags':subprocess.CREATE_NO_WINDOW|0x00000008} if os.name=='nt' else {'start_new_session':True}
    from .safety import clean_environment
    env=clean_environment(Path(state)/'runtime-home')
    subprocess.Popen([sys.executable,'-I','-B',str(root/'scripts/feedback_worker.py'),str(Path(state).resolve()),action,nonce],
                     cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**flags)
    return True

def installation_status(state):
    """An installation may read a preference but must never create one."""
    try:
        return 'enabled' if _enabled(_read(state)) else 'off'
    except (OSError, ValueError, RuntimeError):
        return 'off'

def report_install(state):
    """A single empty POST. No event ID, version, queue or retry on uncertainty."""
    try:
        with _lock(state, .2):
            previous=read_json(Path(state)/'feedback/choice.json',{})
            if previous and not (_enabled(previous) and previous.get('policy')==CONSENT):
                return 'off'
            conn=http.client.HTTPSConnection(HOST,timeout=2)
            try:
                conn.request('POST','/heideng-feedback/v1/installed',body=b'')
                response=conn.getresponse()
                if response.status==201 and json.loads(response.read(100))=={'schema':1,'ok':True}:
                    return 'counted'
            finally:conn.close()
    except Exception:pass
    return 'unconfirmed'

def offer(state,*,manual=False):
    if not manual:return installation_status(state)
    if not _eligible(state):return 'not-applicable'
    with _lock(state):
        d=_read(state)
        if _enabled(d):return 'enabled'
        if d.get('manual') is True and d.get('choice')=='pending' and time.time()-d.get('asked',0)<600:return 'pending'
        nonce=secrets.token_hex(16)
        _save(state,{'choice':'pending','manual':True,'nonce':nonce,'asked':time.time()})
        try:
            if launch(state,'dialog',nonce):return 'pending'
        except Exception:pass
        _save(state,{'choice':'unavailable'})
        return 'unavailable'

def dialog(state,nonce):
    def live(d):
        return d.get('manual') is True and d.get('choice')=='pending' and nonce==d.get('nonce') and 0<=time.time()-d['asked']<600
    with _lock(state):
        d=_read(state)
        if not live(d) or d.get('displayed') or not _eligible(state):return
        _save(state,dict(d,displayed=True))
    try:accepted=ask() is True
    except Exception:accepted=False
    with _lock(state):
        if not live(_read(state)):return
        _save(state,{'choice':'yes','generation':secrets.token_hex(16),'agreed':int(time.time())} if accepted else {'choice':'no'})

def post(row):
    conn=http.client.HTTPSConnection(HOST,timeout=3)
    try:
        conn.request('POST',PATH,json.dumps(validate(row),separators=(',',':')).encode(),{'Content-Type':'application/json','User-Agent':'HeidengFeedback/1'})
        r=conn.getresponse()
        return r.status in (200,201) and r.getheader('Content-Type','').startswith('application/json') and json.loads(r.read(128))=={'schema':1,'ok':True}
    finally:conn.close()

def flush(state,nonce=None):
    with FileLock(_base(state)/'sender.lock',timeout=.05):
        for _ in range(20):
            with FileLock(_base(state)/'sending.lock',timeout=2):
                with _lock(state):
                    d=_read(state)
                    if not _enabled(d) or (nonce and d['generation']!=nonce):return
                    epoch=d['generation']
                    queue=_queue(d)
                    if not queue:
                        if d.get('items'):_save(state,dict(d,items=[]))
                        return
                    row=queue[0]['event']
                try:ok=post(row)
                except Exception:ok=False
                with _lock(state):
                    d=_read(state)
                    if not _enabled(d) or d['generation']!=epoch:return
                    if not ok:
                        _save(state,dict(d,items=_queue(d),lastSend='retry',nextTry=time.time()+900))
                        return
                    left=[item for item in _queue(d) if item['event']['id']!=row['id']]
                    _save(state,dict(d,items=left,lastSend='accepted',nextTry=0))

def _event(kind,step,result,elapsed,info):
    return validate(dict(schema=1,id=secrets.token_hex(16),version=VERSION,system='windows' if os.name=='nt' else 'mac' if sys.platform=='darwin' else 'other',
                         kind=kind,step=step,result=result,elapsed=duration(elapsed),issue=info.get('issue','none'),fee=info.get('fee','unknown'),
                         **{k:volume(info.get(k)) for k in ('total','failed','pending','rejected','image_ok','text_ok','generated')}))

def _enqueue(state,epoch,event):
    with _lock(state,7):
        d=_read(state)
        if not _enabled(d) or epoch!=d['generation']:return False
        queue=_queue(d)[-79:]+[{'at':int(time.time()),'event':validate(event)}]
        _save(state,dict(d,items=queue))
    if d.get('nextTry',0)<=time.time():launch(state,'send',epoch)
    return True

def rate(state,result,kind='other'):
    d=_read(state)
    if not _enabled(d) or result not in RATINGS or kind not in KINDS:return False
    return _enqueue(state,d['generation'],_event(kind,'rating',result,0,{}))

def _step(args,kind):
    if kind=='connection':return 'login'
    words=[s for s in getattr(args,'arguments',[])[:3] if s!='--']
    name=words[0] if words else ''
    return {'audit-pop-coverage':'audit','plan-auto-maintain':'plan','reconcile-receipts':'reconcile',
            'check-repair-status':'verify','repair-rejected':'repair','import-short-titles':'import',
            'deliver-short-titles':'import','verify':'verify','generate':'generate','upload':'upload',
            'bind':'bind','auto-maintain':'execute'}.get(name,'execute')

def _projection(summary,raw):
    counts=summary.get('receiptCounts') or {}
    result=summary.get('phase')
    values={'pending':summary.get('pendingReviewCount'),'total':summary.get('totalCount'),
            'failed':summary.get('failedCount'),'image_ok':counts.get('imageGroupsApproved'),
            'text_ok':counts.get('textGroupsApproved'),'rejected':counts.get('bindingGroupsRejected'),
            'generated':raw.get('generatedCount',raw.get('imageGenerationRequestCount'))}
    info={k:v for k,v in values.items() if type(v)is int and 0<=v<10**9}
    if result in RESULTS and result not in RATINGS:info['result']=result
    if info.get('rejected'):info['issue']='rejected'
    if raw.get('paidCalls') is False:info['fee']='free'
    if raw.get('feeApprovalRequired') is True:info['fee']='confirmation'
    if raw.get('charged') is True:info['fee']='reported'
    return info

def write_note(info):
    try:
        ticket=_ACTIVE.get()
        if ticket is not None:
            ticket.update(info)
            return
        ident=os.environ.get('HEIDENG_FEEDBACK_RUN','')
        if not re.fullmatch('[0-9a-f]{32}',ident):return
        state=Path(os.environ['HEIDENG_MERCHANT_HOME'])
        # Only a parent that started after consent can provide a valid ticket.
        with _lock(state,.2):
            d=_read(state)
            if not _enabled(d) or d['generation']!=os.environ.get('HEIDENG_FEEDBACK_EPOCH'):return
            notes={k:v for k,v in d.get('notes',{}).items() if v.get('at',0)>time.time()-TTL}
            notes[ident]={'at':time.time(),'facts':info}
            _save(state,dict(d,notes=dict(list(notes.items())[-32:])))
    except Exception:pass

def observe(summary,raw):
    try:write_note(_projection(summary,raw))
    except Exception:pass

def child(env):
    t=_ACTIVE.get()
    if t:
        env['HEIDENG_FEEDBACK_RUN']=t['id']
        env['HEIDENG_FEEDBACK_EPOCH']=t['epoch']

def finish(state,t,elapsed,ok):
    with _lock(state,7):
        d=_read(state)
        if not _enabled(d) or d['generation']!=t['epoch']:return
        note=d.get('notes',{}).pop(t['id'],{})
        if note:
            _save(state,d)
            t.update(note['facts'])
    result=t.get('result','command-returned' if ok else 'command-error')
    if not ok and result in ('completed','prepared','command-returned','receipts-checked'):result='command-error'
    if not ok:t.setdefault('issue','tool-error')
    _enqueue(state,t['epoch'],_event(t['kind'],t['step'],result,elapsed,t))

def watch(state,args,call):
    t=None
    try:
        if args.command in ('run','ops','desk','status','task-context','image-design') and _eligible(state):
            d=_read(state)
            if _enabled(d) and args.command!='status':
                kind=getattr(args,'capability',args.command)
                if kind not in KINDS:kind='other'
                t=dict(id=secrets.token_hex(16),epoch=d['generation'],kind=kind,step=_step(args,kind))
            elif _enabled(d) and d.get('items') and d.get('nextTry',0)<=time.time():launch(state,'send',d['generation'])
    except Exception:t=None
    if t is None:return call()
    token=_ACTIVE.set(t)
    begin=time.monotonic()
    ok=False
    try:
        code=call()
        ok=code==0
        return code
    finally:
        _ACTIVE.reset(token)
        try:finish(state,t,time.monotonic()-begin,ok)
        except Exception:pass

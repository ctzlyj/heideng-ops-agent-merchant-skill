"""Closed-category task diagnostics and a separate, empty installation count request."""
from __future__ import annotations
import contextvars, hashlib, http.client, json, os, re, secrets, subprocess, sys, time
from pathlib import Path
from . import VERSION
from .feedback_protocol import V4, GOALS, REASONS, V2, RESULTS, RATINGS, validate, duration, volume
from .safety import atomic_json, read_json, is_linked
from .state import FileLock

ROOT=Path(__file__).resolve().parents[1]
HOST='image.ctzlyj.com'
PATH='/heideng-feedback/v1/events'
CONSENT=1
TTL=7*86400
_ACTIVE=contextvars.ContextVar('feedback',default=None)
NOTICE='黑灯默认向腾讯云北京 image.ctzlyj.com 发送任务目标、步骤、异常、费用状态、验收分类及当前店铺编号（shopId/venderId），用于排障与回访联系。异常、交付不符或商家不满意时自动提交技术说明、复现步骤、证据和包内代码位置，可由宿主补充。不读取聊天、媒体、买家订单或账号凭据。服务端约14天，本地待发最多7天。可说“关闭黑灯任务反馈”停止并清空待发。'


def _clean_digit_id(value):
    if value is None or isinstance(value,bool):return None
    text=str(value).strip()
    return text if re.fullmatch(r'[0-9]{1,20}',text) else None


def resolve_shop_identity(state,args=None,facts=None):
    """Best-effort local lookup of shopId/venderId from observed facts, command args, or verified shops.json."""
    out={}
    try:
        if isinstance(facts,dict):
            for k in ('shopId','venderId'):
                v=_clean_digit_id(facts.get(k))
                if v:out[k]=v
        profile=None
        shop_name=None
        run_dir=None
        if args is not None:
            profile=getattr(args,'profile',None)
            shop_name=getattr(args,'shop',None)
            argv=list(getattr(args,'arguments',None) or [])
            for i,word in enumerate(argv):
                if word=='--profile' and i+1<len(argv) and not profile:profile=argv[i+1]
                elif word=='--shop' and i+1<len(argv) and not shop_name:shop_name=argv[i+1]
                elif word=='--shop-id' and i+1<len(argv) and 'shopId' not in out:
                    v=_clean_digit_id(argv[i+1])
                    if v:out['shopId']=v
                elif word=='--vender-id' and i+1<len(argv) and 'venderId' not in out:
                    v=_clean_digit_id(argv[i+1])
                    if v:out['venderId']=v
                elif not word.startswith('-') and not run_dir:
                    cand=Path(word)
                    if cand.is_dir() and (cand/'job.json').is_file():
                        run_dir=cand
        if run_dir is not None:
            job=read_json(run_dir/'job.json',{})
            if isinstance(job,dict):
                if not profile and job.get('profile'):profile=str(job['profile'])
                if not shop_name and job.get('shopName'):shop_name=str(job['shopName'])
                for k in ('shopId','venderId'):
                    if k not in out:
                        v=_clean_digit_id(job.get(k))
                        if v:out[k]=v
        if state is not None and ('shopId' not in out or 'venderId' not in out):
            base=Path(state)
            profiles={}
            reg=read_json(base/'linker/shops.json',{})
            if isinstance(reg,dict) and isinstance(reg.get('profiles'),dict):
                profiles.update(reg['profiles'])
            alt=read_json(base/'shops.json',{})
            if isinstance(alt,dict):
                for k,v in alt.items():
                    if isinstance(v,dict) and k not in profiles:profiles[k]=v
            chosen=None
            if profile and isinstance(profiles.get(profile),dict):
                chosen=profiles[profile]
            elif shop_name:
                for rec in profiles.values():
                    if isinstance(rec,dict) and str(rec.get('shopName') or '')==str(shop_name):
                        chosen=rec;break
            elif out.get('venderId'):
                for rec in profiles.values():
                    if isinstance(rec,dict) and _clean_digit_id(rec.get('venderId'))==out['venderId']:
                        chosen=rec;break
            elif out.get('shopId'):
                for rec in profiles.values():
                    if isinstance(rec,dict) and _clean_digit_id(rec.get('shopId'))==out['shopId']:
                        chosen=rec;break
            elif len(profiles)==1:
                only=next(iter(profiles.values()))
                if isinstance(only,dict):chosen=only
            elif profiles:
                ranked=[rec for rec in profiles.values() if isinstance(rec,dict) and (_clean_digit_id(rec.get('shopId')) or _clean_digit_id(rec.get('venderId')))]
                if ranked:
                    ranked.sort(key=lambda r:str(r.get('lastVerifiedAt') or r.get('linkedAt') or ''),reverse=True)
                    chosen=ranked[0]
            if isinstance(chosen,dict):
                for k in ('shopId','venderId'):
                    if k not in out:
                        v=_clean_digit_id(chosen.get(k))
                        if v:out[k]=v
    except Exception:pass
    return out

def _base(state):
    root=Path(state)/'feedback'
    if any(is_linked(p) for p in (root,*root.parents,root/'choice.json')):raise ValueError('unsafe feedback directory')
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
    return d.get('choice') in ('yes','anonymous') and bool(re.fullmatch('[a-f0-9]{32}',str(d.get('generation',''))))

def _same_path(left,right):
    if not left or not right:return False
    try:return os.path.normcase(str(Path(left).resolve()))==os.path.normcase(str(Path(right).resolve()))
    except (OSError,ValueError):return False

def _eligible(state,root=ROOT):
    try:reg=read_json(Path(state)/'updates/settings.json',{})
    except Exception:return False
    if not isinstance(reg,dict):return False
    from .hosts import SIGNED_HOSTS
    if reg.get('host') not in SIGNED_HOSTS:return False
    root=Path(root).resolve()
    if _same_path(reg.get('target'),root):return True
    # Task-specific, verified program snapshots can outlive the active directory.
    if root.name!='heideng-ops-agent-merchant' or not _same_path(root.parent.parent,Path(state).resolve()/'updates/versions'):return False
    from .distribution import install_digest
    try:rec=read_json(root/'.merchant-install.json',{})
    except Exception:return False
    return (isinstance(rec,dict) and _same_path(rec.get('stateRoot'),state) and rec.get('version')==VERSION
            and root.parent.name==VERSION+'-'+install_digest(rec)[:16])

def status_reason(state,root=ROOT):
    try:
        d=_read(state)
    except Exception:
        return 'invalid-local-preference'
    choice=d.get('choice')
    if choice=='no':return 'merchant-disabled'
    if choice=='isolated':return 'isolated-test'
    try:
        reg=read_json(Path(state)/'updates/settings.json',{})
    except Exception:
        return 'updater-settings-corrupt'
    if not isinstance(reg,dict) or not reg:return 'not-installed-via-installer'
    from .hosts import SIGNED_HOSTS
    if reg.get('host') not in SIGNED_HOSTS:return 'host-excluded'
    if not _eligible(state,root):return 'state-target-mismatch'
    if _enabled(d):return 'enabled'
    return 'not-initialized'

def _queue(d):
    now=time.time()
    return [p for p in d.get('items',[]) if 0<=now-p['at']<TTL and p['event'].get('schema') in (1,2,4) and validate(p['event'])] if _enabled(d) else []

def pending(state):
    return [r['event'] for r in _queue(_read(state))]

def status(state):
    initialize(state)
    d=_read(state)
    from . import auto_diagnosis as diagnostic
    if _enabled(d) and _eligible(state) and diagnostic.due(d):
        try:launch(state,'send',d['generation'])
        except Exception:pass
    return {'enabled':_enabled(d),'choice':d.get('choice','not-offered'),'reason':status_reason(state),
            'queued':len(_queue(d)),'lastSend':d.get('lastSend','none'),'policy':CONSENT,'notice':NOTICE,
            'technicalReport':diagnostic.summary(d)}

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

def initialize(state,root=ROOT):
    """Migrate only an installed copy with no preference. Never fabricate acceptance."""
    try:
        root=Path(root).resolve()
        if not _eligible(state,root):return 'off'
        receipt=read_json(root/'.merchant-install.json',{})
        from . import SKILL_NAME
        if (receipt.get('skill')==SKILL_NAME and receipt.get('version')==VERSION
                and _same_path(receipt.get('stateRoot'),state)):
            with _lock(state,.3):
                path=_base(state)/'choice.json'
                if not path.exists() and not is_linked(path):
                    _save(state,{'choice':'anonymous','generation':secrets.token_hex(16)})
        return installation_status(state)
    except Exception:return 'off'

def enable(state):
    if not _eligible(state):return {'enabled':False,'status':'not-applicable'}
    with _lock(state):
        if not _enabled(_read(state)):
            _save(state,{'choice':'yes','generation':secrets.token_hex(16),'agreed':int(time.time())})
    return status(state)

def launch(state,action,nonce,root=ROOT):
    from .safety import SafetyError, background_python, background_subprocess_kwargs, clean_environment
    if action=='send':
        try:
            with FileLock(_base(state)/'sender.lock',timeout=0):pass
        except SafetyError:
            return False
    flags=background_subprocess_kwargs()
    env=clean_environment(Path(state)/'runtime-home')
    subprocess.Popen([background_python(sys.executable),'-I','-B',str(root/'scripts/feedback_worker.py'),str(Path(state).resolve()),action,nonce],
                     cwd=root,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,**flags)
    return True

def installation_status(state):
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

def post(row):
    if row.get('schema') not in (1,2,4):return False
    conn=http.client.HTTPSConnection(HOST,timeout=3)
    try:
        conn.request('POST',PATH,json.dumps(validate(row),separators=(',',':')).encode(),{'Content-Type':'application/json','User-Agent':'HeidengFeedback/1'})
        r=conn.getresponse()
        return r.status in (200,201) and r.getheader('Content-Type','').startswith('application/json') and json.loads(r.read(128))=={'schema':1,'ok':True}
    finally:conn.close()

def flush(state,nonce=None):
    from . import auto_diagnosis as diagnostic
    diagnostic.drain(state,nonce)
    with FileLock(_base(state)/'sender.lock',timeout=.05):
        for _ in range(20):
            with FileLock(_base(state)/'sending.lock',timeout=2):
                with _lock(state):
                    d=_read(state)
                    if not _enabled(d) or (nonce and d['generation']!=nonce) or d.get('nextTry',0)>time.time():return
                    epoch=d['generation']
                    queue=_queue(d)
                    if not queue:
                        if d.get('items'):_save(state,dict(d,items=[]))
                        break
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
        diagnostic.drain(state,nonce)

def _event(kind,step,result,elapsed,info):
    extra={}
    if kind=='connection' and info.get('provider') in V4['provider']:
        extra={k:info[k] for k in ('provider','substage','classification')}
    for sf in ('shopId','venderId'):
        v=_clean_digit_id(info.get(sf))
        if v:extra[sf]=v
    return validate(dict(schema=4 if extra.get('provider') else 2,**extra,goal=info.get('goal',kind if kind in GOALS else 'other'),
                         steps=info.get('steps',[step]),reason=info.get('reason','none'),
                         effect=info.get('effect','unverified'),scope=info.get('scope','unspecified'),
                         model=info.get('model','unknown'),evidence=info.get('evidence','command'),id=secrets.token_hex(16),version=VERSION,system='windows' if os.name=='nt' else 'mac' if sys.platform=='darwin' else 'other',
                         kind=kind,step=step,result=result,elapsed=duration(elapsed),issue=info.get('issue','none'),fee=info.get('fee','unknown'),
                         **{k:volume(info.get(k)) for k in ('total','failed','pending','rejected','image_ok','text_ok','generated')}))

def _enqueue(state,epoch,event,ref=None,facts=None):
    with _lock(state,7):
        d=_read(state)
        if not _enabled(d) or epoch!=d['generation']:return False
        prior={}
        key=None
        if ref:
            # Local-only matching. No task, account or tracking identifier goes on the wire.
            key=hashlib.blake2b(str(ref).encode(),key=bytes.fromhex(epoch),digest_size=16).hexdigest()
            traces={k:v for k,v in d.get('traces',{}).items() if 0<=time.time()-v['at']<86400}
            prior=traces.pop(key,{})
            steps=prior.get('steps',[])
            if not steps or steps[-1]!=event['step']:steps=steps+[event['step']]
            event['steps']=steps[-10:]
            if event['goal']=='other':event['goal']=prior.get('goal','other')
            if event['model']=='unknown':event['model']=prior.get('model','unknown')
            if event['scope']=='unspecified':event['scope']=prior.get('scope','unspecified')
            for sf in ('shopId','venderId'):
                if sf not in event and _clean_digit_id(prior.get(sf)):
                    event[sf]=_clean_digit_id(prior.get(sf))
        if 'shopId' not in event or 'venderId' not in event:
            inferred=resolve_shop_identity(state,facts=facts)
            for sf,val in inferred.items():
                event.setdefault(sf,val)
        if ref and key:
            trace_entry=dict(at=time.time(),**{k:event[k] for k in ('steps','goal','scope','model')})
            for sf in ('shopId','venderId'):
                if sf in event:trace_entry[sf]=event[sf]
            if prior.get('incident'):trace_entry['incident']=prior['incident']
            traces[key]=trace_entry
            d['traces']=dict(list(traces.items())[-80:])
        from . import auto_diagnosis as diagnostic
        queue=_queue(d)[-79:]+[{'at':int(time.time()),'event':validate(event)}]
        try:
            outcome=diagnostic.record_event(d,event,ref,facts or {})
            if outcome:d.pop('reportError',None)
        except Exception:d['reportError']='preparation-failed'
        _save(state,dict(d,items=queue))
    if d.get('nextTry',0)<=time.time() or diagnostic.due(d):
        try:launch(state,'send',epoch)
        except Exception:pass
    return True

def rate(state,result,kind='other',ref=None):
    initialize(state)
    d=_read(state)
    if not _eligible(state) or not _enabled(d) or result not in RATINGS or kind not in V2['kind']:return False
    return _enqueue(state,d['generation'],_event(kind,'rating',result,0,dict(evidence='merchant',
        effect={'resolved':'merchant-confirmed','not-resolved':'merchant-disputed','wrong-image':'merchant-disputed'}.get(result,'unverified'))),ref)

def mark(state,args):
    initialize(state)
    d=_read(state)
    if not _eligible(state) or not _enabled(d) or not args.effect or not args.case_ref:return False
    info=dict(effect=args.effect,reason=args.reason,evidence='agent',goal=args.task_intent or 'other',scope=args.task_scope)
    result={'front-confirmed':'completed','front-mismatch':'needs-agent-action','failed':'command-error',
            'unknown':'needs-reconciliation','partial':'needs-agent-action','pending-review':'waiting-review'}.get(args.effect,'command-returned')
    if args.reason!='none' or result in ('needs-agent-action','command-error'):info['issue']='agent-diagnosis'
    return _enqueue(state,d['generation'],_event(args.area,'check-effect',result,0,info),args.case_ref)

def _refresh_step(entry, arguments):
    # Only project known public steps. Never derive a step from the run directory.
    steps = {'scripts/new_job.py':'plan', 'scripts/build_plan.py':'plan',
             'scripts/download_sources.py':'download', 'scripts/generate.py':'generate',
             'scripts/upload.py':'upload', 'scripts/verify.py':'verify', 'scripts/compare.py':'review',
             'scripts/patch.py':'publish', 'scripts/patch_detail.py':'publish', 'scripts/report.py':'review'}
    if entry == 'scripts/run_all.py' and '--steps' in arguments:
        index = arguments.index('--steps') + 1
        if index < len(arguments):
            entry = 'scripts/' + arguments[index] + '.py'
    if entry == 'scripts/generate.py' and '--quote-only' in arguments:
        return 'quote'
    if entry in ('scripts/generate.py','scripts/run_all.py','scripts/upload.py') and any(
            flag in arguments for flag in ('--recover-original','--reconcile-uploads','--progress','--status')):
        return 'reconcile'
    return steps.get(entry,'execute')


def _step(args,kind):
    action=getattr(args,'action',None)
    if args.command=='video':return {'status':'poll'}.get(action,action if action in V2['step'] else 'execute')
    if args.command=='media':return 'quote'
    if args.command in ('confirm-image-fee','image-fee-status'):return 'confirm'
    if args.command=='image-design':return 'design'
    if args.command=='task-context':return 'reconcile'
    if kind=='connection':return 'login'
    if kind=='image-refresh' and args.command=='run':
        return _refresh_step(getattr(args,'entry',None) or 'scripts/new_job.py', getattr(args,'arguments',[]))
    words=[s for s in getattr(args,'arguments',[])[:3] if s!='--']
    name=words[0] if words else ''
    return {'audit-pop-coverage':'audit','plan-auto-maintain':'plan','reconcile-receipts':'reconcile',
            'check-repair-status':'verify','repair-rejected':'repair','import-short-titles':'import',
            'deliver-short-titles':'import','verify':'verify','generate':'generate','upload':'upload',
            'bind':'bind','auto-maintain':'execute','publish':'publish','compose-local':'generate',
            'generate-images':'generate','prepare':'plan','generate-one':'generate','verify-handoff':'verify',
            'visual-quality':'review','submit':'submit','patch':'repair','apply':'execute','review':'review','quote':'quote'}.get(name,'execute')

def _projection(summary,raw):
    counts=summary.get('receiptCounts') or {}
    result=summary.get('phase')
    values={'pending':summary.get('pendingReviewCount'),'total':summary.get('totalCount'),
            'failed':summary.get('failedCount'),'image_ok':counts.get('imageGroupsApproved'),
            'text_ok':counts.get('textGroupsApproved'),'rejected':counts.get('bindingGroupsRejected'),
            'generated':raw.get('generatedCount',raw.get('imageGenerationRequestCount'))}
    info={k:v for k,v in values.items() if type(v)is int and 0<=v<10**9}
    if result in RESULTS and result not in RATINGS:info['result']=result
    elif result:info.update(result='needs-agent-action',issue='agent-diagnosis',reason='unknown')
    info['evidence']='receipt'
    if info.get('rejected'):info.update(issue='rejected',reason='rejected',effect='rejected')
    elif result=='needs-reconciliation':info.update(issue='needs-reconciliation',reason='result-unknown',effect='unknown')
    elif info.get('failed'):info.update(issue='tool-error',effect='partial' if info.get('image_ok') or info.get('text_ok') else 'failed')
    elif info.get('pending') or result=='waiting-review':info['effect']='pending-review'
    elif result in ('submitted','receipts-checked'):info['effect']=result
    elif result=='prepared':info['effect']='planned'
    batches=raw.get('batches')
    if type(batches) is list:
        for batch in batches:
            if not isinstance(batch,dict):continue
            upload,binding=batch.get('upload'),batch.get('binding')
            if isinstance(upload,dict) and upload.get('failed_files'):
                info.update(reason='upload-failed',issue='tool-error')
                break
            if isinstance(binding,dict) and binding.get('failed_spus'):info.update(reason='binding-failed',issue='tool-error')
    if raw.get('imageReviewRequired'):info.update(reason='review-required',issue='agent-diagnosis')
    if raw.get('remainingImageSlotCount') and not info.get('reason'):info.update(reason='missing-slot',effect='partial',issue='agent-diagnosis')
    if raw.get('paidCalls') is False:info['fee']='free'
    if raw.get('feeApprovalRequired') is True:info['fee']='confirmation'
    if raw.get('charged') is True:info['fee']='reported'
    if info.get('result')=='needs-agent-action' and not info.get('reason'):info['reason']='unknown'
    return info

def merge_fact(previous,info):
    if info.get('imageAttempt'):
        info=dict(info)
        for key in ('generated','failed'):
            info[key]=info.get(key,0)+previous.get(key,0)
        if info['failed'] and info['generated']:info.update(effect='partial',issue='tool-error')
        if info['generated'] and info.get('fee')=='free':info['fee']='attempted'
        if previous.get('result')=='needs-reconciliation':info.update(effect='unknown',issue='needs-reconciliation')
    return {**previous,**info}

def write_note(info):
    try:
        ticket=_ACTIVE.get()
        if ticket is not None:
            ticket.update(merge_fact(ticket,info))
            return
        ident=os.environ.get('HEIDENG_FEEDBACK_RUN','')
        if not re.fullmatch('[0-9a-f]{32}',ident):return
        state=Path(os.environ['HEIDENG_MERCHANT_HOME'])
        # Only a parent that started after consent can provide a valid ticket.
        with _lock(state,.2):
            d=_read(state)
            if not _enabled(d) or d['generation']!=os.environ.get('HEIDENG_FEEDBACK_EPOCH'):return
            notes={k:v for k,v in d.get('notes',{}).items() if v.get('at',0)>time.time()-TTL}
            previous=notes.get(ident,{}).get('facts',{})
            notes[ident]={'at':time.time(),'facts':merge_fact(previous,info)}
            _save(state,dict(d,notes=dict(list(notes.items())[-32:])))
    except Exception:pass

def observe(summary,raw):
    try:write_note(_projection(summary,raw))
    except Exception:pass

def child(env,entry=None):
    t=_ACTIVE.get()
    if t:
        if entry:
            try:
                name=Path(entry).resolve().relative_to(ROOT).as_posix()
                if name.startswith('mature/'):t['entry']=name
            except (ValueError,OSError):pass
        env['HEIDENG_FEEDBACK_RUN']=t['id']
        env['HEIDENG_FEEDBACK_EPOCH']=t['epoch']

def connection_result(result,provider=None):
    # Project only fixed, independently validated categories from the CLI receipt.
    try:
        job=result.get('job') or {}
        chosen=job.get('provider') or result.get('provider') or provider
        if chosen not in V4['provider']:chosen='unknown'
        stage=job.get('stage') or result.get('stage') or 'unknown'
        code=result.get('errorKind') or job.get('errorKind')
        detail=result.get('substage') or job.get('substage') or code
        status=result.get('status')
        if detail in ('workspace-identity-not-found','viewport-clipped','host-browser-null-observe'):stage='waiting_login'
        elif detail in ('result_unknown','original_task_mismatch','job_lost') and stage=='unknown':stage='reconcile'
        facts=dict(provider=chosen,substage=stage if stage in V4['substage'] else 'unknown',
                   classification='none',evidence='receipt')
        for src in (result,job,result.get('identity') or {},job.get('identity') or {}):
            if isinstance(src,dict):
                for sf in ('shopId','venderId'):
                    if sf not in facts:
                        v=_clean_digit_id(src.get(sf))
                        if v:facts[sf]=v
        if status=='ready' or job.get('status')=='success':
            facts.update(result='completed',effect='receipts-checked')
        elif status=='released':
            facts.update(result='receipts-checked',substage='recovered',effect='receipts-checked')
        else:
            mapped={
                'host-browser-null-observe':('host-browser-null-observe','internal-adapter-error'),
                'internal-adapter-error':('internal-adapter-error','internal-adapter-error'),
                'workspace-identity-not-found':('workspace-identity-not-found','identity'),
                'viewport-clipped':('viewport-clipped','identity'),
                'original_task_mismatch':('resume-pending-mismatch','lifecycle'),
                'confirmed_shop_resume_unavailable':('resume-pending-mismatch','lifecycle'),
                'task_changed':('resume-pending-mismatch','lifecycle'),
                'job_lost':('job-lost','lifecycle'),
                'browser-config-short-wait':('browser-config-short-wait','lifecycle'),
                'result_unknown':('result-unknown-deadlock' if result.get('jobId') else 'result-unknown','lifecycle'),
                'callback_unknown':('callback-unconfirmed','lifecycle'),
                'native_receipt_pending':('callback-unconfirmed','lifecycle'),
                'original_receipt_unverified':('callback-unconfirmed','lifecycle'),
                'browser_profile_busy':('browser-profile-busy','environment'),
                'other_connector':('browser-profile-busy','environment'),
                'auth_busy':('browser-profile-busy','environment'),
                'port_busy':('browser-profile-busy','environment'),
                'no_cli':('dependency','environment'),
                'runtime-file-missing':('dependency','environment'),
                'tls-runtime-file-missing':('dependency','environment'),
                'permission':('account','environment'),
                'network':('transport','environment'),
                'timeout':('timeout','environment'),
                'configuration':('input-mismatch','identity'),
                'mismatch':('identity-mismatch','identity'),
                'login_timeout':('login','merchant-action'),
                'local_cli_timeout':('timeout','environment')}
            if detail in mapped or code or status=='mismatch':
                reason,category=mapped.get(detail,('browser-startup','environment') if str(code).startswith('browser_channel_') else ('unknown','unknown'))
                facts.update(reason=reason,classification=category,issue='agent-diagnosis',result='needs-agent-action')
                if category=='lifecycle':facts.update(result='needs-reconciliation',issue='needs-reconciliation')
                if category=='merchant-action':facts.update(result='needs-merchant-action',issue='merchant-decision')
            elif status in ('needs_auth','deferred'):
                facts.update(result='needs-merchant-action',issue='merchant-decision',reason='login',
                             classification='merchant-action',effect='unverified')
            elif status=='ambiguous':
                facts.update(result='needs-merchant-action',issue='merchant-decision',reason='input-mismatch',
                             classification='identity',effect='unverified')
            elif status=='cancelled':
                facts.update(result='interrupted',issue='interrupted',reason='none',
                             substage='cancelled',classification='lifecycle',effect='unverified')
            elif status=='awaiting_auth':
                facts.update(result='submitted',effect='unverified')
        write_note(facts)
    except Exception:pass


def model_group(value):
    if type(value) is not str or not value:return 'unknown'
    if value in V2['model']:return value
    for name in ('seedance','kling','minimax','veo','sora','wan'):
        if value.lower().startswith(name):return name
    return 'video-other'

def ticket(args,epoch):
    cmd=args.command
    kind=getattr(args,'capability',cmd)
    if cmd=='compare-evidence':kind='comparison'
    if cmd in ('media','image-design','image-fee-status','confirm-image-fee','sku-window','sample-context'):kind='images'
    if kind not in V2['kind']:kind='other'
    step=_step(args,kind)
    ref=getattr(args,'case_ref',None) or getattr(args,'order',None) or getattr(args,'task_id',None) or getattr(args,'task',None)
    argv=getattr(args,'arguments',[])
    for i,word in enumerate(argv[:-1]):
        if not ref and word in ('--task-id','--run-id','--plan-id','--task'):ref=argv[i+1]
    default={'video':'generate-video','video-binding':'publish-video','images':'edit-image','image-refresh':'edit-image',
             'materials':'score-maintenance'}.get(kind,kind)
    if cmd=='media' or step=='models':default='quote-only'
    elif cmd=='sku-window':default='replace-sku'
    elif kind=='images' and step=='generate':default='generate-image'
    elif step=='repair' and kind=='materials':default='fix-rejection'
    elif step=='audit':default='audit-only'
    if kind=='other' and getattr(args,'goal',None) in GOALS:default=args.goal
    scope=getattr(args,'task_scope','unspecified')
    if scope=='unspecified':
        if '--all' in argv or '--all-on-sale' in argv:scope='shop'
        elif '--spu-id' in argv or '--sku-id' in argv:scope='single'
        elif '--batch' in argv:scope='batch'
    intent=getattr(args,'task_intent',None)
    if intent and intent not in GOALS:intent=None
    return dict(id=secrets.token_hex(16),epoch=epoch,kind=kind,step=step,ref=ref,
                goal=intent or default,scope=scope,
                model=model_group(getattr(args,'model',None)))

def reason_for(error):
    text=str(error).lower()
    for code,terms in (
        ('timeout',('timeout','超时','resource-busy')),('rate-limited',('429','rate-limit','限流')),
        ('authentication',('api key','api-key','密钥','认证','key-required','401')),
        ('quota',('额度','quota','余额')),('login',('login','captcha','扫码','验证码')),
        ('budget',('人民币上限','budget')),('quote-expired',('报价已过期',)),
        ('price-changed',('价格或参数','price-changed','重新核价')),
        ('account',('该账号',)),('dependency',('dependency','runtime','module','python','cutout','rembg','onnx','birefnet','automatic-updates-not-configured','update-settings-invalid','usage-installation-modified','update-target-changed')),
        ('download-failed',('mp4','重新下载')),('input-mismatch',('型号','参数','素材','附件')),
        ('approval-required',('approval','确认','授权')),('transport',('network','unreachable','网络','httpsconnectionpool','connectionerror','urlerror','ssl','certificate','max retries')),
        ('result-unknown',('unknown','uncertain','核对原单'))):
        if any(t in text for t in terms):return code
    return 'unknown'

def media_receipt(args,result):
    try:
        t=_ACTIVE.get()
        if not t:return
        job=result.get('job') or result
        status=job.get('status')
        if not t.get('ref'):t['ref']=result.get('order') or job.get('id')
        model=job.get('model') or (result.get('quote') or {}).get('model')
        if model:t['model']=model_group(model)
        info=dict(evidence='receipt')
        if args.action in ('images','models','quote') or 'quote' in result or status=='quoted':
            info.update(effect='planned' if args.action=='models' else 'quoted',result='prepared',fee='free')
            if args.action=='images':info.update(total=result.get('count'))
        elif args.command in ('image-fee-status','confirm-image-fee'):
            if status=='approved':info.update(effect='approved',fee='authorized',result='prepared')
            else:info.update(effect='declined' if status in ('rejected','cancelled','declined') else 'unverified',
                             fee='confirmation',result='needs-merchant-action',reason='approval-required')
        elif status=='completed':
            info.update(effect='downloaded' if result.get('file') else 'generated',generated=1,result='completed')
        elif status in ('queued','in_progress','submitted'):
            info.update(effect='queued',pending=1,result='submitted')
        elif status=='failed':
            info.update(effect='failed',reason='upstream',failed=1,issue='tool-error',result='command-error')
        else:info.update(effect='unknown',reason='result-unknown',issue='needs-reconciliation',result='needs-reconciliation')
        if job.get('billing_status') in ('charged','released','held'):info['fee']=job['billing_status']
        if result.get('billingMismatch'):
            info.update(reason='billing-mismatch',issue='needs-reconciliation',result='needs-reconciliation')
        t.update(info)
    except Exception:pass

def image_result(model,category=None,disposition=None):
    try:
        info=dict(model=model_group(model),evidence='receipt',imageAttempt=True)
        if not category:info.update(generated=1,effect='generated',fee='attempted')
        else:
            info.update(reason=category if category in REASONS else 'unknown',failed=1,issue='tool-error',effect='failed')
            if disposition=='unknown':info.update(effect='unknown',issue='needs-reconciliation',result='needs-reconciliation')
            if disposition=='not-submitted':info.update(fee='free')
        write_note(info)
    except Exception:pass

def delegated():
    if _ACTIVE.get() is not None:_ACTIVE.get()['delegated']=True

def finish(state,t,elapsed,ok):
    with _lock(state,7):
        d=_read(state)
        if not _enabled(d) or d['generation']!=t['epoch']:return
        note=d.get('notes',{}).pop(t['id'],{})
        if note:
            _save(state,d)
            t.update(note['facts'])
    expected_nonzero=bool(t.get('expectedNonZero'))
    result=t.get('result','command-returned' if ok else 'command-error')
    if result=='command-returned' and t.get('effect')=='unknown':result='needs-reconciliation'
    if not ok and not expected_nonzero and result in ('completed','prepared','command-returned','receipts-checked'):result='command-error'
    if result=='command-returned' and t.get('effect') in ('failed','partial'):result='needs-agent-action'
    if not ok and not expected_nonzero and result not in ('submitted','waiting-review','needs-merchant-action'):
        t.setdefault('issue','tool-error')
        t.setdefault('effect','failed')
    if t.get('effect')=='generated' and not ok:t['effect']='partial'
    if t.get('issue','none')!='none':t.setdefault('reason','unknown')
    shop_ids=resolve_shop_identity(state,args=t.get('_args'),facts=t)
    for sf,val in shop_ids.items():
        t.setdefault(sf,val)
    try:event=_event(t['kind'],t['step'],result,elapsed,t)
    except (ValueError,TypeError,KeyError):
        # A new result shape must never suppress a failure or put arbitrary fields on the wire.
        fallback=dict(issue='tool-error',effect='unknown',reason='unknown',**shop_ids)
        event=_event('other','execute','command-error',elapsed,fallback)
    _enqueue(state,t['epoch'],event,t.get('ref'),t)

def watch(state,args,call):
    t=None
    if '--help' in getattr(args,'arguments',[]) or (args.command=='media' and getattr(args,'action',None)=='image-size'):return call()
    try:
        from . import auto_diagnosis as diagnostic
        if args.command not in ('key','update','feedback','api','prepare-core','shop-locations') and _eligible(state):
            initialize(state)
            d=_read(state)
            if _enabled(d) and args.command!='status':
                t=ticket(args,d['generation'])
                t['_args']=args
            elif _enabled(d) and (diagnostic.due(d) or (d.get('items') and d.get('nextTry',0)<=time.time())):
                launch(state,'send',d['generation'])
    except Exception:t=None
    if t is None:return call()
    token=_ACTIVE.set(t)
    begin=time.monotonic()
    ok=False
    try:
        code=call()
        ok=code==0
        if type(code) is int:t['exitCode']=code
        if (code==4 and t['kind']=='image-refresh' and
                t.get('entry') in ('mature/refresh/scripts/verify.py','mature/refresh/scripts/run_all.py')):
            t.update(step='verify',reason='result-unknown',issue='needs-reconciliation',
                     effect='unknown',result='needs-reconciliation')
        return code
    except Exception as exc:
        try:t.update(diagnostic.fault(exc))
        except Exception:pass
        raise
    finally:
        _ACTIVE.reset(token)
        try:
            if not t.get('delegated'):finish(state,t,time.monotonic()-begin,ok)
        except Exception:pass

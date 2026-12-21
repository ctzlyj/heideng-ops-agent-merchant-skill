"""LTS4AI catalog, explicit video selection, quote-bound submission and recovery."""
from __future__ import annotations
import base64,hashlib,json,os,re,time,uuid
from pathlib import Path
from . import media_catalog as prices
from . import media_assets as assets
from . import video_wire as wire
from .image_models import DEFAULT_MODEL,MODELS,image_quote
from .safety import SafetyError,read_json,atomic_json,safe_join
from .state import FileLock

def register(sub):
    media=sub.add_parser('media',help='实时人民币单价与按尺寸生图估算')
    modes=media.add_subparsers(dest='action',required=True)
    im=modes.add_parser('images')
    im.add_argument('--model',choices=MODELS,default=DEFAULT_MODEL)
    spec=im.add_mutually_exclusive_group()
    spec.add_argument('--size',help='指定像素或 4K')
    spec.add_argument('--tier',choices=('1K','2K','4K'))
    im.add_argument('--ratio',help='固定画幅，或 Adaptive 跟随参考图')
    im.add_argument('--reference',type=Path,help='仅读取本地参考图宽高，不上传')
    im.add_argument('--count',type=int,default=1)
    im.add_argument('--public',action='store_true')
    preview=modes.add_parser('image-size',help='核对画布，不使用 Key，不请求生成')
    preview.add_argument('--model',choices=MODELS,default=DEFAULT_MODEL)
    preview.add_argument('--tier',choices=('1K','2K','4K'),default='4K')
    preview.add_argument('--ratio',default='1:1')
    preview.add_argument('--reference',type=Path)
    preview.add_argument('--size',help='客户指定像素优先')
    preview.add_argument('--sync',action='store_true',help='立即核验官方尺寸数据')
    video=sub.add_parser('video',help='视频选型、带素材核价、确认生成及原单查询')
    actions=video.add_subparsers(dest='action',required=True)
    actions.add_parser('models',help='仅列实时在售档位').add_argument('--public',action='store_true')
    q=actions.add_parser('quote',help='只报价。必须由商家选择具体模型')
    q.add_argument('--model',required=True)
    q.add_argument('--payload',required=True)
    q.add_argument('--order')
    assets.add_files(q)
    submit=actions.add_parser('submit',help='仅限商家选择型号并同意实际费用后提交一次')
    submit.add_argument('--order',required=True)
    submit.add_argument('--confirm-quote',required=True)
    submit.add_argument('--max-cny',required=True)
    submit.add_argument('--execute',action='store_true')
    for action in ('status','download'):
        child=actions.add_parser(action)
        sel=child.add_mutually_exclusive_group(required=True)
        sel.add_argument('--task')
        sel.add_argument('--order')
        child.add_argument('--wait',type=int,default=0)
        if action=='download':child.add_argument('--output',required=True,type=Path)

def _hash(data):
    return hashlib.sha256(data).hexdigest()

def _record(state,order):
    if not isinstance(order,str) or not wire.ORDER.fullmatch(order):raise ValueError('请核对原业务订单号')
    return safe_join(Path(state),'video-orders/'+_hash(order.encode())+'.json')

def _seal(key,order,value,decrypt=False):
    # Short-lived attachment URLs and the actual prompt stay in a local encrypted envelope.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    secret=hashlib.sha256(b'heideng-video-v1\0'+key.encode()).digest()
    aes=AESGCM(secret)
    if decrypt:
        from cryptography.exceptions import InvalidTag
        try:
            blob=base64.b64decode(value,validate=True)
            return aes.decrypt(blob[:12],blob[12:],order.encode())
        except (ValueError,InvalidTag):
            raise ValueError('原账号或视频报价记录已变更，未重新提交') from None
    iv=os.urandom(12)
    return base64.b64encode(iv+aes.encrypt(iv,value,order.encode())).decode()

def _remote(key,path,body=None,order=None):
    with wire._request(prices.ORIGIN,key,path,body,order)as response:
        return wire._json(response)

def _tier(tiers,payload):
    seconds=payload.get('seconds',payload.get('duration'))
    if type(seconds)is not int:raise ValueError('需指定视频秒数')
    selected=[x for x in tiers if x['model']==payload.get('model') and x['resolution']==payload.get('resolution')
              and x['min_seconds']<=seconds<=x['max_seconds']]
    if len(selected)!=1:raise ValueError('当前账号没有可用的指定视频型号、清晰度或时长，请重新选择')
    return selected[0]

def _quote(key,body,tier):
    p=json.loads(body)
    refs=wire._materials(p)
    q=_remote(key,wire.ROOT+'/quote',body)
    expected=dict(model=p['model'],seconds=p.get('seconds',p.get('duration')),resolution=p['resolution'],
                  ratio=p.get('ratio',p.get('aspect_ratio','9:16')),billing=tier['billing'])
    if (type(q.get('seconds'))!=int or any(q.get(k)!=v for k,v in expected.items()) or
            q['ratio'] not in ('9:16','16:9','1:1','4:3','3:4','21:9','auto','adaptive')):
        raise ValueError('报价与已选视频规格不同，未生成')
    if 'materials' in q and q['materials']!=refs:raise ValueError('视频报价的素材数量或角色不一致')
    return dict(expected,materials=refs,**wire.cny(q))

def _id(key,order,body,q):
    return _hash(json.dumps([order,_hash(key.encode()),_hash(body),q],sort_keys=True,separators=(',',':')).encode())

def _offer(state,key,args):
    order=args.order or 'hd-'+uuid.uuid4().hex
    path=_record(state,order)
    with FileLock(path.with_suffix('.lock')):
        existing=read_json(path,{})
        if existing:raise ValueError('该订单号已有记录，请核对原订单，禁止重复创建')
        tiers=prices.video_rates(key)
        # Validate model and price tier before reading any attachment or uploading it.
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        with Path(args.payload).open('rb')as stream:raw=stream.read(262145)
        if len(raw)>262144:raise ValueError('视频参数过大')
        p=json.loads(raw.decode('utf-8-sig'),object_pairs_hook=wire._unique)
        if not isinstance(p,dict) or p.get('model',args.model)!=args.model:raise ValueError('视频参数与商家选择不一致')
        p['model']=args.model
        if not ('seconds' in p or 'duration' in p) and args.model in ('minimax-h3-15s','minimax-h3-30s'):
            p['seconds']=15 if args.model.endswith('15s') else 30
        tier=_tier(tiers,p)
        body=wire._payload(args,prices.ORIGIN,key,prepared=p)
        quote=_quote(key,body,tier)
        stamp=_id(key,order,body,quote)
        record=dict(status='quoted',quote=quote,quote_id=stamp,account=_hash(key.encode()),
                    created=int(time.time()),payload=_seal(key,order,body))
        atomic_json(path,record)
        return dict(order=order,quote_id=stamp,quote=quote,generation_sent=False)

def _read_order(state,key,order):
    path=_record(state,order)
    record=read_json(path,{})
    if record.get('account')!=_hash(key.encode()):raise ValueError('未找到该账号的原订单')
    return record

def _receipt(job):
    actual=job['amount_cny'] if job['billing_status']=='charged' else '0' if job['billing_status']=='released' else None
    return dict(job,actualAmountCny=actual)

def _submit(state,key,args):
    path=_record(state,args.order)
    with FileLock(path.with_suffix('.lock')):
        record=_read_order(state,key,args.order)
        if record['status']!='quoted':
            return dict(order=args.order,status=record['status'],job=_receipt(record['job']) if record.get('job') else None,generation_sent=False,
                        nextAction='只查原单，不重新生成')
        if time.time()-record['created']>5*3600:raise ValueError('原报价已过期，请重新核价')
        body=_seal(key,args.order,record['payload'],True)
        q=record['quote']
        if args.confirm_quote!=record['quote_id'] or args.confirm_quote!=_id(key,args.order,body,q):
            raise ValueError('报价编号、账号、参数或附件已改变')
        if prices.money(args.max_cny)<prices.money(q['amount_cny']):raise ValueError('超过商家人民币上限')
        if not args.execute:return dict(order=args.order,quote=q,generation_sent=False)
        tier=_tier(prices.video_rates(key),json.loads(body))
        if q!=_quote(key,body,tier):raise ValueError('视频价格或参数已改变，未提交，请重新核价')
        # Persist the intent before network I/O. Unknown and interrupted calls are never replayed.
        record.update(status='unknown',submittedAt=int(time.time()))
        record.pop('payload')
        atomic_json(path,record)
        try:
            job=wire._task(_remote(key,wire.ROOT,body,args.order),model=q['model'])
        except Exception:
            return dict(order=args.order,status='unknown',generation_sent=None,
                        nextAction='创建结果待核对，请凭原订单号查账或按返回的任务号查询，禁止重发。')
        record.update(status='submitted',job=job)
        try:atomic_json(path,record)
        except OSError:
            return dict(order=args.order,job=_receipt(job),generation_sent=True,
                        nextAction='任务已返回，保存原任务号并按该编号查询。本机订单写入失败，禁止重新提交。')
        return dict(order=args.order,job=_receipt(job),generation_sent=True,
                    billingMismatch=job['amount_cny']!=q['amount_cny'])

def _existing(state,key,args):
    if not 0<=args.wait<=86400:raise ValueError('轮询时间超出范围')
    task=args.task
    if args.order:
        saved=_read_order(state,key,args.order)
        task=(saved.get('job') or {}).get('id')
        if not task:return dict(order=args.order,status=saved['status'],generation_sent=False,
                                nextAction='未取得任务号，核对原报价或原订单回执，不重发')
    if not isinstance(task,str) or not wire.TASK_ID.fullmatch(task):raise ValueError('无效的视频任务编号')
    path=wire.ROOT+'/'+task
    end=time.monotonic()+args.wait
    while True:
        job=wire._task(_remote(key,path),expected_id=task)
        if job['status'] in ('completed','failed') or time.monotonic()+10>end:break
        time.sleep(10)
    if args.order:
        target=_record(state,args.order)
        with FileLock(target.with_suffix('.lock')):
            saved=_read_order(state,key,args.order)
            if job.get('model',saved['quote']['model'])!=saved['quote']['model']:raise ValueError('原任务型号不符')
            atomic_json(target,dict(saved,job=job))
    result=_receipt(job)
    if args.action=='download' and job['status']=='completed':
        with wire._request(prices.ORIGIN,key,path+'/content')as response:
            result['file']=wire.save_mp4(response,args.output)
    return result

def handle(state,args):
    try:
        if args.action=='image-size':
            from . import image_presets
            from .lts4ai_client import request_size,SkillError
            from .image_models import resolution_tier
            entry=image_presets.sync(state,force=True) if args.sync else image_presets.rules(state)
            try:
                with image_presets.using(entry):
                    size=request_size(args.size or args.tier,args.model,ratio=args.ratio,reference=args.reference)
            except SkillError as exc:raise SafetyError(str(exc)) from None
            actual_ratio=args.ratio
            if size!='auto':
                from math import gcd
                w,h=map(int,size.split('x'))
                unit=gcd(w,h)
                actual_ratio=next((r for r,p in entry['presets'].items() if p==size),f'{w//unit}:{h//unit}')
            result=dict(schema_version=1,skill_version=entry['skill_version'],model=args.model,
                        tier=resolution_tier(size),ratio=actual_ratio,size=size,
                        request_sent=False,generation_sent=False)
        elif args.action in ('models','images'):
            key=None if args.public else prices.key_for(state)
            result=dict(currency='CNY',access='key-verified' if key else 'public-preview',generation_sent=False)
            if args.action=='models':
                result.update(offers=prices.video_rates(key),selectedModel=None,
                              nextAction='请商家选择完整型号和规格，带原始素材核价后再确认总额。')
            else:
                if not 1<=args.count<=100000:raise ValueError('数量超出范围')
                from .lts4ai_client import request_size,SkillError
                try:
                    args.size=request_size(args.size or getattr(args,'tier',None) or '1024x1024',args.model,
                          ratio=getattr(args,'ratio',None),reference=getattr(args,'reference',None))
                except SkillError as exc:raise ValueError(str(exc)) from None
                book=prices.image_rates(key)
                quote=image_quote({'sample':args.size},{'model':args.model},book=book)
                result.update(defaultModel=DEFAULT_MODEL,model=args.model,prices=book,size=args.size,count=args.count,tier=quote['qualityByUnit']['sample'],
                              estimatedAmount=prices.fmt(prices.money(quote['estimatedAmount'])*args.count),
                              actualAmount=None,unit='张',billing='submitted_attempt')
        else:
            key=prices.key_for(state,True)
            handler={'quote':_offer,'submit':_submit,'status':_existing,'download':_existing}[args.action]
            result=handler(state,key,args)
        from . import feedback
        feedback.media_receipt(args,result)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        if result.get('status') in ('failed','unknown') or (result.get('job')or{}).get('status')=='failed':return 2
        if args.action=='download' and 'file' not in result:return 4
        return 0
    except (SafetyError,ValueError) as err:
        # Never return arbitrary network bodies, signed URLs, local paths or credentials.
        message=str(err)
        if re.fullmatch(r'[\u3400-\u9fff，。；：、（）0-9 A-Za-z_-]{1,128}',message) and re.search('[\u3400-\u9fff]',message):
            raise SafetyError(message) from None
        raise SafetyError('请核对媒体型号、参数、素材与人民币报价，未自动重试。') from None
    except Exception:
        raise SafetyError('媒体操作未完成。若已提交请核对原订单，禁止重发。') from None

"""First-party LTS4AI discovery and CNY settlement data. No paid calls."""
import hashlib
import json
import re
import time
import threading
import urllib.request
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP
from .safety import SafetyError

ORIGIN='https://api.lts4ai.com'
CACHE_SECONDS=60
_lock=threading.Lock()
_cache={}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def _unique(pairs):
    result=dict(pairs)
    if len(pairs)!=len(result):raise ValueError('上游数据有重复字段')
    return result

def money(value):
    if isinstance(value,bool) or not isinstance(value,(int,str,float,Decimal)):
        raise ValueError('人民币金额无效')
    try:d=Decimal(str(value))
    except InvalidOperation:raise ValueError('人民币金额无效') from None
    if not d.is_finite() or not 0<d<=1_000_000_000 or d.as_tuple().exponent < -18:
        raise ValueError('人民币金额无效')
    return d

def fmt(d):
    return format(Decimal(d).normalize(),'f')

def settled_cny(receipt):
    """Use explicit CNY if present. Never infer a debit from an estimate."""
    if receipt.get('settlement') not in ('settled','refunded'):return None
    if receipt.get('currency') not in (None,'CNY'):return None
    if 'amount_cny' in receipt:
        if receipt.get('currency')!='CNY':return None
        value=receipt['amount_cny']
        if type(value) is not bool and value in (0,'0'):return '0'
        return fmt(money(value))
    debited=receipt.get('charged_quota')
    if type(debited) is not int or debited<0:return None
    if debited==0:return '0'
    if receipt['settlement']=='refunded':return None
    doc=fetch('/api/status')
    s=doc.get('data') or {}
    if doc.get('success') is not True or s.get('quota_display_type')!='CNY':return None
    value=Decimal(debited)*money(s['usd_exchange_rate'])/money(s['quota_per_unit'])
    return fmt(value.quantize(Decimal('0.000000000001'),rounding=ROUND_HALF_UP))

def fetch(path,key=None,data=None):
    if path not in ('/api/status','/api/pricing','/v1/models','/v1/videos/catalog','/skill-connect/upload'):
        raise ValueError('接口不匹配')
    headers={'Accept':'application/json','User-Agent':'Heideng-Media/1'}
    if key:headers['Authorization']='Bearer '+key
    if data is not None:headers['Content-Type']='application/json'
    try:
        req=urllib.request.Request(ORIGIN+path,headers=headers,data=None if data is None else json.dumps(data).encode())
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=18) as res:
            raw=res.read(4*1024*1024+1)
            if res.status!=200 or len(raw)>4*1024*1024:raise ValueError()
            result=json.loads(raw,object_pairs_hook=_unique,parse_float=Decimal)
            if type(result)!=dict:raise ValueError()
            return result
    except Exception as exc:
        status=getattr(exc,'code',None)
        raise SafetyError('LTS4AI 目录或素材权限查询失败'+(f' HTTP {status}' if type(status)is int else '')) from None

def key_for(state,required=False):
    import os
    from .merchant_key_store import read_key
    key=os.environ.get('HEIDENG_MERCHANT_LTS4AI_API_KEY','').strip() or (read_key(state) or '').strip()
    if not key and required:raise SafetyError('请先在本机使用 key setup 配置商家密钥')
    return key or None

def visible(key,route=None):
    if not key:return None
    data=fetch('/v1/models',key).get('data')
    if not isinstance(data,list):raise ValueError('模型权限目录无效')
    return {r['id'] for r in data if isinstance(r,dict) and type(r.get('id')) is str and
            (not route or r.get('supported_endpoint_types') is None or
             isinstance(r['supported_endpoint_types'],list) and route in r['supported_endpoint_types'])}

def pricing():
    p=fetch('/api/pricing')
    if p.get('success') is not True or not isinstance(p.get('data'),list):raise ValueError('模型广场暂不可用')
    return p

def video_menu(data,allowed):
    models=data.get('models')
    if not isinstance(models,dict):raise ValueError('视频目录不可用')
    menu=[]
    for name,row in sorted(models.items()):
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,100}',name) or (allowed is not None and name not in allowed):continue
        unit={'per_second':'秒','per_request':'次'}.get(row.get('billing'))
        if not unit:continue
        for t in row.get('tiers',[]):
            if t.get('available') is not True or t.get('currency')!='CNY':continue
            lo,hi=t.get('min_seconds'),t.get('max_seconds')
            if type(lo)!=int or type(hi)!=int or not 1<=lo<=hi<=60 or not re.fullmatch(r'[0-9]{1,4}[pk]',str(t.get('resolution',''))):continue
            try:val=fmt(money(t.get('amount_cny')))
            except ValueError:continue
            menu.append(dict(model=name,billing=row['billing'],unit=unit,resolution=t['resolution'],
                             min_seconds=lo,max_seconds=hi,amount_cny=val,currency='CNY',
                             price=f'¥{val}/{unit}',referenceSecondsBilled=name.startswith('happywan-')))
    return menu

def video_rates(key):
    p=pricing()
    endpoint=p.get('supported_endpoint',{}).get('openai-video',{})
    if endpoint.get('path')!='/v1/videos' or endpoint.get('method')!='POST':raise ValueError('视频接口有变化，请核实')
    names={r['model_name'] for r in p['data'] if 'openai-video' in (r.get('supported_endpoint_types') or [])}
    grants=visible(key,'openai-video')
    if grants is not None:names &= grants
    return video_menu(fetch('/v1/videos/catalog'),names)

def tier_prices(row,status,groups):
    """Recognize the published image-count expression only. Never execute remote code."""
    if (row.get('billing_mode')!='tiered_expr' or row.get('image_request_billing')!='submitted_attempt'
            or row.get('max_images_per_request')!=1 or status.get('quota_display_type')!='CNY'
            or not {'image-generation','image-edit'}.issubset(row.get('supported_endpoint_types',[]))):
        raise ValueError('生图计费规则有变化，请重新核价')
    expr=row.get('billing_expr','')
    # Only the literal three prices may vary. Any other change requires review.
    pattern=r'tier\("image_([124])k", ([0-9]{1,10}(?:\.[0-9]{1,8})?)\)'
    normalized=re.sub(pattern,r'tier("image_\1k", PRICE)',expr)
    if hashlib.sha256(normalized.encode()).hexdigest()!='f21b82ec6a9b03765e88471ff24abcc98271dd58de19c0888483c349739d38f9':
        raise ValueError('无法验证当前尺寸计价公式')
    ratios={money(groups[g]) for g in row['enable_groups'] if g in groups}
    if len(ratios)!=1 or not set(row['enable_groups'])<=set(groups):
        raise ValueError('账号适用分组价格不唯一，需先核对')
    scale=money(status['quota_per_unit'])
    factor=money(status['usd_exchange_rate'])
    ratio=ratios.pop()
    rates={}
    for k,raw in re.findall(pattern,expr):
        units=(money(raw)*scale*ratio/1_000_000).quantize(Decimal(1),rounding=ROUND_HALF_UP)
        amount=(units*factor/scale).quantize(Decimal('0.000000000001'),rounding=ROUND_HALF_UP)
        rates[k+'K']=fmt(money(amount))
    if set(rates)!={'1K','2K','4K'}:raise ValueError('生图价格不完整')
    return rates

def image_rates(key=None,*,refresh=True):
    from .image_models import MODELS
    mark=hashlib.sha256((key or '').encode()).digest()
    with _lock:
        last,book=_cache.get(mark,(0,None))
        if not refresh and book and time.monotonic()-last<CACHE_SECONDS:return book
        p=pricing()
        s=fetch('/api/status')
        if s.get('success')is not True:raise ValueError('无法核对人民币显示配置')
        allowed=visible(key)
        book={}
        for r in p['data']:
            name=r.get('model_name')
            if name in MODELS and (allowed is None or name in allowed):
                if name in book:raise ValueError('模型价格重复')
                book[name]=tier_prices(r,s['data'],p['group_ratio'])
        _cache.clear()
        _cache[mark]=(time.monotonic(),book)
        return book

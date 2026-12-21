"""Small local JSON contract. Discovery is read-only, execution uses the existing CLI."""
from __future__ import annotations
import json,sys
from pathlib import Path
from . import SKILL_NAME, VERSION
from .hosts import DIRECTORIES
from .mature_runtime import ROUTES, contract_key
from .safety import read_json

def query(data):
    if type(data)!=dict or type(data.get('op'))!=str:raise ValueError('invalid-query')
    op=data['op']
    fields=set(data)-{'op'}
    base=dict(schema=1,skill=SKILL_NAME,version=VERSION,readOnly=True,executed=False,writeAllowed=False)
    if op=='catalog' and not fields:
        return dict(base,capabilities=list(ROUTES),hosts=list(DIRECTORIES),extensible=True,
                    operations=['catalog','describe','routes','summary'],
                    diagnostics={'guide':'references/feedback.md','hostAction':['feedback','diagnose','--input','-'],
                                 'when':'任务异常、验收不符或商家不满意时，自动核查并提交技术摘要。无需匹配分类或等待要求。'},
                    media={'currency':'CNY','defaultImage':'gpt-image-2.6','imagePrices':['media','images'],
                           'videoModels':['video','models'],'defaultVideo':None,'videoQuote':['video','quote','--help']},
                    guide='references/experience-navigation.md',cli='scripts/merchant.py')
    if op=='describe' and fields=={'name'}:
        name=data['name']
        if type(name)!=str or name not in ROUTES:raise ValueError('unknown-capability')
        reg=read_json(Path(__file__).resolve().parents[1]/'registry.json')
        info=next((r for r in reg['capabilities'] if r['id']==contract_key(name)),{})
        return dict(base,capability=name,entry=ROUTES[name][1],
                    guide=info.get('experienceReference','references/experience-navigation.md'),
                    help=['run',name,'--','--help'],limitations=info.get('knownBlockers',[]))
    if op=='routes' and fields=={'queries'}:
        from .desk_routes import lookup_many
        return {**base,**lookup_many(data['queries'])}
    if op=='summary' and fields=={'receipt'} and type(data['receipt'])==dict:
        from .merchant_experience import task_summary
        summary=task_summary(data['receipt'])
        return {**base,**{k:summary[k] for k in ('phase','completed','failedCount','pendingReviewCount',
                    'wholeShopVerified','receiptCounts','needsUserAction','needsAgentAction')}}
    raise ValueError('invalid-query')

def handle(file):
    try:
        if file is None:data={'op':'catalog'}
        else:
            with Path(file).open('rb') as f:raw=f.read(1048577)
            if len(raw)>1048576:raise ValueError('large-input')
            data=json.loads(raw.decode('utf-8-sig'))
        result=query(data)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,OverflowError):
        print(json.dumps(dict(schema=1,status='invalid-query',executed=False,writeAllowed=False)))
        return 2
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return 0

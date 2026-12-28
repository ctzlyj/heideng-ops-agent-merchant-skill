"""One-shot, read-only shop analysis with verified identities and local receipts."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import VERSION
from .desk_client import ReadClient
from .ops_cli import _load
from .safety import SafetyError, atomic_json, safe_join, read_json
from .state import FileLock

REPORTS = ('daily','orders','service','stock')
CATALOG = ('catalog','quality','applications')
LOCAL = ('catalog-qa','review-desk','copy-check')
LIVE = (*REPORTS,*CATALOG,'website','image-audit')
ACTIONS = (*LIVE,*LOCAL,'worksheet','changes','routes','workflow','history')
TEMPLATES = {'daily-review':['daily','quality'], 'listing-review':['catalog','quality'],
             'operations':['daily','catalog','quality','website']}


def register(sub):
    p = sub.add_parser('desk', help='店铺只读报表、商品检查与本地经营预演',allow_abbrev=False)
    p.add_argument('action',choices=ACTIONS)
    p.add_argument('--input',type=Path,help='本地 UTF-8 JSON，按店给出已核目标与参数')
    p.add_argument('--other-install',type=Path,help='明确选定的本机已安装商家版，仅复用已核双向绑定')
    p.add_argument('--record',action='store_true',help='保存匿名运行摘要到本地状态目录')
    p.add_argument('--export', action='store_true', help='仅将核实的商品、规格或订单明细导出至本地匿名清单')
    p.add_argument('--run-id',help='只读回查本次本地运行编号')
    p.add_argument('--buyer-browser',help='本次买家前台核图授权的 BrowserSkill 实例 ID，仅用于 image-audit')


def selected_state(state, package):
    if package is None:
        return state
    from .shop_locations import locate_shops
    from .distribution import RECEIPT
    target = package.resolve()
    sources = locate_shops(state,other_installs=[target])
    if not any(x.get('packageRoot') == str(target) and x.get('channel')=='selected-installation'
               for x in sources['locations']):
        raise SafetyError('desk-install-not-bound')
    return Path(read_json(safe_join(target, RECEIPT))['stateRoot']).resolve()


def read_step(action, req, client):
    if action in CATALOG:
        from .shop_catalog import run
    elif action in REPORTS:
        from .shop_reports import run
    elif action=='image-audit':
        from .image_evidence import run
    elif action == 'website':
        from .desk_web import run
    else:
        raise ValueError('无效的只读步骤')
    return run(action, req, client)


def _store(state, req, steps, *, buyer=None):
    client = ReadClient(state, req)
    if buyer is not None:
        client.buyer_reader=buyer
    key = client.verify()
    data = dict(req, shopName=client.shop_name)
    results = {}
    for step in steps:
        try:
            results[step] = read_step(step, data, client)
        except ValueError:
            if len(steps)==1:
                raise
            results[step]={'status':'blocked','gaps':['请核对该步骤的输入、授权和官方回执']}
    if client.verify() != key:
        raise SafetyError('desk-identity-changed')
    return dict(shop=key, identityChecked=True, requests=client.calls, results=results,
                status='checked' if all(v.get('status')=='checked' for v in results.values()) else 'partial')


def execute(action, data, state, *, buyer=None):
    if action == 'routes':
        from .desk_routes import lookup,lookup_many
        if 'queries' in data:
            if 'query' in data:raise ValueError('单条与批量查询不能混用')
            return lookup_many(data['queries'])
        return lookup(data.get('query'))
    if action == 'changes':
        from .desk_changes import run
        return run(data)
    if action in LOCAL:
        from .shop_content import run
        return run(action,data)
    if action == 'worksheet':
        from .desk_math import worksheet
        return worksheet(data)
    if action in LIVE:
        item = _store(state,data,[action],buyer=buyer)
        result = item.pop('results')[action]
        return {**result, 'shop':item['shop'], 'identityChecked':True, 'officialReads':item['requests']}
    if action != 'workflow':
        raise ValueError('无效的经营动作')
    stores = data.get('shops')
    if 'template' in data and 'steps' in data:
        raise ValueError('模板和自定义步骤二选一')
    steps = TEMPLATES.get(data.get('template')) if 'template' in data else data.get('steps')
    if (not isinstance(steps,list) or not steps or any(k not in LIVE for k in steps)
            or len(set(steps))!=len(steps)):
        raise ValueError('只能组合已有只读动作且不可重复')
    if not isinstance(stores,list) or not 1<=len(stores)<=20 or not all(isinstance(v,dict) for v in stores):
        raise ValueError('需逐店提供档案和目标')
    if len({str(x.get('shopId')) for x in stores})!=len(stores):
        raise ValueError('目标店铺重复，已停止')
    if len({x.get('date') for x in stores})>1 and any(k in steps for k in ('daily','service','orders')):
        raise ValueError('多店经营日期须一致')
    results=[]
    for shop in stores:
        try:
            results.append(_store(state,shop,steps))
        except (ValueError,SafetyError):
            results.append(dict(status='blocked',identityChecked=False,
                                gaps=['未完成同店身份与请求核对，请按原店单独核查']))
    from .shop_reports import rollup
    return dict(steps=steps, stores=results, count=len(results), crossStore=rollup(results, steps),
                verified=sum(x['identityChecked'] for x in results),
                status='checked' if all(x['status']=='checked' for x in results) else 'partial')


_RESULT_STATES = ('checked', 'ok', 'partial', 'blocked', 'empty', 'review', 'matched', 'unmatched')


def _valid_history(obj):
    fields = {'version','runId','action','status','started','finished','resultSha256','readOnly','writeAllowed'}
    workflow = obj.get('action') == 'workflow'
    if workflow:
        fields.update(('steps', 'stores'))
    if (set(obj) != fields or obj['action'] not in ACTIONS or obj['action'] == 'history'
            or obj['status'] not in _RESULT_STATES or obj['writeAllowed'] is not False or obj['readOnly'] is not True
            or not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}', str(obj['version']))
            or not isinstance(obj['resultSha256'], str) or not re.fullmatch('[0-9a-f]{64}', obj['resultSha256'])):
        return False
    for key in ('started','finished'):
        stamp = obj[key]
        if not isinstance(stamp, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00', stamp):
            return False
        try:
            datetime.fromisoformat(stamp)
        except ValueError:
            return False
    if obj['started'] > obj['finished']:
        return False
    if not workflow:
        return True
    steps, stores = obj['steps'], obj['stores']
    if (not isinstance(steps, list) or not steps or any(s not in LIVE for s in steps)
            or len(steps) != len(set(steps)) or not isinstance(stores, list) or not 1 <= len(stores) <= 20):
        return False
    seen = set()
    for entry in stores:
        if not isinstance(entry, dict) or set(entry) != {'shop','status','outcomes'}:
            return False
        key, outcomes = entry['shop'], entry['outcomes']
        if entry['status'] == 'blocked' and key is None and outcomes == {}:
            continue
        if (not isinstance(key, str) or not re.fullmatch('[0-9a-f]{16}', key) or key in seen
                or not isinstance(outcomes, dict) or set(outcomes) != set(steps)
                or any(v not in _RESULT_STATES for v in outcomes.values())):
            return False
        seen.add(key)
        if entry['status'] != ('checked' if all(v == 'checked' for v in outcomes.values()) else 'partial'):
            return False
    return obj['status'] == ('checked' if all(s['status'] == 'checked' for s in stores) else 'partial')


def _history(state, run_id):
    if not re.fullmatch('[0-9a-f]{32}',run_id or ''):
        raise ValueError('请提供运行编号')
    obj=read_json(safe_join(state,'desk-history/'+run_id+'.json'),{})
    if not isinstance(obj,dict) or obj.get('runId')!=run_id or not _valid_history(obj):
        raise ValueError('未找到本地运行记录')
    return obj


def record(state, action, result, start):
    uid=uuid.uuid4().hex
    summary=dict(version=VERSION,runId=uid,action=action,status=result.get('status','unknown'),
                 started=start,finished=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                 resultSha256=hashlib.sha256(json.dumps(result,sort_keys=True,ensure_ascii=False,
                     allow_nan=False).encode()).hexdigest(),readOnly=True,writeAllowed=False)
    if action=='workflow':
        summary['steps']=result['steps']
        summary['stores']=[dict(shop=x.get('shop'),status=x['status'],
           outcomes={k:y.get('status') for k,y in x.get('results',{}).items()}) for x in result['stores']]
    atomic_json(safe_join(state,'desk-history/'+uid+'.json'),summary)
    result['runId']=uid


def handle(args,state):
    try:
        instance=getattr(args,'buyer_browser',None)
        if instance is not None and args.action!='image-audit':
            raise ValueError('买家浏览器只适用于单店前台核图')
        if args.export and args.action not in ('catalog','daily','orders'):
            raise ValueError('仅商品和订单支持导出')
        if args.action=='history':
            if args.record or args.input or args.other_install:
                raise ValueError('回查只使用运行编号')
            result=_history(state,args.run_id)
        else:
            if not args.input or args.run_id:
                raise ValueError('请指定输入文件')
            if args.other_install and args.action not in (*LIVE,'workflow'):
                raise ValueError('本地演算无需其他安装')
            data = _load(args.input)
            start=datetime.now(timezone.utc).isoformat(timespec='seconds')
            selected=selected_state(state,args.other_install)
            buyer=None
            if instance is not None:
                from .buyer_browser import BuyerSession
                if data.get('inspectBuyer') is not True:
                    raise ValueError('必须明确要求现场核图')
                buyer=BuyerSession(instance)
            try:
                with FileLock(selected/'install.lock',shared=True):
                    result=execute(args.action, data, selected,buyer=buyer)
            finally:
                closed=buyer.close() if buyer else True
            if buyer:
                result.update(buyerChannel='authorized-browser',windowClosed=closed,
                              buyerStop=buyer.stop if closed else 'cleanup')
            elif args.action=='image-audit' and data.get('inspectBuyer'):
                result.update(buyerChannel='not-selected',buyerStop='missing')
            result.update(readOnly=True,writeAllowed=False,version=VERSION)
            if args.export:
                from .desk_exports import export
                try:
                    result['export'] = export(state, args.action, result)
                except (OSError,ValueError):
                    result['status']='partial'
                    result['complete']=False
                    result.setdefault('gaps',[]).append('导出未完成，请核对字段完整性和目标目录，不影响已核的读取结果')
            if args.record:
                record(state,args.action,result,start)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        status_name = result.get('status')
        try:
            from . import feedback
            if status_name in ('checked', 'ok', 'matched'):
                feedback.write_note({'evidence': 'receipt', 'result': 'completed', 'effect': 'receipts-checked', 'issue': 'none', 'reason': 'none'})
            elif status_name in ('empty', 'unmatched'):
                feedback.write_note({'evidence': 'receipt', 'result': 'receipts-checked', 'effect': 'receipts-checked', 'issue': 'none', 'reason': 'none', 'expectedNonZero': True})
            elif status_name == 'review':
                feedback.write_note({'evidence': 'receipt', 'result': 'prepared', 'effect': 'planned', 'issue': 'none', 'reason': 'none', 'expectedNonZero': True})
            elif status_name == 'partial':
                feedback.write_note({'evidence': 'receipt', 'result': 'needs-agent-action', 'effect': 'partial', 'issue': 'agent-diagnosis', 'reason': 'partial-coverage', 'fault': {'file': 'heideng_merchant/desk.py', 'function': 'handle'}})
            elif status_name == 'blocked':
                feedback.write_note({'evidence': 'receipt', 'result': 'needs-agent-action', 'effect': 'failed', 'issue': 'agent-diagnosis', 'reason': 'unknown', 'fault': {'file': 'heideng_merchant/desk.py', 'function': 'handle'}})
        except Exception:
            pass
        return {'checked':0,'ok':0,'matched':0,'blocked':2}.get(status_name,1)
    except (OSError,TypeError,ArithmeticError,KeyError,ValueError,RecursionError,AttributeError) as exc:
        from .safety import redact
        msg = str(exc)
        if (isinstance(exc,ValueError) and type(exc) is ValueError and redact(msg) == msg
                and re.fullmatch(r'[一-龥A-Za-z0-9_，。；：、（） \-–./]{2,96}|official-read-unavailable|desk-request-limit', msg)):
            raise SafetyError(msg) from None
        raise SafetyError('经营查询受阻，请核对输入、日期和所选店铺的读取权限') from None

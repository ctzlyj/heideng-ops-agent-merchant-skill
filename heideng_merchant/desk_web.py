"""Read only the merchant's own dashboard responses, without replaying website requests."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from .mature_runtime import source_path, unique_browser_directory
from .ops_cli import _unique
from .safety import safe_join, read_json
from .state import FileLock

HOME = 'https://shop.jd.com/'
SZ = 'https://jdsz.jd.com/szweb/view/index/home.html'
TASKS = ('待打印订单','取消订单','待审核售后','待收货售后','待处理售后','可报名活动',
         '待审核促销','即将到期促销','待处理工商投诉','风险订单')
SCORES = ('afterServiceScore','logisticsLvyueScore','customServiceConsultScore','userEvaluateScore',
          'shopSkuInfoScore','dsrScoreRate','scoreRankRate')
METRICS = {'sales':'jdr_sch_trade_deal_ord_ord_amt_sz_trade_deal_snapshot',
           'orders':'jdr_sch_trade_deal_ord_ord_qtty_sz_trade_deal_snapshot',
           'buyers':'jdr_sch_user_deal_ord_user_cnt_sz_user_deal_snapshot',
           'visitors':'jdr_sch_traffic_brow_sku__page_cnt_traffic_plat_item_di_sz_bsg',
           'conversion':'fo_jdr_sch_industry_deal_rate'}


def _objects(obj):
    if isinstance(obj, dict):
        yield obj
        for item in obj.values():
            yield from _objects(item)
    elif isinstance(obj, list):
        for item in obj:
            yield from _objects(item)


def _num(value):
    if type(value) in (str,int,float) and re.fullmatch(r'-?[0-9]{1,15}(?:\.[0-9]{1,15})?',str(value)):
        return str(value)
    return None


def _check_owner(obj, row):
    for rec in _objects(obj):
        for key in ('venderId','shopId','shopName'):
            if key in rec and str(rec[key]) != str(row[key]):
                raise ValueError('网页身份不一致')


def _scores(obj, row):
    _check_owner(obj, row)
    if not isinstance(obj,dict) or _failed(obj):
        return None
    records = [x for x in _objects(obj) if 'afterServiceScore' in x and 'venderId' in x]
    if len(records)!=1:
        return None
    entry=records[0]
    for key in ('venderId','shopName','shopId'):
        if key in entry and str(entry[key]) != str(row[key]):
            raise ValueError('网页身份不一致')
    if 'shopName' not in entry and 'shopId' not in entry:
        return None
    values = {key:_num(entry.get(key)) for key in SCORES}
    return {k:v if v is not None and Decimal(v)>=0 else None for k,v in values.items()}


def _queue(payload):
    counts={}
    for item in _objects(payload):
        name=item.get('name')
        if name not in TASKS:
            continue
        if not re.fullmatch('[0-9]{1,9}',str(item.get('value',''))):
            counts[name]=None
            continue
        value=int(item['value'])
        counts[name]=value if counts.get(name,value)==value else None
    return counts


def _failed(obj):
    for section in (obj,obj.get('header'),obj.get('body')):
        if isinstance(section,dict) and (section.get('errors') or section.get('error')
                or section.get('success') is False or section.get('code',0) not in (0,200,'0','200')):
            return True
    return False


def _summary(obj):
    if _failed(obj):
        return None
    matches=[row for row in _objects(obj) if METRICS['sales'] in row and METRICS['orders'] in row]
    if len(matches)!=1:
        return None
    values = {label:_num(matches[0].get(key)) for label,key in METRICS.items()}
    if not values['sales'] or not values['orders'] or not values['orders'].isdigit():
        return None
    return values


def _window(body):
    try:
        data = json.loads(body,object_pairs_hook=_unique)
        if not isinstance(data,dict):
            return None
        windows = [(data.get('start'+tag),data.get('end'+tag))
                   for tag in ('Date','Day','Time') if 'start'+tag in data or 'end'+tag in data]
        if len(windows)!=1:
            return None
        start, end = windows[0]
        if start==end and isinstance(start,str) and datetime.strptime(start,'%Y-%m-%d').date().isoformat()==start:
            return start
    except (TypeError, ValueError):
        pass
    return None


def _capture(page, url, row):
    names={'findHomeDisplay','VaneStarsFacade','findPromoteData'} if url==HOME else {'getShopStars','summary'}
    collected=[]
    def capture(response):
        loc=urlsplit(response.url)
        if response.status!=200 or loc.scheme!='https' or loc.hostname not in {
                'api.m.jd.com','sff.jd.com','shop.jd.com','szgateway.jd.com','jdsz.jd.com','jingmai.jd.com'}:
            return
        query=parse_qs(loc.query)
        method=(query.get('method') or query.get('api') or query.get('functionId') or
                [loc.path.rsplit('/',1)[-1].split('.')[0]])[0].split('.')[-1]
        if method in names:
            collected.append((method,response))
    page.on('response',capture)
    page.goto(url,wait_until='domcontentloaded',timeout=35000)
    deadline=time.monotonic()+18
    while time.monotonic()<deadline:
        page.wait_for_timeout(500)
        if 'passport' in (urlsplit(page.url).hostname or ''):
            return {}
        if len({k for k,_ in collected})>=2 and row['shopName'] in page.locator('body').inner_text(timeout=4000):
            page.wait_for_timeout(1600)
            break
    if (urlsplit(page.url).hostname!=urlsplit(url).hostname or urlsplit(page.url).scheme!='https'
            or row['shopName'] not in page.locator('body').inner_text(timeout=4000)):
        return {}
    report={}
    for method,response in collected:
        try:
            obj=response.json()
        except Exception:
            continue
        if not isinstance(obj,dict) or _failed(obj):
            continue
        _check_owner(obj,row)
        if method in ('VaneStarsFacade','getShopStars'):
            result=_scores(obj,row)
            if result and 'scores' in report and result!=report['scores']:
                raise ValueError('同一页面评分不一致')
            if result:report['scores']=result
        elif method=='findHomeDisplay':
            pending=report.setdefault('pending',{})
            for name,val in _queue(obj.get('data')).items():
                pending[name]=val if pending.get(name,val)==val else None
        elif method=='findPromoteData':
            for module in _objects(obj.get('data')):
                if not isinstance(module.get('indicators'),list):
                    continue
                values={}
                for item in module['indicators']:
                    name=item.get('name')
                    if name in ('总订单金额','总订单量','投产比','花费','点击量','展现量'):
                        values[name]=_num(item.get('value')) if name not in values else None
                if values:report.setdefault('promotionIndicators',[]).append(values)
        elif method=='summary':
            day=_window(response.request.post_data)
            result=_summary(obj)
            if day and result and not report.get('snapshotConflict'):
                snap={'day':day, 'indicators':result, 'basis':'页面单日快照'}
                if 'snapshot' in report and snap!=report['snapshot']:
                    report.pop('snapshot')
                    report['snapshotConflict']=True
                else:
                    report['snapshot']=snap
    if not report.get('scores'):
        return {}
    return report


def _collect(playwright,adapter,directory,channel,row):
    ctx=playwright.chromium.launch_persistent_context(str(directory),channel=channel,
            args=['--profile-directory=Default','--no-first-run','--start-minimized'],
            viewport={'width':1440,'height':940},headless=False,accept_downloads=False,timeout=22000)
    try:
        page=ctx.new_page()
        evidence=adapter._observe_identity(page,row['shopName'],row['shopId'])
        page.goto(adapter.WARE_LIST_URL,wait_until='domcontentloaded',timeout=35000)
        for _ in range(30):
            if adapter._has_shop_identity(page,evidence):
                break
            if evidence['conflict'] or adapter._is_login_document(page.url):
                raise ValueError('网页需要登录或核实店铺')
            page.wait_for_timeout(500)
        if not adapter._has_shop_identity(page,evidence):
            raise ValueError('网页未核店')
        answer={}
        for name,url in [('dashboard',HOME),('analytics',SZ)]:
            try:
                answer[name]=_capture(ctx.new_page(),url,row)
            except ValueError:
                raise
            except Exception:
                answer[name]={}
        if not adapter._has_shop_identity(page,evidence):
            raise ValueError('网页身份已变更')
        return answer
    finally:
        ctx.close()


def run(action,req,client):
    if action!='website' or not client.checked:
        raise ValueError('请先核实店铺')
    row=client.row
    channel=row.get('browserChannel')
    if channel not in ('chrome','msedge','chromium') or not row.get('browserProfileDir'):
        raise ValueError('未登记专用浏览器')
    root=client.state
    directory=Path(row['browserProfileDir']).resolve()
    profiles=read_json(safe_join(root,'linker/shops.json'))['profiles']
    if (not directory.is_dir() or not directory.is_relative_to(root/'browser-profiles')
            or directory==root/'browser-profiles' or not unique_browser_directory(profiles,directory,row)):
        raise ValueError('专用目录不符')
    path,_=source_path('materials')
    sys.path.insert(0,str(path.parent))
    try:
        from playwright.sync_api import sync_playwright
        import pop_browser as adapter
        if Path(adapter.__file__).resolve().parent!=path.parent.resolve():
            raise ValueError('浏览器组件来源不符')
    except ImportError:
        raise ValueError('浏览器依赖未准备') from None
    finally:
        sys.path.pop(0)
    file=hashlib.sha256(str(directory).encode('utf8')).hexdigest()+'.lock'
    try:
        with FileLock(safe_join(root,'browser-locks/'+file),timeout=6),sync_playwright() as p:
            result=_collect(p,adapter,directory,None if channel=='chromium' else channel,row)
    except ValueError:
        raise
    except Exception:
        raise ValueError('浏览器未就绪或专用窗口正被使用') from None
    return _summarize(result)


def _summarize(result):
    gaps=[]
    for key in result:
        if not result[key]:gaps.append(key+':identity-or-data-unavailable')
    left=result['dashboard'].get('scores',{})
    right=result['analytics'].get('scores',{})
    shared=[k for k in SCORES if left.get(k)!=None and right.get(k)!=None]
    if not shared or not any(k.endswith('Score') for k in shared):
        gaps.append('缺可交叉验证的评分')
    conflict=[k for k in shared if Decimal(left[k])!=Decimal(right[k])]
    if conflict:gaps.append('两处评分不一致')
    tasks=result['dashboard'].get('pending',{})
    if not tasks or any(v is None for v in tasks.values()):gaps.append('缺待办数据或计数冲突')
    if result['analytics'].get('snapshotConflict'):gaps.append('同页摘要口径冲突')
    return dict(result,checkedKeys=shared,conflicts=conflict,gaps=gaps,status='partial' if gaps else 'checked',
                observedAt=datetime.now(timezone.utc).isoformat(timespec='seconds'))

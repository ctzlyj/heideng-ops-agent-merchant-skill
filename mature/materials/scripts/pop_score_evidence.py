"""Separate gallery evidence, search-material moderation, and an independently exported later score."""
from collections import Counter
from datetime import date
from pathlib import Path

from pop_score_report import parse_report
from pop_safety import atomic_json
from pop_title_io import read_json


def compare_exports(args):
    if date.fromisoformat(args.after_date) <= date.fromisoformat(args.before_date):
        raise ValueError('请提供平台下一天或更晚重新导出的诊断表')
    before, after = [parse_report(path, 'ALL') for path in (args.before, args.after)]
    if before['mode'] != 'sku' or after['mode'] != 'sku':
        raise ValueError('跨期核验需要含 SKU、SPU 和诊断问题的明细')
    target = {r['skuId']:r for r in after['rows']}
    rows = []
    for old in before['rows']:
        new = target.get(old['skuId'])
        found = bool(new and new['productId'] == old['productId'])
        rows.append({'skuId':old['skuId'], 'productId':old['productId'], 'beforeScore':old['score'],
                     'afterScore':new['score'] if found else None, 'status':'compared' if found else 'unreported',
                     'resolvedFactors': sorted(set(old['factors'])-set(new['factors'])) if found else [],
                     'remainingFactors':sorted(set(old['factors']) & set(new['factors'])) if found else [],
                     'newFactors':sorted(set(new['factors'])-set(old['factors'])) if found else []})
    path = args.output_dir / 'score-comparison.json'
    counts = dict(Counter(r['status'] for r in rows))
    atomic_json(path, {'beforeDate':args.before_date, 'afterDate':args.after_date,
                       'beforeHash':before['sourceHash'],'afterHash':after['sourceHash'], 'rows':rows})
    return {'status':'partial' if counts.get('unreported') else 'verified','counts':counts,
            'reportFile':str(path),'attribution':'仅对照两期导出，不归因于某次素材写入','platformWrites':0}


def _groups(material, name):
    groups = material.get(name)
    if not isinstance(groups, list):
        return {'status': 'unreported'}
    result = []
    keys = set()
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get('imageInfoList'), list):
            return {'status': 'unreported'}
        key = str(group.get('uuid') or '')
        if not key or key in keys:
            return {'status': 'unreported'}
        keys.add(key)
        positions = []
        for item in group['imageInfoList']:
            if not isinstance(item, dict) or not item.get('imgUrl'):
                return {'status':'unreported'}
            pos = str(item.get('orderSort') or '')
            if not pos.isdecimal() or int(pos) < 1 or int(pos) in positions:
                return {'status':'unreported'}
            positions.append(int(pos))
        result.append({'group':key,'positions':sorted(positions),'count':len(positions)})
    return {'status':'observed', 'groups':result, 'quality':'needs-image-review'}


def _search(index, pid, sid):
    rows = []
    for slot in (51, 52, 53):
        matches = index.get((pid,sid,slot), [])
        status = 'unreported'
        if len(matches) == 1:
            row = matches[0]
            status = {'3':'pending','4':'approved','5':'rejected'}.get(str(row.get('status')), 'unreported')
            if row.get('present') is False and row.get('status') is None:
                status = 'missing'
        result = {'slot':slot, 'status':status, 'scoreEffect':'unverified'}
        if len(matches) == 1 and matches[0].get('width') and matches[0].get('height'):
            result['observedSize'] = [matches[0]['width'],matches[0]['height']]
        rows.append(result)
    return rows


def check_images(args, report, agent):
    from pop_report_points import _shop
    from pop_sku_title_truth import _get
    client = agent.JdoClient(args.profile, args.output_dir / '.state' / 'jdo-runtime')
    shop = _shop(client, agent, args.expected_shop_name)
    snapshot = read_json(args.search_readback) if args.search_readback else None
    index = {}
    if snapshot is not None:
        if (not isinstance(snapshot, dict) or snapshot.get('success') is not True
                or any(str(snapshot.get(k) or '') != str(shop[k]) for k in ('shopId','venderId'))
                or not snapshot.get('observedAt') or not isinstance(snapshot.get('rows'), list)):
            raise ValueError('搜推槽位回执缺少成功状态、时间或同店身份')
        for row in snapshot['rows']:
            if not isinstance(row, dict):
                continue
            key = str(row.get('productId')), str(row.get('skuId')), str(row.get('materialType'))
            if key[2] in ('51','52','53'):
                index.setdefault((key[0],key[1],int(key[2])),[]).append(row)
    requested = {}
    for row in report['rows']:
        actions = set(row['issues']) & {'portrait','square','search'}
        if actions:
            requested.setdefault(row['productId'], []).append((row['skuId'], actions))
    evidence = []
    for pid, items in requested.items():
        data = _get(client, 'jdo-product-status', '/rest/sp-product/v0/products/{productId}',
                    {'productId':int(pid),'scene':'pop'})
        data = data if isinstance(data, dict) else {}
        info = data.get('productInfo') or {}
        owned = str(info.get('productId')) == pid and all(
            str(obj.get(k,shop[k])) == shop[k] for obj in (data,info) for k in ('shopId','venderId'))
        members = Counter(str(r.get('skuId')) for r in data.get('skuList') or [] if isinstance(r,dict)
                          and str(r.get('productId',pid)) == pid)
        material = data.get('material') or {}
        for sid, actions in items:
            row = {'productId':pid,'skuId':sid,'ownership':'verified' if owned and members[sid]==1 else 'unverified'}
            if row['ownership'] == 'verified':
                for action,field in (('portrait','rectangleImages'),('square','mainImages')):
                    if action in actions:
                        row[field] = _groups(material, field)
                if 'search' in actions:
                    row['searchSlots'] = _search(index,pid,sid)
            evidence.append(row)
    if _shop(client, agent, args.expected_shop_name) != shop:
        raise ValueError('核对图片期间店铺身份改变')
    path = Path(args.output_dir) / 'score-image-evidence.json'
    atomic_json(path, {'shop':shop,'selectionHash':report['selectionHash'],'rows':evidence})
    unknown = sum(row['ownership'] != 'verified' or any(row.get(k,{}).get('status')=='unreported'
                  for k in ('mainImages','rectangleImages')) or any(s['status']=='unreported' for s in row.get('searchSlots',()))
                  for row in evidence)
    return {'status':'partial' if unknown else 'verified','unverifiedRows':unknown,'rows':len(evidence),
            'reportFile':str(path),'scope':'商品图组位置与槽位读数，审核状态和次日评分另列','platformWrites':0}

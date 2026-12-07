"""Resume the exact SKU selling-point rows from a score report using official POP material receipts."""
from collections import Counter
from pathlib import Path
import os
from subprocess import TimeoutExpired

from pop_safety import atomic_json
from pop_title_io import FileLock, read_json


def _shop(client, agent, expected):
    evidence = client.seller_info()
    if not (evidence.get('success') and evidence.get('active') and evidence.get('isPop')
            and evidence.get('whitelistMatch', True) and evidence.get('shopName') == expected):
        raise ValueError('当前店铺与本次卖点任务不一致')
    return agent._shop_identity(evidence)


def _catalogue(client, products, agent):
    catalogue, seen = {}, set()
    for group in agent._chunks(sorted(set(products)), 10):
        try:
            rows = client.skus(group)
        except (agent.JdoError, OSError, TimeoutExpired):
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            sid, pid = str(row.get('skuId') or ''), str(row.get('productId') or '')
            if sid in seen:
                catalogue.pop(sid, None)
                continue
            seen.add(sid)
            if pid in group and str(row.get('skuStatus') or row.get('status')) == '103':
                catalogue[sid] = (pid, str(row.get('skuName') or ''))
    return catalogue


def _slots(row, sid):
    items = row.get('materials')
    if not isinstance(items, list):
        raise ValueError('卖点列表无法确认')
    slots = {}
    for item in items:
        if (not isinstance(item, dict) or str(item.get('materialType')) != '1002'
                or str(item.get('skuId', sid)) != sid):
            raise ValueError('卖点响应结构或 SKU 归属异常')
        order = int(item['order'])
        content = (item.get('textMaterial') or {}).get('contents')
        if order <= 0 or order in slots or not isinstance(content, list) or not content or not all(isinstance(x, str) and x.strip() for x in content):
            raise ValueError('卖点位置或文案不完整')
        slots[order] = {'values': content, 'audit': str(item.get('status') or '')}
    return slots


def _read(client, owners, agent):
    try:
        rows = client.sku_materials(owners, [1002], 2)
    except (agent.JdoError, OSError, TimeoutExpired, ValueError):
        return {}
    result, seen = {}, set()
    if not isinstance(rows, list):
        return result
    for row in rows:
        if not isinstance(row, dict):
            continue
        sid = str(row.get('skuId') or '')
        if sid not in owners:
            continue
        if sid in seen:
            result.pop(sid, None)
            continue
        seen.add(sid)
        if str(row.get('productId', owners[sid])) != owners[sid]:
            continue
        try:
            result[sid] = _slots(row, sid)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return result


def _state(slots, receipt):
    if slots is None:
        return 'read-unverified'
    if receipt:
        expected = receipt['expected']
        if any(int(o) not in slots or slots[int(o)]['values'] != words for o, words in expected.items()):
            return 'submitted-needs-reconciliation'
    audits = {s['audit'] for s in slots.values()}
    if audits - {'3', '4'}:
        return 'needs-review'
    if '3' in audits:
        return 'pending-review'
    distinct = {v.strip() for s in slots.values() for v in s['values']}
    if len(distinct) >= 3:
        return 'verified'
    return 'needs-candidates' if not receipt else 'submitted-needs-reconciliation'


def _additions(slots, candidates, agent):
    if not isinstance(candidates, list):
        return {}
    known = {v.strip() for slot in slots.values() for v in slot['values']}
    proposed = {}
    free = iter(n for n in range(1, 4) if n not in slots)
    for word in candidates:
        if not isinstance(word, str) or word.strip() in known:
            continue
        word = word.strip()
        try:
            agent.validate_selling_point(word)
        except ValueError:
            continue
        position = next(free, None)
        if position is None:
            break
        proposed[position] = word
        known.add(word)
        if len(known) >= 3:
            return proposed
    return {}


def maintain(args, report, agent):
    if report['mode'] != 'sku' or set(report['selectedActions']) - {'selling-points'}:
        raise ValueError('卖点续办需要逐 SKU 诊断明细，并选择卖点文案')
    owners = {row['skuId']: row['productId'] for row in report['rows'] if 'selling-points' in row['issues']}
    if not owners:
        return {'status': 'verified', 'total': 0, 'platformWrites': 0}
    if args.recheck and args.confirm:
        raise ValueError('复查只读取证，请省略 --confirm')
    inputs = read_json(args.candidates, {}) if args.candidates else {}
    if not isinstance(inputs, dict) or set(inputs) - set(owners):
        raise ValueError('候选文案与本次 SKU 范围不一致')
    root = Path(args.output_dir) / 'selling-points'
    client = agent.JdoClient(args.profile, root / 'jdo-runtime')
    model = None
    with FileLock(root / 'scope.lock'):
        shop = _shop(client, agent, args.expected_shop_name)
        scope = {'shop': shop, 'profile': args.profile, 'selectionHash': report['selectionHash']}
        if read_json(root / 'scope.json', scope) != scope:
            raise ValueError('任务目录已绑定其他店铺或诊断范围')
        atomic_json(root / 'scope.json', scope)
        done_file = root / 'verified.json'
        done = read_json(done_file, {})
        if not isinstance(done, dict) or not set(done) <= set(owners) or any(owners[sid] != pid for sid, pid in done.items()):
            raise ValueError('卖点检查点不属于本任务')
        if args.recheck:
            done = {}
        states = dict.fromkeys(done, 'verified')
        remaining = [sid for sid in owners if sid not in done]
        catalogue = _catalogue(client, (owners[sid] for sid in remaining), agent)
        writes = 0
        try:
            for batch in agent._chunks(remaining, 50):
                eligible = {sid: owners[sid] for sid in batch if catalogue.get(sid, (None,))[0] == owners[sid]}
                current = _read(client, eligible, agent) if eligible else {}
                receipts = {sid: read_json(root / 'receipts' / (sid + '.json')) for sid in batch}
                staged = {}
                for sid in batch:
                    if sid not in eligible:
                        states[sid] = 'sku-ownership-unverified'
                        continue
                    slots = current.get(sid)
                    states[sid] = _state(slots, receipts[sid])
                    if not args.confirm or states[sid] != 'needs-candidates':
                        continue
                    words = inputs.get(sid)
                    if words is None and args.allow_text_model and catalogue[sid][1]:
                        if not agent.PROVIDER.text_endpoint:
                            states[sid] = 'host-text-candidates-required'
                            continue
                        if model is None:
                            key = os.environ.get(agent.PROVIDER.api_key_env)
                            if not key:
                                raise ValueError('当前宿主未提供已授权的文本模型，可沿原任务提交 SKU 候选')
                            model = agent.ModelClient(key, text_model='auto')
                        try:
                            words = model.selling_points(catalogue[sid][1])
                        except (RuntimeError, ValueError, OSError, TimeoutExpired):
                            states[sid] = 'candidate-generation-incomplete'
                            continue
                    additions = _additions(slots, words, agent)
                    if additions:
                        staged[sid] = additions
                if staged:
                    if _shop(client, agent, args.expected_shop_name) != shop:
                        raise ValueError('提交前店铺身份改变')
                    latest_catalogue = _catalogue(client, [owners[sid] for sid in staged], agent)
                    latest = _read(client, {sid: owners[sid] for sid in staged}, agent)
                    rows = []
                    for sid, additions in staged.items():
                        if latest_catalogue.get(sid) != catalogue[sid] or latest.get(sid) != current[sid]:
                            states[sid] = 'changed-before-submit'
                            continue
                        expected = {str(o): v['values'] for o, v in current[sid].items()}
                        expected.update({str(o): [v] for o, v in additions.items()})
                        changes = additions
                        if len(additions) == 1:
                            # The official POP type 1002 accepts groups of two or three. Keep existing values in place.
                            if set(expected) != {'1', '2', '3'} or any(len(v) != 1 for v in expected.values()):
                                states[sid] = 'needs-review'
                                continue
                            changes = {int(o): values[0] for o, values in expected.items()}
                        receipts[sid] = {'expected': expected, 'skuId': sid, 'productId': owners[sid]}
                        rows.append({'skuId': int(sid), 'productId': int(owners[sid]),
                                     'materials': [agent._binding_material(1002, o, v, sid) for o, v in sorted(changes.items())]})
                    if rows:
                        # Reserve before the network call. An interrupted or ambiguous POST is only read back.
                        for row in rows:
                            sid = str(row['skuId'])
                            atomic_json(root / 'receipts' / (sid + '.json'), receipts[sid])
                        writes += 1
                        try:
                            client.bind_sku_materials({'skuMaterials': rows})
                        except (agent.JdoError, OSError, TimeoutExpired):
                            pass
                        targets = {str(r['skuId']): str(r['productId']) for r in rows}
                        after = _read(client, targets, agent)
                        for sid in targets:
                            states[sid] = _state(after.get(sid), receipts[sid])
                for sid in batch:
                    if states.get(sid) == 'verified':
                        done[sid] = owners[sid]
                atomic_json(done_file, done)
                atomic_json(root / 'progress.json', {'total':len(owners), 'checked':len(states),
                            'remaining':len(owners)-len(states), 'counts':dict(Counter(states.values()))})
        finally:
            if model is not None:
                model.close()
        counts = dict(Counter(states.values()))
        status = 'verified' if counts.get('verified') == len(owners) else ('partial' if args.confirm else 'planned')
        report_file = root / 'readback.json'
        atomic_json(report_file, {'scope': scope, 'bySku': states, 'counts': counts})
        return {'status': status, 'total': len(owners), 'counts': counts, 'platformWrites': writes,
                'reportFile': str(report_file), 'scoreRecalculation': 'awaiting-platform'}

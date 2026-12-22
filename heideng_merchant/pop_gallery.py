"""Publish a reviewed main image to the authorized gallery slots and reconcile its receipt."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from .refresh_storage import atomic_json, read_json
from .refresh_storage import gallery_write_directory as location, product_image_lock


PUBLIC_GROUP = '0000000000'


def snapshot(detail, pid):
    product = detail.get('productInfo') or {}
    if str(product.get('productId')) != str(pid):
        raise ValueError('商品编辑详情与目标 SPU 不一致')
    groups = {}
    for group in (detail.get('material') or {}).get('mainImages') or []:
        gid = str(group.get('uuid') or '')
        images = sorted(group.get('imageInfoList') or [], key=lambda row: int(row.get('orderSort') or 0))
        orders = [int(row.get('orderSort') or 0) for row in images]
        urls = [row.get('imgUrl') for row in images]
        if not gid or gid in groups or orders != list(range(1, len(images) + 1)) or not all(urls):
            raise ValueError('图组身份、原图或图位顺序不完整')
        groups[gid] = urls
    skus = {}
    for row in detail.get('skuList') or []:
        sid = str(row.get('skuId') or '')
        if not sid.isdecimal() or sid in skus or str(row.get('productId', pid)) != str(pid):
            raise ValueError('SKU 身份缺失、重复或与商品不符')
        skus[sid] = {'price': (row.get('priceInfo') or {}).get('jdPrice'),
                     'uuid': str(row.get('uuid') or ''), 'attributes': row.get('saleAttrs') or []}
    if not groups or not skus:
        raise ValueError('缺少完整的图组与 SKU 清单')
    return {'groups': groups, 'skus': skus, 'categoryId': product['categoryDetail']['lastCategoryId']}


def gallery_owners(state):
    groups, rows = state['groups'], state['skus']
    group_ids = set(groups)
    owners = {}
    for sid, row in rows.items():
        attrs = row['attributes']
        first = [attr for attr in attrs if str(attr.get('dim')) == '1'
                 or (len(attrs) == 1 and attr.get('dim') in ('', None))]
        # The apply-detail gallery binds a direct SKU ID or the first sale dimension's
        # attrValues. SKU uuid addresses specification images, and mappingId belongs
        # to the edit schema. Neither alone identifies a gallery in this response.
        evidence = {sid}
        for attr in first:
            evidence.add(str(attr.get('attrValues') or ''))
        candidates = (evidence & group_ids) - {PUBLIC_GROUP}
        if not candidates and group_ids == {PUBLIC_GROUP}:
            candidates = {PUBLIC_GROUP}
        if len(candidates) != 1:
            raise ValueError(f'SKU {sid} 的主图归属未能唯一核验，请查同商品编辑回执')
        owners[sid] = candidates.pop()
    return owners


def pilot_group(state, sku):
    if sku not in state['skus']:
        raise ValueError('试发 SKU 不属于本店此商品')
    owners = gallery_owners(state)
    gid = owners[sku]
    affected = sorted(sid for sid in owners if owners[sid] == gid)
    if affected != [sku]:
        raise ValueError('该图组会同时影响其他规格，单 SKU 试发需要独立图组。共用 SKU：' + ', '.join(affected))
    if not state['groups'][gid]:
        raise ValueError('目标图组缺少当前首图')
    return gid


def first_image_scope(state, groups, clean_url):
    """Describe the first slots in edit metadata; source matches alone never establish a SKU write."""
    groups = set(groups)
    public = PUBLIC_GROUP in groups
    result = {'selectedFirstGroups': sorted(groups), 'includesPublicGallery': public,
              'consumerPageStatus': 'unchecked'}
    sample_sku = next(iter(state['skus']))
    result['viewingSku'] = {'skuId':sample_sku, 'buyerUrl':f'https://item.jd.com/{sample_sku}.html'}
    try:
        owners = gallery_owners(state)
    except ValueError:
        return {**result, 'ownershipStatus': 'unverified', 'mappedSkuIds': None}
    mapped = sorted(sku for sku, group in owners.items() if group in groups)
    result.update(ownershipStatus='verified-in-edit-detail', mappedSkuIds=mapped)
    if len(groups) == 1 and len(mapped) == 1 and (not public or len(owners) == 1):
        result.update(skuId=mapped[0], buyerUrl=f'https://item.jd.com/{mapped[0]}.html')
    if public and len(groups) == 1 and state['groups'][PUBLIC_GROUP]:
        original = clean_url(state['groups'][PUBLIC_GROUP][0])
        by_group = {}
        for sku, group in owners.items():
            by_group.setdefault(group, []).append(sku)
        candidates = sorted(skus[0] for group, skus in by_group.items()
                            if group != PUBLIC_GROUP and len(skus) == 1 and state['groups'][group]
                            and clean_url(state['groups'][group][0]) == original)
        result['matchingSourceCandidates'] = [
            {'skuId':sku, 'buyerUrl':f'https://item.jd.com/{sku}.html'} for sku in candidates]
        if len(candidates) == 1:
            result['viewingSku'] = result['matchingSourceCandidates'][0]
    return result


def patch_body(pid, state, changes):
    """PATCH consumes images in sequence. Send only the required prefix of affected groups."""
    expected = deepcopy(state)
    operations = []
    count = 0
    for gid, positions in changes.items():
        gallery = expected['groups'][gid]
        for position, (old, new) in positions.items():
            if not 1 <= position <= min(len(gallery), 9) or gallery[position - 1] != old or not new:
                raise ValueError('目标图位或原图已变化，请重新核对本次范围')
            gallery[position - 1] = new
            count += 1
        values = []
        for position, url in enumerate(gallery[:max(positions)], 1):
            values.append({'componentCode': 'img', 'inputType': 'multiText', 'properties': [
                {'key': 'colorId', 'value': gid}, {'key': 'imgUrl', 'value': url},
                {'key': 'imgRefId', 'value': gid}, {'key': 'orderSort', 'value': str(position)}]})
        component = {'componentCode': 'WareSkuImg', 'inputType': 'multiText', 'value': values}
        operations.append({'path': 'product', 'value': json.dumps(component, ensure_ascii=False, separators=(',', ':'))})
    if not count:
        raise ValueError('没有匹配到本次要更换的图位')
    body = {'applyId': str(pid), 'opType': 3, 'scene': 'pop',
            'productInfo': {'productId': pid, 'categoryDetail': {'lastCategoryId': int(state['categoryId'])}},
            'productApplyDTO': {'id': str(pid)}, 'patchOperationList': operations}
    return body, expected


def _touched_slots(record):
    """Return {gid: {1-based positions}} actually targeted by this PATCH receipt."""
    raw = record.get('touchedSlots')
    if isinstance(raw, dict) and raw:
        parsed = {}
        for gid, positions in raw.items():
            if isinstance(positions, (list, tuple, set)):
                vals = {int(p) for p in positions if int(p) >= 1}
                if vals:
                    parsed[str(gid)] = vals
        if parsed:
            return parsed
    directory = Path(record.get('directory') or '')
    pid = (record.get('summary') or {}).get('productId')
    for candidate in (directory / 'request.json', directory / f'patch_{pid}.json'):
        if candidate.is_file():
            try:
                body = read_json(candidate)
                parsed = {}
                for op in (body or {}).get('patchOperationList') or []:
                    items = json.loads(op.get('value') or '{}').get('value') or []
                    for item in items:
                        props = {p['key']: p['value'] for p in item.get('properties') or []}
                        gid = str(props.get('colorId') or '')
                        pos = int(props.get('orderSort') or 0)
                        if gid and pos >= 1:
                            parsed.setdefault(gid, set()).add(pos)
                if parsed:
                    return parsed
            except (AttributeError, KeyError, TypeError, ValueError, OSError):
                pass
    before_groups = (record.get('before') or {}).get('groups') or {}
    expected_groups = (record.get('expected') or {}).get('groups') or {}
    diff = {}
    for gid, urls in expected_groups.items():
        prev = before_groups.get(gid) or []
        for idx, url in enumerate(urls, 1):
            if idx > len(prev) or prev[idx - 1] != url:
                diff.setdefault(str(gid), set()).add(idx)
    return diff or None


def gallery_readback(expected, actual, *, touched_slots=None):
    """Compare the persisted slot/SKU contract and explain exactly what differed."""
    differences = {}
    untouched_drift = []

    def note(field, identity):
        entry = differences.setdefault(field, {'count': 0, 'examples': []})
        entry['count'] += 1
        if len(entry['examples']) < 5:
            entry['examples'].append(identity)

    if expected['categoryId'] != actual['categoryId']:
        note('categoryId', 'product')
    if touched_slots:
        for gid in sorted(touched_slots):
            if gid not in expected['groups'] or gid not in actual['groups']:
                note('galleryGroup', gid)
                continue
            old, new = expected['groups'][gid], actual['groups'][gid]
            for pos_1 in sorted(touched_slots[gid]):
                pos = pos_1 - 1
                if pos >= len(old) or pos >= len(new) or old[pos] != new[pos]:
                    note('gallerySlot', f'{gid}/{pos_1}')
        for gid in sorted(expected['groups'].keys() | actual['groups'].keys()):
            touched = touched_slots.get(gid) or set()
            if gid not in expected['groups'] or gid not in actual['groups']:
                if not touched:
                    untouched_drift.append(f'group:{gid}')
                continue
            old, new = expected['groups'][gid], actual['groups'][gid]
            for pos in range(max(len(old), len(new))):
                if (pos + 1) in touched:
                    continue
                if pos >= len(old) or pos >= len(new) or old[pos] != new[pos]:
                    untouched_drift.append(f'{gid}/{pos + 1}')
    else:
        for gid in sorted(expected['groups'].keys() | actual['groups'].keys()):
            if gid not in expected['groups'] or gid not in actual['groups']:
                note('galleryGroup', gid)
                continue
            old, new = expected['groups'][gid], actual['groups'][gid]
            for pos in range(max(len(old), len(new))):
                if pos >= len(old) or pos >= len(new) or old[pos] != new[pos]:
                    note('gallerySlot', f'{gid}/{pos + 1}')

    omitted = set()
    for sid in sorted(expected['skus'].keys() | actual['skus'].keys()):
        if sid not in expected['skus'] or sid not in actual['skus']:
            note('skuId', sid)
            continue
        old, new = expected['skus'][sid], actual['skus'][sid]
        for field in ('price', 'uuid'):
            if old[field] != new[field]:
                note(field, sid)
        if old['attributes'] == new['attributes']:
            continue
        if len(old['attributes']) != len(new['attributes']):
            note('saleAttrs', sid)
            continue
        for original, current in zip(old['attributes'], new['attributes']):
            for field in original.keys() | current.keys():
                if field == 'mappingId':
                    if original.get(field) == current.get(field):
                        continue
                    if current.get(field) in (None, ''):
                        omitted.add(sid)
                        continue
                elif field in original and field in current and original[field] == current[field]:
                    continue
                note('saleAttrs.' + field, sid)

    # In an edit-detail read the platform can omit the former edit-schema mappingId.
    # Accept that omission only when the actual gallery owner is independently proven.
    if omitted:
        try:
            before_owners = gallery_owners(expected)
            after_owners = gallery_owners(actual)
        except ValueError:
            before_owners, after_owners = {}, {}
        for sid in sorted(omitted):
            if not before_owners.get(sid) or before_owners[sid] != after_owners.get(sid):
                note('saleAttrs.mappingId/owner-unverified', sid)
    result = {
        'fieldDifferences': differences,
        'mappingIdOmittedSkuCount': len(omitted),
        'problems': [f"{field} 差异 {entry['count']} 处（{', '.join(entry['examples'])}）"
                     for field, entry in differences.items()],
    }
    if untouched_drift:
        result['untouchedGalleryDrift'] = {
            'count': len(untouched_drift),
            'examples': untouched_drift[:10],
        }
    return result


def checked_result(record, state, *, recovered=False, touched_only=False):
    touched = _touched_slots(record) if touched_only else None
    evidence = gallery_readback(record['expected'], state, touched_slots=touched)
    matches = not evidence['problems']
    return {**record['summary'], 'ok': matches,
            'status': 'verified-in-edit-detail' if matches else 'awaiting-readback',
            **evidence,
            'consumerPageStatus': 'unchecked', 'reconciled': recovered,
            'checkedAt': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'receipt': record['directory']}


def require_available_draft(detail):
    if str((detail.get('applyInfo') or {}).get('draftComputeStatus')) == '1':
        raise ValueError('本商品已有在审申请，请先回查原申请，尚未发起新写入')


def check_old_body(path, state, pid):
    """Earlier versions persisted the PATCH body before dispatch, without a status."""
    if not path.exists():
        return
    body = read_json(path)
    try:
        same_product = str(body.get('applyId')) == str(pid) and int(body['opType']) == 3
        entries = [json.loads(op['value'])['value'] for op in body['patchOperationList']]
        if not same_product or not entries or not all(entries):
            raise ValueError()
        for images in entries:
            for item in images:
                props = {p['key']: p['value'] for p in item['properties']}
                pos = int(props['orderSort'])
                if pos < 1 or state['groups'][props['colorId']][pos - 1] != props['imgUrl']:
                    raise ValueError()
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise ValueError('旧主图提交体尚未与当前编辑详情对上，请先核验这次原提交：' + str(path)) from None


def verify_receipt_store(record, identity):
    if record:
        store = record.get('shopIdentity') or {}
        if (any(str(store.get(k) or '') != str(identity.get(k) or '') for k in ('profile', 'shopName', 'venderId'))
                or (store.get('shopId') and str(store['shopId']) != str(identity.get('shopId') or ''))):
            raise ValueError('原图文回执属于其他店铺或 Profile，请用原任务身份核验')


def prior_result(root, current, state, request, reconcile):
    if not current:
        if reconcile:
            raise ValueError('此商品没有可回查的主图提交回执')
        return None
    same = request == current['request']
    if current['status'] == 'rejected':
        if same or reconcile:
            return {**current['summary'], 'status': 'rejected', 'ok': False, 'replayed': False,
                    'platformCode': current['platformCode'], 'receipt': current['directory']}
        return None
    if not reconcile and current['status'] == 'verified' and not same:
        return None
    result = checked_result(current, state, recovered=True, touched_only=True)
    if result['ok']:
        atomic_json(root / 'current.json', {**current, 'status': 'verified'})
        atomic_json(Path(current['directory']) / 'readback.json', result)
    if not same and not reconcile:
        # A different request met an earlier unknown write. Do not report that new request as applied.
        result.update(ok=False, originalStatus=result['status'], status='prior-edit-recovered' if result['ok'] else 'prior-edit-pending',
                      newRequestApplied=False)
    return result


def reconcile_gallery(cli, read_detail, identity, pid):
    """Read-only reconciliation for an existing gallery PATCH receipt by touched slots."""
    root = location(cli, identity, pid)
    with product_image_lock(root, identity, pid):
        live = snapshot(read_detail(pid), pid)
        current = read_json(root / 'current.json')
        verify_receipt_store(current, identity)
        return prior_result(root, current, live, None, True)


def submit(cli, read_detail, root, pid, state, changes, summary, request, identity, body_dir=None):
    body, expected = patch_body(pid, state, changes)
    directory = root / 'attempts' / uuid4().hex
    body_path = directory / ('request.json' if body_dir is not None else f'patch_{pid}.json')
    atomic_json(body_path, body)
    if body_dir is not None:
        atomic_json(Path(body_dir) / f'patch_{pid}.json', body)
    summary = {'productId': pid, 'changedSlots': sum(len(slots) for slots in changes.values()), **summary}
    touched = {str(gid): sorted(int(pos) for pos in positions) for gid, positions in changes.items()}
    record = {'status': 'submitting', 'request': request, 'summary': summary, 'before': state, 'expected': expected,
              'touchedSlots': touched, 'shopIdentity': identity, 'directory': str(directory)}
    atomic_json(directory / 'intent.json', record)
    atomic_json(root / 'current.json', record)
    try:
        response = cli.run_jdo_large(url='/rest/sp-product/v0/product-applies/{applyId}', method='PATCH', body_path=body_path,
                                     params={'applyId': str(pid)}, skill_id='jdo-product-update', yes=True)
    except Exception as exc:
        code = str(exc).split(maxsplit=1)[0] if str(exc) else ''
        if isinstance(exc, getattr(cli, 'JdoError', ())) and code.isdecimal() and len(code) >= 6:
            rejected = {**record, 'status': 'rejected', 'platformCode': code}
            atomic_json(directory / 'rejection.json', rejected)
            atomic_json(root / 'current.json', rejected)
        raise
    atomic_json(directory / 'response.json', response)
    if request['mode'] == 'url-map':
        record['summary'] = {**summary, 'submit': response.get('data')}
    result = checked_result(record, snapshot(read_detail(pid), pid))
    atomic_json(directory / 'readback.json', result)
    atomic_json(root / 'current.json', {**record, 'status': 'verified' if result['ok'] else 'submitted'})
    return result


def frozen_patch(cli, read_detail, identity, pid, frozen_detail, mapping, positions, max_position, body_dir,
                 clean_url, selected_slots=None, *, before_dispatch=None):
    """Reuse a refresh plan's deduplicated assets only in the originally selected positions."""
    root = location(cli, identity, pid)
    with product_image_lock(root, identity, pid):
        original = snapshot(frozen_detail, pid)
        detail = read_detail(pid)
        live = snapshot(detail, pid)
        changes = {}
        used = set()
        exact = None
        if selected_slots is not None:
            exact = {}
            for slot in selected_slots:
                address = (str(slot['group']), int(slot['position']))
                url = clean_url(slot['url'])
                if address in exact or url not in mapping:
                    raise ValueError('批准图位重复或缺少对应的原图上传回执')
                exact[address] = url
        for gid, urls in original['groups'].items():
            for pos, old in enumerate(urls, 1):
                key = clean_url(old)
                if exact is not None and exact.get((gid, pos)) != key:
                    continue
                if pos <= min(max_position, 9) and (not positions or pos in positions) and key in mapping:
                    changes.setdefault(gid, {})[pos] = (old, mapping[key])
                    used.add(key)
        count = sum(len(slots) for slots in changes.values())
        if used != set(mapping) or (exact is not None and count != len(exact)):
            raise ValueError('上传回执与冻结图位、原图地址无法一一对应')
        _, expected = patch_body(pid, original, changes)
        first_groups = [group for group, slots in changes.items() if 1 in slots]
        summary = {'replaced': len(used)}
        if first_groups:
            summary['firstImageScope'] = first_image_scope(original, first_groups, clean_url)
        request = {'mode': 'refresh', 'mapping': mapping, 'run': str(Path(body_dir).resolve()),
                   'positions': sorted(positions), 'maxPosition': max_position}
        if exact is not None:
            request['selectedSlots'] = [[gid, pos, url] for (gid, pos), url in sorted(exact.items())]
        current = read_json(root / 'current.json')
        verify_receipt_store(current, identity)
        previous = prior_result(root, current, live, request, False)
        if previous is not None and previous.get('status') != 'prior-edit-recovered':
            return previous
        evidence = gallery_readback(expected, live)
        if not evidence['problems']:
            return {'productId': pid, 'ok': True, 'status': 'verified-in-edit-detail', 'reconciled': True,
                    'consumerPageStatus': 'unchecked', 'changedSlots': count, **summary, **evidence}
        legacy = Path(body_dir) / f'patch_{pid}.json'
        if legacy.exists() and (not current or current['request'] != request):
            raise ValueError('原刷新任务留有提交体，当前图组与原计划尚未完全对上，请先对账：' + str(legacy))
        if before_dispatch is not None:
            before_dispatch(identity, pid)
        require_available_draft(detail)
        baseline = gallery_readback(original, live)
        if baseline['problems']:
            return {'productId': pid, 'status': 'frozen-state-changed', 'ok': False, 'writes': 0,
                    'consumerPageStatus': 'unchecked', **baseline}
        return submit(cli, read_detail, root, pid, live, changes, summary, request, identity, body_dir)

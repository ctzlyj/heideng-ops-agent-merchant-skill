"""Inventory and scope checks shared by the internal and merchant POP audits."""
from concurrent.futures import ThreadPoolExecutor
from subprocess import TimeoutExpired


def _id(row, key):
    return str(row.get(key) or '').strip()


def _read_siblings(client, products, workers):
    groups = [products[i:i + 10] for i in range(0, len(products), 10)]
    siblings = []
    seen = set()
    with ThreadPoolExecutor(max_workers=min(workers, max(len(groups), 1))) as reader:
        for group, rows in zip(groups, reader.map(client.skus, groups)):
            for row in rows:
                sku = _id(row, 'skuId')
                if _id(row, 'productId') not in group:
                    raise ValueError('coverage SKU lookup returned an out-of-scope product')
                if not sku or sku in seen:
                    raise ValueError('coverage inventory contains empty or duplicate SKU IDs')
                seen.add(sku)
                siblings.append(row)
    return siblings


def _online(rows):
    return [r for r in rows if int(r.get('skuStatus') or r.get('status') or 0) == 103]


def _scope_key(rows):
    return {(_id(r, 'productId'), _id(r, 'skuId'), int(r.get('skuStatus') or r.get('status') or 0)) for r in rows}


def audit_inventory(client, list_products, *, product_ids=None, authorized_sku_ids=None, workers=8):
    """Read exact siblings when scoped. Keep the whole-shop census for unscoped callers."""
    scoped = product_ids is not None
    if scoped:
        products = list(dict.fromkeys(str(pid).strip() for pid in product_ids))
        if not products or not all(products):
            raise ValueError('coverage requires a nonempty target product scope')
    else:
        products = [_id(row, 'productId') for row in list_products()]
    siblings = _read_siblings(client, products, workers)
    online = _online(siblings)
    if scoped and {_id(row, 'productId') for row in online} != set(products):
        raise ValueError('target product has no verified on-sale SKUs in this shop')
    if authorized_sku_ids is not None:
        allowed = set(map(str, authorized_sku_ids))
        if not allowed or not allowed.issubset({_id(r, 'skuId') for r in online}):
            raise ValueError('one or more frozen SKUs could not be verified on sale')
        online = [row for row in online if _id(row, 'skuId') in allowed]

    def verify():
        if scoped:
            if _scope_key(siblings) != _scope_key(_read_siblings(client, products, workers)):
                raise ValueError('target product SKU scope changed during coverage audit')
        elif {_id(row, 'productId') for row in list_products()} != set(products):
            raise ValueError('on-sale product scope changed during coverage audit')

    return products, siblings, online, verify


def material_rows(payload, error_type):
    rows = payload.get('data')
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise error_type('SKU 素材查询未返回有效列表')
    # The official successful ID-only echo means no binding in this request's lane.
    # The caller still validates exact membership and rejects duplicates/mismatched ownership.
    if payload.get('success') is False or payload.get('errorList') or payload.get('errors'):
        raise error_type('SKU 素材查询回执失败，不得推定空槽')
    def normalize(row):
        if 'materials' in row:
            return row
        valid = (payload.get('success') is True and str(row.get('skuId','')).isdecimal()
                 and int(row['skuId']) > 0 and set(row) <= {'skuId','productId'})
        return {**row, 'materials':[] if valid else None, 'materialEvidence':'official-empty-identity-echo' if valid else 'unreported'}
    return [normalize(row) for row in rows]


def confirmed_binding(request, state):
    """A frozen run may reuse its exact earlier approved receipt for the same request."""
    saved = state.get('jobs', {}).get(request['spuId'], {}).get('material_bindings', {}).get(str(request['materialType']), {})
    original = saved.get('request') or {}
    return (saved.get('status') == 'approved' and bool(request.get('fingerprint'))
            and saved.get('fingerprint') == original.get('fingerprint') == request['fingerprint']
            and original.get('skuIds') == request.get('skuIds')
            and original.get('body') == request.get('body'))


def read_request_materials(client, requests, error_type, *, workers=8, unavailable_errors=()):
    """Read the exact SKU/type pairs needed to decide these binding requests."""
    requirements = {}
    for request in requests:
        kind = int(request['materialType'])
        for sku in request['skuIds']:
            requirements.setdefault(str(sku), set()).add(kind)
    gaps = {}
    snapshot = read_materials(client, requirements, error_type, read_gaps=gaps,
                              workers=workers, requirements=requirements, unavailable_errors=unavailable_errors)
    return snapshot, gaps


def request_has_read_gap(request, gaps):
    kind = int(request['materialType'])
    return any(kind in gaps.get(str(sku), ()) for sku in request['skuIds'])


def read_materials(client, identifiers, error_type, *, read_gaps=None, workers=8, requirements=None, unavailable_errors=(), checkpoint=None, owners=None):
    """Keep each SKU bound to its requested image/text types and official query scope."""
    groups = {}
    materials = {}
    for sku in dict.fromkeys(map(str, identifiers)):
        materials[sku] = []
        requested = requirements[sku] if requirements is not None else (31, 32, 33, 36, 1002)
        for supported, scope in (((31, 32, 33, 36), 1), ((1002,), 2)):
            kinds = tuple(kind for kind in supported if kind in requested)
            if kinds:
                groups.setdefault((kinds, scope), []).append(sku)
        if set(requested) - {31, 32, 33, 36, 1002}:
            raise ValueError('unsupported SKU material verification type')
    jobs = [(ids[start:start + 50], kinds, scope)
            for start in range(0, max(map(len, groups.values()), default=0), 50)
            for (kinds, scope), ids in groups.items() if start < len(ids)]
    def read(job):
        group, kinds, scope = job
        try:
            rows = client.sku_materials(group, kinds, scope)
            by_sku = {_id(row, 'skuId'): row for row in rows}
            if len(rows) != len(by_sku) or set(by_sku) - set(group):
                raise ValueError('SKU material verification returned unexpected or duplicate SKUs')
            def usable(row):
                if not isinstance(row, dict) or not isinstance(row.get('materials'), list):
                    return False
                if owners and 'productId' in row and str(row['productId']) != owners.get(_id(row,'skuId')):
                    return False
                return all(isinstance(m, dict) and str(m.get('materialType', '')).isdigit()
                           and int(m['materialType']) in kinds
                           and str(m.get('status', '')).isdigit()
                           and str(m.get('order', '')).isdigit() and int(m['order']) > 0
                           and ('skuId' not in m or str(m['skuId']) == _id(row, 'skuId')) for m in row['materials'])
            missing = [sku for sku in group if not usable(by_sku.get(sku))]
            if missing and read_gaps is None:
                raise ValueError('SKU material verification returned an incomplete SKU set')
            return [row for sku, row in by_sku.items() if sku not in missing], missing, False
        except (error_type, TimeoutExpired, OSError, ValueError, TypeError, KeyError) as exc:
            if read_gaps is None:
                raise
            return [], group, isinstance(exc, (TimeoutExpired, OSError, *unavailable_errors))

    from contextlib import nullcontext
    from concurrent.futures import wait, FIRST_COMPLETED
    with (checkpoint.session(jobs) if checkpoint else nullcontext()), ThreadPoolExecutor(max_workers=min(workers, max(len(jobs), 1))) as reader:
        # Refill on completion, keeping at most workers live. All checkpoint
        # access stays on this thread. A gap is never evidence of a missing slot.
        unavailable_pages = {}
        queue = iter(jobs)
        futures = {}
        while True:
            while len(futures) < workers:
                job = next(queue, None)
                if job is None:
                    break
                group, kinds, scope = job
                if checkpoint:
                    cached = checkpoint.cached_rows(group, kinds, scope)
                    for sku, row in cached.items():
                        materials[sku].extend(row['materials'])
                    group = [sku for sku in group if sku not in cached]
                    if not group:
                        continue
                if read_gaps is not None and unavailable_pages.get((kinds, scope), 0) >= workers:
                    for sku in group:
                        read_gaps.setdefault(sku, []).extend(kinds)
                else:
                    active = (group, kinds, scope)
                    futures[reader.submit(read, active)] = active
            if not futures:
                break
            completed, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in completed:
                group, kinds, scope = futures.pop(future)
                rows, missing, unavailable = future.result()
                if checkpoint:
                    checkpoint.record(group, kinds, scope, rows, missing)
                lane = (kinds, scope)
                unavailable_pages[lane] = unavailable_pages.get(lane, 0) + 1 if unavailable else 0
                for sku in missing:
                    read_gaps.setdefault(sku, []).extend(kinds)
                for row in rows:
                    materials[_id(row, 'skuId')].extend(row.get('materials') or [])
    return materials


def reconcile_binding_receipts(client, state, agent):
    """Recheck outstanding originals together, retaining each exact SKU list and write fingerprint."""
    from pop_safety import fingerprint, receipt_request
    verified, unresolved = [], []
    pending = []
    for spu, item in state.get('jobs', {}).items():
        for kind, receipt in (item.get('material_bindings') or {}).items():
            if not kind.isdigit() or receipt.get('status') not in {'intent', 'unknown', 'submitted', 'pending'}:
                continue
            request = receipt_request(spu, kind, receipt)
            reason = None
            if not isinstance(request, dict):
                reason = 'Original exact request unavailable'
            else:
                ids = [str(sku) for sku in (request.get('skuIds') or [])]
                body = request.get('body') or {}
                rows = body.get('skuMaterials') if isinstance(body, dict) else None
                if (not ids or len(ids) != len(set(ids)) or str(request.get('materialType')) != kind
                        or str(request.get('spuId', spu)) != str(spu)
                        or (item.get('sku_ids') and not set(ids).issubset(map(str,item['sku_ids'])))
                        or not isinstance(rows,list) or len(rows) != len(ids)
                        or {str(r.get('skuId')) for r in rows if isinstance(r,dict)} != set(ids)):
                    reason = 'Original binding scope incomplete'
                elif any(value and value != fingerprint(body)
                         for value in (request.get('fingerprint'),receipt.get('fingerprint'))):
                    reason = 'Saved request fingerprint mismatch'
            if reason:
                receipt.update(status='unknown', reason=reason)
                unresolved.append({'spuId':spu, 'materialType':int(kind), 'reason':reason})
                continue
            pending.append((spu, kind, receipt, request))
    reads, gaps = read_request_materials(client, (r for _,_,_,r in pending), agent.JdoError,
                                          workers=agent.READ_CONCURRENCY, unavailable_errors=(agent.JdoUnavailableError,))
    for spu, kind, receipt, request in pending:
        if request_has_read_gap(request, gaps):
            status, reason = 'unknown', 'Exact platform readback unavailable or incomplete'
        else:
            try:
                status, reason = agent._evaluate_binding_request(request, reads)
                status = {'mismatch':'unknown', 'failed':'rejected'}.get(status, status)
            except (TypeError, ValueError, KeyError):
                status, reason = 'unknown', 'Invalid original binding or platform evidence'
        receipt.update(status=status, reason=reason, reconciledAt=int(agent.time.time()))
        if status == 'unknown':
            unresolved.append({'spuId':spu, 'materialType':int(kind), 'reason':reason})
        else:
            verified.append({'spuId':spu, 'materialType':int(kind), 'status':status})
    return verified, unresolved


def slot_state(matches, value_for):
    statuses = {int(entry.get('status') or 0) for entry in matches}
    approved = list(dict.fromkeys(value_for(entry) for entry in matches
                                  if int(entry.get('status') or 0) == 4 and value_for(entry)))
    if 3 in statuses:
        return 'pending', approved
    if approved:
        return 'approved', approved
    if 5 in statuses:
        return 'rejected', []
    return ('unknown' if matches else 'missing'), []

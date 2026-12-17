"""Project material, catalogue and optional health observations without dispatching any maintenance."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import json
from pathlib import Path
from subprocess import TimeoutExpired

from pop_audit_scope import read_materials, slot_state
from pop_safety import atomic_json


class InventoryReadInterrupted(RuntimeError):
    def __init__(self, checkpoint):
        self.receipt = {'status':'inventory-read-incomplete','progressFile':str(checkpoint.progress_path),
                        'writesPerformed':False,'nextAction':'沿相同店铺、范围及输出目录加 --resume-material-read 补查。'}
        super().__init__('商品或 SKU 清单尚未完整')


def _eligible_pop_sku(row, off_shelf):
    status = str(row.get('skuStatus') or row.get('status') or '')
    return status == '103' or (status == '104' and str(row.get('productId')) in off_shelf)


def inventory(client, identity, *, agent, operation, output_dir=None, resume=False, products=None, skus=None,
              off_shelf=(), exclude=()):
    from pop_audit_scope import _scope_key
    from pop_inventory_read_checkpoint import InventoryReadCheckpoint
    ids = None if products is None else sorted(set(map(str, products)))
    allowed = None if skus is None else sorted(set(map(str, skus)))
    off = set(map(str, off_shelf))
    excluded = set(map(str, exclude))
    if ids == [] or allowed == [] or ids and set(ids) & excluded:
        raise ValueError('盘点范围为空或包含已排除的商品')
    selection = {'products':ids,'skuIds':allowed,'offShelf':sorted(off),'excluded':sorted(excluded)}
    shop = dict(identity)
    if isinstance(getattr(client, 'profile', None), str):
        shop['profile'] = client.profile
    cp = InventoryReadCheckpoint(output_dir, shop, operation=operation, selection=selection, resume=resume) if output_dir else None
    with cp.session() if cp else nullcontext():
        try:
            if ids is None:
                read_page = (lambda p,n: cp.product_page(client.online_products,p,n)) if cp else client.online_products
                catalogue = agent.collect_jdo_pages(read_page,100,'productId','online product scope')
                catalogue = [p for p in catalogue if str(p['productId']) not in excluded]
            else:
                catalogue = [{'productId':p} for p in ids]
            selected = {str(p['productId']) for p in catalogue}
            extra = off - selected - excluded if ids is None else set()
            catalogue += [{'productId':p} for p in sorted(extra)]
            pids = [str(p['productId']) for p in catalogue]
            groups = [pids[i:i+10] for i in range(0,len(pids),10)]
            read_group = (lambda g: cp.sku_group(client.skus,g)) if cp else client.skus
            siblings = []
            seen = set()
            with ThreadPoolExecutor(max_workers=min(agent.READ_CONCURRENCY,max(len(groups),1))) as pool:
                for start in range(0,len(groups),agent.READ_CONCURRENCY):
                    wave = groups[start:start + agent.READ_CONCURRENCY]
                    for group, found in zip(wave,pool.map(read_group,wave)):
                        for row in found:
                            sid, pid = str(row.get('skuId') or ''), str(row.get('productId') or '')
                            if not sid or sid in seen or pid not in group:
                                raise ValueError('SKU 回读身份重复、缺失或超出本组商品范围')
                            seen.add(sid)
                            siblings.append(row)
            online = [r for r in siblings if _eligible_pop_sku(r,off)]
            if ids is not None and {str(r['productId']) for r in online} != set(ids):
                raise ValueError('指定商品缺少可核的在售 SKU 或已明确的下架商品范围')
            if allowed is not None:
                if not set(allowed) <= {str(r['skuId']) for r in online}:
                    raise ValueError('冻结的 SKU 无法在本店授权商品范围内核实')
                online = [r for r in online if str(r['skuId']) in allowed]
        except (agent.JdoError, TimeoutExpired, OSError):
            if cp:
                raise InventoryReadInterrupted(cp) from None
            raise
    def verify():
        # Resume uses the original frozen observations. Binding preflight separately reads current platform state.
        if operation != 'audit' or resume:
            return
        if ids is None:
            latest = agent.collect_jdo_pages(client.online_products,100,'productId','verify online product scope')
            if {str(r['productId']) for r in latest} - excluded != selected:
                raise ValueError('在售商品范围在盘点期间变化')
        else:
            from pop_audit_scope import _read_siblings
            if _scope_key(siblings) != _scope_key(_read_siblings(client,pids,agent.READ_CONCURRENCY)):
                raise ValueError('商品SKU范围在盘点期间变化')
    return catalogue, siblings, online, verify, cp


def health_diagnostic(client, requested, page_size, error_type, *, cache=None, resume=False):
    result = {'status':'not-requested', 'pagesRead':0, 'pagesRequested':0, 'pagesReused':0, 'rowsRead':0}
    scores = {}
    if not requested:
        return scores, result
    page, total = 1, None
    while True:
        try:
            page_file = cache / f'{page_size}-{page}.json' if cache else None
            cached = bool(resume and page_file and page_file.is_file())
            if cached:
                reply = json.loads(page_file.read_text(encoding='utf8'))
            else:
                result['pagesRequested'] += 1
                reply = client.health_infos(page, page_size)
            count = int(reply['totalItems'])
            items = reply['items']
            if (count < 0 or total is not None and count != total or not isinstance(items, list)
                    or len(items) != min(page_size, count - len(scores))
                    or int(reply.get('pageNum', reply.get('currentPage', page))) != page):
                raise ValueError('incomplete or changed health page')
            batch = {str(row['skuId']): row for row in items}
            if len(batch) != len(items) or set(batch) & set(scores) or any(not s.isdecimal() or int(s) <= 0 for s in batch):
                raise ValueError('invalid health SKU page')
            if cached:
                result['pagesReused'] += 1
            elif page_file:
                atomic_json(page_file, reply)
        except (error_type, OSError, TimeoutExpired, ValueError, TypeError, KeyError) as error:
            result.update(status='partial' if result['pagesRead'] else 'unavailable',
                          failedPage=page, errorType=type(error).__name__)
            break
        scores.update(batch)
        total = count
        result.update(pagesRead=page, rowsRead=len(scores), reportedTotal=count)
        if len(scores) == count:
            result['status'] = 'complete'
            break
        page += 1
    return scores, result


def _catalogue(client, online, identity, agent, path=None, resume=False):
    from pop_sku_title_truth import read_catalogue_truth
    facts = json.loads(path.read_text(encoding='utf8')) if path and resume and path.is_file() else {}
    facts = facts or {}
    for key in ('titles','attributes','skuReferences','productReferences'):
        facts.setdefault(key, {})
    needs_attrs = {str(r['productId']) for r in online
                   if facts['attributes'].get(str(r['productId']),{}).get('status') not in ('present','missing')}
    attr_rows = [r for r in online if str(r['productId']) in needs_attrs]
    title_rows = [r for r in online if str(r['productId']) not in needs_attrs and
                  facts['titles'].get(str(r['skuId']),{}).get('status') not in ('present','missing')]
    for selected, attributes in ((attr_rows,True),(title_rows,False)):
        if not selected:
            continue
        batch = read_catalogue_truth(client, selected, include_attributes=attributes, identity=identity,
                                     normalize_image=agent._jd_image_url, product_reference=getattr(agent,'product_reference_url',None))
        for key, values in batch.items():
            if key in facts:
                facts[key].update(values)
        if path:
            atomic_json(path, facts)
    return facts


def observe(client, online, identity, *, agent, operation, output_dir=None, resume=False,
            with_health=False, materials_only=False, page_size=100, inventory_checkpoint=None):
    identifiers = [str(row['skuId']) for row in online]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('duplicate SKU in the selected material scope')
    if materials_only and with_health:
        raise ValueError('--materials-only 与 --with-health 分别选择素材专查和附加信息分诊断')
    checkpoint = None
    if output_dir is not None:
        from pop_material_read_checkpoint import MaterialReadCheckpoint
        shop = dict(identity)
        if isinstance(getattr(client, 'profile', None), str):
            shop['profile'] = client.profile
        checkpoint = MaterialReadCheckpoint(output_dir, shop, online, operation=operation, resume=resume,
                                           slots=agent.JDO_MATERIAL_SLOTS, value_for=agent._material_value,
                                           inventory_run_id=inventory_checkpoint.run_id if inventory_checkpoint else None)
    gaps = {}
    materials = read_materials(client, identifiers, agent.JdoError, read_gaps=gaps, workers=agent.READ_CONCURRENCY,
                               unavailable_errors=(agent.JdoUnavailableError,), checkpoint=checkpoint,
                               owners={str(r['skuId']):str(r['productId']) for r in online})
    if materials_only:
        catalogue = {'titles':{}, 'attributes':{}}
    else:
        evidence = Path(output_dir)/'.state'/'material-reads'/('catalogue-'+checkpoint.run_id+'.json') if checkpoint else None
        catalogue = _catalogue(client, online, identity, agent, evidence, resume)
    cache = Path(output_dir)/'.state'/'material-reads'/('health-'+checkpoint.run_id) if checkpoint else None
    scores, health = health_diagnostic(client, with_health, page_size, agent.JdoError, cache=cache, resume=resume)
    owners = {str(r['skuId']):str(r['productId']) for r in online}
    conflicts = [sid for sid,pid in owners.items() if sid in scores and 'productId' in scores[sid]
                 and str(scores[sid]['productId']) != pid]
    if conflicts:
        health.update(status='partial', scopeMismatchCount=len(conflicts))
        for sid in conflicts:
            del scores[sid]
    rows, needed = [], {}
    sku_states = defaultdict(set)
    counts = Counter()
    title_counts = Counter()
    for item in online:
        sid, pid = str(item['skuId']), str(item['productId'])
        score = scores.get(sid, {})
        improvements = [e.get('improvementDetail') or {} for e in score.get('improvementList') or []]
        slots, missing = {}, []
        for name, (kind, order) in agent.JDO_MATERIAL_SLOTS.items():
            found = [m for m in materials[sid] if int(m.get('materialType') or 0) == kind and int(m.get('order') or 0) == order]
            status, values = slot_state(found, agent._material_value)
            if kind in gaps.get(sid, ()):
                status = 'unknown'
            slots[name] = {'state':status, 'statuses':[int(m.get('status') or 0) for m in found],
                           'approvedValues':values, 'auditReasons':list(dict.fromkeys(
                               str(m['auditDesc']) for m in found if m.get('auditDesc')))}
            sku_states[status].add(sid)
            counts[status] += 1
            if status == 'missing':
                missing.append(name)
        title = catalogue['titles'].get(sid, {'status':'not-requested' if materials_only else 'unknown'})
        title_counts[title['status']] += 1
        needed[sid] = missing + (['shortTitle'] if title['status'] == 'missing' else [])
        rows.append({'skuId':sid, 'productId':pid, 'skuName':item.get('skuName'), 'slots':slots,
                     'shortTitle':title, 'healthScore':score.get('healthScore'), 'improvements':improvements})
    states = ('approved','pending','rejected','missing','unknown')
    coverage = {'inventorySpuCount':len({str(r['productId']) for r in online}), 'inventorySkuCount':len(online),
                'slotsCheckedSkuCount':sum(any(v['state'] != 'unknown' for v in r['slots'].values()) for r in rows),
                'skuCountsBySlotState':{s:len(sku_states[s]) for s in states}, 'slotCounts':{s:counts[s] for s in states},
                'materialCoverageComplete':not counts['unknown'], 'materialReadGaps':gaps,
                'healthCoverage':health, 'healthSkuCount':sum(s in scores for s in identifiers),
                'shortTitleCounts':dict(title_counts), 'productAttributes':catalogue['attributes'],
                'skuReferences':catalogue.get('skuReferences',{}),'productReferences':catalogue.get('productReferences',{}),
                'attributeCounts':dict(Counter(v['status'] for v in catalogue['attributes'].values()))}
    coverage['rejectedTargets'] = [{'productId':r['productId'],'skuId':r['skuId'],
                                    'slots':[k for k,v in r['slots'].items() if v['state']=='rejected']}
                                   for r in rows if any(v['state']=='rejected' for v in r['slots'].values())]
    if checkpoint is not None:
        coverage['materialReadProgress'] = checkpoint.last_summary
        coverage['materialReadProgressFile'] = str(checkpoint.progress_path)
    if inventory_checkpoint is not None:
        coverage['inventoryReadProgressFile'] = str(inventory_checkpoint.progress_path)
        coverage['inventoryReadProgress'] = inventory_checkpoint.last_summary
    if with_health:
        reported = sorted(((agent._numeric_score(r['healthScore']),r['skuId']) for r in rows
                           if agent._numeric_score(r['healthScore']) is not None),key=lambda p:(p[0],p[1]))
        health['scoredScopeSkuCount'] = len(reported)
        health['lowScoreSkuCount'] = sum(0 <= score < 90 for score,_ in reported)
        health['lowestObserved'] = [{'skuId':sid,'healthScore':score} for score,sid in reported[:5]]
    coverage['nextActions'] = [
        action for condition,action in (
            (bool(gaps),'resume-material-read'),
            (bool(counts['rejected']),'repair-rejected'),
            (bool(counts['pending']),'await-material-review'),
            (bool(title_counts['unknown']),'verify-short-title-field'),
            (bool(coverage['attributeCounts'].get('missing')),'plan-missing-attrs'),
            (bool(coverage['attributeCounts'].get('unknown')),'verify-category-attributes')) if condition]
    return rows, materials, needed, coverage


def plan_rows(observed, needed, agent):
    """Keep the sibling inventory and freeze only directly observed missing cells."""
    grouped = defaultdict(list)
    for row in observed:
        grouped[row['productId']].append(row)
    headers = ('SKUID', '商品名称', 'SPUID', '商品信息分', '发现来源', '短标题判断')
    rows, jobs = [], []
    for pid, siblings in grouped.items():
        targets = {r['skuId']:needed[r['skuId']] for r in siblings}
        required = {slot for slots in targets.values() for slot in slots}
        if not required:
            continue
        for r in siblings:
            sid, title = r['skuId'], agent.cell_text(r['skuName'])
            score = agent.cell_text(r['healthScore'])
            rows.append(agent.SourceRow(sid, title, pid, score,
                (sid, title, pid, score, 'SKU字段与素材槽回读', r['shortTitle']['status']), 'jdo-cli', '实时待维护商品'))
        first = next(r for r in siblings if targets[r['skuId']])
        jobs.append(agent.SpuJob(spu_id=pid, representative_sku_id=first['skuId'], title=agent.cell_text(first['skuName']),
            sku_ids=tuple(targets), skus=tuple((r['skuId'],agent.cell_text(r['skuName'])) for r in siblings),
            short_title_sku_ids=tuple(s for s,slots in targets.items() if 'shortTitle' in slots),
            needs_selling_points=any(s.startswith('point') for s in required), needs_white='white' in required,
            needs_scenes=bool({'scene1','scene2'} & required), needs_selling_image='selling' in required,
            needs_transparent='transparent' in required,
            image_kinds=tuple(s for s in ('white','scene1','scene2','selling') if s in required), target_slots=targets))
    return headers, rows, jobs


def approved_materials(rows, selected_pids):
    """Keep accepted shared dependencies; never fill a sibling's missing image from an unreviewed variant."""
    groups = defaultdict(list)
    for row in rows:
        if row['productId'] in selected_pids:
            groups[row['productId']].append(row)
    result = {}
    for product, members in groups.items():
        common = {}
        for slot in members[0]['slots']:
            observations = [r['slots'][slot] for r in members]
            if all(o['state']=='approved' and len(o['approvedValues'])==1 for o in observations):
                values = {o['approvedValues'][0] for o in observations}
                if len(values) == 1:
                    common[slot] = values.pop()
        item = {'uploaded_urls':{k:v for k,v in common.items() if not k.startswith('point')}}
        item['approvedImageSources'] = {kind: {'source':'platform-approved', 'spuId':str(product), 'kind':kind,
            'skuIds':[str(row['skuId']) for row in members], 'url': url} for kind, url in item['uploaded_urls'].items()}

        if all(k in common for k in ('point1','point2','point3')):
            points = [common[k] for k in ('point1','point2','point3')]
            item.update(selling_points=points, selling_points_origin={'source':'platform-approved','spuId':product,'values':points})
        result[product] = item
    return result


def coverage_status(coverage):
    if not coverage:
        return 'no-work'
    if coverage.get('reportTargetGaps'):
        return 'report-targets-unverified'
    if coverage.get('reportFollowUp'):
        return 'report-actions-pending'
    fresh = coverage.get('preGenerationSlotCounts', {})
    if fresh.get('unknown'):
        return 'material-coverage-incomplete'
    if fresh.get('sku-not-currently-eligible'):
        return 'frozen-sku-scope-changed'
    if not coverage['materialCoverageComplete']:
        return 'material-coverage-incomplete'
    if coverage.get('imageReviewTargets'):
        return 'image-groups-need-review'
    counts = coverage['slotCounts']
    if counts['rejected'] or fresh.get('rejected'):
        return 'rejected-slots-for-repair'
    if counts['pending'] or fresh.get('pending'):
        return 'awaiting-material-review'
    if coverage['attributeCounts'].get('missing'):
        return 'attribute-work-available'
    if coverage['attributeCounts'].get('unknown') or coverage['shortTitleCounts'].get('unknown'):
        return 'catalogue-fields-unverified'
    return 'no-material-work'


def visual_targets(online, needed, sku_references=None):
    """An unreviewed shared image or a different single-SKU reference needs its own normal group."""
    by_product = defaultdict(list)
    for item in online:
        by_product[str(item['productId'])].append(item)
    review, primary = [], {}
    for pid, siblings in by_product.items():
        preferred = None
        for slot in ('white','scene1','scene2','selling','transparent'):
            targets = [r for r in siblings if slot in needed[str(r['skuId'])]]
            if not targets:
                continue
            if len(targets) == 1:
                sid = str(targets[0]['skuId'])
                if preferred is None or preferred == sid:
                    preferred = sid
                    continue
            # Only the established reviewed-group entry can validate shared visual applicability.
            # Different URLs are reference evidence for the host, not an appearance classification.
            review.append({'productId':pid, 'slot':slot,
                           'skuIds':[str(r['skuId']) for r in targets],
                           'references':{str(r['skuId']):(sku_references or {}).get(str(r['skuId'])) or r.get('skuImage') or r.get('logo') for r in targets},
                           'nextAction':'generate-reviewed-groups',
                           'reason':'review-shared-image' if len(targets)>1 else 'independent-sku-reference'})
        if preferred:
            primary[pid] = preferred
    return review, primary


def _live_sku_groups(client, products, agent):
    """Overlap distinct product groups. Preserve exact membership and read failure scope."""
    groups = [products[n:n + 10] for n in range(0, len(products), 10)]
    if not groups:
        return

    def fetch(group):
        try:
            return group, client.skus(group)
        except (agent.JdoError, OSError, TimeoutExpired, ValueError):
            return group, []

    with ThreadPoolExecutor(max_workers=min(agent.READ_CONCURRENCY, len(groups))) as reader:
        yield from reader.map(fetch, groups)


def before_generation(client, prepared, agent, identity):
    """Live reads can only remove frozen cells. Existing receipts remain bound to the same task."""
    if not prepared.jobs or any(getattr(j,'target_slots', None) is None for j in prepared.jobs):
        return prepared
    requirements = {}
    owners = {}
    title_rows = []
    selected = {}
    for job in prepared.jobs:
        active = set(agent._model_kinds(job))
        if job.needs_transparent:
            active.add('transparent')
        if job.needs_selling_points:
            active.update(('point1','point2','point3'))
        for sid, slots in job.target_slots.items():
            owners[sid] = job.spu_id
            selected[sid] = [s for s in slots if s in active or s == 'shortTitle' and sid in job.short_title_sku_ids]
            kinds = sorted({agent.JDO_MATERIAL_SLOTS[s][0] for s in selected[sid] if s in agent.JDO_MATERIAL_SLOTS})
            if kinds:
                requirements[sid] = kinds
            if 'shortTitle' in selected[sid]:
                title_rows.append({'skuId':sid,'productId':job.spu_id})
    # A stock/material echo alone does not prove this SKU is still on sale in the frozen SPU.
    expected = set(requirements) | {r['skuId'] for r in title_rows}
    products = sorted({owners[s] for s in expected})
    off = set((prepared.coverage or {}).get('authorizedOffShelfProductIds', ()))
    live = {}
    for group, observed in _live_sku_groups(client,products,agent):
        duplicates = Counter(str(r.get('skuId')) for r in observed)
        for r in observed:
            sid, pid = str(r.get('skuId')), str(r.get('productId'))
            if (sid in expected and pid in group and pid == owners[sid] and duplicates[sid] == 1
                    and _eligible_pop_sku(r,off)):
                live[sid] = r
    requirements = {sid:kinds for sid,kinds in requirements.items() if sid in live}
    title_rows = [live[r['skuId']] for r in title_rows if r['skuId'] in live]
    gaps = {}
    seen = read_materials(client, requirements, agent.JdoError, read_gaps=gaps, workers=agent.READ_CONCURRENCY,
                          requirements=requirements, owners=owners, unavailable_errors=(agent.JdoUnavailableError,))
    titles = {}
    if title_rows:
        from pop_sku_title_truth import read_catalogue_truth
        titles = read_catalogue_truth(client,title_rows,include_attributes=False,identity=identity)['titles']
    original = prepared.coverage or {}
    held = {(sid,r['slot']) for r in original.get('imageReviewTargets',[]) for sid in r['skuIds']}
    jobs, checks = [], Counter()
    pending_review = set()
    for job in prepared.jobs:
        kept = {sid:[] for sid in job.sku_ids}
        for sid, slots in job.target_slots.items():
            for slot in slots:
                if slot not in selected[sid]:
                    status = 'skipped-by-selection'
                elif sid not in live:
                    status = 'sku-not-currently-eligible'
                elif slot == 'shortTitle':
                    status = titles.get(sid,{}).get('status','unknown')
                else:
                    kind, order = agent.JDO_MATERIAL_SLOTS[slot]
                    matches = [m for m in seen[sid] if int(m['materialType'])==kind and int(m['order'])==order]
                    status = 'unknown' if kind in gaps.get(sid,()) else slot_state(matches,agent._material_value)[0]
                if status == 'missing' and (sid,slot) in held:
                    status = 'needs-image-review'
                    pending_review.add((sid,slot))
                checks[status] += 1
                if status == 'missing':
                    kept[sid].append(slot)
        required = {s for slots in kept.values() for s in slots}
        jobs.append(replace(job, target_slots=kept, short_title_sku_ids=tuple(sid for sid in kept if 'shortTitle' in kept[sid]),
                            needs_selling_points=any(s.startswith('point') for s in required),
                            needs_white='white' in required, needs_transparent='transparent' in required,
                            needs_selling_image='selling' in required, needs_scenes=bool({'scene1','scene2'} & required),
                            image_kinds=tuple(s for s in ('white','scene1','scene2','selling') if s in required)))
    still_needed = any(any(j.target_slots.values()) for j in jobs)
    if agent._shop_identity(client.seller_info()) != identity:
        raise ValueError('本轮付费前复核的店铺身份发生变化')
    review = [{**r,'skuIds':[sid for sid in r['skuIds'] if (sid,r['slot']) in pending_review]}
              for r in original.get('imageReviewTargets',[]) if any((sid,r['slot']) in pending_review for sid in r['skuIds'])]
    coverage = {**original,'imageReviewTargets':review,'preGenerationSlotCounts':dict(checks)}
    # Preserve the parent job ordering/batch composition. Frozen signatures do not change as a result of observation.
    return replace(prepared, jobs=tuple(jobs) if still_needed else (), rows=prepared.rows if still_needed else (),
                   coverage=coverage, frozen_jobs=prepared.frozen_jobs or prepared.jobs)

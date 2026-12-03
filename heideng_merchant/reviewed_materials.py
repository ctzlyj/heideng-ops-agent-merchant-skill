"""Prepare one reviewed visual group as a scoped merchant auto-maintain child plan."""
from dataclasses import replace
import hashlib
import json
import os
import tempfile
from pathlib import Path
import re

from .safety import atomic_json, read_json, safe_join


def register(subs):
    parser = subs.add_parser('prepare-reviewed-material-group', help='按父计划中已审过的 SKU 和图位准备独立素材任务')
    parser.add_argument('--parent-dir', type=Path, required=True)
    parser.add_argument('--review-file', type=Path, required=True)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--expected-shop-name', required=True)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _reviewed_images(definition, base, held, agent):
    inputs = {}
    sources = definition.get('review', {}).get('skuReferences')
    if not isinstance(sources, dict) or set(sources) != set(definition['skuIds']):
        raise ValueError('须逐一提供已审 SKU 的原图、内容指纹和原出处')
    for sid, evidence in sources.items():
        for slot in definition['slots']:
            original_url = held.get((definition['spuId'], sid, slot))
            if not original_url or original_url != evidence.get('sourceUrl'):
                raise ValueError('所选 SKU、图位或参考图地址与原计划待审项不符')
        source = base / evidence['path']
        digest = evidence.get('sha256')
        if not source.is_file() or not re.fullmatch('[a-f0-9]{64}', str(digest)) or agent._file_sha256(source) != digest:
            raise ValueError('逐 SKU 审图参考文件未通过原字节哈希核验')
        evidence['path'] = str(source.resolve())
        inputs[digest] = source
    ref = base / definition['referencePath']
    if (definition['referenceSha256'] not in inputs or not ref.is_file() or
            agent._file_sha256(ref) != definition['referenceSha256']):
        raise ValueError('本组的执行参考必须是这些 SKU 已经审过的原图之一')
    definition['referencePath'] = str(ref.resolve())
    from PIL import Image
    for source in inputs.values():
        with Image.open(source) as image:
            image.verify()
    return inputs


def _freeze_image(source, destination, digest):
    if destination.is_file():
        return  # The receipt check below verifies frozen files before any generation or binding.
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError('读入视觉参考时文件已改变')
    descriptor, temp = tempfile.mkstemp(dir=destination.parent, suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, destination)
    finally:
        Path(temp).unlink(missing_ok=True)


def _review_file(child, name):
    return safe_join(child, '.state/reviewed-visual/' + name)


def _child_id(group_id):
    if not isinstance(group_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', group_id):
        raise ValueError('素材组编号无效')
    return group_id


def _scope(group):
    return {f"{group['spuId']}/{sid}/{slot}" for sid in group['skuIds'] for slot in group['slots']}


def _check_child(owner, directory, agent):
    child = Path(directory).resolve()
    parent = child.parent.parent
    gid = _child_id(owner['groupId'])
    if child != safe_join(parent, 'reviewed-material-groups/' + gid):
        raise ValueError('素材子任务目录与原商品分组不符')
    parent_plan = read_json(safe_join(parent, agent.AUTO_MAINTAIN_PLAN_NAME)) or {}
    if parent_plan.get('planHash') != owner['parentPlanHash'] or agent._auto_maintain_plan_hash(parent_plan) != owner['parentPlanHash']:
        raise ValueError('原计划已经变更，请核对已审图组对应的原任务')
    frozen = read_json(_review_file(child, 'group.json')) or {}
    assignments = read_json(safe_join(parent, '.state/reviewed-visual-assignments.json')) or {}
    saved = assignments.get('groups', {}).get(gid, {})
    if (assignments.get('parentPlanHash') != owner['parentPlanHash'] or _digest(frozen) != owner['reviewSha256']
            or saved.get('reviewSha256') != owner['reviewSha256'] or set(saved.get('cells', ())) != _scope(frozen)):
        raise ValueError('父任务分组登记与子任务审图记录不一致')
    for ref in frozen['review']['skuReferences'].values():
        path = _review_file(child, ref['sha256'] + '.image')
        if not path.is_file() or agent._file_sha256(path) != ref['sha256']:
            raise ValueError('子任务已冻结的视觉参考缺失或变化')
    return frozen, _review_file(child, frozen['referenceSha256'] + '.image')


def prepare(args, agent):
    from pop_scope import group_prepared, validate_groups

    parent = Path(args.parent_dir).resolve()
    registration = safe_join(parent, '.state/reviewed-visual-assignments.json')
    request = read_json(Path(args.review_file))
    if not isinstance(request, dict) or not isinstance(request.get('group'), dict):
        raise ValueError('审图文件须给出 parentPlanHash 和一组明确的 group')
    group = request['group']
    gid = _child_id(group.get('groupId'))
    with agent.pop_execution_lock(parent):
        plan = read_json(safe_join(parent, agent.AUTO_MAINTAIN_PLAN_NAME)) or {}
        if not plan.get('planHash') or request.get('parentPlanHash') != plan['planHash']:
            raise ValueError('审图记录必须对应这份已冻结的父计划')
        client = agent.JdoClient(args.profile, parent / '.state/jdo-runtime')
        seller = client.seller_info()
        if (seller.get('success') is not True or not seller.get('whitelistMatch', True) or
                seller.get('isPop') is not True or seller.get('active') is not True or
                seller.get('shopName') != args.expected_shop_name):
            raise ValueError('须核验当前目标店为已授权的正常 POP 店')
        parent_prepared, _, _, _ = agent.load_pop_auto_maintain_plan(parent, seller, plan.get('targetSpuId'))
        held = {(str(item['productId']), str(sid), item['slot']): item.get('references', {}).get(str(sid))
                for item in (parent_prepared.coverage or {}).get('imageReviewTargets', []) for sid in item['skuIds']}
        inputs = _reviewed_images(group, Path(args.review_file).resolve().parent, held, agent)
        checked, = validate_groups(plan['coverageScope'], [group], agent=agent)
        if checked['status'] != 'ready':
            raise ValueError('该组外观、组件、数量、图位适配说明或参考原图尚未核实')
        frozen = {**group, 'review': {**group['review'], 'skuReferences': {
            sid: {'sha256': ref['sha256'], 'sourceUrl': ref['sourceUrl']} for sid, ref in group['review']['skuReferences'].items()}}}
        frozen.pop('referencePath')
        cells = _scope(group)
        owner = {'groupId': gid, 'parentPlanHash': plan['planHash'], 'reviewSha256': _digest(frozen)}
        saved = read_json(registration) or {'parentPlanHash': plan['planHash'], 'groups': {}}
        if saved['parentPlanHash'] != plan['planHash']:
            raise ValueError('该父目录已有另一批审图任务')
        for other, item in saved['groups'].items():
            if other == gid and item['reviewSha256'] != owner['reviewSha256']:
                raise ValueError('同一已登记图组的范围或参考已改变')
            if other != gid and cells.intersection(item['cells']):
                raise ValueError('该 SKU 与图位已分配给另一个在途图组')
        child = safe_join(parent, 'reviewed-material-groups/' + gid)
        record = _review_file(child, 'group.json')
        existing = read_json(record)
        if existing is not None and existing != frozen:
            raise ValueError('子任务已有不同的审图原件')
        if child.exists() and existing is None and any(child.iterdir()):
            raise ValueError('目标目录含非本组的在途文件')
        atomic_json(record, frozen)
        for digest, source in inputs.items():
            dest = _review_file(child, digest + '.image')
            _freeze_image(source, dest, digest)
        saved['groups'][gid] = {'reviewSha256': owner['reviewSha256'], 'cells': sorted(cells)}
        atomic_json(registration, saved)
        _check_child(owner, child, agent)
        child_plan = safe_join(child, agent.AUTO_MAINTAIN_PLAN_NAME)
        if child_plan.exists():
            previous, _, _, _ = agent.load_pop_auto_maintain_plan(child, seller, group['spuId'])
            if (previous.coverage or {}).get('merchantReviewedGroup') != owner:
                raise ValueError('原子计划的分组归属不符')
        else:
            scoped = group_prepared(parent_prepared, checked, agent=agent)
            representative = next(sid for sid in checked['skuIds']
                                  if checked['review']['skuReferences'][sid]['sha256'] == checked['referenceSha256'])
            job = replace(scoped.jobs[0], representative_sku_id=representative,
                          scene_orders=tuple(n for n in (1, 2) if 'scene' + str(n) in checked['slots']))
            coverage = {'merchantReviewedGroup': owner, 'materialCoverageComplete': True, 'imageReviewTargets': [],
                        'rejectedTargets': [], 'slotCounts': {'missing': len(cells), 'rejected': 0, 'pending': 0},
                        'attributeCounts': {}, 'shortTitleCounts': {}, 'productAttributes': {},
                        'authorizedOffShelfProductIds': [pid for pid in parent_prepared.coverage.get('authorizedOffShelfProductIds', [])
                                                         if pid == group['spuId']]}
            scoped = replace(scoped, jobs=(job,), coverage=coverage, frozen_jobs=None)
            workbook = agent._write_jdo_source(scoped, child / '已审素材组.xlsx')
            agent.write_pop_auto_maintain_plan(scoped, {}, {}, seller, child, workbook, target_spu_id=group['spuId'])
    return {'status': 'reviewed-group-planned', 'parentPlanHash': owner['parentPlanHash'], 'groupId': gid,
            'reviewSha256': owner['reviewSha256'], 'plannedSkuIds': group['skuIds'], 'plannedSlots': group['slots'],
            'plan': str(child_plan), 'outputDir': str(child), 'platformWrites': 0, 'paidRequests': 0,
            'nextArguments': ['auto-maintain', '--output-dir', str(child), '--profile', args.profile,
                              '--expected-shop-name', args.expected_shop_name, '--target-spu-id', group['spuId'],
                              '--materials-only', '--no-repair-rejected', '--no-complete-attrs', '--confirm', 'AUTO_MAINTAIN']}


def apply_review_guard(args, prepared, agent):
    owner = (prepared.coverage or {}).get('merchantReviewedGroup')
    if not owner:
        return
    group, ref = _check_child(owner, args.output_dir, agent)
    if len(prepared.jobs) != 1:
        raise ValueError('一次已审素材组只能处理一个商品')
    job = prepared.jobs[0]
    if (job.spu_id != group['spuId'] or set(job.sku_ids) != set(group['skuIds']) or job.target_slots is None or
            {f'{job.spu_id}/{sid}/{slot}' for sid, slots in job.target_slots.items() for slot in slots} != _scope(group)):
        raise ValueError('执行目标超出已审素材组')
    overrides = agent._parse_reference_overrides(getattr(args, 'reference_override', ()) or (), prepared)
    if any(agent._file_sha256(path) != group['referenceSha256'] for path in overrides.values()):
        raise ValueError('执行参考不属于已审图组')
    if getattr(args, 'repair_rejected', False) or getattr(args, 'agent_attrs_file', None):
        raise ValueError('已审图组只处理该组已确认缺失的图位')
    args.reference_override = [job.spu_id + '=' + str(ref)]
    args.materials_only = True
    args.complete_attrs = False

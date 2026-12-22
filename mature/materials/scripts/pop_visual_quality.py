"""Review the exact reference and generated material bytes before a new platform write."""
from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
from pathlib import Path

from pop_safety import atomic_json, fingerprint


CHECKS = ('productStructure', 'originalMarks', 'approvedTextOnly', 'noUnapprovedProps', 'slotSuitability')


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _load(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def register(subs):
    parser = subs.add_parser('visual-quality', help='查看原图与候选图的质检请求，或登记宿主对这些确切字节的逐项复核')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--request-file', type=Path)
    source.add_argument('--batch-review-file', type=Path, help='原任务目录中的逐图质检结论 JSON 数组，逐项核对后登记')
    parser.add_argument('--review-file', type=Path)


def _verdict(review):
    checks = review.get('checks', {})
    if (not isinstance(checks, dict) or set(checks) != set(CHECKS) or
            any(type(checks[key]) is not bool for key in CHECKS) or
            not isinstance(review.get('reason'), str) or not review['reason'].strip()):
        raise ValueError('结构质检需要逐项布尔结论及可解释的原因')
    return 'accepted' if all(checks.values()) else 'rejected'


def _evidence_intact(request):
    keys = ['reference', 'candidate']
    if 'generationInputFile' in request:
        keys.append('generationInput')
    return all(Path(request[k + 'File']).is_file() and _sha(request[k + 'File']) == request[k + 'Sha256'] for k in keys)


def _request(p):
    request = _load(p)
    key = fingerprint(request)
    if p.name != key + '.json' or p.parent.name != 'requests' or p.parent.parent.name != 'visual-quality':
        raise ValueError('需要原任务内未改变的结构质检请求')
    if not _evidence_intact(request):
        raise ValueError('参考图或候选图已经变化，须重新核对对应字节')
    return request, key


def _decision(key, review):
    if review.get('requestFingerprint') != key or not str(review.get('reviewedBy') or '').strip():
        raise ValueError('复核结论须指向这份请求并注明复核者')
    return {'requestFingerprint':key, 'status':_verdict(review), 'checks':review['checks'],
            'reason':review['reason'], 'reviewedBy':review['reviewedBy'], 'source':'host-review'}


def _record(repository, decision):
    key = decision['requestFingerprint']
    write = repository / 'decisions' / (key + '.json')
    old = _load(write)
    if old != decision:
        if old:
            archive = repository / 'decision-history' / (fingerprint(old) + '.json')
            if not archive.exists():
                atomic_json(archive, old)
        atomic_json(write, decision)
    return {'status':decision['status'], 'requestFingerprint':key, 'decisionFile':str(write), 'platformWrites':0}


def _batch_item(root, row):
    if not isinstance(row, dict) or not isinstance(row.get('requestFile'), str):
        raise ValueError('每张图片须单独提供质检请求和结论')
    path = (root / row['requestFile']).resolve()
    if not path.is_relative_to(root):
        raise ValueError('批量质检只处理当前任务目录中的请求')
    request, key = _request(path)
    repository, pointer = _locations(path.parents[3], request['spuId'], request['slot'])
    if (path.parent.parent != repository or request.get('taskDirectory') != str(path.parents[3])
            or _load(pointer).get('requestFingerprint') != key):
        raise ValueError('请求并非当前图位的最新版本')
    for folder in ('decisions', 'decision-history'):
        target = repository / folder
        if target.resolve() != target or (target / (key + '.json')).resolve().parent != target:
            raise ValueError('质检结论目录不可重定向')
    return repository, _decision(key, row), request.get('shop')


def _batch(path):
    rows = _load(path)
    if not isinstance(rows, list) or not rows or path.parent == path.parent.parent:
        raise ValueError('请在原任务目录内提供非空逐图结论数组')
    items = [_batch_item(path.parent, row) for row in rows]
    if (len({decision['requestFingerprint'] for _, decision, _ in items}) != len(items)
            or any(shop != items[0][2] for _, _, shop in items)):
        raise ValueError('不能重复登记同一请求或跨店登记')
    # Validate every row first. Recheck the active pointer and bytes just before
    # each atomic decision. A rerun skips identical decisions after interruption.
    results = []
    for row, item in zip(rows, items):
        if _batch_item(path.parent, row) != item:
            raise ValueError('登记过程中质检请求发生变化')
        results.append(_record(item[0], item[1]))
    accepted_count = sum(result['status'] == 'accepted' for result in results)
    return {'status':'recorded', 'accepted':accepted_count, 'rejected':len(results)-accepted_count,
            'decisions':results, 'platformWrites':0}


def run(args):
    if getattr(args, 'batch_review_file', None):
        if args.review_file:
            raise ValueError('批量结论必须逐图登记，不可共用一个结论文件')
        return _batch(Path(args.batch_review_file).resolve())
    p = Path(args.request_file).resolve()
    request, key = _request(p)
    if not args.review_file:
        return {'status': 'review-required', 'requestFingerprint': key, 'request': request,
                'checksRequired': list(CHECKS), 'platformWrites': 0}
    return _record(p.parent.parent, _decision(key, _load(Path(args.review_file))))


def preflight(transparent=False):
    missing = []
    for module in (('PIL.Image', 'numpy') if transparent else ('PIL.Image',)):
        try:
            importlib.import_module(module)
        except (ImportError, OSError):
            missing.append(module)
    return {'missingLocalDependencies': missing, 'status': 'local-dependencies-missing' if missing else 'ready'}


def group_reviewed(prepared, output, job, ids, slot, reference):
    # The SKU-level queue already requires a separate appearance review before sharing one source.
    if len(ids) == 1:
        return job.representative_sku_id == ids[0] or reference.stem in (ids[0], f'{job.spu_id}_{ids[0]}')
    if (prepared.coverage or {}).get('merchantReviewedGroup'):
        return True  # The merchant child entry validates the exact parent assignment and original files.
    root = Path(output).resolve()
    if root.parent.name != 'groups':
        return False
    group = _load(root.parent.parent / '.state/group-inputs.json').get(root.name, {})
    return bool(str(group.get('spuId')) == job.spu_id and set(ids) <= set(group.get('skuIds', []))
                and slot in group.get('slots', []) and group.get('referenceSha256') == _sha(reference))


def _data_url(path):
    from io import BytesIO
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        image.thumbnail((1600, 1600))
        buf = BytesIO()
        if 'A' in image.getbands():
            mime = 'png'
            image.convert('RGBA').save(buf, 'PNG')
        else:
            mime = 'jpeg'
            image.convert('RGB').save(buf, 'JPEG', quality=93)
    return 'data:image/' + mime + ';base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


class ReviewPool:
    """A verdict failure is final. Only transport/permission/unusable-output failures try another authorized model."""
    def __init__(self, models, evaluate, close=lambda: None):
        self.models = tuple(dict.fromkeys(models))
        self.evaluate = evaluate
        self.close = close
        self.disabled = set()

    def check(self, request):
        attempted = []
        for model in self.models:
            if model in self.disabled:
                continue
            try:
                value = self.evaluate(model, request)
                status = _verdict(value)
                return {'status': status, 'checks': value['checks'], 'reason': value['reason'], 'reviewedBy': model,
                        'source': 'authorized-visual-model', 'attempts': attempted + [{'model': model, 'status': 'answered'}]}
            except Exception as error:
                code = getattr(getattr(error, 'response', None), 'status_code', None)
                attempted.append({'model': model, 'status': 'unusable-response' if code is None else 'http-' + str(code)})
                if code in (401, 403, 404, 429):
                    self.disabled.add(model)
        return {'status': 'review-required', 'attempts': attempted}


def open_pool(agent, *, allow_internal=True):
    hook = getattr(agent, 'open_visual_quality_provider', None)
    if callable(hook):
        return hook()
    if not allow_internal or getattr(agent, 'VARIANT_ID', None) != 'internal-pop':
        return ReviewPool([], None)
    key = os.environ.get(agent.PROVIDER.api_key_env, '')
    if not key:
        return ReviewPool([], None)
    from pop_attrs import VisionAttrModel, VISION_MODEL_HINTS
    from pop_text import parse_json

    # Use the existing authorized client but classify the current catalogue, not a model name from a prior run.
    pool = VisionAttrModel(key, base_url=agent.PROVIDER.base_url, models=['pending-discovery'])
    requested = [m.strip() for m in os.environ.get('HEIDENG_MATERIAL_REVIEW_MODELS', '').split(',') if m.strip()]
    try:
        listing = pool.http.get('/models')
        listing.raise_for_status()
        catalog = {m['id']: m for m in listing.json().get('data', []) if isinstance(m, dict) and isinstance(m.get('id'), str)}
        visible = [name for name, row in catalog.items() if 'image' in (row.get('input_modalities') or []) or
                   (isinstance(row.get('capabilities'), dict) and row['capabilities'].get('vision') is True) or
                   (any(h.lower() in name.lower() for h in VISION_MODEL_HINTS) and 'image' not in name.lower())]
        pool.models = [m for m in requested if m in catalog] if requested else visible
    except (ValueError, RuntimeError, TypeError, KeyError, OSError):
        pool.models = []
    except Exception:
        pool.models = []  # Transient service failures are an evidence gap; preserve the candidate.
    def evaluate(model, req):
        message = ('第一张为本商品原图，第二张为本次候选图。逐项核对商品轮廓/零件/数目、原有品牌或印花、'
                   '允许的文案、未获准新增的标志/文字/道具以及图位适用性。原图已有标识本身不算新增。'
                   '不能核实的项目给 false。只返回 JSON，含 checks 对象和非空 reason。checks 的键为 '
                   + ', '.join(CHECKS) + '。图位：' + req['slot'] + '。已核商品卖点：' + json.dumps(req['approvedText'], ensure_ascii=False))
        parts = [{'type':'text','text':message}] + [{'type':'image_url','image_url':{'url':_data_url(req[key + 'File'])}}
                                                    for key in ('reference','candidate')]
        response = pool.http.post('/chat/completions', json={'model': model, 'max_tokens': 600, 'stream': False,
                                  'messages':[{'role':'user','content':parts}]})
        response.raise_for_status()
        return parse_json(response.json()['choices'][0]['message']['content'])
    return ReviewPool(pool.models, evaluate, pool.close)


def _locations(output, spu, slot):
    repository = Path(output).resolve() / '.state' / 'visual-quality'
    return repository, repository / 'slots' / (fingerprint([str(spu),slot]) + '.json')


def target_ids(job, kind):
    slots = getattr(job, 'target_slots', None)
    return sorted(str(s) for s in job.sku_ids if slots is None or kind in slots.get(str(s), ()))


def note_generation_input(output, spu, slot, source_file, candidate_file):
    root, pointer = _locations(output, spu, slot)
    original, candidate = Path(source_file).resolve(), Path(candidate_file).resolve()
    atomic_json(root / 'inputs' / pointer.name, {'generationInputFile':str(original), 'generationInputSha256':_sha(original),
                                                'outputSha256':_sha(candidate)})


def review(output, spu, ids, slot, reference, candidate, pool, *, text=(), shop=None):
    repository, pointer = _locations(output, spu, slot)
    reference, candidate = Path(reference).resolve(), Path(candidate).resolve()
    if not reference.is_file() or not candidate.is_file() or not ids:
        return {'status': 'review-required', 'reason': 'missing-original-or-candidate'}
    try:
        from PIL import Image
        for path in (reference, candidate):
            with Image.open(path) as opened:
                opened.verify()
    except (OSError, ImportError, ValueError):
        return {'status':'review-required', 'reason':'original-or-candidate-not-a-readable-image'}
    request = {'formatVersion':1,'taskDirectory':str(Path(output).resolve()),'spuId':str(spu),
               'skuIds': sorted(set(map(str, ids))), 'slot':slot,'shop':shop or {},
               'referenceFile':str(reference),'referenceSha256':_sha(reference),
               'candidateFile':str(candidate),'candidateSha256':_sha(candidate),'approvedText':list(text or ())}
    lineage = _load(repository / 'inputs' / pointer.name)
    if lineage:
        if lineage.get('outputSha256') != request['candidateSha256']:
            return {'status':'review-required', 'reason':'candidate-changed-since-generation'}
        request.update({k:lineage[k] for k in ('generationInputFile','generationInputSha256')})
        if not _evidence_intact(request):
            return {'status':'review-required', 'reason':'actual-generation-input-changed'}
    key = fingerprint(request)
    path = repository / 'requests' / (key + '.json')
    if not path.exists():
        atomic_json(path, request)
    atomic_json(pointer, {'requestFingerprint':key})
    decision_path = repository / 'decisions' / (key + '.json')
    decision = _load(decision_path)
    if decision and (decision.get('requestFingerprint') != key or _verdict(decision) != decision.get('status')):
        decision = {}
    if not decision and pool:
        decision = pool.check(request)
        if decision['status'] in ('accepted', 'rejected'):
            atomic_json(decision_path, {**decision, 'requestFingerprint': key})
    return {'status': decision.get('status','review-required'), 'requestFingerprint':key,'requestFile':str(path),
            'attempts':decision.get('attempts', []), 'reason':decision.get('reason')}


def accepted(output, spu, ids, slot, candidate=None):
    repository, pointer = _locations(output, spu, slot)
    key = _load(pointer).get('requestFingerprint', '')
    if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
        return False
    request = _load(repository / 'requests' / (key + '.json'))
    decision = _load(repository / 'decisions' / (key + '.json'))
    return (fingerprint(request) == key and decision.get('requestFingerprint') == key and decision.get('status') == 'accepted'
            and _verdict(decision) == 'accepted' and request.get('taskDirectory') == str(Path(output).resolve())
            and request.get('spuId') == str(spu) and request.get('slot') == slot
            and set(map(str, ids)) <= set(request.get('skuIds', [])) and bool(ids)
            and (candidate is None or _sha(candidate) == request['candidateSha256']) and _evidence_intact(request))


def approved_dependency(job, kind, members, seed):
    proof = (seed.get('approvedImageSources') or {}).get(kind, {})
    return (proof.get('source') == 'platform-approved' and str(proof.get('spuId')) == str(job.spu_id)
            and proof.get('kind') == kind and set(map(str, members)) <= set(map(str,proof.get('skuIds',[])))
            and bool(members) and proof.get('url') and (seed.get('uploaded_urls') or {}).get(kind) == proof['url'])


def shop_for(prepared, output, agent):
    known = (prepared.coverage or {}).get('shopIdentity') or {}
    output = Path(output).resolve()
    for directory in (output, output.parent):
        plan = _load(directory / agent.AUTO_MAINTAIN_PLAN_NAME)
        if (plan and plan.get('outputDir') == str(directory) and plan.get('planHash') == agent._auto_maintain_plan_hash(plan)):
            known = plan.get('shopIdentity') or known
            break
    return {k: str(known[k]) for k in ('shopId','venderId') if known.get(k)}


def prepare_reviews(prepared, output, references, agent, pool, existing=None, skipped=None):
    """Generated files remain available when a verdict is missing. Do not suppress independent text work."""
    output = Path(output)
    shop = shop_for(prepared, output, agent)
    statuses = {}
    for job in prepared.jobs:
        roles = list(agent._model_kinds(job)) + (['transparent'] if job.needs_transparent else [])
        names = agent.image_names(job.spu_id)
        seed = (existing or {}).get(job.spu_id, {})
        for kind in dict.fromkeys(roles):
            if kind in (skipped or {}).get(job.spu_id, ()):
                continue
            ids = target_ids(job, kind)
            candidate = output / '全部图片' / names[kind]
            if not ids or not candidate.is_file():
                continue
            try:
                reference = agent.resolve_reference(Path(references), job)
            except (OSError, ValueError):
                statuses[f'{job.spu_id}/{kind}'] = {'status':'review-required','reason':'sku-reference-unavailable'}
                continue
            if not group_reviewed(prepared, output, job, ids, kind, reference):
                statuses[f'{job.spu_id}/{kind}'] = {'status':'review-required', 'reason':'exact-sku-reference-group-unverified'}
                continue
            if kind == 'transparent' and _load(candidate.with_suffix('.white-source.json')):
                white = candidate.parent / names['white']
                if not trusted_white(job, ids, white, seed) and not accepted(output, job.spu_id, ids, 'white', white):
                    dependency = {}
                    if white.is_file():
                        dependency = review(output, job.spu_id, ids, 'white', reference, white, pool, shop=shop)
                        statuses[f'{job.spu_id}/transparent-white-source'] = dependency
                    if not accepted(output, job.spu_id, ids, 'white', white):
                        # Queue both exact-byte requests in the same host handoff, without
                        # evaluating the derived image or relaxing its white dependency.
                        pending = {'candidateFile':str(candidate)}
                        dep = _load(candidate.with_suffix('.white-source.json'))
                        if (white.is_file() and dep.get('whiteSha256') == _sha(white)
                                and dep.get('transparentSha256') == _sha(candidate)
                                and dependency.get('status') == 'review-required'):
                            pending.update(review(output, job.spu_id, ids, kind, reference, candidate, None,
                                                  text=seed.get('selling_points', ()), shop=shop))
                        statuses[f'{job.spu_id}/{kind}'] = {**pending, 'status':'needs-white-review'}
                        continue
            result = review(output, job.spu_id, ids, kind, reference, candidate, pool, text=seed.get('selling_points', ()), shop=shop)
            statuses[f'{job.spu_id}/{kind}'] = result
    path = output / '.state/visual-quality/summary.json'
    summary = {'slots': statuses, 'candidateOnly': sum(r['status'] != 'accepted' for r in statuses.values()),
               'platformWrites': 0, 'reportFile': str(path)}
    atomic_json(path, summary)
    return summary


def allow_new_image(output, prepared, job, kind, ids, candidate, seed, agent):
    """Original accepted/unknown writes are reconciled by their existing execution ledger before this check."""
    if approved_dependency(job, kind, ids, seed):
        return True
    if not candidate.is_file() or not accepted(output, job.spu_id, ids, kind, candidate):
        return False
    # A white-derived transparent requires the specific white actually used; a separately supplied
    # transparent can be reviewed directly against its SKU source without inventing a dependency.
    if kind == 'transparent':
        dep = _load(candidate.with_suffix('.white-source.json'))
        if dep:
            if dep.get('transparentSha256') != _sha(candidate):
                return False
            white = candidate.parent / agent.image_names(job.spu_id)['white']
            if not white.is_file() or dep.get('whiteSha256') != _sha(white):
                return False
            return bool(trusted_white(job, ids, white, seed) or accepted(output, job.spu_id, ids, 'white', white))
    return True


def record_platform_white(white, url):
    atomic_json(Path(white).with_suffix('.platform-white.json'), {'url':url, 'sha256':_sha(white)})


def trusted_white(job, ids, white, seed):
    saved = _load(white.with_suffix('.platform-white.json'))
    return (white.is_file() and approved_dependency(job, 'white', ids, seed) and
            saved.get('url') == seed['uploaded_urls']['white'] and saved.get('sha256') == _sha(white))


def note_white_derivation(white, transparent):
    atomic_json(Path(transparent).with_suffix('.white-source.json'),
                {'whiteSha256': _sha(white), 'transparentSha256': _sha(transparent)})


def proven_url(output, prepared, job, kind, ids, seed, agent):
    url = (seed.get('uploaded_urls') or {}).get(kind)
    if not url:
        return False
    if approved_dependency(job, kind, ids, seed):
        return True
    name = agent.image_names(job.spu_id)[kind]
    image = Path(output) / '全部图片' / name
    if not allow_new_image(output, prepared, job, kind, ids, image, seed, agent):
        return False
    ledger = _load(Path(output) / '.state/upload-ledger.json')
    entry = ledger.get('files', {}).get(name, {})
    return bool(image.is_file() and entry.get('status') == 'accepted' and entry.get('url') == url
                and entry.get('sha256') == _sha(image))


def binding_job(job, seed, prepared, output, failures, agent):
    from dataclasses import replace

    roles = list(agent._model_kinds(job)) + (['transparent'] if job.needs_transparent else [])
    held = set()
    for kind in roles:
        ids = target_ids(job, kind)
        if not ids:
            continue
        material_type, _ = agent.JDO_MATERIAL_SLOTS[kind]
        prior = (seed.get('material_bindings') or {}).get(str(material_type), {})
        if prior.get('status') in ('intent','unknown','submitted','approved','pending'):
            continue  # Existing protected requests must reconcile through their original fingerprint.
        if not proven_url(output, prepared, job, kind, ids, seed, agent):
            held.add(kind)
            failures.append({'spuId': job.spu_id, 'slot': kind, 'skuIds': ids, 'reason': 'unverified-image-or-upload'})
    if not held:
        return job
    slots = None if job.target_slots is None else {sid: [slot for slot in items if slot not in held]
                                                   for sid, items in job.target_slots.items()}
    scenes = tuple(order for order in job.scene_orders if 'scene' + str(order) not in held)
    return replace(job, target_slots=slots, needs_white=job.needs_white and 'white' not in held,
                   needs_transparent=job.needs_transparent and 'transparent' not in held,
                   needs_selling_image=job.needs_selling_image and 'selling' not in held,
                   needs_scenes=job.needs_scenes and bool(scenes), scene_orders=scenes,
                   image_kinds=tuple(k for k in agent._model_kinds(job) if k not in held))


def request_evidence(request, prepared, output, seed, job, agent):
    if int(request['materialType']) == 1002:
        return True
    slot_by_coordinate = {coordinate: slot for slot, coordinate in agent.JDO_MATERIAL_SLOTS.items()}
    by_slot = {}
    for row in request['body']['skuMaterials']:
        sku = str(row['skuId'])
        for material in row['materials']:
            slot = slot_by_coordinate.get((int(material['materialType']), int(material['order'])))
            url = (seed.get('uploaded_urls') or {}).get(slot)
            if not slot or not url or agent._material_value(material) != agent._jd_image_url(url):
                return False
            by_slot.setdefault(slot, []).append(sku)
    return bool(by_slot) and all(proven_url(output, prepared, job, slot, ids, seed, agent)
                                 for slot, ids in by_slot.items())

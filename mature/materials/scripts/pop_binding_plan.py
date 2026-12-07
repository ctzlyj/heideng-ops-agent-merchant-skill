"""Receipt-aware material binding shared by employee and merchant entries."""
from pathlib import Path
import time

from pop_audit_scope import confirmed_binding, read_request_materials, request_has_read_gap


def prepare(client, prepared, output_dir, *, agent, build_requests, excluded_bindings=frozenset()):
    output = Path(output_dir)
    state_path = output / '.state' / 'task.json'
    state = agent._load_state(state_path)
    agent._bind_state(state, prepared, state_path)
    material_jobs = [job for job in prepared.jobs if agent._has_material_work(job)]
    requests = []
    authorization_requests = []
    preflight_failures = []
    built = {}
    for job in material_jobs:
        state_item = state['jobs'].setdefault(job.spu_id, {})
        try:
            built[job.spu_id] = build_requests(job, state_item, preflight_failures)
        except Exception as error:
            saved = state_item.setdefault('material_bindings', {})
            if any(row.get('status') not in {None, 'planned', 'mismatch', 'rejected'}
                   for key, row in saved.items() if key != 'preflight'):
                raise agent.JdoWriteUncertainError('original binding inputs missing; preserve receipts and reconcile before generation') from None
            preflight_failures.append({'spuId': job.spu_id, 'reason': str(error)})
            saved['preflight'] = {'status': 'failed', 'reason': str(error), 'updatedAt': int(time.time())}
    approved = {(r['spuId'], int(r['materialType'])) for group in built.values()
                for r in group if confirmed_binding(r, state)}
    skip_reads = excluded_bindings | approved
    scope = (r for group in built.values() for r in group
             if (r['spuId'], int(r['materialType'])) not in skip_reads)
    materials_by_sku, read_gaps = read_request_materials(client, scope, agent.JdoError, workers=agent.READ_CONCURRENCY,
                                                        unavailable_errors=(agent.JdoUnavailableError,))
    for job in material_jobs:
        if job.spu_id not in built:
            continue
        binding_state = state['jobs'][job.spu_id].setdefault('material_bindings', {})
        try:
            desired = built[job.spu_id]
            from pop_safety import missing_only_requests
            fresh = []
            for request in desired:
                saved = binding_state.get(str(request['materialType'])) or {}
                if (job.spu_id, int(request['materialType'])) in excluded_bindings:
                    fresh.append(request)
                elif request_has_read_gap(request, read_gaps):
                    preflight_failures.append({'spuId':job.spu_id, 'materialType':request['materialType'],
                                               'reason':'original SKU/type readback unavailable; no binding submitted'})
                elif saved.get('status') == 'failed' and saved.get('fingerprint') != request['fingerprint']:
                    fresh.extend(missing_only_requests([request], materials_by_sku))
                elif saved.get('status') not in {None, 'planned', 'mismatch'}:
                    from pop_safety import receipt_request
                    original_request = receipt_request(job.spu_id, request['materialType'], saved)
                    if not original_request:
                        raise agent.JdoWriteUncertainError('Original binding request unavailable; reconcile before replay')
                    fresh.append(original_request)
                else:
                    fresh.extend(missing_only_requests([request], materials_by_sku))
            desired = fresh
        except Exception as error:
            if any(item.get('status') not in {None, 'planned', 'mismatch', 'rejected'} for key, item in binding_state.items() if key != 'preflight'):
                raise agent.JdoWriteUncertainError('original binding inputs missing; preserve receipts and reconcile before generation') from None
            preflight_failures.append({'spuId': job.spu_id, 'reason': str(error)})
            binding_state['preflight'] = {'status': 'failed', 'reason': str(error), 'updatedAt': int(time.time())}
            continue
        binding_state.pop('preflight', None)
        authorization_requests.extend((request for request in desired if (job.spu_id, int(request['materialType'])) not in excluded_bindings))
        for request in desired:
            key = str(request['materialType'])
            previous = binding_state.get(key) or {}
            if (job.spu_id, int(request['materialType'])) in excluded_bindings:
                if previous.get('status') not in {None, 'excluded-appeal'}:
                    raise ValueError(f"SPU {job.spu_id} type {key} 已有执行回执，不能用 --exclude-binding 覆盖，请先对账")
                binding_state[key] = {'status': 'excluded-appeal', 'reason': '人工申诉接管，本槽不重绑', 'updatedAt': int(time.time())}
                continue
            has_receipt = previous.get('status') not in {None, 'planned', 'mismatch'}
            if has_receipt and previous.get('status') == 'failed' and previous.get('fingerprint') != request['fingerprint']:
                # A definite platform failure is not an unknown write: a new image means a new request.
                has_receipt = False
                previous = {**previous, 'status': 'planned'}
                binding_state[key] = previous
            if has_receipt and previous.get('fingerprint') != request['fingerprint']:
                raise agent.JdoWriteUncertainError('binding fingerprint changed; preserve and reconcile the original request')
            if (job.spu_id, int(request['materialType'])) in approved:
                continue
            status, reason = agent._evaluate_binding_request(request, materials_by_sku)
            current = {**previous, 'request': request, 'fingerprint': request['fingerprint'], 'status': status, 'reason': reason, 'updatedAt': int(time.time())}
            if status in {'approved', 'pending'}:
                if previous.get('status') in {'intent', 'unknown', 'submitted', 'failed'}:
                    current['reconciliation'] = {'previousStatus': previous['status'], 'previousReason': previous.get('reason'), 'verifiedAt': int(time.time())}
                binding_state[key] = current
                continue
            if previous.get('status') == 'rejected':
                continue
            if has_receipt:
                if status == 'failed':
                    binding_state[key] = {**current, 'status': 'rejected'}
                    continue
                raise agent.JdoWriteUncertainError(f'SPU {job.spu_id} type {key}: exact readback unresolved; do not replay')
            binding_state[key] = {**current, 'status': 'planned'}
            requests.append(request)
    agent._save_state(state_path, state)
    targets = []
    for job in prepared.jobs:
        material_types = sorted({int(request['materialType']) for request in requests if request['spuId'] == job.spu_id})
        if material_types:
            targets.append({'spuId': job.spu_id, 'skuCount': job.sku_count, 'materialTypes': material_types, 'overwrite': True})
    return agent.MaterialBindingPlan(prepared, output, tuple(requests), tuple(authorization_requests), tuple(targets), tuple(preflight_failures))


def execute(client, plan, *, agent, on_submitted=None, on_readback_start=None):
    state_path = plan.output_dir / '.state' / 'task.json'
    state = agent._load_state(state_path)
    agent._bind_state(state, plan.prepared, state_path)
    from pop_binding_checkpoint import submit
    from pop_visual_quality import request_evidence
    jobs = {job.spu_id: job for job in plan.prepared.jobs}
    ready = []
    held = []
    for request in plan.requests:
        spu = request['spuId']
        if request_evidence(request, plan.prepared, plan.output_dir, state['jobs'][spu], jobs[spu], agent):
            ready.append(request)
        else:
            held.append({'spuId':spu, 'materialType':request['materialType'], 'reason':'image-evidence-changed-before-write'})
    if held:
        from dataclasses import replace
        held_types = {(item['spuId'], item['materialType']) for item in held}
        authorized = tuple(r for r in plan.authorization_requests if (r['spuId'], r['materialType']) not in held_types)
        plan = replace(plan, requests=tuple(ready), authorization_requests=authorized, preflight_failures=(*plan.preflight_failures,*held))
    requests_by_spu = {}
    for request in plan.authorization_requests:
        requests_by_spu.setdefault(request['spuId'], []).append(request)
    submitted, browser_required, request_errors = submit(agent, client, ready, state_path, state, on_submitted=on_submitted)
    if on_readback_start is not None:
        on_readback_start(submitted)
    materials_by_sku, read_gaps = {}, {}
    if not browser_required:
        materials_by_sku, read_gaps = read_request_materials(
            client, (r for r in plan.authorization_requests if not confirmed_binding(r, state)),
            agent.JdoError, workers=agent.READ_CONCURRENCY, unavailable_errors=(agent.JdoUnavailableError,))
    for request in plan.authorization_requests:
        spu_id = request['spuId']
        material_type = int(request['materialType'])
        key = (spu_id, material_type)
        binding_state = state['jobs'].setdefault(spu_id, {}).setdefault('material_bindings', {})
        previous = binding_state.get(str(material_type)) or {}
        if key in request_errors:
            status, reason = ('rejected', request_errors[key])
        elif previous.get('status') == 'rejected':
            status, reason = ('rejected', previous.get('reason', 'official request rejected'))
        elif confirmed_binding(request, state):
            continue
        elif request_has_read_gap(request, read_gaps):
            status, reason = 'unknown', 'exact SKU/type readback unavailable; preserve original receipt'
        elif materials_by_sku:
            status, reason = agent._evaluate_binding_request(request, materials_by_sku)
            if status == 'mismatch':
                raise agent.JdoWriteUncertainError('binding readback does not yet match; do not replay accepted writes')
            if status == 'failed':
                status = 'rejected'
        else:
            current = binding_state.get(str(material_type)) or {}
            status, reason = (current.get('status', 'failed'), current.get('reason', 'verification unavailable'))
        binding_state[str(material_type)] = {**previous, 'fingerprint': request['fingerprint'], 'status': status, 'reason': reason, 'updatedAt': int(time.time())}
    agent._save_state(state_path, state)
    approved_jobs = []
    pending_jobs = []
    failed_jobs = []
    reasons: dict[str, str] = {item['spuId']: item['reason'] for item in plan.preflight_failures}
    for job in plan.prepared.jobs:
        bindings = state['jobs'].setdefault(job.spu_id, {}).get('material_bindings') or {}
        statuses = [bindings.get(str(item['materialType']), {}) for item in requests_by_spu.get(job.spu_id, [])]
        if not statuses and job.spu_id not in reasons:
            continue
        if job.spu_id in reasons or any((item.get('status') in {'failed', 'rejected'} for item in statuses)):
            failed_jobs.append(job)
            details = [item.get('reason') for item in statuses if item.get('status') in {'failed', 'rejected'}]
            reasons[job.spu_id] = reasons.get(job.spu_id) or '；'.join(dict.fromkeys(filter(None, details))) or 'binding failed'
        elif any((item.get('status') in {'pending', 'submitted'} for item in statuses)):
            pending_jobs.append(job)
            reasons[job.spu_id] = 'waiting for audit status 4'
        elif all((item.get('status') == 'approved' for item in statuses)):
            approved_jobs.append(job)
            reasons[job.spu_id] = 'all planned materials approved'
        else:
            failed_jobs.append(job)
            reasons[job.spu_id] = 'binding state is incomplete'
    success_path = agent._write_binding_workbook(plan.output_dir / '素材绑定成功清单.xlsx', '绑定成功SPU', approved_jobs, reasons)
    pending_path = agent._write_binding_workbook(plan.output_dir / '素材绑定审核中清单.xlsx', '审核中SPU', pending_jobs, reasons)
    failure_path = agent._write_binding_workbook(plan.output_dir / '素材绑定失败SPU清单.xlsx', '绑定失败SPU', failed_jobs, reasons)
    failures = tuple((f'SPU {job.spu_id}: {reasons[job.spu_id]}' for job in failed_jobs))
    return agent.MaterialBindingResult(submitted, len(approved_jobs), len(pending_jobs), len(failed_jobs), browser_required, False, None, success_path, pending_path, failure_path, failures)

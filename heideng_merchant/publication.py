"""Keep the current publication instruction separate from image production and its budget."""
import argparse
from contextlib import contextmanager
from pathlib import Path

from . import refresh_selection as selection
from .refresh_storage import FileLock, atomic_json, read_json


def options(arguments):
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--publish-plan', action='append', default=[])
    parser.add_argument('--bind-sample-sku', action='append', default=[])
    parser.add_argument('--sample-key', action='append', default=[])
    opts, rest = parser.parse_known_args(arguments)
    if any(len(v) > 1 for v in (opts.publish_plan, opts.bind_sample_sku, opts.sample_key)):
        raise ValueError('一次操作只能选择一个发布范围和一份样张')
    if opts.publish_plan and opts.bind_sample_sku or opts.sample_key and not opts.bind_sample_sku:
        raise ValueError('批量上线和单规格样张试发是独立交办')
    return (next(iter(opts.publish_plan), None), next(iter(opts.bind_sample_sku), None),
            next(iter(opts.sample_key), None), rest)


def _configured_scope(job):
    return selection.digest({k: job.get(k) for k in
        ('profile','venderId','shopId','shopName','productIds','scope','mainPositions','mainSelection')})


def configure(job, request):
    if request == 'planned':
        job['publicationRequest'] = {'kind':'planned', 'scopeHash':_configured_scope(job)}


def _plan_hash(plan):
    return plan.get('selectionSha256') or selection.digest(plan)


def _control(run):
    return Path(run)/'.state'/'gallery-publication.json'


def _root(run, job):
    if 'publicationTrial' not in job:
        return run
    if run.parent.name != '.sku-trials':
        raise ValueError('单规格原样张任务归属已变化')
    return run.parent.parent


def check_detail(run, job):
    """An independent detail edit must not silently become part of a single-SKU trial."""
    if 'publicationTrial' in job or (read_json(_control(_root(run,job)), {}) or {}).get('kind') in ('pilot','sku'):
        raise ValueError('single-sku-publication-only: 本次交付仅覆盖原 SKU 首图')


def requires_scope(job, plan):
    if job.get('mainSelection') or plan.get('selectionMode'):
        return True
    scopes = plan.get('scopes') or [job.get('scope') or 'main']
    positions = plan.get('positionFilter') or job.get('mainPositions') or []
    if not {'main', 'both'}.intersection(scopes):
        return False
    return (not positions or any(str(pos) == '1' for pos in positions)
            or any(str(row.get('position')) in ('1','pos1','front')
                   for product in plan.get('products', []) for row in product.get('positions', [])))


@contextmanager
def writing(run, job, plan, pids, clean_url, *, expected=None, publish_plan=None):
    """Check and hold the original task's authority through this dispatch (or its preflight)."""
    run = Path(run).resolve()
    parent = _root(run, job)
    control = _control(parent)
    if not (requires_scope(job, plan) or control.exists() or 'publicationTrial' in job
            or expected is not None or publish_plan is not None or job.get('publicationRequest')):
        yield
        return
    selection.verify_frozen(job, plan, run)
    fingerprint = _plan_hash(plan)
    with FileLock(control.with_suffix('.lock')):
        active = read_json(control, {})
        if parent != run:
            trial = job['publicationTrial']
            if (publish_plan is not None or active.get('kind') != 'pilot'
                    or active.get('child') != run.name or active.get('skuId') != trial.get('skuId')
                    or active.get('planHash') != trial.get('parentPlanSha256')
                    or active.get('childPlanHash') != fingerprint
                    or (expected is not None and expected != active['skuId'])):
                raise ValueError('single-sku-publication-only: 当前交办与这份试发计划不符')
            selection.sku_handoff(job, plan, run, pids, clean_url, expect_sku_id=active['skuId'])
        elif publish_plan is not None:
            if expected is not None or publish_plan != fingerprint:
                raise ValueError('publication-plan-mismatch: 需要本次另行获准的冻结计划摘要')
            if active.get('kind') == 'pilot' and _unfinished_write(run, active):
                raise ValueError('原单 SKU 试发有待核对的写入，请先查原回执')
            atomic_json(control, {'kind':'planned','planHash':fingerprint})
        elif active.get('kind') == 'pilot':
            raise ValueError('single-sku-publication-only: 请从原样张使用 --bind-sample-sku 续办这一个 SKU')
        elif expected is not None:
            selection.sku_handoff(job, plan, run, pids, clean_url, expect_sku_id=expected)
            atomic_json(control, {'kind':'sku','planHash':fingerprint,'skuId':expected})
        elif active:
            if active.get('planHash') != fingerprint or active.get('kind') not in ('sku','planned'):
                raise ValueError('publication-plan-mismatch: 原发布范围已变化')
            if active['kind'] == 'sku':
                selection.sku_handoff(job, plan, run, pids, clean_url, expect_sku_id=active['skuId'])
        elif job.get('publicationRequest') == {'kind':'planned','scopeHash':_configured_scope(job)}:
            atomic_json(control, {'kind':'planned','planHash':fingerprint})
        else:
            raise ValueError('publication-scope-required: 准备范围和生成费用没有指定本次上线范围。单 SKU 用 --bind-sample-sku；已明确整批上线时用 --publish-plan '+fingerprint)
        yield


def latest_pilot(run, sku=None):
    active = read_json(_control(run), {})
    if active.get('kind') != 'pilot' or (sku is not None and active.get('skuId') != sku):
        return None
    result = {'skuId':active['skuId'], 'status':'pending', 'consumerPageStatus':'unchecked'}
    name = active.get('child')
    if name and Path(name).name == name:
        child = Path(run)/'.sku-trials'/name
        receipt = read_json(child/'pilot-result.json', {})
        if receipt.get('planHash') == active.get('childPlanHash') and receipt.get('skuId') == active['skuId']:
            return receipt
    return result


def _unfinished_write(run, active):
    name = active.get('child')
    if not name or Path(name).name != name:
        return False
    child = run/'.sku-trials'/name
    result = read_json(child/'pilot-result.json', {}) or {}
    if result.get('planHash') == active.get('childPlanHash') and result.get('verifiedSkuId') == active.get('skuId'):
        return False
    uploads = read_json(child/'uploads.json', {}) or {}
    return (any(row.get('status') not in ('succeeded','rejected') for row in uploads.values())
            or bool(read_json(child/'patch-results.json', {})) or any((child/'patch-bodies').glob('patch_*.json')))


def bind_sample(common, run, sku, sample_key, run_step):
    """Publish exactly one existing image; this route has no generate, detail, or batch continuation."""
    from .sample_publication import prepare_pilot
    run = Path(run).resolve()
    if selection.identifiers([sku]) != [sku] or run.parent.name == '.sku-trials':
        raise ValueError('请从原样张任务指定本次的 SKU')
    parent_job = common.load_job(run)
    parent_plan = read_json(run/'plan-batch.json')
    if not parent_plan:
        raise ValueError('原样张任务缺少冻结计划')
    selection.sku_handoff(parent_job,parent_plan,run,[],common.clean_url,lookup_sku_id=sku)
    control = _control(run)
    with FileLock(control.with_suffix('.lock')):
        active = read_json(control, {})
        fingerprint = _plan_hash(parent_plan)
        if (active.get('kind') == 'pilot' and (active.get('skuId') != sku or
                sample_key is not None and sample_key != active.get('sampleKey')) and _unfinished_write(run, active)):
            raise ValueError('原试发写入的回执仍待核对，请从原任务复查后再安排另一项写入')
        if (active.get('kind'), active.get('skuId'), active.get('planHash')) != ('pilot', sku, fingerprint):
            active = {'kind':'pilot','skuId':sku,'planHash':fingerprint}
            atomic_json(control, active)
        selected_key = sample_key if sample_key is not None else active.get('sampleKey')
        child, key, pid = prepare_pilot(common, run, sku, selected_key)
        child = Path(child).resolve()
        if child.parent != run/'.sku-trials':
            raise ValueError('单 SKU 试发目录不属于原任务')
        child_plan = read_json(child/'plan-batch.json')
        if active.get('child') and active['child'] != child.name and selected_key == active.get('sampleKey'):
            raise ValueError('原样张内容发生变化，请保留其试发回执并核对认可的文件')
        active.update(child=child.name, childPlanHash=_plan_hash(child_plan),
                      sampleKey=read_json(child/'job.json')['publicationTrial']['sampleKey'])
        atomic_json(control, active)
    # Child stages acquire the same original scope lock before making a platform write.
    for step in ('upload','patch'):
        code, _, _ = run_step(child,step,[str(pid),'--expect-sku-id',sku],0)
        if code:
            result = {'status':'needs-reconciliation','stage':step,'skuId':sku,'planHash':_plan_hash(child_plan),
                      'buyerUrl':f'https://item.jd.com/{sku}.html','runDirectory':str(child),
                      'consumerPageStatus':'unchecked','generatedRequests':0}
            atomic_json(child/'pilot-result.json', result)
            return result
    scope, = selection.sku_handoff(common.load_job(child),child_plan,child,[str(pid)],common.clean_url,expect_sku_id=sku)
    patch = (read_json(child/'patch-results.json', {}) or {}).get(str(pid), {})
    checked = selection.scope_receipt(scope, patch)
    result = {'status':'verified-in-edit-detail' if checked['verifiedSkuId'] == sku else 'needs-reconciliation',
              'skuId':sku,'buyerUrl':scope['buyerUrl'],'verifiedSkuId':checked['verifiedSkuId'],
              'affectedSkuIds':scope['mappedSkuIds'], 'changedSlots':patch.get('changedSlots'),
              'planHash':_plan_hash(child_plan),'sampleKey':active['sampleKey'],'assetKey':key,'runDirectory':str(child),
              'consumerPageStatus':'unchecked','generatedRequests':0}
    atomic_json(child/'pilot-result.json',result)
    return result

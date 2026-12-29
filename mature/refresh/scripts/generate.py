"""Generate host-designed images from the scoped plan, retaining original paid receipts."""

import argparse
from collections import Counter
import hashlib
import io
import json
import math
import os
import re
import signal
from statistics import median
import sys
import threading
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_window  # noqa: F401
import _common as common

from heideng_merchant.mature_image import MerchantImageClient
from heideng_merchant.image_concurrency import LiveBatch, hard_limit_from, live_progress, set_concurrency, worker_limit
from heideng_merchant.image_models import MODELS, model_for
from heideng_merchant.creative_images import CreativeOrder, host_prompt
from heideng_merchant.image_budget import ExistingImageIntent
from heideng_merchant.refresh_selection import digest, import_sample, verify_frozen
from heideng_merchant.safety import atomic_json, file_sha, is_linked, safe_join
from heideng_merchant.state import FileLock
LOCK = threading.RLock()
def source_path(task, sources: Path) -> Path:
    key = task.get("sourceKey") or task["key"]
    path = sources / (key + ".img")
    if not path.exists():
        raise SystemExit("source image missing: %s (rerun download_sources.py)" % path)
    return path


def resolve_selected_references(product_id, sources: Path, spec, primary_sha: str) -> list[dict]:
    """Resolve Agent-selected extra reference images strictly under <run>/sources/."""
    if spec is None:
        return []
    if not isinstance(spec, list):
        raise ValueError("referenceImages 须为字符串或轮播位列表")
    from heideng_merchant.lts4ai_client import MAX_REFERENCE_IMAGES
    cap = max(0, MAX_REFERENCE_IMAGES - 1)
    if len(spec) > cap:
        raise ValueError(f"单图附传参考图最多 {cap} 张")
    angle_dir = sources / "reference-angles"
    pos_file_re = re.compile(rf"^{re.escape(str(product_id))}-pos(\d+)-[0-9a-f]+\.img$")
    result = []
    seen_hashes = {primary_sha}
    for selector in spec:
        entry = None
        pos_num = None
        if isinstance(selector, int) and not isinstance(selector, bool):
            pos_num = selector
        elif isinstance(selector, str):
            text = selector.strip()
            if not text:
                raise ValueError("referenceImages 包含空路径")
            m_pos = re.fullmatch(r"(?i)pos(\d+)", text)
            if m_pos:
                pos_num = int(m_pos.group(1))
            else:
                candidate = safe_join(sources, text)
                if not candidate.is_file() and "/" not in text:
                    alt = safe_join(sources, f"reference-angles/{text}")
                    if alt.is_file():
                        candidate = alt
                if not candidate.is_file():
                    raise ValueError(f"指定的参考图不存在：{text}")
                entry = candidate
                m_name = pos_file_re.fullmatch(entry.name)
                if m_name:
                    pos_num = int(m_name.group(1))
        else:
            raise ValueError("referenceImages 条目须为 sources 内相对路径或轮播位编号")
        if entry is None:
            if pos_num is None or pos_num < 1:
                raise ValueError(f"参考图轮播位无效：{selector}")
            if not angle_dir.is_dir():
                raise ValueError(f"未找到已下载的参考角度图目录，无法解析 pos{pos_num}")
            matches = sorted(
                p for p in angle_dir.iterdir()
                if p.is_file() and (m := pos_file_re.fullmatch(p.name)) and int(m.group(1)) == pos_num
            )
            if not matches:
                raise ValueError(f"商品 {product_id} 未找到已下载的参考图 pos{pos_num}")
            entry = matches[0]
        rel = entry.relative_to(sources).as_posix()
        sha = file_sha(entry)
        if sha in seen_hashes:
            continue
        seen_hashes.add(sha)
        row = {"file": rel, "sha256": sha}
        if pos_num is not None:
            row["position"] = pos_num
        result.append(row)
    return result


class PinnedClient:
    def __init__(self, model, api_key):
        if model not in MODELS:
            raise ValueError('merchant-image-model-not-configured')
        self.model = model
        self.client = MerchantImageClient(api_key, model=model)

    def edit_image(self, *, prompt, images, size, **options):
        return self.client.edit(prompt=prompt, images=images, size=size, **options)

    def last_receipt(self):
        return self.client.last_receipt()


def stop_path(run):
    return run / '.state' / 'refresh-generation-stop.json'


def pause(run, category):
    path = stop_path(run)
    with FileLock(path.with_suffix('.lock')):
        prior = common.load_json(path) or {}
        if prior.get('active'):
            return prior
        record = {'active':True, 'stopId':uuid4().hex, 'category':category}
        atomic_json(path, record)
        return record


def local_output(run, key, record):
    path = run/'generated'/(key+'.png')
    try:
        if not path.is_file():
            return 'missing'
        if not record.get('outputSha256'):
            return 'present-without-original-hash'
        return 'verified' if file_sha(path) == record['outputSha256'] else 'digest-mismatch'
    except OSError:
        return 'unreadable'


def dimension_mismatch(row):
    """Local status only. Never turn a size discrepancy into acceptance or a retry."""
    recovery = row.get('operationRecovery')
    validation = (recovery.get('localValidation') if isinstance(recovery, dict) else None) or row.get('localValidation')
    if not isinstance(validation, dict) or validation.get('code') != 'image_dimensions_mismatch':
        return {}
    sizes = {field:validation.get(field) for field in ('expectedSize','observedSize')}
    if not all(isinstance(s,str) and re.fullmatch(r'[1-9][0-9]{0,7}x[1-9][0-9]{0,7}',s) for s in sizes.values()):
        return {}
    (w,h), (actual_w,actual_h) = [map(int,s.split('x')) for s in sizes.values()]
    if (w,h) == (actual_w,actual_h):
        return {}
    relation = 'different-aspect'
    if w*actual_h == h*actual_w:
        relation = 'same-aspect-larger' if actual_w>w else 'same-aspect-smaller'
    return {**sizes, 'dimensionMismatch':relation, 'retryAllowed':False}


def generation_status(run, keys=None, *, check_outputs=False):
    ledger = common.load_json(run/'internal-generation.json') or {}
    if keys is None:
        keys = (common.load_json(run/'plan-batch.json') or {}).get('tasks', {})
    counts, recorded, outputs, examples = {}, {}, {}, []
    mismatches = Counter()
    categories, transports, http_statuses, model_stats = {}, {}, {}, {}
    starts, finishes, successes, rate_limits = [], [], [], []
    awaiting = 0
    for key in keys:
        row = ledger.get(key) or {}
        state = row.get('status', 'not-started')
        recorded[state] = recorded.get(state, 0) + 1
        for attempt in row.get('attemptHistory') or [row]:
            if isinstance(attempt.get('startedAt'), (int, float)):
                starts.append(attempt['startedAt'])
            if isinstance(attempt.get('finishedAt'), (int, float)):
                finishes.append(attempt['finishedAt'])
            if attempt.get('category') == 'rate-limited':
                rate_limits.append({'key':key, **{field:attempt[field] for field in
                    ('model','httpStatus','finishedAt','retryAfter','retryNotBefore','disposition','safeRetry','requestId')
                    if attempt.get(field) is not None}})
        if state == 'succeeded' and row.get('finishedAt') is not None:
            successes.append((row['finishedAt'], key))
        if state == 'unknown' and row.get('startedAt') is not None and row.get('finishedAt') is None:
            awaiting += 1
        for counts_by_field, field in ((categories,'category'), (transports,'transportReason'), (http_statuses,'httpStatus')):
            value = row.get(field)
            if value is not None:
                counts_by_field[value] = counts_by_field.get(value, 0) + 1
        if row.get('model'):
            stats = model_stats.setdefault(row['model'], {'outcomes':{}, 'successDurations':[]})
            stats['outcomes'][state] = stats['outcomes'].get(state, 0) + 1
            if state == 'succeeded' and row.get('disposition') != 'recovered' and isinstance(row.get('elapsed'), (float,int)):
                stats['successDurations'].append(row['elapsed'])
        local = None
        if check_outputs and state == 'succeeded':
            local = local_output(run, key, row)
            outputs[local] = outputs.get(local,0) + 1
            if local in ('missing','digest-mismatch','unreadable'):
                state = 'local-output-unverified'
        counts[state] = counts.get(state, 0) + 1
        mismatch = dimension_mismatch(row) if state not in ('not-started','succeeded') else {}
        if mismatch:
            mismatches[mismatch['dimensionMismatch']] += 1
        if state not in ('not-started','succeeded') and len(examples) < 12:
            examples.append({'key':key, 'status':state, **mismatch, **({'recordedStatus':row['status'],'localOutput':local} if local else {}),
                             **{k:row[k] for k in
                ('category','disposition','httpStatus','providerCode','transportPhase','transportReason',
                 'requestId','upstreamRequestId','recoveryId','operationId','recoveryStatus',
                 'reservationId','attempts','elapsed') if row.get(k) is not None}})
    job = common.load_json(run/'job.json') or {}
    quote = common.load_json(run/'image-quote.json') or {}
    selected = quote.get('selectedUnits')
    quoted_count = len(set(selected).intersection(keys)) if isinstance(selected, list) else None
    first_at = min(starts, default=None)
    first_image = None
    if successes and first_at is not None:
        completed, key = min(successes)
        first_image = {'key':key, 'at':completed, 'secondsFromFirstDispatch':round(completed - first_at, 2)}
    for stats in model_stats.values():
        durations = stats.pop('successDurations')
        stats['timedSuccessCount'] = len(durations)
        stats['medianSuccessfulSeconds'] = round(median(durations), 2) if durations else None
    return {'scopeCount':len(keys), 'counts':counts, 'pause':common.load_json(stop_path(run)),
            'dimensionMismatchCounts':dict(mismatches),
            **({'dimensionAdvice':'保留原件并按原单核对尺寸和费用。不能自动放大、重发或发布。'} if mismatches else {}),
            'recordedCounts':recorded, 'localOutputs':outputs, 'receiptExamples':examples,
            'receiptFile':str(run/'internal-generation.json'),
            'outcomesByCategory':categories, 'httpStatuses':http_statuses, 'transportReasons':transports,
            'awaitingFinalReceipt':awaiting, 'firstDispatchAt':first_at,
            'lastCompletionAt':max(finishes, default=None), 'firstSuccess':first_image,
            'configuredConcurrency':worker_limit(job, default_request_limit=8),
            'configuredHardLimit':hard_limit_from(job), 'lastQuoteSelectedInScope':quoted_count,
            'liveConcurrency':live_progress(run, lock=FileLock),
            'rateLimitAttemptCount':len(rate_limits),
            'recentRateLimits':sorted(rate_limits, key=lambda row: row.get('finishedAt',0), reverse=True)[:8],
            'byModel':model_stats}


def check_pause(run, resume_id, release=False):
    path = stop_path(run)
    with FileLock(path.with_suffix('.lock')):
        control = common.load_json(path) or {}
        if resume_id:
            if control.get('active') is not True or resume_id != control.get('stopId'):
                raise ValueError('原暂停回执不符，未恢复')
            if release:
                atomic_json(path, {**control, 'active':False})
        elif control.get('active'):
            print(json.dumps(generation_status(run), ensure_ascii=False))
            raise SystemExit(2)


def delivery_error(error):
    from heideng_merchant.mature_image import ImageDeliveryError
    if isinstance(error, ImageDeliveryError):
        result = {'category':error.category, 'disposition':error.disposition, 'httpStatus':error.http_status,
                'requestId':error.request_id, 'upstreamRequestId':error.upstream_request_id, 'recoveryId':error.recovery_id,
                'retryAfter':error.retry_after, 'safeRetry':error.safe_retry}
        result.update(error.diagnostics)
        if type(error.retry_after) in (int,float) and math.isfinite(error.retry_after) and error.retry_after > 0:
            result['retryNotBefore'] = time.time() + error.retry_after
        return result
    category = 'transport' if isinstance(error, (OSError, TimeoutError)) else 'unknown'
    return {'category':category, 'disposition':'unknown', 'safeRetry':False}


def save_generation_ledger(path, ledger):
    # File scanners on Windows can briefly keep the destination open. Never truncate
    # the existing ledger to work around a sharing violation.
    for attempt in range(8):
        try:
            atomic_json(path, ledger)
            return
        except PermissionError:
            if os.name != 'nt' or attempt == 7:
                raise
            time.sleep(.15 * (attempt + 1))


def save_record(paths, key, row):
    with LOCK:
        paths['ledger'][key] = row
        save_generation_ledger(paths['ledger_path'], paths['ledger'])


def finish_attempt(paths, key, row, details):
    attempt = {**row['attemptHistory'][-1], **details}
    record = {**row, **details, 'attemptHistory':[*row['attemptHistory'][:-1], attempt]}
    save_record(paths, key, record)
    return record


def interrupted(_signum, _frame):
    raise KeyboardInterrupt()


def save_png(run, key, data, expected_size=None):
    out = safe_join(run/'generated', key+'.png')
    out.parent.mkdir(parents=True, exist_ok=True)
    staged = out.with_suffix('.'+uuid4().hex+'.tmp')
    try:
        with Image.open(io.BytesIO(data)) as generated:
            generated.load()
            if expected_size not in (None, 'auto') and generated.size != tuple(map(int, expected_size.split('x'))):
                raise ValueError('原图尺寸与报价不符')
            generated.save(staged, format='PNG')
        result = {'bytes':staged.stat().st_size, 'outputSha256':file_sha(staged)}
        os.replace(staged, out)
        return result
    finally:
        staged.unlink(missing_ok=True)


def work(key, item, client, paths, retry_of=None):
    design = paths['order'].quote['designs'][key]
    with tempfile.TemporaryDirectory(prefix='refresh-reference-') as tmp:
        try:
            raw = source_path(item, paths['sources']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != design['sourceSha256']:
                raise ValueError('source-changed')
            with Image.open(io.BytesIO(raw)) as image:
                extension = {'JPEG':'.jpg', 'PNG':'.png', 'WEBP':'.webp','GIF':'.gif'}.get(image.format)
                image.verify()
            if not extension:
                raise ValueError('unsupported-source')
            ref = Path(tmp)/('reference'+extension)
            ref.write_bytes(raw)
            images = [ref]
            for idx, extra in enumerate(design.get('extraReferences') or [], 2):
                extra_path = safe_join(paths['sources'], extra['file'])
                extra_raw = extra_path.read_bytes()
                if hashlib.sha256(extra_raw).hexdigest() != extra['sha256']:
                    raise ValueError('extra-reference-changed')
                with Image.open(io.BytesIO(extra_raw)) as extra_image:
                    extra_ext = {'JPEG':'.jpg', 'PNG':'.png', 'WEBP':'.webp', 'GIF':'.gif'}.get(extra_image.format)
                    extra_image.verify()
                if not extra_ext:
                    raise ValueError('unsupported-extra-reference')
                extra_ref = Path(tmp)/f'reference-{idx}{extra_ext}'
                extra_ref.write_bytes(extra_raw)
                images.append(extra_ref)
        except (SystemExit, OSError, ValueError, SyntaxError):
            if not retry_of:
                save_record(paths, key, {**design, 'status':'not-submitted','attempts':0,
                                         'category':'source-unverified','disposition':'not-submitted'})
            return

        with LOCK, FileLock(stop_path(paths['run']).with_suffix('.lock')):
            if paths['budget_blocked'].is_set() or (common.load_json(stop_path(paths['run'])) or {}).get('active'):
                return
            try:
                operation = {}
                if paths.get('useOperationRecovery') and not retry_of:
                    operation = {'operation':{'model':client.model, 'size':design['size'],
                                              'productId':str(design['productId'])}}
                reservation = paths['order'].reserve(key, retry_of=retry_of, **operation)
            except ExistingImageIntent:
                if not retry_of:
                    save_record(paths, key, {**design,'status':'unknown','category':'existing-reservation',
                                             'safeRetry':False})
                return
            except ValueError:
                # A declined budget check made no provider call. Keep any prior attempt intact.
                paths['budget_blocked'].set()
                return
            previous = paths['ledger'].get(key) or {}
            history = previous.get('attemptHistory', [])
            intent = {'status':'unknown','model':client.model,'reservationId':reservation['reservationId'],
                      'approvalRef':paths['order'].approval['approvalRef'], 'startedAt':time.time()}
            operation_id = reservation.get('operationId')
            if operation_id:
                intent['operationId'] = operation_id
            record = {**design, **intent, 'attempts':len(history)+1, 'attemptHistory':[*history,intent]}
            save_record(paths, key, record)
        started = time.monotonic()
        try:
            data = client.edit_image(prompt=item['prompt'], images=images, size=design['size'],
                                     **({'operation_id':operation_id} if operation_id else {}))
            ack = client.last_receipt() or {}
        except Exception as error:
            details = delivery_error(error)
            details.update(elapsed=round(time.monotonic()-started, 2), finishedAt=time.time())
            details['status'] = ('rejected' if details['category'] == 'content-rejected'
                                 and details['disposition'] == 'rejected' else details['disposition'])
            # Only a content refusal may be treated as an intentional retain in later publishing stages.
            if details['status'] == 'rejected' and details['category'] != 'content-rejected':
                details['status'] = 'provider-refused'
            if details['category'] in ('authentication','quota'):
                pause(paths['run'], details['category'])
            if details['disposition'] == 'not-submitted' and details['safeRetry']:
                from heideng_merchant.fee_consent import record_nonacceptance
                record_nonacceptance(paths['order'].approval, paths['run'], reservation['reservationId'], key)
            if operation_id:
                details['safeRetry'] = False  # Reconcile a numbered operation only via its GET endpoints.
            finish_attempt(paths, key, record, details)
            return
        try:
            output = save_png(paths['run'], key, data, design['size'] if operation_id else None)
            details = dict(status='succeeded', **output, **ack)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            details = {**ack,'status':'unknown','category':'invalid-result','disposition':'unknown','safeRetry':False}
        details.update(elapsed=round(time.monotonic()-started, 2), finishedAt=time.time())
        finish_attempt(paths, key, record, details)
        if details['status'] == 'succeeded':
            return key


def can_retry(row):
    return (not row.get('operationId') and row.get('status') == 'not-submitted' and row.get('safeRetry') is True
            and row.get('attempts') == 1 and bool(row.get('reservationId'))
            and row.get('category') in ('transport','upstream','rate-limited','model-unavailable','local-before-send'))


def recover_original(run, product_ids, units):
    """Retrieve the original operation. This path never opens a CreativeOrder or reserves a POST."""
    from heideng_merchant.fee_consent import verify_image_operation
    from heideng_merchant.mature_image import merchant_key

    job = common.load_job(run)
    plan = common.load_json(run/'plan-batch.json')
    if not plan or not isinstance(plan.get('tasks'),dict):
        raise ValueError('原批图位计划缺失')
    verify_frozen(job, plan, run)
    tasks = common.plan_tasks(plan, product_ids)
    if set(product_ids) - {str(item['productId']) for item in tasks.values()} or set(units) - tasks.keys():
        raise ValueError('指定商品或图位不在原计划内')
    shop = {name:job[name] for name in ('profile','venderId','shopName')}
    path = run/'internal-generation.json'
    ledger = common.load_json(path) or {}
    counts, clients = {}, {}
    local_validation_counts, provider_reason_counts = Counter(), Counter()
    for key in dict.fromkeys(units or tasks):
        row = ledger.get(key) or {}
        if row.get('status') == 'succeeded' and local_output(run, key, row) == 'verified':
            result = 'already-delivered'
        elif not row.get('operationId'):
            result = 'no-original-operation' if row else 'not-started'
        else:
            try:
                verify_image_operation(run, key, row, shop, tasks[key]['productId'])
            except ValueError:
                counts['original-binding-unverified'] = counts.get('original-binding-unverified',0) + 1
                continue
            model = row['model']
            if model not in clients:
                clients[model] = MerchantImageClient(merchant_key(), model=model, recovery_only=True)
            receipt, image = clients[model].recover(row['operationId'], size=row['size'])
            local_code = receipt.get('localValidation', {}).get('code')
            if local_code:
                local_validation_counts[local_code] += 1
            if receipt.get('providerReason'):
                provider_reason_counts[receipt['providerReason']] += 1
            result = receipt.get('reason') or receipt.get('recovery') or 'unknown'
            updated = {**row, 'operationRecovery':receipt, 'recoveryCheckedAt':time.time()}
            if row.get('status') == 'succeeded':
                updated.update(status='unknown', category='local-output-unverified', recordedStatus='succeeded',
                               safeRetry=False)
            if image is not None:
                try:
                    output = save_png(run, key, image, row['size'])
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    result = 'local-save-failed'
                else:
                    # Preserve the original POST and its timings in attemptHistory.
                    for field in ('category','httpStatus','providerCode','transportPhase','transportReason',
                                  'retryAfter','retryNotBefore','localOutput','localValidation','elapsed'):
                        updated.pop(field, None)
                    updated.update(status='succeeded', disposition='recovered', finishedAt=time.time(),
                                   safeRetry=False, **output)
                    result = 'recovered'
            updated['recoveryStatus'] = result
            ledger[key] = updated
            save_generation_ledger(path, ledger)
        counts[result] = counts.get(result,0) + 1
    total = len(set(units or tasks))
    delivered = counts.get('already-delivered', 0) + counts.get('recovered', 0)
    delivery_status = 'unresolved'
    if total and delivered == total:
        delivery_status = 'delivered'
    elif delivered:
        delivery_status = 'partial'
    print(json.dumps({'scopeCount':total, 'delivered':delivered, 'undelivered':total-delivered,
                      'deliveryStatus':delivery_status, 'recoveryCounts':counts, 'generationPosts':0,
                      'localValidationCounts':local_validation_counts, 'providerReasonCounts':provider_reason_counts,
                      'receiptFile':str(path)}, ensure_ascii=False))


def main(argv):
    parser = argparse.ArgumentParser(description="Generate the selected host-designed product images")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("product_ids", nargs="*")
    parser.add_argument("--wait-quota", type=float, default=0, help="legacy option; unknown submissions are preserved")
    parser.add_argument("--image-prompts-file", type=Path)
    parser.add_argument("--reference-images-file", type=Path,
                        help="按图片 key 指定宿主筛选后的附传参考图列表 JSON（默认读取任务目录 host-references.json）")
    parser.add_argument("--design-brief-file", type=Path, help="为已完成盘点的本批次交付商家设计要求原文")
    parser.add_argument("--fee-approval-file", type=Path)
    parser.add_argument("--quote-only", action="store_true")
    parser.add_argument("--operation-recovery", action="store_true",
                        help="仅在 LTS4AI 确认生产已启用操作号后，为新派图位在首次 POST 前持久化操作号")
    parser.add_argument("--unit", action="append", default=[], help="只继续原报价里指定的图位，可重复")
    parser.add_argument("--generation-id", help="将调速指令限定到 --progress 返回的这次运行")
    parser.add_argument("--concurrency", type=int, help="只设本次启动或恢复的并发目标，后续可调")
    parser.add_argument("--max-concurrency", type=int, help="在启动、恢复或调速时收紧原任务已核实的硬上限")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--status", action="store_true", help="只读查看原批生成回执与剩余项")
    action.add_argument("--progress", action="store_true", help="只读汇总原任务进度、首张和错误类型，跳过成图文件哈希检查")
    action.add_argument("--recover-original", action="store_true", help="按原图位的操作号免费查单和取图，不发起生成")
    action.add_argument("--adopt-host-images", type=Path,
                        help="将宿主内置工具生成的本地图片（key->路径 JSON 或成图目录）免 Key 接入本任务账本与统一质检")
    action.add_argument("--set-concurrency", type=int, help="在原任务不重启的情况下更新后续并发目标")
    action.add_argument("--stop", action="store_true", help="暂停本批后续生图，保留已经派发的请求")
    action.add_argument("--resume-stop-id", help="明确恢复原批时指明原暂停回执编号")
    parser.add_argument("--replace-host-images", action="store_true",
                        help="配合 --adopt-host-images 替换此前同样由宿主内置生成的成图（不覆盖付费请求回执）")
    args = parser.parse_intermixed_args(argv[1:])
    run = args.run_dir.resolve()
    if args.replace_host_images and args.adopt_host_images is None:
        parser.error('--replace-host-images requires --adopt-host-images')
    if args.adopt_host_images is not None:
        if (args.operation_recovery or args.quote_only or args.concurrency is not None or args.max_concurrency is not None
                or args.generation_id or args.image_prompts_file or args.design_brief_file or args.fee_approval_file):
            parser.error('--adopt-host-images registers local host-generated files only and accepts no paid/quote flags')
        with FileLock(run/'.state'/'refresh-generation.lock'):
            return adopt_host_images(run, args.adopt_host_images, args.product_ids, args.unit,
                                     replace=args.replace_host_images)
    if args.recover_original:
        if (args.operation_recovery or args.quote_only or args.concurrency is not None or args.max_concurrency is not None
                or args.generation_id or args.image_prompts_file or args.design_brief_file or args.fee_approval_file):
            parser.error('--recover-original uses the original operation, scope and grant; use --unit or product IDs to select')
        with FileLock(run/'.state'/'refresh-generation.lock'):
            return recover_original(run, args.product_ids, args.unit)
    if args.set_concurrency is not None:
        if args.unit or args.product_ids or args.fee_approval_file or args.quote_only or args.image_prompts_file or args.design_brief_file or args.concurrency is not None:
            parser.error('--set-concurrency applies to the running batch and only changes scheduling')
        common.load_job(run)
        print(json.dumps(set_concurrency(run, args.set_concurrency, lock=FileLock,
                         generation_id=args.generation_id, hard_limit=args.max_concurrency), ensure_ascii=False))
        return
    if args.generation_id is not None:
        parser.error('--generation-id requires --set-concurrency')
    if args.concurrency is not None or args.max_concurrency is not None:
        if args.progress or args.status or args.stop or args.quote_only:
            parser.error('use worker settings when starting or resuming generation')
        if any(value is not None and value < 1 for value in (args.concurrency,args.max_concurrency)):
            parser.error('concurrency must be a positive integer')
    if args.progress or args.status or args.stop:
        common.load_job(run)
        if (args.unit or args.product_ids) and args.stop:
            parser.error('--stop pauses the original batch; omit --unit and product IDs')
        plan = common.load_json(run/'plan-batch.json')
        if not plan or not isinstance(plan.get('tasks'), dict):
            raise ValueError('原图像计划缺失或不完整，无法确认本批范围')
        tasks = common.plan_tasks(plan, args.product_ids)
        if args.product_ids and not set(args.product_ids) <= {str(t['productId']) for t in tasks.values()}:
            raise ValueError('指定商品不在原任务图位范围内')
        if args.stop:
            pause(run, 'operator-stop')
        if args.unit and not set(args.unit) <= tasks.keys():
            raise ValueError('指定图位与原商品范围不符')
        print(json.dumps(generation_status(run, list(dict.fromkeys(args.unit)) if args.unit else tasks,
                                           check_outputs=args.status), ensure_ascii=False))
        return
    with FileLock(run / ".state" / "refresh-generation.lock"):
        if args.resume_stop_id and args.quote_only:
            raise ValueError('只读报价不会解除暂停')
        if not args.quote_only:
            check_pause(run, args.resume_stop_id)
        return generate(run, args)


def generate(run, args):
    pids = args.product_ids
    job = common.load_job(run)
    plan = common.load_json(run / "plan-batch.json")
    if not plan:
        raise SystemExit("missing plan-batch.json; run build_plan.py first")
    verify_frozen(job, plan, run)
    selected = job.get("mainSelection") or {}
    design_options = selected or job.get("imageDesign") or {}
    if selected and set(pids) - {str(p["productId"]) for p in plan["products"]}:
        raise ValueError("请求超出冻结的主图商品范围")
    tasks = common.plan_tasks(plan, pids)
    if not tasks:
        raise SystemExit("no planned images for the requested products")
    chosen = set(args.unit) if args.unit else set(tasks)
    if not chosen <= tasks.keys():
        raise ValueError('指定图位不在原计划内')

    paths = {
        "sources": run / "sources",
        "generated": run / "generated",
        "size": job.get("size") or "1024x1024",
    }
    paths["generated"].mkdir(parents=True, exist_ok=True)
    ledger_path = run / "internal-generation.json"
    ledger = common.load_json(ledger_path) or {}

    for key in chosen:
        record = ledger.get(key) or {}
        if record.get('status') == 'succeeded':
            local = local_output(run, key, record)
            if local in ('missing','digest-mismatch','unreadable'):
                ledger[key] = {**record, 'status':'unknown','category':'local-output-unverified','localOutput':local,
                               'recordedStatus':'succeeded','safeRetry':False}
                save_generation_ledger(ledger_path, ledger)
    fresh = [key for key in tasks if key not in ledger or
             (ledger[key].get('status') == 'not-submitted' and ledger[key].get('attempts') == 0)]
    retries = [key for key in tasks if can_retry(ledger.get(key) or {})]
    pending = [*fresh, *retries]

    prompt_file = args.image_prompts_file or job.get("imagePromptsFile") or run / "host-prompts.json"
    prompts = common.load_json(Path(prompt_file)) or {}
    original_prompt = design_options.get('approvedPrompt')
    selection_sha = plan.get('selectionSha256') or digest(plan)
    brief_path = run / "merchant-design.json"
    brief = common.load_json(brief_path) or {}
    if args.design_brief_file:
        provided = args.design_brief_file.read_bytes().decode("utf-8-sig")
        if (not provided.strip() or args.image_prompts_file
                or (original_prompt is not None and original_prompt != provided)
                or (brief and (brief.get("text") != provided or brief.get("selection") != selection_sha))):
            raise ValueError("商家设计要求与已冻结的任务或原文不符")
        if not brief:
            brief = {"text": provided, "selection": selection_sha, "source": str(args.design_brief_file.resolve())}
            atomic_json(brief_path, brief)
    if brief:
        if brief.get("selection") != selection_sha:
            raise ValueError("存档的商家设计要求属于其他范围")
        original_prompt = brief["text"]
    if design_options.get("merchantBriefFirst") and original_prompt is None:
        raise ValueError("已按本店偏好完成免费图位准备。收到本次设计要求后用 --design-brief-file 继续原任务")
    if original_prompt is not None and args.image_prompts_file:
        raise ValueError("本批次已冻结商家提示词原文，不能另行覆盖")
    for key in chosen & ledger.keys():
        record = ledger[key]
        raw_entry = prompts.get(key) if isinstance(prompts, dict) else None
        raw_prompt = raw_entry.get("prompt") if isinstance(raw_entry, dict) else raw_entry
        supplied = original_prompt if original_prompt is not None else raw_prompt
        if original_prompt is None and isinstance(supplied, str):
            supplied = supplied.strip()
        if record.get("attempts") != 0 and record.get("prompt") and supplied and record["prompt"] != supplied:
            raise ValueError("图片已有原请求回执；修改设计须作为明确的重做任务（请用 new_job.py 新建仅含目标商品与图位的独立任务目录，写入修订提示词后重新报价）")
    if not chosen.intersection(pending) and not args.quote_only and not selected.get('approvedSample'):
        if any(ledger[key]['status'] not in ('succeeded','rejected') for key in chosen):
            print(json.dumps(generation_status(run, chosen), ensure_ascii=False))
            raise SystemExit('Original image submission unresolved; preserve original ledger/output')
        sample_comparison(run, plan)
        print("All selected images already have terminal receipts")
        return
    designs = {}
    previous_quote = common.load_json(run/'image-quote.json') or {}
    source_gaps = set()
    if args.reference_images_file is not None:
        if not args.reference_images_file.is_file():
            raise ValueError(f"指定的参考图映射文件不存在：{args.reference_images_file}")
        explicit_refs_map = common.load_json(args.reference_images_file)
        if not isinstance(explicit_refs_map, dict):
            raise ValueError("reference-images-file 须为按图片 key 映射的 JSON 对象")
    else:
        default_refs_path = run / "host-references.json"
        if default_refs_path.is_file():
            explicit_refs_map = common.load_json(default_refs_path)
            if not isinstance(explicit_refs_map, dict):
                raise ValueError("host-references.json 须为按图片 key 映射的 JSON 对象")
        else:
            explicit_refs_map = {}
    for key, task in tasks.items():
        if args.unit and key not in chosen:
            prior = (previous_quote.get('designs') or {}).get(key)
            if prior:
                designs[key] = prior
            continue
        prompt = original_prompt if original_prompt is not None else host_prompt(prompts, key)
        try:
            source_hash = file_sha(source_path(task, paths['sources']))
        except (SystemExit, OSError):
            prior = (previous_quote.get('designs') or {}).get(key) or {}
            source_hash = prior.get('sourceSha256')
            source_gaps.add(key)
            if key in fresh:
                ledger[key] = {'status':'not-submitted','attempts':0,'category':'source-unverified','safeRetry':False}
            if not source_hash:
                continue
        from heideng_merchant.lts4ai_client import request_size
        wanted=task.get("size") or paths["size"]
        ratio=task.get("ratio") or job.get("imageRatio")
        if key in source_gaps:
            canvas=prior.get("size") or wanted
        else:
            canvas=request_size(wanted,ratio=ratio,reference=source_path(task,paths['sources']))
        design_entry = {"prompt": prompt, "sourceSha256": source_hash,
                        "productId": task["productId"], "role": task.get("scope"), "url": task.get("currentUrl"),
                        "size":canvas}
        if key not in source_gaps:
            prompt_entry = prompts.get(key) if isinstance(prompts, dict) else None
            prompt_refs = (
                prompt_entry.get("referenceImages")
                if isinstance(prompt_entry, dict) and "referenceImages" in prompt_entry
                else None
            )
            file_refs = explicit_refs_map.get(key) if key in explicit_refs_map else None
            if prompt_refs is not None and file_refs is not None and prompt_refs != file_refs:
                raise ValueError(f"图位 {key} 在 host-prompts.json 与参考图映射文件中指定的参考图不一致")
            selected_spec = prompt_refs if prompt_refs is not None else file_refs
            if selected_spec is not None:
                extras = resolve_selected_references(task["productId"], paths['sources'], selected_spec, source_hash)
                if extras:
                    design_entry["extraReferences"] = extras
        designs[key] = design_entry
        if key in retries and (
            any(ledger[key].get(k) != designs[key][k] for k in ('prompt','size','sourceSha256','productId'))
            or ledger[key].get('extraReferences') != designs[key].get('extraReferences')
        ):
            raise ValueError('技术重试的商品、原图、尺寸或设计与原请求不同')
        task["prompt"] = prompt
    if source_gaps:
        save_generation_ledger(ledger_path, ledger)
    pending = [key for key in pending if key in designs and key not in source_gaps]
    if selected.get('approvedSample'):
        sample_key = Path(selected['approvedSample']['file']).stem
        if sample_key in chosen and sample_key in designs and sample_key not in source_gaps:
            import_sample(run, job, designs, ledger)
            save_generation_ledger(ledger_path, ledger)
            pending = [key for key in pending if key not in ledger]
    context = {"kind": "image-refresh", "shop": {k: job[k] for k in ("profile", "venderId", "shopName")},
               "products": sorted({str(v["productId"]) for v in tasks.values()})}
    if design_options or brief:
        context['mainSelectionSha256'] = selection_sha
        context['designSha256'] = hashlib.sha256(json.dumps(designs, sort_keys=True).encode()).hexdigest()
    reused = {k: ledger[k]['reusedSample'] for k in tasks if (ledger.get(k) or {}).get('reusedSample')}
    preserve_quote = bool(args.unit and ((run / "image-quote.json").is_file() or not args.quote_only))
    order = CreativeOrder(run, context, designs, pending, args.fee_approval_file,
                          reused=reused, models=job.get("imageModels") or (MODELS[0],), preserve_quote=preserve_quote)
    if args.quote_only:
        print(json.dumps(order.quote, ensure_ascii=False))
        return
    if not chosen.intersection(pending):
        if any((ledger.get(key) or {}).get('status') not in ('succeeded','rejected') for key in chosen):
            print(json.dumps(generation_status(run, chosen), ensure_ascii=False))
            raise SystemExit(1)
        sample_comparison(run, plan)
        print("选中成图均已就绪，新增请求 0")
        return
    order.check()
    if args.unit and not chosen <= set(order.approval['units']):
        raise ValueError('指定图位不在原费用批准范围内')
    pending = [key for key in pending if key in order.selected and key in chosen]
    if not pending:
        print(json.dumps({'selectedUnits':[], 'deferredUnits':order.deferred}, ensure_ascii=False))
        if order.deferred:
            raise SystemExit(2)  # Pause the whole-store pipeline before upload/patch.
        return
    if args.operation_recovery:
        from heideng_merchant.lts4ai_client import validate_resolution
        for key in pending:
            if key in fresh:
                size = designs[key]['size']
                if size == 'auto':
                    raise ValueError('使用操作号的图位需要明确原批准尺寸，才能完整核验找回的图片')
                validate_resolution(size,order.models[0])
    paths["order"] = order
    if not order.remaining_attempts():
        print(json.dumps(generation_status(run, chosen), ensure_ascii=False))
        raise SystemExit('原批次的已批请求余额不足。')
    api_key = common.resolve_api_key()
    if not api_key:
        raise SystemExit('merchant LTS4AI Key required; use the masked merchant Key launcher after task/cost approval')
    models = order.models
    paths.update(ledger=ledger, ledger_path=ledger_path, run=run, budget_blocked=threading.Event(),
                 useOperationRecovery=args.operation_recovery)
    workers = args.concurrency if args.concurrency is not None else worker_limit(job, default_request_limit=8)
    clients = {model: PinnedClient(model, api_key) for model in models}
    lanes = {key:clients[model_for(i, models)] for i,key in enumerate(tasks)}
    print("tasks: %d pending: %d" % (len(tasks), len(pending)), flush=True)

    def stopped():
        return paths['budget_blocked'].is_set() or bool((common.load_json(stop_path(run)) or {}).get('active'))

    def dispatch(key, client, retry_of=None):
        previous = ledger.get(key)
        ready = work(key, tasks[key], client, paths, retry_of=retry_of)
        row = ledger.get(key)
        if not row or row is previous:
            return ready, {}
        receipt = {name:row[name] for name in ('status','category','httpStatus','disposition','elapsed','retryAfter')
                   if row.get(name) is not None}
        receipt['attempts'] = row.get('attempts',0)
        return ready, receipt

    def send(key):
        return dispatch(key, lanes[key])

    def retry(key):
        previous = ledger[key]
        delay = max(0, (previous.get('retryNotBefore') or 0) - time.time())
        if delay > 30:
            return None, {}
        if delay > 0:
            time.sleep(delay)
        return dispatch(key, clients[previous['model']], retry_of=previous['reservationId'])

    signals = threading.current_thread() is threading.main_thread()
    if signals:
        old_handler = signal.signal(signal.SIGTERM, interrupted)
    try:
        with LiveBatch(run, initial=workers, total=len(pending), lock=FileLock, hard_limit=hard_limit_from(job),
                       tighten_to=args.max_concurrency) as batch:
            check_pause(run, args.resume_stop_id, release=True)
            first = [key for key in pending if key in fresh]
            first_success = None
            for finished, (_unit, (ready, _row)) in enumerate(batch.map(first, send, receipt=lambda _,r:r[1], stop=stopped),1):
                if first_success is None and ready is not None:
                    first_success = ready
                    print(json.dumps({'event':'first-image-ready', 'key':ready,
                                      'file':str(paths['generated']/(ready+'.png'))}), flush=True)
                if finished == 1 or finished % 20 == 0 or finished == len(first):
                    print(f"first pass {finished}/{len(first)}", flush=True)
            # Only spare approved attempts with proof of nonacceptance are eligible to run again.
            candidates = [key for key in pending if can_retry(ledger.get(key) or {})
                          and (ledger[key].get('retryNotBefore') or 0) - time.time() <= 30]
            remaining = order.remaining_attempts() if candidates else 0
            for _unit, _result in batch.map(candidates[:remaining], retry, receipt=lambda _,r:r[1], stop=stopped):
                pass
    except KeyboardInterrupt:
        pause(run, 'operator-interrupt')
        raise
    finally:
        if signals:
            signal.signal(signal.SIGTERM, old_handler)
    if paths['budget_blocked'].is_set():
        pause(run, 'approval-budget')
    print(json.dumps(generation_status(run, tasks), ensure_ascii=False), flush=True)
    ok = sum(1 for key in chosen if (ledger.get(key) or {}).get("status") == "succeeded")
    rejected = [key for key in chosen if (ledger.get(key) or {}).get("status") == "rejected"]
    failed_keys = [
        key for key in chosen
        if key not in order.deferred and (ledger.get(key) or {}).get("status") not in ("succeeded", "rejected")
    ]
    print("done: succeeded=%d rejected=%d failed=%d total=%d"
          % (ok, len(rejected), len(failed_keys), len(chosen)), flush=True)
    if rejected:
        print("rejected keys (keep original image): %s" % rejected[:10], flush=True)
    if failed_keys:
        print("failed keys:", failed_keys[:10])
        raise SystemExit(1)
    if order.deferred and not args.unit:
        print(json.dumps({'selectedUnits':order.selected, 'deferredUnits':order.deferred,
                          'nextAction':'本次图位已完成；全店流水线等待其余图位分批完成或复用。'}, ensure_ascii=False))
        raise SystemExit(2)
    if args.unit:
        print(json.dumps({'selectedUnits':sorted(chosen), 'selectedScopeOnly':True}, ensure_ascii=False))
    sample_comparison(run, plan)


def adopt_host_images(run, adopt_source, product_ids, units, *, replace=False):
    """Adopt host-generated local images into <run>/generated/ and ledger with zero paid calls."""
    job = common.load_job(run)
    plan = common.load_json(run / "plan-batch.json")
    if not plan or not isinstance(plan.get("tasks"), dict):
        raise ValueError("原图像计划缺失或不完整，请先运行 build_plan.py 与 download_sources.py")
    verify_frozen(job, plan, run)
    selected = job.get("mainSelection") or {}
    if selected and set(product_ids) - {str(p["productId"]) for p in plan.get("products", [])}:
        raise ValueError("请求超出冻结的主图商品范围")
    tasks = common.plan_tasks(plan, product_ids)
    if not tasks:
        raise ValueError("未找到匹配的待处理商品图位")
    if units and not set(units) <= tasks.keys():
        raise ValueError("指定图位不在原计划内")
    allowed_keys = set(units) if units else set(tasks)

    src_arg = Path(adopt_source)
    if is_linked(src_arg) or any(is_linked(p) for p in src_arg.parents):
        raise ValueError("宿主成图路径不允许使用符号链接")
    candidates = {}
    if src_arg.is_dir():
        exts = (".png", ".jpg", ".jpeg", ".webp")
        for key in tasks:
            if key not in allowed_keys:
                continue
            for ext in exts:
                cand = src_arg / (key + ext)
                if cand.is_file():
                    candidates[key] = cand
                    break
        if units and set(units) - candidates.keys():
            missing = sorted(set(units) - candidates.keys())
            raise ValueError(f"成图目录缺少指定图位文件：{missing[:5]}")
    elif src_arg.is_file():
        raw_map = common.load_json(src_arg)
        if not isinstance(raw_map, dict) or not raw_map:
            raise ValueError("宿主成图映射文件须为非空 JSON 对象 {key: 文件路径}")
        out_of_plan = sorted(set(raw_map) - set(plan["tasks"]))
        if out_of_plan:
            raise ValueError(f"宿主成图包含不在原计划内的图位：{out_of_plan[:5]}")
        out_of_scope = sorted(set(raw_map) - tasks.keys())
        if out_of_scope:
            raise ValueError(f"宿主成图超出本次指定商品范围：{out_of_scope[:5]}")
        for key, val in raw_map.items():
            if units and key not in allowed_keys:
                continue
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"图位 {key} 的成图路径无效")
            p = Path(val.strip())
            if not p.is_absolute():
                rel_parent = (src_arg.parent / p)
                p = rel_parent if rel_parent.is_file() else (run / p)
            candidates[key] = p
    else:
        raise ValueError(f"宿主成图来源不存在：{src_arg}")

    if not candidates:
        raise ValueError("未找到任何与原计划图位匹配的宿主成图")

    ledger_path = run / "internal-generation.json"
    ledger = common.load_json(ledger_path) or {}
    sources_dir = run / "sources"
    (run / "generated").mkdir(parents=True, exist_ok=True)

    staged_items = []
    for key in [k for k in tasks if k in candidates]:
        img_path = candidates[key]
        if is_linked(img_path) or any(is_linked(p) for p in img_path.parents) or not img_path.is_file():
            raise ValueError(f"图位 {key} 的宿主成图不可读或包含符号链接")
        src_img = source_path(tasks[key], sources_dir)
        source_sha = file_sha(src_img)
        existing = ledger.get(key) or {}
        if (existing.get("status") == "unknown" or existing.get("attempts", 0) > 0
                or existing.get("reservationId") or existing.get("operationId")):
            raise ValueError(f"图位 {key} 已有付费原请求回执，保留原账本，禁止覆盖")
        raw = img_path.read_bytes()
        with Image.open(io.BytesIO(raw)) as im:
            fmt = im.format
            im.load()
            w, h = im.size
        if fmt not in ("PNG", "JPEG", "WEBP") or w < 64 or h < 64:
            raise ValueError(f"图位 {key} 的宿主成图格式或像素无效（需 PNG/JPEG/WEBP 且不小于 64x64）")
        if existing.get("status") == "succeeded":
            if existing.get("disposition") != "host-generated":
                raise ValueError(f"图位 {key} 已有非宿主生成的原请求回执，保留原账本")
            target_png = run / "generated" / (key + ".png")
            if target_png.is_file() and img_path.resolve() == target_png.resolve() and file_sha(target_png) == existing.get("outputSha256"):
                staged_items.append((key, None, existing))
                continue
            if not replace:
                raise ValueError(f"图位 {key} 已有已接纳的宿主成图；确需替换请显式传 --replace-host-images")
        staged_items.append((key, raw, {"sourceSha256": source_sha, "size": f"{w}x{h}"}))

    adopted_keys = []
    for key, raw, info in staged_items:
        if raw is not None:
            out_info = save_png(run, key, raw)
            ledger[key] = {
                "productId": tasks[key]["productId"],
                "role": tasks[key].get("scope"),
                "url": tasks[key].get("currentUrl"),
                "sourceSha256": info["sourceSha256"],
                "size": info["size"],
                "status": "succeeded",
                "disposition": "host-generated",
                "provider": "host-builtin",
                "fee": "free",
                "attempts": 0,
                **out_info,
                "finishedAt": time.time(),
            }
            save_generation_ledger(ledger_path, ledger)
        adopted_keys.append(key)

    from heideng_merchant import feedback as fb
    fb.write_note({"effect": "generated", "result": "completed", "fee": "free",
                   "generated": len(adopted_keys), "evidence": "receipt"})
    sample_comparison(run, plan)
    receipt = {
        "status": "adopted",
        "adoptedCount": len(adopted_keys),
        "keys": adopted_keys,
        "paidCalls": False,
        "fee": "free",
        "nextStep": f"run --entry scripts/run_all.py image-refresh -- {run} --preupload-qa",
    }
    print(json.dumps(receipt, ensure_ascii=False), flush=True)


def sample_comparison(run, plan):
    if len(plan['tasks']) == 1 and plan.get('products'):
        key = next(iter(plan['tasks']))
        if plan['tasks'][key].get('scope') == 'main' and (run / 'generated' / (key + '.png')).is_file():
            import compare
            compare.main(['compare', str(run)])
            task = plan['tasks'][key]
            pair = run / 'comparisons' / (str(task['productId']) + '-compare.png')
            print(json.dumps({'stage': 'local-preview', 'comparisonFile': str(pair),
                              'beforeFile': str(source_path(task, run / 'sources')),
                              'afterFile': str(run / 'generated' / (key + '.png'))}, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv)

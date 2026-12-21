"""Bind a paid image request to the merchant's approval before contacting the provider."""
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
import uuid
from pathlib import Path

from .safety import atomic_json, read_json, safe_join
from .state import FileLock


class ExistingImageIntent(ValueError):
    """Another reservation already owns this image and scope."""


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return sha256(encoded.encode('utf-8')).hexdigest()


def _positive_amount(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError('费用上限或单次价格无效') from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError('费用上限或单次价格须为有限正数')
    return amount


def validate_terms(approval, *, scope, units):
    """Validate the actual task scope and the stable list of approved image IDs."""
    if not isinstance(approval, dict) or not isinstance(scope, dict) or not scope or approval.get('scope') != scope:
        raise ValueError('请先取得当前店铺与任务范围的生图费用批准')
    expected = list(units)
    approved = approval.get('units')
    if not isinstance(approved, list) or not expected or any(
        not isinstance(unit, str) or not unit.strip() for unit in expected + approved
    ):
        raise ValueError('请列出已批准的图组')
    if len(set(expected)) != len(expected) or sorted(approved) != sorted(expected):
        raise ValueError('批准的图组与实际计划不一致')
    limit = approval.get('maxRequests')
    if type(limit) is not int or limit < 1:
        raise ValueError('生图需要明确的计费请求上限')
    if not isinstance(approval.get('approvalRef'), str) or not approval['approvalRef'].strip():
        raise ValueError('缺少商家费用批准的原始消息或回执引用')
    if approval.get('billing')=='amount' and 'unitAmountsCny' in approval:
        from .image_models import totals
        costs=approval['unitAmountsCny']
        if not isinstance(costs,dict) or set(costs)!=set(approved) or approval.get('currency')!='CNY' or not approval.get('priceEvidence'):
            raise ValueError('人民币报价和图位不一致')
        total,cap=totals(costs,approved,limit)
        if (approval.get('maxAmount')!=cap or approval.get('estimatedAmount')!=total or
                _positive_amount(approval.get('unitPriceUpperBound'))!=max(_positive_amount(c) for c in costs.values())):
            raise ValueError('人民币报价与批准上限不一致')
    elif approval.get('billing') == 'amount':
        evidence = approval.get('priceEvidence')
        if approval.get('currency')!='CNY' or not isinstance(evidence, str) or not evidence.strip():
            raise ValueError('按金额控制费用需要币种和可核验的价格依据')
        if _positive_amount(approval.get('unitPriceUpperBound')) * limit > _positive_amount(approval.get('maxAmount')):
            raise ValueError('按单次最高费用和请求数计算将超出批准金额')
    else:
        raise ValueError('原单缺少人民币预算，请重新核价后确认')
    if (scope.get('imageSize') or scope.get('imageSizes')) and 'unitAmountsCny' not in approval:
        raise ValueError('原批准未核人民币价格，请先查原回执并重新报价')
    if scope.get('task')=='reviewed-material-batch':
        from .reviewed_batch import check_scope
        check_scope(scope,approved)
        if limit!=len(approved) or not approval.get('unitAmountsCny'):
            raise ValueError('联合报价只允许已核价图位各一次，不包含额外返工')
    return approval


def validate_approval(approval, *, scope, units):
    from .fee_consent import verified_receipt
    original=approval.get('scope') if isinstance(approval,dict) else None
    if isinstance(original,dict) and original.get('task')=='reviewed-material-batch' and original!=scope:
        from .reviewed_batch import child_prefix
        validate_terms(approval,scope=original,units=approval.get('units') or [])
        verified_receipt(approval)
        child_prefix(approval,scope,units)
        return approval
    validate_terms(approval, scope=scope, units=units)
    verified_receipt(approval)
    return approval


def reserve_request(directory, approval, *, scope, units, request_id, previous_receipt=None,
                    unresolved_reservation=None, retry_of=None, operation=None):
    """Keep uncertain attempts reserved across crashes, overlapping workers and reruns."""
    validate_approval(approval, scope=scope, units=units)
    billing_id=request_id
    if approval['scope'].get('task')=='reviewed-material-batch':
        from .reviewed_batch import child_prefix
        if (str(Path(directory).resolve())!=scope.get('directory') or request_id not in units
                or any(x is not None for x in (previous_receipt,unresolved_reservation,retry_of,operation))):
            raise ValueError('联合报价禁止跨目录、替换未知请求或追加返工')
        billing_id=child_prefix(approval,scope,units)+request_id
    if billing_id not in approval['units']:
        raise ValueError('该图不在商家批准范围内')
    if 'canvasByUnit' in approval:
        from .image_models import canvas_sizes
        approved_size=(scope.get('imageSizes') or {}).get(request_id) or scope.get('imageSize')
        if canvas_sizes({request_id:approved_size},scope)[request_id]!=approval['canvasByUnit'].get(billing_id):
            raise ValueError('图位画布与原批准不一致，请重新核价')
    if operation is not None:
        from .image_models import canvas_sizes,DEFAULT_MODEL
        size=(scope.get('imageSizes') or {}).get(request_id) or scope.get('imageSize')
        model=(scope.get('modelAssignments') or {}).get(request_id,scope.get('model') or DEFAULT_MODEL)
        if (not size or operation.get('size')!=canvas_sizes({request_id:size},scope)[request_id]
                or operation.get('model')!=model):
            raise ValueError('原单预占的模型或像素与批准范围不一致')
    if 'unitAmountsCny' in approval:
        from .image_models import current_costs
        from .media_catalog import key_for
        from .state import merchant_home
        current=current_costs(scope,[request_id],key_for(merchant_home()),refresh=False)
        if current[request_id]!=approval['unitAmountsCny'][billing_id]:
            raise ValueError('本图位实时价格已变化，停止提交，请重新确认人民币报价')
    ledger = safe_join(Path(directory), '.state/paid-image-budget.json')
    with FileLock(ledger.with_suffix('.lock')):
        data = read_json(ledger, {'approvals': {}, 'requests': {}})
        reference = approval['approvalRef']
        digest = _digest(dict(approval, units=sorted(approval['units'])))
        if reference in data['approvals'] and data['approvals'][reference] != digest:
            raise ValueError('费用批准范围已改变，请核对批准记录')
        fingerprint = _digest([scope, request_id])
        if retry_of is not None:
            parent = data['requests'].get(retry_of, {})
            if (previous_receipt is not None or unresolved_reservation is not None or retry_of != fingerprint
                    or parent.get('unit') != request_id or not parent.get('approvalRef')
                    or parent.get('state') != 'reserved'):
                raise ValueError('技术重试必须关联本图位、本次批准与原请求')
            # At most one successor for the original paid intent, including concurrent/copied task directories.
            fingerprint = _digest(['retry-not-accepted', retry_of])
        elif unresolved_reservation is not None:
            parent = data['requests'].get(unresolved_reservation, {})
            if (previous_receipt is not None or parent.get('unit') != request_id or
                    parent.get('approvalRef') == reference or scope.get('possibleDuplicateCharge') is not True or
                    scope.get('unresolvedRequests', {}).get(request_id) != unresolved_reservation):
                raise ValueError('追加尝试须关联原未知请求和独立的重复计费风险批准')
            # The same outstanding attempt can have at most one direct successor.
            fingerprint = _digest(['replace-unresolved', unresolved_reservation])
        elif previous_receipt is not None:
            # Only callers that verified a completed original request may start a revision.
            if not isinstance(previous_receipt, dict) or previous_receipt.get('status') != 'SUCCEEDED' or not previous_receipt.get('sha256'):
                raise ValueError('重做需要可核对的原成功回执')
            fingerprint = _digest([scope, request_id, previous_receipt])
        previous = data['requests'].get(fingerprint)
        if previous and (previous.get('state') != 'reserving' or previous.get('approvalRef') != reference):
            raise ExistingImageIntent('原生图请求已预占，请先查原回执，禁止重复发送')
        used = sum(item['approvalRef'] == reference for item in data['requests'].values())
        if not previous and used >= approval['maxRequests']:
            raise ValueError('已达到商家批准的计费请求上限')
        from .fee_consent import charge_attempt
        data['approvals'][reference] = digest
        entry = previous or {'approvalRef': reference, 'unit': request_id, 'state': 'reserving',
                             'intent': uuid.uuid4().hex}
        if operation is not None:
            # Keep the gateway operation separate from the private local fee intent.
            stored = entry.get('operation') or {}
            operation = {**operation, 'id':stored.get('id') or str(uuid.uuid4())}
        if previous and previous.get('operation') != operation:
            raise ValueError('原预占的操作号或图位不一致，保留原单')
        if operation is not None:
            entry['operation'] = operation
        data['requests'][fingerprint] = entry
        if unresolved_reservation is not None:
            entry['replacesUnknown'] = unresolved_reservation
        if retry_of is not None:
            entry['retryOf'] = retry_of
        atomic_json(ledger, data)
        try:
            charge_attempt(approval, directory=directory, fingerprint=fingerprint, intent=entry['intent'], unit=billing_id,
                           **({'operation':operation} if operation is not None else {}),
                           **({'retry_of':retry_of, 'original_ref':parent['approvalRef']} if retry_of is not None else {}))
        except ValueError:
            # The central receipt declined this reservation. No dispatch has been authorized.
            del data['requests'][fingerprint]
            atomic_json(ledger, data)
            raise
        entry['state'] = 'reserved'
        atomic_json(ledger, data)
        return {'reserved': used + (0 if previous else 1), 'limit': approval['maxRequests'], 'requestId': request_id,
                'reservationId': fingerprint, **({'operationId':operation['id']} if operation is not None else {})}

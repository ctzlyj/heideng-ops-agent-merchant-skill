"""Issue and check local merchant decisions for paid image work."""
from datetime import datetime
from decimal import Decimal
import inspect
import os
from .media_catalog import money,fmt
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from . import require_local
from .safety import SafetyError, atomic_json, is_linked, read_json, safe_join
from .state import FileLock, merchant_home

SMALL_AMOUNT_DEFAULT_SINGLE_CNY = Decimal('5.00')
SMALL_AMOUNT_DEFAULT_DAILY_CNY = Decimal('20.00')
CHAT_DEFAULT_MAX_CNY = Decimal('50.00')
CHAT_HARD_CAP_CNY = Decimal('200.00')
TASK_GRANT_DEFAULT_CNY = Decimal('20.00')
TASK_GRANT_MAX_CNY = Decimal('50.00')
TASK_GRANT_TTL_SECONDS = 6 * 3600
IMPLICIT_TASK_GRANT_TTL_SECONDS = 1800
BURST_DECLINE_TTL_SECONDS = 30
_SECRET_NOTE_RE = re.compile(
    r'(?i)(?:sk-[a-z0-9_-]{10,}|bearer\s+\S{10,}|ghp_[a-z0-9]{10,}|aiza[a-z0-9_-]{10,}|api[_-]?key\s*[:=]\s*\S{8,})'
)
_TASK_DIALOG_UNAVAILABLE = object()


def _receipt_path(state, reference):
    if not isinstance(reference, str) or not re.fullmatch(r'fee-[a-f0-9]{32}', reference):
        raise ValueError('本次报价需要商家确认，请使用 confirm-image-fee')
    return safe_join(Path(state), 'fee-consents/' + reference + '.json')


def verified_receipt(approval, state=None):
    path = _receipt_path(state or merchant_home(), approval.get('approvalRef'))
    record = read_json(path, {})
    if not record or approval != record.get('approval'):
        raise ValueError('商家费用回执缺失或内容已变动，请核对本次报价')
    return path


def budget_balance(approval, state):
    """Report reservations against this exact grant, including uncertain outcomes."""
    path = verified_receipt(approval, state)
    with FileLock(path.with_suffix('.lock')):
        attempts = read_json(path)['attempts']
        remaining = max(0, approval['maxRequests'] - len(attempts))
        result = {'reservedRequests':len(attempts), 'remainingRequests':remaining}
        result['budgetStatus']='available' if remaining else 'exhausted'
        if approval.get('billing')=='amount':
            result.update(currency='CNY',maxAmount=approval['maxAmount'],actualAmount=None)
        if approval.get('unitAmountsCny'):
            held=sum((money(row['reservedAmountCny']) for row in attempts.values()),Decimal(0))
            left=max(Decimal(0),money(approval['maxAmount'])-held)
            result.update(currency='CNY',reservedAmountCny=fmt(held),remainingAmountCny=fmt(left),actualAmount=None)
            if not left:result['budgetStatus']='exhausted'
        return result


def record_nonacceptance(approval, directory, reservation, unit):
    """Link a confirmed non-submission to its exact original reservation; never refund ambiguous charges."""
    path = verified_receipt(approval)
    with FileLock(path.with_suffix('.lock')):
        record = read_json(path)
        original = record['attempts'].get(reservation, {})
        if original.get('directory') != str(Path(directory).resolve()) or not original.get('intent'):
            raise ValueError('无法定位该图位的原费用预占')
        record.setdefault('confirmedNonacceptance', {})[reservation] = {'unit':unit, 'intent':original['intent']}
        atomic_json(path, record)


def verify_image_operation(directory, unit, row, shop, product_id):
    """Check the original paid reservation without authorizing or charging another attempt."""
    path = _receipt_path(merchant_home(), row.get('approvalRef'))
    record = read_json(path, {})
    approval = record.get('approval', {})
    attempt = record.get('attempts', {}).get(row.get('reservationId'), {})
    original = attempt.get('operation')
    expected = {'id':row['operationId'], 'model':row.get('model'), 'size':row.get('size'),
                'productId':str(product_id)}
    if (not original or original != expected or str(row.get('productId')) != str(product_id)
            or approval.get('scope', {}).get('shop') != shop or unit not in approval.get('units', [])
            or attempt.get('unit') != unit or attempt.get('directory') != str(Path(directory).resolve())):
        raise ValueError('图位、店铺或操作号与原费用预占不一致')


def charge_attempt(approval, *, directory, fingerprint, intent, unit=None, retry_of=None, original_ref=None,
                   operation=None):
    """Count an intent before dispatch, including copies of the same task directory."""
    path = verified_receipt(approval)
    with FileLock(path.with_suffix('.lock')):
        record = read_json(path)
        attempts = record['attempts']
        entry = {'directory': str(Path(directory).resolve()), 'intent':intent}
        if operation is not None:
            entry.update(operation=operation, unit=unit)
        if retry_of is not None:
            original = record if original_ref == approval['approvalRef'] else read_json(
                _receipt_path(merchant_home(), original_ref), {})
            previous = original.get('attempts', {}).get(retry_of, {})
            proof = original.get('confirmedNonacceptance', {}).get(retry_of)
            if (original.get('approval', {}).get('scope') != approval['scope']
                    or previous.get('directory') != entry['directory'] or not previous.get('intent')
                    or proof != {'unit':unit, 'intent':previous['intent']}):
                raise ValueError('原请求未被受理的回执仍待核对')
            entry['retryOf'] = retry_of
        if approval.get('unitAmountsCny'):
            if unit is None and len(approval['unitAmountsCny'])==1:
                unit=next(iter(approval['unitAmountsCny']))
            if unit not in approval['unitAmountsCny']:raise ValueError('缺少已批准的图位单价')
            entry.update(unit=unit,reservedAmountCny=approval['unitAmountsCny'][unit])
        if attempts.get(fingerprint) == entry:
            return
        if fingerprint in attempts:
            from .image_budget import ExistingImageIntent
            raise ExistingImageIntent('原生图请求已预占，请先查原回执')
        if len(attempts) >= approval['maxRequests']:
            raise ValueError('已达到商家批准的计费请求上限')
        if 'reservedAmountCny' in entry:
            held=sum((money(v['reservedAmountCny']) for v in attempts.values()),Decimal(0))
            if held+money(entry['reservedAmountCny'])>money(approval['maxAmount']):
                raise ValueError('已达到商家批准的人民币上限')
        attempts[fingerprint] = entry
        atomic_json(path, record)


def _money_2dp(value):
    return f'{money(value):.2f}'


def _today_key():
    return datetime.now().strftime('%Y-%m-%d')


def _validate_case_ref(case_ref):
    if case_ref is None or case_ref == '':
        return None
    if not isinstance(case_ref, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', case_ref):
        raise ValueError('任务编号格式无效')
    return case_ref


def _shop_fingerprint(scope):
    if not isinstance(scope, dict):
        return {'shopId': '', 'venderId': '', 'shopName': '', 'profile': ''}
    identity = scope.get('shopIdentity') or {}
    raw_shop = scope.get('shop')
    if isinstance(raw_shop, dict):
        shop_name = raw_shop.get('shopName') or ''
        vender_id = raw_shop.get('venderId') or ''
        shop_id = raw_shop.get('shopId') or ''
        profile = raw_shop.get('profile') or ''
    else:
        shop_name = raw_shop or ''
        vender_id = ''
        shop_id = ''
        profile = ''
    return {
        'shopId': str(identity.get('shopId') or scope.get('shopId') or shop_id or '').strip(),
        'venderId': str(identity.get('venderId') or scope.get('venderId') or vender_id or '').strip(),
        'shopName': str(identity.get('shopName') or scope.get('shopName') or shop_name or '').strip(),
        'profile': str(identity.get('profile') or scope.get('profile') or profile or '').strip(),
    }


def _shops_compatible(fp_a, fp_b):
    matched = False
    has_any = False
    for key in ('shopId', 'venderId', 'shopName', 'profile'):
        va = str((fp_a or {}).get(key) or '').strip()
        vb = str((fp_b or {}).get(key) or '').strip()
        if va or vb:
            has_any = True
        if va and vb:
            if va != vb:
                return False
            matched = True
    return matched or not has_any


def _grant_keys(case_ref, scope):
    keys = []
    cleaned = _validate_case_ref(case_ref)
    if cleaned:
        keys.append('case:' + cleaned)
    fp = _shop_fingerprint(scope)
    if any(fp.values()):
        digest = hashlib.sha256(json.dumps(fp, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()[:24]
        keys.append('shop:' + digest)
    return keys


def _task_grant_path(state, key):
    return safe_join(Path(state), 'fee-task-grants/' + hashlib.sha256(key.encode('utf-8')).hexdigest() + '.json')


def _preferences_path(state):
    return safe_join(Path(state), 'fee-preferences.json')


def _allowance_path(state, day=None):
    return safe_join(Path(state), 'fee-allowance-ledger/' + (day or _today_key()) + '.json')


def _normalize_small_amount_pref(raw):
    block = raw.get('smallAmountAutoApprove') if isinstance(raw, dict) else None
    if not isinstance(block, dict):
        return {
            'enabled': False,
            'singleLimitCny': _money_2dp(SMALL_AMOUNT_DEFAULT_SINGLE_CNY),
            'dailyLimitCny': _money_2dp(SMALL_AMOUNT_DEFAULT_DAILY_CNY),
        }
    single = money(block.get('singleLimitCny', SMALL_AMOUNT_DEFAULT_SINGLE_CNY))
    daily = money(block.get('dailyLimitCny', SMALL_AMOUNT_DEFAULT_DAILY_CNY))
    return {
        'enabled': bool(block.get('enabled')),
        'singleLimitCny': _money_2dp(single),
        'dailyLimitCny': _money_2dp(daily),
        **({'updatedAt': block['updatedAt']} if 'updatedAt' in block else {}),
        **({'source': block['source']} if 'source' in block else {}),
    }


def _save_small_amount_preference(state, *, single_limit=SMALL_AMOUNT_DEFAULT_SINGLE_CNY,
                                  daily_limit=SMALL_AMOUNT_DEFAULT_DAILY_CNY, source='native-dialog',
                                  initial_approval_ref=None, initial_amount=None, quote_key=None):
    state = Path(state).absolute()
    state.mkdir(parents=True, exist_ok=True)
    pref_path = _preferences_path(state)
    with FileLock(safe_join(state, 'fee-preferences.lock')):
        payload = {
            'schemaVersion': 1,
            'smallAmountAutoApprove': {
                'enabled': True,
                'singleLimitCny': _money_2dp(single_limit),
                'dailyLimitCny': _money_2dp(daily_limit),
                'updatedAt': int(time.time()),
                'source': source,
            },
        }
        atomic_json(pref_path, payload)
        if initial_approval_ref and initial_amount is not None and money(initial_amount) <= money(single_limit):
            day_path = _allowance_path(state)
            day_path.parent.mkdir(parents=True, exist_ok=True)
            ledger = read_json(day_path, {'date': _today_key(), 'entries': []})
            entries = list(ledger.get('entries') or [])
            if not any(row.get('approvalRef') == initial_approval_ref for row in entries):
                entries.append({
                    'approvalRef': initial_approval_ref,
                    'amountCny': fmt(money(initial_amount)),
                    'quoteKey': quote_key,
                    'at': int(time.time()),
                })
                atomic_json(day_path, {'date': _today_key(), 'entries': entries})


def _try_consume_small_amount(state, approval_ref, amount, *, quote_key=None):
    state = Path(state).absolute()
    pref_path = _preferences_path(state)
    if not pref_path.is_file():
        return None
    amount = money(amount)
    with FileLock(safe_join(state, 'fee-preferences.lock')):
        pref = _normalize_small_amount_pref(read_json(pref_path, {}))
        if not pref['enabled']:
            return None
        single_limit = money(pref['singleLimitCny'])
        daily_limit = money(pref['dailyLimitCny'])
        if amount > single_limit:
            return None
        day = _today_key()
        day_path = _allowance_path(state, day)
        day_path.parent.mkdir(parents=True, exist_ok=True)
        ledger = read_json(day_path, {'date': day, 'entries': []})
        entries = list(ledger.get('entries') or [])
        used = sum((money(row['amountCny']) for row in entries if row.get('approvalRef') != approval_ref), Decimal(0))
        if used + amount > daily_limit:
            return None
        if not any(row.get('approvalRef') == approval_ref for row in entries):
            entries.append({
                'approvalRef': approval_ref,
                'amountCny': fmt(amount),
                'quoteKey': quote_key,
                'at': int(time.time()),
            })
            atomic_json(day_path, {'date': day, 'entries': entries})
        return {
            'consentSource': 'small-amount-remembered',
            'dailyUsedCny': fmt(used + amount),
            'dailyLimitCny': pref['dailyLimitCny'],
        }


def _save_task_grant(state, *, case_ref, scope, max_amount, source, authorization_note=None,
                     initial_approval_ref=None, initial_amount=Decimal(0), quote_key=None):
    state = Path(state).absolute()
    keys = _grant_keys(case_ref, scope)
    if not keys:
        return None
    key = keys[0]
    ttl = TASK_GRANT_TTL_SECONDS if key.startswith('case:') else IMPLICIT_TASK_GRANT_TTL_SECONDS
    now = time.time()
    fp = _shop_fingerprint(scope)
    grant_path = _task_grant_path(state, key)
    grant_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(safe_join(state, 'fee-task-grants.lock')):
        approvals = []
        if initial_approval_ref:
            approvals.append({
                'approvalRef': initial_approval_ref,
                'amountCny': fmt(money(initial_amount)),
                'quoteKey': quote_key,
                'at': int(now),
            })
        record = {
            'schemaVersion': 1,
            'grantId': 'tg-' + uuid.uuid4().hex[:16],
            'taskKey': key,
            'caseRef': _validate_case_ref(case_ref),
            'shop': fp,
            'maxAmountCny': fmt(money(max_amount)),
            'usedAmountCny': fmt(money(initial_amount)),
            'source': source,
            'createdAt': int(now),
            'expiresAt': int(now + ttl),
            'revoked': False,
            'approvals': approvals,
        }
        if authorization_note:
            record['authorizationNote'] = authorization_note
        atomic_json(grant_path, record)
        # Clear any stale burst decline for this key once merchant explicitly approved.
        declines_path = safe_join(state, 'fee-task-grants/declines.json')
        declines = read_json(declines_path, {})
        if isinstance(declines, dict) and key in declines:
            declines.pop(key, None)
            atomic_json(declines_path, declines)
        return record


def _try_consume_task_grant(state, *, case_ref, scope, approval_ref, amount, quote_key=None):
    state = Path(state).absolute()
    keys = _grant_keys(case_ref, scope)
    if not keys:
        return None
    grants_dir = safe_join(state, 'fee-task-grants')
    if not grants_dir.is_dir():
        return None
    amount = money(amount)
    scope_fp = _shop_fingerprint(scope)
    now = time.time()
    with FileLock(safe_join(state, 'fee-task-grants.lock')):
        for key in keys:
            path = _task_grant_path(state, key)
            record = read_json(path, {})
            if not isinstance(record, dict) or not record or record.get('revoked'):
                continue
            if now >= float(record.get('expiresAt', 0)):
                continue
            if not _shops_compatible(record.get('shop'), scope_fp):
                continue
            max_amt = money(record['maxAmountCny'])
            approvals = list(record.get('approvals') or [])
            used = sum((money(row['amountCny']) for row in approvals if row.get('approvalRef') != approval_ref), Decimal(0))
            if used + amount > max_amt:
                continue
            if not any(row.get('approvalRef') == approval_ref for row in approvals):
                approvals.append({
                    'approvalRef': approval_ref,
                    'amountCny': fmt(amount),
                    'quoteKey': quote_key,
                    'at': int(now),
                })
                record['approvals'] = approvals
                record['usedAmountCny'] = fmt(used + amount)
                atomic_json(path, record)
            return {
                'consentSource': 'task-grant',
                'taskGrantId': record['grantId'],
                'remainingTaskAmountCny': fmt(max_amt - (used + amount)),
            }
    return None


def _record_burst_decline(state, *, case_ref, scope):
    state = Path(state).absolute()
    keys = _grant_keys(case_ref, scope)
    if not keys:
        return
    declines_path = safe_join(state, 'fee-task-grants/declines.json')
    declines_path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    with FileLock(safe_join(state, 'fee-task-grants.lock')):
        declines = read_json(declines_path, {})
        if not isinstance(declines, dict):
            declines = {}
        pruned = {k: v for k, v in declines.items() if isinstance(v, (int, float)) and now - v <= BURST_DECLINE_TTL_SECONDS}
        for key in keys:
            pruned[key] = now
        atomic_json(declines_path, pruned)


def _was_burst_declined(state, *, case_ref, scope, created_at, new_request=False):
    state = Path(state).absolute()
    declines_path = safe_join(state, 'fee-task-grants/declines.json')
    if not declines_path.is_file():
        return False
    keys = _grant_keys(case_ref, scope)
    if not keys:
        return False
    now = time.time()
    with FileLock(safe_join(state, 'fee-task-grants.lock')):
        declines = read_json(declines_path, {})
        if not isinstance(declines, dict):
            return False
        for key in keys:
            declined_at = declines.get(key)
            if not isinstance(declined_at, (int, float)):
                continue
            if now - declined_at > BURST_DECLINE_TTL_SECONDS:
                continue
            if created_at is not None and float(created_at) <= declined_at:
                return True
    return False


def _has_sibling_pending_wait(state, exclude_wait_id=None):
    waits_dir = safe_join(Path(state), 'fee-waits')
    if not waits_dir.is_dir():
        return False
    now = time.time()
    for p in waits_dir.glob('fee-wait-*.json'):
        if exclude_wait_id and p.stem == exclude_wait_id:
            continue
        rec = read_json(p, {})
        if rec.get('status') == 'awaiting-merchant' and float((rec.get('body') or {}).get('expiresAt', 0)) > now:
            return True
    return False


def _dialog_options_for(state, approval, *, case_ref=None, grant_task=False, task_budget_cny=None, exclude_wait_id=None):
    scope = approval.get('scope') or {}
    if scope.get('possibleDuplicateCharge'):
        return None, None, None
    remember_option = (
        f'记住小额免弹窗（单次 ≤ ¥{_money_2dp(SMALL_AMOUNT_DEFAULT_SINGLE_CNY)} '
        f'且当日累计 ≤ ¥{_money_2dp(SMALL_AMOUNT_DEFAULT_DAILY_CNY)}，可随时 fee-policy disable 关闭）'
    )
    required = money(approval['maxAmount'])
    show_task_btn = bool(case_ref or grant_task or task_budget_cny or _has_sibling_pending_wait(state, exclude_wait_id))
    if not show_task_btn:
        return remember_option, None, None
    if task_budget_cny is not None:
        task_cap = money(task_budget_cny)
    else:
        task_cap = min(TASK_GRANT_MAX_CNY, max(TASK_GRANT_DEFAULT_CNY, required * 10))
        if task_cap < required:
            task_cap = min(CHAT_HARD_CAP_CNY, required)
    task_option = f'批准本次及本任务后续收费（合计≤¥{fmt(task_cap)}）'
    return remember_option, task_option, task_cap


def _validate_chat_authorization(note, required_amount, task_budget_cny, scope):
    if not isinstance(note, str) or not note.strip():
        raise ValueError('对话授权收费必须提供 --chat-authorization-note 记录商家明确授权原话')
    cleaned = ' '.join(note.strip().split())
    if len(cleaned) < 2 or len(cleaned) > 200:
        raise ValueError('对话授权说明长度需在 2–200 字之间')
    if _SECRET_NOTE_RE.search(cleaned):
        raise ValueError('对话授权说明不得包含密钥或凭据')
    if (scope or {}).get('possibleDuplicateCharge'):
        raise ValueError('原请求可能已扣费，请通过原生弹窗再次核对，暂不走对话免弹窗授权')
    required_amount = money(required_amount)
    if task_budget_cny is not None:
        budget = money(task_budget_cny)
        if budget < required_amount:
            raise ValueError('指定的 --task-budget-cny 低于本次报价上限')
        if budget > CHAT_HARD_CAP_CNY:
            raise ValueError(f'对话授权单任务上限不得超过 ¥{fmt(CHAT_HARD_CAP_CNY)}，大额批次请使用原生弹窗确认')
    else:
        if required_amount > CHAT_DEFAULT_MAX_CNY:
            raise ValueError(f'单次对话授权默认上限为 ¥{fmt(CHAT_DEFAULT_MAX_CNY)}，超出请显式传入 --task-budget-cny（最高 ¥{fmt(CHAT_HARD_CAP_CNY)}）或走原生弹窗')
        budget = max(required_amount, CHAT_DEFAULT_MAX_CNY)
    return cleaned, budget


def _commit_direct_approval(state, index, output, approval, *, consent_source, extra_meta=None):
    receipt = _receipt_path(state, approval['approvalRef'])
    ledger = {'approval': approval, 'attempts': {}, 'consentSource': consent_source, **(extra_meta or {})}
    atomic_json(receipt, ledger)
    destination = Path(output).resolve()
    out_lock = safe_join(Path(state), 'fee-output-locks/' + hashlib.sha256(str(destination).encode()).hexdigest() + '.lock')
    with FileLock(out_lock):
        atomic_json(destination, approval)
    atomic_json(index, {'approvalRef': approval['approvalRef']})
    return ledger


def fee_policy_status(state):
    state = Path(state).absolute()
    pref = _normalize_small_amount_pref(read_json(_preferences_path(state), {}))
    day = _today_key()
    ledger = read_json(_allowance_path(state, day), {'date': day, 'entries': []})
    entries = list(ledger.get('entries') or []) if isinstance(ledger, dict) else []
    used = sum((money(row['amountCny']) for row in entries if row.get('amountCny')), Decimal(0))
    daily_limit = money(pref['dailyLimitCny'])
    active_grants = []
    grants_dir = safe_join(state, 'fee-task-grants')
    now = time.time()
    if grants_dir.is_dir():
        for path in sorted(grants_dir.glob('*.json')):
            if path.name == 'declines.json':
                continue
            row = read_json(path, {})
            if isinstance(row, dict) and not row.get('revoked') and float(row.get('expiresAt', 0)) > now:
                max_amt = money(row['maxAmountCny'])
                used_amt = money(row.get('usedAmountCny', '0'))
                active_grants.append({
                    'grantId': row.get('grantId'),
                    'caseRef': row.get('caseRef'),
                    'source': row.get('source'),
                    'maxAmountCny': fmt(max_amt),
                    'usedAmountCny': fmt(used_amt),
                    'remainingAmountCny': fmt(max(Decimal(0), max_amt - used_amt)),
                    'expiresAt': row.get('expiresAt'),
                })
    return {
        'smallAmountAutoApprove': pref,
        'dailyAllowance': {
            'date': day,
            'usedCny': fmt(used),
            'remainingCny': fmt(max(Decimal(0), daily_limit - used)),
            'dailyLimitCny': pref['dailyLimitCny'],
        },
        'activeTaskGrants': active_grants,
    }


def disable_fee_policy(state):
    state = Path(state).absolute()
    state.mkdir(parents=True, exist_ok=True)
    with FileLock(safe_join(state, 'fee-preferences.lock')):
        current = _normalize_small_amount_pref(read_json(_preferences_path(state), {}))
        current['enabled'] = False
        current['updatedAt'] = int(time.time())
        atomic_json(_preferences_path(state), {'schemaVersion': 1, 'smallAmountAutoApprove': current})
    grants_dir = safe_join(state, 'fee-task-grants')
    if grants_dir.is_dir():
        with FileLock(safe_join(state, 'fee-task-grants.lock')):
            for path in grants_dir.glob('*.json'):
                if path.name == 'declines.json':
                    path.unlink(missing_ok=True)
                    continue
                row = read_json(path, {})
                if isinstance(row, dict) and not row.get('revoked'):
                    row['revoked'] = True
                    atomic_json(path, row)
    return fee_policy_status(state)


def _parse_native_decision(decision):
    if decision is True:
        return 'approved', {'rememberSmallAmount': False, 'coverTask': False}
    if decision is False:
        return 'declined', {}
    if decision is None:
        return 'expired', {}
    if isinstance(decision, dict):
        approved = decision.get('approved')
        if approved is True:
            return 'approved', {
                'rememberSmallAmount': bool(decision.get('rememberSmallAmount')),
                'coverTask': bool(decision.get('coverTask')),
            }
        if approved is False:
            return 'declined', {}
        if approved is None:
            return 'expired', {}
    return 'response-unverified', {}


def _invoke_ask_merchant(message, *, expires_at, remember_option=None, task_option=None):
    fn = _ask_merchant
    target = getattr(fn, 'side_effect', None)
    check_fn = target if callable(target) else fn
    accepts_options = False
    try:
        params = inspect.signature(check_fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        accepts_options = has_varkw or ('remember_option' in params and 'task_option' in params)
    except (TypeError, ValueError):
        accepts_options = False
    if accepts_options and (remember_option is not None or task_option is not None):
        return fn(message, expires_at=expires_at, remember_option=remember_option, task_option=task_option)
    return fn(message, expires_at=expires_at)


def _ask_windows_task_dialog(message, title, expires_at, *, remember_option=None, task_option=None):
    import ctypes
    from ctypes import wintypes as w
    comctl = getattr(ctypes.windll, 'comctl32', None)
    fn = getattr(comctl, 'TaskDialogIndirect', None) if comctl is not None else None
    user32 = getattr(ctypes.windll, 'user32', None)
    if fn is None or user32 is None:
        return _TASK_DIALOG_UNAVAILABLE
    timeout_ms = int((expires_at - time.time()) * 1000)
    if timeout_ms <= 0:
        return None
    deadline = time.monotonic() + (timeout_ms / 1000.0)

    class TASKDIALOG_BUTTON(ctypes.Structure):
        _pack_ = 1
        _fields_ = [('nButtonID', ctypes.c_int), ('pszButtonText', w.LPCWSTR)]

    CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_long, w.HWND, w.UINT, ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_ssize_t)

    class TASKDIALOGCONFIG(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ('cbSize', w.UINT), ('hwndParent', w.HWND), ('hInstance', w.HINSTANCE),
            ('dwFlags', w.UINT), ('dwCommonButtons', w.UINT),
            ('pszWindowTitle', w.LPCWSTR), ('pszMainIcon', ctypes.c_void_p),
            ('pszMainInstruction', w.LPCWSTR), ('pszContent', w.LPCWSTR),
            ('cButtons', w.UINT), ('pButtons', ctypes.POINTER(TASKDIALOG_BUTTON)), ('nDefaultButton', ctypes.c_int),
            ('cRadioButtons', w.UINT), ('pRadioButtons', ctypes.POINTER(TASKDIALOG_BUTTON)), ('nDefaultRadioButton', ctypes.c_int),
            ('pszVerificationText', w.LPCWSTR), ('pszExpandedInformation', w.LPCWSTR),
            ('pszExpandedControlText', w.LPCWSTR), ('pszCollapsedControlText', w.LPCWSTR),
            ('pszFooterIcon', ctypes.c_void_p), ('pszFooter', w.LPCWSTR),
            ('pfCallback', CALLBACK), ('lpCallbackData', ctypes.c_ssize_t), ('cxWidth', w.UINT),
        ]

    send_msg = getattr(user32, 'SendMessageW', None)
    set_pos = getattr(user32, 'SetWindowPos', None)
    set_fg = getattr(user32, 'SetForegroundWindow', None)
    if send_msg is not None:
        send_msg.argtypes = [w.HWND, w.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        send_msg.restype = ctypes.c_ssize_t
    timed_out = [False]

    @CALLBACK
    def callback(hwnd, msg, wp, lp, ref):
        if msg == 0:  # TDN_CREATED
            try:
                if set_pos is not None:
                    set_pos(hwnd, -1, 0, 0, 0, 0, 0x0003)
                if set_fg is not None:
                    set_fg(hwnd)
            except Exception:
                pass
        elif msg == 4:  # TDN_TIMER
            if wp >= timeout_ms or time.monotonic() >= deadline:
                timed_out[0] = True
                if send_msg is not None:
                    send_msg(hwnd, 0x0400 + 102, 2, 0)  # TDM_CLICK_BUTTON -> IDCANCEL
        return 0

    button_defs = [(6, '批准本次费用')]
    if task_option:
        button_defs.append((1001, task_option))
    button_defs.append((7, '暂不批准'))
    buttons = (TASKDIALOG_BUTTON * len(button_defs))(*button_defs)

    cfg = TASKDIALOGCONFIG()
    cfg.cbSize = ctypes.sizeof(TASKDIALOGCONFIG)
    cfg.dwFlags = 0x0008 | 0x0800  # TDF_ALLOW_DIALOG_CANCELLATION | TDF_CALLBACK_TIMER
    cfg.pszWindowTitle = title
    cfg.pszMainInstruction = '请核对本次生图费用上限'
    cfg.pszContent = message
    cfg.cButtons = len(button_defs)
    cfg.pButtons = buttons
    cfg.nDefaultButton = 7
    if remember_option:
        cfg.pszVerificationText = remember_option
    cfg.pfCallback = callback
    cfg.cxWidth = 280

    button_id = ctypes.c_int(0)
    verified = w.BOOL(0)
    fn.argtypes = [ctypes.POINTER(TASKDIALOGCONFIG), ctypes.POINTER(ctypes.c_int),
                   ctypes.POINTER(ctypes.c_int), ctypes.POINTER(w.BOOL)]
    fn.restype = ctypes.c_long
    try:
        hr = fn(ctypes.byref(cfg), ctypes.byref(button_id), None, ctypes.byref(verified))
    except OSError:
        return _TASK_DIALOG_UNAVAILABLE
    if hr != 0:
        return _TASK_DIALOG_UNAVAILABLE
    if timed_out[0]:
        return None
    if button_id.value == 6:
        return {'approved': True, 'rememberSmallAmount': bool(verified.value), 'coverTask': False}
    if button_id.value == 1001:
        return {'approved': True, 'rememberSmallAmount': bool(verified.value), 'coverTask': True}
    return False


def _ask_merchant(message, *, expires_at, remember_option=None, task_option=None):
    """Return True/dict for approval, False for decline, or None at the receipt's deadline."""
    title = '黑灯 · 确认本次生图费用'
    timeout_ms = int((expires_at - time.time()) * 1000)
    if timeout_ms <= 0:
        return None
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        if remember_option or task_option:
            td_result = _ask_windows_task_dialog(
                message, title, expires_at, remember_option=remember_option, task_option=task_option
            )
            if td_result is not _TASK_DIALOG_UNAVAILABLE:
                return td_result
        native = getattr(ctypes.windll.user32, 'MessageBoxTimeoutW', None)
        if native is not None:
            native.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                               wintypes.UINT, wintypes.WORD, wintypes.DWORD]
            native.restype = ctypes.c_int
            # YES/NO, default No, foreground, topmost. Windows closes this box on timeout.
            result = native(None, message, title, 0x04 | 0x100 | 0x10000 | 0x40000, 0, timeout_ms)
            if result:
                return None if result == 32000 else result == 6

    return _ask_tk(message, title, expires_at, remember_option=remember_option, task_option=task_option)


def _ask_tk(message, title, expires_at, *, remember_option=None, task_option=None):
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
    except (ImportError, RuntimeError, OSError) as error:
        raise ValueError('当前无法显示商家费用确认窗口，请在商家桌面前台打开') from error
    except Exception as error:
        # TclError is only available when the import succeeded.
        if type(error).__name__ != 'TclError':
            raise
        raise ValueError('当前无法显示商家费用确认窗口，请在商家桌面前台打开') from error
    try:
        root.withdraw()
        root.title(title)
        root.resizable(False, False)
        frame = ttk.Frame(root, padding=20)
        frame.pack(fill='both')
        ttk.Label(frame, text=message, wraplength=520, justify='left').pack(anchor='w')
        remember_var = tk.BooleanVar(value=False)
        if remember_option:
            ttk.Checkbutton(frame, text=remember_option, variable=remember_var).pack(anchor='w', pady=(10, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(fill='x', pady=(16, 0))
        decision = None

        def finish(value, cover_task=False):
            nonlocal decision
            if value is True and (remember_option or cover_task):
                decision = {'approved': True, 'rememberSmallAmount': bool(remember_var.get()), 'coverTask': cover_task}
            else:
                decision = value
            root.quit()

        ttk.Button(buttons, text='批准本次费用', command=lambda: finish(True, False)).pack(side='right')
        if task_option:
            ttk.Button(buttons, text=task_option, command=lambda: finish(True, True)).pack(side='right', padx=(0, 8))
        cancel = ttk.Button(buttons, text='暂不批准', command=lambda: finish(False))
        cancel.pack(side='right', padx=(0, 8))
        root.bind('<Escape>', lambda _event: finish(False))
        root.protocol('WM_DELETE_WINDOW', lambda: finish(False))
        root.update_idletasks()
        x = max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)
        y = max(0, (root.winfo_screenheight() - root.winfo_reqheight()) // 2)
        root.geometry(f'+{x}+{y}')
        timeout_ms = int((expires_at - time.time()) * 1000)
        if timeout_ms <= 0:
            return None
        root.after(timeout_ms, root.quit)
        root.attributes('-topmost', True)
        root.deiconify()
        root.lift()
        root.after_idle(cancel.focus_force)
        root.mainloop()
        return decision
    finally:
        root.destroy()


def confirm_fee(quote, state, output, *, max_requests, billing='requests', price=None, selected_units=None,
                quote_path=None, quote_digest=None, mode='native', new_request=False, wait_seconds=300,
                present_chat=None, case_ref=None, chat_authorized=False, chat_authorization_note=None,
                task_budget_cny=None, grant_task=False):
    from .image_budget import validate_terms
    from .image_models import current_costs,totals
    from .media_catalog import key_for
    from . import fee_wait

    if mode not in ('chat', 'desktop', 'native','foreground'):
        raise ValueError('仅允许 WorkBuddy 会话费用卡片或桌面原生弹窗')
    if not isinstance(quote, dict):
        raise ValueError('需要原任务的图片报价')
    quote = quote.get('replacementQuote') or quote.get('feeQuote') or quote
    units = quote.get('units')
    scope = quote.get('scope')
    pending = quote.get('pendingUnits', units)
    if (not isinstance(units, list) or not isinstance(pending, list) or
            not all(isinstance(k, str) and k for k in units + pending) or
            len(set(pending)) != len(pending) or not set(pending).issubset(units)):
        raise ValueError('报价图位不在任务范围内')
    if not pending:
        raise ValueError('没有待生成图片，可直接复用原素材和回执')
    deferred = []
    if selected_units is not None:
        if quote.get('canSelectUnits') is not True:
            raise ValueError('该报价须按完整范围执行，请从原任务重新生成所选图位的报价')
        if (not isinstance(selected_units, (list, tuple)) or not selected_units or
                not all(isinstance(k, str) for k in selected_units) or len(set(selected_units)) != len(selected_units)
                or not set(selected_units).issubset(pending)):
            raise ValueError('请从原报价待做图位中选择具体图号')
        deferred = [key for key in pending if key not in selected_units]
        units = pending = list(selected_units)
    if type(max_requests) is int and len(pending) > max_requests:
        raise ValueError(f'当前待做 {len(pending)} 张，超过请求上限 {max_requests}；请先明确优先图位或安排复用，再确认费用')
    approval = dict(scope=scope, units=units, maxRequests=max_requests, billing=billing,
                    approvalRef='fee-' + uuid.uuid4().hex)
    if (not isinstance(scope,dict) or billing not in ('amount','requests')
            or any('credit' in k.lower() for k in quote)):
        raise ValueError('旧报价不能用于新的生图，请用原任务重新核对人民币报价')
    joint=scope.get('task')=='reviewed-material-batch'
    if joint:
        from .reviewed_batch import check_scope
        check_scope(scope,units)
        if pending!=units or max_requests!=len(units) or selected_units is not None:
            raise ValueError('联合报价须覆盖全部待生成图位，每张一次，不可扩大授权')
    if scope.get('imageSizes') or scope.get('imageSize'):
        costs=current_costs(scope,pending,key_for(state))
        if joint and costs!=quote.get('unitAmountsCny'):
            raise ValueError('联合报价价格已发生变化，请重新核对实时人民币价格')
        units=list(pending)
        total,cap=totals(costs,units,max_requests)
        bound=fmt(max(money(n) for n in costs.values()))
        if price:
            if price.get('currency') not in (None,'CNY'):
                raise ValueError('仅接受人民币预算')
            if price.get('maxAmount') is not None and money(price['maxAmount'])<money(cap):
                raise ValueError('本次报价超过指定的人民币预算')
            if price.get('unitPriceUpperBound') is not None and money(price['unitPriceUpperBound'])<money(bound):
                raise ValueError('单价超过指定上限')
        from .image_models import canvas_sizes
        covered=canvas_sizes({u:(scope.get('imageSizes') or {}).get(u) or scope.get('imageSize') for u in units},scope)
        reported=quote.get('sizeByUnit')
        if reported is not None and any(reported.get(u)!=covered[u] for u in units):
            raise ValueError('实际画布已变化，请先重新核对报价')
        approval.update(billing='amount',currency='CNY',units=units,unitAmountsCny=costs,canvasByUnit=covered,
                        estimatedAmount=total,maxAmount=cap,unitPriceUpperBound=bound,
                        priceEvidence='LTS4AI /api/pricing + /api/status')
    elif price and price.get('currency')=='CNY':
        approval['billing']='amount'
        approval.update({key:price.get(key) for key in ('currency','maxAmount','unitPriceUpperBound','priceEvidence')})
    validate_terms(approval, scope=scope, units=units or [])
    output = Path(output)
    if any(output.resolve().is_relative_to((Path(state)/folder).resolve())
           for folder in ('fee-consents', 'fee-decisions', 'fee-waits', 'fee-output-locks',
                          'fee-task-grants', 'fee-allowance-ledger')):
        raise ValueError('任务回执请保存在任务目录')
    identity = scope.get('shopIdentity') or {}
    shop = identity.get('shopName') or scope.get('shopName') or scope.get('shop') or scope.get('venderId') or scope.get('profile')
    if isinstance(shop, dict):
        shop = shop.get('shopName') or shop.get('venderId')
    outputs = {o.get('id'):o for o in scope.get('outputs') or [] if isinstance(o, dict)}
    labels = {'main':'共享主图', 'sku':'规格图', 'detail':'详情图'}
    kinds = {}
    for unit in pending:
        row = outputs.get(unit, {})
        kind = labels.get(row.get('role'), '图片')
        kinds[kind] = kinds.get(kind, 0) + 1
    summary = '、'.join(f'{k} {v} 张' for k,v in kinds.items())
    lines = [f"店铺或任务：{shop or scope.get('task') or scope.get('source') or '本次图片任务'}",
             f"本次待生成 {len(pending)} 张（{summary}）。最多发送 {max_requests} 次计费请求，含返工。",
             '图位：' + '、'.join(units[:12]) + (f' 等 {len(units)} 项' if len(units)>12 else '')]
    if joint:
        rows=scope['groups']
        paid=[row for row in rows if row['units']]
        lines[2]=f"共 {len({row['spuId'] for row in rows})} 款、{len(rows)} 个已审组，其中 {len(paid)} 组需付费。按组核对，透明图本地派生不另计费。"
        breakdown=[]
        for group in paid[:10]:
            subtotal=sum((money(costs[group['groupId']+'/'+unit]) for unit in group['units']),Decimal(0))
            label=group['groupId']
            if len(label)>18:label=label[:9]+'…'+label[-6:]
            slot_names={'white':'白底','scene1':'场景1','scene2':'场景2','selling':'卖点'}
            kinds='、'.join(slot_names[u.split('/')[1]] for u in group['units'])
            breakdown.append(f"{group['spuId']} · {label}  {kinds} {len(group['units'])} 张 ¥{fmt(subtotal)}")
        if len(paid)>10:breakdown.append(f'另外 {len(paid)-10} 个付费组，完整明细见原联合报价。')
        lines.append('\n'.join(breakdown))
    products = scope.get('products') or scope.get('sourceProduct')
    if products:
        lines.insert(1, '商品：' + str(products)[:240])
    models = scope.get('models') or scope.get('model')
    if models:
        lines.append('模型：' + ('、'.join(map(str,models)) if isinstance(models,list) else str(models)))
    if deferred:
        lines.append(f'其余 {len(deferred)} 张暂缓。若交付需整套图片，须补齐或复用后才能发布。')
    if scope.get('possibleDuplicateCharge'):
        lines.append('原请求结果仍未知，可能已经扣费。本次将另发请求，可能再次计费。')
    if 'unitAmountsCny' in approval:
        from collections import Counter
        from .image_models import resolution_tier
        sizes=approval['canvasByUnit']
        by_tier=Counter((resolution_tier(sizes[u]),costs[u]) for u in units)
        lines.append('实际画布  '+'，'.join(f'{size} × {n} 张' for size,n in sorted(Counter(sizes.values()).items())))
        lines.append('人民币单价  '+'，'.join(f'{tier} ¥{cost}/张 × {count}' for (tier,cost),count in sorted(by_tier.items())))
        lines.append(f"本次预计 ¥{total}，含返工最高 ¥{cap}。开始处理后按次计费，失败或超时也可能扣费。实扣以账单为准。")
    elif approval['billing'] == 'amount':
        lines.append(f"最高费用 ¥{approval['maxAmount']}，每次最高 ¥{approval['unitPriceUpperBound']}。")
    else:
        raise ValueError('请先从原任务取得人民币报价')
    if joint:lines=['\n'.join(lines)]
    case_ref = _validate_case_ref(case_ref)
    required_amount = money(approval['maxAmount'])
    if task_budget_cny is not None and not chat_authorized:
        parsed_task_budget = money(task_budget_cny)
        if parsed_task_budget < required_amount or parsed_task_budget > CHAT_HARD_CAP_CNY:
            raise ValueError(f'--task-budget-cny 需不低于本次报价且不超过 ¥{fmt(CHAT_HARD_CAP_CNY)}')
    chat_note = None
    chat_budget = None
    if chat_authorized:
        chat_note, chat_budget = _validate_chat_authorization(
            chat_authorization_note, required_amount, task_budget_cny, scope
        )
    # A new host/chat can use a different delivery filename for the same quote.
    # Serialize the decision by original quote and terms, independent of that filename.
    terms = {k:v for k,v in approval.items() if k != 'approvalRef'}
    anchor = str(Path(quote_path).resolve()) if quote_path else str(output.resolve().parent)
    key = hashlib.sha256(json.dumps([anchor, dict(terms, units=sorted(units))],
                         ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    # Parallel first-time callers may arrive before either directory exists. Resolve from
    # existing directories so Windows never compares a partially resolved path with a
    # newly created root (including a redirected or short-name temporary directory).
    state = Path(state).absolute()
    require_local(state, parents=True)
    if is_linked(state):
        raise SafetyError('linked-root')
    state.mkdir(parents=True, exist_ok=True)
    state = state.resolve()
    safe_join(state, 'fee-decisions').mkdir(exist_ok=True)
    index = safe_join(state, 'fee-decisions/' + key + '.json')
    with FileLock(index.with_suffix('.lock')):
        existing = read_json(output, {})
        pointer = read_json(index,{})
        existing_ref = None
        if existing and {k:v for k,v in existing.items() if k != 'approvalRef'} == terms:
            verified_receipt(existing, state)
            existing_ref = existing['approvalRef']
        # While an additional decision is open, keep polling it rather than reusing the old export.
        previous = pointer.get('approvalRef') or (existing_ref if not pointer.get('requestId') else None)
        if previous:
            record = read_json(_receipt_path(state, previous), {})
            prior = record.get('approval', {})
            prior_terms = {k:v for k,v in prior.items() if k != 'approvalRef'}
            if (dict(prior_terms, units=sorted(prior.get('units', []))) != dict(terms, units=sorted(units))
                    or prior.get('approvalRef') != previous):
                raise ValueError('原费用决定与本次报价不一致，请核对原任务')
            balance = budget_balance(prior,state)
            required=sum((money(prior['unitAmountsCny'][u]) for u in pending),Decimal(0)) if prior.get('unitAmountsCny') else Decimal(0)
            if balance['remainingRequests']>=len(pending) and Decimal(balance.get('remainingAmountCny','0'))>=required:
                if existing != prior:
                    atomic_json(output, prior)
                if not pointer:
                    atomic_json(index, {'approvalRef':previous})
                return prior
            if not new_request:
                return {**balance, 'status':'budget-exhausted' if balance['budgetStatus']=='exhausted' else 'budget-insufficient',
                        'priorApprovalRef':previous, 'pendingImages':len(pending), 'businessExecuted':False,
                        'nextAction':'先核对原请求及已完成图位；商家要追加费用时，用本次报价 --new-request 打开新的确认。'}
            lines.append(f"原批准已预占 {balance['reservedRequests']} 次，剩余 {balance['remainingRequests']} 次。"
                         "这是新增的费用额度，原预占及未明请求仍保留。")
        if chat_authorized:
            meta = {'authorizationNote': chat_note, 'authorizedAt': int(time.time())}
            if previous:
                meta['priorApprovalRef'] = previous
            if case_ref or grant_task or task_budget_cny is not None:
                grant = _save_task_grant(
                    state, case_ref=case_ref, scope=scope, max_amount=chat_budget,
                    source='chat-authorized', authorization_note=chat_note,
                    initial_approval_ref=approval['approvalRef'], initial_amount=required_amount, quote_key=key,
                )
                if grant:
                    meta['taskGrantId'] = grant['grantId']
            _commit_direct_approval(state, index, output, approval, consent_source='chat-authorized', extra_meta=meta)
            return approval
        if not scope.get('possibleDuplicateCharge') and mode in ('desktop', 'native', 'foreground'):
            task_hit = _try_consume_task_grant(
                state, case_ref=case_ref, scope=scope, approval_ref=approval['approvalRef'],
                amount=required_amount, quote_key=key,
            )
            if task_hit:
                meta = {k: v for k, v in task_hit.items() if k != 'consentSource'}
                if previous:
                    meta['priorApprovalRef'] = previous
                _commit_direct_approval(state, index, output, approval, consent_source=task_hit['consentSource'], extra_meta=meta)
                return approval
            small_hit = _try_consume_small_amount(state, approval['approvalRef'], required_amount, quote_key=key)
            if small_hit:
                meta = {k: v for k, v in small_hit.items() if k != 'consentSource'}
                if previous:
                    meta['priorApprovalRef'] = previous
                _commit_direct_approval(state, index, output, approval, consent_source=small_hit['consentSource'], extra_meta=meta)
                return approval
        wait, proof = fee_wait.begin_locked(state, index, approval, lines, quote_path, quote_digest, output,
                                           mode=mode, new_request=new_request, seconds=wait_seconds,
                                           prior_approval=previous,can_present=mode != 'chat' or callable(present_chat),
                                           case_ref=case_ref, grant_task=grant_task, task_budget_cny=task_budget_cny)
    if wait is None:
        return {'status':'chat-unavailable','businessExecuted':False,
                'nextAction':'当前连接没有可验证的费用卡片。请对同一报价调用 confirm-image-fee --ui native，仅用桌面原生弹窗。无法显示则暂停，禁止网页或代签。'}
    if not proof or mode in ('desktop','foreground'):
        current=fee_wait.status(state,wait)
        if proof and current['status']=='awaiting-merchant' and current.get('presentation')=='foreground':
            return fee_wait.serve(state,wait,proof) or fee_wait.status(state,wait)
        return current
    receipt = fee_wait.status(state, wait)
    if receipt['status'] != 'awaiting-merchant':
        return receipt
    if mode == 'chat':
        present_chat(wait, proof, '\n\n'.join(lines), receipt['expiresAt'])
        return receipt
    dialog_timeout = max(1.0, float(receipt['expiresAt']) - time.time())
    with FileLock(safe_join(state, 'fee-dialog.lock'), timeout=dialog_timeout):
        if time.time() >= receipt['expiresAt']:
            return fee_wait.finish(state, wait, 'expired', proof)
        if not scope.get('possibleDuplicateCharge'):
            auto_hit = _try_consume_task_grant(
                state, case_ref=case_ref, scope=scope, approval_ref=approval['approvalRef'],
                amount=required_amount, quote_key=key,
            ) or _try_consume_small_amount(state, approval['approvalRef'], required_amount, quote_key=key)
            if auto_hit:
                decision = fee_wait.finish(state, wait, 'approved', proof, ledger_meta=auto_hit)
                if decision['status'] == 'approved':
                    return approval
        remember_opt, task_opt, task_cap = _dialog_options_for(
            state, approval, case_ref=case_ref, grant_task=grant_task,
            task_budget_cny=task_budget_cny, exclude_wait_id=wait,
        )
        try:
            accepted = _invoke_ask_merchant(
                '\n\n'.join(lines), expires_at=receipt['expiresAt'],
                remember_option=remember_opt, task_option=task_opt,
            )
        except (OSError, RuntimeError, ValueError):
            fee_wait.finish(state, wait, 'ui-unavailable', proof)
            raise
        action, opts = _parse_native_decision(accepted)
        decision = fee_wait.finish(state, wait, action, proof)
        if decision['status'] == 'approved':
            if opts.get('rememberSmallAmount'):
                _save_small_amount_preference(
                    state, initial_approval_ref=approval['approvalRef'],
                    initial_amount=required_amount, quote_key=key,
                )
            if opts.get('coverTask') or grant_task or task_budget_cny is not None:
                _save_task_grant(
                    state, case_ref=case_ref, scope=scope,
                    max_amount=task_cap or max(TASK_GRANT_DEFAULT_CNY, required_amount),
                    source='native-dialog', initial_approval_ref=approval['approvalRef'],
                    initial_amount=required_amount, quote_key=key,
                )
            return approval
        if decision['status'] == 'declined':
            _record_burst_decline(state, case_ref=case_ref, scope=scope)
    if decision['status'] == 'expired':
        return decision
    raise ValueError('商家未批准本次生图费用，可继续免费工作')

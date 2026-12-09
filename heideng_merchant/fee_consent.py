"""Issue and check local merchant decisions for paid image work."""
import os
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from . import require_local
from .safety import SafetyError, atomic_json, is_linked, read_json, safe_join
from .state import FileLock, merchant_home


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
        if approval.get('billing') == 'credits':
            credits = sum(row['credits'] for row in attempts.values())
            result.update(reservedCredits=credits, remainingCredits=max(0,approval['maxCredits']-credits))
        result['budgetStatus'] = 'exhausted' if not remaining or result.get('remainingCredits') == 0 else 'available'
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
        if approval.get('billing') == 'credits':
            entry.update(unit=unit, credits=approval['creditCostsByUnit'][unit])
        if attempts.get(fingerprint) == entry:
            return
        if fingerprint in attempts:
            from .image_budget import ExistingImageIntent
            raise ExistingImageIntent('原生图请求已预占，请先查原回执')
        if len(attempts) >= approval['maxRequests']:
            raise ValueError('已达到商家批准的计费请求上限')
        if 'credits' in entry and sum(v['credits'] for v in attempts.values()) + entry['credits'] > approval['maxCredits']:
            raise ValueError('已达到商家批准的积分上限')
        attempts[fingerprint] = entry
        atomic_json(path, record)


def _ask_merchant(message, *, expires_at):
    """Return True for approval, False for decline, or None at the receipt's deadline."""
    title = '黑灯 · 确认本次生图费用'
    timeout_ms = int((expires_at - time.time()) * 1000)
    if timeout_ms <= 0:
        return None
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        native = getattr(ctypes.windll.user32, 'MessageBoxTimeoutW', None)
        if native is not None:
            native.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                               wintypes.UINT, wintypes.WORD, wintypes.DWORD]
            native.restype = ctypes.c_int
            # YES/NO, default No, foreground, topmost. Windows closes this box on timeout.
            result = native(None, message, title, 0x04 | 0x100 | 0x10000 | 0x40000, 0, timeout_ms)
            if result:
                return None if result == 32000 else result == 6

    return _ask_tk(message, title, expires_at)


def _ask_tk(message, title, expires_at):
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
        buttons = ttk.Frame(frame)
        buttons.pack(fill='x', pady=(16, 0))
        decision = None

        def finish(value):
            nonlocal decision
            decision = value
            root.quit()

        ttk.Button(buttons, text='批准本次费用', command=lambda: finish(True)).pack(side='right')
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
                present_chat=None, replace_pending_page=False):
    from .image_budget import validate_terms
    from .image_models import TIER_CREDITS
    from . import fee_wait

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
    if 'creditCostsByUnit' in quote or billing == 'credits':
        costs = quote.get('creditCostsByUnit')
        if (not isinstance(costs,dict) or billing not in ('credits','requests') or
                any(type(costs.get(k)) is not int or costs[k] not in TIER_CREDITS.values() for k in pending)):
            raise ValueError('请使用原任务的逐图积分报价')
        if type(max_requests) is not int or max_requests < 1:
            raise ValueError('请指定获准的计费请求数')
        billing = 'credits'
        units = list(pending)
        costs = {k:costs[k] for k in units}
        approval.update(billing=billing, units=units, creditCostsByUnit=costs,
                        maxCredits=sum(costs.values())+(max_requests-len(costs))*max(costs.values()))
    if price:
        approval.update({key: price.get(key) for key in ('currency','maxAmount','unitPriceUpperBound','priceEvidence')})
    validate_terms(approval, scope=scope, units=units or [])
    output = Path(output)
    if any(output.resolve().is_relative_to((Path(state)/folder).resolve())
           for folder in ('fee-consents', 'fee-decisions', 'fee-waits', 'fee-output-locks')):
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
    if billing == 'credits':
        lines.append(f"按画质计费：1K 每张 3 积分、2K 每张 4 积分、4K 每张 5 积分。本次预计 {sum(costs.values())} 积分，含返工最多 {approval['maxCredits']} 积分。实际扣减及可用余额以 LTS4AI 为准。")
    elif billing == 'amount':
        lines.append(f"最高费用 {approval['maxAmount']} {approval['currency']}，每次最高 {approval['unitPriceUpperBound']}。")
    else:
        lines.append('金额未知；仅按上述请求次数封顶。')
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
    decision_dir = safe_join(state, 'fee-decisions')
    decision_dir.mkdir(exist_ok=True)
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
            credits_needed = sum(prior['creditCostsByUnit'][u] for u in pending) if prior['billing']=='credits' else 0
            if balance['remainingRequests'] >= len(pending) and balance.get('remainingCredits',0) >= credits_needed:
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
        wait, proof = fee_wait.begin_locked(state, index, approval, lines, quote_path, quote_digest, output,
                                           mode=mode, new_request=new_request, seconds=wait_seconds,
                                           prior_approval=previous,can_present=mode != 'chat' or callable(present_chat),
                                           replace_pending_page=replace_pending_page)
    if wait is None:
        return {'status':'chat-unavailable','businessExecuted':False,
                'nextAction':'当前连接未提供会话费用表单。对同一报价调用 confirm-image-fee 使用本机确认页。'}
    if not proof or mode == 'page':
        return fee_wait.status(state, wait)
    receipt = fee_wait.status(state, wait)
    if mode == 'chat':
        present_chat(wait, proof, '\n\n'.join(lines), receipt['expiresAt'])
        return receipt
    if receipt['status'] != 'awaiting-merchant':
        return receipt
    try:
        accepted = _ask_merchant('\n\n'.join(lines), expires_at=receipt['expiresAt'])
    except (OSError, RuntimeError, ValueError):
        fee_wait.finish(state, wait, 'ui-unavailable',proof)
        raise
    action = 'expired' if accepted is None else 'approved' if accepted else 'declined'
    decision = fee_wait.finish(state, wait, action, proof)
    if decision['status'] == 'expired':
        return decision
    if decision['status'] != 'approved':
        raise ValueError('商家未批准本次生图费用，可继续免费工作')
    return approval

"""Read-only pending-state classification from trusted per-SKU checkpoints."""
import json
from collector_guard import ordered_variants, positive_price


def _read(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


def _snapshot(stage, sku, price_required=False):
    sources = {'live_signed_page', 'live_native_page'}
    folders = ['data']
    if not price_required:
        sources |= {'live_signed_page_arrival_pending', 'live_native_page_arrival_pending'}
        folders.append('partial_data')
    for folder in folders:
        saved = _read(stage / folder / (sku + '.json'))
        d = saved.get('data') or {}
        if (saved.get('source') in sources and d.get('ok') is True
                and d.get('login') is True and d.get('responseSku') == sku
                and d.get('title') and d.get('realSpuId')
                and any(c.get('u') for c in d.get('carousel') or [])
                and (not price_required or positive_price(d.get('pp')))):
            return d
    return None


def active_variants(stage, rows):
    """Exclude only a variant explicitly recorded as unavailable by the source platform."""
    active = []
    for row in rows:
        sku = str(row['sku'])
        error = _read(stage / 'errors' / (sku + '.json'))
        if error.get('reason') == 'PRODUCT_UNAVAILABLE' and str(error.get('sku', sku)) == sku:
            continue
        active.append(row)
    return active


def required_variants(stage, sku, main):
    """Each sale axis must cover the same real SKUs before removing delisted variants."""
    dimensions = main.get('colorSize') or []
    rows = ordered_variants(sku, dimensions)
    expected = {row['sku'] for row in rows}
    for dimension in dimensions:
        observed = {str(value) for button in dimension['buttons']
                    for value in (button.get('skuList') or [button.get('skuId')]) if value}
        if observed != expected:
            raise ValueError('INCOMPLETE_SKU_MATRIX')
    active = active_variants(stage, rows)
    if not any(row['sku'] == str(sku) for row in active):
        raise ValueError('SOURCE_SKU_UNAVAILABLE')
    return rows, active


def check_variant_scope(main, prices):
    if any(item is not None and str(item['realSpuId']) != str(main['realSpuId']) for item in prices.values()):
        raise ValueError('SKU_SPU_MISMATCH')


def pending_checkpoint_status(stage, sku):
    """A known matrix lacking any price is distinct from an unseen product."""
    sku = str(sku)
    error = _read(stage / 'errors' / (sku + '.json'))
    if error.get('reason') == 'PRODUCT_UNAVAILABLE':
        return {'state': 'PRODUCT_UNAVAILABLE', 'skuMatrixKnown': False}
    main = _snapshot(stage, sku)
    if main is None:
        return {'state': 'MAIN_PENDING', 'skuMatrixKnown': False}
    try:
        rows, active = required_variants(stage, sku, main)
        prices = {r['sku']: _snapshot(stage, r['sku'], True) for r in active}
        check_variant_scope(main, prices)
    except (RuntimeError, TypeError, ValueError, KeyError):
        return {'state': 'CHECKPOINT_INVALID', 'skuMatrixKnown': False}
    # A variant the platform itself reports as unavailable (delisted) cannot have a
    # price and must not keep its product pending forever.
    missing = [key for key, price in prices.items() if price is None]
    return {'state': 'PRICE_PENDING' if missing else 'PACKAGING_PENDING',
            'skuMatrixKnown': True, 'knownSkuCount': len(rows),
            'missingPriceSkus': missing}

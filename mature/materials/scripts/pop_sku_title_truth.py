"""Read current POP short-title and category-field evidence without consulting a score."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import re
from subprocess import TimeoutExpired
import unicodedata

import pop_attrs


def _title(row, source):
    # Official SkuShortTitle maps to skuList.features.shortTitle. Missing keys are unreported.
    features = row.get('features')
    if isinstance(features, dict):
        value = features.get('shortTitle')
    elif isinstance(features, list) and all(isinstance(item, dict) and isinstance(item.get('key'), str) for item in features):
        values = [item.get('value') for item in features if item['key'] == 'shortTitle']
        value = values[0] if len(values) == 1 else None
    else:
        value = None
    if value == '':
        return {'status': 'missing', 'source': source, 'value': ''}
    if (isinstance(value, str) and value.strip() and len(value) <= 4096
            and not any(unicodedata.category(c).startswith('C') for c in value)):
        return {'status': 'present', 'source': source, 'value': value}
    return {'status': 'unknown', 'source': source}


def _get(client, skill, path, params):
    reader = getattr(client, '_get', None)
    if not callable(reader):
        return None
    try:
        reply = reader(skill, path, params)
    except (OSError, RuntimeError, ValueError, TimeoutExpired):
        return None
    if not isinstance(reply, dict) or reply.get('success') is False or reply.get('errorList'):
        return None
    return reply.get('data')


def _category_fields(client, category_id):
    data = _get(client, 'jdo-product-publish', '/rest/sp-product/v0/product-schemas',
                {'lastCategoryId': int(category_id), 'scene': 'pop'})
    if not isinstance(data, list) or len(data) != 1:
        return None
    try:
        schema = pop_attrs._schema_payload(data)
        if str(schema.get('lastCategoryId', category_id)) != category_id:
            return None
        groups = [c for c in schema['componentList'] if c['componentCode'] == 'CategoryGroupList']
        if len(groups) != 1 or not isinstance(groups[0].get('childrenComponents'), list):
            return None
        declared = groups[0]['childrenComponents']
        fields = {}
        for row, raw in zip(pop_attrs.template_attrs(schema), declared):
            if not (row['required'] or str((raw.get('extra') or {}).get('isImportant')).lower() in ('true', '1')):
                continue
            match = re.fullmatch(r'prop-product-([0-9]+)', str(row['code']))
            if not match or match[1] in fields or not row['title']:
                return None
            fields[match[1]] = row['title']
        return fields
    except (AttributeError, TypeError, ValueError, KeyError):
        return None


def _attribute_status(observed, required):
    result = {'status': 'unknown', 'source': 'productInfo.goodsAttrInfos+product-schemas', 'missing': []}
    if required is None or not isinstance(observed, list):
        return result
    values = {}
    for item in observed:
        if not isinstance(item, dict) or item.get('attrId') in (None, ''):
            return result
        aid = str(item['attrId'])
        if aid not in required:
            continue
        if aid in values or not isinstance(item.get('values'), list):
            return result
        slots = item['values']
        if any(not isinstance(v, dict) or type(v.get('attrValue')) not in (str, int, float) for v in slots):
            return result
        values[aid] = any(str(v['attrValue']).strip() for v in slots)
    missing = [name for aid, name in required.items() if not values.get(aid)]
    return {**result, 'status': 'missing' if missing else 'present', 'missing': missing}


def _reference(convert, *args):
    if convert is None:
        return ''
    try:
        return convert(*args) or ''
    except (ValueError, TypeError, AttributeError):
        return ''


def read_catalogue_truth(client, online_rows, *, workers=4, include_attributes=True, identity=None,
                         normalize_image=None, product_reference=None):
    """One detail per relevant product; share the same verified read between both checks."""
    titles = {}
    by_product = defaultdict(set)
    for row in online_rows:
        sid, pid = str(row['skuId']), str(row['productId'])
        if not sid.isascii() or not sid.isdecimal() or not pid.isascii() or not pid.isdecimal() or sid in titles:
            raise ValueError('短标题取证需要唯一的在售 SKU 和对应商品')
        titles[sid] = _title(row, 'skus.features.shortTitle')
        by_product[pid].add(sid)

    def read_product(pid):
        data = _get(client, 'jdo-product-status', '/rest/sp-product/v0/products/{productId}',
                    {'productId': int(pid), 'scene': 'pop'})
        info = data.get('productInfo') if isinstance(data, dict) else None
        if not isinstance(info, dict) or str(info.get('productId')) != pid:
            return pid, {}, None, None, {}, ''
        for key in ('shopId', 'venderId'):
            if identity and key in identity:
                if any(key in record and str(record[key]) != str(identity[key]) for record in (data, info)):
                    return pid, {}, None, None, {}, ''
        sku_rows = data.get('skuList')
        states, images = {}, {}
        if isinstance(sku_rows, list) and all(isinstance(s, dict) and str(s.get('productId', pid)) == pid for s in sku_rows):
            ids = Counter(str(s.get('skuId', '')) for s in sku_rows)
            for s in sku_rows:
                sid = str(s.get('skuId', ''))
                if sid in by_product[pid] and ids[sid] == 1:
                    states[sid] = _title(s, 'skuList.features.shortTitle')
                    ref = _reference(normalize_image, s.get('logo') or s.get('skuImage'))
                    if ref:
                        images[sid] = ref
        category = info.get('categoryDetail')
        cid = str(category.get('lastCategoryId', '')) if isinstance(category, dict) else ''
        return (pid, states, cid if re.fullmatch(r'[1-9][0-9]*', cid) else None, info.get('goodsAttrInfos'),
                images, _reference(product_reference, data))

    selected = [pid for pid, skus in by_product.items() if include_attributes or any(titles[s]['status'] == 'unknown' for s in skus)]
    attributes, sku_references, product_references = {}, {}, {}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(selected)))) as pool:
        details = {}
        for pid, states, cid, attrs, images, ref in pool.map(read_product, selected):
            sku_references.update(images)
            if ref:
                product_references[pid] = ref
            for sid, evidence in states.items():
                prior = titles[sid]
                if (evidence['status'] != 'unknown' and prior['status'] != 'unknown'
                        and evidence.get('value') != prior.get('value')):
                    titles[sid] = {'status': 'unknown', 'source': 'conflicting-sku-and-detail-fields'}
                elif evidence['status'] != 'unknown' or prior['status'] == 'unknown':
                    titles[sid] = evidence
            if include_attributes:
                details[pid] = (cid, attrs)
        cids = sorted({cid for cid, attrs in details.values() if cid and isinstance(attrs, list)})
        templates = dict(zip(cids, pool.map(lambda cid: _category_fields(client, cid), cids)))
        for pid, (cid, attrs) in details.items():
            attributes[pid] = _attribute_status(attrs, templates.get(cid))
    return {'titles': titles, 'attributes': attributes, 'skuReferences': sku_references,
            'productReferences': product_references}

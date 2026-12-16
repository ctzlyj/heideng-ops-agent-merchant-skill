"""Replace specification images on one existing POP product using exact SKU identities."""
from argparse import Namespace
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
from uuid import uuid4

from .pop_copy_pairing import (
    sku_rows,
)
from .safety import atomic_json, file_sha, read_json
from .state import FileLock, merchant_home
from .media_upload import media_space


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'记录中存在重复字段：{key}')
        result[key] = value
    return result


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def pictures(detail, pid, *, strict=False):
    rows = sku_rows(detail, pid)
    by_uuid = {}
    for item in (detail.get('material') or {}).get('ggtImages') or []:
        key = str(item.get('uuid') or '')
        if not key or key in by_uuid or not item.get('imageUrl'):
            raise ValueError('规格图片绑定不明确')
        by_uuid[key] = item['imageUrl']
    owners = {str(row.get('uuid') or sid): sid for sid, row in rows.items()}
    if len(owners) != len(rows) or not set(by_uuid).issubset(owners):
        raise ValueError('规格图与 SKU 归属不明确')
    if strict and (not by_uuid or any(not row.get('uuid') for row in rows.values()) or set(by_uuid)!=set(owners)):
        raise ValueError('独立规格图未完整回读，不能以轮播首图或 logo 代替')
    return {sid: by_uuid.get(str(row.get('uuid') or sid), row.get('logo')) for sid, row in rows.items()}


def business_state(detail, pid):
    """Stock changes independently; an image edit never sends inventory fields."""
    product = dict(detail['productInfo'])
    product.pop('modifiedTime', None)
    material = dict(detail.get('material') or {})
    material.pop('ggtImages', None)
    rows = {sid: {k: v for k, v in row.items()
                  if k not in ('logo', 'imgTag', 'stockNum', 'incrementStockNum', 'modifiedTime')}
            for sid, row in sku_rows(detail, pid).items()}
    return {'product': product, 'material': material, 'skus': rows, 'extensions': detail.get('extendInfoList')}


def components(values):
    if not isinstance(values, list):
        raise ValueError('需要已有商品的完整编辑值')
    return unique((item['componentCode'], item) for item in values)


def properties(node):
    return unique((prop['key'], prop['value']) for prop in node.get('properties', []))


def check_attributes(actual, container, prefix):
    """Check the census as well as the selected values of category-dependent attributes."""
    expected = {}
    for attr in actual or []:
        key = prefix + str(attr['attrId'])
        expected[key] = sorted(str(v['attrValue']) for v in attr.get('values', []) if 'attrValue' in v)
    found = {}
    for key, item in components((container or {}).get('value') or []).items():
        values = properties(item).get('attrValues', '')
        if isinstance(values, str):
            values = values.strip('[]').split(',')
        found[key] = sorted(str(v).strip() for v in values if str(v).strip())
    if expected != found:
        raise ValueError('当前商品属性与编辑模板的属性或取值不同')


def verify_live_template(template, detail, pid):
    """A schema requested for a product may still contain unfilled category defaults."""
    top = components(template)
    product = detail['productInfo']
    def match(items, name, expected):
        if expected not in (None, '') and str(items.get(name, {}).get('value', '')) != str(expected):
            raise ValueError(f'编辑模板与当前商品字段 {name} 不符')
    for code, field in [('WareItemnum','itemNum'), ('WareWeight','weight'), ('WareLength','length'),
                        ('WareWide','width'), ('WareHeight','height')]:
        match(top, code, product.get(field))
    logistics = product.get('logisticsInfo') or {}
    for code, field in [('WareTransport','transportId'), ('WarePromise','promiseId')]:
        match(top, code, logistics.get(field))
    features = {f['key']: f['value'] for f in product.get('features') or []}
    match(top, 'WareSevenDayReturn', features.get('is7ToReturn'))
    check_attributes(product.get('goodsAttrInfos'), top.get('CategoryGroupList'), 'prop-product-')
    desc = product.get('productDetailDesc') or {}
    editors = [properties(c) for c in top.get('WareEditor', {}).get('value', [])]
    for channel, name in [('pc','desc'), ('mobile','mobileDesc')]:
        if desc.get(name) and not any(e.get('userAgent') == channel and e.get('desc') == desc[name] for e in editors):
            raise ValueError('编辑模板缺少当前详情描述')
    rows = sku_rows(detail, pid)
    for sku in top['SKUS']['value']:
        vals = components(sku['value'])
        sid = str(vals.get('SkuId', {}).get('value') or '')
        uid = str(vals.get('SkuUUid', {}).get('value') or '')
        if not sid or not uid:
            raise ValueError('目标模板缺少 SkuId/SkuUUid。旧链接将失效，需重新生成新 SKU ID。请取得二次明确确认。')
        if sid not in rows:
            raise ValueError('实时模板未返回明确 SKU ID')
        if uid != sid:
            raise ValueError('编辑模板的 SkuUUid 与已核对的原 SKU 不符')
        row = rows[sid]
        match(vals, 'SkuVendorSku', row.get('outerId'))
        match(vals, 'SkuUpcCode', row.get('upcCode'))
        check_attributes(row.get('goodsAttrInfos'), vals.get('SkuAttr'), 'prop-sku-')
        sale = {a['componentCode']:properties(a) for a in vals.get('VenderCategoryValue', {}).get('value', [])}
        attrs = row.get('saleAttrs') or []
        if set(sale) != {'sale-prop-'+str(a['attrId']) for a in attrs}:
            raise ValueError('实时模板缺少当前规格销售属性')
        for attr in attrs:
            val = sale['sale-prop-'+str(attr['attrId'])]
            if (str(val.get('attrValueAlias', '')).strip('[]') != str(attr.get('attrValueAlias', ''))
                    or str(val.get('mappingId', '')) not in {str(x) for x in
                    (attr.get('mappingId'), attr.get('attrValues')) if x not in ('', None)}):
                raise ValueError('实时模板与销售属性或图片分组不一致')
    material = detail.get('material') or {}
    # All gallery groups must be accounted for in the official edit echo. GGT-only edits
    # must not drop an unrecognized type of online picture from the full body.
    known = {'mainImages','ggtImages','publishScheduleFlag'}
    if any(value and key not in known for key, value in material.items()):
        raise ValueError('线上存在尚未核对的附加素材，请取得经核验的完整原发布包')
    grouped = {}
    image_components = [top.get('WareSkuImg', {})]
    image_components.extend(components(sku['value']).get('SkuMainImage', {}) for sku in top['SKUS']['value'])
    for component in image_components:
        for image in component.get('value', []):
            props = properties(image)
            positions = grouped.setdefault(str(props.get('colorId')), {})
            position = int(props['orderSort'])
            if position in positions and positions[position] != props.get('imgUrl'):
                raise ValueError('编辑模板中的图片分组存在冲突')
            positions[position] = props.get('imgUrl')
    actual = {str(group['uuid']): {int(i['orderSort']):i['imgUrl'] for i in group['imageInfoList']}
              for group in material.get('mainImages') or []}
    if actual != grouped:
        raise ValueError('实时模板没有完整保留现有图片分组和顺序')


def edit_schema(template, detail, pid, targets):
    """Keep every existing business component, changing only the identified SKU's image."""
    schema = deepcopy(template)
    top = components(schema)
    title = detail['productInfo'].get('productName')
    if not title or top.get('WareTitle', {}).get('value') != title or 'SKUS' not in top:
        raise ValueError('模板未回填当前商品的标题和规格')
    brand = (detail['productInfo'].get('brandInfo') or {}).get('brandId')
    if brand is not None and str(top.get('WareBrand', {}).get('value')) != str(brand):
        raise ValueError('编辑模板的品牌与当前商品不符')
    rows = sku_rows(detail, pid)
    if not set(targets).issubset(rows):
        raise ValueError('指定规格不属于当前商品')
    codes = {}
    for sid, row in rows.items():
        if row.get('outerId'):
            codes.setdefault(str(row['outerId']), []).append(sid)
    seen = set()
    for group in top['SKUS']['value']:
        values = group['value']
        items = components(values)
        sid = str(items.get('SkuId', {}).get('value') or '')
        merchant_code = str(items.get('SkuVendorSku', {}).get('value') or '')
        recovered_from_code = not sid and len(codes.get(merchant_code, [])) == 1
        if recovered_from_code:
            sid = codes[merchant_code][0]
            if 'SkuId' in items:
                items['SkuId']['value'] = int(sid)
            else:
                values.append({'componentCode':'SkuId', 'value':int(sid)})
        if sid not in rows or sid in seen or (merchant_code and merchant_code != str(rows[sid].get('outerId') or '')):
            raise ValueError('编辑模板 SKU 与官方规格无法逐一对应')
        uuid = items.get('SkuUUid')
        if uuid is None:
            values.append({'componentCode':'SkuUUid', 'value':sid})
        elif recovered_from_code or uuid.get('value') in (None, ''):
            uuid['value'] = sid
        elif str(uuid['value']) != sid:
            raise ValueError('编辑模板的 SkuUUid 与已核对的原 SKU 不符')
        for attr in items.get('VenderCategoryValue', {}).get('value') or []:
            mapping_id = properties(attr).get('mappingId')
            if (isinstance(mapping_id, bool) or not isinstance(mapping_id, (str, int))
                    or not str(mapping_id).strip()):
                raise ValueError('编辑模板有销售属性缺少 mappingId，请用原 attrValues 回填并核对颜色图组')
        row = rows[sid]
        price = (row.get('priceInfo') or {}).get('jdPrice')
        try:
            matches_price = Decimal(str(items.get('SkuJdprice', {}).get('value'))) == Decimal(str(price))
        except InvalidOperation:
            matches_price = False
        if not matches_price:
            raise ValueError('编辑模板价格与当前规格不符')
        if row.get('skuEnableStatus') is not None and str(items.get('SkuEnableStatus', {}).get('value')) != str(row['skuEnableStatus']):
            raise ValueError('编辑模板与规格启用状态不符')
        seen.add(sid)
        values[:] = [v for v in values if v['componentCode'] != 'SkuStockNum']
        if sid not in targets:
            continue
        item = items.get('SkuGgtImage')
        if item is None:
            item = {'componentCode':'SkuGgtImage'}
            values.append(item)
        item['value'] = [{'componentCode':'img', 'properties':[
            {'key':'imgUrl', 'value':targets[sid]}, {'key':'imgRefId', 'value':sid}]}]
    if seen != set(rows):
        raise ValueError('编辑模板没有覆盖线上全部 SKU')
    return schema


def template_for(api, identity, detail, pid, package, checkpoint=None):
    category = int(detail['productInfo']['categoryDetail']['lastCategoryId'])
    if package:
        package = Path(package)
        manifest = read_json(package/'manifest.json')
        store = manifest['store']
        if str(manifest.get('productId')) != str(pid) or any(
                str(store[k]) != str(identity[k]) for k in ('profile', 'shopName', 'venderId')):
            raise ValueError('原发布回执与当前商品、店铺不符')
        path = package/'.publish/publish-body.json'
        state = read_json(package/'state.json')
        if state.get('status') != 'SUCCEEDED' or str(state.get('productId')) != str(pid) or state.get('bodySha256') != file_sha(path):
            raise ValueError('原发布体缺少可核验的成功回执')
        baseline = read_json(package/'.publish/readback-apply.json')
        if business_state(baseline, pid) != business_state(detail, pid):
            raise ValueError('发布后商品已变更，请使用实时商品编辑模板')
        if pictures(baseline, pid) != pictures(detail, pid):
            checkpoint = checkpoint or {}
            if checkpoint.get('status') == 'verified' and checkpoint.get('expected') == pictures(detail, pid):
                last = Path(checkpoint['directory'])/'edit-body.json'
                if checkpoint.get('bodySha256') == file_sha(last):
                    return json.loads(read_json(last)['schema'], object_pairs_hook=unique)
            raise ValueError('原发布后图片已变更，需要与当前图片一致的编辑回执')
        return json.loads(read_json(path)['schema'], object_pairs_hook=unique)
    data = api.get('jdo-product-publish', '/rest/sp-product/v0/product-schemas',
                   {'scene':'pop', 'lastCategoryId':category, 'productId':pid}).get('data')
    if not isinstance(data,list) or len(data)!=1:
        raise ValueError('未取得当前完整编辑模板，请使用 sku-window 仅核对独立规格图')
    schema=json.loads(data[0],object_pairs_hook=unique) if isinstance(data[0],str) else data[0]
    if isinstance(schema,dict):
        if (str(schema.get('productId',pid))!=str(pid) or str(schema.get('lastCategoryId',category))!=str(category)):
            raise ValueError('模板不属于本商品或本类目')
        schema=schema.get('componentList')
    top=components(schema)
    if not top.get('WareTitle',{}).get('value') or not top.get('SKUS',{}).get('value'):
        raise ValueError('只有类目定义，缺少原商品回填值。禁止按默认值提交，改用 sku-window --check-only 核对原 SKU 的规格图列')
    verify_live_template(schema, detail, pid)
    return schema


def readback(api, pid, receipt):
    detail = api.get('jdo-product-status', '/rest/sp-product/v0/products/{productId}',
                     {'productId':pid, 'scene':'pop'}).get('data') or {}
    try:
        actual = pictures(detail, pid, strict=True)
    except ValueError:
        return {'status':'awaiting-readback','productId':pid,'skuMatches':{},'otherFieldsMatch':False,
                'consumerPageStatus':'unchecked','reason':'missing-spec-receipt'}
    evidence = {sid: actual.get(sid) == url for sid, url in receipt['expected'].items()}
    preserved = digest(business_state(detail, pid)) == receipt['beforeOnlineBusiness']
    verified = set(actual) == set(evidence) and all(evidence.values()) and preserved
    return {'status':'verified' if verified else 'awaiting-readback', 'productId':pid,
            'skuMatches':evidence, 'otherFieldsMatch':preserved, 'consumerPageStatus':'unchecked',
            'checkedAt':datetime.now(timezone.utc).isoformat(timespec='seconds')}


def sku_edit_directory(identity, pid):
    return merchant_home()/'work'/'sku-image-edits'/str(int(identity['venderId']))/str(int(pid))


def code_repair_directory(identity, pid):
    return merchant_home()/'work'/'sku-code-repairs'/str(int(identity['venderId']))/str(int(identity['shopId']))/str(int(pid))


def gallery_write_directory(api, identity, pid):
    listing_root = Path(getattr(api, 'STATE_ROOT', merchant_home()/'mature'/'listing'))
    return listing_root/'outputs'/'gallery-writes'/str(int(identity['venderId']))/str(int(pid))


@contextmanager
def product_image_lock(gallery_directory, identity, pid):
    # A full SKU schema also carries the main gallery. Use both existing lock files,
    # always in this order, including when another worker still uses the older code.
    with FileLock(gallery_directory/'gallery.lock'), FileLock(sku_edit_directory(identity, pid)/'edit.lock'):
        yield


def require_settled_edit(path, description):
    if not path.exists():
        return
    record = read_json(path)
    if not isinstance(record, dict) or record.get('status') not in ('verified', 'rejected'):
        raise ValueError(f'本商品的{description}仍需按原任务回查，未发起新写入。回执：{path}')


def require_no_pending_sku_edit(identity, pid):
    require_settled_edit(sku_edit_directory(identity, pid)/'current.json', '规格图整版编辑')
    # Legacy callers can lack shopId; their existing vendor/product lock still protects the operation.
    require_no_pending_code_repair(identity, pid)


def require_no_pending_code_repair(identity, pid):
    if identity.get('shopId'):
        paths=[code_repair_directory(identity, pid)/'current.json']
    else:
        vendor = merchant_home()/'work'/'sku-code-repairs'/str(int(identity['venderId']))
        paths=vendor.glob(f'*/{int(pid)}/current.json')
    for path in paths:
        record=read_json(path,{})
        if record.get('status')=='rejected':
            from .shop_copy_repair import proven_rejection
            if not proven_rejection(record):
                raise ValueError(f'本商品的商家编码编辑缺少原平台拒绝回执，请先核对：{path}')
        require_settled_edit(path, '商家编码编辑')


def run(api, get_detail, identity, pid, images, package=None, *, check_only=False, reconcile=False):
    from PIL import Image
    directory = sku_edit_directory(identity, pid)
    gallery_directory = gallery_write_directory(api, identity, pid)
    with product_image_lock(gallery_directory, identity, pid):
        record_path = directory/'current.json'
        prior = read_json(record_path, {})
        if prior.get('channel')=='sku-window' and (reconcile or prior.get('status')!='verified'):
            raise ValueError('请用 sku-window --reconcile 核对独立规格图原单，禁止换入口重提')
        if reconcile or prior.get('status') in ('submitting', 'submitted', 'awaiting-readback'):
            if not prior.get('expected'):
                raise ValueError('没有待核验的原编辑回执')
            result = readback(api, pid, prior)
            if result['status'] == 'verified':
                prior = {**prior, 'status':'verified', 'readback':result}
                atomic_json(record_path, prior)
                atomic_json(Path(prior['directory'])/'readback.json', result)
            same_inputs = images and prior['inputs'] == {sid:file_sha(path) for sid,path in images.items()}
            result.update(originalEdit=prior['directory'], resumedOriginal=True)
            if not reconcile and not same_inputs:
                result['originalStatus'] = result['status']
                result['status'] = 'original-edit-recovered' if result['originalStatus'] == 'verified' else 'prior-edit-pending'
                result['newRequestApplied'] = False
            return result
        detail = get_detail(pid)
        old = pictures(detail, pid, strict=True)
        status = (detail.get('applyInfo') or {}).get('draftComputeStatus')
        if str(status) == '1':
            raise ValueError('商品申请正在审核，先核验原申请')
        before = digest(business_state(detail, pid))
        online = api.get('jdo-product-status','/rest/sp-product/v0/products/{productId}',
                         {'productId':pid,'scene':'pop'}).get('data') or {}
        if pictures(online, pid, strict=True) != old:
            raise ValueError('线上规格图片与编辑详情不同，请先核对在途申请')
        template = template_for(api, identity, detail, pid, package, prior)
        if not set(images).issubset(old):
            raise ValueError('指定规格不属于当前商品')
        # A full edit must also preserve the independent slots outside the request.
        edit_schema(template, detail, pid, {**old, **{sid: 'planned' for sid in images}})
        if check_only:
            return {'status':'eligible','productId':pid,'skuIds':sorted(old),'writes':0}
        if not images:
            raise ValueError('需要目标 SKU 及已准备好的图片')
        inputs = {}
        for sid, path in images.items():
            with Image.open(path) as img:
                img.verify()
                if img.width != img.height or not 480 <= img.width <= 1500:
                    raise ValueError(f'{sid} 的规格图需为 480–1500 像素方图')
            inputs[sid] = file_sha(path)
        if prior.get('status') == 'verified' and prior.get('inputs') == inputs and old == prior['expected']:
            return readback(api, pid, prior)
        require_settled_edit(gallery_directory/'current.json', '主图提交')
        require_no_pending_code_repair(identity,pid)
        zone, category = media_space(api)
        targets = {}
        store = {k:identity[k] for k in ('shopId','venderId','shopName','profile') if k in identity}
        for sid, image_hash in inputs.items():
            path = images[sid]
            upload_path = directory/'uploads'/f'{image_hash}.json'
            receipt = read_json(upload_path, {})
            if receipt and not receipt.get('url'):
                raise ValueError('此文件的原上传结果未知，请先核验图片空间')
            if not receipt:
                staged = directory/'uploads'/f'{image_hash}{path.suffix.lower()}'
                staged.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, staged)
                if file_sha(staged) != image_hash:
                    raise ValueError('图片文件已改变，重新核对后再上传')
                intent = {'status':'uploading','sha256':image_hash,'shopIdentity':store,'productId':pid}
                atomic_json(upload_path, intent)
                entry = api.upload(zone, category, staged)
                if not entry.get('imgUrl'):
                    raise ValueError('图片上传结果未知，请保留原回执')
                receipt = {**intent,'status':'accepted','url':entry['imgUrl']}
                atomic_json(upload_path, receipt)
            targets[sid] = receipt['url']
        fresh = get_detail(pid)
        if digest(business_state(fresh, pid)) != before or pictures(fresh, pid, strict=True) != old or fresh.get('applyInfo') != detail.get('applyInfo'):
            raise ValueError('图片准备期间商品发生变化，已保留上传回执，编辑尚未提交')
        expected = {**old, **targets}
        work = directory/uuid4().hex
        body = {'scene':'pop', 'productApplyDTO':{'productId':pid,'saveActionType':0,
                'categoryDTO':{'lastCategoryId':int(detail['productInfo']['categoryDetail']['lastCategoryId'])}},
                'schema':json.dumps(edit_schema(template, detail, pid, expected), ensure_ascii=False)}
        if prior.get('status') == 'rejected' and prior.get('businessRequestHash') == digest(body):
            return {'status':'rejected','productId':pid,'platformCode':prior.get('platformCode'),
                    'originalEdit':prior['directory'],'replayed':False}
        atomic_json(work/'edit-body.json', body)
        record = {'status':'submitting','inputs':inputs,'shopIdentity':store,'beforeOnlineBusiness':digest(business_state(online, pid)),
                  'bodySha256':file_sha(work/'edit-body.json'), 'businessRequestHash':digest(body),
                  'expected':expected,'directory':str(work),'productId':pid}
        atomic_json(work/'intent.json', record)
        atomic_json(record_path, record)
        try:
            api.command_edit_product(Namespace(product_id=pid, confirm='EDIT_EXISTING_PRODUCT', body=work/'edit-body.json',
                                               output=work/'edit-result.json'))
        except Exception as exc:
            # The official CLI prefixes an explicit platform refusal with its numeric code.
            code = str(exc).split(maxsplit=1)[0] if str(exc) else ''
            if isinstance(exc, getattr(api, 'JdoError', ())) and code.isdecimal() and len(code) >= 6:
                record.update(status='rejected', platformCode=code)
                atomic_json(work/'rejection.json', record)
                atomic_json(record_path, record)
            raise
        record['status'] = 'submitted'
        atomic_json(record_path, record)
        result = readback(api, pid, record)
        atomic_json(work/'readback.json', result)
        atomic_json(record_path, {**record, 'status':result['status'], 'readback':result})
        return result

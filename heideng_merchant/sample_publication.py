"""Project one previously delivered first-image sample onto one verified SKU."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import tempfile

from .pop_gallery import pilot_group, snapshot
from .refresh_selection import derive, digest, same_shop, verify_frozen
from .refresh_storage import atomic_json, file_sha, read_json


def _safe_key(key):
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', key):
        raise ValueError('原任务图片键无效')
    return key


def _verify_png(raw, size):
    from PIL import Image
    with Image.open(BytesIO(raw)) as image:
        if image.format != 'PNG' or f'{image.width}x{image.height}' != size:
            raise ValueError('样张格式或尺寸与原成图回执不一致')
        image.verify()
    with Image.open(BytesIO(raw)) as image:
        image.load()


def _target(run, plan, sku):
    if not isinstance(sku, str) or not re.fullmatch(r'[1-9][0-9]*', sku):
        raise ValueError('请沿原买家链接提供一个真实 SKU 编号')
    matches = []
    for product in plan.get('products', []):
        pid = int(product['productId'])
        raw = read_json(run / 'products' / str(pid) / 'before-apply.json')
        if not raw:
            raise ValueError('原任务商品快照缺失')
        state = snapshot(raw, pid)
        if sku in state['skus']:
            group = pilot_group(state, sku)
            matches.append((pid, group, state['groups'][group][0]))
    if len(matches) != 1:
        raise ValueError('指定 SKU 无法在原任务中唯一定位')
    return matches[0]


def _reviewed_sample(common, run, plan, pid, old_url, selected_key):
    tasks = plan['tasks']
    ledger = read_json(run / 'internal-generation.json', {})
    candidates = [key for key, item in tasks.items()
                  if str(item['productId']) == str(pid) and item.get('scope') == 'main'
                  and item.get('position') == 1 and ledger.get(key, {}).get('status') == 'succeeded']
    if selected_key is None:
        if len(candidates) != 1:
            raise ValueError('请从原任务的已完成成图中指明已认可的 --sample-key')
        selected_key = candidates[0]
    if _safe_key(selected_key) not in candidates:
        raise ValueError('选定的样张缺少本商品首图的成功生成回执')
    task, record = tasks[selected_key], ledger[selected_key]
    if (common.clean_url(task['currentUrl']) != common.clean_url(old_url)
            or str(record.get('productId')) != str(pid) or record.get('role') != 'main'
            or common.clean_url(record.get('url')) != common.clean_url(old_url)):
        raise ValueError('选定样张与这个 SKU 的原商品或原首图不同，保留原图')
    source_key = _safe_key(task['sourceKey'])
    for field in ('sourceSha256', 'outputSha256'):
        if not re.fullmatch(r'[0-9a-f]{64}', str(record.get(field) or '')):
            raise ValueError('原样张缺少可核对的文件摘要')
    return selected_key, record, run/'sources'/(source_key+'.img'), run/'generated'/(selected_key+'.png')


def _existing(child, trial, pid):
    job = read_json(child / 'job.json')
    plan = read_json(child / 'plan-batch.json')
    if not job or not plan or job.get('publicationTrial') != trial:
        raise ValueError('已有试发目录与这次 SKU、样张或原计划不符')
    verify_frozen(job, plan, child)
    if (len(plan.get('tasks', {})) != 1 or plan.get('selectedSlotCount') != 1
            or job.get('mainSelection', {}).get('skuIds') != [trial['skuId']]):
        raise ValueError('已冻结的单图试发范围不完整')
    key = _safe_key(next(iter(plan['tasks'])))
    if file_sha(child / 'generated' / (key + '.png')) != trial['sampleSha256']:
        raise ValueError('试发成图已经变化，请核对原样张')
    return child, key, pid


def prepare_pilot(common, run, sku, sample_key=None):
    """Freeze current non-target slots, reuse the reviewed bytes and keep the parent plan intact.

    This prepares local data and reads the current store/product only. The caller owns the
    publication intent and dispatches the original upload, patch and readback tools.
    """
    run = Path(run).resolve()
    job = common.load_job(run)
    plan = read_json(run / 'plan-batch.json')
    identity = read_json(run / 'identity.json')
    if not plan or not identity:
        raise ValueError('缺少原任务范围或核店回执，无法绑定样张')
    same_shop(job, identity)
    verify_frozen(job, plan, run)
    pid, group, old_url = _target(run, plan, sku)
    key, record, reference_file, picture_file = _reviewed_sample(common, run, plan, pid, old_url, sample_key)
    trial = {'parentPlanSha256': plan.get('selectionSha256') or digest(plan),
             'skuId': sku, 'sampleKey': key, 'sampleSha256': record['outputSha256']}
    trials = run / '.sku-trials'
    child = trials / (sku + '-' + digest(trial))
    if child.resolve() != child:
        raise ValueError('试发目录必须归属原任务')
    if child.exists():
        if ((reference_file.exists() and file_sha(reference_file) != record['sourceSha256'])
                or (picture_file.exists() and file_sha(picture_file) != trial['sampleSha256'])):
            raise ValueError('原任务样张或参考图已经变化，保留原试发回执')
        return _existing(child, trial, pid)

    reference, picture = reference_file.read_bytes(), picture_file.read_bytes()
    if sha256(reference).hexdigest() != record['sourceSha256'] or sha256(picture).hexdigest() != trial['sampleSha256']:
        raise ValueError('原样张或原参考图与其落盘回执不一致')
    _verify_png(picture, record.get('size'))

    cli = common.connect(job)
    live_identity = common.verify_identity(cli, job)
    same_shop(identity, live_identity)
    live = common.apply_detail(cli, pid)
    state = snapshot(live, pid)
    if pilot_group(state, sku) != group:
        raise ValueError('目标 SKU 的首图组已发生变化，保留现状')
    original_upload = (read_json(run / 'uploads.json', {}) or {}).get(key)
    if original_upload:
        if original_upload.get('sha256') != trial['sampleSha256']:
            raise ValueError('原样张上传回执对应其他文件，请核对原单')
        # Older media receipts may omit optional shopId. Their verified profile, vendor and
        # shop name must all agree, and a recorded shopId must match the verified identity.
        same_shop(original_upload.get('shopIdentity') or {}, live_identity)
    if common.clean_url(state['groups'][group][0]) != common.clean_url(old_url):
        # A previously uploaded sample may already be online. The normal patch/readback checks
        # every slot against live data, and can then reconcile the intended change without writing.
        if (not original_upload or original_upload.get('status') != 'succeeded'
                or not original_upload.get('imgUrl') or
                common.clean_url(original_upload['imgUrl']) != common.clean_url(state['groups'][group][0])):
            raise ValueError('该 SKU 当前首图已变化，无法按原样张覆盖')
        live = deepcopy(live)
        target = next(g for g in live['material']['mainImages'] if str(g['uuid']) == group)
        next(row for row in target['imageInfoList'] if int(row['orderSort']) == 1)['imgUrl'] = old_url

    spec = {'mode':'sku', 'skuIds':[sku], 'productIds':[str(pid)], 'maxImages':1,
            'sourceByProduct':{}, 'exclusions':[]}
    child_job = {**job, 'productIds':[pid], 'scope':'main', 'mainPositions':[1], 'mainSelection':spec,
                 'detailWrite':False, 'publicationTrial':trial}
    child_job.pop('publicationRequest', None)
    snapshots = {pid:live}
    child_plan = common.build_plan(snapshots, prompt_template=job.get('promptTemplate'),
                                   image_base=job.get('imageBase'), order=[pid], scopes=['main'], positions=[1])
    derive(child_plan, spec, snapshots, {pid:live['productInfo'].get('productStatus')}, common.clean_url)
    if len(child_plan['tasks']) != 1 or child_plan['selectedSlotCount'] != 1:
        raise ValueError('本次试发必须只影响已核实 SKU 的一个首图位')
    child_key, child_task = next(iter(child_plan['tasks'].items()))
    _safe_key(child_key)
    trials.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=trials, prefix='prepare-') as temp:
        stage = Path(temp) / 'payload'
        for folder in ('generated','sources','patch-bodies'):
            (stage/folder).mkdir(parents=True)
        atomic_json(stage/'job.json', child_job)
        atomic_json(stage/'identity.json', live_identity)
        atomic_json(stage/'products'/str(pid)/'before-apply.json', live)
        atomic_json(stage/'plan-batch.json', child_plan)
        (stage/'generated'/(child_key+'.png')).write_bytes(picture)
        (stage/'sources'/(_safe_key(child_task['sourceKey'])+'.img')).write_bytes(reference)
        fields = {k:record[k] for k in ('model','prompt','role','productId','url','size','sourceSha256','outputSha256')
                  if k in record}
        atomic_json(stage/'internal-generation.json', {child_key:{**fields,'status':'succeeded','attempts':0,
                    'bytes':len(picture), 'reusedSample':{'sourceRun':str(run),'key':key,'sha256':trial['sampleSha256']}}})
        if original_upload:
            atomic_json(stage/'uploads.json', {child_key:original_upload})
        try:
            stage.rename(child)
        except OSError:
            if not child.is_dir():
                raise
    return _existing(child, trial, pid)

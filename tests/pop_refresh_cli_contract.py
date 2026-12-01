"""Exercise gallery scope and incomplete progress through installed business entrypoints."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch

from openpyxl import load_workbook


def write(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')


def product(pid, index, count):
    def gallery(urls):
        return {'uuid':'0000000000', 'imageInfoList':[
            {'orderSort':pos, 'imgUrl':url} for pos, url in enumerate(urls, 1)]}

    urls = [f'jfs/fixture/{pid}/source-{pos}.png' for pos in range(1, count + 1)]
    if index < 4:
        # Four protected covers already equal a URL that will occur in the uploaded set.
        urls[0] = f'jfs/fixture/{pid}/result-2.png'
    if index == 0:
        # One uploaded asset serves two independently requested physical slots.
        urls[2] = urls[1]
    rect_count = 0 if index == 0 else 2 if index == 1 else 1
    rectangles = [gallery([f'jfs/fixture/{pid}/long-{n}.png' for n in range(rect_count)])] if rect_count else []
    return {'productInfo':{'productId':pid,'productName':('餐具' if index % 2 else '收纳件')+str(pid),
                           'productStatus':103,'categoryDetail':{'lastCategoryId':7}},
            'skuList':[{'skuId':10000+pid,'saleAttrs':[],'priceInfo':{'jdPrice':12}}],
            'material':{'mainImages':[gallery(urls)],'rectangleImages':rectangles}}


def verify_scope(work, package, scripts, report_entry):
    """Run the real independent verifier with only its read-only platform transport substituted."""
    sys.path[:0] = [str(scripts), str(package)]
    import _common as common
    import verify

    sizes = (5, 5, 7, 7, 7, 7, 6, 6, 7, 7)
    before = {101+i:product(101+i, i, count) for i, count in enumerate(sizes)}
    after = deepcopy(before)
    plan = common.build_plan(before, order=list(before), scopes=['main'], positions=[2,3,4,5])
    assert len(plan['tasks']) == 39
    uploads = {key:{'status':'succeeded','imgUrl':task['currentUrl'].replace('/source-', '/result-')}
               for key, task in plan['tasks'].items()}
    for row in plan['products']:
        pid = row['productId']
        row['listStatus'] = 103
        common.save_json(work/'products'/str(pid)/'before-apply.json', before[pid])
        for image in after[pid]['material']['mainImages'][0]['imageInfoList'][1:5]:
            image['imgUrl'] = image['imgUrl'].replace('/source-', '/result-')
    # URLs/positions refer to the same images even if the platform reorders its array or enriches metadata.
    long_images = after[102]['material']['rectangleImages'][0]['imageInfoList']
    long_images.reverse()
    for image in long_images:
        image.update(imgUrl='https://img10.360buyimg.com/'+image['imgUrl'], width=900)
    common.save_json(work/'job.json', {'profile':'fixture','venderId':1,'shopName':'fixture','productIds':list(before)})
    common.save_json(work/'plan-batch.json', plan)
    common.save_json(work/'uploads.json', uploads)

    def get(skill, path, params):
        if path == '/rest/sp-seller/v0/venderinfo':
            return {'data':{'venderId':1, 'shopBaseInfo':{'shopName':'fixture','shopId':2}}}
        if path == '/rest/sp-product/v0/products':
            return {'data':[{'productId':pid, 'productStatus':103} for pid in before],
                    'paginationData':{'totalItems':len(before)}}
        if path == '/rest/sp-product/v0/product-apply/{applyId}':
            return {'data':after[params['applyId']]}
        raise AssertionError((skill, path))

    cli = Mock(spec_set=['get', 'mark_jdo_store_verified'])
    cli.get.side_effect = get
    def readback(expect_ok):
        with patch.object(common, 'connect', return_value=cli), redirect_stdout(StringIO()):
            code = 0
            try:
                verify.main(['verify.py', str(work)])
            except SystemExit as exc:
                code = exc.code
        rows = json.loads((work/'final-verification.json').read_bytes())
        assert (code == 0) == expect_ok, rows
        return rows

    def report(*options):
        result = subprocess.run([*report_entry, str(work), *options], check=True, capture_output=True, timeout=120)
        return json.loads(result.stdout) if options else (work/'batch-result.md').read_text(encoding='utf-8')

    rows = readback(True)
    assert set(rows) == {str(pid) for pid in before}
    for row in rows.values():
        evidence = row['mainSlotReadback']
        assert row['ok'] and row['pricesUnchanged'] and row['status'] == 103, row
        assert evidence['verified'] == 4 and {s['position'] for s in evidence['slots']} == {2,3,4,5}, evidence
    progress = report('--progress')
    counts, rectangles = progress['mainSlotReadback'], progress['rectangleReadback']
    assert (counts['requested'], counts['verified'], progress['finalVerifiedProducts']) == (40, 40, 10), progress
    assert (rectangles['unchangedProducts'], rectangles['unchangedSlots'], rectangles['absentProducts']) == (9, 10, 1)
    markdown = report()
    assert '本次授权 40 个主图位，已逐位核实换新 40 个' in markdown
    assert '9 个商品的 10 个长图位已核实未变' in markdown and '独立终验：10/10 通过' in markdown
    workbook = load_workbook(next(work.glob('*.xlsx')), read_only=True)
    try:
        headers, *data = workbook['优化结果'].values
        for label in ('授权主图位', '主图换新'):
            assert [row[headers.index(label)] for row in data] == [4]*10, (label, data)
        assert [row[headers.index('范围外3:4长图')] for row in data].count('已核实未变') == 9
        assert sum(row[headers.index('长图回读位数')] for row in data) == 10
    finally:
        workbook.close()

    after[102]['material']['rectangleImages'][0]['imageInfoList'][0]['imgUrl'] = 'jfs/fixture/changed-long.png'
    del after[103]['material']['rectangleImages']
    slots = after[104]['material']['mainImages'][0]['imageInfoList']
    slots[1]['imgUrl'] = slots[2]['imgUrl']  # real upload, wrong slot
    interrupted = next(row['positions'][1]['key'] for row in plan['products'] if row['productId'] == 105)
    uploads[interrupted] = {'status':'unknown'}
    common.save_json(work/'uploads.json', uploads)
    rows = readback(False)
    assert not any(rows[str(pid)]['ok'] for pid in (102,103,104,105)), rows
    assert rows['102']['rectangleReadback']['status'] == 'changed'
    assert rows['103']['rectangleReadback']['status'] == 'unverified'
    progress = report('--progress')
    counts, rectangles = progress['mainSlotReadback'], progress['rectangleReadback']
    assert (counts['requested'], counts['verified'], counts['unresolved']) == (40, 38, 2), counts
    assert (rectangles['changedProducts'], rectangles['unverifiedProducts']) == (1,1), rectangles
    assert progress['finalVerifiedProducts'] == 6
    markdown = report()
    assert '仍待核实 2 个' in markdown and '1 个商品的长图发生变化' in markdown

    # An existing pre-upgrade receipt can establish neither authorization coverage nor a protected long-image readback.
    for row in rows.values():
        row.pop('mainSlotReadback', None)
        row.pop('rectangleReadback', None)
    common.save_json(work/'final-verification.json', rows)
    legacy = report('--progress')
    assert legacy['mainSlotReadback']['productsPendingEvidence'] == 10, legacy
    assert legacy['mainSlotReadback']['verified'] in (0, None) and legacy['rectangleReadback']['unverifiedProducts'] == 10
    assert legacy['finalVerifiedProducts'] == 0 and '10 个商品缺少逐位终验回执' in report()

    # This product only has a cover. A request for positions 2–5 performs no image work.
    before = {111:product(111, 10, 1)}
    after = deepcopy(before)
    empty = common.build_plan(before, order=[111], scopes=['main'], positions=[2,3,4,5])
    common.save_json(work/'job.json', {'profile':'fixture','venderId':1,'shopName':'fixture','productIds':[111]})
    common.save_json(work/'products/111/before-apply.json', before[111])
    common.save_json(work/'plan-batch.json', empty)
    readback(True)
    summary = report('--progress')
    assert summary['finalVerifiedProducts'] == 0 and summary['noTargetProducts'] == 1, summary


def check_first_groups(base, package, scripts, job_entry, plan_entry, report_entry):
    """One public group and many independent galleries; four of the physical slots share a source."""
    sys.path[:0] = [str(scripts), str(package)]
    import _common as common
    import build_plan
    from refresh_runtime import refresh_selection

    snapshots = {}
    for pid, count in enumerate([1, 25, 19, 12] + [11]*11, start=700):
        detail = product(pid, 4, 1)
        groups = []
        for n in range(count):
            gid = '0000000000' if n == 0 else str(pid*100+n)
            source = 1 if pid == 701 and n in (2,3,4,5) else n
            groups.append({'uuid':gid, 'imageInfoList':[{'orderSort':1,
                           'imgUrl':f'jfs/fixture/{pid}/color-{source}.jpg'}]})
        detail['material']['mainImages'] = groups
        snapshots[pid] = detail
    product_ids = ','.join(str(pid) for pid in snapshots)
    def get(_skill, path, params):
        if path.endswith('/venderinfo'):
            return {'data':{'venderId':1,'shopBaseInfo':{'shopName':'fixture','shopId':2}}}
        if path.endswith('/products'):
            return {'data':[{'productId':pid,'productStatus':103} for pid in snapshots],
                    'paginationData':{'totalItems':len(snapshots)}}
        if path.endswith('/product-apply/{applyId}'):
            return {'data':snapshots[int(params['applyId'])]}
        raise AssertionError(path)
    cli = Mock(spec_set=['get','mark_jdo_store_verified'])
    cli.get.side_effect = get
    for mode, slots, assets in [('per-link',15,15), ('all-groups',178,174), (None,178,174)]:
        folder = base/(mode or 'positions')
        args = [*job_entry,str(folder),'--profile','fixture','--vender-id','1','--shop-name','fixture',
                '--products',product_ids,'--scope','main','--main-positions','1']
        if mode:
            args.extend(['--main-selection',mode])
        subprocess.run(args,check=True,capture_output=True,timeout=120)
        log = StringIO()
        with patch.object(common,'connect',return_value=cli), redirect_stdout(log):
            build_plan.main(['build_plan.py',str(folder)])
        plan = common.load_json(folder/'plan-batch.json')
        coverage = plan['mainGroupCoverage']
        assert (coverage['totalGroups'],coverage['selectedGroups'],coverage['unselectedGroups'],
                coverage['selectedSlots'],coverage['distinctSourceImages'],coverage['plannedAssets']) == (
                178,slots,178-slots,slots,assets,assets), coverage
        assert len(plan['tasks']) == assets
        progress = subprocess.run([*report_entry,str(folder),'--progress'],check=True,capture_output=True,timeout=120)
        assert json.loads(progress.stdout)['mainGroupCoverage'] == coverage
        assert not (folder/'internal-generation.json').exists()
        if mode:
            original = (folder/'plan-batch.json').read_bytes()
            resumed = subprocess.run([*plan_entry,str(folder)],check=True,capture_output=True,
                                     text=True,encoding='utf8',errors='replace',timeout=120)
            assert '沿用已冻结范围' in resumed.stdout and f'已选 {slots} 套' in resumed.stdout, resumed.stdout
            assert original == (folder/'plan-batch.json').read_bytes()
        if mode == 'per-link':
            assert '商品 701 有 25 套主图' in log.getvalue() and '商品 700 有' not in log.getvalue(), log.getvalue()
            old = deepcopy(plan)
            del old['mainGroupCoverage']
            for row in old['products']:
                row.pop('selectedGroupCount')
                row.pop('unselectedGroupCount')
            assert refresh_selection.plan_group_coverage(old) == coverage
        if mode == 'all-groups':
            assert all(len(p['selectedSlots']) == p['groupCount'] for p in plan['products'])
            spec = dict(common.load_job(folder)['mainSelection'],maxImages=15)
            try:
                temporary = common.build_plan(snapshots,order=list(snapshots),scopes=['main'],positions=[1])
                refresh_selection.derive(temporary,spec,snapshots,dict.fromkeys(snapshots,103),common.clean_url)
            except ValueError as exc:
                assert '174' in str(exc) and '15' in str(exc), str(exc)
            else:
                raise AssertionError('all-group scope exceeded the original asset budget')
    print(json.dumps({'firstGroups':178,'perLinkSlots':15,'allGroupSlots':178,'plannedAssets':174,'platformWrites':0}))


def run(root, job_entry=None, report_entry=None, plan_entry=None):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        package = root
        scripts = root/'scripts'
        if (root/'scripts/merchant.py').is_file():
            state = base/'merchant-state'
            skills = base/'skills'
            subprocess.run([sys.executable,str(root/'install.py'),'--state',str(state),'--skills-dir',str(skills),
                            '--offline','--no-auto-update'], check=True, capture_output=True, timeout=180)
            wrapper = [sys.executable,str(skills/'heideng-ops-agent-merchant/scripts/merchant.py'),'--state',str(state),'run']
            package = skills/'heideng-ops-agent-merchant'
            scripts = package/'mature/refresh/scripts'
            job_entry = [*wrapper,'image-refresh','--']
            plan_entry = [*wrapper,'--entry','scripts/build_plan.py','image-refresh','--']
            report_entry = [*wrapper,'--entry','scripts/report.py','image-refresh','--']
        job_entry = job_entry or [sys.executable,str(root/'scripts/new_job.py')]
        plan_entry = plan_entry or [sys.executable,str(root/'scripts/build_plan.py')]
        report_entry = report_entry or [sys.executable,str(root/'scripts/report.py')]
        original = base/'copy-batch.json'
        shop = {'profile':'fixture', 'venderId':1, 'shopName':'fixture'}
        write(original, {'status':'batch-status','targetShop':shop,'rows':[
            {'sourceProductId':'8','targetProductId':p,'comparison':{'readbackView':'product'}} for p in ('41','42')]})
        work = base/'images'
        subprocess.run([*job_entry,str(work),'--profile','fixture','--vender-id','1','--shop-name','fixture',
                        '--main-selection','per-link','--copy-batch-report',str(original)],
                       check=True, capture_output=True, timeout=120)
        scope = json.loads((work/'job.json').read_bytes())['mainSelection']['sourceByProduct']
        assert scope == {'41':'8','42':'8'}, scope
        write(work/'plan-batch.json', {'tasks':{'one':{'productId':41},'two':{'productId':42}}})
        write(work/'internal-generation.json', {'one':{'status':'succeeded','reusedSample':{'key':'approved'}}})
        write(work/'uploads.json', {'one':{'status':'unknown'}})
        result = subprocess.run([*report_entry,str(work),'--progress'], capture_output=True, check=True, timeout=120)
        receipt = json.loads(result.stdout)
        assert receipt['approvedSamplesReused'] == 1 and receipt['newImagesSucceeded'] == 0, receipt
        assert receipt['unresolvedUploads'] == 1 and receipt['finalVerifiedProducts'] == 0, receipt
        verify_scope(base/'readback', package, scripts, report_entry)
        check_first_groups(base, package, scripts, job_entry, plan_entry, report_entry)
        check_sku_handoff(base, scripts, job_entry, report_entry)
        print(json.dumps({'targetLinks':len(scope),'samplesReused':1,'unresolvedUploads':1,'verified':0,
                          'verifiedScope':'40/40','protectedLongImageProducts':9,'assets':39}))


def check_sku_handoff(base, scripts, job_entry, report_entry):
    from contextlib import ExitStack
    from importlib.util import spec_from_file_location, module_from_spec
    sys.path.insert(0, str(scripts))
    import _common as common
    import build_plan
    # patch is also the mock context manager used elsewhere in this module.
    def stage(name):
        spec = spec_from_file_location('fixture_stage_' + name, scripts/(name + '.py'))
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    upload, bind, pipeline = (stage(name) for name in ('upload','patch','run_all'))
    public = '0000000000'
    before = product(911, 4, 1)
    def groups(blue, red):
        return [{'uuid':gid,'imageInfoList':[{'orderSort':1,'imgUrl':img}]} for gid,img in
                [(public,'jfs/shared'),('blue',blue),('red',red)]]
    before['material']['mainImages'] = groups('jfs/shared','jfs/red')
    before['skuList'] = [{'skuId':sid,'saleAttrs':[{'dim':1,'attrValues':color}],'priceInfo':{'jdPrice':9}}
                         for sid,color in [(27,'red'),(48,'blue')]]
    shop = {'profile':'fixture','venderId':1,'shopName':'fixture'}
    cli = Mock()
    cli.get.return_value = {'data':[{'productId':911,'productStatus':103}], 'paginationData':{'totalItems':1}}
    def plan(label, mode, sku=None):
        run = base/label
        args = [*job_entry,str(run),'--products','911','--profile','fixture','--shop-name','fixture',
                '--vender-id','1','--main-selection',mode]
        if sku:
            args += ['--sku-id',sku]
        subprocess.run(args,check=True,capture_output=True,timeout=120)
        with patch.object(common,'connect',return_value=cli), patch.object(common,'verify_identity',return_value=shop), \
                patch.object(common,'apply_detail',return_value=before), redirect_stdout(StringIO()):
            build_plan.main(['build_plan.py',str(run)])
        return run
    def read(run, sku=None):
        query = ['--sku-id', sku] if sku else []
        out = subprocess.run([*report_entry,str(run),'--sku-handoff',*query],check=True,capture_output=True,timeout=120)
        return json.loads(out.stdout)['products'][0]

    representative = plan('representative', 'per-link')
    entry = read(representative)
    assert entry['includesPublicGallery'] and entry['mappedSkuIds'] == [] and 'buyerUrl' not in entry, entry
    assert entry['matchingSourceCandidates'] == [{'skuId':'48','buyerUrl':'https://item.jd.com/48.html'}], entry
    explicit = read(representative, '27')
    assert explicit['requestedSku'] == {'skuId':'27','buyerUrl':'https://item.jd.com/27.html','firstGroupSelected':False}
    assert explicit['verifiedSkuId'] is None and explicit['consumerPageStatus'] == 'unchecked'
    for absent in ('911','93'):
        response = subprocess.run([*report_entry,str(representative),'--sku-handoff','--sku-id',absent],
                                  capture_output=True,timeout=120)
        assert response.returncode != 0 and f'item.jd.com/{absent}.html'.encode() not in response.stdout
    all_groups = plan('all-first', 'all-groups')
    only = plan('one-sku','sku','48')
    entry = read(only)
    assert entry['buyerUrl'] == 'https://item.jd.com/48.html' and entry['verifiedSkuId'] is None
    assert entry['consumerPageStatus'] == 'unchecked'
    report = subprocess.run([*report_entry,str(only),'--progress'],check=True,capture_output=True,timeout=120)
    assert json.loads(report.stdout)['firstImageSkuScopes'][0]['skuId'] == '48'
    edit = {'ok':True,'status':'verified-in-edit-detail','changedSlots':1}
    write(only/'patch-results.json', {'911':edit})
    assert read(only)['verifiedSkuId'] is None
    for group, sid, verified in [('blue','27',None),('red','48',None),('blue','48','48')]:
        write(only/'patch-results.json', {'911':{**edit,'firstImageScope':{'skuId':sid,'selectedFirstGroups':[group]}}})
        assert read(only)['verifiedSkuId'] == verified
    write(only/'final-verification.json', {'911':{'ok':True}})
    subprocess.run([*report_entry,str(only)],check=True,capture_output=True,timeout=120)
    text = (only/'batch-result.md').read_text(encoding='utf-8-sig')
    assert 'https://item.jd.com/48.html' in text and 'https://item.jd.com/911.html' not in text
    workbook = load_workbook(next(only.glob('*.xlsx')))
    try:
        sheet = workbook['优化结果']
        assert sheet['A1'].value == '后台商品ID（SPU）' and sheet['Z2'].hyperlink.target == 'https://item.jd.com/48.html'
    finally:
        workbook.close()
    before['material']['mainImages'] = groups('jfs/shared','jfs/shared')
    ambiguous = read(plan('same-source','per-link'))
    assert [row['skuId'] for row in ambiguous['matchingSourceCandidates']] == ['27','48']
    assert 'buyerUrl' not in ambiguous and ambiguous['verifiedSkuId'] is None
    before['skuList'][0]['saleAttrs'][0]['attrValues'] = 'blue'
    shared = plan('shared-color','all-groups')
    for work, sku in [(representative,'48'),(all_groups,'48'),(only,'27'),(shared,'48')]:
        with ExitStack() as guard:
            guard.enter_context(patch.object(common,'connect',side_effect=AssertionError('unexpected store connection')))
            guard.enter_context(patch.object(pipeline,'run_step',side_effect=AssertionError('unexpected dispatch')))
            for fn, args in [(upload.main,[]),(bind.main,[]),(pipeline.main,['--steps','upload,patch,verify,report'])]:
                try:
                    fn(['stage',str(work),*args,'--expect-sku-id',sku])
                except ValueError:
                    pass
                else:
                    raise AssertionError('original single-SKU scope was broadened')
    with patch.object(pipeline,'run_step',return_value=(0,0,'')) as send, redirect_stdout(StringIO()):
        assert pipeline.main(['run_all',str(only),'--steps','upload,patch,verify,report','--expect-sku-id','48']) == 0
        assert [c.args[1] for c in send.call_args_list] == ['upload','patch','verify','report']
        assert all(c.args[2] == ['--expect-sku-id','48'] for c in send.call_args_list[:2])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--job-entry-json',type=json.loads)
    parser.add_argument('--plan-entry-json',type=json.loads)
    parser.add_argument('--report-entry-json',type=json.loads)
    args = parser.parse_args()
    run(args.root.resolve(), args.job_entry_json, args.report_entry_json, args.plan_entry_json)

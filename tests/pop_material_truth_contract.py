"""Exercise SKU-first material audit and planning through the installed normal entry."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
from zipfile import ZipFile


def fake_cli():
    args = sys.argv[1:]
    def flag(name):
        return args[args.index(name) + 1]
    root = Path(os.environ['POP_TRUTH_FIXTURE'])
    path = flag('--url').split('/')[-1]
    method = flag('--method')
    params = json.loads(flag('--params')) if '--params' in args else {}
    (root/'calls'/f'{time.time_ns():020d}-{uuid4().hex}.json').write_text(json.dumps([method,path,params]),encoding='utf8')
    assert args[0] == 'invoke' and method == 'GET'
    case = (root/'case').read_text('utf8')
    ids = [11001, 11002, 11003]
    skus = [{'skuId':sid,'productId':510,'status':103,'skuStatus':103,'skuName':'合成商品',
             'skuImage':'jfs/fixture.jpg','features':[{'key':'shortTitle','value':'合成商品已填写的短标题'}]} for sid in ids]
    if case == 'multi-appearance':
        for row in skus:
            row['skuImage']='jfs/variation-'+str(row['skuId'])+'.jpg'
    if case == 'went-offline':
        skus[1].update(skuStatus=100,status=100)
    if case == 'title-only':
        skus[1]['features']=[{'key':'shortTitle','value':''}]
    if case.startswith('split-'):
        skus.append({**skus[0], 'skuId':12001,'productId':520})
    result = {'success':True}
    if path == 'venderinfo':
        result['data'] = {'venderId':99,'shopBaseInfo':{'type':0,'status':1,'shopName':'synthetic','shopId':88}}
    elif path == '{productId}':
        pid=int(params['productId'])
        result['data'] = {'productInfo':{'productId':pid,'shopId':88,'venderId':99,'logo':'jfs/fixture.jpg'},
                          'skuList':[r for r in skus if r['productId']==pid]}
    elif path in ('products','skus','health-infos'):
        page, size = int(params['page']), int(params['pageSize'])
        if path == 'products':
            rows = [{'productId':510,'productStatus':103,'logo':'jfs/fixture.jpg'}]
            if case.startswith('split-'):
                rows.append({'productId':520,'productStatus':103,'logo':'jfs/second.jpg'})
        elif path == 'skus':
            rows = [r for r in skus if r['productId'] in params.get('productIdList',[510,520])]
        else:
            if case == 'health-down' or case == 'partial-health' and page == 2:
                print(json.dumps({'success':False,'errorList':[{'code':'429','message':'synthetic unavailable'}]}))
                return
            rows = [{'skuId':sid,'productId':510,'healthScore':72,'improvementList':[]} for sid in ids[:1]]
            if case == 'partial-health':
                rows += [{'skuId':sid,'productId':999,'healthScore':77,'improvementList':[]} for sid in range(20000,20100)]
        result['data'] = rows[(page-1)*size:page*size]
        result['paginationData'] = {'totalItems':len(rows),'currentPage':page}
    elif path == 'sku-materials':
        result['data'] = []
        for sid in params['skuIds']:
            mats = []
            for kind in params['materialTypes']:
                for order in range(1, {32:2,1002:3}.get(kind,1)+1):
                    if case == 'transparent-only' and sid == ids[1] and (kind,order)==(36,1):
                        continue
                    if (case not in ('complete','split-current','title-only','transparent-only') and sid == ids[1] or case == 'multi-appearance' and sid == ids[2]) and (kind,order)==(32,2):
                        continue
                    mat = {'skuId':sid,'materialType':kind,'order':order,'status':3 if sid==ids[0] else 4}
                    if case == 'split-plan' and sid==12001 and kind==31:
                        mat.update(status=5, auditDesc='合成驳回')
                    if kind == 1002:
                        mat['textMaterial'] = {'contents':['fixture-'+str(order)]}
                    else:
                        mat['imageMaterial'] = {'skuImages':[{'index':1,'imgUrl':'jfs/'+str(sid)+'.jpg'}]}
                    mats.append(mat)
            row = {'skuId':sid,'materials':mats}
            if case == 'read-gap' and sid == ids[2] and 31 in params['materialTypes']:
                row['materials'] = None
            if case == 'id-only' and sid == ids[2]:
                row = {'skuId':sid}
            if case == 'invalid-status' and sid == ids[2] and 31 in params['materialTypes']:
                row['materials'][0]['status'] = 'invalid'
            result['data'].append(row)
    else:
        raise AssertionError(path)
    print(json.dumps(result))


def launcher(directory):
    program = (f"import os,runpy;os.environ['POP_TRUTH_FIXTURE']={str(directory.parent)!r};"
               f"runpy.run_path({str(Path(__file__).resolve())!r})['fake_cli']()")
    if os.name == 'nt':
        from pip._vendor.distlib import scripts
        arch = '64-arm' if platform.machine().lower() == 'arm64' else ('64' if sys.maxsize > 2**32 else '32')
        zip_data = io.BytesIO()
        with ZipFile(zip_data,'w') as package:
            package.writestr('__main__.py',program)
        exe = directory/'fixture.exe'
        exe.write_bytes(Path(scripts.__file__).with_name('t'+arch+'.exe').read_bytes()
                        + ('#!"'+sys.executable+'"\n').encode() + zip_data.getvalue())
    else:
        exe = directory/'fixture'
        exe.write_text('#!/bin/sh\nexec '+shlex.quote(sys.executable)+' -c '+shlex.quote(program)+' "$@"\n')
        exe.chmod(0o755)
    return exe


def exercise(prefix):
    with tempfile.TemporaryDirectory(prefix='material-truth-') as temp:
        root = Path(temp)
        (root/'calls').mkdir()
        tools_dir = root/'tools'
        tools_dir.mkdir()
        exe = launcher(tools_dir)
        (tools_dir/'official.json').write_text(json.dumps({'root':'tools','executable':exe.name,
            'executableSha256':hashlib.sha256(exe.read_bytes()).hexdigest()}),encoding='utf8')
        env = {**os.environ,'HEIDENG_MERCHANT_HOME':temp,'JDO_CLI_PATH':str(exe),'POP_TRUTH_FIXTURE':temp,
               'PYTHONIOENCODING':'utf8','PYTHONUTF8':'1'}
        cmd = [v.replace('{state}',temp) for v in prefix]
        def call(action, case, *more, original_dir=None):
            (root/'case').write_text(case,encoding='utf8')
            before = set((root/'calls').glob('*.json'))
            out = original_dir or root/(action+'-'+case)
            inp = [*cmd,action,'--profile','synthetic','--expected-shop-name','synthetic','--output-dir',str(out),*more]
            p = subprocess.run(inp,env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=180)
            assert p.returncode in (0,2) and p.stdout.strip(), (action,p.returncode,p.stderr[-750:])
            data = json.loads(p.stdout)
            if data.get('resultFile'):
                full = Path(data['resultFile']).resolve()
                assert full.is_relative_to(out.resolve()) and full.is_file()
                data = {**data, **json.loads(full.read_bytes())}
            events = [json.loads(p.read_bytes()) for p in sorted(set((root/'calls').glob('*.json')) - before)]
            assert all(e[0]=='GET' for e in events)
            return data, events, out

        receipt, calls, original_dir = call('audit-pop-coverage','read-gap','--target-spu-id','510')
        assert not any(k == 'health-infos' for _,k,_ in calls), 'default audit made a health request'
        data = json.loads(Path(receipt['report']).read_text('utf8'))
        assert data['healthCoverage']['status']=='not-requested' and data['unverifiedMaterialSlotCount']==5
        assert data['rows'][2]['slots']['white']['state']=='unknown' and data['materialDeficitSkuIds']==['11002']
        receipt, calls, _ = call('audit-pop-coverage','resumed','--target-spu-id','510','--resume-material-read',original_dir=original_dir)
        assert [p['skuIds'] for _,k,p in calls if k=='sku-materials']==[[11003]]
        assert not any(k in ('skus','products','health-infos') for _,k,_ in calls)
        receipt, calls, _ = call('audit-pop-coverage','invalid-status','--target-spu-id','510')
        assert not json.loads(Path(receipt['report']).read_text('utf8'))['materialCoverageComplete']
        receipt, calls, _ = call('audit-pop-coverage','id-only','--target-spu-id','510','--materials-only')
        data = json.loads(Path(receipt['report']).read_text('utf8'))
        assert all(s['state']=='missing' for s in data['rows'][2]['slots'].values()) and data['materialCoverageComplete']
        assert not any(k in ('health-infos','{productId}','product-schemas') for _,k,_ in calls)
        receipt, calls, out = call('plan-auto-maintain','plan','--target-spu-id','510')
        assert not any(k == 'health-infos' for _,k,_ in calls)
        plan = json.loads((out/'自动维护计划.json').read_text('utf8'))
        cells = plan['coverageScope']['cells']
        assert [(str(c['skuId']),c['slot']) for c in cells] == [('11002','scene2')], cells
        contents=(out/'自动维护计划.json').read_bytes()
        for command in ('generate-auto-maintain','auto-maintain'):
            receipt, calls, _ = call(command,'complete','--target-spu-id','510','--confirm','AUTO_MAINTAIN',original_dir=out)
            assert receipt['coverage']['preGenerationSlotCounts']=={'approved':1},receipt
            assert [p['skuIds'] for _,k,p in calls if k=='sku-materials']==[[11002]]
            assert (out/'自动维护计划.json').read_bytes()==contents
        receipt, calls, _ = call('auto-maintain','went-offline','--target-spu-id','510','--confirm','AUTO_MAINTAIN',original_dir=out)
        assert receipt['coverage']['preGenerationSlotCounts']=={'sku-not-currently-eligible':1}
        assert not any(k=='sku-materials' for _,k,_ in calls)
        receipt, calls, out = call('plan-auto-maintain','multi-appearance','--target-spu-id','510')
        plan=json.loads((out/'自动维护计划.json').read_text('utf8'))
        review=plan['prepared']['coverage']['imageReviewTargets']
        assert any(set(r['skuIds'])=={'11002','11003'} and r['slot']=='scene2' for r in review),review
        receipt, calls, _ = call('auto-maintain','complete','--target-spu-id','510','--confirm','AUTO_MAINTAIN')
        assert not any(k == 'health-infos' for _,k,_ in calls)
        assert receipt['status'] in ('awaiting-material-review','no-material-work','catalogue-fields-unverified'), receipt
        _,_,mixed_dir=call('plan-auto-maintain','split-plan')
        plan=json.loads((mixed_dir/'自动维护计划.json').read_bytes())
        assert plan['prepared']['coverage']['rejectedTargets']==[{'productId':'520','skuId':'12001','slots':['white']}]
        receipt,calls,_=call('auto-maintain','split-current','--confirm','AUTO_MAINTAIN','--repair-rejected','--no-complete-attrs',
                             original_dir=mixed_dir)
        assert receipt['rejectedRepairs']['status']=='no-rejections' and receipt['rejectedRepairs']['selectedProductIds']==['520'],receipt
        assert receipt['rejectedRepairs']['selectedSlotCount']==1 and not receipt['batches']
        _,_,trans_dir = call('plan-auto-maintain','transparent-only','--target-spu-id','510')
        frozen = (trans_dir/'自动维护计划.json').read_bytes()
        receipt,calls,_ = call('auto-maintain','transparent-only','--target-spu-id','510','--confirm','AUTO_MAINTAIN',
                               '--skip-transparent',original_dir=trans_dir)
        assert receipt['coverage']['preGenerationSlotCounts']=={'skipped-by-selection':1},receipt
        assert not receipt.get('batchImageHandoff') and not receipt.get('batches')
        assert not any(k=='sku-materials' for _,k,_ in calls)
        assert (trans_dir/'自动维护计划.json').read_bytes()==frozen
        _,_,titles_dir = call('plan-auto-maintain','title-only','--target-spu-id','510')
        supplied=root/'supplied.json'
        supplied.write_text(json.dumps({'shortTitles':{'11002':'合成商品实用场景短标题'}}),encoding='utf8')
        receipt,calls,_ = call('auto-maintain','title-only','--target-spu-id','510','--confirm','AUTO_MAINTAIN',
                               '--materials-only',original_dir=titles_dir)
        assert receipt['coverage']['preGenerationSlotCounts']=={'skipped-by-selection':1}
        assert not receipt['batches'] and not any(k in ('sku-materials','{productId}','skus') for _,k,_ in calls)
        for command in ('generate-auto-maintain','auto-maintain'):
            receipt,calls,_=call(command,'complete','--target-spu-id','510','--confirm','AUTO_MAINTAIN',
                                 '--agent-text-file',str(supplied),original_dir=titles_dir)
            assert receipt['coverage']['preGenerationSlotCounts']=={'present':1} and not receipt['batches']
        for case, expected in [('health-down','unavailable'),('partial-health','partial')]:
            receipt, calls, _ = call('audit-pop-coverage',case,'--with-health','--target-spu-id','510')
            data = json.loads(Path(receipt['report']).read_text('utf8'))
            assert data['healthCoverage']['status']==expected and data['materialCoverageComplete'],data['healthCoverage']
            assert data['healthCoverage']['pagesRead']==(1 if expected=='partial' else 0)
            assert data['materialDeficitSkuIds']==['11002'] and data['writesPerformed'] is False
            assert not data['unscoredSkuIds'] and data['healthUnknownSkuIds']
        # A cached first page is only reused on an explicit resume of this exact diagnostic.
        _, calls, _ = call('audit-pop-coverage','partial-health','--with-health','--target-spu-id','510','--resume-material-read')
        assert [p['page'] for _,k,p in calls if k=='health-infos']==[2]
        print(json.dumps({'skuCount':3,'normalHealthCalls':0,'selectedCells':['11002/scene2'],
                          'healthFailureCoverage':['unavailable','partial'],'writes':0}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entry-json',type=json.loads)
    args = parser.parse_args()
    exercise(args.entry_json or [sys.executable,str(Path(__file__).resolve().parents[1]/'scripts/jd_material_agent.py')])

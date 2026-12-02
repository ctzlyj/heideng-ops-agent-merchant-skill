"""Exercise the real publication stages on a synthetic shop. The JD transport is local."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from unittest.mock import patch

from PIL import Image


PRODUCT = 911
TARGET = '48'
PUBLIC = '0000000000'
ORIGINAL = 'jfs/fixture/original.png'
NEW = 'jfs/fixture/approved.png'
SHOP = {'profile':'sample-fixture', 'venderId':19, 'shopId':3, 'shopName':'Fixture shop'}


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def load_scripts(root):
    scripts = root/'mature/refresh/scripts' if (root/'mature/refresh/scripts').is_dir() else root/'scripts'
    sys.path[:0] = [str(scripts), str(root)]
    return scripts


def detail():
    def group(key, urls):
        return {'uuid':key, 'imageInfoList':[{'orderSort':i, 'imgUrl':u} for i,u in enumerate(urls,1)]}
    return {'productInfo':{'productId':PRODUCT,'productName':'Fixture product','productStatus':103,
                           'categoryDetail':{'lastCategoryId':7}},
            'skuList':[{'skuId':sku,'saleAttrs':[{'dim':1,'attrValues':colour}], 'priceInfo':{'jdPrice':9}}
                       for sku,colour in [(27,'red'), (48,'blue')]],
            'material':{'mainImages':[group(PUBLIC,[ORIGINAL]), group('red',['jfs/fixture/red.png']),
                                      group('blue',[ORIGINAL, 'jfs/fixture/blue-detail.png'])],
                        'rectangleImages':[]}}


class LocalShop:
    def __init__(self, directory):
        self.STATE_ROOT = directory
        self.data = directory/'remote.json'
        self.JdoError = ValueError

    def get(self, _, path, params=None):
        if path.endswith('/venderinfo'):
            return {'data':{'venderId':SHOP['venderId'],
                            'shopBaseInfo':{'shopName':SHOP['shopName'],'shopId':SHOP['shopId']}}}
        if path.endswith('/products'):
            return {'data':[{'productId':PRODUCT,'productStatus':103}], 'paginationData':{'totalItems':1}}
        if path.endswith('/product-apply/{applyId}') and int(params['applyId']) == PRODUCT:
            return {'data':read(self.data)['detail']}
        if path.endswith('/media-zones'):
            return {'data':[{'zoneId':1,'zoneType':1}]}
        if path.endswith('/categories'):
            return {'data':[{'categoryId':2,'status':1}]}
        raise AssertionError(('unexpected official read',path,params))

    def mark_jdo_store_verified(self, profile, vendor, shop, shop_id=None):
        assert (profile, vendor, shop) == (SHOP['profile'], SHOP['venderId'], SHOP['shopName'])
        assert shop_id is None or str(shop_id) == str(SHOP['shopId'])

    def upload(self, zone, category, image):
        record = read(self.data)
        record['uploads'].append(sha256(image.read_bytes()).hexdigest())
        write(self.data,record)
        return {'data':{'imgUrl':NEW,'imgId':123}}

    def run_jdo_large(self, *, url, method, body_path, params, skill_id, yes):
        assert method == 'PATCH' and url.endswith('/product-applies/{applyId}') and int(params['applyId']) == PRODUCT and yes
        body = read(Path(body_path))
        data = read(self.data)
        groups = {row['uuid']:row for row in data['detail']['material']['mainImages']}
        data['patches'].append(body)
        for change in body['patchOperationList']:
            for row in json.loads(change['value'])['value']:
                values = {p['key']:p['value'] for p in row['properties']}
                groups[values['colorId']]['imageInfoList'][int(values['orderSort'])-1]['imgUrl'] = values['imgUrl']
        write(self.data,data)
        return {'data':{'applyId':PRODUCT}}


def fixture_stage(root, directory, argv):
    """Install only our mock transport in each real Python stage of run_all."""
    scripts = load_scripts(root)
    import _common as common
    official = LocalShop(directory)
    original_run = subprocess.run
    def launch(cmd, **kwargs):
        for index, arg in enumerate(cmd):
            candidate = Path(arg)
            if candidate.parent == scripts and candidate.suffix == '.py':
                if candidate.stem not in {'upload','patch','verify','report'}:
                    raise AssertionError(('unexpected stage in an approved sample bind',candidate.name))
                fixture = [sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--fixture-stage',
                           str(root), str(directory), *cmd[index:]]
                return original_run(fixture, **kwargs)
        raise AssertionError(('unexpected child process',cmd[0]))
    with patch.object(common,'connect',return_value=official), patch.object(subprocess,'run',side_effect=launch):
        sys.argv = argv
        runpy.run_path(argv[0],run_name='__main__')


def scenario(root):
    scripts = load_scripts(root)
    import _common as common
    import build_plan
    import new_job
    with tempfile.TemporaryDirectory(prefix='blacklight-pilot-') as temp:
        home = Path(temp).resolve()
        env = {**os.environ, 'HEIDENG_MERCHANT_HOME':str(home/'merchant'), 'HEIDENG_HOME':str(home/'employee')}
        parent = home/'original-preview'
        remote = home/'remote.json'
        write(remote,{'detail':detail(),'patches':[],'uploads':[]})
        with patch.dict(os.environ,env), patch.object(common,'connect',return_value=LocalShop(home)), redirect_stdout(StringIO()):
            new_job.main(['new_job',str(parent),'--profile',SHOP['profile'],'--vender-id','19',
                         '--shop-name',SHOP['shopName'],'--products',str(PRODUCT),'--main-selection','per-link'])
            build_plan.main(['build_plan',str(parent)])
        plan = read(parent/'plan-batch.json')
        assert len(plan['tasks']) == 1
        key,task = next(iter(plan['tasks'].items()))
        source = parent/'sources'/(task['sourceKey']+'.img')
        approved = parent/'generated'/(key+'.png')
        Image.new('RGB',(1024,1024),'blue').save(source,format='PNG')
        Image.new('RGB',(1024,1024),'green').save(approved,format='PNG')
        digest = sha256(approved.read_bytes()).hexdigest()
        write(parent/'internal-generation.json',{key:{'status':'succeeded','productId':PRODUCT,'role':'main',
              'url':task['currentUrl'],'prompt':'fixture approved design','size':'1024x1024',
              'sourceSha256':sha256(source.read_bytes()).hexdigest(),'outputSha256':digest,
              'bytes':approved.stat().st_size}})
        # A previous public-group edit is not part of this pilot. Its CURRENT value must survive the write.
        starting = read(remote)
        starting['detail']['material']['mainImages'][0]['imageInfoList'][0]['imgUrl'] = 'jfs/fixture/existing-public.png'
        write(remote,starting)
        def call(script, *args, success=True):
            proc = subprocess.run([sys.executable,'-I','-B',str(Path(__file__).resolve()),'--fixture-stage',
                                   str(root),str(home),str(scripts/(script+'.py')),str(parent),*args],
                                  env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=120)
            assert (proc.returncode == 0) == success, (script, proc.returncode,proc.stdout[-550:],proc.stderr[-1200:])
            if success:
                return json.loads(proc.stdout.strip().splitlines()[-1])

        actual_sample = approved.read_bytes()
        approved.write_bytes(b'changed local image')
        call('run_all','--bind-sample-sku',TARGET,success=False)
        assert read(remote) == starting
        approved.write_bytes(actual_sample)
        call('run_all','--bind-sample-sku',str(PRODUCT),success=False)
        assert read(remote) == starting
        trial_directory = None
        for _ in range(2):
            receipt = call('run_all','--bind-sample-sku',TARGET)
            assert receipt['status'] == 'verified-in-edit-detail' and receipt['generatedRequests'] == 0, receipt
            assert receipt['skuId'] == receipt['verifiedSkuId'] == TARGET, receipt
            assert receipt['buyerUrl'] == 'https://item.jd.com/48.html' and receipt['consumerPageStatus'] == 'unchecked'
            assert receipt['affectedSkuIds'] == [TARGET] and receipt['changedSlots'] == 1
            if trial_directory is not None:
                assert trial_directory == receipt['runDirectory']
            trial_directory = receipt['runDirectory']
            changes = read(remote)
            assert changes['uploads'] == [digest], changes['uploads']
            assert len(changes['patches']) == 1
            operations = changes['patches'][0]['patchOperationList']
            assert len(operations) == 1 and len(json.loads(operations[0]['value'])['value']) == 1, operations
            expected = deepcopy(starting['detail'])
            expected['material']['mainImages'][2]['imageInfoList'][0]['imgUrl'] = NEW
            assert changes['detail'] == expected
        # Parent publication and a read-only question may not dispatch the other frozen positions.
        prior = read(remote)
        call('upload',success=False)
        call('patch',success=False)
        call('run_all','--steps','upload,patch,verify,report',success=False)
        handoff = call('report','--sku-handoff','--sku-id',TARGET)
        assert read(remote) == prior
        assert handoff['samplePublication'] == receipt
        assert handoff['writes'] == handoff['paidRequests'] == 0
        assert 'samplePublication' not in call('report','--sku-handoff','--sku-id','27')
        return {'uploadedAssets':1,'actualPatchSlots':1,'paidRequests':0,'repeatedWrites':0,
                'returnedSku':TARGET,'consumerPageStatus':'unchecked'}


if __name__ == '__main__':
    if sys.argv[1:2] == ['--fixture-stage']:
        fixture_stage(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
        root = parser.parse_args().root.resolve()
        if (root/'scripts/merchant.py').is_file() and not (root/'.merchant-install.json').is_file():
            with tempfile.TemporaryDirectory(prefix='merchant-pilot-install-') as temp:
                home = Path(temp).resolve()
                installed = subprocess.run([sys.executable, str(root/'install.py'), '--offline','--no-auto-update',
                                            '--skills-dir',str(home/'skills'),'--state',str(home/'state')],
                                           capture_output=True,timeout=120)
                assert installed.returncode == 0, installed.stdout[-500:]
                print(json.dumps(scenario(home/'skills/heideng-ops-agent-merchant')))
        else:
            print(json.dumps(scenario(root)))

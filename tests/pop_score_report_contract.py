"""Run score-export planning from the installed host with an isolated, read-only fake official catalogue."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from pop_material_truth_contract import launcher


def run(prefix):
    with tempfile.TemporaryDirectory(prefix='pop-score-') as folder:
        root=Path(folder)
        (root/'calls').mkdir()
        binaries=root/'tools'
        binaries.mkdir()
        exe=launcher(binaries)
        (binaries/'official.json').write_text(json.dumps({'root':'tools','executable':exe.name,
            'executableSha256':hashlib.sha256(exe.read_bytes()).hexdigest()}),encoding='utf8')
        (root/'case').write_text('transparent-only',encoding='utf8')
        env={**os.environ,'POP_TRUTH_FIXTURE':folder,'HEIDENG_MERCHANT_HOME':folder,'JDO_CLI_PATH':str(exe),
             'PYTHONUTF8':'1','PYTHONIOENCODING':'utf8'}
        cmd=[v.replace('{state}',folder) for v in prefix]
        def call(*args):
            p=subprocess.run([*cmd,*map(str,args)],env=env,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=180)
            assert p.returncode==0,(p.returncode,p.stderr[-900:],p.stdout[-900:])
            return json.loads(p.stdout)
        source=root/'report.csv'
        source.write_text('SPU,代表SKU,清单内SKU数,SPU下SKU数,缺透明图_SKU数,优先级\n510,11001,3,3,1,P0\n520,12001,5,5,4,P1\n',encoding='utf-8-sig')
        selected=['--diagnosis-report',source,'--report-action','transparent','--output-dir',root/'task']
        base=call('plan-score-report',*selected)
        assert base['selectedCounts']=={'transparent':1} and base['allCounts']=={'transparent':5}
        assert not list((root/'calls').glob('*.json'))
        a=call('plan-auto-maintain',*selected,'--expected-shop-name','synthetic','--profile','synthetic','--materials-only')
        plan=json.loads(Path(a['plan']).read_bytes())
        assert len(plan['prepared']['jobs'])==1
        job=plan['prepared']['jobs'][0]
        assert job['spu_id']=='510' and {s:slots for s,slots in job['target_slots'].items() if slots}=={'11002':['transparent']}
        assert not any('520' in str(json.loads(p.read_bytes())[2].get('productIdList', [])) for p in (root/'calls').glob('*.json'))
        assert all(json.loads(p.read_bytes())[0]=='GET' for p in (root/'calls').glob('*.json'))
        print(json.dumps({'scope':'P0','allGaps':5,'selectedGaps':1,'exactTarget':'11002','realPlatformCalls':0}))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--entry-json')
    args=parser.parse_args()
    run(json.loads(args.entry_json) if args.entry_json else [sys.executable,str(Path(__file__).resolve().parents[1]/'scripts/jd_material_agent.py')])

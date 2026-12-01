"""Exercise the original short-title entry using synthetic workbooks and a task-owned browser."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def exercise(scripts, command=None):
    sys.path.insert(0, str(scripts))
    import jd_material_agent as agent
    import pop_browser as browser
    from pop_title_batches import prepare_import_batches
    from pop_title_dispatch import batch_receipt_path
    from pop_title_session import BrowserWait, check_dedicated_directory, navigate_and_verify, title_session

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root/'.state'
        state.mkdir()
        profile = root/'owned-shop'
        profile.mkdir()
        with patch.dict(os.environ,{'LOCALAPPDATA':str(root)}):
            for directory in (root/'Google/Chrome/User Data',root/'Microsoft/Edge/User Data'/'Profile 1'):
                try:
                    check_dedicated_directory(directory)
                except BrowserWait as exc:
                    assert exc.status=='work-profile'
                else:
                    raise AssertionError('accepted daily browser')
        seller = dict(shopName='fixture',shopId='21',venderId='11')
        plan = {'outputDir':str(root), 'shopIdentity':seller, 'prepared':{'jobs':[{'short_title_sku_ids':['101','102']}]}}
        plan['planHash'] = agent._auto_maintain_plan_hash(plan)
        (root/agent.AUTO_MAINTAIN_PLAN_NAME).write_text(json.dumps(plan),encoding='utf8')
        files = []
        for i in range(2):
            path = root/f'original-{i}.xlsx'
            data = agent._short_title_workbook_bytes([(str(i+101),'家用实用陶瓷花瓶')])
            path.write_bytes(data)
            files.append({'path':str(path), 'sha256':hashlib.sha256(data).hexdigest()})
        (state/'short-title-delivery-fixture.json').write_text(json.dumps({'files':files}),encoding='utf8')
        args = ['resume-short-title-import','--profile','synthetic','--expected-shop-name','fixture',
                '--expected-shop-id','21','--profile-dir',str(profile),'--output-dir',str(root)]
        for entry in files:
            args.extend(['--workbook',entry['path']])
        if command:
            def external(flags):
                cmd = [arg.replace('{state}',str(root/'isolated-host')) for arg in command] + flags
                p = subprocess.run(cmd,env={**os.environ,'PYTHONUTF8':'1'},capture_output=True,text=True,
                                   encoding='utf8',timeout=120)
                assert p.returncode in (0,2), (p.returncode,p.stderr[-400:])
                return json.loads(p.stdout)
            assert external(args)['status'] == 'ready-for-import'
            wrong_shop = args.copy()
            wrong_shop[wrong_shop.index('--expected-shop-id')+1] = '99'
            assert external(wrong_shop+['--confirm','IMPORT_SHORT_TITLES'])['status']=='original-scope-unverified'

        page, drawer, context, runtime = (MagicMock() for _ in range(4))
        context.pages = [page]
        page.is_closed.return_value = False
        drawer.filter.return_value = drawer
        drawer.first = drawer
        page.locator.return_value = drawer
        evidence = {'name':False,'id':False,'conflict':False}
        logins = 0
        def goto(url, **kw):
            nonlocal logins
            if logins == 0:
                logins += 1
                page.url = 'https://passport.shop.jd.com/login/index.action'
            else:
                page.url = browser.WARE_LIST_URL
                evidence.update(name=True,id=True)
        page.goto.side_effect = goto
        def tick(ms):
            if page.url.startswith('https://passport.shop.jd.com/'):
                page.url = 'https://shop.jd.com/jdm/home'
        page.wait_for_timeout.side_effect = tick
        task = 0
        def response(selector, **kw):
            nonlocal task
            if selector(SimpleNamespace(url='https://wares-jdm.jd.com/batchJobService.createImportJob')):
                task += 1
            item = MagicMock()
            item.value.json.return_value = {'code':200,'data':{'jobExecId':str(100000+task)}}
            waiter = MagicMock()
            waiter.__enter__.return_value = item
            return waiter
        page.expect_response.side_effect = response
        def rows(_):
            return [f'{100000+task} 已完成 成功：1 失败：0'] if task else []
        path_args = [*args,'--confirm','IMPORT_SHORT_TITLES']
        with (patch.object(agent.JdoClient,'seller_info',return_value=seller) as cli,
              patch.object(browser,'_playwright',return_value=lambda:runtime),
              patch.object(browser,'_open',return_value=context) as launches,
              patch.object(browser,'_observe_identity',return_value=evidence) as observers,
              patch.object(browser,'_task_rows',side_effect=rows),
              redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as notices):
            assert agent.main(path_args)==0, out.getvalue()
            result=json.loads(out.getvalue())
            assert result['status']=='import-completed-awaiting-review' and len(result['imports'])==2
            assert {r['taskId'] for r in result['imports']} == {'100001','100002'}
            assert (cli.call_count,launches.call_count,observers.call_count,context.close.call_count)==(1,1,1,1)
            assert notices.getvalue().count('awaiting-shop-browser-login')==1
            assert page.bring_to_front.call_count==1
            assert agent.main(path_args)==0
            assert launches.call_count==1 and task==2 # Completed original tasks are not re-imported.

        with title_session(profile,'fixture','21'):
            page.goto.side_effect = lambda *a,**k: None
            page.url = browser.WARE_LIST_URL
            for state_name, proof in [('browser-shop-mismatch', {'conflict':True}),
                                      ('browser-identity-unverified', {})]:
                try:
                    navigate_and_verify(browser,page,proof,0)
                except BrowserWait as error:
                    assert error.status == state_name
                else:
                    raise AssertionError(state_name)
        legacy = root/'old-run'
        (legacy/'.state').mkdir(parents=True)
        source = legacy/'original.xlsx'
        source.write_bytes(agent._short_title_workbook_bytes([(str(i+1001),'家用实用陶瓷花瓶') for i in range(5001)]))
        batches = prepare_import_batches([source],legacy,agent=agent)
        planned = [{**b,'receiptPath':str(batch_receipt_path(b['path'],b['sha256']))} for b in batches]
        previous = {**seller,'kind':'short-title-import-batches','sha256':batches[0]['sourceSha256'],
                    'plannedBatches':planned,'imports':[{**planned[0],'dispatchState':'before-upload'}]}
        original = legacy/'.state'/'title-import-001.json'
        original.write_text(json.dumps(previous),encoding='utf8')
        flags = args[:args.index('--workbook')]
        flags[flags.index('--output-dir')+1]=str(legacy)
        flags.extend(['--workbook',str(source),'--confirm','IMPORT_SHORT_TITLES'])
        if command:
            assert external(flags[:-2])['rowCount']==5001
        def synthetic_batch(_profile,_file,**kwargs):
            b = next(b for b in batches if b['sha256']==kwargs['expected_sha256'])
            return {'status':'import-completed','taskId':'100000','successRows':b['rowCount'],'failedRows':0}
        with (patch.object(agent.JdoClient,'seller_info',return_value=seller),
              patch.object(browser,'_import_short_title_batch',side_effect=synthetic_batch) as importer):
            # A source-scoped old intent without its child receipt must be reconciled; no write.
            previous['imports'][0]['dispatchState']='unknown'
            original.write_text(json.dumps(previous),encoding='utf8')
            with redirect_stdout(io.StringIO()) as out:
                assert agent.main(flags)==2
            assert json.loads(out.getvalue())['status']=='unknown' and importer.call_count==0
            # Only explicit before-upload evidence releases both original batches.
            previous['imports'][0]['dispatchState']='before-upload'
            original.write_text(json.dumps(previous),encoding='utf8')
            with redirect_stdout(io.StringIO()) as out:
                assert agent.main(flags)==0, out.getvalue()
            assert importer.call_count==2
            assert json.loads(original.read_bytes())['status']=='import-completed'
            copied = root/'copied'
            copied.mkdir()
            newpath = copied/source.name
            newpath.write_bytes(source.read_bytes())
            changed = [str(copied) if v==str(legacy) else str(newpath) if v==str(source) else v for v in flags]
            with redirect_stdout(io.StringIO()) as out:
                assert agent.main(changed)==2
            assert json.loads(out.getvalue())['status']=='original-scope-unverified' and importer.call_count==2
        return {'sourceFiles':2,'targetRows':2,'browserStarts':launches.call_count,'loginPrompts':logins,
                'wrongShopWrites':0,'replayedImports':0,'oldBatchesResumed':[5000,1],'unknownBatchWrites':0,'actualPlatformWrites':0}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--entry-json')
    root=Path(__file__).resolve().parents[1]
    parser.add_argument('--scripts',type=Path,default=(root/'scripts' if (root/'scripts/jd_material_agent.py').is_file()
                                                        else root/'mature/materials/scripts'))
    args=parser.parse_args()
    print(json.dumps(exercise(args.scripts.resolve(), json.loads(args.entry_json) if args.entry_json else None)))

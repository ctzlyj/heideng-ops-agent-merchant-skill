"""Isolated connector integration: real loopback bridge, simulated OAuth and two shops."""
import importlib,json,os,sys,tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch,Mock
from tests.test_mature_connection import SOURCE,load
from heideng_merchant import feedback,host_connection_controller as host
from heideng_merchant.existing_shop_browser import dedicated_directory,ExistingShopController


class Repairs(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ,HEIDENG_MERCHANT_HOME=str(self.root),
            JDO_HOME=str(self.root/'official'),JINGMAI_LINKER_HOME=str(self.root/'connector')))
        self.enterContext(patch.object(sys,'path',[str(SOURCE/'app'),str(SOURCE/'scripts'),*sys.path]))
        self.enterContext(patch.dict(sys.modules,{}))
        for name in ('shoplib','browser_auth','browser_adapters','server','linker','pop_connection','browser_bridge','redaction'):
            sys.modules.pop(name,None)
        import browser_auth,browser_adapters,linker,server
        self.ba=browser_auth
        self.adapters=browser_adapters
        self.cli=linker
        self.server=server
        self.sl=linker.sl

    def test_host_controller_roundtrip_and_official_gate(self):
        import browser_bridge as bridge
        browser=self.adapters.HostBrowser(dict(timeout=6,poll=.01))
        login=NS(status='success',start=Mock(),url='https://passport.jd.com/oauth/example',_done=threading.Event())
        login._done.set()
        factory=Mock(return_value=login)
        job=self.ba.BrowserAuthJob('alpha','测试甲店',browser=browser,browser_config={'provider':'host'},
                                   login_factory=factory,poll_interval=.05)
        srv=self.server.create_httpd(0)
        self.server.Handler.manager.job=job
        self.cli.BASE='http://127.0.0.1:'+str(srv.server_address[1])
        self.server.Handler.port=srv.server_address[1]
        thread=threading.Thread(target=srv.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        fake=self.root/'controller.py'
        fake.write_text("""import json,sys
a=json.load(sys.stdin)['action']
r=dict(owned=True,isolated=True,contextId='one')
if a['kind']=='observe':r.update(loggedIn=True,identity=dict(shopName='测试甲店'))
print(json.dumps(r))
""",encoding='utf8')
        live=dict(shopName='测试甲店',venderId='11',shopId='21')
        with patch.object(self.sl,'require_auth_slot'),patch.object(self.sl,'verify_profile',return_value=live) as verify,\
             patch.object(self.sl,'update_registry') as save,patch.object(self.sl,'ensure_desktop_shortcut',return_value={}):
            job.start()
            actions=[]
            try:
                end=time.monotonic()+12
                while time.monotonic()<end:
                    action=browser.next_action()
                    if not action:
                        if job.status=='failed':break
                        time.sleep(.01)
                        continue
                    result=bridge.dispatch([sys.executable,'-B',str(fake)],timeout=4)
                    self.assertEqual(result['status'],'accepted',result)
                    actions.append(action['kind'])
                    if actions[-1]=='close':break
                self.assertEqual(actions,['open_login','observe','open_oauth','confirm','close'])
                self.assertEqual(job.status,'success')
                verify.assert_called_once_with(job.profile)
                save.assert_called_once()
                factory.assert_called_once()
            finally:
                browser.cancel_wait()
                job.shutdown(timeout=1)

    def test_null_observe_is_internal_error(self):
        b=Mock()
        b.observe.return_value=None
        job=self.ba.BrowserAuthJob('alpha','测试甲店',browser=b,browser_config=dict(provider='host'))
        job.run()
        self.assertEqual((job.error_kind,job.substage),('internal-adapter-error','host-browser-null-observe'))

    def test_foreground_explicit_config_preserves_host_handoff(self):
        path=self.root/'config.json'
        for provider,no_wait,want in [('playwright',False,321),('host',False,None),('playwright',True,None),('builtin',False,321)]:
            path.write_text(json.dumps(dict(provider=provider)))
            args=NS(browser_config=str(path),shop='Alpha',no_open=False,no_wait=no_wait,timeout=321)
            with patch.object(self.cli,'_cmd_ensure_shop',return_value={'status':'deferred'}) as call,\
                    patch.object(self.cli,'close_embedded_server',return_value=None):
                self.cli.cmd_ensure_shop(args)
                self.assertEqual(call.call_args.args[1:] or (None,),(want,))

    def test_playwright_oauth_survives_more_than_three_seconds(self):
        from contextlib import redirect_stdout
        from io import StringIO
        path=self.root/'explicit.json'
        path.write_text(json.dumps(dict(provider='playwright')))
        args=NS(browser_config=str(path),shop='Alpha',profile='alpha',no_auth=False,no_open=False,
                resume=False,fresh=False,no_wait=False,timeout=7)
        start=time.monotonic()
        jobs=[]
        def api(route,payload=None):
            if route=='/api/connect':
                jobs.append(payload['timeoutSeconds'])
                return 200,dict(ok=True,profile='alpha',jobId='first',stage='waiting_oauth')
            self.assertEqual(route,'/api/job')
            done=time.monotonic()-start>=3.2
            return 200,dict(ok=True,job=dict(id='first',profile='alpha',stage='ready' if done else 'waiting_oauth',
                        identity=dict(shopName='Alpha',venderId='7',shopId='8'),status='success' if done else 'waiting'))
        with patch.object(self.cli,'_env_blockers',return_value=None),patch.object(self.cli,'ensure_embedded_server'),\
                patch.object(self.cli,'api',side_effect=api),patch.object(self.cli,'remember_shop'),\
                patch.object(self.sl,'resolve',return_value=dict(status='needs_auth',shopName='Alpha')),\
                patch.object(self.sl,'ensure_desktop_shortcut'),redirect_stdout(StringIO()):
            result=self.cli.cmd_ensure_shop(args)
        self.assertEqual((result['status'],jobs),('ready',[7]))

    def dispatch(self,query):
        def api(_,payload):
            return 200,dict(ok=True,profile=query+'-original',authorizationRequestedProfile=query,
                            jobId=query+'-job',authorizationRequestId=payload['authorizationRequestId'])
        self.cli.pop_connection.dispatch(self.sl,api,dict(profile=query,shopName=query),dict(query=query,shopName=query))

    def test_exact_resume_releases_only_proven_missing_old_shop(self):
        self.dispatch('alpha')
        self.dispatch('beta')
        sl=self.sl
        sl.profiles_dir().mkdir(parents=True)
        args=NS(shop='alpha',job_id='alpha-job',profile='alpha-original',resume=True,fresh=False,no_auth=False)
        with patch.object(self.cli,'_env_blockers',return_value=None),patch.object(self.cli,'_lost_job',return_value=True),\
             patch.object(self.cli,'_cli_idle',return_value=False) as idle,patch.object(self.cli,'api') as api:
            self.assertFalse(self.cli.cmd_ensure_shop(args)['retryAllowed'])
            idle.return_value=True
            self.assertEqual(self.cli.cmd_ensure_shop(args)['status'],'released')
            self.assertEqual(sl.load_pending()['jobId'],'beta-job')
            self.assertEqual(self.cli.pop_connection.pending_for(sl,'beta-job')['profile'],'beta-original')
            self.assertEqual(self.cli.pop_connection.pending_for_query(sl,'alpha'),{})
            api.assert_not_called()

    def test_missing_authorization_rechecks_process_and_exact_identity(self):
        self.dispatch('alpha')
        p=self.sl.load_pending()
        with patch.object(self.sl,'load_registry',return_value={'profiles':{p['profile']:{'status':'error','errorKind':'auth_missing'}}}),\
             patch.object(self.cli,'_lost_job',return_value=True),patch.object(self.cli,'_cli_idle',return_value=True),\
             patch.object(self.sl,'list_disk_profiles',return_value=[p['profile']]),patch.object(self.sl,'verify_profile') as verify:
            verify.return_value={'shopName':'different'}
            self.assertFalse(self.cli._release_if_empty(p))
            verify.side_effect=self.sl.VerifyError('network','unreachable')
            self.assertFalse(self.cli._release_if_empty(p))
            verify.side_effect=self.sl.VerifyError('auth_missing','empty')
            self.assertTrue(self.cli._release_if_empty(p))
            self.assertFalse(self.sl.load_pending())

    def test_fresh_does_not_release_an_unresolved_callback_or_an_active_worker(self):
        self.dispatch('alpha')
        pending=self.sl.load_pending()
        for outcome in ('callback_unknown','native_receipt_pending','local_cli_timeout'):
            self.sl.save_pending(dict(pending,outcome=outcome,processRunning=False))
            with patch.object(self.cli,'_prove_empty',return_value=True) as probe:
                self.assertFalse(self.cli._release_if_empty(self.sl.load_pending()))
                probe.assert_not_called()
        self.sl.save_pending(pending)
        with patch.object(self.cli,'_lost_job',return_value=False),patch.object(self.sl,'verify_profile') as verify:
            self.assertFalse(self.cli._release_if_empty(pending))
            verify.assert_not_called()

    def test_home_login_signal_refresh_and_focus(self):
        c=host.HostConnectionController(self.root)
        c.context=NS(pages=[])
        c.profile=self.root
        page=c.page=Mock(url=host.WORKSPACE_URL)
        page.is_closed.return_value=False
        page.evaluate.return_value=[]
        r=c.check_workspace_after_login()
        page.reload.assert_called_once()
        self.assertEqual(r['blocker'],'workspace-identity-not-found')
        page.evaluate.side_effect=lambda code,*a:['店甲','店乙'] if 'const selectors' in code else []
        self.assertEqual(host.page_identity(page),{})
        page.evaluate.side_effect=lambda code,*a:['店甲'] if 'const selectors' in code else dict(shopId='2')
        self.assertEqual(host.page_identity(page),dict(shopName='店甲',shopId='2'))
        c.check_workspace_after_login()
        page.reload.assert_called_once()

    def test_explicit_shop_directory_missing_wrong_and_matching(self):
        shop=self.root/'dedicated'
        shop.mkdir()
        with self.assertRaises(ValueError):dedicated_directory(str(shop))
        (shop/'Default').mkdir()
        (shop/'Local State').write_text('{}')
        self.assertEqual(dedicated_directory(str(shop)),shop)
        cfg={'provider':'builtin','shopIdentity':{'shopName':'测试甲店'},'existingBrowserDir':str(shop)}
        browser=self.adapters.create_browser(cfg)
        self.assertIsInstance(browser.controller,ExistingShopController)
        driver=Mock()
        context=driver.chromium.launch_persistent_context.return_value
        with patch('playwright.sync_api.sync_playwright') as start,patch('heideng_merchant.existing_shop_browser.prepare_isolated_browser_home'):
            start.return_value.start.return_value=driver
            browser.prepare_launch()
            kw=driver.chromium.launch_persistent_context.call_args.kwargs
            self.assertTrue(kw['no_viewport'])
            self.assertEqual(kw['channel'],'chrome')
            context.new_page.assert_called_once()
            self.assertIsNone(browser.profile_directory)
            browser.close()
        for actual in ('测试乙店','测试甲店'):
            b=Mock()
            b.observe.return_value=dict(loggedIn=True,identity=dict(shopName=actual))
            b.confirm.return_value={}
            login=NS(status='success',start=Mock(),url='',_done=threading.Event())
            login._done.set()
            factory=Mock(return_value=login)
            job=self.ba.BrowserAuthJob('alpha','测试甲店',browser=b,browser_config=cfg,login_factory=factory)
            with patch.object(self.sl,'require_auth_slot'),patch.object(self.sl,'update_registry') as save,\
                    patch.object(self.sl,'verify_profile',return_value=dict(shopName='测试甲店',venderId='1',shopId='2')):
                job.run()
                if actual=='测试乙店':
                    self.assertEqual(job.status,'mismatch')
                    factory.assert_not_called()
                    save.assert_not_called()
                else:
                    self.assertEqual(job.status,'success')
                    save.assert_called_once()

    def test_fixed_connection_diagnostics_do_not_send_identity(self):
        for code,expected in [('internal-adapter-error','internal-adapter-error'),('job_lost','job-lost'),
              ('original_task_mismatch','resume-pending-mismatch'),('result_unknown','result-unknown-deadlock'),
              ('workspace-identity-not-found','workspace-identity-not-found'),('viewport-clipped','viewport-clipped'),
              ('browser-config-short-wait','browser-config-short-wait')]:
            info={}
            with patch.object(feedback,'write_note',side_effect=info.update):
                feedback.connection_result(dict(errorKind=code,stage='waiting_login',jobId='fake-value',
                                                shopName='not-to-send'), 'host')
            row=feedback._event('connection','login',info['result'],0,info)
            self.assertEqual((row['schema'],row['provider'],row['reason']),(4,'host',expected))
            self.assertNotIn('not-to-send',str(row))
            self.assertNotIn('fake-value',str(row))

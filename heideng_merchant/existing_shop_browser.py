"""Explicit, dedicated Chrome shop profile. Browser-managed login, one task tab."""
from pathlib import Path
import os
import uuid
from .host_connection_controller import (HostConnectionController,BrowserStartError,WORKSPACE_URL,
                                         startup_kind,prepare_isolated_browser_home)
from .safety import is_linked


def dedicated_directory(value):
    if not isinstance(value,str) or not value.strip():
        raise ValueError('请明确指定独立店铺的 Chrome 用户数据目录')
    path=Path(value)
    if (not path.is_absolute() or '..' in path.parts or path.parent==path or
            str(path).startswith(('\\\\','//')) or any(is_linked(p) for p in (path,*path.parents))):
        raise ValueError('请使用本机独立目录，不能使用共享路径、相对路径或目录链接')
    path=path.resolve()
    name=path.as_posix().casefold()
    if (name.endswith(('/google/chrome/user data','/microsoft/edge/user data','/google/chrome',
                       '/.config/google-chrome','/.config/chromium','/chromium/user data','/default'))
        or path==Path.home().resolve() or not (path/'Local State').is_file()
        or not (path/'Default').is_dir() or any(is_linked(path/p) for p in ('Local State','Default','DevToolsActivePort'))):
        raise ValueError('请指定已有独立店铺 Chrome 根目录，不能使用日常浏览器默认目录或空目录')
    return path


class ExistingShopController(HostConnectionController):
    external_shop=True

    def __init__(self,directory,identity):
        super().__init__(shop_identity=identity,workspace_key='one-shop-'+uuid.uuid4().hex)
        self.directory=dedicated_directory(directory)
        self.attached=False
        self._observed=None

    def _load(self):return None
    def _save(self):pass

    def _result(self,extra=None):
        # The authorization tab belongs to us. Never adopt the external profile as managed storage.
        return dict(ok=True,contextId=self.context_id,owned=True,isolated=True,
                    browserChannel='chrome',browserSelectionReason='explicit-shop-directory',**(extra or {}))

    def _launch(self,channel=None,*,local_only=False):
        if self.context is not None:return
        if channel not in (None,'chrome'):raise ValueError('只支持专用 Chrome 目录')
        from .series_workbench import _owned_debug_address
        from playwright.sync_api import sync_playwright,Error
        directory=dedicated_directory(str(self.directory))
        prepare_isolated_browser_home()
        self.context_id='shop-tab-'+uuid.uuid4().hex
        self.channel='chrome'
        self.channel_reason='explicit-shop-directory'
        self._playwright=sync_playwright().start()
        try:
            engine=self._playwright.chromium
            address=_owned_debug_address(directory)
            if address:
                try:
                    browser=engine.connect_over_cdp(address,timeout=4000,no_defaults=True)
                except Error:
                    browser=None
                if browser is not None:
                    if len(browser.contexts)!=1:raise BrowserStartError('browser_profile_busy')
                    self.context=browser.contexts[0]
                    self.attached=True
            if self.context is None:
                self.context=engine.launch_persistent_context(str(directory),channel='chrome',headless=False,
                     no_viewport=True,accept_downloads=False,chromium_sandbox=True,timeout=20000,
                     args=['--no-first-run','--no-default-browser-check'])
            self.page=self.context.new_page()
            self.page.set_default_timeout(15000)
        except Exception as exc:
            self._close()
            if isinstance(exc,BrowserStartError):raise
            raise BrowserStartError(startup_kind(exc,'channel')) from None

    def _open_login(self,action):
        self._launch()
        self.page.goto(WORKSPACE_URL,wait_until='domcontentloaded',timeout=15000)
        self.activate_page()
        return self._result()

    def _observe(self):
        result=super()._observe()
        if result.get('loggedIn') and not self.oauth_identity:
            current=result['identity']
            if self._observed and current!=self._observed:
                return {'ok':False,'error':'login_required', 'owned':True,'contextId':self.context_id}
            self._observed=dict(current)
        return result

    def _close(self):
        if not self.attached:return super()._close()
        try:
            if self.page and not self.page.is_closed():
                try:
                    self.page.close()
                except Exception as exc:
                    msg = (type(exc).__name__ + ' ' + str(exc)).lower()
                    if not ('closed' in msg and any(k in msg for k in ('target', 'page', 'context', 'browser'))):
                        raise
        finally:
            if self._playwright:self._playwright.stop()
            self._playwright=self.context=self.page=None
        return {'ok':True}

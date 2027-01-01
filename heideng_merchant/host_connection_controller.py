"""Reusable merchant-owned browser controller for the mature HostBrowser actions.

Only page/session operations live here; shop identity, OAuth and authorization remain
in the mature connector. No cookie/storage/history/credential is read or exported.
"""
from __future__ import annotations
import json, os, re, sys, time, uuid
from pathlib import Path
from urllib.parse import urlsplit
from .state import FileLock

LOGIN_URL='https://passport.shop.jd.com/login/index.action'
WORKSPACE_URL='https://shop.jd.com/jdm/home'
CHANNELS=('chrome','msedge','chromium')
LOGIN_TAB_ACTIVATION_INTERVAL = 5

BROWSER_START_HINTS = {
    'browser_python_dependency': '当前连接进程无法加载 Playwright 或其本机依赖。请用商家隔离运行环境恢复连接。',
    'browser_driver_failed': 'Playwright Python 已加载，驱动进程未能启动。请核对当前 Python 架构与隔离环境中的 Playwright driver。',
    'browser_channel_missing': '所选浏览器通道未安装或其程序文件不可用。请核对该通道的本机安装位置。',
    'browser_host_permission': '当前宿主没有启动此浏览器所需的本机权限。请在允许启动浏览器的本机宿主复测 browser-check；保留原店铺资料。',
    'browser_profile_busy': '原商家专用浏览器资料正被其他进程占用。请回到持有该资料的原窗口或连接任务。',
    'browser_isolated_home_unavailable': '无法准备商家隔离环境的 AppData 目录，请核对本机商家状态目录的写入权限。',
    'browser_channel_launch_failed': '驱动可用，浏览器通道未能启动。请用 browser-check 在临时商家资料中复测所选通道。',
    'browser_cleanup_failed': '本机浏览器或驱动未能确认退出，请核对这次任务的临时窗口。',
}


class BrowserStartError(Exception):
    def __init__(self, kind):
        self.kind = kind
        self.hint = BROWSER_START_HINTS[kind]
        super().__init__(self.hint)


def prepare_isolated_browser_home():
    """Chrome on Windows needs the declared Local AppData folder before its driver can attach."""
    if sys.platform != 'win32':
        return
    from .safety import SafetyError, safe_join
    state = Path(os.environ.get('HEIDENG_MERCHANT_HOME') or '')
    home = state / 'runtime-home'
    if not state.is_absolute() or any(Path(os.environ.get(key) or '') != home for key in ('HOME', 'USERPROFILE')):
        return
    for key, relative in (('LOCALAPPDATA','runtime-home/AppData/Local'), ('APPDATA','runtime-home/AppData/Roaming')):
        # A host-supplied personal AppData or redirected path belongs to the host.
        if Path(os.environ.get(key) or '') != state / relative:
            continue
        try:
            safe_join(state, relative).mkdir(parents=True, exist_ok=True)
        except (OSError, SafetyError):
            raise BrowserStartError('browser_isolated_home_unavailable') from None


def startup_kind(exc, phase):
    # Provider output can contain command lines and profile paths. Only emit fixed diagnoses.
    message = str(exc).casefold()
    if (isinstance(exc, PermissionError) or 'operation not permitted' in message or 'permission denied' in message
            or 'access is denied' in message or ('bootstrap_check_in' in message and '1100' in message)
            or ('sandbox' in message and 'mach-' in message and ('deny' in message or 'denied' in message))):
        return 'browser_host_permission'
    if phase == 'driver':
        return 'browser_driver_failed'
    if any(text in message for text in ('singletonlock', 'processsingleton', 'user data directory is already in use')):
        return 'browser_profile_busy'
    if (isinstance(exc, FileNotFoundError) or any(text in message for text in
            ("executable doesn't exist", 'executable does not exist', 'executable not found'))
            or ('distribution' in message and 'not found' in message)):
        return 'browser_channel_missing'
    return 'browser_channel_launch_failed'


def check_local_browser(channel=None):
    import tempfile
    with tempfile.TemporaryDirectory(prefix='heideng-browser-check-') as directory:
        controller = HostConnectionController(state=directory)
        failure = None
        try:
            controller._launch(channel, local_only=True)
            controller.page.goto('about:blank', wait_until='domcontentloaded')
            ready = controller.page.url == 'about:blank' and controller.page.evaluate('() => 2 + 2') == 4
            if not ready:
                raise BrowserStartError('browser_channel_launch_failed')
        except BrowserStartError as error:
            failure = error.kind
        except Exception as error:
            failure = startup_kind(error, 'channel')
        finally:
            try:
                controller._close()
            except Exception:
                failure = failure or 'browser_cleanup_failed'
        result = {'ok': failure is None, 'browserChannel': controller.channel or channel,
                  'merchantLoginStarted': False, 'businessExecuted': False}
        if failure:
            return {**result, 'status': 'blocked', 'stage': 'checking_browser_runtime',
                    'errorKind': failure, 'error': BROWSER_START_HINTS[failure]}
        return {**result, 'status':'browser-ready', 'page':'about:blank'}

def _public(value):
    return {'actions':['open_login','observe','open_oauth','confirm','close'],'loginUrl':LOGIN_URL,
            'merchantChoosesLoginMethod':True,'challenges':['login','qr','sms','captcha','account-risk-blocked','verification'],
            'oauthConfirmation':'Only current authorized scope; extra scope/cost/challenge requires merchant action',
            'profileRule':'managed shop profile or explicitly named dedicated Chrome shop directory; no cookie export'}


def _page_text(page):
    return page.locator('body').inner_text(timeout=5000)[:12000]


def _trusted_shop_page(url):
    parsed=urlsplit(url)
    return parsed.scheme=='https' and parsed.hostname and (parsed.hostname=='shop.jd.com' or parsed.hostname.endswith('.shop.jd.com') or parsed.hostname=='jingmai.jd.com' or parsed.hostname.endswith('.jingmai.jd.com') or parsed.hostname=='passport.shop.jd.com')


_SHOP_NODES = (
    '.shop-menu-accountV1__right-account-top-name,#shop-base-name,[data-shop-name],'
    '[data-testid="shop-name"],[data-testid="shopName"],[data-testid="header-shop-name"],'
    '[data-testid="side-shop-name"],[data-testid="current-shop-name"],[data-testid="banner-shop-name"],'
    '[data-testid="shop-option"][data-active="true"],.shop-list .shop-item.active,'
    '[class*="shop-switch"] [aria-selected="true"][data-shop-name],'
    '[class*="merchant-card"] [class*="shop-name"],[class*="shopHeader"] [class*="shopName"],'
    '[class*="shop-card"] [class*="shopName"],[class*="shopCard"] [class*="shop-name"],'
    '[class*="shop-info"] [class*="shopName"],[class*="shopInfo"] [class*="shop-name"],'
    '[class*="shop-card"] [class*="shop-name"],[class*="shopCard"] [class*="shopName"],'
    '[class*="shopInfo"] [class*="shopName"],[class*="shop-info"] [class*="shop-name"],'
    '[class*="shopInfo"] [class*="shopTitle"],[class*="shop-info"] [class*="shop-title"],'
    '[class*="shopCard"] [class*="title"],[class*="shop-card"] [class*="name"],'
    '[class*="right-account"] [class*="name"],header [class*="shopName"],header [class*="shop-name"],'
    'aside [class*="shop-name"],aside [class*="shopName"]'
)


def _identity(page):
    """Use a single consistent visible workspace identity. Ignore generic navigation labels."""
    names=set()
    for script in (
        """() => {
            const selectors = [SELECTORS];
            return selectors.flatMap(selector => Array.from(document.querySelectorAll(selector))
                .filter(el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'
                    && getComputedStyle(el).opacity !== '0' && el.getBoundingClientRect().right>0
                    && el.getBoundingClientRect().left<innerWidth && el.getBoundingClientRect().top<innerHeight
                    && el.getBoundingClientRect().bottom>0
                    && !el.closest('[hidden],[aria-hidden=true]')
                    && (!el.closest('[role=listbox],[role=menu],.shop-switch-list') ||
                        el.matches('[aria-selected=true],[data-active=true]')))
                .map(el => el.getAttribute('data-shop-name') || el.innerText.trim() || el.getAttribute('title')));
        }""".replace('SELECTORS',json.dumps(_SHOP_NODES)),
        r"""() => [...document.body.innerText.matchAll(/(?:^|\n)\s*(?:店铺名称|当前店铺|商家名称|当前数据视图)[ \t]*(?:[:：]|\n)[ \t]*([^\n]{2,80})(?=\n|$)/g)].map(m=>m[1])"""):
        try:
            result=page.evaluate(script)
        except Exception:
            continue
        for value in result if isinstance(result,list) else [result]:
            if not isinstance(value,str):continue
            name=value.strip()
            if (1<len(name)<80 and '\n' not in name and not name.endswith(('...','…'))
                and name not in ('京东-欢迎登录','京麦工作台-京东商家一站式工作台','客服','店铺','首页','消息','全部',
                                 '当前店铺','店铺名称','商家名称','店铺信息','店铺概况','店铺数据','切换店铺','店铺管理')
                and not any(text in name for text in ('密码登录','短信登录','立即登录','开店','://'))):
                names.add(name)
        if len(names)>1:return {}
    return {'shopName':names.pop()} if names else {}


def page_identity(page):
    """Only return visible official workspace identity and its explicitly named identifiers."""
    if page.is_closed() or not _trusted_shop_page(page.url) or urlsplit(page.url).hostname == 'passport.shop.jd.com':
        return {}
    url = page.url
    identity = _identity(page)
    if not identity:
        return {}
    try:
        ids = page.evaluate(r"""(name) => {
          const elems = [...document.querySelectorAll(SELECTORS)]
            .filter(el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'
                && (el.getAttribute('data-shop-name') || el.innerText.trim() || el.getAttribute('title')) === name);
          const text = document.body.innerText || '';
          const fields = {};
          for (const [key, attr, testids, label] of [
            ['shopId','data-shop-id',['shop-id','shopId','header-shop-id','side-shop-id'],/(?:^|\n|\s)(?:当前)?店铺\s*(?:ID|编号)\s*(?:[:：]|\n)\s*(\d+)\b/gi],
            ['venderId','data-vender-id',['vender-id','venderId'],/(?:^|\n|\s)(?:当前)?(?:商家|商户)\s*(?:ID|编号)\s*(?:[:：]|\n)\s*(\d+)\b/gi]]) {
            const values = new Set(elems.map(el=>el.closest('['+attr+']')?.getAttribute(attr)).filter(v=>/^[0-9]+$/.test(v)));
            for (const el of elems) {
              const scope = el.closest('[class*="account"],[class*="shop-card"],[class*="shopCard"],[class*="shop-info"],[class*="shopInfo"],[class*="merchant"]') || el.parentElement;
              if (scope) {
                for (const node of scope.querySelectorAll('['+attr+'],'+testids.map(t=>'[data-testid="'+t+'"]').join(','))) {
                  if (!node.getClientRects().length || getComputedStyle(node).visibility !== 'visible') continue;
                  const raw = node.getAttribute(attr) || node.innerText || '';
                  const m = raw.trim().match(/(?:^|\D)(\d{4,20})$/);
                  if (m) values.add(m[1]);
                }
              }
            }
            for (const node of document.querySelectorAll('['+attr+']')) {
              if (!node.getClientRects().length || getComputedStyle(node).visibility !== 'visible' || node.closest('[hidden],[aria-hidden=true]')) continue;
              const v = (node.getAttribute(attr) || '').trim();
              if (/^[0-9]+$/.test(v)) values.add(v);
            }
            for (const match of text.matchAll(label)) values.add(match[1]);
            if (values.size > 1) return {ambiguous:true};
            if (values.size === 1) fields[key] = [...values][0];
          }
          return fields;
        }""".replace('SELECTORS',json.dumps(_SHOP_NODES)),identity['shopName'])
    except Exception:
        ids = {}
    if page.url != url or isinstance(ids,dict) and ids.get('ambiguous'):
        return {}
    if not isinstance(ids,dict):
        return identity
    return {**identity, **{k:v for k,v in ids.items() if k in ('shopId','venderId') and isinstance(v,str) and re.fullmatch('[0-9]+',v)}}


_OAUTH_HOSTS = ('passport.jd.com', 'open-oauth.jd.com')
_OAUTH_20033_RE = re.compile(r'(?:错误码|error_?code|errcode|code)\s*["\'：:=]*\s*20033(?!\d)', re.I)
_OAUTH_20033_TOKEN_RE = re.compile(r'(?<!\d)20033(?!\d)')
_OAUTH_BETA_WORDS = ('受邀', '公测', '白名单', '开白', '未授权该应用')
_OAUTH_PERMISSION_WORDS = ('未开白', '无权限', '未开通', '无访问权限', '未授权该应用', '不在白名单', '未在白名单', '非白名单', '受邀商家', '受邀公测', '没有权限', '无权访问')


def _oauth_permission_issue(text):
    if not isinstance(text, str) or not text.strip():
        return None
    if _OAUTH_20033_RE.search(text) or (_OAUTH_20033_TOKEN_RE.search(text) and any(w in text for w in _OAUTH_BETA_WORDS + ('权限', '授权'))):
        return '20033'
    if any(word in text for word in _OAUTH_PERMISSION_WORDS):
        return ''
    return None


class HostConnectionController:
    def __init__(self,state=None,shop_identity=None,*,workspace_key=None):
        self.shop_identity=shop_identity or {}
        home=Path(state or os.environ['HEIDENG_MERCHANT_HOME']).resolve()
        import hashlib
        identity_key=workspace_key or str(self.shop_identity.get('venderId') or self.shop_identity.get('shopName') or 'pending-shop')
        self.home=home;self.root=home/'browser-controller'/hashlib.sha256(identity_key.encode()).hexdigest()[:16]
        self.root.mkdir(parents=True,exist_ok=True)
        self._state_path=self.root/'session.json'
        self._state=None
        self._playwright=None;self.context=None;self.page=None;self.context_id=None;self.channel=None;self.profile=None;self.oauth_confirm_handled=False
        self.oauth_identity=None;self.channel_reason=''
        self._next_login_activation = 0

    def describe_contract(self):return _public(None)

    def _load(self):
        if self._state is not None:return self._state
        from .safety import read_json
        self._state=read_json(self._state_path,{})
        if self._state and set(self._state)!={'contextId','profileDir','browserChannel','shopIdentity'}:self._state=None
        return self._state

    def _prepare_profile(self,channel=None):
        if channel is not None and channel not in CHANNELS:
            raise ValueError('invalid-browser-channel')
        state=self._load()
        if channel and state and state.get('browserChannel') != channel:
            # Different Chromium products must not open each other's persistent profile.
            self.root=self.root/('channel-'+channel)
            self.root.mkdir(parents=True,exist_ok=True)
            self._state_path=self.root/'session.json'
            self._state=None
            state=self._load()
            if state and state.get('browserChannel') != channel:
                raise RuntimeError('recorded-browser-channel-mismatch')
        if state:
            if state.get('shopIdentity')!=self.shop_identity:raise RuntimeError('connection-profile-belongs-to-another-shop')
            self.context_id=state['contextId'];self.channel=state['browserChannel'];self.profile=Path(state['profileDir']);self.channel_reason='reused-shop-session'
        else:
            self.context_id='merchant-connection-'+uuid.uuid4().hex
            self.profile=self.home/'browser-profiles'/('connection-'+uuid.uuid4().hex[:12])
            self.channel=channel or self._default_channel()
            self.channel_reason='explicit-request' if channel else getattr(self,'_default_reason','system-default-https')
        from .safety import safe_join
        expected=self.home/'browser-profiles'
        if not self.profile.is_absolute() or self.profile == expected or not self.profile.is_relative_to(expected):
            raise RuntimeError('merchant-owned-profile-required')
        directory=safe_join(expected,self.profile.relative_to(expected).as_posix())
        try:
            directory.mkdir(parents=True,exist_ok=True)
        except PermissionError:
            raise BrowserStartError('browser_host_permission') from None
        return directory

    def _launch(self,channel=None,*,local_only=False):
        if self.context is not None:return
        prepare_isolated_browser_home()
        reused = bool(self._load())
        directory = self._prepare_profile(channel)
        try:
            from playwright.sync_api import sync_playwright
        except (ImportError, OSError):
            raise BrowserStartError('browser_python_dependency') from None
        try:
            self._playwright=sync_playwright().start()
        except Exception as error:
            raise BrowserStartError(startup_kind(error, 'driver')) from None
        def _open(chan):
            return self._playwright.chromium.launch_persistent_context(
                str(directory), channel=None if chan=='chromium' else chan,
                headless=False, no_viewport=True, accept_downloads=False, timeout=20000,
                offline=local_only, chromium_sandbox=True,
                args=['--no-first-run','--no-default-browser-check'])
        try:
            self.context = _open(self.channel)
        except Exception as error:
            kind = startup_kind(error, 'channel')
            fallback = {'chrome':'msedge','msedge':'chrome'}.get(self.channel) if (channel is None and not reused and kind == 'browser_channel_missing') else None
            if fallback:
                try:
                    self.context = _open(fallback)
                    self.channel = fallback
                    self.channel_reason = 'installed-browser-fallback'
                except Exception as fallback_error:
                    try:
                        self._playwright.stop()
                    finally:
                        self._playwright=None
                    raise BrowserStartError(startup_kind(fallback_error, 'channel')) from None
            else:
                try:
                    self._playwright.stop()
                finally:
                    self._playwright=None
                raise BrowserStartError(kind) from None
        self.context.set_default_timeout(15000)
        pages=[page for page in self.context.pages if not page.is_closed()]
        self.page=next((page for page in pages if _trusted_shop_page(page.url) or
                        urlsplit(page.url).hostname == 'aq.jd.com'), None)
        if self.page is None:
            self.page=next((page for page in pages if page.url == 'about:blank'), None) or self.context.new_page()
        self._save()

    def _default_channel(self):
        if os.name!='nt':
            self._default_reason='supported-browser-default'
            return 'chrome'
        # Ask the shell for the HTTPS handler, including ProgIds registered per installation.
        try:
            import ctypes
            from ctypes import wintypes
            query = ctypes.WinDLL('shlwapi').AssocQueryStringW
            query.argtypes = [wintypes.DWORD,wintypes.DWORD,wintypes.LPCWSTR,wintypes.LPCWSTR,
                              wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
            size = wintypes.DWORD(32768)
            output = ctypes.create_unicode_buffer(size.value)
            if query(0x1000,2,'https','open',output,ctypes.byref(size)) == 0:
                from ntpath import basename
                channel = {'chrome.exe':'chrome','msedge.exe':'msedge'}.get(basename(output.value).casefold())
                if channel:
                    return channel
        except (OSError, AttributeError):
            pass
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice') as key:
                handler = str(winreg.QueryValueEx(key,'ProgId')[0]).casefold()
                if 'msedge' in handler or 'microsoftedge' in handler:return 'msedge'
                if 'chrome' in handler:return 'chrome'
        except OSError:pass
        self._default_reason='supported-browser-default'
        return 'chrome'

    def _save(self):
        from .safety import atomic_json
        atomic_json(self._state_path,{'contextId':self.context_id,'profileDir':str(self.profile.resolve()),'browserChannel':self.channel,'shopIdentity':self.shop_identity})

    def _result(self,extra=None):
        result={'ok':True,'contextId':self.context_id,'owned':True,'isolated':True,'verifiedReuse':True,'profileDir':str(self.profile.resolve()),'browserChannel':self.channel,'browserSelectionReason':self.channel_reason}
        if extra:result.update(extra)
        return result

    def _open_login(self,action):
        reused = bool(self._load())
        self._launch(action.get('browserChannel'))
        url=self.page.url
        if reused and url=='about:blank':
            from playwright.sync_api import TimeoutError as PlaywrightTimeout
            try:
                self.page.goto(WORKSPACE_URL, wait_until='domcontentloaded', timeout=10000)
            except PlaywrightTimeout:
                pass
            url=self.page.url
        if url=='about:blank' or (not _trusted_shop_page(url) and urlsplit(url).hostname!='aq.jd.com'):
            self.page.goto(LOGIN_URL,wait_until='domcontentloaded')
        # Do not select QR/password/SMS on the merchant's behalf.
        self.activate_page()
        return self._result()

    def activate_page(self):
        self._next_login_activation = time.monotonic() + LOGIN_TAB_ACTIVATION_INTERVAL
        self.page.bring_to_front()

    def _observe(self):
        if self.context is None:
            state=self._load()
            if not state:return {'ok':False,'error':'context-not-opened'}
            self._launch()
        login = urlsplit(self.page.url)
        if (login.hostname == 'aq.jd.com' and login.path.startswith('/certified')
                and not self.page.is_closed()):
            # A cached page.url cannot observe the user's completed verification
            # until the synchronous driver has dispatched its navigation events.
            pump = getattr(self.page, 'wait_for_timeout', None)
            if callable(pump):
                from playwright.sync_api import Error as PlaywrightError
                try:
                    pump(1)
                except PlaywrightError:
                    pass
                login = urlsplit(self.page.url)
        now = time.monotonic()
        if (login.scheme == 'https' and login.hostname == 'passport.shop.jd.com'
                and not self.page.is_closed() and now >= self._next_login_activation):
            from playwright.sync_api import Error as PlaywrightError
            try:
                # Chromium may throttle the site's QR poll in a background tab. Reactivate
                # the original tab and pump redirects without waiting on its JavaScript.
                self.activate_page()
            except PlaywrightError:
                pass  # The tab may have closed or navigated during login.
        url=self.page.url if not self.page.is_closed() else ''
        host=(urlsplit(url).hostname or '').lower()
        # Do not replace the current pending OAuth page or local callback page with an unrelated workspace tab.
        if (not self.page.is_closed() and self.oauth_identity
                and (host in {'passport.jd.com', 'open-oauth.jd.com'}
                     or (host in ('127.0.0.1', 'localhost') and urlsplit(url).port == 9001))):
            return self._result({'loggedIn':True,'identity':self.oauth_identity,'challenge':''})
        pages=[] if getattr(self,'external_shop',False) is True else getattr(self.context,'pages',[])
        open_pages=[p for p in reversed(pages if isinstance(pages,(list,tuple)) else []) if not p.is_closed()]
        candidates=[p for p in (self.page,*(p for p in open_pages if p is not self.page)) if not p.is_closed()]
        for page in candidates:
            parsed=urlsplit(page.url)
            if not _trusted_shop_page(page.url) or parsed.hostname=='passport.shop.jd.com':continue
            identity=page_identity(page)
            if identity:
                self.page=page
                return self._result({'loggedIn':True,'identity':identity,'challenge':''})
        if self.page.is_closed() and open_pages:
            self.page=open_pages[0]
            url=self.page.url
            host=(urlsplit(url).hostname or '').lower()
        for page in candidates:
            parsed=urlsplit(page.url)
            if (parsed.hostname or '').lower()=='aq.jd.com' and parsed.path.startswith('/certified'):
                return self._result({'loggedIn':False,'identity':{},'challenge':'account-risk-blocked','requiresUserAction':'请在京东商城 App 完成账号安全验证，再回到当前页面继续。'})
        result={'loggedIn':False,'identity':{},'challenge':''}
        if not self.page.is_closed() and host=='shop.jd.com' and urlsplit(url).path.rstrip('/')=='/jdm/home':
            result['blocker']='workspace-identity-not-found'
            try:
                clipped=self.page.evaluate('''() => [...document.querySelectorAll(SELECTORS)].some(el=>{
                    const r=el.getBoundingClientRect();
                    return r.width>0 && r.height>0 && (r.x>=innerWidth || r.right<=0 || r.y>=innerHeight)
                })'''.replace('SELECTORS',json.dumps(_SHOP_NODES)))
                if clipped is True:result['blocker']='viewport-clipped'
            except Exception:pass
        return self._result(result)

    def check_workspace_after_login(self):
        """The merchant reported completing login. Reuse the existing page if it did not redirect."""
        if self.page is None:
            return
        if self.page.is_closed():
            observed=self._observe()
            if self.page is None or self.page.is_closed() or observed.get('loggedIn'):
                return observed
            current=urlsplit(self.page.url)
            if observed.get('challenge') and current.hostname != 'aq.jd.com':
                return observed
        else:
            observed=self._observe()
            current=urlsplit(self.page.url)
            if observed.get('loggedIn') or (observed.get('challenge') and current.hostname != 'aq.jd.com'):
                return observed
        if current.scheme!='https':return observed
        from playwright.sync_api import Error as PlaywrightError
        try:
            if current.hostname in ('passport.shop.jd.com', 'aq.jd.com'):
                self.page.goto(WORKSPACE_URL, wait_until='domcontentloaded', timeout=10000)
                if current.hostname == 'passport.shop.jd.com':
                    return observed  # The worker immediately reads the redirected page.
            elif current.hostname=='shop.jd.com' and current.path.rstrip('/')=='/jdm/home':
                self.page.reload(wait_until='domcontentloaded',timeout=6000)
            else:return observed
        except PlaywrightError:
            # A network change can race the redirect; subsequent polls only read the current pages.
            pass
        return self._observe()

    def _open_oauth(self,action):
        self._launch()
        url=action.get('url','');parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.hostname not in {'passport.jd.com','open-oauth.jd.com'}:raise ValueError('official-oauth-page-required')
        observation=self._observe()
        if observation.get('challenge'):return self._result({'challenge':observation['challenge']})
        if not observation.get('loggedIn'):return self._result({'ok':False,'error':'login_required'})
        self.oauth_identity=observation['identity'];self.oauth_confirm_handled=False
        self.page.goto(url,wait_until='domcontentloaded')
        return self._result()

    def check_oauth_block(self):
        if self.page is None or self.page.is_closed() is True:
            return {}
        parsed = urlsplit(self.page.url)
        if parsed.scheme != 'https' or parsed.hostname not in _OAUTH_HOSTS:
            return {}
        try:
            text = _page_text(self.page)
        except Exception:
            return {}
        code = _oauth_permission_issue(text)
        if code is None:
            return {}
        return {'oauthBlocked': 'permission', 'oauthErrorCode': code}

    def _confirm(self):
        self._launch()
        if self.oauth_confirm_handled:return self._result({'ok':False,'error':'confirmation_already_processed'})
        observation=self._observe()
        if observation.get('challenge'):return self._result({'challenge':observation['challenge']})
        self.page.bring_to_front()
        parsed=urlsplit(self.page.url)
        if parsed.hostname in ('127.0.0.1','localhost') and parsed.port == 9001:
            return self._result()
        if parsed.scheme == 'https' and parsed.hostname == 'passport.shop.jd.com':
            return self._result({'challenge':'请在当前京东授权页完成页面要求的操作'})
        if parsed.scheme != 'https' or parsed.hostname not in _OAUTH_HOSTS:
            return self._result({'ok':False,'error':'oauth_confirmation_page_required'})
        if parsed.hostname!='passport.jd.com' or not parsed.path.startswith('/oauth/'):
            return self._result({'challenge':'请在当前京东授权页完成页面要求的操作'})
        text=_page_text(self.page)
        perm_code = _oauth_permission_issue(text)
        if perm_code is not None:
            msg = ('授权页提示当前店铺未开白或无权限（错误码 20033，仅受邀公测商家可用），无需继续等待'
                   if perm_code == '20033'
                   else '授权页提示当前店铺未开白或无权限，请核对本店授权资格，无需继续等待')
            return self._result({'challenge':msg,'oauthBlocked':'permission','oauthErrorCode':perm_code})
        if any(word in text for word in ('新增权限','额外付费','购买服务','开通付费')):
            return self._result({'challenge':'请在当前京东授权页核对新增权限或费用'})
        button=self.page.get_by_role('button',name='登录',exact=True)
        if not button.count():button=self.page.get_by_text('登录',exact=True)
        if button.count() != 1 or not button.first.is_visible():
            return self._result({'challenge':'请在当前京东授权页确认授权'})
        for selector in ('input[type=checkbox]','input[name*=agree]'):
            box=self.page.locator(selector)
            if box.count() and not box.first.is_checked():box.first.check()
        if not button.first.is_enabled():
            return self._result({'challenge':'请在当前京东授权页确认授权'})
        button.first.click(timeout=15000);self.oauth_confirm_handled=True
        return self._result()

    def _close(self):
        if self.context is None and self._playwright is None:return {'ok':True}
        # This controller launched its own persistent browser. Graceful context closure
        # lets Chromium flush the merchant's session to its original profile.
        try:
            if self.context is not None:
                try:
                    self.context.close()
                except Exception as exc:
                    msg = (type(exc).__name__ + ' ' + str(exc)).lower()
                    if not ('closed' in msg and any(k in msg for k in ('target', 'page', 'context', 'browser'))):
                        raise
        finally:
            try:
                if self._playwright is not None:self._playwright.stop()
            finally:
                self.context=None;self._playwright=None
        return {'ok':True}

    def dispatch(self,request):
        action=request.get('action') or {};kind=action.get('kind')
        if kind=='open_login':return self._open_login(action)
        if kind=='observe':return self._observe()
        if kind=='open_oauth':return self._open_oauth(action)
        if kind=='confirm':return self._confirm()
        if kind=='close':return self._close()
        return {'ok':False,'error':'unsupported-action'}


def main(argv=None):
    argv=sys.argv[1:] if argv is None else argv
    if argv==['--describe-contract']:
        print(json.dumps(_public(None),ensure_ascii=False));return 0
    if argv in (['--help'],['-h']):
        print('usage: host_connection_controller.py [--describe-contract]  # JSON action request on stdin');return 0
    controller=HostConnectionController()
    with FileLock(controller.root/'action.lock'):
        try:
            raw=sys.stdin.read()
            if len(raw)>65536:raise ValueError('request-too-large')
            request=json.loads(raw)
            result=controller.dispatch(request)
        except BrowserStartError as error:
            result={'ok':False,'error':error.kind,'hint':error.hint}
        except Exception as error:
            # Never echo URLs, page bodies, browser responses or credentials.
            result={'ok':False,'error':'connection-controller-'+type(error).__name__}
    print(json.dumps(result,ensure_ascii=True));return 0

if __name__=='__main__':raise SystemExit(main())

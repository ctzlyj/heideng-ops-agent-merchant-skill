"""Browser login precedes official CLI OAuth; only verified identity is registered."""
import os
import secrets
import threading
import time

import shoplib as sl
from redaction import safe_text, safe_value


LOGIN_HINT = '已打开京麦登录页，请自行选择密码、短信或扫码登录；完成后自动衔接授权。'
ACTIVE = ('starting', 'waiting', 'verifying')


class BrowserAuthJob:
    def __init__(self, profile, shop_name, expect_vender_id='', *, browser=None, login_factory=None,
                 login_timeout=600, oauth_timeout=600, poll_interval=0.5, browser_config=None, connection_timeout=None):
        self.id = secrets.token_hex(8)
        self.requested_profile = profile
        # A file owned by this task cannot overwrite any existing profile, even after account mismatch.
        self.profile = profile[:24].rstrip('-') + '-' + self.id[:8]
        self.shop_name = shop_name
        self.expect_vender_id = str(expect_vender_id or '')
        self.browser = browser
        self.browser_config = browser_config if browser_config is not None else {'provider':'builtin','shopIdentity':{'shopName':shop_name,'venderId':str(expect_vender_id or '')}}
        self.confirmed_shop_name = self.browser_config.get('confirmedShopName')
        if self.confirmed_shop_name is not None and self.confirmed_shop_name != shop_name:
            raise ValueError('确认的店铺名称与当前目标不一致。')
        self.login_factory = login_factory
        self.login_timeout, self.oauth_timeout = login_timeout, oauth_timeout
        self.connection_timeout = connection_timeout
        self.connection_deadline = time.monotonic() + connection_timeout if connection_timeout is not None else None
        self._shutdown_requested = threading.Event()
        self.poll_interval = poll_interval
        self.status, self.stage, self.message = 'starting', 'checking_existing', '正在检查店铺连接。'
        self.identity, self.error, self.error_kind = None, '', ''
        self.desktop_shortcut = None
        self.web_identity = {}
        self.web_checked_at = None
        self.login = None
        self._proof_saved = False
        self.oauth_navigation_attempted = False
        self.started_at, self.finished_at = time.time(), None
        self._done, self._cancelled = threading.Event(), threading.Event()
        self._commit_lock = threading.RLock()
        self._resume_event = threading.Event()
        self._parked_for_resume = threading.Event()
        self._workspace_check_requested = threading.Event()
        self._workspace_check_handled = False
        self._workspace_checked = threading.Event()
        self.substage=''
        self._last_workspace_signal=0
        self._worker_thread = None
        self._cleanup_failed = False
        self.cleanup_issues = []

    def to_dict(self):
        data = {'id': self.id, 'profile': self.profile, 'shopName': self.shop_name,
                'expectVenderId': self.expect_vender_id, 'status': self.status,
                'stage': self.stage, 'message': self.message, 'identity': self.identity,
                'provider': self.browser_config.get('provider','host'), 'substage':self.substage,
                'desktopShortcut': self.desktop_shortcut,
                'browserProfileDir': str(getattr(self.browser, 'profile_directory', '') or ''),
                'error': self.error, 'errorKind': self.error_kind,
                'browserChannel': getattr(self.browser, 'profile_channel', '') or '',
                'browserSelectionReason': getattr(self.browser, 'profile_channel_reason', '') or '',
                'budgetRemainingSeconds': max(0, int(self.connection_deadline-time.monotonic())) if self.connection_deadline is not None else None,
                'startedAt': int(self.started_at * 1000),
                'finishedAt': int(self.finished_at * 1000) if self.finished_at else None}
        if self.cleanup_issues:
            data['cleanupIssues'] = list(self.cleanup_issues)
        return safe_value(data)

    def start(self):
        if self._worker_thread and self._worker_thread.is_alive():
            self._resume_event.set()
            return
        self._worker_thread = threading.Thread(target=self._worker, daemon=True, name='jingmai-browser-login')
        self._worker_thread.start()

    def _worker(self):
        try:
            while not self._cancelled.is_set() and not self._shutdown_requested.is_set() and self.status != 'success':
                with sl.cli_deadline(self.connection_deadline):
                    self.run()
                if self.status == 'success' or self.stage == 'deferred':
                    break
                self._parked_for_resume.set()
                try:
                    self._resume_event.wait()
                    self._resume_event.clear()
                finally:
                    self._parked_for_resume.clear()
        finally:
            if self._shutdown_requested.is_set() and not self._cancelled.is_set() and self.status != 'success':
                try:self._settle_shutdown()
                except Exception as exc:
                    self._cleanup_failed=True
                    self.cleanup_issues.append('shutdown_settle:' + type(exc).__name__)
            if self.browser and (self.status == 'success' or self._cancelled.is_set() or self._shutdown_requested.is_set()):
                try:
                    self.browser.close()
                except Exception as exc:
                    self._cleanup_failed=True
                    self.cleanup_issues.append('browser_close:' + type(exc).__name__)

    def phase_deadline(self, duration):
        deadline=time.monotonic()+duration
        return min(deadline, self.connection_deadline) if self.connection_deadline is not None else deadline

    def _settle_shutdown(self):
        # The original callback may have committed credentials. Reconcile before any future OAuth.
        if self.status in ('mismatch','cancelled'):
            proc = getattr(self.login, 'proc', None)
            if proc and proc.poll() is None:
                self.login.cancel()
            return
        if self.login is not None:
            if self.status == 'failed' and self.error_kind == 'permission' and not getattr(self.login, 'native_receipt_seen', False):
                return
            proc = getattr(self.login, 'proc', None)
            if proc and proc.poll() is None:
                self.login.cancel()
            if (self.login.status == 'failed' and getattr(self.login, 'native_receipt_seen', False) is True
                    and self.login.error_kind in ('native_receipt_pending', 'local_cli_timeout')):
                # This attempt already has a completion receipt and a failed attestation. Let the
                # next explicit read reconcile it; repeating status here can prompt the user again.
                self._finish('failed', 'paused', self.login.message, 'native_receipt_pending')
                return
            try:
                with sl.cli_deadline(self.connection_deadline):
                    self._verify_and_commit()
                return
            except sl.VerifyError as exc:
                if (getattr(self.login, 'native_receipt_seen', False) is True
                        or getattr(self.login, 'error_kind', '') == 'native_receipt_pending' or exc.kind == 'native_receipt_pending'):
                    message = self.login.message if self.login.error_kind in ('native_receipt_pending', 'local_cli_timeout') else exc.message
                    self._finish('failed','paused',message,'native_receipt_pending')
                elif getattr(self.login, 'error_kind', '') == 'callback_unknown':
                    self._finish('failed', 'paused', self.login.message, 'callback_unknown')
                elif self.oauth_navigation_attempted:
                    self._finish('failed','paused','连接已暂停，授权结果须核对原Profile；没有持续后台执行。','callback_unknown')
                elif self.status != 'failed':
                    self._finish('failed','paused','尚未打开授权页，可沿用原店铺会话继续。','oauth_not_opened')
        elif self.status not in ('failed','mismatch','cancelled'):
            self._finish('failed','paused','连接等待已结束，商家专用Profile已保留；没有持续后台执行。','login_timeout')

    def shutdown(self, timeout=180):
        """Stop only owned work, settle callback, and join before its service can close."""
        end = time.monotonic() + timeout
        self._shutdown_requested.set();self._resume_event.set()
        interrupt=getattr(self.browser,'cancel_wait',None)
        if callable(interrupt):interrupt()
        thread=self._worker_thread
        if thread is not None:thread.join(timeout=timeout)
        if thread is not None and thread.is_alive() and 'worker_alive' not in self.cleanup_issues:
            self.cleanup_issues.append('worker_alive')
        complete = (thread is None or not thread.is_alive()) and not self._cleanup_failed
        monitor = getattr(self.login, '_monitor_thread', None)
        if isinstance(monitor, threading.Thread):
            monitor.join(timeout=max(0, end-time.monotonic()))
            if monitor.is_alive() and 'monitor_alive' not in self.cleanup_issues:
                self.cleanup_issues.append('monitor_alive')
            complete = complete and not monitor.is_alive()
        if (complete and self._proof_saved and thread is not None and self.status in ('failed','cancelled')
                and self.login is None and not self.oauth_navigation_attempted):
            try:
                sl.record_pre_oauth_closure(self.profile, self.id, self.error_kind or self.status)
            except (OSError, sl.VerifyError):
                # Cleanup is complete. Without a durable receipt this candidate will remain ambiguous.
                pass
        return complete

    def _stage(self, stage, message, status='waiting'):
        self.stage, self.message, self.status, self.substage = stage, message, status, ''

    def _fail_oauth_permission(self, error_code=''):
        if getattr(self.login, 'native_receipt_seen', False) or getattr(self.login, 'status', '') in ('verifying', 'success'):
            return False
        if self.login is not None:
            self.login.cancel()
        if str(error_code) == '20033':
            msg = '授权页返回平台错误码 20033：当前店铺未在京麦 CLI 受邀公测白名单内（非本机客户端故障）。' + sl.permission_hint()
        else:
            msg = '授权页提示当前店铺未开白或无访问权限（非本机客户端故障）。' + sl.permission_hint()
        self._finish('failed', 'waiting_oauth', msg, 'permission')
        return True

    def _finish(self, status, stage, message, kind=''):
        with self._commit_lock:
            if self._cancelled.is_set() and status != 'cancelled':
                return
            self.status, self.stage = status, stage
            self.message = safe_text(message)
            self.error = self.message if status in ('failed', 'mismatch') else ''
            self.error_kind = kind
            self.finished_at = time.time()
            self._done.set()

    def _matches(self, identity):
        if not isinstance(identity, dict):
            return False
        vid, name = str(identity.get('venderId') or ''), identity.get('shopName') or ''
        if not vid.isdigit() or not name:
            return False
        if self.confirmed_shop_name and name != self.confirmed_shop_name:
            return False
        if self.expect_vender_id:
            if vid != self.expect_vender_id:
                return False
        return not self.shop_name or sl.name_matches(self.shop_name, [name])

    def _browser_matches(self, identity):
        """Browser evidence starts OAuth only; official verification remains the final gate."""
        if not isinstance(identity, dict):
            return False
        vid, name = str(identity.get('venderId') or ''), identity.get('shopName') or ''
        if self.confirmed_shop_name and name != self.confirmed_shop_name:
            return False
        if vid and not vid.isdigit():
            return False
        if self.expect_vender_id and vid and vid != self.expect_vender_id:
            return False
        if self.shop_name and name and not sl.name_matches(self.shop_name, [name]):
            return False
        return bool((self.shop_name and name) or (self.expect_vender_id and (vid or name)))

    def request_workspace_check(self):
        from pop_connection import signal_workspace_check
        if self.browser_config.get('provider')!='builtin':return False
        if time.monotonic()-self._last_workspace_signal>=3:
            self._workspace_check_handled=False
            self._workspace_checked.clear()
            self._last_workspace_signal=time.monotonic()
        return signal_workspace_check(self)

    def _verify_and_commit(self):
        self._stage('verifying_cli', '正在实时核验这家店的 CLI 连接。', 'verifying')
        try:sl.require_auth_slot(self.profile,required=True,job_id=self.id)
        except sl.VerifyError as exc:
            if exc.kind in ('native_receipt_pending', 'local_cli_timeout'):
                raise
            from server import recover_owned_auth_slot
            recover_owned_auth_slot(self.profile,self.id)
            sl.require_auth_slot(self.profile,required=True,job_id=self.id)
        identity = sl.verify_profile(self.profile)
        if (not self._matches(identity) or
                self.browser_config.get('existingBrowserDir') and
                (not identity.get('shopId') or sl.norm(identity['shopName'])!=sl.norm(self.web_identity.get('shopName') or '')
                 or self.web_identity.get('shopId') and str(self.web_identity['shopId'])!=str(identity['shopId']))):
            sl.mark_auth_rejected(self.profile)
            self.identity = identity
            self._finish('mismatch', 'mismatch', '授权后店铺身份与目标不一致，未登记。', 'mismatch')
            return
        with self._commit_lock:
            if self._cancelled.is_set():
                return
            from heideng_merchant.mature_runtime import merchant_profile_directory
            directory=merchant_profile_directory(getattr(self.browser,'profile_directory',None))
            metadata={'browserProfileDir':str(directory)} if directory else None
            channel=getattr(self.browser,'profile_channel',None)
            if metadata and channel in ('chrome','msedge','chromium'):metadata['browserChannel']=channel
            if metadata and metadata.get('browserChannel') and self.web_identity.get('shopName') == identity.get('shopName'):
                from heideng_merchant.shop_workspace import MARKER, compare_page, verification
                from heideng_merchant.mature_runtime import unique_browser_directory
                from heideng_merchant.safety import atomic_json, safe_join
                match = compare_page(self.web_identity,identity)
                if match != 'mismatch' and unique_browser_directory(sl.load_registry()['profiles'],directory,identity):
                    record = verification(self.profile,identity,directory,channel,
                                          'workspace-page' if match == 'verified' else 'oauth-task-profile')
                    if self.web_checked_at:
                        record['checkedAt'] = self.web_checked_at
                    try:
                        atomic_json(safe_join(directory,MARKER),record)
                        metadata['browserVerification'] = record
                    except (OSError, ValueError, RuntimeError):
                        pass  # CLI verification remains usable, the web binding still needs a new observation.
            sl.update_registry(self.profile, identity, extra=metadata)
            if not self.browser_config.get('existingBrowserDir'):
                self.desktop_shortcut = sl.ensure_desktop_shortcut(self.profile, identity)
            self.identity = identity
            self._finish('success', 'ready', '已连接：' + identity['shopName'])

    def run(self):
        self._parked_for_resume.clear()
        self._proof_saved = False
        if os.environ.get('HEIDENG_BACKGROUND') == '1' or os.environ.get('JINGMAI_LINKER_BACKGROUND') == '1':
            self._finish('failed', 'deferred', '后台任务不发起扫码或授权。', 'background')
            return
        try:
            if self.browser is None:
                from browser_adapters import create_browser
                self.browser = create_browser(self.browser_config)
            builtin = self.browser_config.get('provider') == 'builtin'
            prepare = getattr(self.browser, 'prepare_launch', None)
            if self.browser_config.get('provider') in ('builtin', 'playwright') and callable(prepare):
                self._stage('checking_browser_runtime', '正在检查本机浏览器通道和商家专用资料。')
                prepare()
            self._proof_saved = sl.mark_auth_pending(self.profile, self.id, self.expect_vender_id, self.shop_name,
                                                     exact_shop_name=bool(self.confirmed_shop_name)) is True
            self._stage('waiting_browser', '正在打开商家专用京麦登录页，请保持当前命令运行，不要手工发起OAuth。' if builtin else '正在等待当前 Agent 接管任务浏览器，尚未打开扫码页面。')
            self.browser.open_login(self.shop_name or self.expect_vender_id)
            self._stage('waiting_login', LOGIN_HINT)
            deadline = self.phase_deadline(self.login_timeout)
            identity = None
            while not self._cancelled.is_set() and not self._shutdown_requested.is_set() and time.monotonic() < deadline:
                try:
                    from pop_connection import observe_workspace
                    observation = observe_workspace(self)
                    if not isinstance(observation,dict) or type(observation.get('loggedIn')) is not bool:
                        self.substage=('host-browser-null-observe' if observation is None and
                                       self.browser_config.get('provider')=='host' else 'internal-adapter-error')
                        self._finish('failed',self.stage,'浏览器适配器未返回有效观察数据。','internal-adapter-error')
                        return
                    self.substage=observation.get('blocker','')
                    if self.substage in ('workspace-identity-not-found','viewport-clipped'):
                        self.message='已进入京麦工作台，但尚未识别唯一店铺名称。请展开当前店铺卡片后沿原任务复查。'
                except Exception as exc:
                    # Login redirects can destroy an evaluation context. Repeat
                    # only the read, bounded by the independent scan deadline.
                    if getattr(exc, 'kind', '') not in ('browser_error','action_pending'):
                        raise
                    self._cancelled.wait(self.poll_interval)
                    continue
                if observation.get('challenge'):
                    self.substage = safe_text(observation['challenge'])
                    self.message = ('请在京东商城 App 完成账号安全验证，再回到本页面继续；不会重复发起授权。' if observation['challenge']=='account-risk-blocked' else '请在京麦页面完成：' + safe_text(observation['challenge']))
                    if self._workspace_check_handled:self._workspace_checked.set()
                    self._cancelled.wait(self.poll_interval)
                    continue
                if self._workspace_check_handled:self._workspace_checked.set()
                if observation.get('loggedIn'):
                    identity = observation.get('identity') or {}
                    self.web_identity = identity
                    self.web_checked_at = int(time.time())
                    self._stage('checking_browser_identity', '正在核对网页登录的店铺。')
                    if (not self._browser_matches(identity) or self.browser_config.get('existingBrowserDir')
                            and (not identity.get('shopName') or
                                 (self.shop_name and sl.norm(self.shop_name)!=sl.norm(identity['shopName'])) or
                                 (not self.shop_name and str(identity.get('venderId') or '')!=self.expect_vender_id))):
                        sl.mark_auth_rejected(self.profile)
                        self.identity = identity
                        self._finish('mismatch', 'mismatch', '网页登录的店铺与目标不一致，请选择目标店铺。', 'mismatch')
                        return
                    break
                self._cancelled.wait(self.poll_interval)
            if self._cancelled.is_set() or self._shutdown_requested.is_set():
                return
            if not identity:
                self._stage('waiting_login', '登录尚未完成，页面已保留。请继续登录，或由宿主用 --resume 恢复原任务。')
                self._parked_for_resume.set()
                return
            self.expect_vender_id = str(identity.get('venderId') or self.expect_vender_id)
            self.shop_name = identity.get('shopName') or self.shop_name
            if self.login_factory is None:
                from server import LoginJob
                self.login_factory = LoginJob
            if self.connection_deadline is not None and time.monotonic() >= self.connection_deadline:
                self._stage('waiting_login','本次连接预算已结束，等待命令收尾；不再发起OAuth。')
                self._parked_for_resume.set()
                return
            self._stage('waiting_oauth', '网页登录已确认，正在自动连接官方 CLI。')
            self.login = self.login_factory(self.profile, self.shop_name, self.expect_vender_id,
                                            force=False, defer_registry=True, timeout=max(1,int(self.phase_deadline(self.oauth_timeout)-time.monotonic())))
            self.login.require_exact_shop_name = bool(self.confirmed_shop_name)
            self.login.proof_job_id=self.id
            self.login.start()
            if self._cancelled.is_set() or self._shutdown_requested.is_set():
                self.login.cancel()
                return
            if self.login.status in ('failed', 'mismatch', 'cancelled'):
                self._finish(self.login.status, self.login.status, self.login.message, self.login.error_kind)
                return
            if self.login.url:
                self.oauth_navigation_attempted = True
                self.browser.open_oauth(self.login.url)
                self.login.url = ''  # navigation consumed; no persistent URL receipt
                try:
                    response = self.browser.confirm() or {}
                except Exception as exc:
                    if getattr(exc, 'kind', '') == 'permission':
                        if self._fail_oauth_permission():
                            return
                    if getattr(exc, 'kind', '') not in ('challenge', 'confirmation_unconfigured'):
                        raise
                    response = {'challenge': '平台要求本人确认，请在当前授权页面完成'}
                if response.get('oauthBlocked') == 'permission':
                    if self._fail_oauth_permission(response.get('oauthErrorCode', '')):
                        return
                if response.get('challenge'):
                    check_oauth = getattr(self.browser, 'check_oauth_block', None)
                    if callable(check_oauth):
                        try:
                            blocked = check_oauth()
                        except Exception:
                            blocked = None
                        if isinstance(blocked, dict) and blocked.get('oauthBlocked') == 'permission':
                            if self._fail_oauth_permission(blocked.get('oauthErrorCode', '')):
                                return
                    self._stage('waiting_oauth_confirmation', '请在授权页面完成：' + safe_text(response['challenge']))
            deadline = self.phase_deadline(self.oauth_timeout)
            check_oauth = getattr(self.browser, 'check_oauth_block', None)
            next_oauth_check = time.monotonic() + 1.0
            while not self._cancelled.is_set() and not self._shutdown_requested.is_set() and time.monotonic() < deadline:
                if self.login._done.wait(self.poll_interval):
                    break
                now = time.monotonic()
                if callable(check_oauth) and now >= next_oauth_check:
                    next_oauth_check = now + 1.0
                    try:
                        blocked = check_oauth()
                    except Exception:
                        blocked = None
                    if isinstance(blocked, dict) and blocked.get('oauthBlocked') == 'permission':
                        if self._fail_oauth_permission(blocked.get('oauthErrorCode', '')):
                            return
            if self._cancelled.is_set() or self._shutdown_requested.is_set():
                return
            if self.login.status == 'success':
                self._verify_and_commit()
            elif self.login.status == 'mismatch':
                self.identity = self.login.identity
                self._finish('mismatch', 'mismatch', self.login.message, 'mismatch')
            elif self.login.status == 'failed' and self.login.error_kind not in ('timeout', 'auth_failed'):
                stage = 'waiting_oauth' if self.login.error_kind == 'permission' and not getattr(self.login, 'native_receipt_seen', False) else 'verifying_cli'
                self._finish('failed', stage, self.login.message, self.login.error_kind)
            else:
                # A lost callback may already have stored credentials. Reconcile before any retry.
                try:
                    self._verify_and_commit()
                except sl.VerifyError as exc:
                    proc = getattr(self.login, 'proc', None)
                    if proc and proc.poll() is None:
                        self.login.cancel()
                    self._finish('failed', 'waiting_oauth', '授权结果尚未确认，已保留页面；先核验本任务 Profile。', 'callback_unknown')
        except sl.VerifyError as exc:
            self._finish('failed', 'verifying_cli', exc.message, exc.kind)
        except Exception as exc:
            kind = getattr(exc, 'kind', '') or ('internal-adapter-error' if isinstance(exc,(AttributeError,TypeError,KeyError))
                                                else 'port_busy' if '9001' in str(exc) else 'browser_error')
            if kind=='internal-adapter-error':self.substage=kind
            hint = getattr(exc, 'hint', '') or '本次连接尚未完成，请按当前阶段继续；其它店铺未注销。'
            self._finish('failed', self.stage, hint, kind)

    def cancel(self):
        with self._commit_lock:
            if self.status == 'success':
                return
            self._cancelled.set()
            self._resume_event.set()
            if self.login:
                self.login.cancel()
            interrupt = getattr(self.browser, 'cancel_wait', None)
            if interrupt:
                interrupt()
            self._finish('cancelled', 'cancelled', '已取消本次连接。')

    def resume(self):
        if self.status == 'waiting':
            worker_alive = bool(self._worker_thread and self._worker_thread.is_alive())
            if self.login is not None or (worker_alive and not self._parked_for_resume.is_set()):
                return
        elif self.status not in ('failed', 'mismatch'):
            return
        if self.status == 'mismatch' and self.login is None:
            # The previous browser identity was rejected before any CLI action.
            # Keep its quarantined record, give this explicit retry a fresh file.
            self.profile = self.requested_profile[:24].rstrip('-') + '-' + secrets.token_hex(4)
        # Retrying OAuth needs a new LoginJob (official CLI generates a new state).
        if self.login:
            if getattr(self.login, 'error_kind', '') == 'credential_isolation':
                return
            try:
                self._verify_and_commit()
                self._resume_event.set()  # Let the original worker close only its resources.
                return
            except sl.VerifyError as exc:
                if (exc.kind in ('credential_isolation', 'native_receipt_pending')
                        or getattr(self.login, 'error_kind', '') == 'native_receipt_pending'
                        or getattr(self.login, 'native_receipt_seen', False) is True
                        or self.error_kind == 'callback_unknown'):
                    self._finish('failed', 'verifying_cli', exc.message, exc.kind)
                    return
                proc = getattr(self.login, 'proc', None)
                if proc and proc.poll() is None:
                    self.login.cancel()
        self._done.clear()
        self._shutdown_requested.clear()
        if getattr(self.browser, '_closed', False):self.browser=None
        if self.connection_timeout is not None:self.connection_deadline=time.monotonic()+self.connection_timeout
        self.finished_at = None
        self.start()

    def browser_action(self):
        method = getattr(self.browser, 'next_action', None)
        return method() if method else None

    def browser_report(self, action_id, result):
        if self._cancelled.is_set():
            current = self.browser_action() or {}
            if current.get('kind') != 'close' or current.get('id') != action_id:
                raise ValueError('This task is cancelled')
        return self.browser.report(action_id, result)

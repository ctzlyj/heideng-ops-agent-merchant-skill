"""Open one task page inside the workspace registered to the current merchant shop."""
from contextlib import ExitStack, contextmanager, suppress
from hashlib import sha256
import re
from time import monotonic

from .host_connection_controller import WORKSPACE_URL, page_identity, prepare_isolated_browser_home
from .mature_runtime import registered_browser_profile
from .safety import SafetyError, read_json, safe_join
from .shop_workspace import compare_page, legacy_candidate, recorded_workspace, store_fields
from .state import FileLock, merchant_home
from .workbench_ui import TOOLBOX, WorkbenchUnavailable, official_workbench


def _target_url(args, purpose):
    if purpose == 'series-management':
        return TOOLBOX
    if purpose == 'product-edit':
        apply_id = str(getattr(args, 'apply_id', ''))
        category = str(getattr(args, 'category_id', ''))
        if re.fullmatch(r'[1-9][0-9]*', apply_id) and re.fullmatch(r'[1-9][0-9]*', category):
            url = (f'https://wares-jdm.jd.com/popPublish/?categoryId={category}'
                   f'&productId={apply_id}&isPopApply=1&publishPageType=4')
            if getattr(args, 'expected_editor_url', None) == url:
                return url
    raise WorkbenchUnavailable('缺少本次官方系列管理页或已核实的草稿编辑地址')


def _binding(shop):
    root = merchant_home()
    profile = shop.get('profile')
    identity = store_fields(shop)
    if not profile or not all(identity.values()):
        raise WorkbenchUnavailable('请先核对本次官方 Profile、店名、店铺编号和商家编号')
    registry = read_json(safe_join(root, 'linker/shops.json'), {})
    profiles = registry.get('profiles') if isinstance(registry, dict) else None
    entry = profiles.get(profile) if isinstance(profiles, dict) else None
    if not isinstance(entry, dict):
        raise WorkbenchUnavailable('本安装没有与本次店铺匹配的工作台登记')
    directory = registered_browser_profile(profile, identity)
    recorded = recorded_workspace(entry, profile, identity, directory, allow_candidate=True)
    legacy = (not entry.get('browserVerification') and
              legacy_candidate(root, profiles, identity, entry, directory))
    if not directory or (not recorded and not legacy):
        raise WorkbenchUnavailable('缺少该店已登记的专用工作台，请沿该店原连接任务核实工作台身份后继续')
    return root, directory, entry['browserChannel'], identity


def _owned_debug_address(directory):
    """A live port alone cannot identify Chromium. Use only this profile's browser-specific socket."""
    path = safe_join(directory, 'DevToolsActivePort')
    if not path.is_file() or path.stat().st_size > 256:
        return None
    try:
        lines = path.read_text(encoding='ascii').splitlines()
    except (OSError, UnicodeError):
        return None
    if (len(lines) != 2 or not re.fullmatch(r'[0-9]{1,5}', lines[0])
            or not 0 < int(lines[0]) < 65536
            or not re.fullmatch(r'/devtools/browser/(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})', lines[1], re.I)):
        return None
    return 'ws://127.0.0.1:' + lines[0] + lines[1]


@contextmanager
def _owned_context(directory, channel):
    try:
        from playwright.sync_api import Error, sync_playwright
    except (ImportError, OSError) as exc:
        raise WorkbenchUnavailable('京麦工作台缺少本安装的 Playwright 运行环境，请从原安装恢复浏览器依赖后续办') from exc
    prepare_isolated_browser_home()
    with ExitStack() as resources:
        try:
            pw = resources.enter_context(sync_playwright())
        except (Error, OSError) as exc:
            raise WorkbenchUnavailable('本安装的 Playwright 驱动未启动，请沿本店连接任务修复浏览器运行环境') from exc
        address = _owned_debug_address(directory)
        if address:
            try:
                attached = pw.chromium.connect_over_cdp(address, timeout=6000)
            except Error:
                # A stopped Chromium can leave its port file. Chromium's profile lock still protects a live session.
                attached = None
            if attached is not None:
                if len(attached.contexts) != 1:
                    raise WorkbenchUnavailable('已登记工作台的浏览器上下文不唯一，请沿原专用任务继续')
                yield attached.contexts[0]
                return
        try:
            context = pw.chromium.launch_persistent_context(
                str(directory), channel=None if channel == 'chromium' else channel,
                headless=False, accept_downloads=False, chromium_sandbox=True,
                args=['--no-first-run', '--no-default-browser-check', '--start-minimized'], timeout=20000)
        except Error as exc:
            raise WorkbenchUnavailable('本店专用工作台当前不可用或正被占用，请沿该店原连接继续') from exc
        try:
            yield context
        finally:
            with suppress(Error):
                context.close()


def _verify_workspace(page, identity):
    page.goto(WORKSPACE_URL, wait_until='domcontentloaded', timeout=20000)
    deadline = monotonic() + 12
    while True:
        status = compare_page(page_identity(page), identity)
        if status == 'verified':
            return
        if status == 'mismatch':
            raise WorkbenchUnavailable('当前京麦工作台显示的店铺与本次官方核店结果不符')
        if monotonic() >= deadline:
            raise WorkbenchUnavailable('本店工作台尚未显示可核实的店名及店铺编号，请沿原工作台续办')
        page.wait_for_timeout(300)


@contextmanager
def authorized_workbench_page(args, shop, purpose):
    """Open and close our own tab. Preserve existing tabs, the browser binding and any active merchant session."""
    if getattr(args, 'endpoint', None):
        raise WorkbenchUnavailable('商家工作台使用已登记的本店浏览器，请沿原 Profile 续办')
    if getattr(args, 'profile', None) and args.profile != shop.get('profile'):
        raise WorkbenchUnavailable('本次 Profile 与已核店铺不符')
    target_url = _target_url(args, purpose)
    root, directory, channel, identity = _binding(shop)
    token = sha256(str(directory.resolve()).encode('utf-8')).hexdigest()
    lock = FileLock(safe_join(root, f'browser-locks/{token}.lock'), timeout=10)
    with ExitStack() as resources:
        try:
            resources.enter_context(lock)
        except (SafetyError, TimeoutError) as exc:
            raise WorkbenchUnavailable('本店工作台有在途任务，请待其结束后继续') from exc
        with _owned_context(directory, channel) as context:
            page = context.new_page()
            try:
                try:
                    _verify_workspace(page, identity)
                    page.goto(target_url, wait_until='domcontentloaded', timeout=20000)
                    if not official_workbench(page.url):
                        raise WorkbenchUnavailable('业务页尚未到达已核店铺的官方京麦工作台')
                except WorkbenchUnavailable:
                    raise
                except Exception as exc:
                    raise WorkbenchUnavailable('未能在已核店铺的工作台打开本次官方页面') from exc
                yield page
            finally:
                with suppress(Exception):
                    page.close()

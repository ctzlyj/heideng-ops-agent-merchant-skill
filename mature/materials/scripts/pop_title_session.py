"""One task-owned browser session for the original short-title import and its receipts."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.parse import urlsplit


_active = ContextVar('short_title_session', default=None)


class BrowserWait(RuntimeError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def check_dedicated_directory(directory):
    """Never claim a browser's ordinary work profile, including its child profile directories."""
    path = Path(directory).expanduser().resolve()
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData/Local')
    library = Path.home()/'Library/Application Support'
    xdg = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')
    defaults = (local/'Google/Chrome/User Data', local/'Microsoft/Edge/User Data', local/'Chromium/User Data',
                library/'Google/Chrome', library/'Microsoft Edge', library/'Chromium',
                xdg/'google-chrome', xdg/'microsoft-edge', xdg/'chromium')
    if any(path.is_relative_to(root.resolve()) for root in defaults):
        raise BrowserWait('work-profile', '请选择连接器登记的本店专用浏览器目录；保留当前工作浏览器。')
    return path


class TitleSession:
    def __init__(self, profile, name, shop_id, marker, stack):
        self.profile = profile
        self.identity = (name, str(shop_id))
        self.marker = Path(marker) if marker else None
        self.stack = stack
        self.browser = self.page = self.evidence = self.runtime = None
        self.action = None

    def playwright(self, adapter):
        if self.runtime is None:
            from pop_title_io import FileLock
            # Independent imports competing for the same owned profile see the running owner
            # before either opens Chrome. Ordinary user profiles are never lock targets.
            digest = sha256(os.path.normcase(str(self.profile)).encode()).hexdigest()
            lock = Path(tempfile.gettempdir())/'heideng-pop-title-locks'/(digest+'.lock')
            try:
                self.stack.enter_context(FileLock(lock, timeout=0))
            except TimeoutError:
                raise BrowserWait('browser-session-in-use', '本店专用窗口已有导入任务；请沿原任务等待或核对回执。') from None
            self.runtime = self.stack.enter_context(adapter._playwright()())
        return self.runtime

    def use(self, adapter, playwright):
        if self.browser is None:
            try:
                self.browser = adapter._open(playwright, str(self.profile), interactive=True)
            except Exception as exc:
                if any(s in str(exc).casefold() for s in ('processsingleton','profile is in use','user data directory is already in use')):
                    raise BrowserWait('browser-profile-in-use', '本店专用目录正在使用；请沿占用它的原任务继续。') from None
                raise
            self.stack.callback(self.browser.close)
            self.page = self.browser.pages[0] if self.browser.pages else self.browser.new_page()
            self.evidence = adapter._observe_identity(self.page, *self.identity)
        return self.page, self.evidence

    def note(self, status, message):
        if self.action == status:
            return
        self.action = status
        receipt = {'status': status, 'shopId': self.identity[1], 'nextAction': message}
        if self.marker:
            from pop_safety import atomic_json
            atomic_json(self.marker, receipt)
        print(json.dumps(receipt, ensure_ascii=False), file=sys.stderr, flush=True)


@contextmanager
def title_session(profile_dir, name, shop_id, marker=None):
    path = check_dedicated_directory(profile_dir)
    current = _active.get()
    if current is not None:
        if current.profile != path or current.identity != (name, str(shop_id)):
            raise BrowserWait('browser-binding-conflict', '待办的店铺或专用目录已变化，请核对原任务。')
        yield current
        return
    with ExitStack() as stack:
        current = TitleSession(path, name, shop_id, marker, stack)
        token = _active.set(current)
        try:
            yield current
        finally:
            try:
                if current.action in ('awaiting-shop-browser-login','awaiting-browser-evidence'):
                    current.note('browser-session-ended', '原导入进程已结束。保留原表和原导入记录，继续时先核对这些回执。')
            finally:
                _active.reset(token)


def current_session():
    return _active.get()


def login_page(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and not parsed.username and not parsed.password and parsed.port in (None,443)
                and parsed.hostname == 'passport.shop.jd.com' and parsed.path.startswith('/login/'))
    except (ValueError, TypeError):
        return False


def navigate_and_verify(adapter, page, evidence, wait_ms):
    """A login redirect keeps the same page; a landing page is never identity proof."""
    current = current_session()
    page.goto(adapter.WARE_LIST_URL, wait_until='domcontentloaded', timeout=90000)
    deadline = time.monotonic() + max(0, wait_ms)/1000
    waiting = False
    returned_to_products = False
    while True:
        if adapter._has_shop_identity(page,evidence):
            if waiting and current:
                current.note('browser-identity-verified', '已核对目标店铺，继续原短标题表。')
            return
        if evidence.get('conflict'):
            raise BrowserWait('browser-shop-mismatch', '当前网页身份与目标店铺不符。本批未继续提交，请核对目标店铺。')
        if page.is_closed():
            raise BrowserWait('browser-window-closed', '专用窗口已关闭，保留原表和导入回执。')
        if login_page(page.url):
            if not current:
                raise BrowserWait('browser-login-required', '请通过原短标题导入任务打开本店专用登录窗口。')
            if not waiting:
                waiting = True
                current.note('awaiting-shop-browser-login', '请在当前专用窗口完成本人登录，保持窗口开启；本任务会自动继续原表。')
                page.bring_to_front()
            # Let the person complete the platform interaction at their own pace.
            deadline = time.monotonic() + max(0, wait_ms)/1000
        elif not returned_to_products and adapter._official_host(page.url, {'shop.jd.com','seller-v10.shop.jd.com','jingmai.jd.com'}):
            returned_to_products = True
            page.goto(adapter.WARE_LIST_URL, wait_until='domcontentloaded', timeout=90000)
            deadline = time.monotonic() + max(0, wait_ms)/1000
        elif time.monotonic() >= deadline and waiting:
            current.note('awaiting-browser-evidence', '专用窗口仍在原任务中。请在该窗选中目标店铺并进入商品列表；核验成功后自动继续。')
        elif time.monotonic() >= deadline:
            raise BrowserWait('browser-identity-unverified', '网页暂未给出目标店铺的可靠身份。保留原表；请核对本店专用会话。')
        page.wait_for_timeout(250)


def add_resume_command(sub):
    cmd = sub.add_parser('resume-short-title-import', help='仅处理原短标题工作簿和原导入回执')
    cmd.add_argument('--workbook', type=Path, action='append', required=True, help='原工作簿；多份时重复提供')
    cmd.add_argument('--output-dir', type=Path, required=True, help='原任务导入目录')
    cmd.add_argument('--profile', required=True)
    cmd.add_argument('--expected-shop-name', required=True)
    cmd.add_argument('--expected-shop-id', required=True)
    cmd.add_argument('--profile-dir', type=Path, help='本店专用浏览器目录')
    cmd.add_argument('--confirm', choices=['IMPORT_SHORT_TITLES'], help='在用户已交办的范围内导入；省略时仅核验本地工作簿')


def original_sources(args, agent):
    """Locate the frozen exports and original ledgers in this task, including older custom receipt names."""
    from pop_title_io import file_sha, read_json
    directory = args.output_dir.resolve()
    files = [path.resolve() for path in args.workbook]
    if len(set(files)) != len(files) or any(path.parent != directory for path in files):
        raise ValueError('请指定原任务目录和其中的原始工作簿')
    wanted = {str(path):file_sha(path) for path in files}
    allowed, receipts = set(), {}
    def check_shop(record):
        if (record.get('shopName'), str(record.get('shopId'))) != (args.expected_shop_name, args.expected_shop_id):
            raise ValueError('原工作簿的店铺与目标店铺不符')
    plan = read_json(directory/agent.AUTO_MAINTAIN_PLAN_NAME, {})
    if plan:
        if plan.get('planHash') != agent._auto_maintain_plan_hash(plan) or Path(plan['outputDir']).resolve() != directory:
            raise ValueError('原冻结计划或目录已改变')
        check_shop(plan.get('shopIdentity',{}))
        for manifest in (directory/'.state').glob('short-title-delivery-*.json'):
            for item in read_json(manifest).get('files',[]):
                path = str(Path(item['path']).resolve())
                if path in wanted and item.get('sha256') == wanted[path]:
                    allowed.add(path)
    for entry in (directory/'.state').glob('title-import-*.json'):
        record = read_json(entry)
        if record.get('kind') == 'short-title-ledger-reference':
            continue  # submit_title_source follows and checks the original ledger.
        if record.get('plannedBatches'):
            keys = {(str(Path(item['sourcePath']).resolve()),item['sourceSha256'])
                    for item in record['plannedBatches']}
        elif record.get('path'):
            keys = {(str(Path(record['path']).resolve()),record.get('sha256'))}
        else:
            continue
        for path,digest in keys:
            if path not in wanted:
                if digest in wanted.values():
                    raise ValueError('同一文件摘要已绑定其他原路径，请沿原位置核对')
                continue
            if digest != wanted[path]:
                raise ValueError('原工作簿摘要已变化')
            check_shop(record)
            if path in receipts and receipts[path] != entry:
                raise ValueError('同一原表有多份导入回执，请先只读对账')
            receipts[path] = entry
            allowed.add(path)
    if allowed != set(wanted):
        raise ValueError('缺少原工作簿路径、摘要与店铺的共同记录，请核对原任务；未重新提交')
    planned = {str(sku) for job in plan.get('prepared',{}).get('jobs',[])
               for sku in job.get('short_title_sku_ids',[])} if plan else None
    seen = set()
    for path in files:
        report, rows = agent.inspect_short_title_workbook(path)
        skus = {sku for sku,_ in rows}
        if not report['valid'] or seen.intersection(skus) or planned is not None and not skus <= planned:
            raise ValueError('原短标题表未通过模板、SKU范围或跨表重复校验。')
        seen.update(skus)
    return files, wanted, receipts, plan.get('shopIdentity', {}), len(seen)


def resume(args, agent, *, resolve_profile=None):
    from pop_browser import import_short_titles
    try:
        files, hashes, receipts, original_shop, row_count = original_sources(args,agent)
    except (ValueError,KeyError,OSError) as exc:
        return {'status':'original-scope-unverified','nextAction':str(exc),'businessExecuted':False}
    if not args.confirm:
        return {'status':'ready-for-import','scopeCount':len(files),'rowCount':row_count,
                'businessExecuted':False}
    seller = agent._shop_identity(agent.JdoClient(args.profile).seller_info())
    if ((seller['shopName'], seller['shopId']) != (args.expected_shop_name, args.expected_shop_id)
            or original_shop and str(original_shop.get('venderId')) != seller['venderId']):
        return {'status':'cli-shop-mismatch','businessExecuted':False}
    if not args.profile_dir and resolve_profile:
        args.profile_dir = resolve_profile(args.profile, seller)
    if not args.profile_dir:
        return {'status':'blocked-browser-profile','businessExecuted':False,
                'nextAction':'通过已有本店连接定位专用浏览器目录，以相同工作簿和输出目录继续。'}
    results = []
    try:
        with title_session(args.profile_dir, seller['shopName'], seller['shopId'],
                           args.output_dir/'.state'/'title-browser-session.json'):
            for path in files:
                receipt = import_short_titles(str(args.profile_dir), str(path),expected_shop_name=seller['shopName'],
                    expected_shop_id=seller['shopId'],receipt_path=receipts.get(str(path)),expected_source_sha256=hashes[str(path)])
                results.append(receipt)
                if receipt['status'] != 'import-completed':
                    return {'status':receipt['status'],'imports':results,'scopeCount':len(files),
                            'nextAction':receipt.get('nextAction') or '沿原表与原任务记录核对。'}
    except BrowserWait as exc:
        return {'status':exc.status,'nextAction':str(exc),'imports':results,'scopeCount':len(files)}
    return {'status':'import-completed-awaiting-review','imports':results,'scopeCount':len(files),
            'platformTitleImportVerified':False}

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""京麦 CLI 店铺连接器客户端。

核心入口：`ensure-shop --shop 店名|venderId`。写入类任务前先调用它，
拿返回的 profile 和 venderId 再执行。所有命令输出 JSON。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
APP_DIR = SKILL_DIR / "app"
sys.path.insert(0, str(APP_DIR))
import shoplib as sl  # noqa: E402
import pop_connection
from redaction import safe_text

SERVER_PY = APP_DIR / "server.py"
DEFAULT_PORT = int(os.environ.get('JINGMAI_LINKER_PORT') or 8765)
BASE = f"http://127.0.0.1:{DEFAULT_PORT}"
_LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_EMBEDDED_HTTPD = None
_EMBEDDED_THREAD = None


def http_json(path: str, payload=None, token=None, timeout: int = 30):
    data, headers = None, {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Session-Token"] = token
    request = urllib.request.Request(BASE + path, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
    try:
        with _LOCAL_HTTP.open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"error": body or str(exc)}
    except Exception as exc:
        return 0, {"error": str(exc)}


def expected_version() -> str:
    m = re.search(r'^SERVER_VERSION\s*=\s*"([^"]+)"', SERVER_PY.read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else ""


def server_info(timeout: int = 2):
    status, data = http_json("/api/health", timeout=timeout)
    return data if status == 200 and data.get("ok") is True else None


def server_health(timeout: int = 2) -> bool:
    return server_info(timeout) is not None


def stop_stale_server() -> None:
    """Ask an identified inactive connector to stop; never kill by executable name."""
    info = server_info()
    if not info or Path(info.get('appDir') or '').resolve() != APP_DIR.resolve():
        raise RuntimeError('本机端口由其它目录的服务占用，未结束任何进程。')
    status, result = http_json('/api/shutdown', {}, token=get_token())
    if status != 200 or not result.get('ok'):
        raise RuntimeError('旧连接器未安全退出（可能有在途任务），请结束原任务后重试。')
    deadline = time.time() + 5
    while time.time() < deadline and sl.port_owner(DEFAULT_PORT)[0]:
        time.sleep(0.3)


def ensure_embedded_server() -> bool:
    """Own the connector lifetime in the current foreground command, not the host's child reaper."""
    global _EMBEDDED_HTTPD, _EMBEDDED_THREAD
    if _EMBEDDED_HTTPD is not None:
        return False
    info = server_info()
    if info:
        status, current = http_json('/api/job', token=get_token())
        job = current.get('job') if status == 200 else None
        if job and job.get('status') in ('starting', 'waiting', 'verifying'):
            return False  # Resume the exact live task; never replace its service.
        stop_stale_server()
    import server
    httpd = server.create_httpd(DEFAULT_PORT)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True, name='merchant-embedded-connector')
    _EMBEDDED_HTTPD, _EMBEDDED_THREAD = httpd, thread
    thread.start()
    deadline = time.time() + 20
    while time.time() < deadline:
        if server_info():
            return True
        time.sleep(0.1)
    close_embedded_server()
    raise RuntimeError('前台连接服务启动超时，未发起授权。')


def close_embedded_server() -> None:
    global _EMBEDDED_HTTPD, _EMBEDDED_THREAD
    httpd, thread = _EMBEDDED_HTTPD, _EMBEDDED_THREAD
    snapshot=None
    cleanup_error=None
    stop_service=True
    try:
        if httpd is not None:
            job=httpd.RequestHandlerClass.manager.current()
            if job is not None:
                cleanup=job.shutdown()
                worker=getattr(job,'_worker_thread',None)
                worker_stopped=worker is not None and not worker.is_alive()
                if not cleanup and (job.status!='success' or not worker_stopped):
                    raw_issues = getattr(job, 'cleanup_issues', None)
                    issues = [str(item) for item in raw_issues if item] if isinstance(raw_issues, (list, tuple)) else []
                    detail = f'（{"、".join(issues)}）' if issues else ''
                    stop_service = worker_stopped
                    cleanup_error = RuntimeError(f'本任务资源收尾未完成{detail}；不能声明已退出或重新授权。')
                else:
                    snapshot={**job.to_dict(),'cleanupComplete':cleanup}
    finally:
        if stop_service:
            if httpd is not None:
                try:
                    httpd.shutdown()
                finally:
                    httpd.server_close()
            _EMBEDDED_HTTPD = _EMBEDDED_THREAD = None
            if thread is not None:
                thread.join(timeout=5)
    if cleanup_error is not None:
        raise cleanup_error
    return snapshot


def ensure_server() -> bool:
    if _EMBEDDED_HTTPD is not None:
        return False
    info = server_info()
    if info and info.get("version") == expected_version() and (
            not info.get('appDir') or Path(info['appDir']).resolve() == APP_DIR.resolve()):
        return False
    if info:  # 有服务但版本不符（升级后遗留的旧进程），先停掉
        stop_stale_server()
    if not SERVER_PY.exists():
        raise RuntimeError(f"找不到 app/server.py：{SERVER_PY}")
    launch_kwargs = {}
    if os.name == "nt":
        # Avoid DETACHED_PROCESS (0x00000008): it overrides CREATE_NO_WINDOW and triggers Win11 Terminal 0x800700e8.
        launch_kwargs["creationflags"] = CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        if hasattr(subprocess, "STARTUPINFO"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
            si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
            launch_kwargs["startupinfo"] = si
    else:
        launch_kwargs["start_new_session"] = True
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", str(Path(os.environ["HEIDENG_MERCHANT_PACKAGE"])/"scripts/mature_entry.py"),
         str(SERVER_PY), "--port", str(DEFAULT_PORT), "--no-clipboard"],
        cwd=str(APP_DIR), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **launch_kwargs,
    )
    deadline = time.time() + 20
    while time.time() < deadline:
        info = server_info()
        if info and info.get("version") == expected_version():
            return True
        if process.poll() is not None:
            raise RuntimeError(f"本机连接服务在就绪前退出（退出码 {process.returncode}）。请核对当前解释器和连接器运行环境。")
        time.sleep(0.5)
    raise RuntimeError("本机连接器启动超时，请手动运行 python app/server.py 查看错误。")

def get_token() -> str:
    with _LOCAL_HTTP.open(BASE + "/", timeout=10) as response:
        html = response.read().decode("utf-8")
    match = re.search(r'const TOKEN = "([^"]+)"', html)
    if not match:
        raise RuntimeError("无法从页面读取会话令牌。")
    return match.group(1)


def api(path: str, payload=None, timeout: int = 30):
    ensure_server()
    return http_json(path, payload=payload, token=get_token(), timeout=timeout)


def _unwrap(status, data):
    return data if status == 200 else {"ok": False, "error": data.get("error")}


# ---------------------------------------------------------------- 基础命令

def cmd_ensure(_a):
    return {"ok": True, "url": BASE + "/", "started": ensure_server()}


def cmd_state(_a):
    return _unwrap(*api("/api/state"))


def cmd_job(_a):
    info = server_info()
    if info and Path(info.get('appDir') or '').resolve() != APP_DIR.resolve():
        return {'ok': False, 'status': 'blocked', 'errorKind': 'other_connector',
                'error': '当前运行的连接服务不属于这份安装。'}
    result = _unwrap(*http_json("/api/job", token=get_token())) if info else {'ok': True}
    if result.get('ok') and not result.get('job'):
        return {'ok': False, 'status': 'job_lost', 'errorKind': 'job_lost',
                'error': '连接服务中的原任务已丢失；请用同店 ensure-shop 恢复，不要手工重发 OAuth。'}
    return result


def cmd_cancel(_a):
    return _unwrap(*api("/api/cancel", {}))


def cmd_login_completed(a):
    if a.job_id.startswith('web-'):
        from heideng_merchant.shop_workspace import signal_login
        return signal_login(a.job_id)
    current = cmd_job(a)
    if not current.get('ok'):
        return current
    if (current.get('job') or {}).get('id') != a.job_id:
        return {'ok': False, 'errorKind': 'task_changed', 'error': '原任务已改变，未操作其他店铺页面。'}
    return _unwrap(*http_json('/api/login-completed', {'jobId': a.job_id}, token=get_token()))


def cmd_verify(a):
    return _unwrap(*api("/api/verify", {"profile": a.profile}))


def cmd_shortcut(a):
    return sl.create_verified_desktop_shortcut(a.profile, a.shop)


def check_browser_python(config):
    if config.get('provider', 'host') not in ('builtin', 'playwright'):
        return
    if os.environ.get('HEIDENG_MANAGED_CONNECTION_RUNTIME') == '1':
        from heideng_merchant.runtime_dependencies import connection_python_problem
        code = connection_python_problem(os.environ['HEIDENG_MERCHANT_HOME'])
        if code:
            raise SystemExit(code)  # No browser job, OAuth process or merchant login has started.


def cmd_browser_check(a):
    check_browser_python({'provider': 'builtin'})
    from heideng_merchant.host_connection_controller import check_local_browser
    return check_local_browser(a.channel)


def cmd_ensure_browser(a):
    if os.environ.get('HEIDENG_BACKGROUND') == '1' or os.environ.get('JINGMAI_LINKER_BACKGROUND') == '1':
        return {'ok':False,'status':'deferred','message':'等待本人可操作的前台会话。'}
    from heideng_merchant.shop_workspace import ensure_workspace
    return ensure_workspace(sl,a.profile,a.shop,a.channel,a.timeout,
                            lambda event:print(json.dumps(event,ensure_ascii=False),flush=True),
                            prepare=lambda:check_browser_python({'provider':'builtin'}))


def cmd_connect(a):
    payload = {"shopName": a.shop or "", "profile": a.profile or "", "venderId": a.vender_id or ""}
    if a.no_open:
        payload['browserConfig'] = {'provider': 'host'}
    elif 'browserConfig' not in payload:
        payload['browserConfig']={'provider':'builtin','shopIdentity':{'shopName':a.shop or '','venderId':a.vender_id or ''}}
    check_browser_python(payload['browserConfig'])
    query = a.shop or a.vender_id or ''
    if not query:
        return {'ok':False, 'status':'error', 'error':'请填写店铺名称或 venderId。'}
    if not payload['profile']:
        payload['profile'] = sl.suggest_profile_name(query, sl.list_disk_profiles())
    fields = {'query':query, 'shopName':payload['shopName'], 'venderId':payload['venderId']}
    return pop_connection.dispatch(sl, api, payload, fields, requested_profile=a.profile)


def _job_matches(job, job_id='', profile='', vender_id='', shop_name=''):
    if job_id and job.get('id') != job_id or profile and job.get('profile') != profile:
        return False
    if job.get('status') == 'success':
        identity = job.get('identity') or {}
        if vender_id and str(identity.get('venderId') or '') != str(vender_id):
            return False
        if shop_name and not sl.name_matches(shop_name, [identity.get('shopName', '')]):
            return False
    return True


def wait_job(timeout: int, interval: float = 2.0, *, job_id='', profile='', vender_id='', shop_name=''):
    deadline = time.monotonic() + timeout
    last = None
    emitted=None
    while True:
        status, data = api("/api/job")
        if status != 200:
            return {"ok": False, "error": data.get("error")}
        job = data.get("job")
        if not job:
            return {'ok': False, 'status': 'job_lost', 'errorKind': 'job_lost',
                    'error': '连接服务中的原任务已丢失；请用同店 ensure-shop 恢复原任务，不要新建其它店铺会话。'}
        if job:
            if not _job_matches(job, job_id, profile, vender_id, shop_name):
                return {'ok': False, 'status': 'error', 'errorKind': 'task_changed',
                        'error': '当前任务或店铺身份已改变，未组合、登记或使用其它店铺结果。'}
            last = job
            event_key=(job.get('status'),job.get('stage'),job.get('substage'),job.get('errorKind'),job.get('message'))
            if event_key != emitted:
                emitted=event_key
                descriptions={'checking_browser_runtime':'正在核对本机驱动、浏览器通道和商家资料权限。',
                              'waiting_browser':'正在打开商家专用京麦页；尚未证明窗口可见。',
                              'waiting_login':'请在京麦页自行登录；当前命令仍在等待。',
                              'checking_browser_identity':'正在核对网页登录的店铺。',
                              'waiting_oauth':'正在衔接本次官方授权，不需要复制链接。',
                              'waiting_oauth_confirmation':'请在当前京东授权页完成页面提示，连接仍在等待原授权回执。',
                              'verifying_cli':'正在核验原Profile的官方店铺身份。',
                              'ready':'官方核店已通过。'}
                event={'event':'connection-progress','jobId':job.get('id'),'profile':job.get('profile'),
                       'stage':job.get('stage'),'status':job.get('status'),
                       'message':job.get('message') if job.get('substage') else descriptions.get(job.get('stage'),'请按原任务状态继续；不重发未知授权。'),
                       'remainingSeconds':job.get('budgetRemainingSeconds'),'browserChannel':job.get('browserChannel')}
                print(json.dumps(event,ensure_ascii=False),flush=True)
            if job.get("status") in ("success", "failed", "cancelled", "mismatch"):
                return {"ok": job.get("status") == "success", "job": job,
                        'status': 'ready' if job.get('status') == 'success' else job.get('status'),
                        'stage': job.get('stage', '')}
        if time.monotonic() >= deadline:
            break
        time.sleep(interval)
    return {'ok': True, 'status': 'awaiting_auth', 'stage': (last or {}).get('stage', 'waiting_login'), 'job': last}


def cmd_wait(a):
    pending = pop_connection.pending_for(sl,a.job_id) if getattr(a,'job_id',None) else sl.load_pending()
    res = wait_job(a.timeout, a.interval, job_id=getattr(a, 'job_id', '') or pending.get('jobId', ''),
                   profile=pending.get('profile', ''), vender_id=pending.get('venderId', ''),
                   shop_name=pending.get('shopName', ''))
    job = res.get("job") or {}
    same_job = pending.get('jobId') == job.get('id') if pending.get('jobId') else False
    if res.get("ok") and job.get('status') == 'success' and pending and same_job and pending.get("profile") == job.get("profile"):
        ident = job.get("identity") or {}
        remember_shop(pending["profile"], pending.get("query", ""), pending.get("shopName", ""), ident,
                      pending.get("shortcutPath", ""))
        entry = sl.load_registry()["profiles"].get(pending["profile"], {})
        res.update({"status": "ready", **sl._public(pending["profile"], ident, entry)})
        if job.get('desktopShortcut'):
            res['desktopShortcut'] = job['desktopShortcut']
    if same_job and job.get("status") in ("success", "cancelled", "mismatch"):
        sl.clear_pending(pending.get('jobId'))
    return res


# ---------------------------------------------------------------- 新命令

def cmd_resolve(a):
    return sl.resolve(a.shop)


def _env_blockers():
    if not sl.find_jdo():
        return {"ok": False, "status": "error", "errorKind": "no_cli",
                "error": "这台电脑还没有安装京麦 CLI。",
                "nextActions": ["运行 python scripts/linker.py doctor --install-jdo，装好后会自动初始化，然后重新执行 ensure-shop"]}
    return None


def remember_shop(profile, query, shop_name, ident, shortcut_path=""):
    """授权成功后写登记：把用户当初用的叫法记为别名，并记住专用浏览器，下次 resolve 直接命中。"""
    reg = sl.load_registry()
    entry = reg["profiles"].setdefault(profile, {})
    if shortcut_path:
        entry["browserShortcut"] = shortcut_path
    q = (query or "").strip()
    alias = q if q and not q.isdigit() else shop_name
    if alias and alias != ident.get("shopName", ""):
        entry["aliases"] = sorted(set(entry.get("aliases") or []) | {alias})
    sl.save_registry(reg)


def _reconcile_original(pending, query, shop_name, vender_id, *, exact_task=False):
    original = pending['profile']
    try:
        try:
            sl.require_auth_slot(original, required=True, job_id=pending['jobId'])
        except sl.VerifyError as exc:
            if exc.kind in ('native_receipt_pending','local_cli_timeout'):
                raise
            from server import recover_owned_auth_slot
            if exact_task:
                recover_owned_auth_slot(original, pending['jobId'], preserve_cli=True)
            else:
                recover_owned_auth_slot(original, pending['jobId'])
            sl.require_auth_slot(original, required=True, job_id=pending['jobId'])
        identity = sl.verify_profile(original)
        sl.assert_profile_proof(original, identity)
        expected_exact = pending.get('confirmedShopName')
        if not pop_connection.target_matches(identity, shop_name, vender_id, sl.name_matches, expected_exact):
            return {'ok':False,'status':'mismatch','profile':original,'message':'原 Profile 核店与目标不符。'}
        from heideng_merchant.mature_runtime import merchant_profile_directory
        directory = merchant_profile_directory(pending.get('browserProfileDir'))
        channel = pending.get('browserChannel')
        if directory and channel in ('chrome','msedge','chromium'):
            sl.update_registry(original, identity, extra={'browserProfileDir':str(directory),'browserChannel':channel})
        else:
            sl.update_registry(original, identity)
        if expected_exact and not exact_task:
            remember_shop(original, query, shop_name, identity)
        sl.clear_pending(pending['jobId'])
        return {'ok':True,'status':'ready','officialReady':True,'webLoginStatus':'not-checked','profile':original,
                'jobId':pending['jobId'],'identity':identity,'reconciledOriginal':True}
    except sl.VerifyError as exc:
        kind = 'native_receipt_pending' if 'native_receipt_pending' in (pending.get('outcome'),exc.kind) else 'callback_unknown'
        result = {'ok':False,'status':'paused','stage':'paused','errorKind':kind,'profile':original,'jobId':pending['jobId'],
                  'message':exc.message,'retryAllowed':False}
        if kind == 'callback_unknown' and pending.get('authorizationRequestId'):
            proof = sl._proof_data()['profiles'].get(original) or {}
            if proof.get('nativeCompleted') is not True:
                result['nextAction'] = (
                    f'如商家未在授权页点击确认且已超时，可执行 ensure-shop --shop "{pending.get("query") or query}" '
                    f'--profile {original} --resume --job-id {pending["jobId"]}；'
                    '确认无在途进程且官方核店返回未授权后可安全收尾旧请求。'
                )
        return result


def _original_receipt(pending, query):
    profile = pending.get('profile')
    job = pending.get('jobId')
    if (not isinstance(profile, str) or not sl.PROFILE_RE.fullmatch(profile) or profile == 'default'
            or not job or query.strip() != pending.get('query') or pending.get('processRunning') is not False
            or pending.get('outcome') not in ('callback_unknown','native_receipt_pending')):
        return None
    proof = sl._proof_data()['profiles'].get(profile) or {}
    if (proof.get('jobId') == job and proof.get('originalCliHome') == str(sl.jdo_home().resolve())
            and proof.get('status') != 'rejected' and proof.get('nativeCompleted') is True):
        return {'jobId':job,'profile':profile,'query':pending['query'],'outcome':pending['outcome']}
    return None


def _cli_idle():
    # Never probe the callback with a TCP connection or terminate a user's CLI.
    import socket
    exe=sl.find_jdo()
    if not exe:return False
    args=['tasklist','/FO','CSV','/NH'] if os.name=='nt' else ['ps','-A','-o','comm=']
    try:
        result=subprocess.run(args,capture_output=True,timeout=8,creationflags=CREATE_NO_WINDOW)
        if result.returncode or not result.stdout.strip():return False
        for row in result.stdout.decode(errors='replace').splitlines():
            command=row.split('",',1)[0].strip('"') if os.name=='nt' else Path(row.strip()).name
            if command.casefold() in (Path(exe).name.casefold(),'jdo-cli','jdo-cli.exe'):return False
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:probe.bind(('127.0.0.1',9001))
        return True
    except (OSError,subprocess.SubprocessError):return False


def _connector_job_absent(pending):
    info=server_info()
    if not info:
        # A timeout must not be mistaken for a stopped connector.
        import socket
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:probe.bind(('127.0.0.1',DEFAULT_PORT))
        except OSError:return False
        return True
    if Path(info.get('appDir') or '').resolve()!=APP_DIR.resolve():return False
    status,answer=http_json('/api/job',token=get_token())
    if status!=200 or answer.get('ok') is not True or 'job' not in answer:return False
    job=answer['job']
    return job is None or (job.get('id')==pending.get('jobId') and job.get('status') not in ('starting','waiting','verifying'))


def _lost_job(pending):
    if pending.get('outcome') in ('callback_unknown','native_receipt_pending','local_cli_timeout'):return False
    info=server_info()
    if not info:
        # A timeout must not be mistaken for a stopped connector.
        import socket
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:probe.bind(('127.0.0.1',DEFAULT_PORT))
        except OSError:return False
        return True
    if Path(info.get('appDir') or '').resolve()!=APP_DIR.resolve():return False
    status,answer=http_json('/api/job',token=get_token())
    return status==200 and answer.get('ok') is True and 'job' in answer and answer['job'] is None


def _prove_empty(pending):
    profile=pending['profile']
    if not _lost_job(pending) or not _cli_idle():return False
    def no_evidence():
        proof=sl._proof_data()['profiles'].get(profile) or {}
        allowed_status=('pending','rejected') if pending.get('outcome')=='mismatch' else ('pending',)
        return (not proof or (proof.get('jobId')==pending['jobId'] and proof.get('status') in allowed_status
                and not proof.get('slotVerified') and not proof.get('nativeCompleted')))
    def unbound():
        entry=sl.load_registry()['profiles'].get(profile) or {}
        return (not entry or entry.get('status')=='error' and not any(entry.get(k) for k in
                ('venderId','shopId','lastVerifiedAt','linkedAt','aliasOf')))
    if not no_evidence() or not unbound():return False
    if not sl.PROFILE_RE.fullmatch(profile) or profile=='default':return False
    if profile in sl.list_disk_profiles():
        try:sl.verify_profile(profile)
        except sl.VerifyError as exc:
            if exc.kind!='auth_missing':return False
        else:return False
    elif not sl.jdo_home().is_dir():return False
    return no_evidence() and unbound() and _lost_job(pending) and _cli_idle()


def _prove_verified_empty_callback(pending):
    profile=pending['profile']
    if pending.get('outcome')!='callback_unknown' or pending.get('processRunning') is not False:return False
    if not _connector_job_absent(pending) or not _cli_idle():return False
    def no_evidence():
        proof=sl._proof_data()['profiles'].get(profile) or {}
        return (not proof or (proof.get('jobId')==pending['jobId'] and proof.get('status')=='pending'
                and not proof.get('slotVerified') and not proof.get('nativeCompleted')))
    def unbound():
        entry=sl.load_registry()['profiles'].get(profile) or {}
        return (not entry or entry.get('status')=='error' and not any(entry.get(k) for k in
                ('venderId','shopId','lastVerifiedAt','linkedAt','aliasOf')))
    if not no_evidence() or not unbound():return False
    if not sl.PROFILE_RE.fullmatch(profile) or profile=='default':return False
    if profile in sl.list_disk_profiles():
        try:sl.verify_profile(profile)
        except sl.VerifyError as exc:
            if exc.kind!='auth_missing':return False
        else:return False
    elif not sl.jdo_home().is_dir():return False
    return no_evidence() and unbound() and _connector_job_absent(pending) and _cli_idle()


def _settle_lost_pending(pending, outcome='verified-profile-reconciled'):
    pop_connection.finish_pending(sl.linker_home(), pending)
    job = pending.get('jobId')
    if job:
        current = pop_connection.pending_for(sl, job)
        if current and not current.get('released'):
            pop_connection._save(
                pop_connection._job_record(sl.linker_home(), job),
                dict(current, released=True, processRunning=False, outcome=outcome),
            )
        sl.clear_pending(job)


def _claim_lost_profile(pending, query):
    prev_prof = pending.get('profile')
    if not isinstance(prev_prof, str) or prev_prof == 'default' or not sl.PROFILE_RE.fullmatch(prev_prof):
        return None
    if not (sl.profiles_dir() / f'{prev_prof}.json').is_file():
        return None
    try:
        live_id = sl.verify_profile(prev_prof)
    except sl.VerifyError:
        return None
    vid = str(live_id.get('venderId') or '')
    sid = str(live_id.get('shopId') or '')
    sname = (live_id.get('shopName') or '').strip()
    if not (vid and vid.isascii() and vid.isdigit() and sid and sid.isascii() and sid.isdigit() and sname):
        return None
    if pending.get('venderId') and str(pending['venderId']) != vid:
        return None
    if pending.get('shopId') and str(pending['shopId']) != sid:
        return None
    if pending.get('confirmedShopName') and sname != pending['confirmedShopName']:
        return None
    q = (query or '').strip()
    if q.isdigit():
        target_ok = q in (vid, sid)
    else:
        target_ok = bool(
            (pending.get('venderId') and str(pending['venderId']) == vid)
            or (pending.get('shopId') and str(pending['shopId']) == sid)
            or sl.name_matches(q, [sname])
            or (pending.get('shopName') and q == (pending.get('query') or '').strip()
                and sl.name_matches(pending['shopName'], [sname]))
        )
    if not target_ok:
        return None
    try:
        proof = sl._proof_data()['profiles'].get(prev_prof)
        if proof is not None:
            if proof.get('status') == 'rejected':
                return None
            if proof.get('status') != 'verified' and proof.get('slotVerified') is not True:
                from server import LoginJob, recover_owned_auth_slot
                job_id = pending.get('jobId')
                recovered = bool(job_id) and recover_owned_auth_slot(prev_prof, job_id)
                if not recovered and job_id and proof.get('jobId') == job_id:
                    login = LoginJob(prev_prof, proof.get('shopName') or '', proof.get('venderId') or '', defer_registry=True)
                    login.proof_job_id = job_id
                    login.require_exact_shop_name = proof.get('exactShopName') is True
                    metadata = login._owned_status()
                    if metadata is None or not login._owned_login_receipt(metadata):
                        return None
                    login._apply_owned_slot(live_id, metadata['tokenCredentialAccount'])
        from heideng_merchant.mature_runtime import merchant_profile_directory
        directory = merchant_profile_directory(pending.get('browserProfileDir'))
        channel = pending.get('browserChannel')
        extra = (
            {'browserProfileDir': str(directory), 'browserChannel': channel}
            if (directory and channel in ('chrome', 'msedge', 'chromium'))
            else None
        )
        sl.update_registry(prev_prof, live_id, extra=extra)
    except Exception:
        return None
    remember_shop(prev_prof, query, pending.get('shopName') or '', live_id)
    entry = sl.load_registry()['profiles'].get(prev_prof, {})
    _settle_lost_pending(pending)
    return {
        'ok': True,
        'status': 'ready',
        **sl._public(prev_prof, live_id, entry),
        'browserShortcut': entry.get('browserShortcut', ''),
    }


def _release_if_empty(pending):
    if pop_connection.release_lost(sl,pending,lambda:_prove_empty(pending)):
        sl.clear_pending(pending['jobId'])
        return True
    return False


def _release_verified_empty_callback(pending):
    if pop_connection.release_verified_empty_callback(sl,pending,lambda:_prove_verified_empty_callback(pending)):
        sl.clear_pending(pending['jobId'])
        return True
    return False


def _cmd_ensure_shop(a, wait_timeout=None):
    blocker = _env_blockers()
    if blocker:
        return blocker
    job_id = getattr(a, 'job_id', None)
    if job_id is not None:
        pending = pop_connection.pending_for(sl, job_id)
        original = getattr(a, 'profile', None)
        if (original and sl.PROFILE_RE.fullmatch(original) and pop_connection.original_target(pending,original,job_id,a.shop)
                and getattr(a,'resume',False) and not getattr(a,'fresh',False) and not getattr(a,'no_auth',False)
                and not getattr(a,'confirmed_shop_name',None) and pending.get('authorizationRequestId')
                and pending.get('outcome') not in ('callback_unknown','native_receipt_pending')):
            if _lost_job(pending):
                claimed = _claim_lost_profile(pending, a.shop)
                if claimed is not None:
                    return claimed
            if _release_if_empty(pending):
                return dict(ok=True,status='released',stage='reconciled',profile=original,jobId=job_id,
                            retryAllowed=True,message='已核实原授权未完成且没有在途进程，旧请求已收尾。可继续同店连接。')
            return dict(ok=False,status='paused',errorKind='result_unknown',profile=original,jobId=job_id,
                        retryAllowed=False,message='尚不能证明原授权已退出且无有效凭据，保留原请求。')
        if (not getattr(a,'resume',False) or getattr(a,'fresh',False) or getattr(a,'confirmed_shop_name',None)
                or not original or not sl.PROFILE_RE.fullmatch(original) or original == 'default'
                or not pop_connection.original_target(pending, original, job_id, a.shop)
                or pending.get('processRunning') is not False
                or pending.get('outcome') not in ('callback_unknown','native_receipt_pending')):
            return {'ok':False,'status':'blocked','errorKind':'original_task_mismatch',
                    'message':'请使用同一条已暂停回执的店铺原称、Profile 和 jobId 对账。'}
        # This selects one original task, even when the store name has multiple candidates.
        # Do not scan other profiles, start a login, or turn this choice into a name alias.
        if _original_receipt(pending, a.shop) is None:
            if (pending.get('outcome') == 'callback_unknown' and not getattr(a, 'no_auth', False)
                    and pending.get('authorizationRequestId') and _release_verified_empty_callback(pending)):
                return dict(ok=True,status='released',stage='reconciled',profile=original,jobId=job_id,
                            retryAllowed=True,
                            message='已核实原未知回调无官方完成记录、无在途进程且官方核店明确返回未授权，旧请求已收尾。可继续同店连接。')
            return {'ok':False,'status':'paused','errorKind':'original_receipt_unverified','profile':original,
                    'jobId':job_id,'message':'原任务尚无可核验的本目录官方完成记录。','retryAllowed':False}
        return _reconcile_original(pending, a.shop, pending.get('shopName'), pending.get('venderId'), exact_task=True)
    requested=getattr(a,'profile',None)
    previous=pop_connection.pending_for_query(sl,a.shop)
    if ((getattr(a,'resume',False) or getattr(a,'fresh',False)) and not getattr(a,'no_auth',False)
            and not getattr(a,'confirmed_shop_name',None) and previous.get('authorizationRequestId')
            and previous.get('query','').strip()==a.shop.strip()
            and previous.get('outcome') not in ('callback_unknown','native_receipt_pending','local_cli_timeout')
            and (not requested or requested in (previous.get('profile'),previous.get('requestedProfile')))):
        if _lost_job(previous):
            # A lost local job can already have a verified, usable official identity.
            checked=sl.resolve(a.shop)
            if checked.get('status')=='ready':
                result=pop_connection.explicit_profile(sl,checked,requested,a.shop)
                pop_connection.settle_ready(sl,result,a.shop,requested)
                if result.get('status')=='ready':
                    if result.get('profile')==previous.get('profile'):
                        _settle_lost_pending(previous)
                    elif not _release_if_empty(previous):
                        claimed=_claim_lost_profile(previous,a.shop)
                        if (claimed and str(claimed.get('venderId') or '')==str(result.get('venderId') or '')
                                and str(claimed.get('shopId') or '')==str(result.get('shopId') or '')):
                            _settle_lost_pending(previous)
                return result
            claimed=_claim_lost_profile(previous,a.shop)
            if claimed is not None:
                pop_connection.settle_ready(sl,claimed,a.shop,requested)
                return claimed
            if not _release_if_empty(previous):
                return dict(ok=False,status='paused',errorKind='result_unknown',jobId=previous.get('jobId'),
                            profile=previous.get('profile'),retryAllowed=False,
                            message='不能确认原授权结果，保留原任务，禁止重发。')
            if requested==previous.get('profile'):a.profile=previous.get('requestedProfile')
    res = sl.resolve(a.shop)
    res = pop_connection.explicit_profile(sl, res, getattr(a, 'profile', None), a.shop)
    pop_connection.settle_ready(sl, res, a.shop, getattr(a, 'profile', None))
    if res['status'] == 'ambiguous':
        receipt = _original_receipt(pop_connection.pending_for_query(sl,a.shop), a.shop)
        if receipt and any(item.get('profile') == receipt['profile'] for item in (res.get('candidates') or [])):
            res['originalReceipt'] = receipt
        return res
    if res['status'] not in ('needs_auth', 'error'):
        return res
    pending = pop_connection.pending_for_query(sl,a.shop)
    unsettled = (pending.get('jobId') and pending.get('profile') and pending.get('processRunning') is False
                 and pending.get('outcome') in ('callback_unknown', 'native_receipt_pending'))
    if (unsettled and res.get('status') in ('error', 'needs_auth') and sl.norm(a.shop) == sl.norm(pending.get('query') or '')
            and not getattr(a, 'confirmed_shop_name', '') and getattr(a,'profile',None) in (None, '', pending['profile'])):
        return _reconcile_original(pending, a.shop, pending.get('shopName'), pending.get('venderId'))
    if res["status"] != "needs_auth":
        return res
    if a.no_auth:
        res["note"] = "未授权，且指定了 --no-auth，不发起授权。"
        return res
    if os.environ.get('HEIDENG_BACKGROUND') == '1' or os.environ.get('JINGMAI_LINKER_BACKGROUND') == '1':
        return {'ok': False, 'status': 'deferred', 'stage': 'deferred', 'message': '后台不发起扫码或授权。'}
    # 发起授权
    q = a.shop.strip()
    existing = res.get("profile") or ""
    profile = a.profile or existing or res.get("suggestedProfile") or sl.suggest_profile_name(q, sl.list_disk_profiles())
    shop_name = res.get("shopName") or ("" if q.isdigit() else q)
    vender_id = res.get("venderId") or (q if q.isdigit() else "")
    if not shop_name and not vender_id:
        return {"ok": False, "status": "error", "error": "无法确定店铺名称或 venderId"}
    confirmed_name = (getattr(a, 'confirmed_shop_name', '') or '').strip()
    browser_identity = {'shopName': shop_name, 'venderId': vender_id}
    same_query = bool(pending.get('query')) and sl.norm(pending['query']) == sl.norm(q)
    if confirmed_name:
        if (not getattr(a, 'resume', False) or not same_query or pending.get('processRunning') is not False
                or pending.get('outcome') not in ('login_timeout', 'mismatch', 'oauth_not_opened')
                or not pending.get('shopName') or getattr(a, 'browser_config', None)
                or getattr(a, 'fresh', False) or a.no_open or a.no_wait
                or not 1 < len(confirmed_name) <= 80 or any(ord(char) < 32 for char in confirmed_name)):
            return {'ok': False, 'status': 'blocked', 'errorKind': 'confirmed_shop_resume_unavailable',
                    'error': '确认店名仅用于恢复已结束、且没有待核对授权的原店铺连接。'}
        original_vender_id = pending.get('venderId') or ''
        if original_vender_id and vender_id and original_vender_id != vender_id:
            return {'ok': False, 'status': 'mismatch', 'errorKind': 'mismatch',
                    'error': '原任务的店铺 ID 与当前目标不一致。'}
        vender_id = vender_id or original_vender_id
        browser_identity = pending.get('browserShopIdentity') or {
            'shopName': pending['shopName'], 'venderId': pending.get('venderId', '')}
        shop_name = confirmed_name
        if pending.get('authorizationRequestId'):
            if not _release_if_empty(pending):
                return dict(ok=False,status='paused',errorKind='result_unknown',jobId=pending.get('jobId'),
                            profile=pending.get('profile'),retryAllowed=False,
                            message='尚不能确认原不匹配任务已退出且无有效凭据，保留原请求，未再次发起授权。')
            if profile == pending.get('profile'):
                profile = pending.get('requestedProfile') or sl.suggest_profile_name(q, sl.list_disk_profiles())
    elif same_query and pending.get('confirmedShopName'):
        shop_name = pending['confirmedShopName']
        browser_identity = pending['browserShopIdentity']
    same_target=(bool(shop_name) and pending.get('shopName')==shop_name) or (bool(vender_id) and pending.get('venderId')==vender_id)
    same_pending=bool(same_target and (not a.profile or a.profile==pending.get('profile')))
    if same_pending and unsettled:
        return _reconcile_original(pending, q, shop_name, vender_id)
    resume=bool(getattr(a,'resume',False)) or (same_pending and not getattr(a,'fresh',False))
    payload = {"shopName": shop_name, "profile": profile, "venderId": vender_id,
               'resume': resume}
    if wait_timeout is not None:payload['timeoutSeconds']=wait_timeout
    config_file = getattr(a, 'browser_config', '')
    if config_file:
        payload['browserConfig'] = getattr(a,'_resolved_config',None) or sl.read_json(Path(config_file), {})
        if 'existingBrowserDir' in payload['browserConfig']:
            raise ValueError('现有独立目录请使用明确的 --existing-browser-dir 参数')
    if a.no_open:
        payload['browserConfig'] = {'provider': 'host'}
    elif 'browserConfig' not in payload:
        payload['browserConfig']={'provider':'builtin','shopIdentity':browser_identity}
        if getattr(a,'channel',None):
            payload['browserConfig']['channel'] = a.channel
        if getattr(a,'existing_browser_dir',None):
            from heideng_merchant.existing_shop_browser import dedicated_directory
            payload['browserConfig'].update(existingBrowserDir=str(dedicated_directory(a.existing_browser_dir)),channel='chrome')
        if confirmed_name or (same_query and pending.get('confirmedShopName')):
            payload['browserConfig']['confirmedShopName'] = shop_name
    # A running original job already owns its driver and browser profile.
    active_job = None
    if (os.environ.get('HEIDENG_MANAGED_CONNECTION_RUNTIME') == '1'
            and payload['browserConfig'].get('provider') in ('builtin', 'playwright')
            and same_pending and resume and pending.get('processRunning') is not False and server_info()):
        status, data = http_json('/api/job', token=get_token())
        if status == 200:
            active_job = data.get('job') or {}
    if not (active_job and pending.get('jobId') and active_job.get('id') == pending['jobId']
            and active_job.get('status') in ('starting', 'waiting', 'verifying')):
        check_browser_python(payload['browserConfig'])
    if wait_timeout is not None:ensure_embedded_server()
    fields = {'query':q, 'shopName':shop_name, 'venderId':vender_id}
    if getattr(a,'existing_browser_dir',None):fields['externalShopBrowser']=True
    if (payload.get('browserConfig') or {}).get('confirmedShopName'):
        fields.update(confirmedShopName=shop_name, browserShopIdentity=browser_identity)
    started = pop_connection.dispatch(sl, api, payload, fields, requested_profile=getattr(a, 'profile', None))
    if started.get('errorKind') == 'result_unknown' or started.get('requestAccepted') is False:
        return started
    if started.get('status') == 'ready':
        return started
    if not started.get("ok"):
        err = str(started.get("error") or "")
        out = {"ok": False, "status": "error", "errorKind": "auth_busy" if "已有授权" in err else "other",
               "error": err}
        if "9001" in err:
            out["errorKind"] = "port_busy"
            out["nextActions"] = ["先运行 python scripts/linker.py cancel，仍被占用则关闭占用 9001 的程序后重试"]
        return out
    profile = started.get('profile') or profile
    out_base = {'profile': profile, 'jobId': started.get('jobId'), 'stage': started.get('stage', 'waiting_login')}
    started_job = started.get('job') or {}
    for key in ('browserChannel', 'browserSelectionReason','provider','substage'):
        if started_job.get(key):
            out_base[key] = started_job[key]
    if a.no_wait:
        return {'ok': True, 'status': 'awaiting_auth', 'message': (started.get('job') or {}).get('message', ''), **out_base}
    # Host actions require an external consumer. Managed providers own the whole deadline.
    budget=wait_timeout if wait_timeout is not None else (a.timeout if payload['browserConfig'].get('provider') in ('builtin','playwright') else min(a.timeout,3))
    waiting_since=time.monotonic()
    waited = wait_job(budget, interval=0.5, job_id=started.get('jobId', ''), profile=profile,
                       vender_id=vender_id, shop_name=shop_name)
    job = waited.get("job") or {}
    for key in ('provider','substage'):
        if job.get(key):out_base[key]=job[key]
    st = job.get("status")
    if st == "success":
        if not _job_matches(job, started.get('jobId', ''), profile, vender_id, shop_name):
            return {'ok': False, 'status': 'error', 'errorKind': 'task_changed',
                    'error': '等待结果不属于原任务或目标店铺，未登记。'}
        ident = job.get("identity") or {}
        entry = sl.load_registry()["profiles"].get(profile, {})
        remember_shop(profile, q, shop_name, ident)
        entry = sl.load_registry()["profiles"].get(profile, {})
        sl.clear_pending(started.get('jobId'))
        result = {"ok": True, "status": "ready", "reauthorized": True, **sl._public(profile, ident, entry), **out_base, 'stage': 'ready'}
        if job.get('desktopShortcut'):
            result['desktopShortcut'] = job['desktopShortcut']
        return result
    if st == "mismatch":
        return {"ok": False, "status": "mismatch", "profile": profile, "message": job.get("message"),
                'expectedShopName':shop_name,'needsMerchantAction':True,
                'nextAction':'请确认口述店名与当前官方店名是否为同店；未确认不登记，不复制Profile或修改授权证明。',
                "actual": {"shopName": (job.get("identity") or {}).get("shopName", ""),
                           "venderId": (job.get("identity") or {}).get("venderId", "")}, **out_base}
    if waited.get('status') == 'awaiting_auth':
        if (budget<a.timeout or time.monotonic()-waiting_since+1<budget) and payload['browserConfig'].get('provider')=='playwright':
            out_base['substage']='browser-config-short-wait'
        return {'ok': True, 'status': 'awaiting_auth', **out_base, 'stage': job.get('stage', out_base['stage']),
                'message': job.get('message', '')}
    hint = sl.permission_hint() if job.get("errorKind") == "permission" else ""
    return {"ok": False, "status": "error", "errorKind": waited.get('errorKind') or job.get("errorKind") or "timeout",
            "error": job.get("message") or waited.get("error"), "hint": hint, **out_base}


def cmd_ensure_shop(a):
    if getattr(a,'job_id',None) is not None:
        return _cmd_ensure_shop(a)  # Reconcile only. Never create a service or desktop shortcut.
    config=getattr(a,'browser_config',None)
    if getattr(a,'existing_browser_dir',None) and (config or a.no_open or getattr(a,'channel',None) not in (None,'chrome')):
        return dict(ok=False,status='blocked',errorKind='configuration',message='指定店铺目录不能与其他浏览器配置混用。')
    if config:
        a._resolved_config=sl.read_json(Path(config),{})
    provider=a._resolved_config.get('provider','host') if config else ('host' if getattr(a,'no_open',False) else 'builtin')
    a._provider=provider
    foreground = (not getattr(a, 'no_wait', False) and not getattr(a, 'no_open', False) and provider in ('playwright','builtin')
                  and os.environ.get('HEIDENG_BACKGROUND') != '1' and os.environ.get('JINGMAI_LINKER_BACKGROUND') != '1')
    if not foreground:
        return _cmd_ensure_shop(a)
    result=None
    try:
        result=_cmd_ensure_shop(a, getattr(a, 'timeout', 600))
    except KeyboardInterrupt:
        result={'ok':False,'status':'awaiting_auth','message':'用户结束等待，正在核对并收尾原任务。'}
    finally:
        snapshot=close_embedded_server()
    if snapshot and result:
        result['resourceCleanup']='completed' if snapshot.get('cleanupComplete',True) else 'pending'
    if snapshot and result and result.get('status') not in ('ready','mismatch'):
        if snapshot.get('status')=='success':
            result = {'ok':True,'status':'ready','officialReady':True,'webLoginStatus':'not-checked',
                    'profile':snapshot['profile'],'identity':snapshot.get('identity'),
                    'processRunning':False,'reconciledOriginal':True,'retryAllowed':False,
                    'resourceCleanup':result['resourceCleanup']}
            if snapshot.get('desktopShortcut'):
                result['desktopShortcut'] = snapshot['desktopShortcut']
        else:
            ended='paused' if snapshot.get('stage')=='paused' else snapshot.get('status','failed')
            if result.get('errorKind') in ('runtime-file-missing', 'tls-runtime-file-missing'):
                result['cliRuntimeError'] = result['errorKind']
            next_action = '原命令已收尾；同店再次ensure-shop先核对原Profile，不手工重发OAuth。'
            shop_query = getattr(a, 'shop', None) or snapshot.get('shopName') or ''
            if snapshot.get('errorKind') == 'callback_unknown' and snapshot.get('profile') and snapshot.get('id') and shop_query:
                next_action = (
                    f'原命令已收尾；同店再次 ensure-shop 会先只读核对原 Profile，不手工重发 OAuth。'
                    f'如确认商家未在授权页点确认且已超时，可执行 ensure-shop --shop "{shop_query}" '
                    f'--profile {snapshot["profile"]} --resume --job-id {snapshot["id"]} '
                    '核验无在途进程且官方未授权后安全收尾旧请求。'
                )
            elif snapshot.get('errorKind') == 'permission':
                next_action = '请核对授权页是否提示错误码 20033 或未开白；如未开通京麦 CLI 公测白名单，请按京东官方指引申请开通后再试。'
                result['hint'] = sl.permission_hint()
                if snapshot.get('message'):
                    result['message'] = snapshot['message']
            result.update(ok=False,status=ended,profile=snapshot.get('profile'),jobId=snapshot.get('id'),stage=snapshot.get('stage'),errorKind=snapshot.get('errorKind'),
                          processRunning=False,canLeave=True,retryAllowed=False,
                          nextAction=next_action)
    if snapshot and result and result.get('status') != 'ready':
        pending=pop_connection.pending_for(sl,snapshot.get('id')) if snapshot.get('id') else {}
        if snapshot.get('substage'):result.update(substage=snapshot['substage'],message=snapshot.get('message',''))
        if pending.get('jobId')==snapshot.get('id'):
            updated = {**pending,'stage':snapshot.get('stage'),'processRunning':False,'outcome':snapshot.get('errorKind')}
            if snapshot.get('browserProfileDir') and snapshot.get('browserChannel') in ('chrome','msedge','chromium'):
                updated.update(browserProfileDir=snapshot['browserProfileDir'], browserChannel=snapshot['browserChannel'])
            if sl.load_pending().get('jobId')==snapshot.get('id'):sl.save_pending(updated)
            else:pop_connection.index_pending(sl,updated)
    if getattr(a,'existing_browser_dir',None):return result
    return pop_connection.desktop_for_ready(result, sl.ensure_desktop_shortcut, readonly=getattr(a, 'no_auth', False))


def cmd_audit(a):
    blocker = _env_blockers()
    if blocker:
        return blocker
    return sl.audit(apply_aliases=not a.no_write)


def cmd_doctor(a):
    extra = {}
    if a.install_jdo:
        res = sl.install_jdo()
        extra["install"] = res
        if res.get("ok") and res.get("installed"):
            # 装好后直接初始化，让同事不用回头问下一步
            extra["init"] = sl.init_jdo()
            if not extra["init"].get("ok"):
                extra["install"] = sl._install_fail("init_failed", extra["init"].get("message", ""))
    elif a.init and sl.find_jdo():
        extra["init"] = sl.init_jdo()
    result = sl.doctor()
    result.update(extra)
    inst = extra.get("install") or {}
    if inst.get("ok") and result.get("ok"):
        result["nextStep"] = '环境已就绪。告诉 Agent 要连接的店名；需要登录时商家用京麦 App 扫网页二维码，之后自动衔接授权。'
    elif inst and not inst.get("ok"):
        result["ok"] = False
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Jingmai CLI shop linker client")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser('browser-check', help='用临时商家资料和本地空白页检查浏览器通道')
    p.add_argument('--channel', choices=('chrome','msedge','chromium'))
    p.set_defaults(func=cmd_browser_check)

    p = sub.add_parser('ensure-browser', help='用已核验的店铺 Profile 补接该店的专用网页与桌面入口')
    p.add_argument('--shop',required=True)
    p.add_argument('--profile',required=True)
    p.add_argument('--channel',choices=('chrome','msedge','chromium'))
    p.add_argument('--timeout',type=int,default=600)
    p.set_defaults(func=cmd_ensure_browser)

    for name, fn in (("ensure", cmd_ensure), ("state", cmd_state), ("job", cmd_job), ("cancel", cmd_cancel)):
        sub.add_parser(name).set_defaults(func=fn)

    p = sub.add_parser("resolve", help="店名/简称/venderId → profile（只读）")
    p.add_argument("--shop", required=True)
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("remember-alias", help="保存商家已明确确认的店铺简称")
    p.add_argument("--shop", required=True, help="官方店名或 venderId")
    p.add_argument("--alias", required=True)
    p.set_defaults(func=lambda args: sl.remember_confirmed_alias(args.shop, args.alias))

    p = sub.add_parser("ensure-shop", help="解析→可用即返回→否则授权→核验→登记")
    p.add_argument("--shop", required=True, help="店名、简称或明确 venderId；不把 shopId 当 venderId")
    p.add_argument("--profile", help="新店用的 Profile 名（默认自动生成）")
    p.add_argument("--timeout", type=int, default=600)
    p.add_argument("--no-auth", action="store_true", help="只解析，未授权也不发起授权")
    p.add_argument("--no-open", action="store_true", help="暂不打开页面，返回等待浏览器状态")
    p.add_argument("--no-wait", action="store_true", help="立即返回任务与阶段，由 Agent 短轮询")
    p.add_argument('--resume', action='store_true', help='先核验已有结果，再恢复同任务')
    p.add_argument('--channel', choices=('chrome','msedge','chromium'), help='首次内置网页登录使用本次指定的浏览器')
    p.add_argument('--job-id', help='配合 --resume、原 --profile 和原店铺叫法，核对这一笔授权；确认空任务后只释放原请求')
    p.add_argument('--confirmed-shop-name', help='用户确认的京麦官方店名；与原查询及 --resume 一起使用')
    p.add_argument('--fresh', action='store_true', help='明确放弃旧会话并新建任务；不用于普通网络中断恢复')
    p.add_argument('--existing-browser-dir',help='商家明确指定的已有独立 Chrome 用户数据目录，现场核店')
    p.add_argument('--browser-config', help='Agent 提供的非敏感浏览器适配配置文件')
    p.set_defaults(func=cmd_ensure_shop)

    p = sub.add_parser("audit", help="只读体检全部 Profile")
    p.add_argument("--no-write", action="store_true", help="不更新本机登记表（别名/主 Profile 标记）")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("doctor", help="检查/修复运行环境")
    p.add_argument("--install-jdo", action="store_true")
    p.add_argument("--init", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("connect", help="底层：发起授权并（默认）自动打开授权页")
    p.add_argument("--shop", default="")
    p.add_argument("--profile", default="")
    p.add_argument("--vender-id", default="")
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("wait")
    p.add_argument('--job-id', default='', help='显式绑定原任务，默认使用本任务pending')
    p.add_argument("--timeout", type=int, default=3)
    p.add_argument("--interval", type=float, default=2.0)
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser('login-completed', help='商家已说明扫码登录完成，用原任务的现有页面核对工作台')
    p.add_argument('--job-id', required=True)
    p.set_defaults(func=cmd_login_completed)

    p = sub.add_parser("verify")
    p.add_argument("--profile", required=True)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("shortcut")
    p.add_argument("--shop", required=True)
    p.add_argument("--profile", required=True)
    p.set_defaults(func=cmd_shortcut)

    args = parser.parse_args()
    from heideng_merchant import CloudFileUnavailable
    try:
        result = args.func(args)
        if (sys.platform == 'darwin' and args.func is cmd_ensure_shop
                and not getattr(args, 'no_wait', False) and os.environ.get('HEIDENG_BACKGROUND') != '1'
                and os.environ.get('JINGMAI_LINKER_BACKGROUND') != '1'
                and result.get('cliRuntimeError', result.get('errorKind')) in ('runtime-file-missing', 'tls-runtime-file-missing')):
            from heideng_merchant.cli_diagnostics import compare_connection_failure
            from heideng_merchant.state import merchant_home
            result = compare_connection_failure(result, merchant_home(), sl.find_jdo())
    except CloudFileUnavailable as exc:
        result = {'ok': False, **exc.receipt()}
    except Exception as exc:
        result = {"ok": False, "status": "error", "error": safe_text(exc)}
    sys.stdout.reconfigure(encoding="utf-8")
    if os.environ.get('HEIDENG_FEEDBACK_RUN'):
        from heideng_merchant import feedback
        feedback.connection_result(result,getattr(args,'_provider',None))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

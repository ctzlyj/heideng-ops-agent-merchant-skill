"""Standalone dependency installation only; no business flow or employee bootstrap."""
from __future__ import annotations
import json, os, re, subprocess, sys, venv
from pathlib import Path
from . import require_local
from .safety import SafetyError, clean_environment, file_sha, read_json, safe_join
from .state import FileLock

REQUIREMENT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_.-]+(?:,[A-Za-z0-9_.-]+)*\])?(?:[<>=!~]=?[A-Za-z0-9.*]+(?:,[<>=!~]=?[A-Za-z0-9.*]+)*)?')
DEFAULT_PYPI_INDEXES = (
    'https://pypi.org/simple',
    'https://pypi.tuna.tsinghua.edu.cn/simple',
    'https://mirrors.aliyun.com/pypi/simple',
    'https://mirrors.cloud.tencent.com/pypi/simple',
)
_RETRYABLE_PIP_STDERR = (
    'timed out', 'timeout', 'connection', 'ssl', 'certificate', 'retries', 'proxy',
    'network', 'unreachable', 'http', '403', '404', '500', '502', '503', '504',
    'could not fetch', 'no matching distribution', 'name or service not known', 'getaddrinfo',
)


def _pip_retryable_failure(result):
    stderr = getattr(result, 'stderr', None)
    if not isinstance(stderr, str) or not stderr.strip():
        return False
    lowered = stderr.lower()
    return any(token in lowered for token in _RETRYABLE_PIP_STDERR)

# Reserved child exits used only before starting a new local browser job. The
# outer dispatcher can then release its install lease to repair this runtime.
BROWSER_REPAIR_EXITS = {73: 'isolated-python', 74: 'greenlet', 75: 'cryptography', 76: 'playwright', 77: 'playwright-driver'}


def connection_python_problem(state):
    """Check the interpreter actually running linker.py, including native extensions."""
    if Path(sys.prefix).resolve() != (Path(state) / 'runtime-venv').resolve():
        return 73
    import importlib
    for code, module, symbol in ((74, 'greenlet', 'greenlet'),
                                 (75, 'cryptography.hazmat.primitives.asymmetric.ed25519', 'Ed25519PublicKey'),
                                 (76, 'playwright.sync_api', 'sync_playwright')):
        try:
            getattr(importlib.import_module(module), symbol)
        except (ImportError, OSError, AttributeError):
            return code
    # Detect missing shipped driver files without starting a second driver process.
    # Use the installed wheel's manifest so a different distribution layout is
    # left to the actual launch check.
    from importlib.metadata import PackageNotFoundError, distribution
    try:
        package = distribution('playwright')
    except PackageNotFoundError:
        return 76
    for member in package.files or ():
        if member.as_posix() in ('playwright/driver/node', 'playwright/driver/node.exe', 'playwright/driver/package/cli.js'):
            if not package.locate_file(member).is_file():
                return 77
    return None

def bridge_python(inherited=None):
    """Resolve existing 3.12 before isolation, without running business or login."""
    import shutil
    env = os.environ if inherited is None else inherited
    explicit = env.get('HEIDENG_MERCHANT_PYTHON312') or env.get('JDO_PYTHON312')
    if explicit:
        path = Path(explicit).resolve()
        if not path.is_file():raise SafetyError('merchant-python312-path-unavailable')
        return path  # Mature probe validates the actual interpreter version before using it.
    if sys.version_info[:2]==(3,12):return Path(sys.executable).resolve()
    candidates = [Path(sys.executable), Path(sys.base_prefix)/('python.exe' if os.name=='nt' else 'bin/python3.12')]
    if env.get('LOCALAPPDATA'):candidates.append(Path(env['LOCALAPPDATA'])/'Programs/Python/Python312/python.exe')
    found = shutil.which('python3.12', path=env.get('PATH'))
    if found:candidates.append(Path(found))
    if os.name == 'nt':
        try:
            proc = subprocess.run(['py','-3.12','-c','import sys;print(sys.executable)'], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if proc.returncode == 0:candidates.append(Path(proc.stdout.strip()))
        except (OSError, subprocess.SubprocessError):pass
    for path in dict.fromkeys(candidates):
        if not path.is_file():continue
        try:
            proc = subprocess.run([str(path),'-I','-c','import sys;print(sys.version_info[:2] == (3,12))'], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
            if proc.returncode == 0 and proc.stdout.strip() == 'True':return path.resolve()
        except (OSError, subprocess.SubprocessError):pass
    return None


def runtime_python(state):
    directory = Path(state)/'runtime-venv'
    path = directory/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    require_local(directory/'pyvenv.cfg',parents=True)
    require_local(path,parents=True)
    if directory.exists() and (not path.is_file() or not (directory/'pyvenv.cfg').is_file()):
        raise SafetyError('merchant-runtime-invalid')
    if path.is_file() and 'include-system-site-packages = false' not in (directory/'pyvenv.cfg').read_text(encoding='utf-8').lower():
        raise SafetyError('merchant-runtime-invalid')
    return path if path.is_file() else Path(sys.executable)

def requirements_for_sources(package_root, optional=None):
    if optional not in (None,"cutout","updates","connection-browser"):raise SafetyError("unknown-public-dependency-group")
    core = Path(package_root)/'requirements-updates.txt'
    update_requirements = core.read_text(encoding='utf-8').splitlines() if core.is_file() else []
    if optional == "updates": return update_requirements
    root = Path(package_root)/'mature' 
    requirements = set(update_requirements)
    for source in sorted(root.iterdir()) if root.is_dir() else []:
        if optional == 'connection-browser' and source.name != 'materials':
            continue
        metadata = read_json(source/'provenance.json', {})
        filenames=['requirements.txt']
        if optional=='cutout' and source.name=='materials':filenames.append('requirements-cutout.txt')
        for filename in filenames:
            record = metadata.get('files', {}).get(filename)
            if not record:
                continue
            path = safe_join(source,filename)
            if file_sha(path)!=record.get('sha256'):
                raise SafetyError('mature-requirements-modified')
            for line in path.read_text(encoding='utf-8-sig').splitlines():
                value = line.strip()
                if not value or value.startswith('#'):
                    continue
                if not REQUIREMENT.fullmatch(value):
                    raise SafetyError('standard-public-package-requirement-required')
                if optional == 'connection-browser' and re.split(r'[\[<>=!~]', value, 1)[0].lower() != 'playwright':
                    continue
                requirements.add(value)
    if optional == 'connection-browser' and not any(x.lower().startswith('playwright') for x in requirements):
        raise SafetyError('merchant-browser-runtime-requirements-unavailable')
    return sorted(requirements)

def _setup_process(command, environment, timeout, stage):
    # A detached Windows launcher may leave an invalid input handle. Never
    # make a dependency check or installer depend on the caller's console.
    try:
        return subprocess.run(command, env=environment, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=timeout, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except subprocess.TimeoutExpired:
        raise SafetyError('merchant-'+stage+'-timeout') from None
    except (OSError, subprocess.SubprocessError):
        raise SafetyError('merchant-'+stage+'-start-failed') from None


def ensure_core(state, package_root):
    """Prepare missing existing core deps transparently, not each invocation or any model key."""
    state=Path(state).resolve();environment=clean_environment(state/'runtime-home')
    code="""import sys
try:
    import httpx, requests, openpyxl, PIL, PyInstaller, playwright
except (ImportError, OSError):
    sys.exit(42)
"""
    def ready():
        result=_setup_process([str(runtime_python(state)),'-I','-B','-c',code],environment,30,'core-probe')
        if result.returncode not in (0,42):
            raise SafetyError('merchant-core-probe-failed')
        return result.returncode==0
    if ready():return {'status':'ready','prepared':False,'businessExecuted':False}
    prepare_runtime(state,package_root)
    if not ready():raise SafetyError('merchant-core-dependencies-unavailable')
    return {'status':'ready','prepared':True,'businessExecuted':False}


def reexec_update_runtime(state, argv=None):
    """Updates use the already prepared isolated cryptography; no package install or network."""
    if os.environ.get('HEIDENG_MERCHANT_UPDATE_RUNTIME')=='1':return None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        return None
    except ImportError:
        interpreter=runtime_python(state)
        if interpreter.resolve()==Path(sys.executable).resolve():raise SafetyError('merchant-update-runtime-cryptography-required')
        env=clean_environment(Path(state)/'runtime-home',os.environ)
        env.update(HEIDENG_MERCHANT_UPDATE_RUNTIME='1',HEIDENG_MERCHANT_HOME=str(Path(state).resolve()))
        return subprocess.call([str(interpreter),'-I','-B',str(Path(__file__).resolve().parents[1]/'scripts/merchant.py'),*(sys.argv[1:] if argv is None else argv)],env=env)


def reexec_browser_runtime(state, argv=None, script_rel='scripts/merchant.py'):
    """Switch Playwright/Pillow commands into prepared runtime-venv when invoked from host Python."""
    if os.environ.get('HEIDENG_MERCHANT_BROWSER_RUNTIME') == '1':
        return None
    try:
        import playwright.sync_api  # noqa: F401
        from PIL import Image  # noqa: F401
        return None
    except ImportError:
        interpreter = runtime_python(state)
        if interpreter.absolute() == Path(sys.executable).absolute():
            raise SafetyError('merchant-browser-runtime-playwright-required')
        env = clean_environment(Path(state) / 'runtime-home', os.environ)
        env.update(HEIDENG_MERCHANT_BROWSER_RUNTIME='1', HEIDENG_MERCHANT_HOME=str(Path(state).resolve()))
        script = Path(__file__).resolve().parents[1] / script_rel
        return subprocess.call([str(interpreter), '-I', '-B', '-X', 'utf8', str(script), *(sys.argv[1:] if argv is None else argv)], env=env)


def model_cache_environment(state):
    cache = Path(state).resolve()/'model-cache'
    return {'REMBG_HOME': str(cache/'rembg'), 'U2NET_HOME': str(cache/'u2net')}


def prepare_cutout_weights(state, package_root):
    """Prepare the reviewed Lite artifact through the mature offline entry; no shop or paid API."""
    state = Path(state).resolve()
    root = Path(package_root).resolve()
    script = root/'mature/materials/scripts/jd_material_agent.py'
    # Use the isolated entry that supplies the installed package namespace.
    # Pass only the cache and installation paths, never shop or model credentials.
    environment = clean_environment(state/'runtime-home')
    environment.update(HEIDENG_MERCHANT_HOME=str(state), HEIDENG_MERCHANT_PACKAGE=str(root),
                       **model_cache_environment(state))
    command = [str(runtime_python(state)), '-I', '-B', '-X', 'utf8', str(root/'scripts/mature_entry.py'),
               str(script), 'prepare-cutout', '--download']
    result = _setup_process(command,environment,900,'cutout-weight-preparation')
    if result.returncode:
        raise SafetyError('merchant-cutout-weight-preparation-failed')
    try:
        payload = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        raise SafetyError('merchant-cutout-weight-preparation-receipt-invalid') from None
    if payload.get('status') != 'prepared' or payload.get('model') != 'birefnet-general-lite':
        raise SafetyError('merchant-cutout-weight-preparation-receipt-invalid')
    return {'status':'prepared','model':payload['model'],'modelBytes':payload.get('modelBytes'),
            'sha256':payload.get('sha256'),'businessOrPaidCalls':False,'downloadDuringMerchantWrites':False}


def prepare_runtime(state, package_root, optional=None):
    state = Path(state).resolve()
    directory = safe_join(state,'runtime-venv')
    requirements = requirements_for_sources(package_root, optional)
    if not requirements:
        return {'status':'not-required','independent':True}
    with FileLock(state/'install.lock'):
        if not directory.is_dir():
            # EnvBuilder's default ensurepip invocation inherits standard input.
            venv.EnvBuilder(with_pip=False, system_site_packages=False).create(directory)
        interpreter = runtime_python(state)
        environment = clean_environment(state/'runtime-home')
        environment.update(PIP_CONFIG_FILE=os.devnull,PIP_DISABLE_PIP_VERSION_CHECK='1',PYTHONIOENCODING='utf-8')
        if optional == 'connection-browser':
            # Another host task may have completed the repair while this caller
            # was releasing its read lease. Verify the actual venv before pip.
            probe = ('import sys; sys.path.insert(0, sys.argv[1]); '
                     'from heideng_merchant.runtime_dependencies import connection_python_problem; '
                     'sys.exit(connection_python_problem(sys.argv[2]) or 0)')
            ready = _setup_process([str(interpreter), '-I', '-B', '-c', probe, str(Path(package_root).resolve()), str(state)],
                                   environment, 30, 'browser-probe')
            if ready.returncode == 0:
                return {'status':'ready','interpreter':str(interpreter),'dependencyScope':optional,'businessOrPaidCalls':False}
        repair = ['--force-reinstall'] if optional == 'connection-browser' else []
        pip_check = _setup_process([str(interpreter),'-I','-B','-c',
            'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec("pip") else 42)'],
            environment, 30, 'pip-probe')
        if pip_check.returncode == 42:
            boot = _setup_process([str(interpreter),'-I','-m','ensurepip','--upgrade','--default-pip'],
                                  environment, 150, 'pip-bootstrap')
            if boot.returncode:
                raise SafetyError('merchant-pip-bootstrap-failed')
        elif pip_check.returncode:
            raise SafetyError('merchant-pip-probe-failed')
        succeeded_index = None
        for index in DEFAULT_PYPI_INDEXES:
            command = [str(interpreter), '-I', '-m', 'pip', '--isolated', '--no-input', '--disable-pip-version-check', 'install', '--index-url', index, '--only-binary=:all:', '--no-cache-dir', '--retries', '2', '--timeout', '30', *repair, *requirements]
            try:
                result = _setup_process(command, environment, 900, 'public-dependency-install')
            except SafetyError as error:
                if str(error) == 'merchant-public-dependency-install-timeout':
                    continue
                raise
            if result.returncode == 0:
                succeeded_index = index
                break
            if not _pip_retryable_failure(result):
                raise SafetyError('merchant-public-dependency-install-failed')
        if succeeded_index is None:
            raise SafetyError('merchant-public-dependency-install-failed')
        # Pip exit alone does not prove the isolated source dependencies import.
        names = sorted({re.split(r'[\[<>=!~]', value, maxsplit=1)[0] for value in requirements})
        mapping = {'pillow':'PIL','openpyxl':'openpyxl','requests':'requests','numpy':'numpy','opencv-python':'cv2','pyinstaller':'PyInstaller','httpx':'httpx','rembg':'rembg','playwright':'playwright'}
        probe = "import sys,json,importlib,importlib.metadata as m;d=json.loads(sys.argv[1]);[m.version(x) for x in d['names']];[importlib.import_module(x) for x in d['imports']]"
        inputs = json.dumps({'names':names,'imports':[mapping[x.lower()] for x in names if x.lower() in mapping]})
        # First import of the optional CPU segmentation stack can compile its
        # kernels. Keep the ordinary core probe short and never skip validation.
        deadline = 300 if optional == 'cutout' else 60
        check = _setup_process([str(interpreter), '-I', '-c', probe, inputs], environment, deadline, 'dependency-import')
        if check.returncode:
            raise SafetyError('merchant-isolated-dependency-import-failed')
    return {'status':'prepared','interpreter':str(interpreter),'independent':True,'index':succeeded_index,'businessOrPaidCalls':False,'dependencyScope':{'cutout':'core-plus-cutout','connection-browser':'connection-browser'}.get(optional,'core-only')}

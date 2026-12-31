"""Filesystem, environment and output boundaries; standard library only."""
from __future__ import annotations
import json, os, re, stat, subprocess, sys, tempfile, time
from pathlib import Path
from . import require_local

class SafetyError(RuntimeError): pass

def is_linked(path):
 try:metadata=Path(path).lstat()
 except FileNotFoundError:return False
 return stat.S_ISLNK(metadata.st_mode) or bool(getattr(metadata,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400))

RESERVED={'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}

def safe_join(root: Path, relative: str) -> Path:
 root=Path(root).absolute()
 if not isinstance(relative,str) or not relative or relative.startswith('/') or any(c in relative for c in ('\\',':','%','\x00')):raise SafetyError('unsafe-relative-path')
 parts=relative.split('/')
 if any(p in ('','.', '..') or p!=p.rstrip(' .') or any(ord(c)<32 for c in p) or p.split('.')[0].upper() in RESERVED for p in parts):raise SafetyError('unsafe-relative-path')
 if is_linked(root):raise SafetyError('linked-root')
 require_local(root)
 current=root
 for part in parts:
  current=current/part
  if is_linked(current):raise SafetyError('linked-path')
  require_local(current)
 try:current.resolve().relative_to(root.resolve())
 except ValueError:raise SafetyError('path-escape') from None
 return current

def clean_environment(home:Path, inherited:dict|None=None) -> dict:
 source=os.environ if inherited is None else inherited
 allowed=('SystemRoot','SystemDrive','WINDIR','ProgramFiles','ProgramFiles(x86)','PATH','PATHEXT','TEMP','TMP','LANG')
 # Windows host dictionaries commonly uppercase keys. Keep only the same safe OS allowlist.
 lookup={str(k).casefold():v for k,v in source.items()} if os.name=='nt' else source
 result={key:lookup[key.casefold() if os.name=='nt' else key] for key in allowed if (key.casefold() if os.name=='nt' else key) in lookup}
 if os.name=='nt':
  for key in ('SystemRoot','WINDIR'):
   if not result.get(key) and os.environ.get(key):result[key]=os.environ[key]
 home=Path(home).resolve()
 result.update(HOME=str(home),USERPROFILE=str(home),APPDATA=str(home/'AppData'/'Roaming'),LOCALAPPDATA=str(home/'AppData'/'Local'),PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
 return result

_SENSITIVE_GENERAL = r'authorization|cookie|token|secret|password|api[_-]?key|credential|pt[_-]?(?:key|pin)'
_SENSITIVE_ALIASES = r'thor|eid|fp|sso_ticket|tgt|device_id|deviceId|signature'
_SENSITIVE = _SENSITIVE_GENERAL+r'|(?:^|_)(?:'+_SENSITIVE_ALIASES+r')(?:_|$)'
_STRING_SENSITIVE = _SENSITIVE_GENERAL+r'|(?<![A-Za-z0-9])(?:'+_SENSITIVE_ALIASES+r')(?:_[A-Za-z0-9_]*)?'

_PUBLIC_BOOLEAN_FIELDS={'authorizationOutcomeUnknown','authorizationStarted','credentialExecutionAvailable'}

def redact(value,secrets=()):
 if isinstance(value,dict):
  return {(redact(k,secrets) if isinstance(k,str) else k):('[REDACTED]' if re.search(_SENSITIVE,str(k),re.I) and not (k in _PUBLIC_BOOLEAN_FIELDS and type(v) is bool) else redact(v,secrets)) for k,v in value.items()}
 if isinstance(value,(list,tuple)):return [redact(v,secrets) for v in value]
 if not isinstance(value,str):return value
 # JSON in scalar business fields must use the same key rules as dictionaries,
 # including escaped keys and nested JSON. Preserve ordinary text byte-for-byte.
 if value.lstrip().startswith(('{','[')):
  try:
   decoded=json.loads(value)
   cleaned=redact(decoded,secrets)
   if cleaned!=decoded:return json.dumps(cleaned,ensure_ascii=False,separators=(',',':'))
  except (ValueError,TypeError):pass
  except RecursionError:return '[REDACTED]'
 for secret in secrets:
  if secret:value=value.replace(secret,'[REDACTED]')
 value=re.sub(r'(?i)Bearer\s+[^\s,;\"\x27]+','Bearer [REDACTED]',value)
 value=re.sub(r'(?i)('+_STRING_SENSITIVE+r')[\"\']?\s*[:=]\s*[^\n;]+',lambda m:m.group(1)+'=[REDACTED]',value)
 return value

def _file_stamp(path):
 try: entry=path.lstat()
 except FileNotFoundError: return None
 return (entry.st_dev,entry.st_ino,entry.st_size,entry.st_mtime_ns,entry.st_mode)


def _install_json(temp,destination,stamp):
 """Only retry moving the same fsynced local file. Never repeat a business operation."""
 previous=_file_stamp(destination)
 delays=(.025,.05,.1,.2,.4)
 for index in range(len(delays)+1):
  try:
   os.replace(temp,destination)
   return
  except OSError as error:
   if getattr(error,'winerror',None) not in (5,32,33) or index==len(delays):raise
   time.sleep(delays[index])
   require_local(destination,parents=True)
   if _file_stamp(temp)!=stamp or _file_stamp(destination)!=previous:raise


def atomic_json(destination:Path,value):
 destination=require_local(destination,parents=True);destination.parent.mkdir(parents=True,exist_ok=True)
 raw=json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n'
 descriptor,name=tempfile.mkstemp(prefix='.'+destination.name+'.',suffix='.tmp',dir=destination.parent)
 temp=Path(name)
 stamp=None
 try:
  with os.fdopen(descriptor,'w',encoding='utf-8') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
  stamp=_file_stamp(temp)
  if stamp is None:raise FileNotFoundError(temp)
  _install_json(temp,destination,stamp)
 finally:
  try:
   if stamp is None or _file_stamp(temp)==stamp:temp.unlink()
  except FileNotFoundError:pass

def read_json(path:Path,default=None):
 require_local(path,parents=True)
 target=Path(path)
 if not target.is_file():return default
 delays=(.025,.05,.1,.2)
 for index in range(len(delays)+1):
  try:return json.loads(target.read_text(encoding='utf-8-sig'))
  except OSError as error:
   if getattr(error,'winerror',None) not in (5,32,33) or index==len(delays):raise SafetyError('invalid-state-json') from None
   time.sleep(delays[index])
  except ValueError:raise SafetyError('invalid-state-json') from None

def file_sha(path:Path):
 import hashlib
 require_local(path)
 digest=hashlib.sha256()
 with Path(path).open('rb') as stream:
  for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
 return digest.hexdigest()


_WIN_DETACHED_PROCESS = 0x00000008
_WIN_CREATE_NEW_CONSOLE = 0x00000010
_WIN_CREATE_NEW_PROCESS_GROUP = 0x00000200
_WIN_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_WIN_CREATE_NO_WINDOW = 0x08000000


def windows_no_window_flags(flags: int = 0, *, detached_group: bool = True, breakaway: bool = False) -> int:
    """Build Win32 creationflags for silent background workers without DETACHED_PROCESS.

    Per Microsoft CreateProcess docs, DETACHED_PROCESS (0x00000008) overrides CREATE_NO_WINDOW
    and causes venvlauncher (runtime-venv\\Scripts\\python.exe) to spawn a visible Windows
    Terminal console on Windows 11 DefTerm that fails with 0x800700e8 on quick exit.
    """
    if os.name != 'nt':
        return 0
    cleaned = int(flags or 0) & ~(_WIN_DETACHED_PROCESS | _WIN_CREATE_NEW_CONSOLE)
    cleaned |= getattr(subprocess, 'CREATE_NO_WINDOW', _WIN_CREATE_NO_WINDOW)
    if detached_group:
        cleaned |= getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', _WIN_CREATE_NEW_PROCESS_GROUP)
    if breakaway:
        cleaned |= _WIN_CREATE_BREAKAWAY_FROM_JOB
    return cleaned


def background_subprocess_kwargs(*, breakaway: bool = False, hide_window: bool = True) -> dict:
    """Cross-platform kwargs for silent background workers (zero console flash / zero DefTerm popup)."""
    if os.name != 'nt':
        return {'start_new_session': True}
    kwargs: dict = {'creationflags': windows_no_window_flags(detached_group=True, breakaway=breakaway)}
    if hide_window and hasattr(subprocess, 'STARTUPINFO'):
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= getattr(subprocess, 'STARTF_USESHOWWINDOW', 0x00000001)
        startup.wShowWindow = getattr(subprocess, 'SW_HIDE', 0)
        kwargs['startupinfo'] = startup
    return kwargs


def background_python(executable: str | Path | None = None) -> str:
    """Prefer sibling pythonw.exe on Windows for pure console-less workers, falling back to python.exe."""
    exe = Path(executable or sys.executable)
    if os.name == 'nt' and exe.name.lower() == 'python.exe':
        pyw = exe.with_name('pythonw.exe')
        try:
            if pyw.is_file() and not is_linked(pyw):
                return str(pyw)
        except OSError:
            pass
    return str(exe)

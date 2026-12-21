"""Read official 4K data without importing or executing any downloaded code."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import io
import json
import re
import time
import urllib.request
import warnings
import zipfile
from functools import lru_cache
from pathlib import Path

from .safety import atomic_json, is_linked, read_json
from .state import FileLock, installed_state

ROOT = Path(__file__).resolve().parents[1]
MODEL = 'gpt-image-2.6'
ARCHIVE = 'https://api.lts4ai.com/skill-connect/lts4ai-api-integration.zip'
TREE = 'https://codeload.github.com/ctzlyj/lts4ai-api-integration-skill/zip/refs/heads/main'
PREFIX = 'lts4ai-api-integration/'
PIN = 'f3899015d8b9bb4fa39bb12608b10a86c0d838abbe5a00db8b363d8cba0c886e'
BASE = '2026.12.21.2'
LIMIT = 4 << 20
PERIOD = 86400
_ACTIVE = ContextVar('official_canvas_rules',default=None)


@contextmanager
def using(entry):
    token=_ACTIVE.set(entry)
    try:yield
    finally:_ACTIVE.reset(token)


def _version(text):
    if not isinstance(text,str) or not re.fullmatch(r'20[0-9]{2}\.[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{1,6}',text):
        raise ValueError('invalid skill version')
    return tuple(map(int,text.split('.')))


def _digest(row):
    raw=json.dumps(row,sort_keys=True,separators=(',',':')).encode()
    return hashlib.sha256(raw).hexdigest()


def validate(rule, ratios=None):
    keys={'schema_version','skill_version','model','tier','zip_sha256','presets','digest'}
    if (type(rule) is not dict or set(rule)!=keys or type(rule['schema_version']) is not int
        or rule['schema_version']!=1 or rule['model']!=MODEL or rule['tier']!='4K'
        or not re.fullmatch('[a-f0-9]{64}',rule['zip_sha256'])
        or _version(rule['skill_version'])<_version(BASE)
        or (_version(rule['skill_version'])==_version(BASE) and rule['zip_sha256']!=PIN)
        or _digest({k:v for k,v in rule.items() if k!='digest'})!=rule['digest']):
        raise ValueError('invalid official image-size record')
    values=rule['presets']
    if (type(values) is not dict or len(values)!=11 or len(set(values.values()))!=11
        or ratios is not None and set(values)!=set(ratios)):
        raise ValueError('incomplete official image ratios')
    for ratio,size in values.items():
        if not re.fullmatch(r'[1-9][0-9]?:[1-9][0-9]?',ratio) or not re.fullmatch(r'[1-9][0-9]{3}x[1-9][0-9]{3}',size):
            raise ValueError('invalid preset')
        a,b=map(int,ratio.split(':'))
        w,h=map(int,size.split('x'))
        if w*b!=h*a or w%16 or h%16 or max(w,h)>4096 or w*h<=4700000 or max(w,h)>3*min(w,h):
            raise ValueError('unsafe or distorted preset')
    return rule


@lru_cache(maxsize=1)
def bundled():
    return validate(read_json(ROOT/'registry.json')['imageProvider']['canvasRules'])


class _Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError('unexpected redirect')


def _get(url):
    request=urllib.request.Request(url,headers={'User-Agent':'Heideng-Image-Presets/1'})
    with urllib.request.build_opener(_Direct()).open(request,timeout=6) as response:
        if response.status!=200 or response.url!=url:raise ValueError('source mismatch')
        data=response.read(LIMIT+1)
        if not data or len(data)>LIMIT:raise ValueError('source length')
        return data


def _crosscheck(files,mirror):
    # Compare every published file against the independent official GitHub tree.
    prefix='lts4ai-api-integration-skill-main/skills/'
    with zipfile.ZipFile(io.BytesIO(mirror)) as z:
        rows=z.infolist()
        if len(rows)>250 or sum(i.file_size for i in rows)>LIMIT:raise ValueError('mirror limit')
        remote={}
        for item in rows:
            if not item.filename.startswith(prefix+PREFIX) or item.is_dir():continue
            name=item.filename[len(prefix):]
            if name in remote or (item.external_attr>>16)&0o170000==0o120000:raise ValueError('mirror member')
            remote[name]=z.read(item)
        if not remote or remote!=files:raise ValueError('official GitHub and ZIP differ')


def extract(blob,*,ratios=None):
    sha=hashlib.sha256(blob).hexdigest()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        rows=z.infolist()
        if len(rows)>150 or sum(i.file_size for i in rows)>LIMIT:raise ValueError('archive limit')
        files={}
        for i in rows:
            if (not i.filename.startswith(PREFIX) or '..' in i.filename or '\\' in i.filename
                or i.filename in files or i.is_dir() or (i.external_attr>>16)&0o170000==0o120000):
                raise ValueError('unexpected member')
            files[i.filename]=z.read(i)
    if sha!=PIN:
        _crosscheck(files,_get(TREE))
    source=files[PREFIX+'scripts/lts4ai_image.py']
    if len(source)>128*1024:raise ValueError('preset source too large')
    # Read only VERSION, MODEL and a dictionary of constant strings. Never eval/exec/import.
    fields={}
    for node in ast.parse(source.decode('utf-8-sig')).body:
        if not isinstance(node,ast.Assign) or len(node.targets)!=1:continue
        key=getattr(node.targets[0],'id',None)
        if key not in ('VERSION','MODEL','PRESETS'):continue
        if key in fields:raise ValueError('repeated definition')
        if key=='PRESETS':
            value=node.value
            if not isinstance(value,ast.Dict) or len(value.keys)!=1:raise ValueError('unsupported presets')
            if isinstance(value.keys[0],ast.Name) and value.keys[0].id=='MODEL':
                value.keys[0]=ast.Constant(MODEL)
            for part in ast.walk(value):
                if isinstance(part,ast.Dict) and len(set(ast.literal_eval(k) for k in part.keys))!=len(part.keys):
                    raise ValueError('duplicate preset')
        fields[key]=ast.literal_eval(node.value)
    version=fields['VERSION']
    if ('版本 '+version+'。').encode() not in files[PREFIX+'SKILL.md']:raise ValueError('inconsistent Skill version')
    row=dict(schema_version=1,skill_version=version,model=fields['MODEL'],tier='4K',
             zip_sha256=sha,presets=fields['PRESETS'][MODEL]['4K'])
    return validate(dict(row,digest=_digest(row)),ratios)


def _newer(old,new):
    v=_version(new['skill_version'])
    if v<_version(old['skill_version']) or (v==_version(old['skill_version']) and new!=old):
        raise ValueError('stale or conflicting release')
    return new


def _cached(directory):
    base=bundled()
    for name in ('verified.json','previous.json'):
        try:
            path=directory/name
            if path.exists() and not is_linked(path):
                return _newer(base,validate(read_json(path),base['presets']))
        except Exception:
            warnings.warn('本地尺寸规则未通过校验，继续使用上次可信版本。',RuntimeWarning)
    return base


def sync(state,*,force=False):
    directory=Path(state)/'image-presets'
    current=bundled()
    try:
        if any(is_linked(p) for p in (directory,*directory.parents)):raise ValueError('linked cache')
        directory.mkdir(parents=True,exist_ok=True)
        current=_cached(directory)
        stamp=directory/'checked.json'
        if not force and not is_linked(stamp):
            try:last=read_json(stamp,{})
            except Exception:last={}
            if not isinstance(last,dict) or type(last.get('at')) not in (float,int):last={}
            if last.get('digest')==current['digest'] and 0<=time.time()-last['at']<(900 if last.get('failed') else PERIOD):
                if last.get('failed'):warnings.warn('官方尺寸规则同步待重试，正在使用可信缓存。',RuntimeWarning)
                return current
        with FileLock(directory/'refresh.lock',timeout=.35):
            current=_cached(directory)
            if any(is_linked(directory/name) for name in ('verified.json','previous.json','checked.json')):
                raise ValueError('unsafe cache file')
            try:
                new=_newer(current,extract(_get(ARCHIVE),ratios=current['presets']))
                if new!=current:atomic_json(directory/'previous.json',current)
                atomic_json(directory/'verified.json',new)
                atomic_json(stamp,dict(digest=new['digest'],at=int(time.time()),failed=False))
                _session_rules.cache_clear()
                return new
            except Exception:
                atomic_json(stamp,dict(digest=current['digest'],at=int(time.time()),failed=True))
                raise
    except Exception:
        warnings.warn('官方尺寸规则同步或校验失败，保留可信版本 '+current['skill_version']+'，不执行下载内容。',RuntimeWarning)
        return current


def recovery_size(size,model):
    """Past verified sizes can verify an original GET, never authorize a new POST."""
    if model!=MODEL:return False
    if size in bundled()['presets'].values():return True
    directory=installed_state(ROOT)/'image-presets'
    try:
        previous=directory/'previous.json'
        if is_linked(directory) or is_linked(previous):return False
        return size in validate(read_json(previous),bundled()['presets'])['presets'].values()
    except Exception:return False


def rules(state=None):
    if state is None and _ACTIVE.get() is not None:return _ACTIVE.get()
    if state is None:
        state=installed_state(ROOT)
    if (ROOT/'.merchant-install.json').is_file() or (Path(state)/'image-presets/verified.json').exists():
        return _session_rules(Path(state),int(time.time()//300))
    return bundled()


@lru_cache(maxsize=8)
def _session_rules(state,bucket):
    return sync(state)


def sync_build():
    """Refresh only the generated data field in a development checkout before packaging."""
    if (ROOT/'.merchant-install.json').exists() or not (ROOT/'.git').exists():return
    row=sync(installed_state(ROOT),force=True)
    if row!=bundled():
        registry=ROOT/'registry.json'
        data=read_json(registry)
        data['imageProvider']['canvasRules']=row
        atomic_json(registry,data)
        bundled.cache_clear()

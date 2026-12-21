"""Bounded retention for verified program copies. Never traverse merchant data."""
import hashlib
import re
import time
from pathlib import Path
from . import SKILL_NAME, VERSION
from .distribution import (RECEIPT, MANIFEST, _backup_roots, _validate_manifest, admissible_file,
                           busy, install_digest, validate_archive, verify_install, version_key)
from .safety import atomic_json, file_sha, is_linked, read_json, SafetyError
from .state import FileLock

KEEP = 2
BACKUP = re.compile(r'\.'+re.escape(SKILL_NAME)+r'\.backup-[0-9a-f]{32}')
SNAPSHOT = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{16}')
ZIP = re.compile(r'merchant-([0-9]+\.[0-9]+\.[0-9]+)-([0-9a-f]{12})\.zip')


def _plain(path):
    return (path.is_absolute() and '..' not in path.parts
            and not any(is_linked(p) for p in (path,*path.parents)) and path.resolve()==path)


def _program(path,state):
    """Allow only intact installer files. Never rely on the name of a directory."""
    if not _plain(path) or path.is_mount() or is_linked(path/RECEIPT):return
    info=read_json(path/RECEIPT,{})
    if info.get('skill')!=SKILL_NAME or info.get('stateRoot')!=str(state):return
    install_digest(info)
    expected=info['files']
    if not isinstance(expected,dict) or not {MANIFEST,'VERSION','SKILL.md'}<=expected.keys():return
    if not all(admissible_file(name) for name in expected):return
    return info


def _remove(path,info,state,parent):
    if path.parent!=parent or not _plain(parent) or _program(path,state)!=info:return False
    files=[]
    dirs=[]
    raw={}
    # An extra log, altered module, symlink, junction or unknown file protects the copy.
    for item in path.rglob('*'):
        if is_linked(item):return False
        if item.is_dir():
            if item.is_mount():return False
            dirs.append(item)
            continue
        if not item.is_file():return False
        name=item.relative_to(path).as_posix()
        if name==RECEIPT:continue
        if name in info['files']:
            if item.stat().st_size>16*1024*1024:return False
            raw[name]=item.read_bytes()
            if hashlib.sha256(raw[name]).hexdigest()!=info['files'][name]:return False
        elif not (item.parent.name=='__pycache__' and item.suffix in ('.pyc','.pyo')
                  and re.fullmatch(r'[\w-]+\.(?:cpython|pypy)-[\w.-]+\.py[co]',item.name)):
            return False
        files.append(item)
    if set(raw)!=set(info['files']) or _validate_manifest(raw)[0]['version']!=info['version']:return False
    if not _plain(path) or any(is_linked(p) for p in dirs):return False
    # File-by-file removal cannot sweep new files that appeared during validation.
    for item in files:item.unlink()
    for item in sorted(dirs,key=lambda p:len(p.parts),reverse=True):item.rmdir()
    (path/RECEIPT).unlink()
    path.rmdir()
    return True


def _pins(root):
    directory=root/'usage'
    if not _plain(directory):raise SafetyError('unsafe-usage')
    pins=set()
    for path in directory.glob('*.json'):
        if is_linked(path):raise SafetyError('unsafe-usage')
        row=read_json(path)
        if type(row.get('active')) is not bool:raise SafetyError('unknown-usage')
        if row['active'] or row.get('recoveryReceipt'):
            pins.add(Path(row['packageRoot']).resolve())
    return pins


def _trim(roots,state,version,previous,pins,stats,*,snapshots=False):
    found=[]
    for parent in roots:
        if not _plain(parent) or not parent.is_dir() or parent.is_mount():continue
        for entry in parent.iterdir():
            if not (SNAPSHOT if snapshots else BACKUP).fullmatch(entry.name):continue
            if not _plain(entry) or not entry.is_dir():continue
            path=entry/SKILL_NAME if snapshots else entry
            if path in pins:continue
            try:
                info=_program(path,state)
                if not info:continue
                if snapshots and (entry.name!=info['version']+'-'+install_digest(info)[:16]
                                  or set(entry.iterdir())!={path}):continue
                key=version_key(info['version'])
                if key>=version:continue
                found.append((path==previous,key,entry.stat().st_mtime_ns,path,info,parent))
            except (KeyError,TypeError,ValueError,OSError,RuntimeError,AttributeError):
                stats['skipped']+=1
    for _,_,_,path,info,parent in sorted(found,key=lambda x:x[:3],reverse=True)[KEEP:]:
        if path==previous or path in pins:continue
        try:
            if _remove(path,info,state,path.parent if snapshots else parent):
                if snapshots:path.parent.rmdir()
                stats['snapshots' if snapshots else 'backups']+=1
            else:stats['skipped']+=1
        except (KeyError,ValueError,OSError,RuntimeError,TypeError):
            stats['skipped']+=1


def _zips(root,receipt,pending,stats):
    folder=root/'candidates'
    if not _plain(folder) or not folder.is_dir():return
    for item in folder.glob('*.zip'):
        m=ZIP.fullmatch(item.name)
        if not m or item.stem==pending or not _plain(item) or not item.is_file():continue
        if version_key(m[1])>version_key(receipt['version']):continue
        try:
            if item.stat().st_size>64*1024*1024:continue
            digest=file_sha(item)
            if digest[:12]!=m[2]:continue
            manifest,raw=validate_archive(item)
            if manifest['version']!=m[1]:continue
            if m[1]==receipt['version'] and digest!=receipt.get('archiveSha256'):
                if hashlib.sha256(raw[MANIFEST]).hexdigest()!=receipt.get('sourceManifestSha256'):continue
            if _plain(item) and item.parent==folder:
                item.unlink()
                stats['candidates']+=1
        except (KeyError,ValueError,OSError,RuntimeError,TypeError):
            stats['skipped']+=1


def collect(state):
    from .update_client import area,settings,active_usage
    stats=dict(candidates=0,backups=0,snapshots=0,skipped=0,status='deferred')
    try:
        root=area(state)
        state=Path(state).resolve()
        with FileLock(root/'usage.lock',timeout=.2),FileLock(state/'install.lock',timeout=.2),FileLock(root/'snapshots.lock',timeout=.2):
            if active_usage(state) or busy(state) or (state/'install-journal.json').exists():return stats
            current=settings(state)
            target=Path(current['target'])
            history=read_json(state/'install-history.json',{})
            if not _plain(target) or history.get('target')!=str(target):return stats
            live=verify_install(target)
            if not live['valid'] or live['receipt'].get('stateRoot')!=str(state) or history.get('version')!=live['version']:return stats
            version=version_key(live['version'])
            previous=Path(history['previous']).resolve() if history.get('previous') else None
            pins=_pins(root)
            _zips(root,live['receipt'],(current.get('candidate') or {}).get('id'),stats)
            _trim(_backup_roots(target,state),state,version,previous,pins,stats)
            _trim([root/'versions'],state,version,previous,pins,stats,snapshots=True)
            stats.update(status='checked',version=live['version'],at=int(time.time()))
            atomic_json(root/'cleanup.json',stats)
    except Exception:pass  # Uncertain ownership or a busy machine must never fail the install.
    return stats


def due(state):
    try:
        last=read_json(Path(state)/'updates/cleanup.json',{})
        return last.get('version')!=VERSION or last.get('at',0)<time.time()-7*86400
    except Exception:return False

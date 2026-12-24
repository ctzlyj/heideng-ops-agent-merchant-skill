"""Verified standalone installs, immutable receipts and recoverable switches."""
from __future__ import annotations
import hashlib,json,os,re,shutil,stat,tempfile,time,uuid,zipfile
from pathlib import Path
from . import SKILL_NAME,require_local
from .safety import is_linked,SafetyError,safe_join,file_sha,atomic_json,read_json
from .state import FileLock

MAX_BYTES=64*1024*1024
MANIFEST='package-manifest.json'
RECEIPT='.merchant-install.json'

def admissible_file(name):
 if name in {'SKILL.md','VERSION','README.md','NOTICE.md','registry.json','install.py','package-files.json','requirements-updates.txt','updates/trust.json','maintenance/shared-pop.json',MANIFEST}:return True
 if re.fullmatch(r'(?:heideng_merchant|scripts)/[a-zA-Z0-9_-]+\.py|references/[a-zA-Z0-9_-]+\.md',name):return True
 parts=name.split('/')
 if len(parts)<3 or parts[0]!='mature' or parts[1] not in {'connection','materials','listing','collection','comparison','diagnosis','refresh','video','psd'}:return False
 # Path safety remains safe_join's responsibility; binary templates need their original Unicode names.
 return Path(name).name=='LICENSE' or Path(name).suffix.lower() in {'.py','.md','.json','.mjs','.js','.txt','.xlsx','.csv','.ps1','.sh','.svg','.html','.cjs'}

def version_key(value):
 if not isinstance(value,str) or not re.fullmatch(r'\d+\.\d+\.\d+',value):raise SafetyError('invalid-version')
 return tuple(map(int,value.split('.')))

def source_files(source):
 source=require_local(source,parents=True).resolve();files={};mature_hashes={}
 declaration=read_json(safe_join(source,'package-files.json'))
 if declaration is not None:
  if declaration.get('schemaVersion')!=1 or not isinstance(declaration.get('files'),list):raise SafetyError('invalid-package-declaration')
  candidates=[*declaration['files'],'package-files.json']
  mature=safe_join(source,'mature')
  if mature.exists():
   for component in sorted(mature.iterdir()):
    if not component.is_dir() or is_linked(component):raise SafetyError('linked-mature-source')
    metadata=read_json(safe_join(component,'provenance.json'))
    if not isinstance(metadata,dict) or metadata.get('license') not in {'MIT','owner-authorized-distribution'}:raise SafetyError('mature-distribution-permission-required')
    if metadata.get('license')=='owner-authorized-distribution':
     permission=metadata.get('permissionRecord')
     if not permission or permission not in metadata.get('files',{}):raise SafetyError('mature-distribution-permission-record-required')
    for rel,record in metadata.get('files',{}).items():
     path=safe_join(component,rel)
     if not path.is_file():raise SafetyError('mature-source-modified')
     name=path.relative_to(source).as_posix()
     mature_hashes[name]=record.get('sha256')
     candidates.append(name)
    candidates.append((component/'provenance.json').relative_to(source).as_posix())
  total=0
  for name in sorted(set(candidates)):
   path=safe_join(source,name)
   if is_linked(path) or not path.is_file() or not admissible_file(name):raise SafetyError('unapproved-distribution-file')
   limit=min(16*1024*1024,MAX_BYTES-total)
   with path.open('rb') as stream:data=stream.read(limit+1)
   if len(data)>limit:raise SafetyError('expanded-package-too-large')
   total+=len(data)
   if name in mature_hashes and hashlib.sha256(data).hexdigest()!=mature_hashes[name]:raise SafetyError('mature-source-modified')
   files[name]=data if name.startswith("mature/") else data.replace(b"\r\n",b"\n")
  if 'maintenance/shared-pop.json' in files:
   groups=json.loads(files['maintenance/shared-pop.json'])['groups']
   for group in groups.values():
    for name,record in group['files'].items():
     if name.startswith('tests/'):continue
     if name not in files or hashlib.sha256(files[name]).hexdigest()!=record['sha256']:
      raise SafetyError('shared-pop-source-modified: '+name)
  if not {'SKILL.md','VERSION'}<=files.keys():raise SafetyError('missing-package-entry')
  return files
 candidates=['SKILL.md','VERSION','README.md','NOTICE.md','registry.json','install.py']
 for folder in ('heideng_merchant','scripts','references'):
  parent=source/folder
  if is_linked(parent):raise SafetyError('linked-source')
  if parent.is_dir():candidates.extend(p.relative_to(source).as_posix() for p in parent.rglob('*') if p.suffix in ('.py','.md','.json') and '__pycache__' not in p.parts)
 for name in sorted(set(candidates)):
  p=safe_join(source,name)
  if p.is_file() and admissible_file(name):files[name]=p.read_bytes().replace(b'\r\n',b'\n')
 if not {'SKILL.md','VERSION'}<=files.keys():raise SafetyError('missing-package-entry')
 if not re.search(r'^name:\s*'+re.escape(SKILL_NAME)+r'\s*$',files['SKILL.md'].decode('utf-8-sig'),re.M):raise SafetyError('wrong-skill-identity')
 return files

def source_payload(source,version):
 version_key(version);files=source_files(source)
 if files['VERSION'].decode('utf-8-sig').strip()!=version:raise SafetyError('package-version-mismatch')
 if MANIFEST in files:raise SafetyError('reserved-package-manifest')
 manifest={'schemaVersion':1,'skill':SKILL_NAME,'version':version,'files':{name:hashlib.sha256(raw).hexdigest() for name,raw in files.items()}}
 files[MANIFEST]=(json.dumps(manifest,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n').encode()
 if len(files)>500:raise SafetyError('too-many-package-files')
 if len({name.casefold() for name in files})!=len(files):raise SafetyError('duplicate-package-path')
 if any(len(data)>16*1024*1024 for data in files.values()) or sum(map(len,files.values()))>MAX_BYTES:raise SafetyError('expanded-package-too-large')
 return _validate_manifest(files)

def build_bundle(source,output,version):
 _,files=source_payload(source,version)
 output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
 with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED) as z:
  for name,raw in sorted(files.items()):
   info=zipfile.ZipInfo(name,date_time=(2020,1,1,0,0,0));info.external_attr=0o100644<<16;info.compress_type=zipfile.ZIP_DEFLATED;z.writestr(info,raw)
 return output

def validate_archive(archive):
 archive=Path(archive)
 if not archive.is_file() or archive.stat().st_size>MAX_BYTES:raise SafetyError('invalid-archive-size')
 try:
  with zipfile.ZipFile(archive) as z:
   entries=z.infolist();seen=set();raw={};total=0
   if len(entries)>500:raise SafetyError('too-many-package-files')
   for item in entries:
    safe_join(Path(tempfile.gettempdir()),item.filename)
    if not admissible_file(item.filename):raise SafetyError('unapproved-distribution-file')
    name=item.filename.casefold()
    if name in seen:raise SafetyError('duplicate-package-path')
    seen.add(name);mode=item.external_attr>>16
    if stat.S_ISLNK(mode) or item.is_dir() or item.flag_bits&1:raise SafetyError('invalid-package-member')
    total+=item.file_size
    if item.file_size>16*1024*1024 or total>MAX_BYTES:raise SafetyError('expanded-package-too-large')
    raw[item.filename]=z.read(item)
 except (zipfile.BadZipFile,KeyError,OSError):raise SafetyError('invalid-package-archive') from None
 return _validate_manifest(raw)

def _validate_manifest(raw):
 try:manifest=json.loads(raw[MANIFEST])
 except (KeyError,ValueError):raise SafetyError('missing-package-manifest') from None
 if manifest.get('schemaVersion')!=1 or manifest.get('skill')!=SKILL_NAME:raise SafetyError('wrong-package-identity')
 version_key(manifest.get('version'))
 hashes=manifest.get('files')
 if not isinstance(hashes,dict) or set(hashes)!=set(raw)-{MANIFEST}:raise SafetyError('package-file-set-mismatch')
 if not {'SKILL.md','VERSION'}<=hashes.keys():raise SafetyError('missing-package-entry')
 for name,sha in hashes.items():
  if not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}',sha) or hashlib.sha256(raw[name]).hexdigest()!=sha:raise SafetyError('package-file-hash-mismatch')
 if raw['VERSION'].decode('utf-8-sig').strip()!=manifest['version']:raise SafetyError('package-version-mismatch')
 if not re.search(r'^name:\s*'+re.escape(SKILL_NAME)+r'\s*$',raw['SKILL.md'].decode('utf-8-sig'),re.M):raise SafetyError('wrong-skill-identity')
 return manifest,raw

def install_digest(receipt):
 # Older installations are identified by the exact archive. Source installs
 # use the digest of the canonical file manifest, including every file hash.
 if 'archiveSha256' in receipt and 'sourceManifestSha256' in receipt:raise SafetyError('invalid-install-identity')
 if 'sourceManifestSha256' in receipt:
  value=receipt['sourceManifestSha256']
  if value!=receipt.get('files',{}).get(MANIFEST):raise SafetyError('invalid-install-identity')
 else:value=receipt.get('archiveSha256')
 if not isinstance(value,str) or not re.fullmatch('[a-f0-9]{64}',value):raise SafetyError('invalid-install-identity')
 return value

def verify_install(target):
 target=Path(target)
 if target.name!=SKILL_NAME or is_linked(target):return {'valid':False,'reason':'wrong-install-directory'}
 receipt=read_json(target/RECEIPT)
 if not isinstance(receipt,dict) or receipt.get('skill')!=SKILL_NAME:return {'valid':False,'reason':'unmanaged-directory'}
 try:
  install_digest(receipt)
  expected=receipt['files'];actual=set()
  for p in target.rglob('*'):
   if is_linked(p):raise SafetyError('linked-install')
   require_local(p)
   if p.is_file() and p.name!=RECEIPT and '__pycache__' not in p.parts and p.suffix not in ('.pyc','.pyo'):actual.add(p.relative_to(target).as_posix())
  if set(expected)!=actual:raise SafetyError('local-file-set-changed')
  for name,sha in expected.items():
   if file_sha(safe_join(target,name))!=sha:raise SafetyError('local-file-changed')
 except (KeyError,OSError,SafetyError):return {'valid':False,'reason':'locally-modified'}
 return {'valid':True,'version':receipt['version'],'receipt':receipt}

def _target(target):
 target=Path(target).absolute()
 if target.name!=SKILL_NAME or target.parent==target or is_linked(target):raise SafetyError('wrong-install-directory')
 # Check every existing ancestor; never follow a junction into another namespace.
 for ancestor in (target.parent,*target.parents):
  if is_linked(ancestor):raise SafetyError('linked-install-parent')
 target.parent.mkdir(parents=True,exist_ok=True)
 return target.resolve()

def _recorded_path(value):
 # Older Windows journals may contain 8.3 names. Normalize only after rejecting
 # links in the originally recorded path; the canonical owner must still match.
 if not isinstance(value,str) or not value:
  raise SafetyError('invalid-recovery-path')
 path = Path(value)
 if not path.is_absolute() or '..' in path.parts or any(is_linked(p) for p in (path,*path.parents)):
  raise SafetyError('invalid-recovery-path')
 return path.resolve()

def _backup_roots(target,state):
 return (safe_join(target.parent.parent,'heideng-merchant-backups'),safe_join(Path(state).absolute(),'backups/skills'))

def _new_backup(target,state,ident):
 # Outside host discovery, on the same filesystem so the existing atomic rename remains valid.
 for root in _backup_roots(target,state):
  if root.is_relative_to(target.parent):continue
  root.mkdir(parents=True,exist_ok=True)
  if root.stat().st_dev==target.parent.stat().st_dev:
   return root/('.'+SKILL_NAME+'.backup-'+ident)
 raise SafetyError('same-filesystem-outside-skills-backup-required')

def _new_stage(target,state,ident):
 # Keep staging outside host skill discovery so running IDEs/hosts never attach watch handles or detect duplicates.
 for root in _backup_roots(target,state):
  if root.is_relative_to(target.parent):continue
  root.mkdir(parents=True,exist_ok=True)
  if root.stat().st_dev==target.parent.stat().st_dev:
   return root/('.'+SKILL_NAME+'.stage-'+ident)
 raise SafetyError('same-filesystem-outside-skills-stage-required')

def _owned(path,target,kind,state=None):
 p=_recorded_path(str(path))
 parents={target.parent}
 if kind in ('backup','stage') and state is not None:parents.update(_backup_roots(target,state))
 if p.parent not in {parent.resolve() for parent in parents} or not p.name.startswith('.'+SKILL_NAME+'.'+kind+'-') or is_linked(p):raise SafetyError('unsafe-recovery-path')
 return p

def _remove_owned(path,target,kind,state=None):
 p=_owned(path,target,kind,state)
 if p.exists():
  for child in p.rglob('*'):
   if is_linked(child):raise SafetyError('linked-recovery-file')
  shutil.rmtree(p)

def _replace_file(source,target):
 source=Path(source);target=Path(target)
 if is_linked(source) or is_linked(target):raise SafetyError('linked-install')
 delays=(.05,.1,.2,.4)
 for attempt in range(len(delays)+1):
  try:
   os.replace(source,target);return
  except OSError as exc:
   if os.name!='nt' or getattr(exc,'winerror',None) not in (5,32,33) or attempt==len(delays):raise
   time.sleep(delays[attempt])

def _snapshot_verified_backup(target,backup):
 if is_linked(target) or not target.is_dir() or backup.exists() or is_linked(backup):
  raise SafetyError('in-place-backup-invalid')
 receipt=read_json(target/RECEIPT)
 if not isinstance(receipt,dict) or receipt.get('skill')!=SKILL_NAME or not isinstance(receipt.get('files'),dict):
  raise SafetyError('in-place-backup-receipt-invalid')
 backup.mkdir(parents=True,exist_ok=False)
 try:
  for name,expected_sha in receipt['files'].items():
   src=safe_join(target,name)
   if is_linked(src) or not src.is_file():raise SafetyError('in-place-backup-source-changed')
   data=src.read_bytes()
   if hashlib.sha256(data).hexdigest()!=expected_sha:raise SafetyError('in-place-backup-hash-mismatch')
   dst=safe_join(backup,name)
   dst.parent.mkdir(parents=True,exist_ok=True)
   dst.write_bytes(data)
  atomic_json(backup/RECEIPT,receipt)
 except Exception:
  shutil.rmtree(backup,ignore_errors=True)
  raise

def _apply_tree_in_place(target,raw,hashes,receipt_obj):
 if is_linked(target) or not target.is_dir():raise SafetyError('in-place-target-invalid')
 for entry in target.rglob('*'):
  if is_linked(entry):raise SafetyError('linked-install')
 for name,data in raw.items():
  dest=safe_join(target,name)
  dest.parent.mkdir(parents=True,exist_ok=True)
  if dest.is_file() and not is_linked(dest) and file_sha(dest)==hashes[name]:continue
  tmp=dest.parent/('.'+dest.name+'.'+uuid.uuid4().hex+'.tmp')
  try:
   tmp.write_bytes(data)
   _replace_file(tmp,dest)
  finally:
   tmp.unlink(missing_ok=True)
 expected_set=set(hashes)
 dirs=[]
 for entry in list(target.rglob('*')):
  if is_linked(entry):raise SafetyError('linked-install')
  if entry.is_dir():
   dirs.append(entry)
   continue
  rel=entry.relative_to(target).as_posix()
  if rel==RECEIPT or rel in expected_set:continue
  entry.unlink()
 needed_dirs={target}
 for name in expected_set:
  for parent in safe_join(target,name).parents:
   if parent==target or not parent.is_relative_to(target):break
   needed_dirs.add(parent)
 for folder in sorted(dirs,key=lambda p:len(p.parts),reverse=True):
  if folder in needed_dirs:continue
  try:folder.rmdir()
  except OSError:pass
 atomic_json(target/RECEIPT,receipt_obj)
 verified=verify_install(target)
 if not verified['valid'] or verified['version']!=receipt_obj['version']:
  raise SafetyError('in-place-verify-failed')

def _restore_in_place(target,backup):
 check=read_json(backup/RECEIPT,{})
 if check.get('skill')!=SKILL_NAME or not isinstance(check.get('files'),dict):
  raise SafetyError('invalid-rollback-receipt')
 raw={}
 for name,sha in check['files'].items():
  src=safe_join(backup,name)
  if is_linked(src) or not src.is_file():raise SafetyError('rollback-files-modified')
  data=src.read_bytes()
  if hashlib.sha256(data).hexdigest()!=sha:raise SafetyError('rollback-files-modified')
  raw[name]=data
 _apply_tree_in_place(target,raw,check['files'],check)
 return check

def busy(state):
 # Mature foreground execution holds this same install.lock for its full lifetime.
 # A connector's own pending job also keeps an update deferred, without a new auth FSM.
 pending=read_json(Path(state)/'linker'/'pending.json')
 return bool(pending and pending.get('status') not in ('ready','completed','cancelled','error'))

def _replace_directory(source,target):
 """Retry only an unchanged local directory switch under transient Windows locks.

 A failed rename is not a business submission. Never overwrite a newly appeared
 destination or retry a replacement source; persistent failures keep the journal.
 """
 source=Path(source);target=Path(target)
 if is_linked(source) or not source.is_dir():raise SafetyError('directory-switch-source-changed')
 original=source.stat();identity=(original.st_dev,original.st_ino)
 delays=(.05,.1,.2,.4,.8)
 for attempt in range(len(delays)+1):
  if target.exists() or is_linked(target):raise SafetyError('directory-switch-target-changed')
  if is_linked(source) or not source.is_dir():raise SafetyError('directory-switch-source-changed')
  current=source.stat()
  if (current.st_dev,current.st_ino)!=identity:raise SafetyError('directory-switch-source-changed')
  try:
   os.replace(source,target);return
  except OSError as exc:
   if getattr(exc,'winerror',None) not in (5,32,33) or attempt==len(delays):raise
   time.sleep(delays[attempt])

def _recover(target,state):
 journal=read_json(Path(state)/'install-journal.json')
 if not journal:return
 if _recorded_path(journal.get('target'))!=target:raise SafetyError('recovery-target-mismatch')
 stage=_owned(journal['stage'],target,'stage',state);backup=_owned(journal['backup'],target,'backup',state)
 if journal.get('mode')=='in-place':
  if target.exists() and verify_install(target)['valid']:
   pass
  elif backup.exists():
   if target.exists():_restore_in_place(target,backup)
   else:_replace_directory(backup,target)
  else:raise SafetyError('recovery-local-change')
 else:
  if target.exists():
   if not verify_install(target)['valid']:raise SafetyError('recovery-local-change')
  elif backup.exists():_replace_directory(backup,target)
  elif stage.exists():raise SafetyError('interrupted-first-install-review-required')
 _remove_owned(stage,target,'stage',state)
 (Path(state)/'install-journal.json').unlink(missing_ok=True)

def install_archive(archive,target,state,*,expected_sha):
 if not re.fullmatch('[0-9a-f]{64}',str(expected_sha)) or file_sha(archive)!=expected_sha:raise SafetyError('archive-sha256-mismatch')
 manifest,raw=validate_archive(archive)
 return _install_payload(target,state,manifest,raw,{'archiveSha256':expected_sha})

def _verify_source_commit(source, expected, files):
    """Compare the installable payload with immutable local Git blobs, including partial checkouts."""
    from .upstream_updates import Reader
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{40}', expected):
        raise SafetyError('full-git-commit-required')
    reader = Reader(source)
    try:
        top = Path(reader.run('rev-parse','--show-toplevel').decode().strip()).resolve()
        head = reader.run('rev-parse','--verify','HEAD').decode().strip()
    except (OSError, UnicodeError, SafetyError):
        raise SafetyError('source-git-checkout-unavailable') from None
    if top != source.resolve() or head != expected:
        raise SafetyError('source-checkout-commit-mismatch')
    entries = reader.run('--no-replace-objects','ls-tree','--full-tree','-r','-z',expected).split(b'\0')
    blobs = {}
    for entry in entries:
        if entry:
            metadata, name = entry.split(b'\t',1)
            mode, kind, object_id = metadata.split()
            if kind == b'blob' and mode in (b'100644', b'100755'):
                blobs[name.decode('utf-8')] = object_id.decode('ascii')
    if 'package-files.json' in blobs:
        # Missing an entire mature component on disk must not produce an incomplete attestation.
        required = {'package-files.json'} | {name for name in blobs if re.fullmatch(r'mature/[^/]+/provenance\.json',name)}
    else:
        required = {name for name in blobs if admissible_file(name) and
                    (name in ('SKILL.md','VERSION','README.md','NOTICE.md','registry.json','install.py')
                     or name.startswith(('heideng_merchant/','scripts/','references/')))}
    if not required.issubset(files):
        raise SafetyError('source-package-differs-from-git-commit')
    for name, data in files.items():
        if name == MANIFEST:  # generated by source_payload from the checked files
            continue
        blob_id = hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data, usedforsecurity=False).hexdigest()
        if blobs.get(name) != blob_id:
            raise SafetyError('source-package-differs-from-git-commit')


def install_source(source,target,state,*,expected_commit=None):
 source=Path(source)
 version=require_local(source/'VERSION',parents=True).read_text(encoding='utf-8-sig').strip()
 manifest,raw=source_payload(source,version)
 identity={'sourceManifestSha256':hashlib.sha256(raw[MANIFEST]).hexdigest()}
 if expected_commit is not None:
  _verify_source_commit(source,expected_commit,raw)
  identity['sourceCommit']=expected_commit
 result=_install_payload(target,state,manifest,raw,identity)
 result.update(identity, verifiedFileCount=len(raw))
 return result

def _install_payload(target,state,manifest,raw,identity):
 target=_target(target);state=Path(state);state.mkdir(parents=True,exist_ok=True)
 hashes={name:hashlib.sha256(data).hexdigest() for name,data in raw.items()}
 with FileLock(state/'install.lock'):
  if busy(state):raise SafetyError('active-task-update-or-recovery-deferred')
  _recover(target,state)
  if target.exists():
   current=verify_install(target)
   if not current['valid']:raise SafetyError(current['reason'])
   if current['version']==manifest['version']:
    receipt=current['receipt']
    if 'archiveSha256' in identity and 'archiveSha256' in receipt:
     same=identity['archiveSha256']==receipt['archiveSha256']
    else:same=hashes==receipt['files']
    if same:return {'status':'unchanged','version':manifest['version'],'target':str(target)}
    raise SafetyError('same-version-different-artifact')
   if version_key(manifest['version'])<=version_key(current['version']):raise SafetyError('downgrade-refused')
   from .installation_guard import check_legacy_update,quiesce_mature_connector
   check_legacy_update(target,state,current['version'])
   quiesce_mature_connector(target,state)
  if busy(state):raise SafetyError('active-task-update-deferred')
  ident=uuid.uuid4().hex;stage=_new_stage(target,state,ident);backup=_new_backup(target,state,ident)
  stage.mkdir()
  for name,data in raw.items():p=safe_join(stage,name);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
  receipt_obj={'skill':SKILL_NAME,'version':manifest['version'],**identity,'files':hashes,'stateRoot':str(Path(state).resolve())}
  atomic_json(stage/RECEIPT,receipt_obj)
  atomic_json(state/'install-journal.json',{'target':str(target),'stage':str(stage),'backup':str(backup)})
  had_previous=target.exists()
  in_place=False
  try:
   if had_previous:
    try:
     _replace_directory(target,backup)
    except OSError as exc:
     if os.name=='nt' and getattr(exc,'winerror',None) in (5,32,33) and target.exists() and not backup.exists():
      in_place=True
     else:
      raise
   if not in_place:
    _replace_directory(stage,target)
  except OSError:
   if not target.exists() and backup.exists():_replace_directory(backup,target)
   raise SafetyError('install-switch-failed-recoverable') from None
  if in_place:
   try:
    _snapshot_verified_backup(target,backup)
    atomic_json(state/'install-journal.json',{'target':str(target),'stage':str(stage),'backup':str(backup),'mode':'in-place'})
    _apply_tree_in_place(target,raw,hashes,receipt_obj)
    _remove_owned(stage,target,'stage',state)
   except (OSError,SafetyError):
    if backup.exists() and not (verify_install(target)['valid'] and verify_install(target)['version']==manifest['version']):
     try:_restore_in_place(target,backup)
     except (OSError,SafetyError):pass
    raise SafetyError('install-switch-failed-recoverable') from None
  atomic_json(state/'install-history.json',{'target':str(target),'previous':str(backup) if had_previous else None,'version':manifest['version'],**({'switchMode':'in-place'} if in_place else {})})
  (state/'install-journal.json').unlink()
  return {'status':'installed','version':manifest['version'],'target':str(target),'previousVersionAvailable':had_previous,
          **({'switchMode':'in-place'} if in_place else {}),
          **({'previousVersion':current['version']} if had_previous else {})}

def rollback(target,state):
 target=_target(target);state=Path(state)
 with FileLock(state/'install.lock'):
  if busy(state):raise SafetyError('active-task-rollback-or-recovery-deferred')
  _recover(target,state)
  if busy(state):raise SafetyError('active-task-rollback-deferred')
  info=read_json(state/'install-history.json',{})
  if not info.get('target') or _recorded_path(info['target'])!=target or not info.get('previous'):raise SafetyError('no-verified-rollback')
  previous=_owned(info['previous'],target,'backup',state)
  # Backup directory has a different name; verification uses its trusted receipt/file hashes.
  check=read_json(previous/RECEIPT,{})
  if check.get('skill')!=SKILL_NAME:raise SafetyError('invalid-rollback-receipt')
  for name,sha in check.get('files',{}).items():
   if file_sha(safe_join(previous,name))!=sha:raise SafetyError('rollback-files-modified')
  if not verify_install(target)['valid']:raise SafetyError('locally-modified')
  displaced=_new_backup(target,state,uuid.uuid4().hex)
  in_place=False
  try:
   _replace_directory(target,displaced)
  except OSError as exc:
   if os.name=='nt' and getattr(exc,'winerror',None) in (5,32,33) and target.exists() and not displaced.exists():
    in_place=True
   else:
    raise
  if in_place:
   _snapshot_verified_backup(target,displaced)
   try:_restore_in_place(target,previous)
   except (OSError,SafetyError):
    try:_restore_in_place(target,displaced)
    except (OSError,SafetyError):pass
    raise SafetyError('rollback-switch-failed') from None
  else:
   try:_replace_directory(previous,target)
   except OSError:_replace_directory(displaced,target);raise SafetyError('rollback-switch-failed') from None
  atomic_json(state/'install-history.json',{'target':str(target),'previous':str(displaced),'version':check['version']})
  return {'status':'rolled-back','version':check['version']}

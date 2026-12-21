"""Stage an audited, signed public update feed. No push, no business data."""
from pathlib import Path
import argparse, hashlib, json, os, subprocess, sys, tempfile, time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from cryptography.hazmat.primitives import serialization
from heideng_merchant.distribution import build_bundle,validate_archive,version_key,_verify_source_commit,MANIFEST
from heideng_merchant.update_client import PUBLIC_TRUST
from heideng_merchant.hosts import SIGNED_HOSTS
from heideng_merchant.update_catalog import verify,sign,digest,dependency_fingerprint,canonical
from scripts.audit_release import audit_payload

def git(*args,data=None):
    return subprocess.run(['git','-C',str(ROOT),*args],input=data,capture_output=True,check=True).stdout

def store(data):
    return git('hash-object','-w','--stdin',data=data).strip().decode('ascii')

def tree(entries):
    lines=''.join(f'{mode} {kind} {oid}\t{name}\n' for name,mode,kind,oid in entries)
    return git('mktree',data=lines.encode()).strip().decode('ascii')

def prepare(key_file,notes):
    if key_file.resolve().is_relative_to(ROOT) or key_file.is_symlink():
        raise ValueError('Keep the signing key outside Git')
    if git('status','--porcelain'):
        raise ValueError('Use a clean release checkout')
    from heideng_merchant.image_presets import bundled,sync,installed_state
    if sync(installed_state(ROOT),force=True)!=bundled():
        raise ValueError('先运行 build_release.py 同步官方画布，重新验收后再签名')
    source=git('rev-parse','HEAD').strip().decode('ascii')
    version=(ROOT/'VERSION').read_text().strip()
    name=PUBLIC_TRUST['repository']
    ref=PUBLIC_TRUST['ref']
    url='https://github.com/'+name+'.git'
    if git('remote','get-url','origin').decode().strip()!=url:
        raise ValueError('Unexpected source repository')
    remote=git('ls-remote','--refs',url,ref).split()
    previous=None
    seq=0
    if remote:
        previous=remote[0].decode('ascii')
        try:git('cat-file','-e',previous+':updates/stable-index.json')
        except subprocess.CalledProcessError:git('fetch','--no-tags',url,ref)
        old=json.loads(git('show',previous+':updates/stable-index.json'))
        payload=verify(old,PUBLIC_TRUST,now=0)
        seq=payload['sequence']
        if any(version_key(x['version'])>=version_key(version) for x in payload['releases']):
            raise ValueError('Already released or older version')
    with tempfile.TemporaryDirectory() as d:
        path=build_bundle(ROOT,Path(d)/'release.zip',version)
        meta,files=validate_archive(path)
        audit_payload(meta,files)
        _verify_source_commit(ROOT,source,files)
        manifest=hashlib.sha256(files[MANIFEST]).hexdigest()
        if json.loads((ROOT/'tests/source_release.json').read_bytes())!={'version':version,'sourceManifestSha256':manifest}:
            raise ValueError('Archive must match the reviewed reference')
        sha=digest(path)
        blob=store(path.read_bytes())
        components={k.split('/')[1]:json.loads(v) for k,v in files.items()
                    if k.startswith('mature/') and k.endswith('/provenance.json')}
        if any(m.get('candidateOnly') for m in components.values()):
            raise ValueError('Unadmitted upstream candidate')
        release={'id':'merchant-'+version+'-'+sha[:12],'version':version,'status':'stable',
                 'sourceCommit':source,'gitBlob':blob,'sizeBytes':path.stat().st_size,
                 'sha256':sha,'manifestSha256':manifest,'publishedAt':time.time(),'notes':notes,
                 'compatibility':{'pythonMinimum':'3.11','platforms':['windows-x64','macos-arm64'],
                                  'hosts':list(SIGNED_HOSTS)},
                 'dependencyFingerprint':dependency_fingerprint(files),
                 'components':{n:m['upstreamCommit'] for n,m in components.items()}}
        key=serialization.load_pem_private_key(key_file.read_bytes(),password=None)
        now=time.time()
        payload={'schemaVersion':1,'repository':name,'sequence':seq+1,'issuedAt':now,
                 'expiresAt':now+365*86400,'releases':[release],'recoveries':[]}
        signed=sign(payload,key,'workbuddy-2026')
        verify(signed,PUBLIC_TRUST)
        index=store(canonical(signed)+b'\n')
        sub=tree([('stable-index.json','100644','blob',index),('workbuddy-'+version+'.zip','100644','blob',blob)])
        top=tree([('updates','040000','tree',sub)])
        parent=['-p',previous] if previous else []
        tip=git('-c','user.name=WorkBuddy publisher','-c','user.email=publisher@localhost',
                'commit-tree',top,*parent,'-m','Signed merchant agent '+version).decode().strip()
        if git('show',tip+':updates/workbuddy-'+version+'.zip')!=path.read_bytes():
            raise ValueError('Git blob mismatch')
        return {'channel':ref,'previous':previous,'commit':tip,'source':source,'sequence':seq+1,
                'version':version,'sha256':sha,'manifestSha256':manifest,'files':len(files)}

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key',type=Path,default=Path.home()/'.heideng-merchant-maintenance/signing/workbuddy-public/owner.pem')
    parser.add_argument('--notes',required=True)
    args=parser.parse_args()
    print(json.dumps(prepare(args.key,args.notes)))

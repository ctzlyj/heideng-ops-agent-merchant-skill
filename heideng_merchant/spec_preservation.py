"""One optional correction for a proven workbench side effect, never a general editor."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import subprocess
import time

from .image_evidence import canonical, slots
from .mature_runtime import checked_command
from .pop_gallery import PUBLIC_GROUP, patch_body, snapshot, submit, verify_receipt_store
from .safety import safe_join, atomic_json, read_json
from .sku_image_edit import business_state, digest, require_settled_edit


def head_info(doc,pid):
    # Hash every field normally protected, masking exactly one public slot.
    masked=deepcopy(doc)
    groups=masked.get('material',{}).get('mainImages') or []
    public=[v for group in groups if str(group.get('uuid'))==PUBLIC_GROUP
            for v in group.get('imageInfoList',[]) if str(v.get('orderSort'))=='1']
    if len(public)!=1:
        return {}
    old=public[0].get('imgUrl')
    if canonical(old)!=old or not old:
        return {}
    public[0]['imgUrl']=''
    alternatives=[img.get('imgUrl') for g in groups if str(g.get('uuid'))!=PUBLIC_GROUP
                  for img in g.get('imageInfoList',[]) if str(img.get('orderSort'))=='1']
    return dict(head=old,protected=digest(business_state(masked,pid)),shared=old in alternatives)


def expected_specs(record):
    if record.get('channel')=='sku-batch':
        targets=record.get('targets') or {}
        specs=record['specs']
        if (not targets or set(targets)!=set(record['images']) or
                any(s not in specs or not v or canonical(v)!=v or v==specs[s] for s,v in targets.items())):
            return None
        return {**specs,**targets}
    return {**record['specs'],record['skuId']:record.get('target')}


def repair_key(record,facts):
    old=record.get('publicSlot') or {}
    now=facts.get('publicSlot') or {}
    after=record.get('target')
    sid=record['skuId']
    if (record.get('status')!='save-unknown' or not after or after==record['before']
            or not old.get('head') or not old.get('protected') or not now.get('shared')
            or old['head']==now.get('head') or old['protected']!=now.get('protected')
            or any(record.get(k)!=facts.get(k) for k in ('profile','venderId','shopId','productId','category','skuId'))
            or not facts.get('specs') or facts['specs']!=expected_specs(record)):
        return None
    return digest({'original':record['fingerprint'],'current':facts,'old':old['head'],'slot':PUBLIC_GROUP})


def restore(client,req,directory,gallery,confirmation):
    from .sku_window import _facts
    pid,sid=req['productId'],req['skuId']
    marker=directory/'current.json'
    record=read_json(marker,{})
    if (record.get('channel') not in ('sku-window','sku-batch') or not confirmation or record.get('status')!='save-unknown'
            or record.get('skuId')!=sid or record.get('productId')!=pid
            or canonical(req.get('expectedCurrent'))!=record.get('before')):
        raise ValueError('需要原规格图回执和公共首图恢复指纹')
    original=record['fingerprint']
    if not isinstance(original,str) or len(original)!=64 or not all(c in '0123456789abcdef' for c in original):
        raise ValueError('原单指纹无效')
    if record['channel']=='sku-batch':
        saved=read_json(safe_join(directory,'plans/'+original+'.batch-save.json'),{})
        if (saved!=record or record.get('targets',{}).get(sid)!=record.get('target')
                or digest(req.get('items'))!=record.get('requestDigest')):
            raise ValueError('批量提交回执不一致')
    else:
        saved=read_json(safe_join(directory,'plans/'+original+'.intent.json'),{})
    if record['channel']=='sku-window' and (not saved or saved.get('status')!='upload-unknown'
            or {**saved,'target':record.get('target'),'status':'save-unknown'}!=record):
        raise ValueError('原规格图提交记录不一致')
    client.verify()
    facts=_facts(client,pid,sid)
    if repair_key(record,facts)!=confirmation:
        raise ValueError('当前差异超出原公共首图，禁止恢复')
    ticket=safe_join(directory,'plans/'+confirmation+'.restore.json')
    if ticket.exists():
        raise ValueError('已有恢复原单，请只回查')
    plan=read_json(safe_join(directory,'plans/'+confirmation+'.preview.json'),{})
    if plan.get('fingerprint')!=confirmation or not 0<=time.time()-plan.get('created',0)<900:
        raise ValueError('先回查原单并重新确认公共首图恢复范围')
    store={k:client.row[k] for k in ('shopId','venderId','shopName')}
    store['profile']=client.profile
    last=read_json(gallery/'current.json',{})
    verify_receipt_store(last,store)
    require_settled_edit(gallery/'current.json','公共轮播')
    def read_detail(item):
        if item!=pid:
            raise ValueError('原商品编号不一致')
        return client.get('jdo-product-update','/rest/sp-product/v0/product-apply/{applyId}',
                          {'applyId':pid,'scene':'pop'})['data']
    edit=read_detail(pid)
    state=snapshot(edit,pid)
    src=state['groups'][PUBLIC_GROUP][0]
    dst=record['publicSlot']['head']
    if (canonical(dst)!=dst or canonical(src)!=facts['publicSlot']['head']
            or slots(edit,pid)[1]!=facts['specs'] or digest(business_state(edit,pid))!=facts['edit']):
        raise ValueError('公共首图或规格有变化，请回查')
    changes={PUBLIC_GROUP:{1:(src,dst)}}
    expected,_=patch_body(pid,state,changes)

    class BoundedPatch:
        @staticmethod
        def run_jdo_large(*,url,method,body_path,params,skill_id,yes):
            if (url!='/rest/sp-product/v0/product-applies/{applyId}' or method!='PATCH'
                    or params!={'applyId':pid} or skill_id!='jdo-product-update' or not yes
                    or read_json(body_path)!=expected or len(expected['patchOperationList'])!=1):
                raise ValueError('恢复范围不一致')
            client.verify()
            if _facts(client,pid,sid)!=facts:
                raise ValueError('恢复提交前商品发生变化')
            argv=[client.exe,'invoke','--skill-id',skill_id,'--url',url,'--method',method,
                  '--params',json.dumps(params),'--profile',client.profile,'--request-identity','vender',
                  '--body',json.dumps(expected,ensure_ascii=False,separators=(',',':')),'--yes']
            checked_command(argv)
            response=subprocess.run(argv,env=client.env,timeout=90,encoding='utf8',capture_output=True,
                                    errors='replace',stdin=subprocess.DEVNULL)
            data=json.loads(response.stdout) if response.returncode==0 else {}
            if data.get('success') is not True or data.get('errorList') or data.get('error'):
                raise ValueError('恢复结果未明，只回查原单')
            return data

    atomic_json(ticket,dict(fingerprint=confirmation,started=datetime.now(timezone.utc).isoformat()))
    submit(BoundedPatch(),read_detail,gallery,pid,state,changes,{'changedSlots':1},
           {'mode':'restore-public-head','original':original},store)

"""Single-SKU edit on the verified merchant workbench, with an independent read-only plan."""
from datetime import datetime, timezone
import hashlib
import re
from io import BytesIO
import json
from pathlib import Path
import time

from .desk_client import ReadClient
from .image_evidence import canonical, checked_id, slots
from .image_workbench import editor
from .ops_cli import _load
from .safety import SafetyError, atomic_json, read_json, safe_join, is_linked
from .state import FileLock
from .sku_image_edit import digest, business_state, require_settled_edit
from .spec_preservation import head_info, repair_key, restore, expected_specs


def register(sub):
    p=sub.add_parser('sku-window',allow_abbrev=False,help='核对原商品规格图，支持单个规格和同商品逐行清单')
    p.add_argument('--input',type=Path,required=True)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check-only',action='store_true')
    mode.add_argument('--reconcile',action='store_true')
    mode.add_argument('--restore-public-head',action='store_true',help='只恢复本次替换联动变化的公共第一图，须核对原单和恢复指纹')
    mode.add_argument('--confirm',choices=['REPLACE_ONE_SKU_SPEC','REPLACE_LISTED_SKU_SPECS'])
    p.add_argument('--fingerprint',help='本次预检返回的完整指纹')


def _asset(path):
    from PIL import Image
    if not isinstance(path,str) or not Path(path).is_absolute():
        raise ValueError('需要本机已确认图片的绝对路径')
    path=Path(path)
    if (any(is_linked(p) for p in (path,*path.parents)) or not path.is_file()
            or path.suffix.lower() not in ('.png','.jpg','.jpeg') or not 0<path.stat().st_size<3*1024*1024):
        raise ValueError('请核实图片来源、大小和格式')
    data=path.read_bytes()
    with Image.open(BytesIO(data)) as im:
        ext='png' if im.format=='PNG' else 'jpg' if im.format=='JPEG' else None
        if (not ext or (path.suffix.lower()=='.png')!=(ext=='png') or im.width!=im.height
                or not 480<=im.width<=1500 or getattr(im,'is_animated',False)):
            raise ValueError('独立规格图须为四百八十至一千五百像素的静态方图')
        im.verify()
    sha=hashlib.sha256(data).hexdigest()
    # Workbench caps the entire filename at 64. Keep the full digest for all checks.
    return sha,dict(name=sha[:48]+'.'+ext,mimeType='image/png' if ext=='png' else 'image/jpeg',buffer=data)


def _same_attributes(online, edit):
    if online == edit:
        return True
    if not isinstance(online,list) or not isinstance(edit,list) or len(online)!=len(edit):
        return False
    # Only tolerate the server echo of an exact value id in a blank mapping slot.
    seen=set()
    for left,right in zip(online,edit):
        if not isinstance(left,dict) or not isinstance(right,dict):
            return False
        axis=str(left.get('attrId') or '')
        if not re.fullmatch('[1-9][0-9]*',axis) or axis in seen:
            return False
        seen.add(axis)
        if left==right:
            continue
        value=left.get('attrValues')
        if (left.get('mappingId')!='' or not isinstance(value,str)
                or not re.fullmatch('[1-9][0-9]*',value) or not str(left.get('attrValueAlias') or '').strip()
                or {**left,'mappingId':value}!=right):
            return False
    return True


def _facts(client,pid,sid):
    data=[]
    for skill,route,field in (('jdo-product-status','products','productId'),('jdo-product-update','product-apply','applyId')):
        response=client.get(skill,'/rest/sp-product/v0/'+route+'/{'+field+'}',{field:int(pid),'scene':'pop'})
        doc=response.get('data')
        if not isinstance(doc,dict) or any(o.get('partial') or o.get('truncated') or o.get('hasMore')
                or o.get('complete',True) is not True for o in (response,doc)):
            raise ValueError('原商品信息不完整')
        for source in (doc,doc['productInfo']):
            if any(k in source and str(source[k])!=str(client.row[k]) for k in ('shopId','venderId')):
                raise ValueError('商品归属不一致')
        data.append(doc)
    online,edit=data
    info=edit.get('applyInfo') or {}
    if str(online['productInfo']['categoryDetail']['lastCategoryId'])!=str(edit['productInfo']['categoryDetail']['lastCategoryId']):
        raise ValueError('线上与编辑类目不一致')
    if (str(info.get('applyId'))!=pid or str(info.get('draftComputeStatus'))!='2' or
            str(info.get('bossAuditStatus')) not in ('-1','10') or
            str(info.get('violationCount',0))!='0'):
        raise ValueError('申请待核，禁止覆盖原单')
    rows,specs,groups=slots(online,pid)
    other,drafts,draft_groups=slots(edit,pid)
    if (sid not in rows or set(rows)!=set(other) or set(rows)!=set(specs) or not all(specs.values())
            or drafts!=specs or groups!=draft_groups or not groups
            or any(not bucket or not all(bucket.values()) for bucket in groups.values())):
        raise ValueError('线上和编辑态规格图或轮播图缺失或不一致')
    def prices(item):
        values=dict(item.get('priceInfo') or {})
        # A number of POP edit echoes include an empty lineation price container.
        if values.get('lineationPriceInfo')=={}:
            del values['lineationPriceInfo']
        if type(values.get('jdPrice')) not in (int,float,str) or not str(values['jdPrice']).strip():
            raise ValueError('缺少原规格价格')
        return values
    for key,row in rows.items():
        if (not row.get('uuid') or str(row['uuid'])!=str(other[key].get('uuid')) or
                prices(row)!=prices(other[key]) or any(row.get(k)!=other[key].get(k) for k in ('outerId','skuEnableStatus'))
                or not _same_attributes(row.get('saleAttrs'),other[key].get('saleAttrs'))):
            raise ValueError('原规格、价格或状态不一致')
    return dict(shopId=str(client.row['shopId']),venderId=str(client.row['venderId']),profile=client.profile,
                productId=pid,skuId=sid,category=checked_id(online['productInfo']['categoryDetail']['lastCategoryId']),
                before=specs[sid],specs=specs,business=digest(business_state(online,pid)),count=len(rows),
                publicSlot=head_info(online,pid),
                application=digest(info),edit=digest(business_state(edit,pid)))


def _receipt(record, facts):
    sid=record['skuId']
    expected=record.get('target')
    protected=all(record[k]==facts[k] for k in ('profile','shopId','venderId','productId','skuId','business'))
    verified=bool(expected and expected!=record['before'] and protected
                  and facts['specs']=={**record['specs'],sid:expected})
    result=dict(status='verified' if verified else 'awaiting-readback',skuId=sid,
                productId=record['productId'],onlineSpecVerified=verified,otherFieldsMatch=protected,
                consumerPageStatus='unchecked',replayed=False,
                nextAction='再核买家选项图' if verified else '只查原单，禁止重复上传或保存')
    key=repair_key(record,facts)
    if key:
        result.update(restoreFingerprint=key,publicHeadChanged=True,optionImageMatched=True,
                      nextAction='规格图已匹配，仅公共首图联动变化。保留原单，核对恢复授权后使用独立恢复指纹')
    return result


def _operate(client,req,directory,*,mode,fingerprint=None,open_editor=editor):
    pid,sid=map(checked_id,(req['productId'],req['skuId']))
    if mode not in ('check','confirm','reconcile'):
        raise ValueError('未知规格图操作')
    marker=directory/'current.json'
    record=read_json(marker,{})
    if record.get('channel')=='sku-window' and (mode=='reconcile' or record.get('status')!='verified'):
        if (record.get('skuId')!=sid or record.get('productId')!=pid or record.get('profile')!=client.profile
                or any(str(client.row[k])!=record.get(k) for k in ('shopId','venderId'))):
            raise ValueError('该商品存在其他规格原单，请沿原单核实')
        facts=_facts(client,pid,sid)
        client.verify()
        result=_receipt(record,facts)
        if result.get('restoreFingerprint') and mode=='reconcile':
            key=result['restoreFingerprint']
            atomic_json(safe_join(directory,'plans/'+key+'.preview.json'),
                        dict(fingerprint=key,created=time.time()))
        if result['onlineSpecVerified']:
            atomic_json(marker,dict(record,status='verified',readback=result,checkedAt=datetime.now(timezone.utc).isoformat()))
        return result
    if mode=='reconcile':
        raise ValueError('未找到对应工作台原单，请核对商品和规格')
    require_settled_edit(marker,'独立规格图编辑')
    sha,blob=_asset(req['image']) if req.get('image') else (None,None)
    facts=_facts(client,pid,sid)
    if record.get('channel')=='sku-window' and record.get('skuId')==sid and sha and record.get('imageSha256')==sha:
        return _receipt(record,facts)
    if canonical(req.get('expectedCurrent'))!=facts['before']:
        raise ValueError('请用本店线上独立规格图原地址核对，轮播图不能代替')
    frozen=dict(facts,imageSha256=sha,slot='SkuGgtImage')
    fp=digest(frozen)
    plan=directory/'plans'/(fp+'.json')
    if mode=='confirm':
        saved=read_json(plan,{})
        if (not blob or fingerprint!=fp or saved.get('fingerprint')!=fp or
                not 0<=time.time()-saved.get('created',0)<900):
            raise ValueError('请先预检并核对原图位、文件、商家授权及有效期')
    with open_editor(client,pid,facts['category']) as ui:
        ui.controls(sid,facts['before'])
        client.verify()
        if mode=='check':
            if blob:
                atomic_json(plan,dict(created=time.time(),fingerprint=fp))
            return dict(status='ready-for-approval' if blob else 'slot-checked',productId=pid,skuId=sid,
                        imageSha256=sha,expectedCurrent=facts['before'],fingerprint=fp if blob else None,
                        slot='SkuGgtImage',skuCount=facts['count'],readOnly=True,platformWrites=0,
                        consumerPageStatus='unchecked',ttlSeconds=900 if blob else None)
        if mode!='confirm' or not blob or not 0<=time.time()-saved['created']<900:
            raise ValueError('授权未核对或已过期')
        if _facts(client,pid,sid)!=facts:
            raise ValueError('预检后原商品已变化')
        client.verify()
        intent=dict(frozen,channel='sku-window',fingerprint=fp,status='upload-unknown',uploadName=blob['name'],
                    started=datetime.now(timezone.utc).isoformat())
        intent_file=directory/'plans'/(fp+'.intent.json')
        if intent_file.exists():
            raise ValueError('此预检单已使用，请核对原回执')
        atomic_json(intent_file,intent)
        atomic_json(marker,intent)
        target=canonical(ui.stage(sid,facts['before'],blob))
        if not target or target==facts['before']:
            raise ValueError('未核对新图片，暂停保存，查原单')
        intent.update(target=target,status='staged')
        atomic_json(marker,intent)
        if _facts(client,pid,sid)!=facts:
            raise ValueError('上传后商品已改变，停止保存并对账')
        client.verify()
        if not 0<=time.time()-saved['created']<900:
            raise ValueError('预检已过期，暂停保存')
        intent['status']='save-unknown'
        atomic_json(marker,intent)
        ui.save(sid,target)
        # A click is not an acceptance receipt. Keep save-unknown until a fresh read proves the effect.
    # Reading the original request is the only action allowed while the platform reviews it.
    for attempt in range(4):
        try:
            fresh=_facts(client,pid,sid)
            client.verify()
            result=_receipt(intent,fresh)
            if result['onlineSpecVerified'] or result.get('publicHeadChanged') or not result['otherFieldsMatch']:
                break
        except ValueError as exc:
            if str(exc) not in ('申请待核，禁止覆盖原单','线上和编辑态规格图或轮播图缺失或不一致'):
                raise
            result=dict(status='awaiting-readback',onlineSpecVerified=False,skuId=sid,productId=pid,
                        nextAction='保留申请，只回查，禁止重复上传或保存',consumerPageStatus='unchecked')
        if attempt<3:
            time.sleep(4)
    if result.get('restoreFingerprint'):
        key=result['restoreFingerprint']
        atomic_json(safe_join(directory,'plans/'+key+'.preview.json'),dict(fingerprint=key,created=time.time()))
    if result['onlineSpecVerified']:
        atomic_json(marker,dict(intent,status='verified',readback=result,checkedAt=datetime.now(timezone.utc).isoformat()))
    return result


def _batch_result(client,record,directory):
    facts=_facts(client,record['productId'],record['skuId'])
    client.verify()
    expected=expected_specs(record)
    protected=all(record[k]==facts[k] for k in ('profile','shopId','venderId','productId','category','business'))
    done=bool(protected and expected and record['status'] in ('save-unknown','verified')
              and facts['specs']==expected)
    result=dict(status='verified' if done else 'awaiting-readback',
                productId=record['productId'],onlineSpecVerified=done,otherFieldsMatch=protected,
                expectedSpecs=expected if done else None,skuCount=record['count'],
                changedSkuIds=list(record['images']),consumerPageStatus='unchecked',replayed=False,
                nextAction='按清单逐项点选核图' if done else '只回查原单，不重复上传或保存')
    if done:
        atomic_json(directory/'current.json',dict(record,status='verified',readback=result))
    elif record.get('target') and (key:=repair_key(record,facts)):
        atomic_json(safe_join(directory,'plans/'+key+'.preview.json'),dict(fingerprint=key,created=time.time()))
        result.update(restoreFingerprint=key,publicHeadChanged=True,
                      nextAction='仅公共首图出现联动，核对原单和恢复授权')
    return result


def batch(client,req,directory,*,mode,fingerprint=None,open_editor=editor):
    """One approved inventory for one product. No writing from inferred sibling images."""
    pid=checked_id(req['productId'])
    items=req.get('items')
    if mode not in ('check','confirm','reconcile') or not isinstance(items,list) or not items:
        raise ValueError('需要逐行规格清单')
    old={}
    paths={}
    for item in items:
        if not isinstance(item,dict):
            raise ValueError('规格清单无效')
        key=checked_id(item['skuId'])
        previous=canonical(item.get('expectedCurrent'))
        if not previous or key in old:
            raise ValueError('原规格图缺失或规格重复')
        old[key]=previous
        if set(item)=={'skuId','expectedCurrent','image'}:
            paths[key]=item['image']
        elif set(item)!={'skuId','expectedCurrent','keep'} or item['keep'] is not True:
            raise ValueError('每行请明确提供替换文件或保留原图')
    if not paths:
        raise ValueError('没有指定替换图片')
    sid=next(iter(paths))
    marker=directory/'current.json'
    rec=read_json(marker,{})
    same=(rec.get('channel')=='sku-batch' and rec.get('requestDigest')==digest(items)
          and rec.get('profile')==client.profile and rec.get('productId')==pid
          and all(str(client.row[k])==rec.get(k) for k in ('shopId','venderId')))
    if mode=='reconcile':
        if not same:
            raise ValueError('请按原商品原规格清单回查')
        return _batch_result(client,rec,directory)
    require_settled_edit(marker,'规格图编辑')
    hashes={s:_asset(p)[0] for s,p in paths.items()}
    if same and rec.get('images')==hashes:
        return _batch_result(client,rec,directory)
    facts=_facts(client,pid,sid)
    if old!=facts['specs']:
        raise ValueError('规格范围不完整或原图已变化，请重新盘点')
    frozen=dict(facts,channel='sku-batch',images=hashes,requestDigest=digest(items))
    fp=digest(frozen)
    def file(suffix):
        return safe_join(directory,'plans/'+fp+'.batch-'+suffix+'.json')
    if file('intent').exists():
        raise ValueError('请先核对原清单回执，禁止重放')
    plan=read_json(file('plan'),{})
    def check_plan():
        if (fingerprint!=fp or plan.get('fingerprint')!=fp or
                not 0<=time.time()-plan.get('created',0)<900):
            raise ValueError('先核对完整清单、原图、文件及本次授权有效期')
    def recheck():
        if _facts(client,pid,sid)!=facts:
            raise ValueError('商品已变化，停止并核对本次原单')
        client.verify()
    if mode=='confirm':
        check_plan()
    with open_editor(client,pid,facts['category']) as ui:
        rows={k:ui.inspect_row(k,before) for k,before in old.items()}
        for k in paths:
            ui.dismiss()
            ui.controls(k,old[k])
        ui.dismiss()
        recheck()
        if mode=='check':
            atomic_json(file('plan'),dict(fingerprint=fp,created=time.time()))
            return dict(status='ready-for-approval',fingerprint=fp,ttlSeconds=900,platformWrites=0,
                        productId=pid,skuCount=len(old),imageHashes=hashes,slot='SkuGgtImage',
                        keepSkuIds=[k for k in old if k not in paths],readOnly=True)
        check_plan()
        rec=dict(frozen,targets={},status='planned',fingerprint=fp,started=datetime.now(timezone.utc).isoformat())
        atomic_json(file('intent'),rec)
        for k,path in paths.items():
            ui.dismiss()
            sha,blob=_asset(path)
            if sha!=hashes[k] or ui.inspect_row(k,old[k])!=rows[k]:
                raise ValueError('文件或原规格行发生变化')
            check_plan()
            rec.update(status='upload-unknown',working=k)
            atomic_json(marker,rec)
            key=canonical(ui.stage(k,old[k],blob))
            if not key or key==old[k] or ui.inspect_row(k,key)!=rows[k]:
                raise ValueError('新图或规格行待核，禁止重复上传')
            rec['targets'][k]=key
            rec['status']='staged'
            atomic_json(marker,rec)
        ui.dismiss()
        expected=expected_specs(rec)
        if not expected or any(ui.inspect_row(k,v)!=rows[k] for k,v in expected.items()):
            raise ValueError('保存前表格，规格或其他图位变化')
        k=next(reversed(paths))
        if ui.inspect_row(k,expected[k])!=rows[k]:
            raise ValueError('保存前目标行不一致')
        recheck()
        check_plan()
        rec.update(status='save-unknown',target=expected[sid])
        atomic_json(file('save'),rec)
        atomic_json(marker,rec)
        ui.save(k,expected[k])
    # Nothing below can submit an edit. An asynchronous review is not a reason to re-upload.
    try:
        return _batch_result(client,rec,directory)
    except ValueError as exc:
        if str(exc) not in ('申请待核，禁止覆盖原单','线上和编辑态规格图或轮播图缺失或不一致'):
            raise
        return dict(status='awaiting-readback',onlineSpecVerified=False,consumerPageStatus='unchecked',
                    nextAction='保留原申请，仅按原清单回查')



def handle(args,state):
    mode='restore' if getattr(args,'restore_public_head',False) else 'reconcile' if args.reconcile else 'check' if args.check_only else 'confirm'
    try:
        req=_load(args.input)
        multiple='items' in req
        allowed={'items'} if multiple else {'skuId','expectedCurrent','image'}
        if set(req)-{'shopId','venderId','profile','productId'}-allowed:
            raise ValueError('请核实单商品清单与图位')
        if mode=='confirm' and args.confirm!=('REPLACE_LISTED_SKU_SPECS' if multiple else 'REPLACE_ONE_SKU_SPEC'):
            raise ValueError('确认范围与规格清单不符')
        client=ReadClient(state,req)
        vendor,pid,shop=checked_id(req['venderId']),checked_id(req['productId']),checked_id(req['shopId'])
        folder=safe_join(state,f'work/sku-image-edits/{vendor}/{pid}')
        gallery=safe_join(state,f'mature/listing/outputs/gallery-writes/{vendor}/{pid}')
        repair=safe_join(state,f'work/sku-code-repairs/{vendor}/{shop}/{pid}')
        with FileLock(state/'install.lock',shared=True),FileLock(gallery/'gallery.lock'),FileLock(folder/'edit.lock'):
            client.verify()
            if mode!='reconcile':
                require_settled_edit(gallery/'current.json','主图提交')
                require_settled_edit(repair/'current.json','编码修复')
            if mode=='restore':
                original=req
                if multiple:
                    sid=next(x for x in req['items'] if 'image' in x)
                    original=dict(req,skuId=sid['skuId'],expectedCurrent=sid['expectedCurrent'])
                if read_json(folder/'current.json',{}).get('channel')!=('sku-batch' if multiple else 'sku-window'):
                    raise ValueError('恢复原单与清单类型不符')
                restore(client,original,folder,gallery,args.fingerprint)
            work=batch if multiple else _operate
            result=work(client,req,folder,mode='reconcile' if mode=='restore' else mode,fingerprint=args.fingerprint)
    except Exception as exc:
        msg=str(exc) if type(exc) is ValueError and re.fullmatch(r'[\u4e00-\u9fff，。；、]+',str(exc)) else '未完成工作台和原规格核验，先查原单，禁止重复操作'
        result=dict(status='blocked',reason=msg,readOnly=mode in ('check','reconcile'),retryAllowed=False)
        if mode in ('confirm','restore'):
            result.update(nextAction='先用原单回查，未核实前不重复上传或保存')
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result['status'] in ('ready-for-approval','slot-checked','verified') else 2

"""Compare explicit SKU specification slots, galleries and buyer observations independently."""
import re
import unicodedata
from collections import defaultdict
from urllib.parse import urlsplit
from .pop_copy_pairing import sku_rows
from .inventory import coverage


def canonical(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if '\\' in text or any(ord(c)<32 for c in text):
        return None
    try:
        u = urlsplit('https:'+text if text.startswith('//') else text)
    except ValueError:
        return None
    if u.netloc or u.scheme:
        if u.scheme != 'https' or not re.fullmatch(r'img\d+\.360buyimg\.com', u.netloc.lower()):
            return None
        path = u.path
    else:
        path = u.path
        if not path.startswith('jfs/'):
            return None
    if '..' in path or '%' in path or path.count('jfs/')!=1:
        return None
    # Only known image-size conversions may be stripped. Preserve the whole JFS object key.
    match = re.search(r'(?:^|[/_])(jfs/[a-zA-Z0-9_./-]+)', path)
    if not match or not re.fullmatch(r'(?:![\w.-]+)*',path[match.end():]):
        return None
    key = re.sub(r'(?i)([.](?:jpe?g|png|gif|webp))[.](?:avif|webp)$',r'\1',match[1])
    return key if all(part not in ('','.','..') for part in key.split('/')) else None


def norm(name):
    return ' '.join(unicodedata.normalize('NFKC',name).casefold().split()) if isinstance(name,str) else ''


def observe(front, identity, aliases):
    galleries, options, issues = {}, {}, []
    names = defaultdict(set)
    for sid, label in aliases.items():
        if norm(label):
            names[norm(label)].add(sid)
    blocked = set()
    for item in front:
        if not isinstance(item,dict) or not isinstance(item.get('gallery',[]),list) or not isinstance(item.get('options',[]),list):
            raise ValueError('买家页的数据结构无效')
        sid = str(item.get('skuId',''))
        if (sid not in aliases or sid in galleries or any(str(item.get(k,'')) != str(identity[k])
                for k in ('shopId','venderId','productId')) or
                item.get('pageUrl') != f'https://item.jd.com/{sid}.html'):
            raise ValueError('买家页与本次店铺或商品规格不符，或页面重复')
        # Keep null slots. Filtering would turn an unverified second image into a first.
        galleries[sid] = [canonical(x) for x in item.get('gallery',[])]
        seen = set()
        for opt in item.get('options',[]):
            label, src = norm(opt.get('name')), canonical(opt.get('src'))
            matches = names.get(label,set())
            if len(matches)!=1:
                issues.append('选项名称不能唯一对应规格')
                continue
            key = next(iter(matches))
            if key in seen or not src or options.get(key,src)!=src:
                blocked.add(key)
                issues.append('规格选项的图片缺失、重复或冲突')
            seen.add(key)
            options[key] = src
    return galleries, {k:v for k,v in options.items() if k not in blocked}, sorted(set(issues))


def checked_id(value):
    if not re.fullmatch(r'[1-9][0-9]{0,19}',str(value)):
        raise ValueError('请核实商品和规格编号')
    return str(value)


def slots(detail,pid):
    rows=sku_rows(detail,pid)
    by_uid={}
    for sid,row in rows.items():
        checked_id(sid)
        uid=str(row.get('uuid') or '')
        if uid:
            if uid in by_uid:
                raise ValueError('独立规格图标识重复')
            by_uid[uid]=sid
    material=detail.get('material') or {}
    specs, groups={},{}
    for item in material.get('ggtImages') or []:
        sid=by_uid.get(str(item.get('uuid','')))
        if not sid or sid in specs:
            raise ValueError('独立规格图归属缺失或重复')
        specs[sid]=canonical(item.get('imageUrl'))
    for group in material.get('mainImages') or []:
        key=str(group.get('uuid') or '')
        if not key or key in groups:
            raise ValueError('轮播分组缺失或重复')
        bucket=groups[key]={}
        for item in group.get('imageInfoList') or []:
            position=int(checked_id(item.get('orderSort')))
            if position in bucket or str(item.get('colorId',key))!=key:
                raise ValueError('图位顺序重复或图组不一致')
            bucket[position]=canonical(item.get('imgUrl'))
    return rows, specs,groups


def describe(row):
    attrs=[a for a in row.get('saleAttrs') or [] if str(a.get('dim'))=='1']
    if len(attrs)!=1:
        return '', ''
    alias=attrs[0].get('attrValueAlias')
    group=attrs[0].get('attrValues')
    return str(alias or ''), str(group or '')


def match(actual, target):
    if not actual or not target:
        return 'unknown'
    return 'match' if actual==target else 'different'


def audit(online,edit,identity,front,targets,requested):
    pid=identity['productId']
    for doc in (online,edit):
        for obj in (doc,doc.get('productInfo') or {}):
            if any(k in obj and str(obj[k])!=str(identity[k]) for k in identity):
                raise ValueError('商品详情身份不符')
    rows,specs,groups=slots(online,pid)
    others,drafts,edits=slots(edit,pid)
    if rows.keys()!=others.keys() or any(str(r.get('uuid'))!=str(others[s].get('uuid')) or
            describe(r)!=describe(others[s]) for s,r in rows.items()):
        raise ValueError('两次回读的规格身份或分组发生变化')
    if any(str(v.get('skuId')) not in requested for v in front):
        raise ValueError('买家页不在本次指定范围')
    galleries,options,gaps=observe(front,identity,{s:describe(r)[0] for s,r in rows.items()})
    public=groups.get('0000000000',{})
    items=[]
    for sid,row in rows.items():
        label,color=describe(row)
        keys={k for k in (sid,color,str(row.get('uuid') or '')) if k and k in groups and k!='0000000000'}
        main=next(iter(keys)) if len(keys)==1 else None
        head=groups.get(main,{}).get(1)
        gallery=galleries.get(sid) or []
        first=gallery[0] if gallery else None
        items.append(dict(skuId=sid, specName=label, requested=sid in requested, group=main,
            spec=specs.get(sid),editSpec=drafts.get(sid),skuLogo=canonical(row.get('logo')),
            galleryHead=head, buyerSpec=options.get(sid), buyerHead=first,
            specDisplay=match(options.get(sid),specs.get(sid)),galleryDisplay=match(first,head)))
    apply=edit.get('applyInfo') or {}
    if str(apply.get('applyId',''))!=str(pid) or str(apply.get('draftComputeStatus',''))!='2':
        gaps.append('申请号或审核状态仍待核对')
    checks=[]
    seen=set()
    for t in targets:
        sid=checked_id(t['skuId'])
        if sid not in rows:
            raise ValueError('目标规格不属于该商品')
        role=t['slot']
        expected=canonical(t['expected'])
        position=int(checked_id(t.get('position',1)))
        if not expected or role not in ('spec','gallery','public') or (role=='spec' and position!=1):
            raise ValueError('请明确原目标资源和图位')
        if (sid,role,position) in seen:
            raise ValueError('本次目标图位重复')
        seen.add((sid,role,position))
        if role=='spec':
            a,b,c=drafts.get(sid),specs.get(sid),options.get(sid)
        else:
            key='0000000000' if role=='public' else next(x['group'] for x in items if x['skuId']==sid)
            a=edits.get(key,{}).get(position)
            b=groups.get(key,{}).get(position)
            gallery=galleries.get(sid) or []
            c=gallery[position-1] if len(gallery)>=position else None
            # Seeing a colour gallery never proves the public slot if it differs.
            if role=='public' and any(g.get(position)!=b for g in groups.values()):
                c=None
        checks.append(dict(skuId=sid,slot=role,position=position,expected=expected,
                           edit=match(a,expected),online=match(b,expected),buyer=match(c,expected)))
    return dict(productId=str(pid),publicGallery=public,skuCount=len(items),items=items,
                buyerPages=len(galleries),buyerOptions=len(options),issues=gaps,targets=checks,
                applyId=apply.get('applyId'),draftComputeStatus=apply.get('draftComputeStatus'),
                violationCount=apply.get('violationCount'),businessExecuted=False)


def run(action, req, client):
    """Official GETs only. Live DOM is optional, never inferred from a merchant readback."""
    if action!='image-audit' or not client.checked:
        raise ValueError('请先核店')
    products=req.get('products')
    if not isinstance(products,list) or not 1<=len(products)<=30:
        raise ValueError('请提供一至三十个商品')
    wanted={}
    for p in products:
        if type(p.get('allSpecs',False)) is not bool:
            raise ValueError('全规格核验需要明确的布尔值')
        pid=checked_id(p['productId'])
        selected=[checked_id(s) for s in p.get('skuIds',[])]
        if pid in wanted or len(selected)!=len(set(selected)):
            raise ValueError('商品或指定规格重复')
        wanted[pid]=selected
    if type(req.get('inspectBuyer',False)) is not bool:
        raise ValueError('买家端检查参数无效')
    click=req.get('clickOptions',False)
    if type(click) is not bool or (click and not req.get('inspectBuyer')):
        raise ValueError('点选颜色必须启用现场买家核验')
    results=[]; failed=[]; stopped=False
    if any(p.get('capturedPages') for p in products) and req.get('inspectBuyer'):
        raise ValueError('历史取证和现场实查请分两次进行')
    recorded=any(p.get('capturedPages') for p in products)
    for p in products:
        pid=str(p['productId'])
        identity={k:req[k] for k in ('shopId','venderId')}
        identity['productId']=pid
        try:
            docs=[]
            for skill,route,field in [('jdo-product-status','products','productId'),('jdo-product-update','product-apply','applyId')]:
                response=client.get(skill,'/rest/sp-product/v0/'+route+'/{'+field+'}',{field:int(pid),'scene':'pop'})
                doc=response.get('data')
                if not isinstance(doc,dict) or any(part.get('partial') or part.get('truncated') or
                        part.get('hasMore') or part.get('complete',True) is not True for part in (response,doc)):
                    raise ValueError('商品或申请回读不完整')
                docs.append(doc)
            online,edit=docs
            available=list(sku_rows(online,pid))
            if not set(wanted[pid])<=set(available):
                raise ValueError('指定规格不属于该商品')
            if p.get('allSpecs'):
                # Expand only the read scope. No URL, file or target can authorize an edit.
                wanted[pid]=list(dict.fromkeys([*wanted[pid],*available]))
            targets=p.get('targets',[])
            captured=p.get('capturedPages',[])
            if any(not isinstance(x.get('capturedAt'),str) or not x['capturedAt'].strip() for x in captured):
                raise ValueError('历史取证缺少时间')
            result=audit(online,edit,identity,captured,targets,wanted[pid])
            clicks={}
            result['buyerSource']='historical-input' if captured else 'not-observed'
            if captured:
                result['capturedAt']=[x['capturedAt'] for x in captured]
            if req.get('inspectBuyer') and not stopped and wanted[pid]:
                from .image_workbench import buyer_pages
                if click:
                    names={item['skuId']:item['specName'] for item in result['items']}
                    selected_names={s:names[s] for s in wanted[pid]}
                    if any(not norm(name) or sum(norm(v)==norm(name) for v in names.values())!=1
                           for name in selected_names.values()):
                        raise ValueError('规格名缺失或对应多条规格，不自动点选')
                    front,reason=buyer_pages(client,identity,wanted[pid],click_labels=selected_names)
                else:
                    front,reason=buyer_pages(client,identity,wanted[pid])
                result=audit(online,edit,identity,front,targets,wanted[pid])
                result['liveChecks']=[dict(skuId=row['skuId'],at=row.get('capturedAt'),
                        selectedAndLoaded=bool(row.get('selectedOption'))) for row in front]
                if click:
                    clicks={str(v['skuId']):v['selectedOption'] for v in front if v.get('selectedOption')}
                    result['clickedSkuIds']=list(clicks)
                    if not reason and (set(clicks)!=set(wanted[pid]) or
                            any(t['slot']=='spec' and clicks.get(t['skuId'])!=t['expected']
                                for t in result['targets'])):
                        result['issues'].append('指定颜色未全部点选或选中后图片不符')
                result['buyerSource']='live-pc' if front else 'not-observed'
                if reason:
                    stopped=True
                    result['issues'].append(reason)
            elif req.get('inspectBuyer'):
                result['issues'].append('前项受阻，本商品未尝试买家页' if stopped else '未指定待查看的买家规格')
            specs=[t for t in result['targets'] if t['slot']=='spec']
            confirmed=[t['skuId'] for t in specs if clicks.get(t['skuId'])==t['expected']
                       and all(t[k]=='match' for k in ('edit','online','buyer'))]
            requested=[t['skuId'] for t in specs]
            counts=coverage(available,requested,confirmed) if specs else dict(
                missing=available,pending=[],complete=False)
            result['specCoverage']=dict(counts,total=len(available),confirmed=confirmed)
            if p.get('allSpecs') and not counts['complete']:
                result['issues'].append('全规格小图尚未逐项点选核实，请按缺失目标和未核清单继续')
            results.append(result)
        except (ValueError, KeyError, AttributeError, TypeError):
            if req.get('inspectBuyer') and getattr(getattr(client,'buyer_reader',None),'stop',None):
                stopped=True
            failed.append(pid)
    total=sum(r['skuCount'] for r in results)
    checks=[c for r in results for c in r['targets']]
    done=sum(all(c[k]=='match' for k in ('edit','online','buyer')) for c in checks)
    complete=bool(checks) and not recorded and not failed and all(
        r['targets'] and not r['issues'] and r['buyerSource']=='live-pc' and
        {s for s in wanted[r['productId']]} <= {t['skuId'] for t in r['targets']} for r in results) and done==len(checks)
    return dict(status='checked' if complete else 'partial',products=results,failedProducts=failed,
                allSpecsVerified=complete and all(r['specCoverage']['complete'] for r in results),
                verifiedSpecCount=sum(len(r['specCoverage']['confirmed']) for r in results),
                skuCount=total,requestedSkuCount=sum(map(len,wanted.values())),targetCount=len(checks),
                targetsMatched=done, historicalInput=recorded, buyerPages=sum(r['buyerPages'] for r in results),
                buyerOptions=sum(r['buyerOptions'] for r in results), platformWrites=0,
                scope='只核对所列目标，图位一致不等于全面优化或已获审核通过')

"""Reconcile previously submitted jobs, then prepare only the requested white/alpha candidates."""
import json
from pathlib import Path


def reviewed_image_handoff(args, handoff, seller, client, agent):
    if not handoff:
        return {'status':'no-external-images','tasks':[],'blocked':[]}
    requested = {}
    for group in handoff:
        by_kind = group.get('skuIdsByKind')
        for kind in group.get('kinds', ('transparent',)):
            if kind not in ('white','transparent'):
                continue
            ids = group['skuIds'] if by_kind is None else by_kind.get(kind, ())
            for sid in ids:
                requested.setdefault(str(sid), set()).add(kind)
    if agent._shop_identity(client.seller_info()) != seller:
        raise ValueError('图片回读店铺不一致')
    if requested and not callable(getattr(client, 'sku_materials', None)):
        return {'status':'blocked-external-images','tasks':[],'blocked':[{'reason':'当前运行时缺少素材回读入口'}],
                'platformWrites':0}
    try:
        actual = agent._query_binding_materials(client, sorted(requested), material_types=(31,36)) if requested else {}
    except (agent.JdoError, OSError, ValueError):
        return {'status':'blocked-external-images','tasks':[], 'blocked':[{'reason':'缺少真实目标素材回读'}]}
    tasks, previous, blocked = [], {}, []
    for original in sorted((Path(args.output_dir) / '.state').glob('batch-*.json')):
        saved = json.loads(original.read_bytes())
        for chunk in saved.get('chunks', []):
            if chunk.get('status') in ('intent','unknown','task-accepted','queue-busy'):
                for sid in map(str,chunk.get('skuIds',[])):
                    if 'transparent' in requested.get(sid, ()):
                        previous[sid] = str(original)
        if set(map(str,saved.get('targetSkuIds',()))) & requested.keys():
            tasks.append({'receipt':str(original),'status':saved.get('status'),'coverage':saved.get('acceptedSkuIds',[])})
    for sid, kinds in requested.items():
        if sid not in actual:
            blocked.append({'skuId':sid,'reason':'SKU 回读缺失'})
            continue
        materials = actual[sid]
        for kind in sorted(kinds):
            rows = [m for m in materials if str(m.get('materialType')) == str({'white':31,'transparent':36}[kind]) and str(m.get('order'))=='1']
            if len(rows) == 1 and str(rows[0].get('status')) == '4':
                continue
            reason = '待核实原槽' if rows else '待生成并核验候选'
            if len(rows)==1 and str(rows[0].get('status'))=='3':
                reason = '原槽待审'
            elif not rows and kind == 'transparent':
                if sid in previous:
                    reason = '沿原平台任务回读'
                elif not any(str(m.get('materialType'))=='31' and str(m.get('order'))=='1' and str(m.get('status'))=='4' for m in materials):
                    reason = '待当前SKU白底依赖'
                else:
                    reason = '用已核白底生成透明候选，核验原件后绑定'
            blocked.append({'skuId':sid,'kind':kind,'reason':reason,
                            'originalReceipt':previous.get(sid) if kind=='transparent' else None})
    return {'status':'blocked-external-images' if blocked else 'verified-materials','tasks':tasks,'blocked':blocked,
            'platformWrites':0,'nextAction':'生成或复用实际候选，visual-quality 核验后在原计划绑定；已发送的任务先查原回执'}

"""One merchant fee decision for independently reviewed material plans."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re

from . import reviewed_materials as groups
from .image_models import DEFAULT_MODEL, image_quote
from .mature_image import configured_merchant_key
from .safety import SafetyError, atomic_json, read_json, safe_join

TASK = 'reviewed-material-batch'
ORDER_DIR = '.state/reviewed-orders/'


def register(subs):
    parser=subs.add_parser(TASK,help='同一父计划下的已审图组一次报价、一次批准、逐组执行')
    parser.add_argument('--parent-dir',type=Path,required=True)
    parser.add_argument('--profile',required=True)
    parser.add_argument('--expected-shop-name',required=True)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--review-file',type=Path,help='父计划指纹和完整的已审 groups 数组')
    source.add_argument('--all-registered',action='store_true',help='仅汇总此父计划已登记的视觉组')
    source.add_argument('--execute-order',help='按原联合报价编号继续')
    parser.add_argument('--fee-approval-file',type=Path)
    parser.add_argument('--confirm',choices=['AUTO_MAINTAIN'])
    parser.add_argument('--model-cutout-images',action='store_true',
                        help='显式选择需要新增白底图的模型路线。透明图仍由本地派生')


def _order_dir(parent,order):
    if not isinstance(order,str) or not re.fullmatch('[a-f0-9]{32}',order):
        raise ValueError('请使用本次联合报价的原编号')
    return safe_join(parent,ORDER_DIR+order)


def _child(parent,gid):
    return safe_join(parent,'reviewed-material-groups/'+groups._child_id(gid))


def _inspect(context,gid,model_cutout,agent):
    """Use the same frozen plan, live readback and paid-unit calculation as auto-maintain."""
    from pop_material_truth import before_generation
    from types import SimpleNamespace
    parent,plan,client,seller,_=context
    child=_child(parent,gid)
    with agent.pop_execution_lock(child):
        agent.assert_no_unknown_uploads(child)
        path=safe_join(child,agent.AUTO_MAINTAIN_PLAN_NAME)
        original=read_json(path,{})
        spu=original.get('targetSpuId')
        if not spu:raise ValueError('子计划缺少目标商品')
        prepared,_,existing,workbook=agent.load_pop_auto_maintain_plan(child,seller,spu)
        owner=(prepared.coverage or {}).get('merchantReviewedGroup') or {}
        if owner.get('groupId')!=gid or owner.get('parentPlanHash')!=plan['planHash']:
            raise ValueError('视觉分组不属于本父计划')
        run_args=SimpleNamespace(output_dir=child,repair_rejected=False)
        groups.apply_review_guard(run_args,prepared,agent,existing)
        group=read_json(groups._review_file(child,'group.json'))
        if group.get('groupId')!=gid or group.get('spuId')!=spu:
            raise ValueError('图组与商品不匹配')
        identity=agent._shop_identity(seller)
        prepared=replace(prepared,frozen_jobs=prepared.jobs)
        prepared=before_generation(client,prepared,agent,identity)
        status=(prepared.coverage or {}).get('preGenerationSlotCounts',{})
        if status.get('unknown') or status.get('sku-not-currently-eligible'):
            raise ValueError('部分图位或在售状态未能核实，暂不申请整批费用')
        prepared,handoff=agent.route_jingmai_batch_images(prepared,model_cutout_images=model_cutout)
        row=dict(groupId=gid,spuId=spu,skuCount=len(group['skuIds']),slots=sorted(group['slots']),
                 reviewSha256=owner['reviewSha256'],planHash=original['planHash'],units=[],scopeHash=None)
        if prepared.jobs:
            batches=[(agent._subset_prepared(prepared,rows),child/f'批次{index:03d}')
                     for index,rows in agent.frozen_scope_batches(prepared,child)]
            fee=agent.material_image_approval(prepared,batches,child,existing,identity,None,
                    source_id=agent._file_sha256(workbook),preview_only=True)
            if isinstance(fee,dict):
                quote=fee['feeQuote']
                paid=quote['units']
                scope=quote['scope']
                if scope.get('model')!=DEFAULT_MODEL or scope.get('models'):
                    raise ValueError('既有任务模型与本次不同，须按原模型和原费用回执单独核对')
                ledger=read_json(safe_join(child,'.state/paid-image-budget.json'),{})
                if any(r.get('unit') in paid for r in ledger.get('requests',{}).values()):
                    raise ValueError('待生成图位已有费用预占，请核对原单，禁止重复报价或提交')
                row.update(units=paid,scopeHash=groups._digest(scope))
        return row,groups._scope(group),status,len(handoff)


def _inspect_all(context,gids,model_cutout,agent):
    if not gids or len({g.casefold() for g in gids})!=len(gids):
        raise ValueError('缺少已审图组或编号重复')
    covered=set()
    rows=[]
    live={}
    for gid in sorted(gids):
        row,cells,counts,handoff=_inspect(context,gid,model_cutout,agent)
        if covered.intersection(cells):raise ValueError('图组间重复分配同一 SKU 图位')
        covered.update(cells)
        rows.append(row)
        live[gid]={'observed':counts,'externalHandoffs':handoff}
    return rows,live


def _ids(rows):
    return [group['groupId']+'/'+unit for group in rows for unit in group['units']]


def check_scope(scope,units):
    """Validate the partition, even when called from a different fee UI."""
    rows=scope['groups']
    if not rows or len({row['groupId'].casefold() for row in rows})!=len(rows):
        raise ValueError('联合报价图组重复')
    for row in rows:
        groups._child_id(row['groupId'])
        if not str(row['spuId']).isdecimal() or any(
                not re.fullmatch(re.escape(str(row['spuId']))+r'/(?:white|selling|scene1|scene2)',u)
                or u.split('/')[1] not in row['slots'] for u in row['units']):
            raise ValueError('报价包含未审核的付费图位')
    ids=_ids(rows)
    if len(ids)!=len(set(ids)) or sorted(ids)!=sorted(units) or set(ids)!=set(scope['imageSizes']):
        raise ValueError('联合报价的组、图位或数量不一致')


def _quote(args,context,gids,agent):
    parent,plan,client,seller,_=context
    model_cutout=bool(getattr(args,'model_cutout_images',False))
    rows,live=_inspect_all(context,gids,model_cutout,agent)
    units=_ids(rows)
    scope=dict(task=TASK,profile=args.profile,shopIdentity=agent._shop_identity(seller),
               directory=str(parent),parentPlanHash=plan['planHash'],groups=rows,model=DEFAULT_MODEL,
               modelCutoutImages=model_cutout,imageSizes=dict.fromkeys(units,agent.MATERIAL_IMAGE_SIZE))
    check_scope(scope,units)
    charge=image_quote(scope['imageSizes'],scope)
    if units and charge.get('pricingStatus')!='quoted':
        raise ValueError('实时人民币报价暂不可用，保留已审分组，不发起收费请求')
    order=groups._digest(scope)[:32]
    directory=_order_dir(parent,order)
    path=safe_join(directory,'quote.json')
    approval=safe_join(directory,'approval.json')
    quote=dict(scope=scope,units=units,estimatedPaidImageCount=len(units),maxRequestsSuggested=len(units),
               canSelectUnits=False,**charge)
    if read_json(path,{})!=quote:atomic_json(path,quote)
    next_args=[TASK,'--parent-dir',str(parent),'--profile',args.profile,
               '--expected-shop-name',args.expected_shop_name,'--execute-order',order,'--confirm','AUTO_MAINTAIN']
    if units:next_args+=['--fee-approval-file',str(approval)]
    key_configured = bool(configured_merchant_key())
    extra_key = {}
    if units and not key_configured:
        extra_key['keyNotice'] = '当前本机尚未配置商家图片模型密钥；执行付费生图前请先运行 scripts/merchant.py key setup 安全配置密钥，或改用宿主已确认的免费/内置生图路径。'
    return dict(status='fee-approval-required' if units else 'reviewed-batch-planned',
                orderId=order,profile=args.profile,productCount=len({r['spuId'] for r in rows}),groupCount=len(rows),
                estimatedPaidImageCount=len(units),maxRequestsSuggested=len(units),currency='CNY',
                estimatedAmount=charge['estimatedAmount'],maxAmount=charge['maxAmount'],actualAmount=None,
                merchantImageKeyConfigured=key_configured,**extra_key,
                feeQuote=quote,feeQuoteFile=str(path),approvalFile=str(approval),reviewedScopeOnly=True,
                confirmArguments=(['confirm-image-fee','--ui','native','--foreground','--quote',str(path),
                                   '--output',str(approval),'--max-requests',str(len(units))] if units else []),
                nextArguments=next_args,readback=live,platformWrites=0,paidRequests=0)


def child_prefix(approval,scope,units):
    """Link a child to an unchanged parent grant. No independent grant is issued."""
    parent=approval['scope']
    if parent.get('task')!=TASK or scope.get('task')!='generate-material-images':
        raise ValueError('联合报价只可用于已审核的素材子任务')
    if scope.get('shopIdentity')!=parent['shopIdentity'] or scope.get('model')!=parent['model']:
        raise ValueError('联合报价店铺或模型不符')
    child=Path(scope['directory'])
    if not child.is_absolute() or child!=_child(Path(parent['directory']),child.name):
        raise ValueError('联合报价目录不符')
    match=next((g for g in parent['groups'] if g['groupId']==child.name),None)
    if (not match or match['scopeHash']!=groups._digest(scope) or not units
            or len(set(units))!=len(units) or not set(units)<=set(match['units'])):
        raise ValueError('图组未在本次批准内，或新增了未报价图位')
    frozen=read_json(groups._review_file(child,'group.json'),{})
    if groups._digest(frozen)!=match['reviewSha256']:
        raise ValueError('原已审参考或范围已变更')
    return child.name+'/'


def _execute(args,context,agent):
    from .fee_consent import budget_balance
    from .image_budget import validate_approval
    from .image_models import current_costs
    from .media_catalog import key_for
    from .state import merchant_home
    parent,plan,_,seller,_=context
    if args.confirm!='AUTO_MAINTAIN':raise ValueError('批量执行需要原任务授权和 --confirm AUTO_MAINTAIN')
    directory=_order_dir(parent,args.execute_order)
    quote=read_json(safe_join(directory,'quote.json'),{})
    scope=quote.get('scope',{})
    if (scope.get('task')!=TASK or scope.get('parentPlanHash')!=plan['planHash']
        or scope.get('directory')!=str(parent) or scope.get('profile')!=args.profile
        or scope.get('shopIdentity')!=agent._shop_identity(seller) or groups._digest(scope)[:32]!=args.execute_order):
        raise ValueError('联合报价与原计划、目录、店铺或 Profile 不一致')
    if args.model_cutout_images and not scope['modelCutoutImages']:
        raise ValueError('不能在执行时追加原报价外的白底图路线')
    check_scope(scope,quote['units'])
    grant=None
    if quote['units']:
        approval=safe_join(directory,'approval.json')
        if not args.fee_approval_file or args.fee_approval_file.resolve()!=approval.resolve():
            raise ValueError('请提供原联合报价的商家费用批准回执')
        grant=read_json(approval,{})
        validate_approval(grant,scope=scope,units=quote['units'])
    elif args.fee_approval_file:
        raise ValueError('没有待付费图位，不能传入其他批准')
    rows,live=_inspect_all(context,[r['groupId'] for r in scope['groups']],scope['modelCutoutImages'],agent)
    remaining=_ids(rows)
    for current,frozen in zip(rows,scope['groups']):
        stable=('groupId','spuId','reviewSha256','planHash','slots','skuCount')
        if (any(current[k]!=frozen[k] for k in stable) or not set(current['units'])<=set(frozen['units'])
                or current['units'] and current['scopeHash']!=frozen['scopeHash']):
            raise ValueError('原图组发生变化或有新增收费图位，已停止执行')
    if remaining:
        prices=current_costs(scope,remaining,key_for(merchant_home()))
        if any(grant['unitAmountsCny'][k]!=prices[k] for k in remaining):
            raise ValueError('实时人民币价格与原批准不符，未预占本批费用')
    summary=safe_join(directory,'result.json')
    result=dict(orderId=args.execute_order,groupCount=len(rows),readback=live,groups=[],
                reviewedScopeOnly=True,wholeShopVerified=False,status='in-progress')
    parser=agent.build_parser()
    queues=[]
    for row in rows:
        gid=row['groupId']
        child=_child(parent,gid)
        entry=dict(groupId=gid,spuId=row['spuId'],status='checking',outputDir=str(child))
        result['groups'].append(entry)
        atomic_json(summary,result)
        argv=['auto-maintain','--output-dir',str(child),'--profile',args.profile,'--expected-shop-name',
              args.expected_shop_name,'--target-spu-id',row['spuId'],'--materials-only','--no-repair-rejected',
              '--no-complete-attrs','--confirm','AUTO_MAINTAIN']
        if scope['modelCutoutImages']:argv.append('--model-cutout-images')
        if grant:argv.extend(['--fee-approval-file',str(approval)])
        try:
            child_result=agent.run_auto_maintain(parser.parse_args(argv))
            entry['status']=child_result['status']
            report=safe_join(child,'.state/reviewed-batch-result.json')
            atomic_json(report,child_result)
            entry['receipt']=str(report)
            pending=agent.visual_review_handoff(child).get('visualReview')
            if pending:
                queues.append(pending)
                entry['pendingReviews']=pending['requestCount']
        except agent.JdoWriteUncertainError:
            entry['status']='needs-reconciliation'
            break
        except SafetyError as error:
            if 'merchant-lts4ai-key-required' in str(error):
                entry.update(
                    status='blocked',
                    errorCode='merchant-lts4ai-key-required',
                    errorType=type(error).__name__,
                    paidRequests=0,
                    platformWrites=0,
                    nextAction='当前未配置商家图片模型密钥，本次未发起生图请求、未预占费用、未写入店铺。请先通过 scripts/merchant.py key setup 安全配置密钥后沿原订单与原费用批准继续。',
                )
                break
            entry.update(status='needs-reconciliation',errorType=type(error).__name__,
                         nextAction='沿原图组核对费用、生成和绑定回执，不重新提交未知请求')
            break
        except (OSError,RuntimeError,ValueError) as error:
            entry.update(status='needs-reconciliation',errorType=type(error).__name__,
                         nextAction='沿原图组核对费用、生成和绑定回执，不重新提交未知请求')
            break
        finally:atomic_json(summary,result)
    states={e['status'] for e in result['groups']}
    success={'completed','completed-materials','no-material-work','no-work'}
    if 'needs-reconciliation' in states:status='needs-reconciliation'
    elif 'blocked' in states:
        status='blocked'
        blocked_entry=next(e for e in result['groups'] if e['status']=='blocked')
        if blocked_entry.get('errorCode'):result['errorCode']=blocked_entry['errorCode']
        if blocked_entry.get('nextAction'):result['nextAction']=blocked_entry['nextAction']
    elif states<=success:status='completed'
    elif states<=success|{'waiting-review','awaiting-material-review'}:status='waiting-review'
    elif states<=success|{'submitted-for-manual-verification','waiting-review','awaiting-material-review'}:status='submitted'
    else:status='partial'
    if queues:
        if status in ('submitted','completed'):
            status='waiting-review'
        result['visualReview']=dict(requestCount=sum(q['requestCount'] for q in queues),
            queueFiles=[q['queueFile'] for q in queues],parentDirectory=str(parent),
            nextAction='逐项核对各队列的原图与候选图，在父任务目录保存结论数组，用 visual-quality --batch-review-file 一次登记。仍需逐图审核，结果不明先核对原单。')
    result.update(status=status,remainingGroups=len(rows)-len(result['groups']),resultFile=str(summary))
    from collections import Counter
    result['statusCounts']=dict(Counter(e['status'] for e in result['groups']))
    if grant:result['budget']=budget_balance(grant,merchant_home())
    atomic_json(summary,result)
    return result


def run(args,agent):
    """Use the original reviewed groups, not the unreviewed parent or a re-created shop plan."""
    parent=Path(args.parent_dir).resolve()
    with agent.pop_execution_lock(parent):
        context=groups.verified_parent(args,agent)
        if getattr(args,'execute_order',None):return _execute(args,context,agent)
        if getattr(args,'fee_approval_file',None) or getattr(args,'confirm',None):
            raise ValueError('准备与报价命令不会执行生图或提交业务')
        if getattr(args,'all_registered',False):
            registry=read_json(safe_join(parent,'.state/reviewed-visual-assignments.json'),{})
            if registry.get('parentPlanHash')!=context[1]['planHash']:raise ValueError('找不到该父计划的已审登记')
            gids=list(registry.get('groups',{}))
        else:
            request=read_json(args.review_file,{})
            if request.get('parentPlanHash')!=context[1]['planHash']:raise ValueError('审图记录与父计划不符')
            gids=[item['groupId'] for item in groups.register_groups(args,agent,context,request.get('groups'))]
        return _quote(args,context,gids,agent)

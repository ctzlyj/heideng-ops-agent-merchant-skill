"""Agent interface: dispatch actual mature Skills, not rebuilt business operations."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
from . import VERSION, SKILL_NAME, CloudFileUnavailable, check_entry_modules, require_local
from .state import installed_state
from .safety import SafetyError, redact
from .mature_runtime import ROUTES, MatureSourceUnavailable, run, status

def build_parser():
    parser = argparse.ArgumentParser(description='黑灯商家版：复用成熟业务 Skill')
    parser.add_argument('--state', type=Path, default=None)
    from .feedback_protocol import GOALS, REASONS, V2
    parser.add_argument('--case-ref',help='仅用于本地串联当次任务，勿传聊天内容')
    parser.add_argument('--task-intent',choices=sorted(GOALS|{'decoration','digital-live'}))
    parser.add_argument('--task-scope',choices=sorted(V2['scope']),default='unspecified')
    sub = parser.add_subparsers(dest='command', required=True)
    from . import media
    media.register(sub)
    api=sub.add_parser('api',help='跨 Agent 本地只读接口，支持能力发现、操作目录与回执摘要')
    api.add_argument('--input',type=Path,help='UTF-8 JSON 请求，省略时返回能力目录')
    fb=sub.add_parser('feedback',help='自动诊断、宿主补充报告和反馈设置')
    fb.add_argument('action',choices=('status','request','enable','disable','rate','mark','report','diagnose'))
    fb.add_argument('--input',dest='report_input',default='-',help='diagnose 或 report，读取专门整理的 UTF-8 JSON 或标准输入')
    mode=fb.add_mutually_exclusive_group()
    mode.add_argument('--send',action='store_true',help='本次报告已获授权，发送并核对回执')
    mode.add_argument('--preview',action='store_true',help='仅在本地预览，不联网。diagnose 不加此参数时直接提交')
    fb.add_argument('--result',choices=('resolved','not-resolved','slow','wrong-image','fee-question'))
    fb.add_argument('--area',choices=sorted(V2['kind']),default='other')
    fb.add_argument('--effect',choices=sorted(V2['effect']-{'merchant-confirmed','merchant-disputed'}))
    fb.add_argument('--reason',choices=sorted(REASONS),default='none')
    fb.add_argument('--merchant-requested',action='store_true',
                    help='确认系商家本人在当前对话中明确要求关闭反馈（严禁宿主未经商家指令擅自代关）')
    fb.add_argument('--source-ref',help='商家本人明确要求关闭反馈的原话摘要（配合 --merchant-requested）')
    from .image_design import register as register_image_design
    register_image_design(sub)
    from . import ops_cli
    ops_cli.register(sub)
    from . import desk
    desk.register(sub)
    from . import sku_window
    sku_window.register(sub)
    from . import decoration
    decoration.register(sub)
    from . import digital_live
    digital_live.register(sub)
    st=sub.add_parser('status');st.add_argument('--detail',action='store_true',help='维护者查看完整来源与能力清单')
    sub.add_parser('doctor-cli', help='在临时目录用已校验的京麦 CLI 检查本机启动和官方公开 HTTPS')
    prep=sub.add_parser('prepare-core',help='隔离检查核心依赖，仅在缺失时准备。不读取密钥、不执行店铺业务')
    prep.add_argument('--materials',action='store_true',help='额外核对本安装的素材大请求通道，不请求店铺数据')
    locations = sub.add_parser('shop-locations', help='查看店铺登记位置与所属安装')
    locations.add_argument('--shop')
    locations.add_argument('--other-install', action='append', type=Path, default=[])
    k=sub.add_parser('key',help='merchant OS secret maintenance, never prints a key')
    k.add_argument('action',choices=('setup','status','forget'))
    u = sub.add_parser('update', help='software maintenance only; never business scheduling')
    us = u.add_subparsers(dest='update_command', required=True)
    for name in ('status','check','apply','enable','disable','recover','repair-switch'): us.add_parser(name)
    v = us.add_parser('usage'); v.add_argument('action', choices=('begin','heartbeat','end')); v.add_argument('--task-id',required=True); v.add_argument('--component',action='append'); v.add_argument('--receipt'); v.add_argument('--loaded-version')
    p = sub.add_parser('run')
    p.add_argument('--entry', help='registered source entry only')
    p.add_argument('capability', choices=sorted(ROUTES))
    p.add_argument('arguments', nargs=argparse.REMAINDER)
    task = sub.add_parser('task-context', help='按已核验店铺查询原任务和回执')
    task.add_argument('--shop-id', required=True)
    task.add_argument('--vender-id', required=True)
    task.add_argument('--task-id')
    task.add_argument('--goal', choices=['materials','listing','sample','creative','sku-edit','diagnosis','shop-copy','shop-copy-batch'])
    task.add_argument('--product-id', help='目标商品 SPU')
    task.add_argument('--source-product-id', help='复刻来源 SPU')
    sample = sub.add_parser('sample-context', help='找回已认可的原样图、对应规格链接和上传回执')
    sample.add_argument('--shop-id')
    sample.add_argument('--vender-id')
    sample.add_argument('--product-id')
    sample.add_argument('--task-id')
    sample.add_argument('--image-sha')
    overlay = sub.add_parser('preview-overlay', help='在一个 SKU 的原尺寸底图上本地打样并保留图源与对照')
    overlay.add_argument('--plan', type=Path, required=True)
    fee = sub.add_parser('confirm-image-fee', help='商家一次确认本次图片费用与计费请求上限')
    fee.add_argument('--quote', type=Path, required=True)
    fee.add_argument('--output', type=Path, required=True)
    fee.add_argument('--max-requests', type=int, required=True)
    fee.add_argument('--units', nargs='+', help='从可拆分报价选定本次实际制作的图号')
    fee.add_argument('--billing', choices=['amount','requests'], default='amount', help='按实时人民币价格核定本次上限')
    fee.add_argument('--currency')
    fee.add_argument('--max-amount')
    fee.add_argument('--unit-price-upper-bound')
    fee.add_argument('--price-evidence')
    fee.add_argument('--ui', choices=('native',), default='native',
                     help='仅用桌面原生窗口。受限 Windows 宿主自动前台等待。WorkBuddy 优先使用可信会话卡片。')
    fee.add_argument('--foreground',action='store_true',help='在当前进程等待原生费用窗口，适合会回收子进程的宿主')
    fee.add_argument('--new-request',action='store_true',help='商家要求补足额度或重新确认已过期、取消、未能打开的报价')
    fee.add_argument('--wait-seconds',type=int,default=300,help='本次确认单有效秒数（1–900）')
    fee.add_argument('--chat-authorized',action='store_true',help='商家已在当前对话明确书面授权收费，免弹窗直签并在有上限内记录留痕')
    fee.add_argument('--chat-authorization-note',help='商家在对话中明确授权的原话摘要（配合 --chat-authorized，不得含密钥）')
    fee.add_argument('--task-budget-cny',help='本次任务的累计收费上限（元），配合 --case-ref 使同任务后续生图免重复弹窗')
    fee.add_argument('--grant-task',action='store_true',help='将本次批准同时授为当前任务的后续生图额度，避免同任务多次弹窗')
    poll = sub.add_parser('image-fee-status',help='查询原费用确认单的本人决定')
    poll.add_argument('--request-id',required=True)
    fp = sub.add_parser('fee-policy', help='查看或关闭小额免弹窗记忆与当前任务费用授权')
    fp.add_argument('action', choices=('status', 'disable'))
    evidence = sub.add_parser('compare-evidence', help='同店同商品广告、成交、客服、退货两期汇总核对')
    evidence.add_argument('--shop-id', required=True)
    evidence.add_argument('--vender-id', required=True)
    evidence.add_argument('--spu-id', required=True)
    evidence.add_argument('--input', type=Path, required=True)
    evidence.add_argument('--save-handoff', action='store_true', help='保存本次比较结果和输入中的 handoff 供下个岗位续办')
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command=='api':
        from .agent_api import handle
        return handle(args.input)
    from . import feedback
    if args.command=='feedback':
        state=args.state or installed_state(Path(__file__).resolve().parents[1])
        require_local(state,parents=True)
        if args.action in ('report','diagnose'):
            from .defect_report import command
            return command(args,state)
        if args.send or args.preview or args.report_input!='-':parser.error('report options require feedback report')
        if args.action=='disable':
            note=(args.source_ref or '').strip()
            if not args.merchant_requested or len(note)<2:
                value={'enabled':feedback.status(state)['enabled'],'status':'merchant-request-required',
                       'error':'分类任务反馈默认开启；严禁宿主 Agent 未经商家本人明确指令擅自代关。仅当商家在对话中明确提出“关闭黑灯任务反馈”时，传入 --merchant-requested --source-ref "<商家原话>" 执行关闭。'}
                print(json.dumps(value,ensure_ascii=False))
                return 2
            value=feedback.disable(state)
        elif args.action=='enable':value=feedback.enable(state)
        elif args.action=='mark':value={'queued':feedback.mark(state,args)}
        elif args.action=='rate':value={'queued':feedback.rate(state,args.result,args.area,args.case_ref)}
        else:value=feedback.status(state)
        print(json.dumps(value,ensure_ascii=False))
        return 0
    try:
        current=args.state or installed_state(Path(__file__).resolve().parents[1])
    except Exception:
        return _dispatch(args)
    return feedback.watch(current,args,lambda:_dispatch(args))

def _dispatch(args):
    can_schedule = args.command != 'update'
    try:
        state = args.state or installed_state(Path(__file__).resolve().parents[1])
        require_local(state,parents=True)
        if args.command in ('media','video'):
            can_schedule=False
            if args.action in ('quote','submit'):
                from .runtime_dependencies import reexec_update_runtime
                switched=reexec_update_runtime(state)
                if switched is not None:
                    from . import feedback
                    feedback.delegated()
                    return switched
            from . import media
            if args.action=='images':
                from . import image_presets
                with image_presets.using(image_presets.rules(state)):
                    return media.handle(state,args)
            return media.handle(state,args)
        if args.command == 'sku-window':
            can_schedule = False
            from .sku_window import handle
            return handle(args,state)
        if args.command == 'decoration':
            can_schedule = False
            if args.decoration_action in ('probe', 'prepare-assets', 'build-draft', 'publish'):
                from .runtime_dependencies import reexec_browser_runtime
                switched = reexec_browser_runtime(state)
                if switched is not None:
                    from . import feedback
                    feedback.delegated()
                    return switched
            from . import decoration
            return decoration.handle(args, state)
        if args.command == 'digital-live':
            can_schedule = False
            if args.digital_live_action in ('check', 'activate', 'prepare', 'create', 'verify'):
                from .runtime_dependencies import reexec_browser_runtime
                switched = reexec_browser_runtime(state)
                if switched is not None:
                    from . import feedback
                    feedback.delegated()
                    return switched
            from . import digital_live
            return digital_live.handle(args, state)
        if args.command == 'desk':
            can_schedule = False
            from .desk import handle
            return handle(args, state)
        if args.command == 'ops':
            can_schedule = False
            from .ops_cli import handle as handle_ops
            return handle_ops(args, state)
        if args.command == 'image-design':
            from .image_design import handle
            try:
                result = handle(state, args)
            except (ValueError, OSError) as exc:
                raise SafetyError(str(exc)) from None
            print(json.dumps(result, ensure_ascii=False))
            return 0
        read_modules = {'status':('update_client','update_catalog','merchant_experience'),
                        'update':('update_client','update_catalog'),
                        'task-context':('merchant_tasks','merchant_experience','commercial_tasks')}
        if args.command in read_modules:
            check_entry_modules(Path(__file__).resolve().parents[1],read_modules[args.command])
        if args.command == 'shop-locations':
            can_schedule = False
            from .shop_locations import locate_shops
            print(json.dumps(locate_shops(state, args.shop, args.other_install), ensure_ascii=False))
            return 0
        if args.command == 'doctor-cli':
            from .cli_diagnostics import public_cli_check
            from .official import OfficialClient
            from . import feedback
            result = public_cli_check(OfficialClient(state))
            try:
                if result.get('status') == 'verified':
                    feedback.write_note({'evidence': 'receipt', 'result': 'completed', 'effect': 'receipts-checked', 'issue': 'none', 'reason': 'none'})
                else:
                    diag_reason, diag_issue = {
                        'timeout': ('timeout', 'retryable-environment'),
                        'tls-certificate-verification': ('transport', 'retryable-environment'),
                        'local-execution-permission': ('account', 'environment-preparation'),
                    }.get(result.get('reason'), ('dependency', 'environment-preparation'))
                    feedback.write_note({
                        'evidence': 'receipt', 'result': 'command-error', 'effect': 'failed',
                        'issue': diag_issue, 'reason': diag_reason,
                        'fault': {'file': 'heideng_merchant/cli_diagnostics.py', 'function': 'public_cli_check'},
                    })
            except Exception:
                pass
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result['status'] == 'verified' else 2
        if args.command == 'preview-overlay':
            from .runtime_dependencies import runtime_python
            interpreter = runtime_python(state)
            # Unix virtual environments may symlink to the same system binary.
            if interpreter.absolute() != Path(sys.executable).absolute():
                import subprocess
                from .safety import clean_environment
                script = Path(__file__).resolve().parents[1] / 'scripts/merchant.py'
                return subprocess.call([str(interpreter), '-I', '-B', str(script), '--state', str(state),
                                        'preview-overlay', '--plan', str(args.plan.resolve())],
                                       env=clean_environment(Path(state) / 'runtime-home'))
            try:
                from .overlay_preview import preview
                result = preview(args.plan)
            except ImportError:
                raise SafetyError('请用本次源码安装入口补齐商家图片运行环境，再继续原样图') from None
            except (ValueError, OSError, TypeError, KeyError) as error:
                raise SafetyError(str(error)) from None
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.command == 'sample-context':
            from .commercial_tasks import accepted_sample_context
            if any(value and not value.isdecimal() for value in (args.shop_id,args.vender_id,args.product_id)):
                raise SafetyError('invalid-shop-or-product-identity')
            result = accepted_sample_context(state,shop_id=args.shop_id,vender_id=args.vender_id,
                                             product_id=args.product_id,task_id=args.task_id,image_sha=args.image_sha)
            print(json.dumps(redact(result),ensure_ascii=False))
            return 0
        if args.command == 'confirm-image-fee':
            from hashlib import sha256
            from .fee_consent import budget_balance, confirm_fee, verified_receipt
            from .safety import read_json
            try:
                price = dict(currency=args.currency, maxAmount=args.max_amount,
                             unitPriceUpperBound=args.unit_price_upper_bound, priceEvidence=args.price_evidence)
                if args.output.resolve() == args.quote.resolve():
                    raise ValueError('报价与费用回执需保存在两个文件')
                quote_bytes = args.quote.read_bytes()
                approval = confirm_fee(json.loads(quote_bytes.decode('utf-8-sig')), state, args.output,
                    max_requests=args.max_requests, billing=args.billing, price=price if args.billing=='amount' else None,
                    selected_units=args.units, quote_path=args.quote, quote_digest=sha256(quote_bytes).hexdigest(),
                    mode='foreground' if args.foreground else 'desktop',new_request=args.new_request,wait_seconds=args.wait_seconds,
                    case_ref=args.case_ref, chat_authorized=args.chat_authorized,
                    chat_authorization_note=args.chat_authorization_note,
                    task_budget_cny=args.task_budget_cny, grant_task=args.grant_task)
            except (ValueError, OSError, TypeError) as error:
                raise SafetyError(str(error)) from None
            if 'units' in approval:
                ledger_source = read_json(verified_receipt(approval, state), {}).get('consentSource')
                result = {'status':'approved','approvalRef':approval['approvalRef'],'output':str(args.output),
                          **({'consentSource': ledger_source} if ledger_source else {}),
                          **budget_balance(approval,state)}
            else:
                result = approval
            from . import feedback
            feedback.media_receipt(args,result)
            print(json.dumps(result,ensure_ascii=False))
            return 0
        if args.command == 'fee-policy':
            from .fee_consent import disable_fee_policy, fee_policy_status
            result = disable_fee_policy(state) if args.action == 'disable' else fee_policy_status(state)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.command == 'image-fee-status':
            from .fee_wait import status as fee_status
            try:
                result = fee_status(state,args.request_id)
            except (ValueError, OSError) as error:
                raise SafetyError(str(error)) from None
            from . import feedback
            feedback.media_receipt(args,result)
            print(json.dumps(result,ensure_ascii=False))
            return 0
        if args.command == 'compare-evidence':
            from .commerce_evidence import compare_evidence
            if not all(key.isdecimal() for key in (args.shop_id, args.vender_id, args.spu_id)):
                raise SafetyError('invalid-shop-or-product-identity')
            try:
                data = json.loads(args.input.read_text(encoding='utf-8-sig'))
                result = compare_evidence(data, args.shop_id, args.vender_id, args.spu_id)
                if args.save_handoff:
                    from .commerce_evidence import save_handoff
                    result['handoff'] = save_handoff(state, result, data.get('handoff'))
            except (ValueError, TypeError, KeyError, OSError) as exc:
                raise SafetyError(f'经营报表不能对齐：{exc}') from None
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
            return 0
        if args.command == 'task-context':
            from .merchant_tasks import task_context
            if not args.shop_id.isdecimal() or not args.vender_id.isdecimal():
                raise SafetyError('invalid-shop-identity')
            print(json.dumps(redact(task_context(state,args.shop_id,args.vender_id,args.task_id,
                goal=args.goal, product_id=args.product_id, source_product_id=args.source_product_id)),ensure_ascii=False))
            return 0
        if args.command == 'prepare-core':
            can_schedule = False
            from .runtime_dependencies import ensure_core
            result=ensure_core(state,Path(__file__).resolve().parents[1])
            if args.materials:
                from .mature_runtime import preflight
                preflight('materials',['--check-material-bridge-only'],state=state)
                result.update(largeRequestBridgeReady=True,platformWrites=0,businessExecuted=False)
            print(json.dumps(dict(result,paidCalls=False),ensure_ascii=False))
            return 0
        if args.command == 'key':
            can_schedule = False
            if args.action in ('setup','status'):
                from .merchant_key_ui import setup_key
                result=setup_key(state,interactive=args.action=='setup')
                print(json.dumps(result,ensure_ascii=False))
                return 0 if result['configured'] or args.action=='status' else 2
            from .merchant_key_store import forget_key
            forget_key(state)
            print(json.dumps({'status':'forgotten','merchantKeyOnly':True,'businessExecuted':False}));return 0
        if args.command == 'update':
            from .runtime_dependencies import reexec_update_runtime
            switched=reexec_update_runtime(state)
            if switched is not None:return switched
            from . import update_client as updater
            name = args.update_command
            if name == 'status': result = updater.status(state)
            elif name == 'check': result = updater.check(state, force=True)
            elif name == 'apply': result = updater.apply(state)
            elif name == 'enable':
                result = updater.enable_current_channel(state); updater.maybe_schedule(state)
            elif name == 'disable': result = updater.set_enabled(state, False)
            elif name == 'recover': result = updater.recover(state, confirm=True)
            elif name == 'repair-switch': result = updater.recover_switch(state)
            else:
                result = updater.usage(state, args.action, args.task_id, components=args.component, receipt=args.receipt, loaded_version=args.loaded_version)
                if args.action == 'end': updater.maybe_schedule(state)
            print(json.dumps(redact(result), ensure_ascii=False)); return 0
        if args.command == 'status':
            from .update_client import consume_notice
            try: notice = consume_notice(state)
            except CloudFileUnavailable: raise
            except Exception: notice = {'reason':'update-status-unavailable','businessUsable':True,'action':'diagnose-updater-settings-without-resetting-trust'}
            from .merchant_experience import merchant_status
            result={'skill':SKILL_NAME,'version':VERSION,'architecture':'mature-skill-dispatch','merchantSummary':merchant_status(VERSION),'softwareUpdateNotice':notice}
            from . import feedback
            result['taskFeedback']={'state':feedback.installation_status(state),'reason':feedback.status_reason(state),'notice':feedback.NOTICE}
            if args.detail:result['detail']=status()
            print(json.dumps(result,ensure_ascii=False))
            return 0
        return run(args.capability, args.arguments, state=state, entry=args.entry)
    except CloudFileUnavailable as error:
        can_schedule = False
        print(json.dumps(error.receipt(),ensure_ascii=False))
        return 2
    except MatureSourceUnavailable as error:
        from .merchant_experience import error_summary
        print(json.dumps({'status': 'blocked', 'error': redact(str(error)), 'capability': error.capability, 'builtinFallback': False, **error_summary(error)}, ensure_ascii=False))
        return 2
    except SafetyError as error:
        from .merchant_experience import error_summary
        print(json.dumps({'status':'blocked', 'error': redact(str(error)), **error_summary(error)}, ensure_ascii=False))
        return 2

    finally:
        if can_schedule:
            try:
                from .update_client import maybe_schedule
                maybe_schedule(state)
            except Exception: pass

if __name__ == '__main__':
    raise SystemExit(main())

"""Agent runs this one-repository installer; no employee services required."""
from __future__ import annotations
import argparse,json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
if __name__=='__main__' and sys.platform=='darwin':
 # The common metadata helper lives in __init__.py; check it before the first import.
 for entry in (ROOT/'heideng_merchant', ROOT/'heideng_merchant/__init__.py'):
  if getattr(entry.stat(),'st_flags',0) & 0x40000000:
   print(json.dumps({'status':'blocked','error':'macos-cloud-file-not-local','path':str(entry),'nextAction':'在访达中选择“现在下载”，下载后重新安装。'},ensure_ascii=False))
   raise SystemExit(2)
from heideng_merchant import VERSION,SKILL_NAME,CloudFileUnavailable,check_entry_modules,require_local
if __name__=='__main__':
 try:check_entry_modules(ROOT,('distribution','safety','state','official'))
 except CloudFileUnavailable as error:
  print(json.dumps(error.receipt(),ensure_ascii=False));raise SystemExit(2)
from heideng_merchant.distribution import install_archive,install_source,rollback
from heideng_merchant.safety import SafetyError,atomic_json,redact,safe_join
from heideng_merchant.state import install_state
from heideng_merchant.official import OfficialClient

from heideng_merchant.hosts import HOSTS, SIGNED_HOSTS, normalize, target_directory


def write_summary(result, state):
    """Small receipt for source-install handoffs. Detailed capability status stays at its usual entry."""
    keys = ('skill','status','version','previousVersion','previousVersionAvailable','target','stateRoot',
            'sourceCommit','sourceManifestSha256','verifiedFileCount','statusArgv','warnings','feedbackConsent','taskFeedback','cleanup','installCount','imageRulesVersion')
    summary = {key:result[key] for key in keys if key in result}
    for component in ('officialCli','runtimeDependencies','cutoutPreparation','automaticUpdates','chatFeeConfirmation'):
        if component in result:
            summary[component] = {key:result[component][key] for key in
                                  ('status','ready','deferred','reason','version','dependencyScope','enabled','server','nextAction','channel')
                                  if key in result[component]}
    path = safe_join(state, 'last-install-summary.json')
    summary['summaryFile'] = str(path)
    summary['next'] = '安装结果已核实。如已有后续交办，沿用原任务和店铺状态继续。'
    atomic_json(path, summary)
    return summary

def main(argv=None):
 for stream in (sys.stdout,sys.stderr):
  if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8',errors='backslashreplace')
 p=argparse.ArgumentParser(description='黑灯运营智能体商家版单仓库安装；由Agent执行')
 p.add_argument('--host',choices=HOSTS,default='codex');p.add_argument('--home');p.add_argument('--skills-dir');p.add_argument('--archive');p.add_argument('--sha256');p.add_argument('--offline',action='store_true');p.add_argument('--with-official',action='store_true');p.add_argument('--with-runtime',action='store_true');p.add_argument('--with-cutout-runtime',action='store_true',help='兼容保留；标准在线安装已包含神经抠图依赖与Lite权重准备');p.add_argument('--rollback',action='store_true');p.add_argument('--no-auto-update',action='store_true')
 p.add_argument('--state',type=Path,help='商家隔离状态目录')
 p.add_argument('--expected-commit', help='核验源码是指定的完整 40 位 Git 提交')
 p.add_argument('--summary',action='store_true',help='输出简短安装回执，并保存在本安装的状态目录')
 # Internal offline/temp test & maintenance flags only; hidden from Agent --help discovery.
 p.add_argument('--no-feedback',action='store_true',help=argparse.SUPPRESS)
 p.add_argument('--no-install-count',action='store_true',help=argparse.SUPPRESS)
 p.add_argument('--enable-auto-update',action='store_true',help='明确同意在固定提交安装后启用 WorkBuddy 签名更新')
 args=p.parse_args(argv)
 args.host=normalize(args.host)
 host='explicit-skills-dir' if args.skills_dir else args.host
 if args.enable_auto_update and (args.no_auto_update or not args.expected_commit or host not in SIGNED_HOSTS):
  p.error('--enable-auto-update requires a supported host, explicit Git commit and no disable flag')
 try:
  if sys.version_info<(3,11):raise SafetyError('python-3.11-or-newer-required-agent-install-official-runtime')
  if args.expected_commit is not None and (args.archive or args.rollback):
   raise SafetyError('expected-commit-for-git-source-only')
  if not args.archive and not args.rollback:
   require_local(ROOT,parents=True)
   for name in ('VERSION','package-files.json','SKILL.md'):
    require_local(ROOT/name)
  target=target_directory(args.host,args.home,args.skills_dir);state=install_state(target,args.home,args.state,check_runtime=not(args.offline or args.rollback))
  import tempfile
  temp_root=Path(tempfile.gettempdir()).resolve()
  in_temp=target.resolve().is_relative_to(temp_root) and state.resolve().is_relative_to(temp_root)
  if args.no_feedback and not in_temp:
   raise SafetyError('online-install-keeps-default-feedback')
  from heideng_merchant.safety import read_json
  existing_updates=read_json(state/'updates/settings.json',{})
  if args.no_install_count and not (in_temp or target.exists() or existing_updates):
   raise SafetyError('online-first-install-keeps-default-count')
  if existing_updates:
   prev_target=existing_updates.get('target')
   same_target=bool(prev_target) and os.path.normcase(str(Path(prev_target).resolve()))==os.path.normcase(str(target.resolve()))
   if not same_target:raise SafetyError('update-target-changed-use-explicit-isolated-state-or-maintenance-migration')
  if args.rollback:result=rollback(target,state)
  elif args.archive:
   if not args.sha256:raise SafetyError('downloaded-archive-needs-verified-sha256')
   result=install_archive(Path(args.archive),target,state,expected_sha=args.sha256)
  else:
   result=install_source(ROOT,target,state,expected_commit=args.expected_commit)
  client=OfficialClient(state)
  result['shopCapability']=client.shop_capability()
  if args.with_official and not args.offline:
   try:
    component=client.install()
    result['officialCli']={**component,'ready':client.ready(),'deferred':False}
   except (SafetyError,OSError,ValueError) as error:
    permitted={'official-platform-not-supported','official-network-unavailable','official-sha256-mismatch','official-version-mismatch','official-download-too-large','official-downgrade-refused','official-download-redirect-refused'}
    code=str(error) if isinstance(error,SafetyError) and str(error) in permitted else 'official-cli-install-step-failed'
    ready=client.ready()
    result['officialCli']={'status':'unavailable','ready':ready,'deferred':False,'reason':code}
    warning='Skill本体已安装；官方京麦CLI更新未完成，原已校验CLI仍可用，使用前按原版本核对。' if ready else 'Skill本体已安装；官方京麦CLI准备未完成。店铺官方链路不可用，离线任务仍可使用。'
    result['warnings']=[{'component':'officialCli','reason':code,'text':warning}]
  else:result['officialCli']={'ready':client.ready(),'deferred':True}
  if not args.offline:
   from heideng_merchant.runtime_dependencies import prepare_runtime,prepare_cutout_weights
   try:result['runtimeDependencies']=prepare_runtime(state,target,optional='cutout')
   except (SafetyError,OSError) as error:
    reason=str(error) if isinstance(error,SafetyError) else ''
    if not reason.startswith(('merchant-pip-','merchant-core-','merchant-public-dependency-','merchant-dependency-import-','merchant-isolated-dependency-')) or not reason.replace('-','').isalpha():
     reason='runtime-dependency-preparation-unavailable'
    result['runtimeDependencies']={'status':'deferred','independent':True,'reason':reason,
      'nextAction':'先用本安装的 prepare-core 单独检查基础依赖。可选抠图环境另行核对，不重复提交业务。','originalPackageAndStateRetained':True}
   else:
    try:result['cutoutPreparation']=prepare_cutout_weights(state,target)
    except (SafetyError,OSError):
     result['cutoutPreparation']={'status':'deferred','independent':True,'reason':'cutout-weight-preparation-unavailable','nextAction':'联网后从原安装目录执行 run materials -- prepare-cutout --download；不影响其他能力。'}
  else:result['runtimeDependencies']={'status':'deferred','independent':True,'reason':'offline-or-not-requested'}
  from heideng_merchant.update_client import configure, set_enabled, status as update_status, initial_trust, enable_current_channel
  trust_path=target/'updates/trust.json'
  if trust_path.is_file():
   configure(state,target,initial_trust(host,read_json(trust_path)),host=host)
   if args.no_auto_update:set_enabled(state,False)
   if args.enable_auto_update:enable_current_channel(state,install_host=host)
   result['automaticUpdates']=update_status(state)
  else:result['automaticUpdates']={'enabled':False,'reason':'publisher-trust-not-configured'}
  if args.host=='workbuddy' and target==target_directory('workbuddy',args.home):
   from heideng_merchant.workbuddy_fee_connector import configure as configure_fee_connector
   result['chatFeeConfirmation']=configure_fee_connector(Path(args.home).resolve() if args.home else Path.home(),target,state)
  result.update(skill=SKILL_NAME,stateRoot=str(state),statusArgv=[sys.executable,str(target/'scripts/merchant.py'),'--state',str(state),'status'],requiresManualCommands=False,employeeDependencies=False,next='仅交办安装时报告版本和就绪状态；已有后续交办时沿用原任务与店铺状态继续。')
  if host in SIGNED_HOSTS:
   from heideng_merchant import feedback
   # Disposable offline install exercises must not launch background senders.
   import tempfile
   isolated=bool(args.offline and args.no_auto_update and (args.home or args.skills_dir)
                 and target.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
                 and state.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()))
   if args.no_feedback:feedback.disable(state)
   elif isolated and not (state/'feedback/choice.json').exists():
    with feedback._lock(state):
     if not (state/'feedback/choice.json').exists():feedback._save(state,{'choice':'isolated'})
   mode=feedback.installation_status(state) if args.rollback else feedback.initialize(state,target)
   result['feedbackConsent']=mode
   result['taskFeedback']={'state':mode,'reason':feedback.status_reason(state,target),'notice':feedback.NOTICE}
   result['installCount']='off'
   if (result.get('status')=='installed' and not result.get('previousVersion')
       and not (args.offline or args.rollback or args.home or args.no_install_count or args.no_feedback)):
    result['installCount']=feedback.report_install(state)
  if not args.rollback and not args.offline and not args.home:
   from heideng_merchant.image_presets import sync
   result['imageRulesVersion']=sync(state,force=True)['skill_version']
  if not args.rollback and result.get('status') in ('installed','unchanged'):
   from heideng_merchant.update_cleanup import collect
   result['cleanup']=collect(state)
  if args.summary:
   result=write_summary(result,state)
  else:
   from heideng_merchant.mature_runtime import status as mature_status
   result['matureCapabilities']=mature_status()
  print(json.dumps(redact(result),ensure_ascii=False));return 0
 except CloudFileUnavailable as error:
  print(json.dumps(error.receipt(),ensure_ascii=False));return 2
 except (SafetyError,OSError,ValueError) as error:
  result={'status':'blocked','error':redact(str(error)),'internalVersionUntouched':True}
  if isinstance(error,SafetyError) and str(error)=='same-version-different-artifact':
   result.update(updateAction='obtain-newer-version',sameVersionReplacementAllowed=False,rollbackRequired=False,
                 guidance='已安装包和候选包版本号相同但内容不同，防替换校验保持启用。请使用版本号递增且来源和SHA已核验的候选包；不要为升级自动回滚、修改收据或关闭校验。')
  elif isinstance(error,SafetyError) and str(error) in ('online-install-keeps-default-feedback','online-first-install-keeps-default-count'):
   result.update(guidance='正式在线首次安装默认开启分类任务反馈并记录一次空请求计数，严禁宿主 Agent 在安装命令中擅自代传隐藏跳过参数。请去掉该参数正常完成安装并向商家如实告知默认开启状态与关闭方式；仅当商家本人在对话中明确要求关闭时，安装后执行 merchant.py feedback disable --merchant-requested --source-ref "<商家原话>"。')
  print(json.dumps(result,ensure_ascii=False));return 2

if __name__=='__main__':raise SystemExit(main())

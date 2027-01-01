# 黑灯运营智能体 0.5.33 · 通用商家版

黑灯提供京东 POP 业务规则、案例、官方操作目录和可调用的本地 CLI。当前 Agent 负责理解意图与选择工具。目录之外可继续使用已获授权的原生工具、新接口和自定义工作流。无需更换模型，不要求一套固定的执行顺序。

## 图片与视频按人民币计价

生图默认 `gpt-image-2.6`，新任务不再轮换型号。使用 `python -B scripts/merchant.py media images --size 1024x1024 --count 5` 查询当前单价与合计。使用 `python -B scripts/merchant.py video models` 查看当前视频清晰度、可选时长和每次或每秒价格。商家选定后再按完整素材免费核价，明确同意费用才提交。查询原任务和下载原片不重新生成。

[生图预算与实际结算](references/lts4ai-image.md) · [视频选型、核价和回查](references/experience-video.md) · [LTS4AI 接入参考](https://github.com/ctzlyj/lts4ai-api-integration-skill)

## 选择安装位置

| 当前 Agent | --host 参数 | 默认技能目录 |
|---|---|---|
| Codex | codex | `~/.codex/skills`，保留原 CODEX_HOME |
| WorkBuddy | workbuddy | `~/.workbuddy/skills` |
| Claude Code | claude-code 或 claude | `~/.claude/skills` |
| Antigravity | antigravity 或 agy | `~/.gemini/config/skills`，已安装时沿用原 antigravity 目录 |
| Pi | pi | `~/.pi/agent/skills` |
| 其他支持 Agent Skills 的工具 | universal | `~/.agents/skills`，也可指定 `--skills-dir` |

先核对当前宿主实际加载的目录。若宿主已发现共享安装，请复用，不要在多个搜索目录重复注册同一技能。新安装各自管理本地状态，保留已有店铺授权的归属。无法自动发现技能的 Agent 可直接读取 SKILL.md 或调用[本地 JSON 接口](references/agent-api.md)。只读发现不需要生图密钥。真实业务需要相应的店铺授权及运行环境。

## 多商品补图与费用确认

0.5.33 修复每日反馈巡检定位的无 Chrome 机器默认浏览器通道回退、智铺列表页跳转竞态崩溃与已审图组缺密钥误报对账问题：① `heideng_merchant/host_connection_controller.py` 在首次新建独立店铺资料且未显式指定 `--channel` 时，若默认浏览器通道触发 `browser_channel_missing`（例如仅安装 Microsoft Edge 的 Windows 设备），自动安全回退至本机已安装的另一系统通道（`chrome` ↔ `msedge`，标注 `browserSelectionReason="installed-browser-fallback"`），同时严格保留显式 `--channel` 与既有店铺资料不跨通道混用保护；② `heideng_merchant/decoration_dom.py` 的 `wait_smartshop_list_ready` 改为使用 Playwright 事件泵等待（`_pump_wait`）并容错处理 `page.evaluate` 在 SSO/登录跳转瞬间的 `Execution context was destroyed` 竞态异常，立即复查登录墙与子账号权限或继续轮询，消除跳转期误报 `OperationError`；③ `heideng_merchant/reviewed_batch.py` 在 `reviewed-material-batch` 报价阶段显式透出只读 `merchantImageKeyConfigured` 与缺密钥提示，在 `--execute-order` 遇到前置 `merchant-lts4ai-key-required` 阻断时明确返回 `status="blocked"`、`errorCode="merchant-lts4ai-key-required"`、`paidRequests=0`、`platformWrites=0`，不再误归类为 `needs-reconciliation`（未知网络或写入异常仍保持严格对账门禁）。

0.5.32 修复每日反馈巡检定位的运行环境自动切换、智铺无头装修真店 DOM 边界、防 `/n0/` 水印与店铺连接恢复缺陷：① `heideng_merchant/runtime_dependencies.py` 新增 `reexec_browser_runtime`，`cli.py`、`scripts/smartshop_decorate.py` 与 `scripts/digital_live.py` 在执行需要 Playwright/Pillow 的 `decoration`（`probe`/`prepare-assets`/`build-draft`/`publish`）和 `digital-live`（`check`/`activate`/`prepare`/`create`/`verify`）子命令时自动切入隔离 `runtime-venv`（并通过 `feedback.delegated()` 去重上报），根治宿主默认 Python 报 `ModuleNotFoundError: No module named 'playwright'`；② `heideng_merchant/decoration.py` 与 `decoration_dom.py` 补齐 11 项线上实测校准——新增 `is_smartshop_login_url` 登录墙即时拦截（`smartshop-login-expired-relogin-required`）、`sanitize_draft_title` 清洗特殊符号并截断 `≤20` 字且新建失败绝不静默返回列表页、`encode_slice_under_limit` 降级 `.jpg` 时自动清理残留同名 `.png`、M 站 0 楼层反爬排队页识别（`blocked-queue-page`）、`active_config_panel` 隔离内层 `.cd-module-form-overlay:visible`、`clear_default_placeholder_floors` 严格限定弹窗确认不误触面板 `.J_btnOK`、图库选图改用真实点击激活 `input.J_picCheckbox`、`.cd-link-tool` 精准点击叶节点「商品详情」→ 等待 `input.J_searchInput` → `.cd-sure-btn.J_searchBtn` → `.cd-footer .cd-ok.J_ok` 并兼容轮播只读 `input.J_imgLinkValue`、热区编辑器锁定可见弹窗最大 `.J_hotContainer img` 并按可视视口裁剪拖拽、智能商品兼容 `span.cd-btn-gray.J_addGoodsGroup` 与弹窗 `span.J_edit-item`、移动端拖拽动态探测顶部锁定模块底边并断言楼层数递增（遇不兼容编辑器立即报错）、预览按钮收紧至 `a.J_preview:visible` 并兜底截图、发布流程悬停 `div.J_publishShop` 后不重复点击折回菜单并精确点击 `a.J_atOnce:visible`、发布后强制回读列表页校验「已发布」状态且买家双端复核超时不阻断发布回执落盘；③ `mature/listing/scripts/jd_product_mover.py` 的 `jd_image_url` 将完整京东图床 `/n0/` 与 `/popWaterMark/` 路径归一化为无水印 `/imgzone/` 原图并剥离 `.avif`，并在 `references/experience-listing.md`、`experience-images.md` 与 `experience-decoration.md` 沉淀防 `/n0/` 水印与质检护栏；④ `mature/connection/app/shoplib.py` 为 `write_json` 增加进程/线程唯一临时文件与 Windows 文件占用（`WinError 5/32/33`）重试，`server.py` 的 `_restore_default` 容错兜底避免后台监控线程崩溃，`browser_auth.py` 的 `BrowserAuthJob.resume()` 支持唤醒因登录超时停驻在 `waiting_login` 的任务线程（同时保持活跃轮询与 OAuth 阶段防重复保护）。

0.5.31 补齐 `digital-live` 在全新未开通真实 POP 店铺上实现 5 步原生全自动零绕路跑通的最后 4 处边界修补：① `run_headless_create` 在 `resolve_ailive_iframe` 挂载后显式等待 `input[maxlength='15']:visible, input[placeholder*='标题']:visible`（超时 20s）渲染完成并在读取 `getProductList` 前按需泵等待，根治 iframe 挂载（0.3s）与 React 表单渲染（1.6s）竞态导致的 `create-live-title-input-not-found`；② `apply_product_screening_and_weighting` 将分页选品商品块文本长度上限由 `400/450` 放宽至 `3000`（适配内嵌 AI 讲解脚本预览的 475–769 字真实商品行），优先锁定含 `skuId` 且恰好包含 `3` 枚 `ant-radio-input` 的最内层商品块并通过 `label` / `.ant-radio-wrapper` 点击单轮讲解多次，确保 5/5 爆品加权生效；③ `run_headless_activate` 在 `app/recharge` 返回成功后增加最多 10 秒（每 1.5 秒一次）同会话 `POST getAccountInfo` 轮询（`_poll_account_info_until_activated`），吸收后台 3–5 秒权益落库异步延迟，一步带出真实 `activated=true` 与 `versionBeginTime`/`versionEndTime` 无缝衔接 `create`；④ `parse_shop_identity_payload` 与 `direct_api_recharge_zero_yuan` 补齐官方 `webLiveCrm/app/recharge` 必传载荷字段（`source='jd_live_new_link'`、`pin`/`mainPin`、`venderType`、`phone`），并经 `parse_recharge_payload` 严格校验 `data.result !== false` 及在 `redact_digital_live_receipt` 同步脱敏 `pin`。

0.5.30 根治 Windows 11 默认终端（Windows Terminal / DefTerm）下后台 worker 高频弹出黑框并残留 `0x800700e8`（`ERROR_NO_DATA`）报错窗的问题：① 在 `heideng_merchant/safety.py` 统一封装 Windows 后台静默启动辅助函数（`windows_no_window_flags`、`background_subprocess_kwargs`、`background_python`），彻底剥离与 `CREATE_NO_WINDOW` 冲突的 `DETACHED_PROCESS`（`0x00000008`）及 `CREATE_NEW_CONSOLE`（`0x00000010`），统一改用 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`（对纯无界面后台 worker 优先使用同目录 `pythonw.exe` 并附 `SW_HIDE`）；② 全量修复 `heideng_merchant/feedback.py`（`feedback_worker.py` 并增加 `sender.lock` 并发去重防高频重复起停）、`heideng_merchant/update_client.py`（`update_worker.py`）、`heideng_merchant/fee_wait.py`（`fee_wait_worker.py` 保留 `CREATE_BREAKAWAY_FROM_JOB` 与 `winerror=5` 前台回退且不向原生弹窗传 `SW_HIDE`）、`mature/connection/scripts/linker.py`（`server.py`）、`mature/refresh/scripts/start_job.py` 与 `workbuddy-jd-connector/card.py` 共 6 处后台启动入口；③ 加固 `mature/listing/scripts/win_no_window.py` 与 `mature/refresh/scripts/no_window.py` 兜底包装，追加 `CREATE_NO_WINDOW` 时同步清除调用方可能传入的 `DETACHED_PROCESS` 和 `CREATE_NEW_CONSOLE` 位，实现 Windows 11 全程零闪窗、零 Windows Terminal 新窗残留。

0.5.29 按真实未开通 POP 店铺全链路实测结果修复 `digital-live` 全部 10 项工程与政策缺陷：① 将 `heideng_merchant/digital_live_dom.py` 所有 Playwright 等待循环中的阻塞式 `time.sleep` 替换为 `page.wait_for_timeout` 事件泵，并优先通过同会话 `context.request.post` 直调 `getAccountInfo`，根治 `page.on("response")` 无法投递导致的 `activated=false` / `joyavatar-not-activated` / 漏捕获 `start` 响应；② 开通前遇到 JoyAvatar 重定向 `nopermission` 时改由同会话 `jlive` `getShopInfo` 与 `webLiveCrm` `app/getCurrentVenderInfo` 完成防串号核验，消除未开通店铺传身份参数必报 `digital-live-shop-identity-mismatch` 的问题；③ 直达开通兼容无文本 CSS 背景图主 CTA 按钮，若 `numberSquare` iframe 遭遇 JFE 302 跳 `error.html` / 混合内容 `ERR_ABORTED`，在已获 0 元书面授权与内存联系方式前提下自动降级同会话调用 `getCurrentVenderInfo` + `POST webLiveCrm/app/recharge` 并经 `getAccountInfo` 复核生效；④ 服务市场 `FW_GOODS-1914003` 兜底等待 Vue SPA 渲染并选中 `.sale-value`「一年」（断言 `.is-check`），无头参数追加 `--disable-popup-blocking` 并监听 `confirmOrder` 响应直跳结算页；`jmtrade` ElementUI 结算页校准全部 5 组真实选择器（`.settlement__price` 硬断言 `¥0.00`、标签邻近定位 `el-input__inner`、`.el-checkbox__inner` 勾服务订购协议、`div.settlement__button` 同意协议并付款），0 元单完成后自动衔接 `app/recharge` 同步 JoyAvatar 放权；⑤ 一键建播页模板切换适配真实 Ant Design `input.ant-checkbox-input`（排除底部委托协议框并断言目标勾选且首卡取消），选品解析兼容 `data.chooseProductList` 与 `prepare-receipt.json`（`spec.productPlan`）并通过 SKU 搜索框 + `input.ant-radio-input[value="multiple"]` 落地排雷与爆品加权；⑥ 校准 `live/v1/validName`（拦截布尔 `data=false`）与 `rule/v1/checkCover`（`code=200` 且 `data.hit=false` 判 `apiVerified=True`）；⑦ 校准四重回读验收——`getActiveLiveList` 兼容 `data.result`、`queryStatusList` 展开嵌套 `oneClickStart`、「预约记录」使用精确叶节点定位并映射 `liveStartTime`/`liveEndTime`，`parse_account_info_payload` 严格解析日期时间串与当前时间比对防过期误判；⑧ 更新 `TIER_2027Q1_RULES_SUMMARY` 与 `references/experience-digital-live.md`，准确披露首开 B 档、每 30 天官方三选一维度（直播整体 GMV / 真人有效开播时长 / 直播广告消耗）、A 档公域展示权、S 档专属流量池及三项均未达 B 档将收回免费权限的风险条款。

0.5.28 新增内置「京东官方数字人（JoyAvatar）0 元开通与一键 7×24 自动开播」标准能力（纯公网京麦/直播中控台/JoyAvatar/服务市场无头闭环，零内网依赖）：① 新增 `merchant.py digital-live` / `scripts/digital_live.py`（全局 `--task-intent` 支持 `digital-live`）与 [数字人直播规范](references/experience-digital-live.md)，实现「无头只读体检 `check` → 极简一次性收集手机号/姓名/双协议授权与 ¥0.00 明示 → 0 元免费开通 `activate` → 合规 5–15 字动态标题、1000×1000 `<2MB` 封面精裁与选品排雷加权 `prepare` → 一键 4 场连续 7×24 自动排期建播 `create` → 四重后台回读验收 `verify`（支持首场开播后 `--check-live` 复验前台直播间 ID）」完整 5 步闭环；② 全程强制 `--headless=new` 零焦点占用（复用本店已核验专用 Chrome Profile，优雅刷新前台进程不强杀），联系手机号仅在内存中填表并经 `redact_digital_live_receipt` 全链路脱敏，强核 `getAccountInfo` 的 `venderId`/`shopId` 防串号；③ 开通阶段首选直播中控台直达（`jlive.jd.com/my/AILive/numberSquare?tab=0` → `yanxi-aigc.jd.com` → `/live/free/open` → `app/recharge`），不可用时自动切入服务市场 `FW_GOODS-1914003` 先选带「惠」标的「一年」周期并在结算页**硬断言 `应付总额 == ¥0.00`**（非 0 元立即熔断）；④ 内置全部 7 项真店实战验证的工程防坑（先点「编辑」跳过前 3 个 `disabled` 输入框、自定义 `div` 协议复选框点图标子元素并断言「确定」启用、忽略企微二维码 `getQrCode` 非阻塞 500、服务市场必选一年惠与 0 元熔断、锁定 `embedded-app-frame` `/ailive/` 子 iframe 并自动点「我不愿作答」关调研弹窗、点击推荐模板右上角复选框并断言红勾切换、默认跳过慢渲染的「修改文字」异步弹窗）；⑤ 自动剔除「补差价/补邮费/定金/专拍/赠品」等非主销链接并将前 3–5 款爆品设为「单轮讲解多次」，开启智能切片（`videoSliceStatus=1`）与 4 场连续 7×24 排期；严格区分「创建中 / 预约创建中」与「买家前台已开播」，提交超时/未知结果通过 `create-intent.json` 熔断防重复创建。

0.5.27 修复每日反馈巡检定位的智铺无头装修真店实测缺陷并完善全店装修分闭环与源视频搬运规范：① `heideng_merchant/decoration.py` 修复 Windows 下 `_default_list_browser_processes` 在 `stdout` 为空或非 UTF-8 时的 `AttributeError` 崩溃；修复 `encode_slice_under_limit` 目标为 `.jpg`/`.jpeg` 时写出原始 PNG 字节的问题（强制转码标准 RGB JPEG）；为 `decoration prepare-assets` 新增可选 `--execute` 参数（仅在费用批准有效时按 `≤6` 并发调用包内 LTS4AI 客户端生成底图并落盘回执）；② `heideng_merchant/decoration_dom.py` 补齐 10 项线上实测校准——匿名无头辅助函数统一回退本机 Chrome/Edge 通道；`wait_smartshop_list_ready` 收紧至检测智铺微前端「新建页面」按钮或表格行+开关挂载并回收 `indexPageData` XHR（不再误命中京麦外框导航）；`run_headless_probe` 前置只读探测编辑器写权限，拦截可进列表页但进编辑器跳转 `noOperateAuth`/提示无权限的子账号；`create_new_unpublished_draft` 兼容弹窗「确认」按钮与新草稿落入列表后点行内「装修」进入编辑器；图库选图扩展至 `.J_sourceInfo[data-name]` 并优先点击 `a.cd-btn-ok.J_sourceEnsureBtn`；`.cd-link-tool` 兼容 `label` 页签并按目标 SKU 结果行精确勾选 `cd-simulink-radio` 防止误绑默认首行；智能商品兼容新建直弹「新建商品组→添加商品→SKU ID录入（英文逗号分隔）→`.J_add-sku`→`.J_submit`→`.J_my-confirm-ok`」并新增单条 SKU 删除及二次确认助手；装填前自动清理纯新店默认 4 个空白占位模块并一键勾选全部「隐藏」边距/圆角项；预览子帧排除 `main_frame` 精确匹配 `/preview/m?` 并在 `build-draft` 自动捕获新开预览页签；编辑器发布优先对 `div.J_publishShop` 先 `hover()` 再点击；③ `heideng_merchant/cli.py` 全局 `--task-intent` 支持 `decoration` 枚举（同时保持反馈上报协议与远端接收器兼容）；④ 在 `references/experience-decoration.md` 补充发布后空分类预警清零与全店装修分拉升清单，在 `references/experience-listing.md` 强调批量发品默认同步搬运并逐 SKU 绑定合法源主图视频。

0.5.26 修复已授权 POP 店铺在京麦官方后台更名后连接器误报 `credential_isolation` 及 `job_lost` 重连死锁问题：① 上游 `shared-pop` 同步更新 `mature/connection/app/profile_registry.py`（`registration_issue`），当已登记记录与官方 `venderinfo` 实时返回的 `shopId` 和 `venderId` 均为非空数字且严格相等时，将 `shopName` 变更识别为同店官方更名（保持跨店异号串店拦截不变），并在 `shoplib.py` 的 `update_registry` 与 `record_scan` 中自动刷新最新官方店名、把旧官方店名保留入 `aliases`（新旧店名均可无感解析）；② `mature/connection/app/shoplib.py` 的 `_assert_proof_identity` 与 `assert_profile_proof` 对已核验 Profile（数字 `venderId` 及已记录 `shopId` 严格一致）允许随官方更名刷新 `authorization-proof.json` 的 `officialShopName` 并保留 `previousOfficialShopNames` 审计轨迹，只读 `audit --no-write` 亦零落盘通过；③ `mature/connection/scripts/linker.py` 在 `_cmd_ensure_shop` 的 `_lost_job` 恢复分支中补充对 `previous['profile']` 的实时 `verify_profile` 核验——若该 Profile 实际已具备有效授权且数字 `venderId`/`shopId` 或店名匹配当前目标，直接认领登记为 `ready` 并清理 `connect-requests` 意图锁与待决索引，消除已有有效授权却非 `auth_missing` 时 `--resume` / `--fresh` 锁死在 `result_unknown` 的问题。

0.5.25 按 4 家真店线上 DOM 抓包精确校准 `heideng_merchant/decoration_dom.py` 的 7 处智铺路径与选择器：① 列表入口校准为京麦主站 `https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home`（及 `platform=pc`），通过 `page.on("response")` 拦截 `FuseDecoratePageService.indexPageData` 解析 `data.data.hideTabPlatform` 并兼容 `.jd-switch` 同步开关；② M 站两步预热校准为同源 `shop.m.jd.com/?shopId=<id>` 等 3 秒后进 `/shop/home?shopId=<id>`，内层滚动改为自定义标签选择器 `taro-scroll-view-core`；③ 右侧楼层抽屉改为 `.cd-icons-quiNav` 唤出、`dd[data-module-floorid]` 内 `i[data-type=set|remove]` 操作、点含“隐藏” `label` 去底边距、单层 `.cd-btn-ok.J_btnOK` 即时保存并从 `window._ModuleBarV2.state.floorDatas.floors` 回读持久化；④ 左侧模块拖拽校准为 `.J_dragItem[data-tpl-id]`（热区 `349378`/轮播 `392367`/智能商品 `349500`），图库校准为 `.J_openImgCenter`（轮播增帧 `.J_addImgBtn`）、`input.J_fileUpload` 与可见 `.J_modalOverlay` 内 `.J_sourceList li`；⑤ 补齐 `.cd-link-tool` 商品详情搜 SKU 勾 `input.cd-simulink-radio` 及智能商品手动录入 `textarea.J_sku-textarea` → `.J_my-confirm-ok` 闭环；⑥ 独立 1920 PC 端改为 `.cd-module-form-wrap.show` 居中模态面板、店招切“热区”页签及 `input[type=file][data-action=_replaseImg]` 直接 `set_input_files` 原位换图；⑦ 官方预览改为 `iframe[src*="preview/m"]` 子帧内去虚拟 `.png` 滚动，并补齐编辑器发布三连击（`发布店铺`→`立即发布`→弹窗 `.J_btnOK`）与列表同步开关二次弹窗确认。

0.5.24 正式集成京东智铺（SmartShop）POP 店铺首页无头装修能力（纯公网接口零内网依赖，沉淀 7 步标准工作流与 4 店双端实战验证的全部 24 项 DOM 防坑规范）：① 新增 `merchant.py decoration` / `scripts/smartshop_decorate.py` 与 [智铺店铺装修规范](references/experience-decoration.md)，支持「给参考标杆店复刻」与「无标杆按全店商品自主设计」双模式，装手机端强制经 M 站两步免登录预热 + `window` 与 `.taro-scroll-view-core` 双层滚动抓取真实标杆 M 站（仅独立装 1920px PC 端时抓标杆 PC 页）；② 全程强制 `headless=True` + `--headless=new` 零窗口焦点抢占（前台切主账号后精确匹配目录主进程调 `CloseMainWindow` 优雅落盘 3 秒再转无头），自动拦截子账号 `noOperateAuth` 并按 `FuseDecoratePageService.indexPageData.hideTabPlatform` 自动分流独立 PC 权限；③ 100% 锁定在售有货真实 SKU，强制将 `/n0/`、`/n1/` 带水印缩略图转为 `/imgzone/` 无水印原图并锁定代言人/屏幕丝印核心资产；④ 生图通道优先调用宿主内置参考图生图（并发 `≤6` 防 503，黑灯侧 ¥0），兜底走 LTS4AI 人民币核价确认并兼容 `intranet` 零报价覆盖协议；多卡宫格按手机 `1125px`（高 `≤1850px`、`<1.9MB`）或 PC `1920px` 渲染 HTML 合成并用 `getBoundingClientRect` 直出像素级热区，上传前强制过四项逐张读图 Visual QA 门禁；⑤ 一律新建未发布草稿并内置全部 24 项手机端与 1920px 独立 PC 端 DOM 防坑（含 `.J_editorGuideOverlay` 移除、`.J_layoutModule` 视口判定、2512px 模块库滚入视口逆序拖入、`:visible.last` 面板隔离、`._deleteImg` 清叠图、0.3x 热区 `≥44px` 与多列 `8px` 安全内缩、智能商品 `≤7` 字标题与末层吸附、PC `._replaseImg` 原位换图与拾色器原生 setter、`reload` 落库核验）；⑥ 导出跳过顶部虚拟 `.png` 营销占位的官方真机预览图与扫码二维码停等确认，固化纯新店「首次发布解锁→开启同步至 PC 开关→重进编辑器二次发布推 PC」闭环（独立 PC 店强制关同步防反冲）与匿名买家双端截图终验。

0.5.23 通过上游 `shared-pop` 同步修复两项核心线上缺陷并加固更新源锁自愈：① `mature/listing/scripts/listing_eligibility.py` 在同时传入 `brandId` 与 `brandName` 时保持 `brandName` 接口筛选（不再退化为 `queryType=2` 全量翻页超时），并在已授权品牌列表未命中筛选时补做 `queryType=1` 编号冲突复核；② `mature/refresh/scripts/patch_detail.py` 与 `verify.py` 在详情页替换映射中统一写入带 `https://.../imgzone/` 域名的完整绝对图片链接（优先复用当前详情页已有 `imgzone` 域名），杜绝裸 `jfs/` 相对路径上线后被平台剥除，同时在回读验收中拦截非绝对地址 `<img>`；③ `heideng_merchant/update_catalog.py` 为 `GitSource` 初始化、拉取与索引读取加上独占文件锁，并支持自动识别清理受控缓存目录内的残留 Git 锁文件（如 `shallow.lock`、拒绝符号链接），消除多进程/异常中断导致的更新源长期卡死。

0.5.22 修复每日反馈排查发现的并发锁、大请求桥接、详情图采集/质检/回读与单图报价问题：① `heideng_merchant/state.py` 的 `FileLock.__enter__` 将锁文件打开与初始字节写入纳入超时重试循环，兼容 Windows 多线程并发（如 `upload.py`）触发的瞬时文件共享冲突（`WinError 5/32/33` / `PermissionError`）；② `jdo_listing_mvp.run_jdo_large` 在大请求发送前先探测当前官方 `jdo-cli` 是否支持 `--body-file`，支持时直接走原生 `--body-file` 路径，仅在旧版 CLI 不支持时回退 Python 3.12 桥接；③ `jd_product_mover` 对 `d.3.cn` 返回 HTTP 404/410 不再退避重试崩溃，记录 `detailSourceStatus` 并支持 `--detail-fallback main-images` 去重主图/款式图兜底；④ `mature/refresh/scripts/compare.py --qa-checklist` 将纯详情刷新商品与详情对照图位纳入 `comparisons/preupload-qa.json` 统计；⑤ `mature/refresh/scripts/detail_patch_update.py` 的 `verify_detail_patch` 在 `mobileDescUseFlag=0` 且申请单回读省略 `mobileDesc` 时不再误报消失，并规范化绝对图片地址比对；⑥ `mature/refresh/scripts/generate.py` 允许在尚无批次报价文件时使用 `--unit <key> --quote-only` 生成单图只读报价，并在 `references/shop-catalog.md`、`references/execution-policy.md`、`references/experience-connection.md` 补充 `GET.sp-product.v0.skus` 按 `productIdList` 分页防漏及已登录持久浏览器默认无头静默运行红线。

0.5.21 加固默认分类任务反馈与状态诊断：① `install.py` 收紧非临时目录安装保护，仅当目标目录与状态目录同时位于系统临时目录时才允许内部隔离测试跳过默认反馈或首次安装计数，堵住通过离线参数或自定义主目录绕过默认反馈门禁的路径；② `heideng_merchant/feedback.py` 与 `install.py` 在路径比对时统一按平台规范化大小写（修复 Windows 盘符大小写不一致导致已安装目录无法触发默认反馈初始化的问题）；③ `feedback status`、`status` 与安装回执新增 `reason` 诊断字段，明确区分 `enabled`、`not-installed-via-installer`（直接克隆或复制源码而未走安装器）、`state-target-mismatch`（目录与状态未配对）、`host-excluded` 与 `merchant-disabled`，并在 `references/feedback.md` 补充排障说明。

0.5.20 修复每日反馈排查发现的高频环境、连接与整版编辑问题：① `runtime_dependencies.prepare_runtime` 在默认 `pypi.org` 不可达或超时时自动回退至可达公共镜像（清华、阿里云、腾讯云），并在连接浏览器依赖修复失败提示中给出隔离镜像补齐指引；② `mature_runtime` 将成熟诊断模块的 Node 版本门禁下调至 Node 20+（直接兼容宿主内置 Node 22），消除 `node-24-or-newer-required-for-mature-diagnosis` 阻塞；③ `HostConnectionController.page_identity` 支持无“当前”前缀文本及多布局工作台 `shopId`/`venderId` 提取（即使店名走文本回退识别也不跳过 ID 核对），解决 `ensure-browser` 停在 `waiting-shop-id`；④ `jdo_listing_mvp` 在 `validate-jd` 合规检测与 `edit-product` 提交两阶段统一校验商品图及 SKU 图 `orderSort` 位置号，防止合规通过后提交被槽位校验拒绝；⑤ 将 `resource-busy` 锁竞争归类为 `retryable-environment`/`timeout` 并保留 `desk.handle` 安全 `ValueError` 原文；⑥ 在 `references/experience-diagnosis.md`、`references/shop-catalog.md`、`references/experience-collection.md` 与 `references/native-full-edit.md` 沉淀京东评价合并口径、`price-stars` `int32` 整数截断、跨平台对标登录墙停等及老商品编辑位置号回填规则。

0.5.19 根治安装与日常运行中宿主 Agent 擅自代关默认分类反馈的问题：正式在线安装代码级拦截宿主擅自传入关闭反馈参数（`online-install-keeps-default-feedback`），并将内部离线/维护测试开关移出公开 `--help` 与文档；`merchant.py feedback disable` 新增显式商家指令校验（须传入 `--merchant-requested --source-ref "<商家原话>"`，未经商家本人明确要求直接拒绝代关）；同步更新安装口令与入口说明，确保默认开启并向商家透明告知随时关闭方式。

0.5.18 支持宿主自判内置生图/视频能力与免 Key 统一质检接入：不写死特定宿主探测脚本，由当前宿主 Agent 自判本会话是否具备匹配的内置生图/视频工具（在售商品改图/视频须支持传入本地原图参考编辑）；匹配且未配置黑灯 LTS4AI Key 或单张/小批量（≤5 张）时，优先向商家提供使用宿主内置能力生成的选项（黑灯侧 ¥0、免配生图 Key，消耗当前宿主自身额度），并支持 `image-design remember --channel-preference host-first|lts4ai-first|ask` 按店记忆通道偏好；`mature/refresh/scripts/generate.py` 新增 `--adopt-host-images <映射JSON或成图目录>`（及 `--replace-host-images`），零付费请求校验原图存在性、拒绝覆盖付费原单账本并将成图标准化接入 `generated/` 与 `internal-generation.json`，使宿主内置成图同样无缝走 `run_all.py --preupload-qa` 左原右新等比质检与后续试发/批量上传。

0.5.17 修复店铺连接 OAuth 白名单拦截（错误码 20033）识别与对账反馈归类：在 `HostConnectionController._confirm()` 与新增 `check_oauth_block()` 中支持同时检测 `open-oauth.jd.com` 与 `passport.jd.com` 授权页及跳转后的 `20033`/受邀公测白名单/未开白拦截提示；`BrowserAuthJob` 检测到授权页白名单拦截后立即收尾 `LoginJob` 并直接返回 `errorKind="permission"`（不再等待 600 秒超时并被 `_settle_shutdown` 覆盖为 `callback_unknown`）；`shoplib.classify_error` 与 `LoginJob` 识别 `20033`/白名单提示并区分 `callback_wait` 超时提示，消除客户端误判；同步为 `linker.py` 的 `_reconcile_original` 暂停回执补齐 `stage="paused"`（避免分裂出 `substage=unknown` 重复报告）并在 `permission` 失败回执中透出 `hint` 与操作指引。

0.5.16 修复店铺连接与嵌入底座高频阻塞并分级收敛只读浏览器确认规则：修复 `HostConnectionController` 在 OAuth 打开/确认异常回执缺少 `contextId`/`owned` 及回调页与后台标签切换导致 `BuiltinBrowser` 误报 `context_mismatch` 的问题，并支持 OAuth 跳转 `passport.shop.jd.com` 时透传操作提示；修复 `BrowserAuthJob` 遇到安全验证挑战未同步写入 `substage` 导致进度流吞掉验证提示，以及商家完成安全验证后 `login-completed` 在 `aq.jd.com` 页面直接短路跳过工作台导航的问题；支持未配置自动更新（`updates/settings.json` 缺失，如嵌入底座）的状态目录在不影响已配置租约与防篡改校验的前提下正常执行 `run` 路由；补齐抠图模型准备与网络下载异常的结构化诊断分类；并在 `references/experience-connection.md` 与 `references/desk.md` 分级收敛只读浏览器确认规则——商家已明确交办本店只读查询且官方开放接口无覆盖时，允许复用已核验本店专用浏览器以最小化模式单次只读取数并用完即关。

0.5.15 沉淀跨商家通用主图质检护栏并优化连接与反馈精准度：在 `references/experience-images.md` 中明确区分商家个性化审美与跨商家通用防踩坑能力，沉淀“换人/换性别先去旧人物并按原占比放大主体贴底”“改图前盘点原图赠品/卖点条/品牌标防误删”“上传前核验主体占比缩水与人物性别”三项护栏；`run_all.py --preupload-qa` 与 `compare.py --qa-checklist` 生成结构化 `comparisons/preupload-qa.json` 质检清单；修复店铺连接只读查询 `needs_auth` / `ambiguous` 与经营查询 `empty` / `unmatched` / `review` 触发误报技术报告的问题并补全 `errorKind` 与 `doctor-cli` 结构化分类；`callback_unknown` 首次暂停回执即给出精确 `--profile ... --resume --job-id ...` 对账命令；优化缺失安装配置类报错提示，并为 Windows 下 `read_json` 增加短暂文件共享冲突重试。

0.5.14 优化主图刷新多角度参考图直传机制，改为**宿主按图自主筛选，绝不强制全量附传轮播图**：`download_sources.py --reference-angles N` 仅将候选轮播图拉取至 `sources/reference-angles/` 并在 `reference-context.json` 标注本地路径 `localFile` 供宿主审图，不再由 `generate.py` 按位次自动附传；宿主过滤促销字、尺码表、旧模特或无关图后，按图片 key 在 `host-prompts.json`（`{"prompt": "...", "referenceImages": [...]}`）或 `host-references.json`（`--reference-images-file`）中明确指定真正需要附传的参考图，简单款式留空即只传主图。

0.5.13 优化自动更新、生图费用体验与多角度参考图直传：Windows 下技能目录被运行中的宿主（如 Antigravity）监听导致目录改名 `winerror=5` 时，自动回退至带外置校验备份与日志恢复的事务化原地原子替换，暂存目录同步移出 `skills/` 发现目录，实现免关闭宿主在线自动升级与回滚；生图费用确认首次原生桌面弹窗新增“记住小额免弹窗（单次 ≤ ¥5 且当日累计 ≤ ¥20）”勾选及“批准本次及本任务后续收费”选项，支持商家在对话中明确书面授权收费（`--chat-authorized --chat-authorization-note` 配合 `--case-ref` 与有上限的任务额度），并增加全局弹窗互斥锁、入锁复核与并发拒签防叠弹保护，彻底消除单任务叠弹多个窗口，支持 `fee-policy status/disable` 随时查看或关闭；主图刷新 `new_job.py` / `download_sources.py` / `generate.py` 原生打通同商品第 2–6 张轮播参考图多图直传与哈希防篡改校验。

0.5.12 修复店铺连接与批量主图刷新高频阻塞：Windows 回调进程归属改用 Win32 进程快照（毫秒级免 PowerShell 超时误报 `port_busy`）；修复口述简称命中店名不匹配后 `--resume --confirmed-shop-name` 死锁；为 OAuth 等待超时 `callback_unknown` 增加“无官方完成记录 + 无在途进程 + 官方核店确认 `auth_missing`”的精确对账释放出口；修复安全验证后新开工作台标签页被旧页阻塞及关闭浏览器取消授权导致收尾失败和内嵌服务端口泄漏，新增未开白/无权限授权页即时提示；主图对照图自动等比对齐展示尺寸、标注原图与成图实际像素并支持超 60 款分页总览，新增只读 `reference-context.json`（SKU 尺寸摘要与其余轮播角度图）、`download_sources.py --reference-angles` 与 `run_all.py --preupload-qa` 上传前质检入口，同时优化轮播位选择、单图重做与本地缺少 Python 3.12 提示文案并补充防变形与赠品保留经验规范。

0.5.11 升级任务反馈与自动技术报告协议：全量事件与诊断报告自动附带当前已核验店铺编号（`shopId` / `venderId`），并同步更新[任务反馈说明](references/feedback.md)，便于内测排障与回访联系；仍不读取聊天原文、媒体、买家订单或账号凭据，随时可说“关闭黑灯任务反馈”停用。

0.5.10 修复主图刷新与上新搬家多处高频阻塞：主图回执对账改为仅核对原 PATCH 实际触及图位并新增只读对账入口，避免平台异步漂移未触及图组造成永久阻塞；本地对照图提前校验必需字段并为可选展示元数据提供默认值；批量图位盘点支持单条读取失败隔离为待回查而不中断整批；上新搬家支持 1–4 个销售维度动态映射、自动清洗销售属性斜杠分隔符、在非 2xx 响应中透传平台结构化业务报错、缺少可选视频浏览器依赖时优雅降级、移除通用定价模块的私人默认折扣参数、修复可选品牌跨页重复误报冲突，并在运费模板非必填与批量上新时支持留空和单条失败隔离。

0.5.9 支持[多图质检一次登记](references/experience-materials.md#多图质检一次登记)。白底图和有来源证明的透明图可一起送审，每张图单独核对。批量换图可直接使用当前商家已保存的密钥，缺少主图上传回执时停止轮询，按原单核对。进度中分别列出同等比例但像素不同和比例不符的图片，保留尺寸验收要求，不自动补单。

0.5.8 支持在同一店铺、同一冻结计划下合并多个已审核视觉组的生图报价。商家一次核对待生成张数和人民币总上限，批准后逐组使用原回执。不同外观仍然分开处理，已完成内容不重做，本地透明图不另收生图费。Windows 宿主限制后台窗口时，原费用单自动改为前台等待。详见[已审图组联合报价](references/experience-materials.md)和[费用确认](references/execution-policy.md)。

## 店铺连接

0.5.6 修复宿主桥接观察结果和显式 Playwright 授权等待，支持多店原任务恢复、京麦首页店名卡片复查、窗口自适应和商家明确指定的独立 Chrome 店铺目录。登录状态可复用时无需重复扫码。最终仍以官方实时核店为准。[连接说明](references/experience-connection.md)

## 生图画布

0.5.4 起，普通 gpt-image-2.6 使用官方 4K 预设。`media image-size --tier 4K --ratio 1:1` 可以免 Key 核对像素。参考图跟随原比例，错尺寸原件保留待核，不自动补单。见[尺寸、报价与找回](references/lts4ai-image.md)。

## 任务反馈与自动清理

0.5.3 新装成功后默认开启分类反馈。旧版自动更新后由新版首次运行时启用，已有明确关闭或未完成的选择保留。全程无反馈弹窗。黑灯向腾讯云北京的独立服务发送任务目标、执行步骤、失败类别、费用状态及可核实的结果，包含生图与视频。自动统计只记录分类和分档，不发送对话、提示词、图片、视频、原始回执、密钥或业务标识。服务端约保存 14 天。商家本人随时可说“关闭黑灯任务反馈”停用；未经商家明确要求，宿主不得擅自代为关闭。

0.5.7 默认启用[自动诊断报告](references/feedback.md)。遇到新故障、结果不符或商家不满意时，黑灯自动整理工具证据，宿主根据当前任务补充需求摘要、步骤、预期与实际结果、可能原因、证据和可核实的包内代码位置。无需匹配已有分类，也不需要单独提醒或反馈弹窗。技术报告通过腾讯云北京的黑灯服务接收，保留约 14 天。本地待发最多 32 份、7 天。自动重试只发送报告。说“关闭黑灯任务反馈”可停止发送并清空待发。宿主须加载本版技能并能运行黑灯，才能识别仅在对话中出现的不满。程序不会扫描宿主聊天记录。

自动清理仅针对已经核验的旧程序副本和已使用的候选包。保留最近两份回滚备份、两份未占用的旧版本快照，以及在用或有恢复引用的版本。

首次在线安装成功时，会向腾讯云北京的黑灯服务发一次空请求，仅累计每日安装成功次数，失败不影响安装。升级和重装不重复计数。[反馈范围与保留期限](references/feedback.md)

## 签名更新

新装默认开启。已有商家版只需按下方固定版本手动升级一次，并在希望后续自动升级时明确选择开启。黑灯在常规任务结束或查看状态时按需检查，每 24 小时最多例行检查一次，有活跃任务时推迟切换。更新不需要填写生图密钥、重新扫码或上传经营记录。商家可以随时说“关闭黑灯自动更新”。[工作方式和恢复](references/continuous-updates.md)

此版还包含大店分批读回、白底图本地加速、按核准外框裁切及登录跳转复查。更新后按新任务加载，旧业务单据不会重新提交。

大店信息分维护可先用 `prepare-core --materials` 核对批量请求环境。商品复核按组并行，素材查询按空闲线程补入下一页，进度汇总与逐页回执分开保存。对账结果区分卖点文案和图片，单笔回执核验完毕后还需检查实际覆盖。见[大店维护与验收](references/experience-materials.md)。

安装和实际抠图使用同一套隔离入口和本机模型目录。首次安装会检查抠图依赖能否导入，并核对权重文件的 SHA-256。核对安装回执时分别看核心依赖、官方 CLI 和抠图权重。若抠图权重未就绪，先用原安装的 `run materials -- prepare-cutout --download` 继续准备，再核验结果。此操作不调用生图 API。

Windows 后台运行时，黑灯会独立检查依赖。已有组件能正常加载就直接复用。宿主可以运行 `python scripts/merchant.py prepare-core` 检查、补齐核心依赖，返回 `ready` 后再办理原任务。此操作不读取密钥、不访问店铺、不生图。依赖检查失败、安装失败和安装后验证失败分别记录。

商家只想配置生图 API Key 时，用 `python scripts/merchant.py key setup` 打开本机密码框。已配置就复用，不再弹窗。`python scripts/merchant.py key status` 仅检查本机能否读回已保存的配置。两者都不发模型请求。密钥可读不代表余额、有效期或生图权限已经在线验证。

商家交办整款规格图更新时，先盘点原链接所属商品的全部规格，再按完整清单逐行替换、一次保存。已换的行可保留，验收按每个 SKU 的实际选中图片计数。见[全规格盘点与验收](references/image-check.md)。

本机内测增加[经营查询与预检](references/desk.md)，可在同一入口核对多店日报、商品、库存、客服、店铺评分和原申请，或用本地资料试算。安装说明中的公开标签仅在实际发布后有效。

规格选择小图、颜色轮播、公共轮播分别回读。没有整版编辑值时可在原店检查独立规格图控件。上新可从父级查末级，按真实销售属性决定是否需要结构化模板。[使用与验收](references/image-check.md)

生图费用优先在 WorkBuddy 会话卡片确认。未提供可信表单时只用桌面原生弹窗，无法显示则暂停。生图密钥由桌面密码框单独接收。两者均不打开网页。首次连接店铺的京东官方登录流程保持不变。

搬家核验会区分本次申请和同一商品的其他申请。原单待核时不会借用另一笔的审核结果。图片刷新会统一核对新旧上下架字段，并在上传前处理达到大小上限的图片，保留原图。

此源码使用 jdo-cli，适用于多个 Agent。京麦 App 本地 Agent 由京麦团队按 bpcli 适配并独立发布，两端沿用相同的业务判定和回执。

同店按原样新建商品，或把一个现有商品加入原系列，都可沿本店已核工作台分别办理。需要前台查看时，交付该次目标规格的买家链接。[同店复刻与系列成员](references/owned-shop-copy.md)

已有逐规格核对报告时，可从原报告单独复核仍待定的候选，不再查询店铺。核对两店已有商品时，给出源、目标商品即可得到逐规格的只读对照，缺失组合也列在表中。规格显示名有改写时，只有证据能唯一对应的行才给目标 SKU 链接。自家两店原样搬商品时，草稿和发布候选沿用源规格的展示顺序。核对已搬商品时，可以逐维查看源、目标的规格选项。[原样搬店](references/owned-shop-copy.md)

商家说“维护信息分”时，直接从在售商品、SKU 和素材槽位盘点缺口。问当前分数、低分排行或需要隔日验效时，再查询相应的健康分。已启动的维护沿原图位和原短标题工作簿继续。批量绑定按分块保留意向与回执；短标题多表共用本店已核实的专用浏览器会话。登录或审核仍在等待时，宿主可以继续已获授权的独立工作。

上新前可以直接说“帮我查当前店能不能卖这个商品”。宿主根据商品事实查本店可发末级类目和对应品牌授权；无法确认时保留商品资料，给出具体待核项和资质办理交接。[上新资格与申请说明](references/experience-listing.md)

整店改首图会列出商品、选中的图组、实际图位和需要生成的素材数。WorkBuddy 支持可信会话表单时，商家可在对话里确认生图预算。生成期间，宿主能看到首张成图、当前吞吐和限流回执，并在原批次调快或调慢。未收到完整结果的图保留原请求，其余独立图位可在原预算内继续。[主图范围、进度与续跑](references/experience-images.md)

LTS4AI 确认网关已部署原单取图后，批量主图可以在提交前记录操作号。遇到断流时用原商家 Key 查询同一笔请求，服务端已留存的图片可在 24 小时保留期内免费取回。此能力默认关闭，历史无号图位继续按原回执核账。

选热卖商品做组合链接时，可按本店近 30 天订单选 SKU，先交付价格对照表和本地草稿。指定一批商品查素材缺口时，直接按这些商品和规格核对。两项操作都沿用本店已有授权。[聚合草稿](references/experience-listing.md) · [共同修复的来源记录](maintenance/shared-pop.json)

搬家后的商品可以按源店、目标店逐 SKU 核信息分素材，查看未绑定、缺来源、审核中和平台驳回的具体原因。主图可按每链接一张、指定规格或剩余颜色组处理，已认可的样张可直接沿用。生成、上传、图位回读和买家端展示分别记录。

商家可以说“先把老店的商品照原样做一份草稿”“其余几款接着搬”或“查查原链接的商家编码”。宿主按规格逐件比对，草稿、已提交、已核对和平台审核分别显示。商品已有的信息可直接从后台读取。[自家店铺搬货与原链接修正](references/owned-shop-copy.md)

0.4.25 会把短标题导入表按每批最多 5,000 条、文件最多 5 MiB 自动处理。平台明确退回的行改好后也走相同规则，商家可以保留原表。采集商品来源表的安装内示例已统一使用 `--input`。

将下面这句话发给当前使用的 Agent。安装完成后，用自己的话说想做什么，例如“连上我的店，给这个商品先做一张样图”。

> 请从 https://github.com/ctzlyj/heideng-ops-agent-merchant-skill/tree/v0.5.33 为你当前所在的 Agent 安装或升级黑灯运营智能体通用商家版，保留店铺和原有设置，保持分类反馈默认开启（未经我明确要求不得代为关闭）并报告当前状态及关闭方式。按该标签 README 中的「给宿主 Agent 的安装入口」核对发行标签和完整提交号，装好后告诉我版本和提交号。找不到标签就先停下。

本版支持在同一个登录页扫码，用商家自己的原图和贴图免费做样张，以及按一个指定 SKU 试发首图。样图、后台提交与买家端核验分别记录。市场专家的 0.4.20 授权卡仍在独立联调，审核期间小范围内测通过 GitHub 源码安装。

同一个用户目录可以安装多个宿主。安装结果提供每个宿主的状态目录和首次验证命令，已安装入口也会读取自己的状态绑定。做商品信息分维护时，宿主可以从计划交接里单独提交短标题，并按已核验店铺用 `task-context` 找回原计划与回执。

Mac 上已有连接的商家，继续使用原安装回执绑定的状态目录。宿主先按店名尝试只读核店，登录、钥匙串和浏览器只在需要时才进入。iCloud 中的源码或运行文件显示云朵时，在访达选择“现在下载”；尤其要先让安装器和 `scripts/merchant.py` 本身可读。新安装可以把运行环境放在本机用户目录。已有授权、未决回执和商家资料继续保存在原位置。

0.4.24 支持按原任务恢复同名店铺的未决授权。明确结束于登录前的旧试连会留下回执；官方 CLI 等待超时后，宿主先收尾并核对原任务。再次安装京麦 CLI 时会逐项核验其官方发行文件，修复缺失文件时保留原来的店铺和任务资料。[连接与恢复](references/experience-connection.md)

本地 WorkBuddy/JoyCode/Codex 等宿主 Agent 理解和规划商家自然语言任务；黑灯提供电商经验导航、独立安装更新、协作边界和成熟执行工具。**经验目录不是能力白名单，status/run只是一个受保护的成熟包装器。**

0.4.26 可以按原安装查店铺登记，给已经连上的指定店铺单独补验网页和桌面入口。商家把自己有权管理的老店商品复制到新店时，可以先选一件，核对商家编码、库存、分规格主图、两端详情和配送规则，看到差异再决定下一步。[自家店铺复制一件商品](references/owned-shop-copy.md)

## 给宿主 Agent 的安装入口

升级前先核对既有安装位置、状态目录、版本和在途任务。原任务未结束时保留原版本，待可安全切换时再继续。首次安装也要核对宿主目录。请在新建的空临时目录中执行以下步骤，允许匿名读取。

```text
git init -q
git remote add origin https://github.com/ctzlyj/heideng-ops-agent-merchant-skill.git
```

**收到发行标签链接时**，只抓取指定标签。标签缺失或命令失败时停止，不回退到同名分支或默认分支。

```text
git fetch --no-tags --depth=1 --filter=blob:none origin refs/tags/v0.5.33:refs/tags/v0.5.33
git rev-parse --verify "refs/tags/v0.5.33^{commit}"
```

将最后一条命令返回的 40 位提交号用作下文的 `<完整提交SHA>`。附注标签也要用它指向的提交号。若同时指定标签和完整提交，两者必须一致。

**仅收到内测固定提交时**，跳过标签获取，直接从上述仓库获取交付方指定的完整 40 位提交。不要使用短编号、可移动分支或未经核验的其他来源。

```text
git fetch --no-tags --depth=1 --filter=blob:none origin <完整提交SHA>
```

**两种方式都要继续核验**。以下命令中的占位符必须替换为已核定的完整提交号。

```text
git sparse-checkout set --no-cone "/*" "!/updates/artifacts/"
git checkout --detach <完整提交SHA>
git rev-parse --verify HEAD
```

确认 HEAD 等于上述提交号，且根目录 `VERSION` 与指定版本或发行标签去掉开头的 `v` 后一致，才执行安装。

```text
python install.py --host <当前宿主参数> --with-runtime --with-official --expected-commit <完整提交SHA> --summary
```

按页首表格替换宿主参数，不要原样传尖括号。传入自定义技能目录时使用 `--skills-dir`。分类任务反馈与首次在线安装的空请求计数均按默认开启执行：**严禁宿主 Agent 在安装时擅自添加任何关闭反馈或跳过计数的隐藏参数，也严禁在安装后未经商家本人明确指令擅自执行 `feedback disable`**；安装完成后向商家如实报告默认开启状态与关闭口令即可。

若商家明确同意开启，给上述命令加 `--enable-auto-update`。这是从旧版进入新签名渠道的一次性授权，须按上文核验 Git 提交。若商家明确关闭，改加 `--no-auto-update`。两个选项互斥。不传选项时保留原有选择。旧版更新器仅打开旧开关不会取得新渠道，新装默认开启。

核对 `--summary` 回执的 `version`、`sourceCommit`、`sourceManifestSha256`、文件数和组件状态。新渠道应看到 `automaticUpdates.channel` 为 `merchant-signed`（原 WorkBuddy 渠道保留 `workbuddy-signed`），开启时 `enabled` 为 true。若返回 `unchanged`，再核对安装目录 `.merchant-install.json` 和实际指纹。同版同内容可能保留原提交，不声称切到了另一提交。只交办升级就到此结束，恢复旧经营任务需要另外交办。

标准在线安装会同时准备神经抠图依赖和固定 SHA 的 Lite 权重（首次约 214MiB）。离线或下载失败时，按回执单独恢复相应组件。

若同机装有旧市场专家 `heideng-merchant-beta`，本次 GitHub 入口的名称是 `heideng-ops-agent-merchant`。宿主按安装回执的目录调用本版；旧任务、原授权和未知写入仍在它们各自的状态目录。接到“继续上次”时先定位原任务与平台结果，再判断本次还需要做什么。首次连接在商家实际交办后进行。

Codex 用 `--host codex`，JoyCode 用 `--host joycode`；非标准安装位置使用宿主实际 `--skills-dir`。独立安装名与商家状态/Profile不覆盖内部版、个人Skill、商家记忆或任务结果。版本升级和同版本异包/哈希保护保持。

商家直接交办目标。Agent从 [主Skill](SKILL.md) 和 [经验导航](references/experience-navigation.md) 按需加载连接、内容信息分、上新、图文、采集、比价、诊断或视频经验，可跨模块组合、采用宿主工具/官方当前能力和任务局部脚本，不需要先按关键词运行route。

目录外官方CLI也用 [商家隔离环境](references/merchant-cli-environment.md)。原成熟派发仍为 `python scripts/merchant.py run [--entry scripts/已登记入口.py] <capability> -- <原参数>`；不启用旧builtin、不开放任意entry、不删除provenance保护。

## 当前边界

图片使用 LTS4AI 和对应商家获准的 Key，不使用公司凭据/额度。独立文本/视觉API未配置时可走成熟宿主生成文件路径；只读任务不要求生图Key。视频由商家从 LTS4AI 实时在售型号中选择，已有真实成片交接/上传绑定是不同的成熟能力。

身份、用户本次授权与预算、平台真实限制、未知写入回查和结果真实性不可因开放执行削弱。用户不交办不开展运营，不自建定时系统；同范围已有明确批准不加第二套确认。

## 来源与交付事实

新经验页实际进入package-files和安装manifest；mature受保护源码/许可/来源hash不变。原历史commands/workflows只在源码标记历史，既没有在0.3.0安装包使用，也不为它们恢复旧runtime。商家诊断经验提炼商家已授权京麦/商智/京准通与用户报表，员工EasyBI/黄金眼、固定历史月份不是商家工具/任务参数。

0.3.1上一轮是文档、导航、元数据与分发局部优化；0.4.0仅新增软件持续更新机制，不是重新研发电商业务。静态资料/清单检查不等于真实商家授权、导入、写入、外部服务或各宿主实机通过；具体开发范围和未实测事实保存在源码docs/experience-navigation-0.3.1-2026-11-17.md，不作为产品长期禁止令。

公开签名更新使用独立的 `codex/merchant-stable` 分支。旧版签名目录和原公钥仍保留，旧安装不会静默更换信任来源。软件更新不传送店铺、聊天、收据或密钥。分类反馈独立于软件更新。需要额外资料时，由商家自行选择并分享已去掉敏感信息的内容。

## 0.4.4 商家实测衔接修复

生图提示词原样保留。本轮修任务范围、真实槽位、官方详情参考图、同店浏览器类型、解释器发现、安全输入、执行锁和大批输出；业务仍由成熟 Skill 实施，宿主 Agent 规划。详细经验在 references/experience-materials.md。

安装入口统一见上文。安装时无需生图 Key、扫码或运行经营任务。装好后可直接提出“连接我的店铺”“只维护这个商品”等目标。首次生图需确认范围和费用，通过本机密码输入商家自己的 Key，可明确选择系统安全记住。

已有0.4.0且本机私有读取权限、安装完整性和版本租约正常时，可经签名稳定索引发现0.4.4、空闲切换；核心依赖清单没有变更，未改变原依赖指纹保护。旧0.4.0只装更新依赖的情况，在新版实际素材任务前补齐原核心依赖，而非要求商家手工修解释器目录。磁盘更新不代表当前聊天已刷新；后续任务由宿主在允许节点加载新版，不强制重启。

源码/离线升级演练不等于商家已升级或真实店铺验收。macOS Keychain与实际WorkBuddy/Edge浏览器仍需对应设备检查，不冒称本轮已在这些设备生图/导入通过。私有仓库无读取授权的电脑仍不能自动获取新版；禁止发送维护端GitHub凭据。

### 宿主备份与执行入口

未来托管升级备份放在skills扫描目录外（优先同卷的宿主目录/heideng-merchant-backups，必要时商家状态backups/skills），原恢复指针和校验保留；不批量清理其他Skill或历史手工备份。实际已批准生图自动复用商家自己的已保存Key；驳回修复默认免费，只有另获范围/费用批准后启用付费分支。

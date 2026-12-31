# 京东官方数字人（JoyAvatar）0 元开通与一键 7×24 自动开播规范

本模块沉淀自多店真店实测验证的纯公网无头闭环（零内网依赖），面向已连接黑灯通用商家版的京东 POP 店铺，支持「一句话全自动开通并开启 7×24 数字人直播」。所有浏览器操作一律复用已核验本店专用 Chrome Profile，以 `--headless=new` 后台静默执行，不抢占用户桌面焦点、不借用日常个人浏览器。

## 极简商家交互契约（一次性最少信息收集）

1. **商家触发**：商家只需表达「帮我开通数字人直播 / 开启数字人自动开播」。
2. **先无头只读体检 (`check`)**：先核对 `jlive.jd.com/index` 登录态与直播权限，开通前通过同会话 `jlive` `getShopInfo` 或 `webLiveCrm` `app/getCurrentVenderInfo` 核对 `venderId` / `shopId` 防串号（未开通店铺访问 JoyAvatar 首页会重定向至 `nopermission`），再通过同会话 `POST /live/api/webLiveMgmt/liveAccount/v1/getAccountInfo`（并校验有效期时间戳或日期串严格晚于当前时间）判断是否已开通。
3. **未开通时仅一次性向商家收集最少必要信息**：
   - 联系手机号 + 联系人姓名（仅在内存中填表，严禁写入日志、回执、回复或任务反馈）；
   - 明确书面授权勾选《京东官方数字人产品服务协议》与《京东官方数字人直播一键开播委托协议》；
   - 向商家明确披露：**本次开通费用为 ¥0.00（免费权益）**，并准确告知 2027Q1 官方 30 天滚动考核规则：首开即享 **B 档**基础免费权益（7×24 自动开播）；每 30 天按官方**三选一维度**（① 直播整体 GMV / ② 真人有效开播时长 / ③ 直播广告消耗，任一项达标即可）动态复核定档；升级 **A 档**可享公域展示权，升级 **S 档**可享专属流量池；**若复核周期内三项指标均未达 B 档门槛，平台将降级并收回免费数字人权限**（无隐藏强制扣费）。
   - 同时告知商家可按需指定直播间标题、封面源图、主播形象/性别偏好、排期时段或主推爆品；不指定时按本店近期真实热销动态生成。
4. **全自动闭环执行**：收到手机号、姓名与明确书面授权后，黑灯按 5 步闭环全自动完成 0 元开通 → 封面精裁质检与选品排雷 → 模板/切片/互动/4 场连续 7×24 排期配置 → 一键创建 → 后台四重回读验收。

## 入口命令（标准 5 步闭环）

均可通过 `python -B scripts/merchant.py --task-intent digital-live digital-live <子命令>` 或独立入口 `python -B scripts/digital_live.py <子命令>` 执行：

| 步骤 | 子命令 | 说明与关键门禁 |
|---|---|---|
| 清单 | `pitfalls` | 输出 5 步标准工作流、7 项 DOM/接口必防坑点与 2027Q1 档位摘要 |
| 步骤 1 | `check --run-dir <目录> --profile-dir <本店Profile> [--vender-id <id>] [--shop-id <id>]` | 无头只读体检直播资质、`getAccountInfo` 有效期与店铺身份防串号；未开通时返回标准一次性收集文案 |
| 步骤 2 | `activate --run-dir <目录> --profile-dir <本店Profile> --contact-name <姓名> --contact-phone-env <环境变量名> --confirm-zero-yuan-activation YES_ZERO_YUAN --agree-service-protocol --source-ref "<商家授权原话>"` | 首选直播中控台直达 0 元开通（`jlive.jd.com/my/AILive/numberSquare?tab=0` → `yanxi-aigc.jd.com` → `/live/free/open` → `app/recharge`），不可用时自动走服务市场 `FW_GOODS-1914003` 0 元兜底并硬断言结算页 `应付总额 == ¥0.00` |
| 步骤 3 | `prepare --run-dir <目录> --input <配置JSON>` | 动态生成/校验 5–15 字合规无极限词标题；将本店高质感主图居中精裁为 `1000×1000`（`<2MB`）RGB JPEG；扫描候选商品剔除「补差价/补邮费/定金/专拍/赠品/无库存」等非主销链接，将前 3–5 款爆品设为「单轮讲解多次」，其余设为「单轮讲解一次」 |
| 步骤 4 | `create --run-dir <目录> --profile-dir <本店Profile> --spec <配置JSON> --confirm-one-click-live YES_START_LIVE --agree-entrust-protocol --source-ref "<商家授权原话>"` | 在 `joyavatar.jd.com/avatar/ailive/console/one-click-live/create` 的 `/ailive/` 子 iframe 内自动跳过引导、填标题（校 `live/v1/validName`）、传封面并过 `rule/v1/checkCover`、按右上角复选框切换模板、开启智能切片（`videoSliceStatus=1`）与 4 场连续 7×24 自动排期（28 天无缝接力 + 文本/口播互动与大模型回复默认开启）、勾选委托协议并一键创建 |
| 步骤 5 | `verify --run-dir <目录> --profile-dir <本店Profile> [--check-live]` | 执行四重后台回读验收；首场开播后可补跑 `--check-live` 复验前台直播间 ID 与实播状态 |
| 状态 | `status --run-dir <目录>` | 只读汇总该任务目录各阶段脱敏回执 |

## 必防的真店实战工程坑点（已内置进 `digital_live_dom.py`）

1. **Playwright 同步事件泵与开通前防串号**：所有等待循环统一使用 `page.wait_for_timeout`（严禁 `time.sleep` 冻结 `page.on("response")` 事件派发），`getAccountInfo` 优先走同会话 `context.request.post`；未开通店铺跳 `nopermission` 时改由 `getShopInfo` / `webLiveCrm/app/getCurrentVenderInfo` 完成防串号核验。
2. **开通页禁用输入框与自定义协议复选框**：`/live/free/open` 前 3 个 `<input>` 为 `disabled`，先点「编辑」再定位 `input:not([disabled]):not([type="checkbox"]):not([type="radio"])`；协议框为自定义 `div`，点击图标子元素（绝不误点 `<a>`）并断言「确定」解除禁用。
3. **无文本背景图按钮、JFE 302 与企微二维码非阻塞 500**：兼容 `free-list` 无文本 CSS 背景图主 CTA 按钮；若 iframe 遭遇 JFE 302 跳 `error.html` 或混合内容 `ERR_ABORTED`，在已获 0 元书面授权与内存手机号前提下自动降级同会话调用 `getCurrentVenderInfo` + `POST /live/api/webLiveCrm/app/recharge`；忽略成功页 `getQrCode` 偶发 HTTP 500（`wecom errcode=60020`），以 `app/recharge` + `getAccountInfo` 有效期为准。
4. **服务市场 Vue SPA、弹窗拦截与 ElementUI 0 元结算**：`fw.jd.com/market/new/detail/FW_GOODS-1914003` 先等待「立即订购」与 `.sale-value` 渲染，选中「一年」并断言 `.is-check`；启动带 `--disable-popup-blocking` 并监听 `confirmOrder` 响应直跳结算页；`jmtrade` 结算页通过 `.settlement__price` **硬断言应付总额 == ¥0.00**（非 0 元立即熔断），按标签邻近填 `el-input__inner`，勾 `.el-checkbox__inner` 并点 `div.settlement__button`（同意协议并付款）；0 元单完成后若 JoyAvatar 仍为 `nopermission`，自动触发 `app/recharge` 同步放权。
5. **双层 iframe 与调研弹窗遮罩**：JoyAvatar 业务全在 `<iframe class="embedded-app-frame" src=".../ailive/...">` 内，顶层操作会被拦截；进入 `直播管理`（`/avatar/ailive/console/alive`）自动检测并点击「我不愿作答」关闭调研邀请遮罩。
6. **AntD 模板右上角复选框与分页选品排雷**：推荐模板定位排除底部委托协议框后的前 N 枚 `input.ant-checkbox-input`，勾选目标索引并断言目标 `checked=true` 且首卡 `checked=false`；`getProductList` 优先读取 `data.chooseProductList` 且 `create` 直接兼容 `prepare-receipt.json`（`spec.productPlan`），通过 SKU 搜索框逐条定位剔除「补差价/邮费/定金/专拍/赠品」并将头部爆品切换至 `input.ant-radio-input[value="multiple"]`（单轮讲解多次），操作后清空搜索框；`validName` 显式拦截布尔 `data=false`，`checkCover` 按 `code=200` 且 `data.hit=false` 叠加绿字双校验。
7. **修改文字弹窗异步阻塞与四重回读映射**：默认跳过慢渲染的「修改文字」弹窗（仅明确指定 `editOverlayText: true` 时等待解除 `disabled/aria-busy`）；`getActiveLiveList` 兼容 `data.result`，`queryStatusList` 展开 `oneClickStart`，切换「预约记录」使用精确叶节点定位并映射 `liveStartTime`/`liveEndTime`，`versionEndTime` 日期串严格与当前时间比对。

## 四重回读验收与状态真实性铁律

每次提交一键创建后必须完成四重后台回读（`evaluate_four_way_verification`）：
1. `oneClickStart/v2/start` 返回 `SUCCESS` 及非空 `liveId`；
2. `getAccountInfo` 确认 `versionBeginTime` / `versionEndTime` 生效；
3. 进入 `直播管理`（`/avatar/ailive/console/alive`）验收「活跃中的直播」卡片（`getActiveLiveList` / `queryStatusList`）；
4. 切换「预约记录」验收全部预约场次与起止时间（`schedule/v2/processCreate` / `pageList`）。

- **严禁误报已开播**：一键创建成功后，云端数字人渲染与排期建房通常需数十分钟至 1 小时，此时状态为「**创建中 / 预约创建中**」（`broadcastPhase: "creating_or_scheduled"`），绝不可谎报为「买家前台已开播」。应向商家回报有效期、`liveId`、排期列表，并建议首场开播时间后运行 `digital-live verify --check-live` 复验前台直播间 ID 与实播状态。
- **超时/未知结果严禁盲目重提**：点击「一键创建」前自动落盘 `create-intent.json`。若响应超时或状态不明，下次运行 `create` 会被熔断拦截，必须先运行 `verify` 回查「直播管理 / 预约记录」确认原单是否已落库。

## 产品边界分级与隐私安全红线

- **固化进通用代码**：`--headless=new` 零焦点、跨店 `venderId`/`shopId` 防串号、0 元硬熔断、双路径开通、上述 7 项 DOM/iframe 防坑、非主销品过滤、四重回读验收与脱敏回执。
- **保持按店动态生成（绝不写死）**：直播间标题、封面源图、主播形象/性别偏好、排期时段与主推爆品清单必须按目标店铺类目与近期真实热销动态决定，且尊重商家口述覆盖。
- **手机号零落盘零回显**：优先通过 `--contact-phone-env` 在进程内存中传递联系手机号；所有 stdout JSON、回执文件、日志与任务反馈均经 `redact_digital_live_receipt` 强制脱敏，绝不留存或外发原始手机号。

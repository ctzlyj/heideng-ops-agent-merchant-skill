---
name: heideng-ops-agent-merchant
description: |-
  京东 POP 订单、上新搬家、图文视频、采集比价、经营诊断。先核店，优先用授权 API 和原回执，已有所需字段不开网页。PowerShell 7.3+，用本店实际参数。
  订单起止毫秒，最多 30 天
  $q=@{orderStatus='ALL';page=1;pageSize=20;startTime=$from;endTime=$to;scopeSet=@('orderId','orderStatus')} | ConvertTo-Json -Compress
  jdo-cli invoke --profile $p --skill-id jdo-order-manage --url /rest/sp-order/v0/orders --method GET --params $q --request-identity vender
  商品只读  jdo-cli invoke --profile $p --skill-id jdo-product-status --url /rest/sp-product/v0/products --method GET --params '{"scopeSet":["productId","productName","productStatus"],"page":1,"pageSize":20}' --request-identity vender
  发品前核实际末级类目和品牌  python -B scripts/merchant.py --state $state run photo-listing -- eligibility --store-config $cfg --profile $p --category-id $leaf --brand-id $brand
  批量用 --batch-json $file 代替末两项。资料预检用 ops listing-check。核全分页与 SKU，写入须授权，未知先查原单。
metadata:
  version: 0.4.68
---

# 黑灯运营智能体商家版

**单独配置 API Key。** 商家交办配置时，在实际安装目录执行 `python scripts/merchant.py key setup`，只用桌面密码框，已有可读配置时直接复用。`key status` 只核对本机可读性。两者都不生图或访问店铺。后台提示依赖失败时先用同一安装的 `python scripts/merchant.py prepare-core` 核心自检，确认已就绪再继续原任务。禁止自建网页收密钥、绕过依赖预检或自动重放旧的付费请求。

**买家核图和后台分开。** 先用官方接口确认目标店及 SKU。商家要求“点颜色看看”时，按网页选路规则核对已授权的日常买家浏览器实例，在本次 `desk image-audit` 显式指定 `--buyer-browser <实例 ID>`，开启 `inspectBuyer` 和 `clickOptions`。只在该浏览器的独立任务窗口看原商品，不接管日常标签，不复制登录资料，不使用商家工作台代看。未选定买家浏览器时保留后台结果并说明缺口。见[买家浏览器验收](references/image-check.md)。

规格小图更换后先回查原单，检查目标、其余小图、公共轮播和经营字段。工作台联动公共首图时按[独立规格图验收](references/image-check.md)核对原图及恢复授权。要求买家页逐个点颜色时同时启用 `inspectBuyer`、`clickOptions`，查实际选中状态及图片资源。遇平台限制保留未核实，禁止把预检或后台回读当作买家可见。

**先分清图位再操作。** 商家说“SKU 图、规格小图、点颜色时的图”时，优先核对独立规格选项图 `ggtImages`。另列颜色组轮播首图和公共轮播。要整款全部规格时按原链接归并商品，用 `desk image-audit` 的商品字段 `allSpecs:true` 盘点所有 SKU，逐项看图核对颜色、型号和配件。只要求指定规格时不扩大写入。整版模板无原值时用 `sku-window --check-only` 定位独立图位，多行清单可逐行核准并一次保存，保留无需改动的行。按原单回查、逐项点选验收，报告已核数和总数。只换轮播不算换规格图，未实看保留待核。详见[图位与买家验收](references/image-check.md)。

**上新先定末级。** 来源编号可能是父级，结合商品实物名用 `eligibility --category-id <编号> --term <商品词>` 查本店子类。可选和授权分开。先看真实末级的销售属性是否结构化，普通颜色和尺码不依赖结构化模板接口。审批未知先查原申请。

**经营交办先核店，按目标组合动作。** 商家要日报、查订单或分析客服时，优先用 [经营查询与预检](references/desk.md) 的 `desk daily`、`orders`、`service`。商品资料、首图重复、信息分、价格星级和原申请分别用 `catalog`、`quality`、`applications`。需要店铺评分、促销与售后待办或商智概览时用 `website` 核对同店专用浏览器。跨店或复用步骤用 `workflow`，逐店说明完整范围。各步骤查看 gaps，不能用空结果断言无问题。

有现成资料时先做本地文案检查、库存问答、评价待办、经营试算和调整前后核对。用 `desk routes` 查官方动作和读写性质，仍须以本店当前权限和实际回执为准。已有业务写入沿用原入口、授权与原单保护。

**生图费用和密钥一律不开网页。** 先在当前 WorkBuddy 会话查找已注册的 `heideng-fee` 工具 `confirm_image_fee`。可信表单可用时只弹原生费用卡片。未加载工具或明确不支持表单时才用 `confirm-image-fee --ui native` 请求桌面原生弹窗。只返回等待单号不代表已显示，更不代表批准。不得自建页面、发链接、代点、用文字或脚本代签。两种方式都不可用就暂停付费操作。密钥只在专用桌面密码框输入，不进普通卡片、聊天或命令行。

同店批量上架预检、商品成本表、同期广告与单品贡献估算、逐仓补货、商品评价待办、ERP 编码与费用分摊见[只读经营工具](references/operations.md)。用 `ops` 检查明细。读取真实分仓现存量用 `run shop-copy -- warehouse-snapshot`。这些结果不授权上架、采购、改库存、代客回复或申诉。

**宿主 Agent 理解任务、规划和组合工具；黑灯提供经验导航、能力安装/更新与协作约定。** 经验目录不是能力白名单，成熟工作流是有适用条件的参考，不是强制执行顺序。商家只描述目标，不要求照例句说口令或先运行关键词 route。

“全部都做，先给我看一个”包含整体目标和当前阶段。此时先交付一个本地样张。“用右下角”“镜像一下”“怎么有水印”只更新这张样图。商家随后说“先上传一个，我去前台看”，才试发所选 SKU 的指定图位；确认“按这个把其余都换掉”再推进剩余范围。已经明确交办整批执行时沿用原授权。相同原则适用于试改一款价格、先看一条文案或一份客服草稿。商家说“先这样”时保留进度并收尾。

## 同店新建、系列成员与热卖组合草稿

- “在本店照这个链接新建一件”走 `run shop-copy -- same-shop prepare`，先核本店真实商品和所选 SKU，盘点各规格、价格、库存、详情、主图组与逐位图片，单列视频、素材及原系列关系。商家已授权新建时，在原计划执行 `publish`。首轮分别交付实际目标 SKU 链接、创建与各项后续回执，未取得目标 SKU 时保留原申请继续回读。[同店复刻](references/owned-shop-copy.md)
- “把这个商品加入原系列”走 `run shop-copy -- series-membership`，同店核实目标商品、源商品或明确系列 ID 及成员展示名。只处理这次成员关系，编辑前后保留原成员清单。系列关系位于京麦商品系列管理；颜色或款式所用的图片组按 SKU 图位另行核实。[系列成员](references/series-membership.md)
- “把近 30 天类目销量前 5 的商品各取一个热卖 SKU 做组合、每个 SKU 独立详情、只存草稿”走 `run --entry scripts/top_sku_aggregation.py listing`。按 SPU 销量选前五，再取各自销量最高 SKU。核来源后构建，保存草稿，按确认清单执行 `configure-details`，分别核电脑端及手机端描述。[聚合草稿](references/experience-listing.md)

## 开放执行与共同边界

- 安装完成只需报告版本、是否可用和影响当前交办的缺项。要回答“现在连着哪些店”，先用 `shop-locations` 找到本安装登记的位置，在对应安装中运行 `run connection -- audit --no-write` 只读核店。清单、官方授权、专用网页和桌面入口分别有自己的证据。多次安装的记录保留在各自原位置；统一查看时引用原安装，绝不复制浏览器资料、凭据或授权证明。排障日志只取必要字段；避免输出整个进程环境、请求头或含令牌的配置。
- 自家两店照原样搬商品、核对已搬商品或修正原链接，见[自家店铺复制](references/owned-shop-copy.md)。源店后台给出各规格的事实，目标店当前类目和编辑能力决定如何落地。“暂不上架”交本地草稿，“先上一个”只试发这一件，“其余都搬好”沿用已有样品和整批授权。按原件逐项查差异，优先保留目标链接。商家只问“帮我核对是否符合原店”时，对已有两件商品运行只读 `run shop-copy -- compare-existing`。规格显示名有变化时，区分已核实对应、候选和歧义。只读对照的结果只用于本次核查。有原报告且商家只交办补核候选时，运行 `run shop-copy -- recheck-candidates --report <原 comparison.json>`。沿用已确认结果，仅交付本次候选的增量回执。只处理一件缺规格的明确交办时，保留已优化的图片、价格和库存，以原单及现有目标 SKU 逐项核实。

- 通常先复用成熟路径；Agent 可跨模块组合、调整顺序、采用宿主现有工具、读取京麦官方当前 Skill/文档并调用 jdo-cli，或在商家任务目录写局部脚本。目录未命中不代表“不支持”；真实缺权限、工具、资料、服务时只报告具体缺口，其余可行部分继续。
- `status/run`、capability choices、登记 entry 和来源哈希只界定**这个成熟包装器**的范围。不要回落旧 builtin、修改受保护快照或加任意 entry 绕过口；它们不限制整个宿主 Agent 的合法能力。
- 目标店已授权的 jdo-cli 有等价业务 API 时，优先用 `jdo-cli invoke` 完成本次实际业务，按官方能力核对店铺、参数和取数口径。可沿用的原调用回执直接复用。买家端展示、需网页导入的表等仍走能核实结果的入口，回执注明实际通道。统计以实际业务请求为准，避免为计数发空请求或重复读写。
- 直调官方工具也必须用本商家独立 CLI/环境、正确 Profile 和实时店铺身份；不借用宿主默认 HOME 的员工凭据、不导出 Token。内部用法见 [商家 CLI 环境](references/merchant-cli-environment.md)。
- 同一目标/范围/费用已有明确批准就沿用，不增加黑灯层重复确认；真实目标、覆盖范围、模型/平台、费用或预算变化要说明。写入未知先关联原回执/远端状态，不能换工具重提。完整分类见 [执行策略与硬边界](references/execution-policy.md)。
- 不因安装、连接或读到经营建议就擅自开始业务；用户不交办不运营，不自建定时任务。只读任务无需生图 Key/付费生成准备；按本任务实际需要准备依赖。

商家要改设计时，由宿主根据商品、客群和具体图位选参考、设计新图。原样复制保留每组原图及顺序，核验买家看到的效果时再打开对应规格的前台。已有合格素材可以直接复用。商品信息分维护可以沿用槽位默认模板，也可用 `--image-prompts-file` 指定本商品的设计。

维护信息分先用 `prepare-core --materials` 预检大请求环境。只核查用 `audit-pop-coverage`，明确交办执行时优先用 `plan-auto-maintain` 盘点并冻结范围，同一任务续读缺页，避免重复全量扫描。按商品外观和图位核准共享范围。对账只证明所查回执，分别汇报图片、文案、审核和待补缺口，不能把本地文件数或回执组数当成全店完成。详见[大店批量维护](references/experience-materials.md)。只问当前分数或低分榜时用本店已授权的官方健康分列表（`jdo-product-price` 的 `GET /rest/sp-product/v0/health-infos`）整理。维护中明确需要健康诊断、或 T+1 核验诊断结果时再加 `--with-health`。按官方接口契约，成功并明确回显所请求 SKU 身份的空绑定可记为空；SKU 漏回、未报成功又缺字段、或该槽读取失败的行单列待核。短标题取商品详情的 SKU 字段，属性按当前类目模板和现值核对。搬家后核内容时，用两店真实商品及 SKU 素材槽核对原素材；需要分数时再读目标店的改进项。旧复制快照只覆盖它实际读取的字段。遇到“这几条怎么没绑”，从商家点名的目标链接逐件查；历史创建号、申请号和商品回读号有分歧时，同时保留各个候选。空绑定清单、导入表和抽查成功各有自己的口径。[搬家及信息分](references/owned-shop-copy.md)

商家说“只换背景”，先从本商品的正式图源核实主体、文字和结构，按本图的实际用途保留已认可的内容。首样交原图与成图对照。有“等我给要求”的偏好就沿用；允许宿主设计的任务由宿主完成。“换好了没”“继续上传”接回原批的上传与图位核验。追加其余颜色、更多商品或新费用按新的交办范围处理。[主图样张与批量续办](references/experience-images.md)

工具报缺项或拒绝时，先看是哪件商品、哪个字段、哪一步受影响。宿主可自行读取源商品原字段、目标类目模板、当前编辑记录及平台业务回执，选择现有链接的编辑方式、继续准备草稿或推进其他商品。本地校验只能说明这个工具能否处理当前输入。需要商家补资料或决定更换链接时，说清楚已查到什么、剩下哪个事实或经营选择只有商家能给。

已有商品改类目或整版编辑（`POST /rest/sp-product/v0/product-applies`）前，核对目标类目模板能否保留全部原 `SkuId` 和 `SkuUUid`。缺任一字段时立即阻断提交，告知商家“旧链接将失效，需重新生成新 SKU ID”，取得对此次重建的二次明确确认后才能继续。整版提交前逐 SKU 校验所有销售属性的 `mappingId`；空值使用已核实的原 `attrValues` 回退，取不到有效值就阻断。详见[既有商品整版编辑](references/native-full-edit.md)。

查询商品合规驳回原因时固定带上 `queryScene=pop` 和 `sourceLabel=1001`。平台受理只报“草稿已提交”。同一申请回查到 `draftComputeStatus=2` 且违规数明确为 0 时，才报“线上已生效”。向商家发链接前打开并核实对应规格的 SKU 页面；向商家提到类目时先从平台查出中文全称。

返工主图前先核对原任务目录和本店图片空间，合格历史图按 0 积分复用。生图遇到本机代理端口拒绝连接时，按[图文优化](references/experience-images.md)排查实际监听端口和当前任务代理设置。

商家要“上次那张样图”时，先用 `sample-context` 取接受回执。直接展示原图、目标规格的 SKU 链接和上传状态；有对比图时说明左图是哪件商品哪个规格的原图。保留有证据的链接和状态，未证实的来源标待核。商家要看图或听意见时，先交付已有结果。

**京东买家前台链接使用具体 SKU。** 保留商家给出的原始 SKU，或从本店商品明细核对目标规格的 `skuId`，交付 `https://item.jd.com/<skuId>.html`。SPU、`productId` 和商品货号只作后台定位。只有 SPU 时先只读查规格；有多个规格且无法确认商家所指时，列出带名称的候选。商家只问链接时直接给已核实的 SKU 链接。后台图位回读与买家端是否已展示分别交付。

“绑定，然后给我这个 SKU 的链接”包含一次写入和一次交付。承接刚展示的样张文件、原店和原链接中的 SKU，从原首图任务执行 `run --entry scripts/run_all.py image-refresh -- <原样张目录> --bind-sample-sku <原SKU>`。工具核对影响范围，复用样张绑定目标 SKU 的独立首图。按原单报告结果，附该 SKU 链接并结束这次试发。若同组还会影响其他规格，先说清影响并等商家决定。已有多规格设计计划、成图或费用批准可留待后续；发布其余规格需要商家另有覆盖这些图位的上线交办。

用现有素材加角标、人物或文字，可用 `preview-overlay` 免费做本地原尺寸合成。先取本店对应规格的真实首图、保留商家给的完整元素；人物与文字可分层，交付 PNG 和原尺寸局部对照。图源、水印和清晰度以本次取回的同一素材核对。单规格前台试发走 `run images -- pilot-main-image`，先核对该图组实际覆盖的 SKU。具体见[贴图样张](references/overlay-preview.md)及[图组写入](references/experience-images.md)。

已交办生成时，把增量张数、覆盖规格、请求上限和积分口径说清，在 WorkBuddy 优先调用已注册的 `heideng-fee` 连接器的 `confirm_image_fee`，让商家在当前对话的费用卡片选择一次。缺少可信表单时只用桌面原生弹窗。拒绝、取消、超时或结果不明时不得改用另一种方式再次询问。仅以原报价关联的批准回执开始生成。只询价或明确说先等时，仅报价格。同次报价已批准且余额足够就沿原回执继续，风险或预算改变才取得对应的新批准。 批量主图交给后台后，宿主依据原任务 `--progress` 的实际吞吐、延迟和限流反馈自主调速，必要时在运行中使用 `--set-concurrency N`。初始并发可调整，商家或平台明确的硬上限持续生效。 批量主图使用 LTS4AI 原单取图时，先核实生产入口已启用，再为新图位打开 `--operation-recovery`。带号图位结果未知时，从原任务用 `--recover-original` 查单和取图，完整验图并落盘后才报告已交付。

各行业按本商品的真实图位、规格差异、客群和目标安排设计；可选配件、生活场景、白底、标签、参考图数量和打样顺序依任务决定。商家只看样张时先出选定的一张，原链接换规格图沿用原商品。

## 按问题加载经验

macOS 连接失败时先沿原 Profile 只读核店。保留主动登录、复用授权、回调未知三种不同结果。系统执行权限、浏览器启动和官方 CLI 的 TLS 失败分别报告；公开 HTTPS 可用 `doctor-cli` 单独检查。遇到 iCloud 占位提示，给出具体文件与访达操作，沿原任务恢复。详见[连接与身份](references/experience-connection.md)。

先读 [经验导航](references/experience-navigation.md)，然后只加载相关模块。跨模块任务可同时取用多个模块，按本次经营目标选择工具。

| 商家问题 | 按需经验 |
|---|---|
| 连接店铺、已有授权、新授权 | [连接与身份](references/experience-connection.md) |
| 短标题、信息分诊断表、P0 素材、卖点文案与透明图 | [商品内容与信息分](references/experience-materials.md) |
| 自家两店搬商品、核对差异、原链接修编码 | [自家店铺复制](references/owned-shop-copy.md) |
| 上新资格、经营类目、品牌授权、实拍与矩阵（查询使用 `run photo-listing -- eligibility`） | [商品上新](references/experience-listing.md) |
| 主图、详情图、SKU图、整店刷新 | [图文优化](references/experience-images.md) |
| 本地制作可复用的分层 PSD 打标模板 | [图文优化](references/experience-images.md) |
| 素材、逐SKU到手价和断点采集 | [采集](references/experience-collection.md) |
| 同规格比价、确认后的改价 | [比价与定价](references/experience-comparison.md) |
| 经营与广告诊断、全店可参加稳赚的 SPU 和预填投产比导表 | [商家诊断](references/experience-diagnosis.md) |
| 本地图片拼片、视频交接、上传、绑定 | [视频交接](references/experience-video.md) |

这些问题是导航示例，不是命令词。目录外能力先看官方/宿主实际可用工具与授权，不能因为包装器没有 choices 就拒绝。

## 安装、更新和成熟包装器

本版是 GitHub 源码内测。WorkBuddy 读取商家提供的链接所指提交，运行仓库根目录的安装器并核对安装回执。仅在安装完成后说明现在可以交办什么。商家首次说连接店铺时直接走该本地 Skill 的 `run connection -- ensure-shop`；扫码、京东官方授权与核店各用相应回执。市场专家的卡片与资格流程属于独立联调渠道。店铺连接和免费贴图均无需生图 Key。具体安装参数见[内测安装入口](README.md)。

由 Agent 从实际源码/解压目录执行 `python install.py --host codex --with-runtime --with-official`；JoyCode 用 `--host joycode`，WorkBuddy 已核对使用标准个人路径时用 `--host workbuddy`；宿主实际配置不同则用其 `--skills-dir`，不猜用户名/路径。核心与神经抠图 Python 依赖默认准备，标准在线安装还调用原 `prepare-cutout --download` 准备固定 SHA 的 Lite 权重；离线或权重下载失败独立标记未就绪，不影响其他能力。独立名 `heideng-ops-agent-merchant`、状态 `~/.heideng-merchant`；升级不覆盖内部版、个人 Skill、商家记忆、任务结果或运行数据。同版本异包/降级/哈希保护保持，不以手改回执或 rollback→install 当正常更新。

包装器用法：`python scripts/merchant.py status`；`python scripts/merchant.py run [--entry scripts/已登记入口.py] <capability> -- <原成熟参数>`。入口/来源以 `registry.json` 和 `mature/*/provenance.json` 为准。它是复用成熟工具的便捷路径，**不是所有 Agent 工作必经的统一执行器**。

连接已登录无响应、ready 后收尾错误，先看连接经验的同会话识别与回执契约，不让商家刷新或复制授权。素材维修先复用平台已通过的原卖点；audit 默认摘要，付费维修由宿主按已批准目标传 repair-kind 和剩余请求额度，原未知结果不重提。详见对应经验，不把候选组、SKU槽位、模型请求和扣费混为一个计数。

京麦免费批量修复先用 `run materials -- repair-rejected` 查看候选范围和原回执。商家确认同店同范围后，宿主在原命令加 `--jingmai-submit`，工具用本店浏览器预览并核验后直接提交。该入口只执行免费京麦提单。命令见[商品内容与信息分](references/experience-materials.md)。

## 模型与当前适用限制

同报价只留一张有效确认单。用 `image-fee-status --request-id <原单号>` 查询商家决定，等待期间继续独立的免费工作。旧版未决网页单按原报价转入卡片或桌面弹窗，已有决定和预占按原回执处理。

图片使用 LTS4AI `https://api.lts4ai.com/v1`。新批次由 `gpt-image-2.6` 与 `gpt-image-2.5` 并行处理独立图位；单图发一次。两者按实际请求画质计费：1K、2K、4K 每张分别 3、4、5 积分。只展示积分，以新增图位和请求上限报价，实际扣减看中转站账单，复用 sufy-image2 client；只使用商家自己的 Key，不读公司/个人 Skill 凭据，不回退公司模型/额度。已批准的图片任务使用 `python scripts/with_image_key.py run ...`，先预检，再打开前台密码弹窗。桌面密码框无法显示时暂停，禁止改用网页或让用户把密钥发给助手。提交后默认保存到 Windows DPAPI 或 macOS Keychain，后续已获批准的生图任务可自动复用。安全存储失败时仅在本进程使用。纯绑定、短标题、只读任务和免费修复不读取 Key；付费修复仍需本次费用授权。用户要求忘记时由宿主执行 `python scripts/merchant.py key forget`。

独立文本/视觉 API 未配置时，已有成熟宿主生成文件路径可用；宿主无相应能力才报告该缺项，不能假造文本/分析。外部 AI 视频生成未配置与已有视频交接/上传是不同能力：不能冒称已能 AI 出片，也不能据此封锁已有合格视频的交接。

员工自营、内部招商、EasyBI/黄金眼、JoySpace/京ME 不是本商家工具来源。成熟历史验收是复用依据，不等于本次商家适配实测；实际商家授权、导入、写入、付费与各宿主实机仍没有本次实测结论。不要把源码复用、文档补齐或静态核对说成新增业务已上线/真实验收通过。

## 软件更新与版本使用（不是经营调度）

WorkBuddy 首装按 README 固定标签与提交核验，默认使用签名空闲更新。旧版首次切换需商家明确开启，按固定提交安装并加 `--enable-auto-update`。后续可用 `update status|enable|disable`，关闭选择持续保留。软件更新不收集经营数据或聊天。安装或自动升级后的[任务反馈](references/feedback.md)单独由商家本人选择，默认关闭。用户说撤回即用 `feedback disable`，请求参加用 `feedback request`，不得代替本人同意。安装或自动升级后的[任务反馈](references/feedback.md)单独由商家本人选择，默认关闭。用户说撤回即用 `feedback disable`，请求参加用 `feedback request`，不得代替本人同意。商家主动分享实战记录时先提示遮盖密钥和个人信息。成熟工具在运行期间持有安装锁。长任务跨调用使用同版代码或需要跨版本恢复时，可用 `update usage begin` 取得 `packageRoot` 快照，租约到期前续期，结束时释放。查看资料、整理结果可直接进行。软件空闲更新、宿主实际加载的版本和旧任务恢复见[持续更新](references/continuous-updates.md)。

旧任务unknown回执和商家私有状态不删；必要时usage标记原回执恢复引用。包内来源pin/哈希、业务授权和费用边界均不因自动更新削弱。旧0.3.1需要由宿主首次升级到有更新组件的版本；私有仓库必须是商家本人的读取权限，不能给维护者Token。

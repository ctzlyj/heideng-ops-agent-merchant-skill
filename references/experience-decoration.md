# 京东智铺（SmartShop）POP 店铺首页无头装修经验规范

本规范沉淀自 4 家跨类目真实 POP 店铺（覆盖对标标杆店复刻、无标杆自主策划、1920px 独立 PC 旗舰店、从未装修过的纯新店、子账号切主账号）双端上线验收的完整 7 步标准工作流与 24 项实战防坑细节。全程仅调用公网京麦/智铺与买家端页面接口，零内网依赖。

执行入口：
- 主入口：`python -B scripts/merchant.py decoration <pitfalls|plan|probe|prepare-assets|visual-qa|build-draft|publish|status> ...`
- 独立脚本入口：`python -B scripts/smartshop_decorate.py <子命令> ...`

---

## 一、7 步标准工作流（严禁跳步简化）

### 第 1 步：双模式路由与按端对位抓标杆（卡点 #5、#6）
- **双模式**：
  - **对标标杆店复刻**（`benchmark-replica`）：商家提供参考标杆店链接、商品链接或店铺 ID。
  - **无标杆全店自主设计**（`autonomous-design`）：商家未给标杆时，结合本店类目与在售矩阵自主企划 6–8 层转化动线（首焦主视觉轮播 → 品牌背书/权益四宫格 → 镇店爆款海报 → 卖点双列卡 → 场景横幅 → 爆品矩阵宫格 → 底部热销推荐动态货架）。
- **按端对位抓取铁律**：
  - 标杆大店的 PC 端与手机端往往不是同一套装修模板。
  - **装目标店手机端时**：无论商家给的是标杆 PC 链接（`mall.jd.com/index-<id>.html`）、M 站链接还是某个商品链接（`item.jd.com/<sku>.html`），都必须先提取标杆 `shopId`，**强制抓标杆真实手机 M 站**，严禁拿标杆 PC 页硬套手机端！
  - **M 站同源两步免登录预热 + 双层滚动**：直访 M 站店铺首页会被重定向至下载 App 引导页。必须在同一 iPhone 上下文中先访问同源根路径 `https://shop.m.jd.com/?shopId=<标杆店号>` 预热等待 3 秒，再进入 `https://shop.m.jd.com/shop/home?shopId=<标杆店号>`；采集时同时逐步滚动 `window` 与内层 WebComponent 自定义标签 `taro-scroll-view-core`（注意是标签选择器，无前导点号），并剥离图片 `.avif` 后缀还原高清原图。
  - **仅在独立定制目标店 1920px PC 端时**，才抓取标杆 PC 页。

### 第 2 步：无头零抢占、切号安全落盘与权限自动分流（卡点 #1–#4、#7、#9）
- **后台无头零焦点抢占**：除首次扫码登录或安全验证（走 `connection` 模块）外，智铺探测、装填、预览导出与发布**全程强制 `headless=True` + `--headless=new`**，严禁弹出可见浏览器窗口抢占用户电脑输入焦点。
- **切主账号优雅落盘 3 秒**：若商家刚在前台浏览器从子账号切到主账号，前台进程仍占着 Profile 锁；直接 `taskkill /F` 强杀会丢失内存中尚未落盘的主账号登录态。必须按目标 `--user-data-dir` 精确匹配主进程（绝不误关用户其他浏览器），发送 `CloseMainWindow`（`WM_CLOSE`）优雅关闭并等待 **3 秒**刷盘后再转无头拉起。
- **子账号 `noOperateAuth` 即时拦截**：子账号能进京麦工作台但可能无智铺写权限；一旦智铺页 URL 含 `noOperateAuth`，立即停下并提示商家切换主账号或给子账号开通智铺权限。
- **列表页防骨架屏假空表**：真实京麦智铺列表入口为 `https://shop.jd.com/jdm/smartshop/list?platform=m&tab=home`（PC 为 `platform=pc`）。异步加载较慢，禁止固定 sleep 6 秒后盲读；必须显式轮询等待骨架屏消失且表格行、`新建页面` 按钮与 `.jd-switch`/`.ant-switch`/`[role="switch"]` 真实挂载可见。
- **`hideTabPlatform` 独立 PC 权限自动分流**：通过 `page.on("response")` XHR 拦截列表页 `FuseDecoratePageService.indexPageData` 接口响应并解析 `data.data.hideTabPlatform`：
  - `hideTabPlatform == true`（无独立 PC 白名单）：**不追问用户、不要求开白**，默认走「手机端装修 + 同步发布至 PC 端」。
  - `hideTabPlatform == false`（有独立 PC 权限）：**主动询问商家**本次仅装修手机端并同步 PC，还是双端（手机端 + 1920px 独立 PC 端）分别独立定制。

### 第 3 步：100% 在售有货 SKU 与 `/imgzone/` 无水印原图铁律（卡点 #10、#11）
- **真实可售商品门禁**：所有上首页的商品 100% 绑定上架在售（状态 `103`）且实时库存 `> 0` 的真实 SKU，严禁绑定下架/无货商品或脱离原图凭空捏造在售商品。
- **禁喂水印缩略图**：京东前台 `/n0/`、`/n1/`..`/n12/` 图片带有半透明平台水印，直接喂给生图模型会把水印画进海报。所有商品参考图必须统一转换为 `https://img10.360buyimg.com/imgzone/jfs/...` 无水印原图并剥离 `.avif`，同时锁定世界冠军/代言人形象、屏幕丝印、品牌标等核心背书资产作为必传参考图。

### 第 4 步：分级生图通道 + HTML 切片热区直出 + 上传前逐张 Visual QA（卡点 #12–#14）
- **生图通道优先级（并发硬上限 ≤ 6 防 503）**：
  1. **第一优先：宿主内置参考图生图能力**（黑灯侧 ¥0、免配 Key，并发控制在 6 路以内防 503，必须支持传入本地无水印原图参考）。
  2. **通用版兜底**：宿主无内置参考生图时，走既有 LTS4AI 实时人民币核价与 `confirm-image-fee` 确认通道。
  3. **采销版兼容**：识别 `intranet` 覆盖协议（`--intranet-override` 或 `HEIDENG_DECORATION_CHANNEL=intranet`），在内网通道自动抑制外部人民币核价弹窗。
- **HTML 高精度合成与像素级热区直出**：
  - 首焦海报与场景横幅由参考图生图产出；多商品宫格、品牌权益卡按**手机端 `1125px` 宽**或**独立 PC 端 `1920px` 宽**编写 HTML 在无头浏览器 1:1 渲染合成，并用 DOM `getBoundingClientRect()` 直接导出每张卡片的像素级热区坐标与 SKU 跳转链接。
  - **尺寸与体积硬红线**：单张切片高度 **`≤ 1850px`**（智铺超 1900px 易拒传或降质）、文件体积 **`< 1.9MB`**；HTML 图片容器宽高比必须与生图原图严格一致（误差 `≤ 3%`），杜绝 `object-fit` 裁掉底部中英文副标题。
- **上传前强制逐张读图质检（Visual QA）**：每张切片入图库前必须逐张审图并通过 `decoration visual-qa` 登记四项必检结论（无平台水印、无商品/代言人变形乱码、无容器比例裁字、无卖点单字孤行折行）；未 100% 通过前代码级拒绝装填上传。

### 第 5 步：安全新建未发布草稿 + 24 项 DOM 防坑装填 + Reload 落库核验（卡点 #15–#24）
- **安全草稿原则**：一律点击「新建页面」创建独立「未发布」草稿，**绝不直接覆盖现役线上已发布首页**；草稿名称自动清洗特殊符号（如 `｜`、`|`、`/`、`：`）并控制在 `≤20` 字，避免 `ShopProjectService.createProject` 返回格式报错。若页面已跳转登录墙（`passport.jd.com` / `passport.shop.jd.com`）须立即中止并提示商家重登。
- **装填后单层保存与强制 Reload 核验**：智铺无全局保存按钮，每层配置完成后必须点面板底部 `.cd-btn-ok.J_btnOK` 即时保存；若草稿默认携带未使用的“会员内购会 / 白条免息”系统占位开关且商家未要求开启，可在抽屉或页面设置中关闭清理；全部楼层保存无报错后强制执行 `page.reload()` 并回读 `window._ModuleBarV2.state.floorDatas.floors`（及 `.J_layoutModule dd[data-module-floorid]`），确认服务端 100% 持久化落库且动态货架紧贴末层视觉模块正下方。

### 第 6 步：官方真机预览（子 iframe 去虚拟占位）与扫码人工确认门禁（卡点 #20）
- 打开智铺官方真机预览，进入 `src` 含 `preview/m` 的手机模拟器子 `iframe`，**自动跳过顶部虚拟 `.png` 平台补贴/营销占位图**并滚动内层容器直接对齐第一张真实 `.jpg`/`.webp`/`.avif` 装修楼层导出逐屏预览图，同时导出**京东 App 扫码预览二维码**与**未发布草稿列表截图**，写入 `preview-gate.json` 并停等商家本人确认；未经商家明确确认严禁发布。

### 第 7 步：三连击无头发布、纯新店双发同步 PC 闭环与买家双端终验（卡点 #8、#9）
- **发布与同步开关二次确认弹窗**：编辑器发布执行顶部 `div.J_publishShop` 悬停展开（展开后切勿再次点击导致菜单折回）→ 下拉精确点击 `a.J_atOnce`「立即发布」→ 确认弹窗 `.J_btnOK` 三连击，发布后**必须回访列表页校验草稿状态已由「未发布」变为「已发布」**；列表页切换 `.jd-switch`「同步发布至 PC 端」后同样自动点击二次确认弹窗 `确定`。
- **纯新店「同步发布至 PC 端」三步解锁闭环**：从未发布过首页的纯新店，列表页「同步发布至 PC 端」开关初始处于 `disabled` 灰显锁死态，且首次发布后仅打开开关**不会**自动把页面推到 PC 端。必须执行：
  1. **首次发布**（解锁列表页同步开关）；
  2. 回列表页等待表格与开关挂载，**开启「同步发布至 PC 端」开关**；
  3. **自动重新进入该草稿编辑器执行第二次发布**，立即触发推送到 PC 端！
- **独立 PC 旗舰店防反冲保护**：已有独立 1920px PC 装修页的店铺，在单独发布手机端时**强制保持「同步发布至 PC 端」开关关闭**，严防手机端窄版覆盖独立 PC 宽屏页。
- **匿名买家双端终验**：发布完成后使用全新匿名无头上下文实测买家端手机 M 站与 PC 店铺首页并截图留档。

---

## 二、24 项实战技术卡点与 DOM 选择器速查表

| 编号 | 环节 | 实战故障现象 | 内置防坑规则与精确选择器 |
|---|---|---|---|
| #1 | 会话锁 | 前台浏览器占锁导致无头启动失败 | 按 `--user-data-dir` 精确匹配目标目录主进程（排除 `--type=` 子进程） |
| #2 | 切号刷盘 | 强杀进程丢失刚切主账号的内存态 Cookie | 严禁 `taskkill /F`，调 `CloseMainWindow`（`WM_CLOSE`）等待 3 秒落盘 |
| #3 | 焦点保护 | 有头浏览器弹窗置顶打断用户办公 | 全链路强制 `headless=True` + `--headless=new` 后台静默运行 |
| #4 | 子账号权限 | 子账号可进京麦但进智铺跳无权限页 | 检测 URL 含 `noOperateAuth` 立即阻断并提示切主账号或赋权 |
| #5 | M 站防跳 | 直访 M 站店铺首页跳下载 App 引导页 | 同 iPhone 上下文先访同源 `shop.m.jd.com/?shopId=<id>` 预热 3s 再进 `/shop/home?shopId=<id>` |
| #6 | 双层滚动 | 标杆 PC/M 不同步且仅滚 `window` 漏懒加载 | 装手机必抓 M 站；同时滚 `window` 与自定义标签 `taro-scroll-view-core`（无前导点）并去 `.avif` |
| #7 | PC 分流 | 盲问用户开白或漏装独立 PC 旗舰页 | `page.on("response")` 拦截 `FuseDecoratePageService.indexPageData` 解析 `data.data.hideTabPlatform` |
| #8 | 同步开关 | 纯新店同步开关灰显且单开不推 PC；独立 PC 被覆盖 | 新店执行「首发解锁→开 `.jd-switch` 并点弹窗确定→重进二次发布」；独立 PC 页强制关同步 |
| #9 | 列表骨架屏 | `/jdm/smartshop/list` 等 6s 仍停在骨架屏读回空表 | 轮询等待骨架屏消失且表格行、新建按钮与 `.jd-switch`/`.ant-switch` 可见 |
| #10 | 平台水印 | `/n0/`、`/n1/` 带半透明京东水印被画进海报 | 强制改写为 `https://img10.360buyimg.com/imgzone/jfs/...` 无水印原图 |
| #11 | 资产失真 | 纯文生图丢世界冠军代言人/丝印或捏造无货品 | 仅选 `103` 在售且库存 `>0` SKU，原图与代言人/丝印必作参考图直传 |
| #12 | 并发与计费 | >6 路并发偶发 503；内外网核价通道错配 | 并发硬限 `≤6`；宿主内置参考生图优先（¥0）→ LTS4AI 核价 / `intranet` 免弹框 |
| #13 | 图库上限 | 单图超 1900px 高或超 2MB 拒传或被压缩发糊 | 手机锁 `1125px` 宽、PC 锁 `1920px` 宽，高 `≤1850px`、体积 `<1.9MB` |
| #14 | 容器裁字 | 容器宽高比与生图不符致 `object-fit` 裁底字及孤字 | 容器比例误差 `≤3%`，入图库前逐张读图过四项 Visual QA 门禁 |
| #15 | 新手遮罩 | 纯新店首进弹出全屏新手引导拦截所有点击 30s | 进编辑器及开抽屉前点击跳过并移除 `.J_editorGuideOverlay` 节点 |
| #16 | 抽屉伪可见 | 右侧 `.J_layoutModule` 右移滑出视口但 `display:block` | 按 `left < innerWidth - 40` 判开；点 `.cd-icons-quiNav` 打开，操作 `dd[data-module-floorid]` 内 `i[data-type="set"\|"remove"]` |
| #17 | 模块库与单层保存 | 左侧 2512px 模块库掉出 960 视口；无全局保存按钮；纯新店草稿自带 4 个空占位模块 | 装填前自动清理纯新店默认 4 个可删占位模块；定位 `.J_dragItem[data-tpl-id]`（热区 `349378`/轮播 `392367`/智能商品 `349500`）滚入 `120..820` 逆序拖入；取 `:visible.last` 面板，一键勾选下边距/左右边距/容器圆角全部“隐藏” `label`，每层点 `.cd-btn-ok.J_btnOK` 保存 |
| #18 | 图库与链接绑定 | 误点旧图、确认按钮超时、链接小工具误绑默认首行 | 传图前循环点 `._deleteImg` 清空 `.J_imgWap`；点 `.J_openImgCenter`（轮播增帧 `.J_addImgBtn`）用 `input.J_fileUpload` 上传，匹配可见 `.J_modalOverlay` 内 `.J_sourceList li` 及 `.J_sourceInfo[data-name]` 并优先点 `a.cd-btn-ok.J_sourceEnsureBtn`；在 `.cd-link-tool` 点 `label`“商品详情”页签，用 `input.J_searchInput` 搜 SKU 后严格定位含目标 SKU 的结果行再勾其内部 `input.cd-simulink-radio` 确定 |
| #19 | 0.3x 热区碰撞 | `.J_openHotedit` 延迟、`<32px` 被丢弃、四列窄距撞缩放手柄 | 3 次重试等 `.J_hotContainer` 可见；拖拽宽高兜底 `≥44px`；屏幕宽 `>64px` 的多列卡自动向内缩 `8px` 并断言 `.J_openUrlCenter` 递增 |
| #20 | 货架录入、删 SKU 与预览子帧 | 智能商品超 8 字截断、新建直弹商品组弹窗、删行二次确认、外层 `modular-preview` 误命中 `preview/m` | 标题 `≤7` 字，兼容“手动录入商品”直弹“新建商品组→添加商品”与 `.J_edit-item`，切“SKU ID录入”英文逗号拼接 SKU 后依次点 `.J_add-sku`→`.J_submit`→`.J_my-confirm-ok`；删单条 SKU 须确认非 `button` 的二次确认框并校验行计数下降再存组与存层；`reload` 读 `window._ModuleBarV2.state.floorDatas.floors`；点击 `.J_preview` 用 `expect_page` 捕获新标签并排除 `main_frame` 精确匹配 `/preview/m?` 子帧；顶部发布按钮 `div.J_publishShop` 须先 `hover()` 再点击展开 `立即发布` |
| #21 | PC 居中模态面板 | 独立 PC 1920 编辑器配置为居中弹窗而非右侧栏 | 在 `.J_layoutModule dd` 点 `i[data-type="set"]` 唤出 `.cd-module-form-wrap.show`（或 `.J_modalOverlay.show`） |
| #22 | PC file 原位换图 | PC 店招/热区剩 1 张图禁删，误当按钮点会失败 | 店招先切“热区”页签；剩 1 张图时 hover 图片直接对 `.J_imgHandle` 内 `input[type="file"][data-action="_replaseImg"]` 调 `set_input_files` 原位换图 |
| #23 | PC 导航拾色器 | `.canvas-color-picker.popup` 用 `fill` 无效且遮挡保存按钮 | 用 `HTMLInputElement.prototype` 原生 `value` setter 写色值、派发 `input`/`change` 并隐藏 `.canvas-color-picker.popup` |
| #24 | PC 1920 白缝 | PC 全屏轮播默认非 1920 宽且默认留 10px 底部白缝 | 轮播与导航栏统一强制宽度 `1920`、`marginBottom = 0` |

---

## 三、发布后巡检清零与全店装修分拉升标准清单

首页精选发布上线后，建议同步核查智铺顶部巡检预警与全店装修分常见失分项（具体分类命名、单店热销选品组合与视觉风格由宿主按商家类目自主设计，不写死为固定模板，仅遵守以下通用平台规格与防坑机制）：

1. **店内分类与商品列表批量绑定（清零空分类预警）**：
   - 分类名称避免特殊符号；商品列表默认每页仅 10 条，批量设置店内分类须按**每批不超过 10 条**分批勾选并断言“已选条数”后再提交，防止翻页丢选或漏绑。
   - 新增店内分类并绑定在售商品后，重新发布“商品列表/分类页”（同样适用 `div.J_publishShop` 先 `hover()` 再点击三连击发布）；因平台索引存在短暂延迟，若首次重发后仍残留新增分类的空分类预警，间隔片刻复发一次分类页即可清零。
2. **智能商品双列排版规格**：
   - 移动端双列智能商品货架推荐保持**偶数个在售 SKU**，避免末行出现单张孤卡影响转化观感。
3. **商详店招卡片、搜索店铺 Banner 与搜索推荐词**：
   - 在智铺补齐商详页智能热销卡片、搜索店铺入口 Banner 与店铺搜索推荐词，可同步拉升全店装修分。
   - 搜索店铺 Banner 遵循 **`960×390` 像素规范**，并在右侧为平台系统店铺文案/渐变蒙层预留安全区，避免核心卖点字或主体被遮挡。
   - 录入店铺搜索推荐词时，**末行输入完成后须先失焦（`blur`）等待自动关联商品数回显**后再提交保存，避免末行漏存或关联数为 0。

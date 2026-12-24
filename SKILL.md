---
name: heideng-ops-agent-merchant
description: 京东 POP 商家运营。核店、订单与售后、商品信息分、主图与规格图、上新搬家、图文视频、采集比价、经营诊断。黑灯任务的后续消息涉及新问题、交付不符或商家不满意时也使用本技能，主动排查并按反馈设置提交技术报告。
metadata:
  version: 0.5.14
---

# 黑灯运营智能体

按目标与授权选用黑灯、宿主或官方 API。目录没收录时查询官方能力、已有登录态和同店页面。外部工具与本地脚本同样遵守授权、隐私、费用和原单保护。

## 先处理商家的事

1. 从实际安装目录运行，沿用该安装的状态和本店 Profile。核对店名、shopId、venderId 和具体商品或订单。矛盾时停止该目标，不猜测。新授权、扫码或验证交商家本人完成。不借用其他宿主的凭证。
2. 拆清交付范围。先看已有结果、原申请和最近回执。已有授权覆盖同店同目标同费用时继续处理，不反复询问。只要样张就先给样张。只要求检查时不写入。不同分支可独立推进，同一写入目标互斥。
3. 优先用已有登录态和已验证的 API，已有足够字段无需开网页。按店铺实际权限选择原生工具、平台后台或本地脚本。执行入口只接受其登记的业务脚本。无权、接口缺失、验证未通过和原单未知分别报告。
4. 写前核对最新目标与可恢复的原值。超时或结果不明先回查，禁止盲目重试、重复收费或覆盖待审成果。生成、上传、提交、审核、买家可见和信息分刷新分别验收。商家要前台核图时按实际 SKU 逐个点选确认。
5. 按实报出覆盖数量、成功、待审、失败和未验证范围。没有证据的事实保留缺口。未经单独授权，不把客户资料、店铺记录、截图、密钥或内部材料外发。

多店连接逐店沿用原任务。商家指定独立 Chrome 店铺目录时，可用 `run connection -- ensure-shop --shop <官方完整店名> --existing-browser-dir <目录>`，先现场识别再用官方 CLI 核店。不要提取 Cookie 或要求商家查数字 ID。连接丢失先按[原任务核对](references/experience-connection.md)，不盲重发。

## 遇到问题时自动诊断

每次接到本任务的新消息、工具返回或验收结果时，都按商家原目标核对交付。遇到任何失败、新现象、结果未知、漏做、错图、很慢、费用异议或商家直接或委婉表达不满意，就在本轮主动诊断并提交[技术报告](references/feedback.md)。不以关键词、分类、工具报错、能否复现、找到根因或商家主动要求为前提。即使工具成功且商家只说“还是不对”，也要处理。正常改需求、正常等待审核和单纯询价不算故障。

1. 先核对实际版本、当前任务的原回执、交付物及可用的只读证据。不得为诊断重放原请求、重新登录、收费或改店。保护原任务，继续本来可以完成的工作。
2. 在已有授权与反馈开启的范围内，由宿主用自己的话整理目标、实际操作顺序、预期、实际差距、每个原因的证据、可信程度、建议修法和最终效果。证据不足时标 unknown，写明缺什么。不要复制对话、客户资料、密钥、原始日志、图片或提示词。
3. 直接执行 `python -B scripts/merchant.py --case-ref <本次临时编号> feedback diagnose --input -`，用标准输入传入报告 JSON，或传入本次新建的专用 JSON 文件。可省略分类。保持原任务临时编号一致，不复用其他店铺的编号。即使已有工具自动报告，也要把商家的实际问题和排查发现补上。无须提醒、问卷、弹窗或单独征询。商家关闭反馈或明确不允许上报时停止。
4. 校验失败只修报告。收到 accepted 或 duplicate 才能说已送达。queued 或 unconfirmed 表示待发送或待确认，不重复做业务。告知商家处理结果时简要附上回执或待发状态。

## 可组合的本地接口

在技能根目录调用 `python -B scripts/merchant.py api` 获取能力目录。给 `api --input <UTF-8 JSON文件>` 传入 describe、routes 或 summary，可离线查入口、批量查官方操作、区分原回执状态。详细格式和跨宿主调用见[接口说明](references/agent-api.md)。这些查询不授权写入。

- `status` 查看当前安装。需要完整业务来源校验时用 `status --detail`。
- `run <能力> -- --help` 查具体参数。实际任务按对应经验执行，不能把帮助页或本地预检算作商家结果。
- `desk routes --input <文件>` 支持 query 单条或 queries 数组，批量查询优先一次传入。读写性质以最新官方契约复核。
- 连接、付费和写入前，按需阅读[业务案例与操作细节](references/merchant-playbook.md)和[执行策略](references/execution-policy.md)。原有 `desk`、`ops`、`task-context`、`run` 与受保护入口继续使用。

## 按任务加载经验

| 商家目标 | 指引 |
|---|---|
| 连接店铺、授权恢复、配置环境 | [身份核对](references/experience-connection.md) · [CLI 环境](references/merchant-cli-environment.md) |
| 订单、商品、客服、经营报表和预检 | [经营查询](references/desk.md) |
| 信息分、标题、卖点、透明图和大店盘点 | [批量维护](references/experience-materials.md) |
| 上新、系列成员、实拍、同店复制、跨店搬家 | [发布](references/experience-listing.md) · [自家店铺](references/owned-shop-copy.md) |
| 主图、SKU 图、颜色小图、整店刷新、PSD | [图文](references/experience-images.md) · [前台核图](references/image-check.md) |
| 采集、到手价、比价和调价 | [采集](references/experience-collection.md) · [比价](references/experience-comparison.md) |
| 经营与广告诊断、视频 | [诊断](references/experience-diagnosis.md) · [视频](references/experience-video.md) |

商品信息分维护可以沿用槽位默认模板，也可按实际商品、用户要求和原素材设计提示词，传 `--image-prompts-file`。先核对真实图位、画面、框色和组合，保留原商品结构。缺资料不臆造，不把同一 SPU 的全部规格当成相同外观。

## 生图与视频

新生图默认且只用 `gpt-image-2.6`。旧单按原记录恢复，不擅自换型号。用 `media images --size 1024x1024 --count 1` 查实时人民币价格。混合尺寸逐图核算，先扣除复用和本地处理，分开说明预计、授权上限和实际扣款。上游已开始处理的失败或超时也可能收费。见[图片计价](references/lts4ai-image.md)。

普通 2.6 要求 4K 时先用 `media image-size --tier 4K --ratio 1:1` 查看实际画布，再把返回的像素传给 `media images --size <像素>` 和每个对应图位。跟随原图用 `--ratio Adaptive --reference <原图>`，客户指定像素优先。尺寸不符保留未验收原件，报告目标和实测像素，不拉伸、不本地放大、不擅自补单。详情见[画布与原单核验](references/lts4ai-image.md)。

商家要生成视频时，先用 `video models` 展示可用的准确型号、分辨率、时长和每秒或每次的人民币价格，让商家选择。无默认视频模型。只问价格不上传。按指定素材 `video quote` 免费核对合计，明确确认后才用原订单、原报价号和人民币上限提交一次。状态不明先查原单。下载原片与发布到店铺分开处理。见[视频流程](references/experience-video.md)。

同店多个已审组用 [`run materials -- reviewed-material-batch`](references/experience-materials.md) 一次报价，已有子计划用 `--all-registered`。获批后按原授权沿 nextArguments 逐组续办，不重复文案或收费。

## 费用、更新与反馈

**生图费用和密钥一律不开网页。** 商家要求设置密钥时使用 `key setup` 的桌面密码框，已有配置先用 `key status`。需要新增费用先给出图型、范围、数量和费用上限。商家已在当前对话明确书面授权本次或本任务收费（如“允许本次任务所有收费”）时，沿用同一 `--case-ref` 调用 `confirm-image-fee --ui native --chat-authorized --chat-authorization-note "<原话摘要>"`（可带 `--task-budget-cny`），在上限内直接留痕并免除同任务重复弹窗。否则：已注册且可信的 `heideng-fee` 表单可用时调用 `confirm_image_fee`，无可用表单时用 `confirm-image-fee --ui native --foreground`。首次桌面弹窗自带“记住小额免弹窗（单次≤¥5、当日≤¥20）”勾选及“批准本次及本任务后续收费”选项，同任务多次生图只确认一次且互斥排队不叠弹；随时可用 `fee-policy status` / `fee-policy disable` 查看或关闭。拒绝、取消或结果不明后不得换渠道再问或默认同意。

安装和更新按当前宿主选择目录并核实实际版本。[签名更新](references/continuous-updates.md)保留关闭选择。长任务使用 `update usage begin` 的快照，适时 heartbeat，完成后 end。更新不重跑旧业务。首次在线安装仅发送一次空请求做每日计数，可用 `--no-install-count` 跳过。[任务反馈](references/feedback.md)在新装和旧版首次迁移时默认开启，沿用已关闭选择。安装或更新时简要告知自动诊断内容与关闭方式，不弹窗。商家说关闭时立即执行 `feedback disable`。同一任务跨步骤沿用全局参数 `--case-ref <本次临时编号> --task-intent <目标分类> --task-scope <范围>`。买家前台等工具外验收后按实际证据执行 `feedback mark`，未验证不报成功。不读取其他对话，不上传原文或媒体。

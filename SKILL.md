---
name: heideng-ops-agent-merchant
description: 京东 POP 商家运营。核店、订单与售后、商品信息分、主图与规格图、上新搬家、图文视频、采集比价、经营诊断。提供本地工具、接口目录、业务经验与验收规则，供当前 Agent 按需组合。
metadata:
  version: 0.5.6
---

# 黑灯运营智能体

理解商家的目标、授权和交付标准，按任务选用黑灯、宿主原生能力、官方 API 或已授权的其他工具。目录是发现入口。未命中时查询最新官方能力、现有登录态和同店页面，不能仅因目录没有登记就断定做不到。外部工具与本地脚本同样遵守授权、隐私、费用和原单保护。

## 先处理商家的事

1. 从实际安装目录运行，沿用该安装的状态和本店 Profile。核对店名、shopId、venderId 和具体商品或订单。矛盾时停止该目标，不猜测。新授权、扫码或验证交商家本人完成。不借用其他宿主的凭证。
2. 拆清交付范围。先看已有结果、原申请和最近回执。已有授权覆盖同店同目标同费用时继续处理，不反复询问。只要样张就先给样张。只要求检查时不写入。不同分支可独立推进，同一写入目标互斥。
3. 优先用已有登录态和已验证的 API，已有足够字段无需开网页。按店铺实际权限选择原生工具、平台后台或本地脚本。执行入口只接受其登记的业务脚本。无权、接口缺失、验证未通过和原单未知分别报告。
4. 写前核对最新目标与可恢复的原值。超时或结果不明先回查，禁止盲目重试、重复收费或覆盖待审成果。生成、上传、提交、审核、买家可见和信息分刷新分别验收。商家要前台核图时按实际 SKU 逐个点选确认。
5. 按实报出覆盖数量、成功、待审、失败和未验证范围。没有证据的事实保留缺口。未经单独授权，不把客户资料、店铺记录、截图、密钥或内部材料外发。

多店连接逐店沿用原任务。商家指定独立 Chrome 店铺目录时，可用 `run connection -- ensure-shop --shop <官方完整店名> --existing-browser-dir <目录>`，先现场识别再用官方 CLI 核店。不要提取 Cookie 或要求商家查数字 ID。连接丢失先按[原任务核对](references/experience-connection.md)，不盲重发。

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

## 费用、更新与反馈

**生图费用和密钥一律不开网页。** 商家要求设置密钥时使用 `key setup` 的桌面密码框，已有配置先用 `key status`。需要新增费用先给出图型、范围、数量和费用上限。已注册且可信的 `heideng-fee` 表单可用时调用 `confirm_image_fee`，否则用 `confirm-image-fee --ui native`。拒绝、取消或结果不明后不得换渠道再问或默认同意。

安装和更新按当前宿主选择目录并核实实际版本。[签名更新](references/continuous-updates.md)保留关闭选择。长任务使用 `update usage begin` 的快照，适时 heartbeat，完成后 end。更新不重跑旧业务。首次在线安装仅发送一次空请求做每日计数，可用 `--no-install-count` 跳过。[任务反馈](references/feedback.md)在新装和旧版首次迁移时默认开启，沿用已关闭选择。安装或更新时简要告知发送分类、关闭方式，不弹窗。商家说关闭时立即执行 `feedback disable`。同一任务跨步骤沿用全局参数 `--case-ref <本次临时编号> --task-intent <目标分类> --task-scope <范围>`。买家前台等工具外验收后按实际证据执行 `feedback mark`，未验证不报成功。不读取其他对话，不上传原文或媒体。

发现可复现问题或商家要求反馈时，按[技术报告](references/feedback.md)整理需求、步骤、预期与实测、每条根因的证据和代码位置。在已有技术反馈授权范围内由宿主主动执行 `feedback report --area <分类> --input <本次报告.json> --send`，可一次提交多条发现。勿附聊天原文、凭据、客户资料、原始日志或媒体。只在收到 accepted 或 duplicate 后告知回执编号和发现条数。不需要商家转发截图，不补做原业务。

# 上新、实拍、链接复刻与矩阵

新对话交付对比图时读取样张回执里的 `comparison`。左图可来自目标链接的指定 SKU、复刻源商品或本任务指定的参考图；右图为对应哈希的样张。仅向商家展示已经核验归属的商品链接。旧样张缺少来源记录时，宿主可用 `recover-sample-comparison --package <父任务> --image-id <样张编号>` 核对已保存的商品回读与京东缩图字节，补一份本机回执。如仍无法匹配，先交付已接受原样并标明左图来源待核。商家主动提供对照图时，设计条目的 `comparisonPhoto` 可指向本任务登记的原素材。

## 商品能否在当前店发布

来源只给到上级时，传原编号和商品词共同核对。批量行也可传 `terms` 文字数组。只在同一父级下有唯一精确末级名称或明确别名匹配时继续。只能猜、多个候选或缺层级时列候选，不替商家选类目。

授权品牌和可选品牌按所属三级查询。总数与总页数都明确为零的首屏可没有 data。可选页面额外列出的“无品牌”不能充当授权，来源站品牌编号也不能直接套给目标店。分别报告 `templateOption`、`authorized`、`selectable`。授权或模板放行依据不全时核店内实际发品表单，先备草稿。缺少进价、真实定价、库存或商品事实就列缺口，不为通过填写占位值。

先看发品模板内所有 sale-prop 的 isStructure。全部明确为 false 时直接用普通销售属性，跳过结构化辅助查询。确需结构化时沿原发现流程，权限拒绝保留接口、时间和错误码，核验同店同类目可复用证据。辅助查询受限不等于商品提交被平台拒绝。

原申请和商品要分别核对。发品中断或结果未知时，先在原资料包运行 `run photo-listing -- reconcile --package <资料包>`，保留已有申请号与商品号。仅货号或标题相同不能证明本次成功，列表暂未查到也不能证明未创建。遇缺号、串单、待审、漏规格或回读不完整，保持待核，不能重发。已有明确拒绝时仍须按原任务回执核验。

“想上架抽纸”或“这个品牌在我店能用吗”都可直接交给宿主。沿用当前已核实店铺，从商品名称、用途、来源链接或原包装提取商品词和真实品牌。复用已有 Profile 与店铺配置，宿主执行 `run photo-listing -- eligibility --profile <当前 Profile> --store-config <本店配置> --term <商品词>`。有原商品类目或品牌编号时可以按编号核对，商家无需手找 ID。

京麦本地 Agent 也可以用已接入的本店官方只读工具取得经营类目树，再按真实商品用途匹配可选末级。优先复用同一次授权树，缺少根查询时按官方能力读取相关子级。查品牌时上溯到所属三级类目，使用本店已授权口径并核对返回范围。只读工具不可用、只取得部分数据、存在多个候选、本店缺经营范围，各自给出对应结论。仅看主营类目或搜不到某个词，不能代替完整核对。

向商家说明当前类目或建议调整目标类目时，先从平台类目树查出中文全称（含已核实的上级路径），再用中文说明。类目 ID 留作工具入参和回执索引。

需要扩类或品牌授权时，保留原商品草稿，把目标类目、品牌、缺口及材料来源交给当前店铺的京麦资质办理页面或宿主已接入的办理工具。平台已有品牌但本店缺授权、平台品牌入库、本店扩类可以涉及不同表单。材料以本店表单为准，可从商家同意使用的本地商标或授权文件整理。商家明确委托办理后，按实际权限和费用范围推进。已提交时记录原申请编号，审核结果未知时先查原单；审核通过后再查本店同类目下的实际可发状态。[京东商家学习中心：类目与品牌办理](https://mtt.m.jd.com/video/2469505003)

## 适用问题与事实

同一商家从自己管理的 A 店把现有商品照原样复制到 B 店，优先使用 [两店一件商品的复制与核对](owned-shop-copy.md)。该入口直接读取源店商品后台，保留商家 SKU 编码和不同款式的主图顺序，可独立于竞品采集、付费改图及矩阵扩款运行。

商品链接搬运、本地素材上新、实拍照片上架、同款矩阵或修图后重发。需要用户选定来源和权利、实际商品事实、目标店铺、类目参考、授权品牌/必填属性、完整销售规格与SKU价格库存、已有草稿/发布回执。

不要把一张图推断成全部规格，不借品牌填空，不在尚未上架的包里编造京东商品ID/链接。资料不足只问具体缺项，其他可行整理继续。

### 防平台水印红线（严禁抓取 `/n0/` 前缀入库）

搬家、复刻或局部批量上新脚本下载京东源商品图时，**严禁直接下载并上传带 `/n0/` 或 `/popWaterMark/` 路径段的京东图床地址**（`/n0/` 动态叠印红色平台水印，一旦上传进目标店图片空间即永久烧录进主图与详情图）。下载前必须将京东图床 URL 中的 `/n0/` 改写为无水印原图前缀 `/imgzone/` 或 `/image/`（并剥离 `.avif`）；批量上传前必须先对首款商品的本地下载原图与详情图比例做肉眼核验，确认无红水印且未误压为 1:1 方图后再继续整批上新。

## 判断与参考路径（可调整）

- 链接只采素材不上架，先用 [采集](experience-collection.md)，不得因素材齐全自动发布。
- 常见新商品：源资料/类目与品牌判断→真实SKU和图片→原本地包/预检→确认后的发布与回读。已有合格草稿可直接复用，不强制从采集重跑。
- 实拍：锁定真实商品外观/规格与风格参考用途，沿用 photo_listing 的包契约；图片需要修复才组合 [图文](experience-images.md)，事实不能由风格参考反向改写。
- 商家要参照有权使用的来源重制图片时，可用 hot_replica_preflight、apply、hot_replica_publish。宿主根据实际画面、SKU 差异和本次目标设计图位。`--analysis-file` 接收对真实图像的 drops 与 continuity {spec,pages}，page 索引对应剔除后保留页。自家店铺原样搬运直接保留源图组。
- 矩阵沿用原 matrix_listing 的差异方案与发布回执。同一店/商品/覆盖与费用已有批准，不要求每进一个模块再确认一次。

## 实拍与本店复刻的宿主操作

商家给的是本店 SPU 时，使用 `photo-listing init --shop <已核实目标> --source-spu <SPU> --package <任务包> --title <标题>`。工具从本店编辑详情提取有序 SPU 轮播、规格首图和详情，记录每张图片的来源、顺序及内容哈希。用 `.reference-cache/assets.json` 中的 `role`、`group` 和 `productPhoto` 识别各图。外部参考使用 `--reference <京东SKU链接> --photos <商家实拍>` 并运行 `reference`。外部参考仅供分析风格。无需参考的商家上新使用 `--no-reference`。

宿主查看实图、SKU 和已验证卖点，决定每张新图的用途。用 `refresh`、`set-facts`、`questions` 核对商品事实及目标类目要求；包装尺寸和毛重可读原商品或本店已有资料。确需实物测量时再请商家补相应数值。复刻同一商品时可沿用合格的 SKU 图和详情图。

商家说“第一张图”时，先核对其打开的 SKU 链接和选中的规格。对于本店复刻，`.reference-cache/assets.json` 的 `sourceSkus[源SKU编号]` 会列出该规格的候选首图 `firstImageCandidates`，包括后台规格图、对应销售属性组的轮播首图；无专属图时使用共享轮播候选。读 `entries` 可看后续轮播、用途、顺序和来源。实际打开消费者页面并核实选中规格后，可用 `record-first-view --package <包> --source-sku <编号> --url <SKU页> --product-photo <候选的productPhoto> --screenshot <首屏截图>` 保存证据。页面打不开时标明“后台候选，消费者页待核”。买家端显示顺序随商品、规格和页面而定。

在新采集的本店复刻包中，为 SKU 设计指定 `skuKey` 和原商品的 `sourceSkuId`，在 `firstImageReference` 填已比对的该原规格首图路径。通过 `photos` 选择所有能证明本图事实的实拍和同款图片，在 `identityChecks` 写可观察的身份核对要点。选择依据随商品改变，例如面料纹理与版型、印刷版本与装帧、部件组合与数量。单图已充分时可只用一张；遮挡、背面或搭配难辨时应选多角度。未能核对的细节先不作展示承诺。图位、背景、图数与文案由宿主按商品决定。

“先出一张我看看”走 `make-sample --package <原包> --image-id <图号> --image-prompts-file <设计>`。宿主挑用户指定的规格或有代表性的差异款，只为这一张报价。用返回的 `samplePackage` 走既有 `generate` 和 `review`，把回执 `sampleReview.comparison` 里的源图和样张并排交给商家。商家认可后用 `accept-sample --package <原包> --image-id <图号> --evidence <本次答复引用>`，在本规格的大货设计中填返回的 `reusePhoto`。后续报价只算还要做的图。看样过程独立保存，大货包的原计划、已发布状态和图片继续可用。

`make-plan --package <任务包> --image-prompts-file <设计.json>` 读取宿主设计。JSON 对象含 `styleObservations`（有参考时记录实际观察）和有序 `images`。每张有唯一 `id` 和 `role`（main、sku 或 detail）。要生成的图给 `prompt` 和 `photos`（包内 `sourcePhotos` 的子集），复用时给 `reusePhoto` 指向已有图片。SKU 图带 `skuKey`；详情图可带 `kind`、`skuKeys` 和 `exactVisibleText`。宿主对图片及可见文字的核对和设计由本次商品决定。工具按角色校验、保存来源与设计，将完整提示词原样交给模型。信息不全但商家只需独立主图打样时，可用 `--preview`。已上架仅修详情用 `--only detail`。

用 `image-quote.json` 优先走 WorkBuddy 会话费用卡片。缺少可信表单才用 `confirm-image-fee --ui native --foreground`，严禁网页。查到商家批准后把原费用回执传给 `generate --approval-file`。已有图片需重做时按报价传对应的 `--redo <图片id>`。已批准范围内继续使用剩余额度。

`accept-images` 默认记录宿主质检。商家确实审过当前预览时才用 `--reviewer merchant --evidence <商家答复引用>`。以 `verify` 的 `consumerLinks` 交付各规格商品链接；商品后台状态、消费者页面能否打开及是否有报价分别报告。

## 平台限制与工具例外

销售属性卡片/映射、类目必填字段、已授权品牌、图像分组和价格组件是当前接口契约，不是可选经验。商品目录没覆盖某新类目时，可读取官方参考并在任务目录做必要适配，不默认重造发布引擎。

重复发布保护沿用原 matrix.publish_guard/SUBMITTING，低层发品和复刻入口共享原语义。丢失响应先按原货号/申请单/回执查远端，不能换入口再发。已有商品编辑不等于可连带调整库存/价格；按实际操作范围和接口分开处理。

## 实际工具入口

- `run listing -- <jd_product_pipeline原参数>` 可复用已有类目规则与参考，`scripts/publish_local_draft.py` 处理已有草稿。旧表格导入器保留了现代装饰画模板，其他类目选择本商品的类目模板和实际销售维度；不能据该导入器的限制判断京东只支持两个维度。自家两店直接用 shop-copy。
- `run photo-listing -- ...` / `run matrix-listing -- ...`。
- `run link-replica -- --sku <真实源SKU> --draft-root <任务草稿> --store-config <实际店铺配置> --reference <当前类目参考> --decisions <真实预检> --confirm PUBLISH_TO_JD`。
- 新资料/分析/局部脚本放商家任务目录，不写入 mature 快照。官方目录外能力仍可按 [环境](merchant-cli-environment.md) 调用。

## 完成证据与来源

生图请求结果未知时，沿原任务包执行 `reconcile-images --package <原包> [--units <图号...>]`。只读结果列出每张图的原预占、关联回执和本地产物。供应商账单缺失时显示金额未知；看到 `LOCAL_RESULT` 后用原 `generate` 恢复本地产物。确实缺图时，向商家说明哪些旧请求仍可能计费，以及追加这些图的次数与金额上限。将返回的 `replacementQuote` 交给本地费用确认入口，商家同意后由宿主执行 `generate --package <原包> --replace-unknown <获批图号...> --approval-file <新批准文件>`。每个新尝试关联原预占，历史回执归档在任务包的 `.generation/attempts/`。若新尝试也结果未知，重新从原包对账。

分别交代已生成素材、平台校验、原 `productId` / `applyId`、审核状态和线上 SKU 回读。平台受理后报“草稿已提交”。同一申请回查到 `draftComputeStatus=2` 且违规数明确为 0 时，才报“线上已生效”。审核或合规结果缺失时保留待核状态。发给商家的商品链接使用实际打开且已核对规格的 `https://item.jd.com/<skuId>.html`，SPU 和 `productId` 留作后台索引。若来源链接自带合法时长（5–90 秒）的源主图视频（如采集到 `mainVideoId`），无论是单品发品还是多类目批量发品，默认应一并完成源主图视频下载、免费上传转码与逐 SKU 绑定回读（除非商家明确要求跳过或平台接口报错），禁止批量发品脚本只建图文而漏绑源视频；具体视频交付规则另按[视频交接](experience-video.md)处理。

来源 jingmai-hot-product-mover-skill 1.2.6 / 3ee08af；[销售属性](../mature/listing/references/structured-sale-attributes.md)、[SKU图绑定](../mature/listing/references/sku-image-group-binding.md)、[复刻经验](../mature/listing/references/jd-hot-replica-mode.md)。原历史店铺/固定日期案例只是已知条件，不能当本店数据。视频按商家选择的 LTS4AI 型号核价，不影响不需要AI视频的商品准备或已批准上新。

## 报价前核验能否按原规格上架

整套上新先填写当前商品的真实类目和媒体分类、各 SKU 的价格库存、属性和销售维度。宿主以 `facts.saleDimensions` 指定实际维度名称或 `sale-prop-…` 组件，`skus[].attributes` 按名称或组件编码记录逐项取值。结构化维度可逐项写 `templateValuesByAttr` 并用原 `apply-sale-templates` 组装，或使用已经核验的 `saleTemplateProps`。无销售维度商品可用一个 SKU 和空维度数组。主图同一销售属性组应复用同一组首图。

全套 `make-plan` 与发布沿用相同的商品构造和本地预检；资料或本地能力不足时先补齐，再报新增生图费用。独立打样、已有商品详情改图仍可单独交付。详情数量依本商品要说明的事实决定，可通过 `facts.requiredDetailTopics` 和逐图 `covers` 核查。平台有明确张数限制时保留相应依据。

## 本店销量靠前的 SKU 合成一条草稿

商家要从同一类目选热卖规格时，可用本店近 30 天订单数量按商品汇总，每个入选商品再取销量最高的 SKU。宿主从本店任务目录执行 `run --entry scripts/top_sku_aggregation.py listing -- collect --config <配置绝对路径>`，用商家自己的店铺 Profile 取数。已核对来源、价格和规格后，同入口的 `build` 生成本地对照表和确认清单；获准保存草稿后，`submit --config … --confirm <清单哈希>` 只存草稿，`verify` 回读草稿和 SKU。提交回执中断时先用 `reconcile`。本工具适用于支持颜色销售属性的类目；商家明确要每个 SKU 独立详情时，按原清单哈希执行 `configure-details --config <原配置> --confirm <清单哈希>`。宿主在本店专用工作台选择该已有草稿，保存各自电脑端和手机端描述并逐规格回读。回执未明先核原草稿。只存草稿的任务在核实后结束。配置、交付文件和适用条件见[聚合草稿](../mature/listing/references/top-sku-aggregation.md)。
### 已知商品的批量资格核对

在同一已核店铺内执行 `run photo-listing -- eligibility --store-config <配置> --profile <本店> --batch-json <清单.json>`。输入为 UTF-8 JSON，编号来自原商品或真实表单，示例全为合成数据。

```json
{"shopId":"81","venderId":"181","rows":[{"categoryId":41,"brandId":766},{"categoryId":42,"brandName":"合成牌","applicationId":"原申请号"}]}
```

已知实际末级编号时按编号校验可选性，按所属三级类目核对品牌。仅有关键词时再查经营树。原商品返回的类目可能已变为父级，出现 `category-not-leaf` 时请按用途核对实际末级，不能拿旧编号申请扩类。`category-not-selectable` 只表示当前不可选，缺号、漏页或调用异常均保留待核。仅在可选品牌列表出现不代表店铺已经授权。

`results` 与输入同序，已有申请只保留原单供后续回查。只传类目时不核品牌。`lookupRequests` 是本轮资格接口实际调用统计，不含核店和复核身份。重复项只在同一轮复用，写入前仍需重新核验。`batch-needs-evidence` 时按行处理缺项，不把整批当作已经可发。

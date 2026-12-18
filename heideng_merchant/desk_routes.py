"""Offline merchant intent lookup. A catalog hit never authorizes or executes a call."""
import re
import unicodedata


# Only public business labels and exact api_name values. No request paths are inferred.
# Rows 1–189: jdo-api-830/references/api-catalog.md. Later rows: named scenario guides.
_ROWS = """\
1|SKU绑定|POST.sp-product.v0.dist-sku-relationships
2|SKU解绑|DELETE.sp-product.v0.dist-sku-relationships.batch
3|copy-提交商品创建或整版编辑申请|POST.sp-product.v0.sevens
4|上传保存图片|POST.sp-product.v0.media-zones._zoneId.images
5|保存视频信息|POST.sp-product.v0.media-zones._zoneId.videos
6|修改区域限制模板|PUT.sp-product.v0.area-restriction-templates._templateId
7|关联尺码模板与商品|PATCH.sp-product.v0.size-templates._sizeTemplateId.size-template-products.batch
8|创建AB实验|POST.sp-product.v0.material-experiments
9|创建尺码模板|POST.sp-product.v0.size-templates
10|创建电子说明书|POST.sp-product.v0.digital-manuals
11|删除区域限制模板|DELETE.sp-product.v0.area-restriction-templates._templateId
12|删除区域限制模板上绑定的商品|DELETE.sp-product.v0.area-restriction-templates._templateId.products.batch
13|删除电子说明书|DELETE.sp-product.v0.digital-manuals.batch
14|删除解绑SKU素材信息|DELETE.sp-product.v0.sku-materials.batch
15|删除铺货关联关系|DELETE.sp-product.v0.dist-relationships.batch
16|删除限购策略|DELETE.sp-product.v0.limit-buy-strategies._id
17|发布区域限制模板|POST.sp-product.v0.area-restriction-templates
18|发布限购策略|POST.sp-product.v0.limit-buy-strategies
19|商品信息合规检测|POST.sp-product.v0.product-schemas.validations
20|店铺或商品批量绑定区域限制模板|POST.sp-product.v0.area-restriction-templates._templateId.products.batch
21|批量删除图片信息|DELETE.sp-product.v0.media-zones._zoneId.images.batch
22|批量删除视频信息|DELETE.sp-product.v0.media-zones._zoneId.videos.batch
23|批量把商品与限购策略解绑|DELETE.sp-product.v0.limit-buy-strategies._id.products.batch
24|批量绑定商品到限购策略|POST.sp-product.v0.limit-buy-strategies._id.products.batch
25|批量编辑SKU状态|PUT.sp-product.v0.sku-states.batch
26|批量编辑商品状态|PUT.sp-product.v0.product-states.batch
27|批量设置商品库存|PUT.sp-product.v0.sku-stocks.batch
28|批量设置商品预定|POST.sp-product.v0.sku-bookings.batch
29|提交商品创建或整版编辑申请|POST.sp-product.v0.product-applies
30|提交铺货关系|POST.sp-product.v0.dist-relationships
31|更新AB实验|PATCH.sp-product.v0.material-experiments._experimentId
32|更新尺码模板|PATCH.sp-product.v0.size-templates._sizeTemplateId
33|更新电子说明书|PATCH.sp-product.v0.digital-manuals._manualId
34|更新视频信息|PATCH.sp-product.v0.media-zones._zoneId.videos._videoId
35|更新铺货规则状态|PATCH.sp-product.v0.dist-rules._distRuleId
36|电子说明书绑定商品|PATCH.sp-product.v0.digital-manuals._manualId.digital-manual-products.batch
37|绑定SKU素材信息|POST.sp-product.v0.sku-materials.batch
38|SKU列表查询|GET.sp-product.v0.skus
39|SKU绑定关系查询|GET.sp-product.v0.dist-sku-relationships
40|商品信息健康分详情查询|GET.sp-product.v0.health-infos._healthInfoId
41|商品信息健康列表查询|GET.sp-product.v0.health-infos
42|商品列表查询|GET.sp-product.v0.products
43|商品通用灰度接口|GET.sp-product.v0.product-grays
44|商品通用选项接口|GET.sp-product.v0.product-options
45|批量查询商品预定|GET.sp-product.v0.sku-bookings
46|查询区域限制模板上绑定的商品列表|GET.sp-product.v0.area-restriction-templates._templateId.products
47|查询商品schema发品样例|GET.sp-product.v0.product-apply-demos
48|查询商品价格星级|GET.sp-product.v0.price-stars
49|查询商品建议价格|GET.sp-product.v0.suggested-prices
50|查询商品申请列表|GET.sp-product.v0.product-applies
51|查询商品违约单信息列表|GET.sp-product.v0.penalty-infos
52|查询商家下区域限制模板列表|GET.sp-product.v0.area-restriction-templates
53|查询商家协议状态|GET.sp-product.v0.dist-contract-statuses
54|查询商家货源状态列表|GET.sp-product.v0.dist-products._distProductId.vender-dist-statuses
55|查询图片空间图片列表|GET.sp-product.v0.media-zones._zoneId.images
56|查询媒体空间信息|GET.sp-product.v0.media-zones
57|查询实验详情信息|GET.sp-product.v0.material-experiments._experimentId
58|查询尺码模板列表|GET.sp-product.v0.size-templates
59|查询尺码模板属性列表|GET.sp-product.v0.size-template-schemas
60|查询标品关键属性列表|GET.sp-product.v0.spu-key-vals
61|查询标品属性|GET.sp-product.v0.spus._spuId.spu-attrs
62|查询申请单详情|GET.sp-product.v0.product-apply._applyId
63|查询电子说明书列表|GET.sp-product.v0.digital-manuals
64|查询电子说明书绑定的商品信息|GET.sp-product.v0.digital-manuals._manualId.digital-manual-products
65|查询空间分类信息|GET.sp-product.v0.media-zones._zoneId.categories
66|查询素材AB实验列表|GET.sp-product.v0.material-experiments
67|查询视频列表|GET.sp-product.v0.media-zones._zoneId.videos
68|查询货源信息详情|GET.sp-product.v0.dist-products._distProductId
69|查询铺货关系列表|GET.sp-product.v0.dist-relationships
70|查询铺货规则内容|GET.sp-product.v0.dist-rules
71|查询限购策略列表|GET.sp-product.v0.limit-buy-strategies
72|查询限购策略绑定的商品列表|GET.sp-product.v0.limit-buy-strategies._id.products
73|根据类目获取商品发布模板列表|GET.sp-product.v0.product-schemas
74|测试查询标品属性-复制测试|GET.sp-product.v1.sevens._pId.twoes
75|组件列表类目规则模版查询|GET.sp-product.v0.category-rule-templates._templateId.components
76|获取SKU实验规则信息|GET.sp-product.v0.material-experiment-rules
77|获取SKU素材|GET.sp-product.v0.sku-materials
78|获取上传视频地址|GET.sp-product.v0.media-zones._zoneId.upload-urls
79|获取区域限制模板详情|GET.sp-product.v0.area-restriction-templates._templateId
80|获取商品审核详情|GET.sp-product.v0.violating-products._productId
81|获取商品详情|GET.sp-product.v0.products._productId
82|获取尺码模板详情|GET.sp-product.v0.size-templates._sizeTemplateId
83|获取电子说明书详情|GET.sp-product.v0.digital-manuals._manualId
84|获取素材标签信息|GET.sp-product.v0.sku-material-tags
85|获取限购策略|GET.sp-product.v0.limit-buy-strategies._id
86|视频SKU关联关系|GET.sp-product.v0.media-zones._zoneId.video-sku-rels
87|违规商品查询|GET.sp-product.v0.violating-products
88|下运单前置校验|POST.sp-order.v0.waybills.validations
89|修改订单收货地址|PUT.sp-order.v0.orders._orderId.consignees
90|合单条件校验|POST.sp-order.v0.merge-delivery-groups
91|国补订单序列号上传|POST.sp-order.v0.orders._orderId.serial-codes
92|更新发货物流信息|PUT.sp-order.v0.orders._orderId.shipments
93|更新运单|PATCH.sp-order.v0.waybills._waybillCode
94|添加订单备注|PUT.sp-order.v0.orders._orderId.vender-remarks
95|获取运单号|POST.sp-order.v0.waybills
96|获取运单打印数据|POST.sp-order.v0.waybill-print-datas.batch
97|获取面单PDF或蓝牙打印指令|POST.sp-order.v0.waybill-print-commands.batch
98|订单拆分|POST.sp-order.v0.orders._orderId.child-orders
99|门店履约操作接口|POST.sp-order.v0.orders._orderId.fulfillment-stores
100|查询运单大头笔信息|GET.sp-order.v0.sorting-codes
101|物流轨迹查询|GET.sp-order.v0.waybill-traces
102|获取全量承运商|GET.sp-order.v0.carriers
103|获取打印模板列表|GET.sp-order.v0.print-templates
104|获取签约网点信息|GET.sp-order.v0.contract-carrier-outlets
105|订单列表查询|GET.sp-order.v0.crm-orders
106|订单详情查询|GET.sp-order.v0.crm-orders._orderId
107|ASN需求单删除|DELETE.sp-chain.v0.requirement-orders._requirementOrderId.asn-requirements._requirementAsnOrderId
108|入库预约单取消|PATCH.sp-chain.v0.inbound-appointments.batch
109|创建ASN采购单|POST.sp-chain.v0.purchase-orders._purchaseOrderId.asn-purchases
110|创建ASN需求单|POST.sp-chain.v0.requirement-orders._requirementOrderId.asn-requirements
111|创建入库预约单|POST.sp-chain.v0.inbound-appointments
112|创建采购单|POST.sp-chain.v0.purchase-orders
113|删除ASN采购单|DELETE.sp-chain.v0.purchase-orders._purchaseOrderId.asn-purchases._asnPurchaseId
114|提交采购序列号清单|POST.sp-chain.v0.purchase-orders._purchaseOrderId.serial-nos
115|效期批属性下发仓库|POST.sp-chain.v0.inbound-appointments._appointmentId.attributes
116|采购单回告|PATCH.sp-chain.v0.purchase-orders._purchaseOrderId
117|需求单回告|PATCH.sp-chain.v0.requirement-orders._requirementOrderId
118|查询ASN单需求单详情|GET.sp-chain.v0.asn-requirements._asnRequirementId
119|查询ASN单需求单详情v1|GET.sp-chain.v1.asn-requirements._asnRequirementId
120|查询ASN采购单列表|GET.sp-chain.v0.asn-purchases
121|查询ASN采购单详情|GET.sp-chain.v0.asn-purchases._asnPurchaseId
122|查询ASN采购单详情v1|GET.sp-chain.v1.asn-purchases._asnPurchaseId
123|查询ASN需求单列表|GET.sp-chain.v0.asn-requirements
124|查询中小件备件库售后退货列表|GET.sp-chain.v0.refund-orders
125|查询中小件备件库售后退货列表v1|GET.sp-chain.v1.refund-orders
126|查询中小件备件库售后退货详情|GET.sp-chain.v0.refund-orders._refundOrderId
127|查询中小件备件库售后退货详情v1|GET.sp-chain.v1.refund-orders._refundOrderId
128|查询中小件备件库运单列表|GET.sp-chain.v0.shipping-orders
129|查询中小件备件库运单列表v1|GET.sp-chain.v1.shipping-orders
130|查询中小件备件库运单详情|GET.sp-chain.v0.shipping-orders._packageId
131|查询中小件备件库运单详情v1|GET.sp-chain.v1.shipping-orders._packageId
132|查询主库退货单列表|GET.sp-chain.v0.return-orders
133|查询主库退货单列表v1|GET.sp-chain.v1.return-orders
134|查询主库退货单明细|GET.sp-chain.v0.return-orders._returnOrderId
135|查询主库退货单明细v1|GET.sp-chain.v1.return-orders._returnOrderId
136|查询主库退货单装箱明细|GET.sp-chain.v0.return-orders._returnOrderId.boxes
137|查询主库退货单装箱明细v1|GET.sp-chain.v1.return-orders._returnOrderId.boxes
138|查询入库预约单状态|GET.sp-chain.v0.inbound-appointments
139|查询大件备件库出库单列表|GET.sp-chain.v0.outbound-orders
140|查询大件备件库出库单明细|GET.sp-chain.v0.outbound-orders._outboundOrderNo
141|查询大件备件库出库单明细v1|GET.sp-chain.v1.outbound-orders._outboundOrderNo
142|查询大件备件库在库库存信息列表|GET.sp-chain.v0.large-instock-infos
143|查询采购单列表|GET.sp-chain.v0.purchase-orders
144|查询采购单列表v1|GET.sp-chain.v1.purchase-orders
145|查询采购单履约方式信息|GET.sp-chain.v0.purchase-orders._purchaseOrderId.fulfillment-purchases
146|查询采购单详情|GET.sp-chain.v0.purchase-orders._purchaseOrderId
147|查询采购单详情v1|GET.sp-chain.v1.purchase-orders._purchaseOrderId
148|查询需求单列表|GET.sp-chain.v0.requirement-orders
149|查询需求单列表v1|GET.sp-chain.v1.requirement-orders
150|查询需求单详情|GET.sp-chain.v0.requirement-orders._requirementOrderId
151|查询需求单详情v1|GET.sp-chain.v1.requirement-orders._requirementOrderId
152|获取需求订单履约信息|GET.sp-chain.v0.requirement-orders._requirementOrderId.fulfillment-requirements
153|保存服务单备注|POST.sp-aftercare.v0.afs-orders._afsOrderId.notes
154|售后服务单操作|PATCH.sp-aftercare.v0.afs-orders._afsOrderId
155|销退单原返（呼叫运力）|POST.sp-aftercare.v0.sales-return-orders._sroId.waybill-orders.batch
156|销退单确认收货/提报异常|PATCH.sp-aftercare.v0.sales-return-orders._salesReturnOrderId
157|销退单列表查询|GET.sp-aftercare.v0.sales-return-orders
158|发送京东客服消息|POST.sp-support.v0.dongdong-messages
159|发送客服通知|POST.sp-support.v0.dongdong-notices
160|查询会话下的聊天记录|GET.sp-support.v0.dongdong-sessions._sid.chat-logs
161|查询商家客服列表|GET.sp-support.v0.dongdong-waiters
162|查询客服绩效列表|GET.sp-support.v0.dongdong-waiter-performance
163|查询客服评价列表|GET.sp-support.v0.dongdong-waiter-evaluations
164|查询机器人评价明细|GET.sp-support.v0.chatbots._robotCode.evaluations
165|获取咚咚会话列表|GET.sp-support.v0.dongdong-sessions
166|获取咚咚会话详情|GET.sp-support.v0.dongdong-chat-details
167|获取聊天机器人绩效数据|GET.sp-support.v0.chatbot-performance._robotCode
168|上报活动信息|POST.sp-marketing.v0.marketingactivities
169|更新会员信息|PATCH.sp-marketing.v0.members._userid
170|XID和会员ID批量互转接口|GET.sp-marketing.v0.omids
171|查询会员体系列表|GET.sp-marketing.v0.member-systems
172|查询会员列表|GET.sp-marketing.v0.members
173|查询会员详情及统计数据列表|GET.sp-marketing.v0.member-agg-statistics
174|获取会员体系详情|GET.sp-marketing.v0.member-systems._memberSystemId
175|分页查询商家基本信息列表|GET.sp-seller.v0.venders
176|获取商家基本信息|GET.sp-seller.v0.venderinfo
177|获取商家经营品牌|GET.sp-seller.v0.vender-brands
178|获取商家经营类目|GET.sp-seller.v0.vender-categories
179|获取运费模版详情|GET.sp-seller.v0.shipping-templates._templateId
180|创建广告单元|POST.ads-bidding.v0.ads-groups
181|批量删除单元|DELETE.ads-bidding.v0.ads-groups.batch
182|批量添加单元|POST.ads-bidding.v0.ads-groups.batch
183|查询广告投放账户余额|GET.ads-billing.v0.ads-accounts.self.ads-balances
184|查询当前登录账号的广告投放账户信息|GET.ads-billing.v0.ads-accounts.self
185|自开电子发票蓝票上传|POST.sp-finance.v0.invoices
186|自营结算单确认|PATCH.sp-finance.v0.settlement-bills.batch
187|pin转xid|POST.open-auth.v0.auth-pins.validations
188|更新虚拟号|PATCH.open-security.v0.virtual-numbers._virtualNumber
189|查询虚拟号|GET.open-security.v0.virtual-numbers._virtualNumber
190|查询商品库存|GET.sp-product.v0.sku-stocks
191|已有商品原子更新申请|PATCH.sp-product.v0.product-applies._applyId
192|按状态和日期查普通订单列表|GET.sp-order.v0.orders
193|订单出库|POST.sp-order.v0.orders._orderId.shipments
"""


_SKILLS = {
    "product-status": (25, 26, 27, 28, 38, 42, 45, 81, 190),
    "product-manual": (10, 13, 33, 36, 63, 64, 83),
    "product-size": (7, 9, 32, 58, 59, 82),
    "product-price": (40, 41, 48, 51),
    "product-restrict": (6, 11, 12, 16, 17, 18, 20, 23, 24, 46, 52, 71, 72, 79, 85),
    "product-material": (4, 55, 56, 65, 67),
    "product-publish": (19, 29, 73),
    "product-update": (50, 62, 191),
    "order-manage": (89, 94, 98, 192),
    "order-ship": (92, 101, 102, 193),
    "aftercare-handle": range(153, 158),
    "support-data": (161, 162, 163, 164, 167),
    "support-service": (158, 159, 160, 165, 166),
    "marketing-member": range(168, 175),
    "seller-info": (176, 177, 178, 179),
}
_SKILL = {i: "jdo-" + name for name, ids in _SKILLS.items() for i in ids}


# Deliberately narrow. Ambiguous objects, platform-specific actions and supplier returns
# do not inherit the nearest object containing the same few characters.
_WORDS = {
    4: "上传图片 上传主图 上传素材图 图片上传 保存图片",
    5: "保存视频 视频信息保存",
    7: "关联尺码模板 绑定尺码模板",
    8: "创建素材AB实验 创建AB测试",
    14: "解绑素材 解绑SKU素材",
    15: "解除铺货 删除铺货关系",
    17: "设置区域限制 发布限售模板",
    18: "创建限购 设置限购 限购设置",
    19: "发品校验 商品合规检测 商品校验 发布前校验",
    21: "删除图片 批量删图 清理图片空间",
    22: "删除视频 批量删除视频",
    24: "绑定限购 绑定限购策略",
    25: "删除SKU 批量删除SKU",
    26: "上架 下架 上下架 商品上架 商品上下架 上架商品 下架商品 商品下架 批量上架 批量下架 批量上下架 计划上下架 定时上下架 删除商品 恢复商品 归档商品",
    27: "改库存 调库存 更新库存 改商品库存 批量改库存 修改库存 设置库存 批量更新库存 库存调整 改SKU库存",
    28: "设置预定 设置商品预定",
    29: "上新 发布 发品 新建商品 商品发布 发布商品 创建商品 整版编辑",
    30: "建立铺货关系",
    34: "修改视频信息",
    37: "绑定素材 绑定SKU素材 素材绑定",
    38: "SKU列表 规格列表 在架SKU 商品规格 SKU清单 查询SKU SKU价格 SKU状态",
    39: "分销SKU绑定关系",
    40: "健康分详情 信息分详情 扣分原因 提升项",
    41: "信息分 健康分 商品信息分 商品健康分 商品体检 低分商品 类目错挂 类目错放 属性不一致",
    42: "商品列表 在售商品 商品清单 在架商品 查询商品 商品状态 商品上架状态",
    45: "预定查询 商品预定 商品预订",
    48: "价格星级 价格星级查询 商品价格星级 价格竞争力",
    49: "建议价格 建议价",
    50: "申请列表 上架任务 上架历史 商品申请列表 历史上架任务",
    51: "违约单 商品违约单 违规记录",
    52: "区域限制模板 限售模板",
    53: "分销协议状态",
    54: "货源状态",
    55: "图片列表 素材图片 图片空间图片",
    56: "媒体空间 图片空间 素材空间 图片空间容量",
    58: "尺码模板 尺码模板列表",
    62: "申请单详情 申请单状态 上架记录 发品审核状态 商品申请详情",
    65: "图片空间分类 媒体空间分类",
    66: "素材实验 AB实验 AB测试",
    67: "视频列表 素材视频 主图视频列表",
    68: "货源详情",
    69: "铺货关系",
    70: "铺货规则",
    71: "限购 限购策略 限购列表",
    73: "发品模板 发布模板 商品模板 类目模板",
    77: "SKU素材 商品素材 素材查询 素材盘点",
    80: "商品审核详情",
    81: "商品详情 规格详情 商品信息 商品明细",
    84: "素材标签",
    86: "视频绑定关系 视频SKU关联 视频关联关系",
    87: "商品违规 违规商品 违规查询 待整改商品 商品违规查询 违规商品列表",
    88: "运单预检 下运单校验",
    89: "改地址 修改收货地址",
    90: "合单校验 合单条件 合并发货条件",
    92: "改运单号 修改物流信息 修改运单号",
    94: "商家备注 订单备注 修改订单备注",
    95: "申请运单号 申请单号 获取电子面单号",
    96: "打印数据 批量获取打印数据",
    97: "打印面单 面单打印 电子面单打印 打单 面单PDF 打印指令",
    98: "拆单 拆分订单",
    101: "物流轨迹 物流 运单轨迹 跟踪物流 物流跟踪 物流查询 快递轨迹 查物流轨迹",
    102: "承运商 快递公司 物流公司",
    103: "打印模板 面单模板 打印模板列表",
    104: "签约网点",
    105: "CRM订单 CRM订单列表",
    106: "CRM订单详情",
    153: "售后备注 服务单备注",
    154: "售后审核 审核售后 售后服务单审核 审核服务单",
    157: "供应商销退单 品牌直寄销退单 销退单",
    158: "发送客服消息 发送咚咚消息",
    159: "发送通知 客服通知",
    160: "历史聊天 聊天记录 咚咚聊天记录",
    161: "客服列表 客服人员",
    162: "客服绩效 响应时长 客服响应 客服响应时长 绩效列表 客服数据 客服绩效列表",
    163: "客服评价 客服评价列表 咚咚评价",
    164: "机器人评价",
    165: "会话列表 咚咚会话",
    166: "会话详情",
    167: "机器人绩效",
    168: "活动上报 上报活动 会员活动上报",
    171: "会员体系 会员体系列表",
    172: "会员列表",
    173: "会员统计 会员交易统计",
    176: "核店 店铺身份 店铺基本信息 店铺信息 商家信息",
    177: "品牌授权 授权品牌 经营品牌 品牌列表 可选品牌",
    178: "经营类目 类目授权 授权类目 类目树",
    179: "运费模板 运费模板详情",
    180: "新建广告单元 添加广告单元",
    181: "批量删除广告单元",
    182: "批量创建广告单元 批量添加广告单元",
    183: "广告余额 广告账户余额",
    184: "广告账户 广告账号 广告投放账户",
    190: "库存 库存查询 商品库存 SKU库存 分仓库存 现存量 在库量 库存明细 库存盘点",
    191: "修改标题 改标题 改长标题 改商品标题 改属性 修改商品属性 改类目 类目迁移 修改规格 改规格 改运费模板 改时效模板 修改商详 改价 商品改价 改商品价格 改SKU价格 调价 新增SKU 编辑商品",
    192: "订单 订单列表 订单查询 查询订单 交易概况 待发货订单 订单明细",
    193: "发货 订单发货 出库 订单出库 回传物流",
}


_FIELDS = {
    4: "zoneId zoneImageDTO",
    19: "scene schema productApplyDTO",
    25: "skuStatusList statusType",
    26: "productIdList statusType",
    27: "updateModel stockRfID putSkuStockList",
    28: "postSkuBookingList",
    29: "scene schema productApplyDTO",
    38: "scopeSet productIdList skuStatusList page pageSize",
    40: "healthInfoId",
    41: "page pageSize detectFactor scoreStart scoreEnd",
    42: "scopeSet productStatusList page pageSize",
    45: "skuBookingList",
    48: "skuIdList page pageSize",
    50: "scopeSet page pageSize",
    51: "page pageSize createdStartTime createdEndTime",
    55: "zoneId page pageSize",
    62: "applyId scene",
    65: "zoneId page pageSize",
    67: "zoneId videoType scopeSet page pageSize",
    73: "lastCategoryId scene",
    81: "productId scene",
    87: "page pageSize",
    101: "waybillCode",
    161: "page pageSize",
    162: "waiterList startTime endTime",
    163: "page pageSize startTime endTime",
    176: "scopeSet",
    177: "queryType categoryId page pageSize",
    178: "sceneType categoryIdList",
    179: "templateId",
    190: "skuIdList venderScene storeId",
    191: "applyId opType scene productInfo productApplyDTO patchOperationList",
    192: "orderStatus page pageSize startTime endTime sortBy sortOrder scopeSet",
    193: "orderId orderShipmentDTO",
}


_NOTES = {
    1: "仅指分销货源关系，不涉及视频、素材或普通 SKU 上下架。",
    2: "仅指解除分销货源关系，先核对供应方、目标店与原绑定。",
    3: "目录中的复制条目，仅核对名称，普通发品请另查商品创建申请。",
    4: "须核对素材授权和空间，上传结果仅证明素材保存。",
    19: "提交校验也属于写接口。仅核对末级类目、模板、场景和待校验资料。",
    25: "该场景说明中 POP 仅列删除。不能用它推断可独立启停 SKU。",
    26: "核对现有商品状态与目标动作，单批最多 10 个。商品状态码与变更动作码不同。",
    27: "单批最多 20 条。分清全量与增量，核仓或门店、库存快照及防重编号。",
    29: "核授权类目、品牌和已存在的申请。受理后须按原号查审核及商品状态。",
    30: "仅提交铺货关系，仍需核实货源、商品创建、审核和目标店状态。",
    38: "按商品逐页核对规格与归属，区分在架和历史规格。",
    40: "按原 SKU 核对商品、分数与提升项。",
    41: "类目错放用 cateAuditQuality，重要属性用 attrAuditQuality，按 SKU 查详情复核。",
    48: "同一批 SKU 复核星级，未返回的对象保留未知。",
    50: "按店铺和期间核对原申请，列表未命中不能直接重提。",
    51: "按违约单核时间、原因和生效状态，无记录不代表商品全面合规。",
    55: "按媒体空间查询图片，需核实空间读取权限。",
    62: "核原申请号、商品号和审核阶段，另查商品实际生效情况。",
    67: "核视频空间、审核与转码状态。还需独立核实 SKU 绑定。",
    73: "需实际末级类目及 POP 场景，模板仅供发品资料核对。",
    74: "目录标注为复制测试，仅核对名称。",
    77: "核对规格与素材类型，未取得回执的槽位留作未知。",
    78: "上传地址可能有时效和访问权限，不保存或展示原始地址。",
    81: "按目标商品号核对 POP 详情、标题、属性、规格及图位。",
    86: "核实原视频与每个 SKU 的对应关系。",
    87: "核商品、审核详情与整改状态，区分违规商品和历史违约单。",
    90: "只能核合单条件，实际合并和发货需独立回执。",
    95: "申请运单号有真实业务影响，先核对原单和签约网点。",
    96: "只生成打印数据，不证明已打印。",
    97: "仅取得面单文件或指令，还需设备回执才能确认打印。",
    101: "按已核订单的运单号查轨迹，缺节点不能推断丢件或虚假物流。",
    103: "仅获取模板清单，不能证明已打印面单。",
    105: "目录列出的 CRM 订单与普通订单列表分开核对。",
    106: "限目录中的 CRM 订单详情，须核普通订单适用性。",
    154: "核对服务单号、允许动作、原决定和授权，禁止以查状态代替审批。",
    162: "核授权客服清单及不超过 7 天的窗口，历史时长不能证明实时在线。",
    163: "限客服评价，不能替代商品评价或商品评价申诉。",
    168: "仅指服务商上报营销活动，不能据此认定能报名促销或发券。",
    176: "核已选档案的店铺号、名称、商家号及 POP 身份。",
    177: "使用三级类目区分已授权和可选品牌，不能代替品牌黑标。",
    178: "经营类目按层级查询，发品前必须查到真实末级。",
    179: "按已知模板号核详情，不能据此认定已改运费。",
    190: "核每个规格及仓号、门店和库存口径。仓号 0 不代表独立分仓。",
    191: "按原商品、末级类目及允许修改字段预核。需分别查询原申请和线上状态。",
    192: "按创建或修改时间查询，窗口不超过 30 天，逐页核同店、状态和金额口径。",
    193: "核待出库状态、承运商、包裹及运单。分批出库不能转回整单。",
}


def _note(i):
    if i in _NOTES:
        return _NOTES[i]
    if 107 <= i <= 152:
        return "仅适用于供应链或仓配身份，不能代替普通商家的订单、退款或退货统计。"
    if 155 <= i <= 157:
        return "按品牌直寄供应商销退单核对，不等同于 POP 买家退款。"
    if 158 <= i <= 167:
        return "核客服账号、授权范围和最少字段，禁止外传会话和买家资料。"
    if 180 <= i <= 184:
        return "区分广告单元、计划、账户及报表。核广告主权限、预算及影响范围。"
    if 185 <= i <= 189:
        return "涉及财务或受限身份信息，仅核目录，须另行确认适用主体和权限。"
    return "核对具体对象、店铺归属、当前资料及对应操作权限。"


def _key(query):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", query)).casefold()
    return re.sub(r"^(?:请)?(?:帮我)?(?:看一下|查一下|查下(?!架)|看看|查询|查看|查)?", "", text).rstrip("。？?")


def _index():
    catalog, words = {}, {}
    for row in _ROWS.splitlines():
        num, action, name = row.split("|")
        i = int(num)
        catalog[name] = (i, action)
        terms = _WORDS.get(i, "").split()
        if i not in (3, 74, 105, 106, 181, 182):
            terms.append(action)
        for term in terms:
            words.setdefault(_key(term), set()).add(name)
    return catalog, words


_CATALOG, _INDEX = _index()


def _describe(name):
    i, action = _CATALOG[name]
    method = name.split(".", 1)[0]
    write = method != "GET"
    return dict(action=action, method=method, apiName=name, skill=_SKILL.get(i, "jdo-api-830"),
                source="jdo-api-830" if i <= 189 else "scenario-guide",
                access="写" if write else "读", fields=_FIELDS.get(i, "").split(), conditions=_note(i),
                nextStep=("仅做本地预检。核具体授权、目标、费用与原单状态，结果不明禁止重发。" if write
                          else "先核当前接口契约与店铺授权，按最小范围查询并核回执。"))


def lookup(query: str) -> dict:
    """Return a static shortlist. Never infer a method, echo arbitrary input or issue a request."""
    if not isinstance(query, str) or not query.strip() or len(query) > 160:
        raise ValueError("请提供简短业务动作或带请求方法的完整接口名")
    query = query.strip()
    term = _key(query)
    if re.match(r"^(?:请)?(?:帮我)?(?:查|看)", query) and term in ("下架商品", "上架商品", "上架", "下架"):
        term = "商品状态"
    names = [query] if query in _CATALOG else sorted(_INDEX.get(term, ()))
    return dict(status="matched" if names else "unmatched", matches=[_describe(n) for n in names],
                readOnly=True, writeAllowed=False, executed=False,
                nextStep=("先用官方 info 核实时方法、路径、字段、权限与风险，再核业务条件。" if names
                          else "未找到精确候选。请查官方最新目录或同店后台，不能根据相似名称推断支持。"))


def lookup_many(queries):
    """One in-memory catalog pass. Preserve order, duplicates and unknowns."""
    if type(queries) is not list or not 1<=len(queries)<=500:
        raise ValueError("请提供一至五百个查询")
    rows=[lookup(q) for q in queries]
    return dict(status='checked',rows=rows,matched=sum(bool(r['matches']) for r in rows),
                readOnly=True,writeAllowed=False,executed=False)

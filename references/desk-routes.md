# 经营动作与官方接口核对

`desk routes` 仅在本地查业务动作和候选接口。无需登录、联网或提供店铺资料，输入只需一个 `query`。查到接口后还要核对当前权限、实测范围和平台回执。

```json
{"query":"查库存"}
```

```text
python -I -B scripts/merchant.py --state <本安装状态目录> desk routes --input <本地文件>
```

也可以用中文短语，例如“查客服绩效”“面单模板”“发品校验”，或写完整接口名，例如 `GET.sp-product.v0.sku-stocks`。接口名保留方法、版本和大小写，不根据路径片段推断。返回的 `matches` 按项列出业务动作、请求方法、完整名称、场景指引、读写类型、核对字段和下一步。字段含可选项和筛选项，空数组表示尚未整理该项字段。

## 判读边界

- 本地检索始终只读，`access` 描述候选业务接口。“发品校验”“合单条件”“申请单号”“打印面单”等都涉及非 GET 接口，查目录不会调用这些动作。打印模板、打印指令、实际打印、发货必须分别核验。
- “查库存”按 SKU 核仓库和门店，仓号 0 不代表有独立分仓。若要更新库存，先核对全量或增量及原防重编号。结果未知时回查原单。
- 普通商品上下架、已有商品字段更新、新建商品申请与独立 SKU 状态变更各有范围。商品申请受理后仍需核对原申请、审核及线上状态。
- 普通订单、CRM 订单、供应商销退单、仓配退货单分别查询。客服评价不代表商品评价。会员活动上报不代表活动报名，广告单元也不能代替推广计划、消耗或归因报表。
- 未匹配时缩短业务词或给出准确接口名，再核实同店官方说明和已有授权网页。禁止把未匹配直接登记为不支持。

## 口径和来源

以[官方 830 能力目录](https://mcp-open.jd.com/cli/skills/jdo-api-830/references/api-catalog.md)的 189 个精确名称为基线。其中包含供应链、受限身份和历史测试条目，只供核对名称。另按官方[商品状态](https://mcp-open.jd.com/cli/skills/jdo-product-status/references/status-api.md)、[商品更新](https://mcp-open.jd.com/cli/skills/jdo-product-update/SKILL.md)、[订单管理](https://mcp-open.jd.com/cli/skills/jdo-order-manage/SKILL.md)、[订单发货](https://mcp-open.jd.com/cli/skills/jdo-order-ship/SKILL.md)说明收录库存读取、原子更新、普通订单列表与订单出库。实际调用前要用官方能力信息核实当前方法、路径、参数结构和权限。目录中的条目数不计入业务通过数。

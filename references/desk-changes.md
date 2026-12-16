# 商品变更预检和恢复核对

适用于“先核对这批拟变更值”“已提交的结果是否一致”“测试结束后是否恢复到原值”。只比较本机已有的表内记录。不会连接店铺、生成可执行请求、批准费用、修改商品或自动恢复。

使用 `python -I -B scripts/merchant.py --state <本机状态目录> desk changes --input <本地文件>`。输入 UTF-8 JSON，每次只处理一个已核实的店铺。原快照、申请与回读证据应留在原授权环境。实际核店、提交与回读须分别核实，不能用本地比较结果代替平台回执。

## 示例

```json
{
  "shopId": "101",
  "venderId": "202",
  "rows": [
    {"productId": "300", "skuId": "400", "field": "price", "before": "29.90", "desired": "30.00"},
    {"productId": "300", "skuId": "400", "field": "stock", "before": 0, "desired": 1, "observed": 1, "restored": 0},
    {"productId": "300", "skuId": "401", "field": "skuStatus", "before": 104, "desired": 103, "observed": null}
  ]
}
```

示例第一行只比较价格。第二行的变更后读数与新值相符，恢复后读数与原库存 0 相符。第三行结果未知，优先查原申请和当前状态，不要重发或盲目覆盖。整批返回 `partial`。

## 输入约定

- 每行必填 `productId`、`skuId`、`field`、`before`、`desired`。编号使用正整数或纯数字文本。同一 SKU 不能属于多个商品。商品级字段只按商品核重，不能换 SKU 号重复列入。可在行内附同一 `shopId` 和 `venderId`。
- `observed` 是变更后该字段的实际读数，`restored` 是恢复后实际读数。都须与字段类型相同，不能填“成功”或勾选标记。省略代表尚未到该阶段，显式 `null` 代表结果未知。缺少有效的变更后读数时禁止跳到恢复核对。
- 可选 `stage` 必须与该行证据一致。仅有原值和目标值对应 `preflight`，含变更回读对应 `observed`，再含恢复回读对应 `restored`。不同仓、不同时间或不同类型的库存不得放在同一行比较。

| 字段 | 口径与类型 |
| --- | --- |
| `price`、`stock` | SKU 价格用正整数元或至多两位小数的十进制文本。SKU 库存用非负整数，0 是真实值。 |
| `status`、`skuStatus` | 使用读状态整数。商品按 100 至 117，POP 规格按 103、104、105。商品的 105 与规格的 105 含义不同。禁止填写上下架动作码。 |
| `title`、`shortTitle`、`itemNo`、`shipFrom`、`afterService`、`warranty`、`saleUnit`、`packingList` | 商品级非空业务文本，发货地仅填地区名，不写详细地址。 |
| `skuTitle`、`vendorSku`、`barcode` | SKU 级文本，条码须为纯数字文本，保留前导零。 |
| `freightTemplateId`、`promiseId`、`categoryId` | 商品运费模板、承诺时效和类目编号。仅核对编号，不推断资格与真实运费。 |
| `attributes`、`spec` | 商品属性或 SKU 规格的非空文本键值对象。键值顺序不影响比较，名称和取值逐一核对。 |
| `shipHours`、`purchaseLimit`、`regionLimit` | 发货小时数、限购数量使用非负整数。区域限售使用不配送地区编号数组，不能填可配送地区白名单。 |

接受 `jdPrice`、`stockNum`、`productStatus`、`productName`、`itemNum`、`upcCode`、`transportId` 和 `wareLocation` 作为对应字段的别名。别名和本名按同一目标核重。

## 如何阅读结果

`recheckFirst` 列出结果未知的行号。逐行用 `row`、`productRef`、`skuRef` 定位原表。`planned` 是拟变更，`unchanged` 表示没有差异，`restore-missing` 说明已给出目标回读但缺少恢复读数。若变更后不匹配，即使最终读数回到原值，仍须核实中间过程。`restored-match` 仅统计存在真实差异且两次读数均匹配的行。

`checked` 表示本地相应阶段比较通过，不能据此宣称已提交、已生效或已完成平台恢复。混合阶段时查看 `summary.byStage`。只有存在差异、全批核对无异常、每个差异都有两步相符回读时，`summary.allChangedRowsMatched` 才为真。`platformVerified`、`submitted`、`rollbackPerformed` 始终为假。有未决项先核原单，不将未知写入视为失败或重新提交的依据。

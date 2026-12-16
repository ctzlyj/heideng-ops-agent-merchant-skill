# 单店经营试算

从当前商家安装目录运行。把已核对的单店、同一期间、同一币种的经营数字整理为本地 UTF-8 JSON。无需账号密码、买家信息、后台链接或原始订单号。以下示例用合成数字演示核算。

```text
python -I -B scripts/merchant.py --state <本安装状态目录> desk worksheet --input example.json
```

```json
{
  "kind": "adviser",
  "scope": {
    "shopId": "101",
    "venderId": "202",
    "period": ["2026-01-01", "2026-01-07"],
    "currency": "CNY"
  },
  "inputs": {
    "spend": "20.00",
    "orders": 5,
    "revenue": "50.00",
    "clicks": 25,
    "impressions": 100
  }
}
```

样例的投产比为 2.5000，点击率为 0.2500，单次点击成本为 0.8000 元，转化率为 0.2000。切换 `kind` 时只保留对应的 `inputs` 字段。同一输入不允许混入其他店铺、期间或币种字段。

## 输入与回执

- `shopId` 和 `venderId` 是 1 至 32 位正整数文本，保留前导零。`period` 是两个真实日历日期组成的闭区间，格式为 YYYY-MM-DD。仅用人民币元，币种固定为 `CNY`。
- 金额用非负十进制字符串，整数部分最多 15 位，小数部分最多两位。折扣系数及目标投产比也用字符串，最多八位小数。拒绝科学计数法、负数、空值、千分位和浮点数。计数和整小时用 0 至 10¹² 的整数，布尔值仅用 `true` 或 `false`。
- 明细最多 5000 行，编号请用本次导出范围内稳定的匿名编号。编号规范化后如有重复则整表拒绝。运费与退款编号也接受非负整数，数字 41 与文本“41”视为同一编号，文本“041”保留前导零。仅在已知整份明细为空时传入空退款或空运费列表。缺页和未取数不能填零。
- `status=checked` 只表明本轮输入通过格式及算式校验。结果在 `result` 中，`source=local-input`、`identityChecked=false`。店铺身份和实际报表来源仍需单独核对。`scopeSha256` 可用于比对声明范围。加 `--record` 会保存本次本地运行摘要。
- 不自动拉取经营明细，不提交活动、不改价、不改投放、不采购、不发货、不触发提醒、不退款。预估值不得当作已执行的业务结果。

## 12 类试算

| kind | inputs 必填字段 | 计算口径 |
|---|---|---|
| marketing | start、end、asOf、threshold、amount、enrolled | 前三项为 YYYY-MM-DD。活动首尾日均在期内，判断日必须处于声明期间。已报名且在期内并达到门槛时 eligible 为真。 |
| discount | price、quantity、rate、threshold、reduction、coupon | 先算单价乘正件数乘 0 至 1 的折扣系数，再按折后金额判满减，最后扣券，最低零，结果四舍五入至分。applied 表示达到满减门槛。 |
| adviser | spend、orders、revenue、clicks、impressions | 用同一归因窗口的成交额及订单量。roi 为成交额除以花费，ctr 为点击除以展现，cpc 为花费除以点击，cvr 为订单除以点击。四位小数，分母为零返回 null。点击不得超过展现。 |
| bid | clicks、conversionRevenue、targetRoi、maxBid | 归因成交额除以点击数和正目标投产比，与最高出价取小值，向下取整至分。没有点击返回 null。 |
| budget | dailyLimit、spent、reserved | 单日预算扣除已花费和另行预占，分列非负可用额 available 与超额 overage。不得重复计入同一预占。 |
| plan | start、end、asOf、enabled | 三个时刻用 24 小时制 HH:MM。同一时区，含开始、不含结束，支持跨午夜，起止相同拒绝。shouldRun 仅表示预检时满足启用和时段条件。 |
| parcel | hoursSinceUpdate、limitHours、delivered | 未签收且距更新的整小时数达到正阈值，overdue 为真。仅检查此次快照。 |
| stale | daysListed、windowDays、units、available、alertAt | 已上架满指定正天数且窗口销量为零才标记滞销。可用库存小于等于阈值时标记低库存。 |
| pack | lines 数组，每行有 order、sku、quantity | 至少一行。订单及规格用文本，数量为正整数。同一订单内重复规格拒绝。返回不同订单数、总件数及多规格订单数。 |
| freight | shipments 数组，每行有 id、freight、premium、claim | 运单唯一。分列运费、保费和理赔，净额为前两项之和减理赔，可为负值。 |
| refund | refunds 数组，每行有 id、amount、status | 退款单唯一。paid、pending、denied 分开合计，不把待处理或拒绝计入实退。 |
| profit | sales、refund、cost、ad、commission、shipping、insurance、compensation | 同一商品销售额依次扣除实际退款、已扣回库的成本、广告、佣金、运费、保险和赔付。只覆盖列示项目。 |

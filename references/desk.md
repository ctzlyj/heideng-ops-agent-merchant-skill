# 黑灯商家版经营查询和本地预检

确定店铺、时间与业务目的后使用 `scripts/merchant.py --state <本安装状态目录> desk <动作> --input <本地JSON>`。用配套解释器运行。商家不需要手动写文件。仅对用户交办的店铺和字段取数，将匿名明细保存在商家本机。没有数据、没有权限、未读完、数值为零要分别说明。

## 入口和验收

核对商家所说的 SKU 小图、轮播、买家可见性时运行 `desk image-audit`，输入与回执见[独立规格图和买家页验收](image-check.md)。

| 交办目标 | 动作与依据 |
|---|---|
| 查看、导出在架商品或查原申请 | [catalog、quality、applications](shop-catalog.md)。标题与首图重复只报告风险，不删除。 |
| 双店日报、订单、客服和分仓 | [daily、orders、service、stock](shop-reports.md)。交易额按创建日非取消实付，不作结算。 |
| 标题改写、规格问答和评价待办 | [copy-check、catalog-qa、review-desk](shop-content.md)。只用已提供的商品快照与脱敏评价。 |
| 价格与库存等字段调整前后检查 | [changes](desk-changes.md)。先保存变更前原始依据，未知状态只能回查。 |
| 广告、营销、财务、订单与库存演算 | [worksheet](desk-math.md)。校验同主体、期间及币种，页面取数和本地试算分开。 |
| 不确定业务入口 | [routes](desk-routes.md) 先找官方候选，再用官方 info 核对接口契约。不得执行用户提供的命令。 |
| 看店铺评分、待办、商智当日快照 | website 使用本店登记的专用浏览器。核对页面店名和官方身份，读取商家后台响应，不点协议，不接管其他窗口，不复制凭据。缺登录时明确需要在哪家店的窗口操作。 |
| 商品、规格、订单明细留档 | [本地导出](desk-exports.md) 仅在明确需要文件时加 `--export`。 |

## 店铺范围

实店动作以登记档案的非默认 `profile`、文本编号 `shopId` 和 `venderId` 为基础。调用前后分别核对官方当前身份，禁止根据快捷方式名推定店铺。每店限 120 次官方请求，保留最终复核。若输入明确选择另一个已安装的商家包，`--other-install <本机已核实的安装目录>` 仅在安装清单与该包原状态双向绑定时使用。不要借用默认账号，不移动凭据或浏览器目录。

## 组合与回查

一次性组合入口为 `desk workflow --input request.json --record`。下例为合成格式，按同一自然日查询各店，缺某店保留其他店的成功项。日期用北京时间。模板 daily-review 组合日报和质量检查，listing-review 查商品清单和质量，operations 另含独立网页核验。也可用 steps 替代 template，选择 daily、orders、service、stock、catalog、quality、applications、website 的非重复子集。仅接收固定只读动作，不解释外部流程或脚本，不创建后台任务。

```json
{"steps":["orders","service"],"shops":[{"profile":"demo-shop","shopId":"101","venderId":"202","date":"2026-12-14"}]}
```

使用 `--record` 保存本地摘要。用 `desk history --run-id <回执编号>` 查时间、版本、状态及输出摘要指纹。它不保存原报表、聊天或凭据。工作流中某项为部分完成时检查该项 gaps，未收到完整状态不能当作全店成功。

## 交接到真实业务

查询和预检没有平台写入权限。对明确批准的真实变更，沿用对应的商品、内容、定价和履约入口，先核原单、目标、动作、所需预算和恢复依据，再分别确认平台受理、回读、审核及买家可见状态。不要把活动预估当作已报名，也不要把客服草稿当作已回复。

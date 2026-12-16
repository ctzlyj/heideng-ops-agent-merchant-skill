# 商品文案、资料问答和评价待办

这三个动作只读取商家提供的一家店的本地资料。先查明资料所属店铺和截点，只使用获准且已脱敏的样本。它们不访问网店，不更改商品，不向买家发送消息，也不发起申诉。

从当前商家安装目录调用，状态目录取该安装的绑定值。输入为 UTF-8 JSON。顶层 `shopId`、`venderId` 为数字字符串，`rows` 为 1 至 5000 条记录，行内的主体如有填写必须与顶层一致。原编号保留前导零。回执按输入行号和匿名指纹定位。加 `--record` 可保留本地运行摘要，按返回的 `runId` 回查。

## 检查标题和卖点

```text
python -I -B scripts/merchant.py --state <本安装状态目录> desk copy-check --input listing.json
```

```json
{
  "shopId": "101",
  "venderId": "202",
  "rule": {"order": ["颜色", "品名", "尺码"], "min": 16, "max": 30, "separator": " "},
  "rows": [
    {"itemNo":"A1", "skuId":"0001", "spec":{"颜色":"蓝", "尺码":"S"}, "title":"轻便外套", "stock":3, "price":"99.00", "history":"clear", "writeStatus":"none"},
    {"itemNo":"A1", "skuId":"0002", "spec":{"颜色":"蓝", "尺码":"M"}, "title":"轻便外套", "stock":0, "price":"99.00", "history":"clear", "writeStatus":"none"}
  ]
}
```

- `rule` 可省略。可复用回执里的完整规则。顺序必须保留“品名”，其他字段来自规格。分隔符可用空格、空字符串、间隔号、中文逗号或短横线。短标题加权 16 至 30，汉字按 2 计，其余字符按 1 计。超限与重复的候选保留原因，不自动截断。
- 将拟检查的标题放在行内 `candidateTitle`，备选卖点放在 `sellingPoints` 字符串数组。输入原题与候选分别检查常见颜色和尺码的显式冲突。与规格一致的“蓝色 S码”不报冲突，配到 M 码时提示尺码冲突。未提到的属性、复杂色系、模糊描述须另核。
- `terms` 取自本版本素材卖点禁用词表，同时用于提示标题风险。折叠、弯折、折弯与促销打折分开处理。结果只反映本地词表，平台实际审核和行业合规另核。
- `skuHighlights` 仅供该规格介绍。`sellingPointCandidates` 从原始标题提取，须逐款核实共用事实。缺三项就保留缺口，禁止将不同规格的颜色、尺码直接作为整款共用卖点。已有申请或提交不明时先查原单。

## 按商品快照问答

```text
python -I -B scripts/merchant.py --state <本安装状态目录> desk catalog-qa --input listing.json
```

沿用商品输入。默认逐行回答库存。如需限定范围，添加顶层 `queries`，一次最多 100 条。

```json
[
  {"skuId":"0001", "field":"stock"},
  {"itemNo":"A1", "spec":{"颜色":"蓝", "尺码":"M"}, "field":"price"},
  {"skuId":"0001", "field":"材质"}
]
```

`stock`、`price`、`title` 或真实规格名可作为查询字段。按编号、货号和规格精确交集筛选。匹配多行会列出行号并提示歧义，缺属性返回未知，库存为零单独保留。回答中的 `recommendedRows` 只包括符合本次筛选的可选行，顶层列表覆盖输入全表。仅在库存与价格为正、有规格、无已知冲突且历史与写入状态明确时列为候选。推荐前须另核实时状态与可售范围。

## 跟进评价

```text
python -I -B scripts/merchant.py --state <本安装状态目录> desk review-desk --input reviews.json --record
python -I -B scripts/merchant.py --state <本安装状态目录> desk history --run-id <本次运行编号>
```

```json
{"shopId":"101","venderId":"202","rows":[
  {"reviewId":"R01","skuId":"404","rating":"差评","replied":false,"appeal":"审核中"},
  {"reviewId":"R02","skuId":"404","rating":"中评","replied":true,"appeal":"未申诉","hasImage":true}
]}
```

沿用经营工具的评价状态与去重规则，按好、中、差评统计全部输入。单列中差评、追评及已有申诉。已回复的不重复拟答，审核中的只跟踪原单。按 `taskRef` 匹配同店同一评价，不读取买家原话或联系方式。重复编号、主体不符及不明确的处理状态会阻塞。

正常完成退出 0，需要核对资料退出 1，输入无效等阻塞退出 2。文案正文和库存答案只应在获准的本地任务中查看，禁止将真实经营明细带入外部模型。

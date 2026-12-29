# 只读商品、质量和申请核验

先从已登记的连接核实商家身份。把本机 Profile、店铺号、商家号和本次范围放在本机 UTF-8 JSON 文件中，仅从黑灯商家入口运行。示意编号为虚构值。

```json
{"profile":"demo-pop","shopId":"101","venderId":"202","productIds":["301","302"]}
```

```text
python -I -B scripts/merchant.py --state <本安装状态目录> desk catalog --input <本地文件>
python -I -B scripts/merchant.py --state <本安装状态目录> desk quality --input <本地文件>
python -I -B scripts/merchant.py --state <本安装状态目录> desk applications --input <申请清单文件>
```

## 核验范围

- `catalog` 查询指定商品的详情与在架 SKU。未传 `productIds` 时抽取在架清单首批 `limit` 款，默认 2 款，可选 1 至 10 款。对照 `detailSkus` 与 `activeTotal` 时保留口径差异，未在架不等同已删除。规格有明确颜色或尺码时才比对标题中的对应词，`compared` 为空表示证据不足。
- 每组以 `orderSort=1` 识别首图，对京东同一 jfs 资源在不同 CDN、尺寸前缀下的引用生成相同指纹。每款的 `sharedFirstGroups` 记录多组共用同一首图，`crossProductFirstImages` 记录不同款复用首图。只比较资源引用，不下载图片，不能判断像素相同或相似。标题只规整字符宽度、大小写和空白。`listingCandidates` 仅列归一标题与首图引用均重合的跨款候选，需再核品牌、规格、包装和平台规则，不能据此移除商品。
- `quality` 指定商品时核对在架 SKU、对应健康分和价格星级，缺失或冲突的星级保留空值（开放接口 `GET.sp-product.v0.price-stars` 的 `priceStar` 为 `int32` 整数，小数星级会向下取整，精确小数星级须另核商家后台价格运营页）。未指定商品时按每个列表首批 `limit` 个样本查待整改、违约单、类目及属性问题、未满分商品、价格星级，并按 SKU 二次核对星级。各健康分样本按分数升序，重点复查最低分的一条提升项。平台无记录只能表明该次筛选未命中。
- `applications` 必须提供 `applyIds`，可附同样长度的 `productIds` 按顺序核对，例如 `{"profile":"demo-pop","shopId":"101","venderId":"202","applyIds":["501"],"productIds":["301"]}`。分别核对原申请、商品与规格。审核计算状态 2 仅表示申请审核阶段通过，仍须另核违规数、在架清单与买家端显示。

每份清单最多 10 个不重复的正整数编号，使用字符串可保留精度。显式空清单会被拒绝。取数范围内按每页 100 条核对明细，每个明细查询最多 10 页，每个动作最多 40 次业务读取，另计入口核店。遇缺页、重复、总数变动、字段缺失或范围冲突，查看 `gaps` 及对应指纹，必要时拆小范围复核。结果只含匿名指纹及核查数据，`checked` 仅表示本次范围核验完成，`empty` 为无匹配对象，`partial` 为缺证。三个动作均不写平台或调用生图。

调用官方 `GET.sp-product.v0.skus` 做全店 SKU 盘点时，不得在未传 `productIdList` 的情况下直接跨页翻页（实测跨页排序不稳定，累计条数看似等于 `paginationData.totalItems` 但仍会出现跨页重复与静默漏 SKU）。超过 1 页的全店盘点应先拉全店商品再按 `productIdList` 分批查询 SKU，并核对去重后 SKU 数等于 `paginationData.totalItems` 与按状态分桶之和；不一致时标为 `partial`，禁止静默交付。

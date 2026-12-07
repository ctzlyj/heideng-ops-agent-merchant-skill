# 按分数诊断表维护商品

使用同一店铺的 CSV 或 XLSX。逐 SKU 明细识别「SKU、SPU、算分但未配置因子项、信息分」。按 SPU 汇总的清单识别「优先级、清单内SKU数、SPU下SKU数、缺白底图_SKU数」等列。代表 SKU 只用于展示。每组具体要操作的 SKU 以本店官方资料确认，有歧义时仍可推进其它已核实的组。

- `plan-score-report --diagnosis-report <表> --output-dir <目录>` 本地解析，两种表均给出整表和所选优先级的缺口数。带优先级的表默认 P0；商家明确选全量时用 `--priority ALL`。不识别的因子原样保留。商家说“继续”时沿用既有范围。需要扩大时另开目录。
- 只补 P0 白底与透明时，在 `plan-auto-maintain` 上带 `--diagnosis-report <表> --priority P0 --report-action white --report-action transparent`，用原店的 `--profile`、`--expected-shop-name` 和 `--output-dir`。先取双方一致的 SKU 与缺口，再走原计划的质检、写入、审核。不能把汇总数平均分到同款所有 SKU。未获授权的场景图和卖点图只做样张。
- `maintain-report-points --diagnosis-report <表> --profile <店档> --expected-shop-name <店名> --output-dir <目录>` 先读 POP 文案位 1002。宿主可按实际 SKU 和商品事实准备 JSON 对象 `{"10001":["候选一","候选二"]}`，用 `--candidates <文件>`。获得写入授权后加 `--confirm FILL_MISSING_POINTS`。内部已获授权的文本模型也可用 `--allow-text-model`。保留现值和位置，三条有效且不同才算达标，待审单列。状态已核实的 SKU 在同一任务内跳过，`--recheck` 仅复查。单个异常返回和网络错误列在 `selling-points/readback.json`。员工宿主若用通用卖点接口，按该接口的 SKU 文本字段及容量取证；不能把图片槽 33 当成文案。
- `check-score-images` 接受同一表与店铺参数。分别读取主图竖图组 `rectangleImages` 和方图组 `mainImages` 的位置与数量。主图质量还需检查实际图片。搜推素材分别核 51、52、53；需要附上当前宿主已获权的逐 SKU 回读时用 `--search-readback`。输入含 `success、shopId、venderId、observedAt、rows`；每行含 `productId、skuId、materialType` 及 `status`，明确空槽用 `present=false`。没有对应槽位回执就标未核。单一类目的一次尺寸受理仅作为该次样本。
- 短标题沿用原导入批次与业务回读。必填／重要属性先用 `plan-missing-attrs` 对当前类目模板与商品事实；尺码助手需有对应尺码表，视频需核同款和使用范围，类目／品牌及属性驳回要核原审核事项。给商家列清可办项、需补事实项和须平台办理项。
- 次日有两期同店诊断导出时，用 `compare-score-reports --before <旧表> --before-date YYYY-MM-DD --after <新表> --after-date YYYY-MM-DD --output-dir <目录>`。按同一 SKU、SPU 和原始因子逐一比对，缺行单列。后台已受理、已审核与分数变化分别交付。

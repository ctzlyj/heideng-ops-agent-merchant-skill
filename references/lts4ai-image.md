# LTS4AI 生图及人民币预算

新任务的文生图用 `POST /v1/images/generations`，参考图编辑用 `POST /v1/images/edits` 和 multipart 图片文件，均一次一张。默认 `gpt-image-2.6`，不自动分流至其他型号。明确指定的兼容型号与旧任务保留原范围，不用另一个模型重发超时图。

在已安装目录运行 `python -B scripts/merchant.py media images --size 1024x1024 --count 5`。可指定 `--model`。没有商家 Key 或加 `--public` 时为公开预览。带 Key 时核对实际可见型号。未经核验的目录、分组、报价或未知计价表达式均不能作为付费依据。

运行时读取 LTS4AI 的 `/api/pricing` 和 `/api/status`，依据已识别的分辨率计价公式、分组、实际人民币显示配置计算。仅同进程批量操作可短暂复用一分钟内的同账号价格。确认时刷新，单价变化后暂停新增预占。混合尺寸逐图求和，超出选定张数的返工请求按最高单价预留。保留小额人民币精度，不逐张取整到分。不使用历史倍率或描述文本猜价。

上传前展示图位、模型、预计金额和含返工上限。提交给上游开始处理后按请求计费，即便失败、超时也可能产生费用。未开始处理不扣费。批准额和预占额均不代表实扣，实际金额按原单或账单核实。原计费授权无法证明人民币预算时须重新报价。回查、复用已有产物与本地透明图不重复计费。

普通 Skill 继续使用对应商家获准的 Key。定向内测专家使用每商家专用 Key 验证内测资格，之后按该 Key 调用中转站。店铺登录与授权使用京麦官方凭据。密钥通过本机安全输入或已验证的专用注入路径传递。额度不足、撤销或过期时保留任务回执和已完成的图片，不换其他平台或账户继续消耗。

图片传输复用包内的 SUFY 客户端，提交层重试为零。确有超时先核对原请求；已付费响应未知时不能用另一个模型代发同一张。不同图位的速度取决于中转站并发、排队、规格和网络；发起并行请求不代表供应商已经完成出图。

## 4K 画布与原单核验

普通 gpt-image-2.6 使用官方 [LTS4AI Skill](https://github.com/ctzlyj/lts4ai-api-integration-skill) 的本地 4K 预设。公开计价接口只用于核价。普通任务与 WorkBuddy 专家读取同一个商家核心包。无需 Key 就能检查尺寸，以下命令均在安装目录内运行。

```text
python -B scripts/merchant.py media image-size --tier 4K --ratio 1:1
python -B scripts/merchant.py media image-size --tier 4K --ratio Adaptive --reference original.png
python -B scripts/merchant.py media images --public --tier 4K --ratio 3:4 --count 3
```

前两条只看尺寸。第三条读取公开人民币价格，实际提交前仍需用本商家权限核价和取得批准。客户指定像素用 `--size 宽x高`，不按名称替换。预览后把具体像素写入本次设计和申请。原比例无固定画布时只按原比例在自定义范围内求解，无法精确映射就暂停。只有普通 2.6 的官方预设可以超出原来的自定义画布上限。

刷新主图批次可用 `--image-size 4K --image-ratio Adaptive`。逐图方案可用 `quality`、`ratio` 或已确认的 `size`。跟随原图时读取每张原始文件。原单查询按原来批准的型号和像素核验，找回只读原单，不会生成新图。原图实测不符时，查看回执的 `localValidation` 和 `originalPath`，单独保留在 `unverified-images`。未验收的文件不能按成功交付，也不能本地放大填补。

构建工具、在线安装和更新会检查官方数据。安装后首次需要预设时复查，成功的检查在 24 小时内复用，失败后保留最近可信数据并提示，可用 `media image-size --sync` 立即复查。内置快照存于 registry.json 的 imageProvider.canvasRules。换版要同时核对官网完整包和独立的官方 GitHub 仓库归档，只解析静态数据，不运行下载的脚本。内容冲突、回退、格式变化或安全范围异常时继续用上次可信规则。同步不会写入网站、修改上游定价、提交生成任务或改变原单。

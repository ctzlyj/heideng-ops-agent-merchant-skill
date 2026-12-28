# 视频生成、原片交接与绑定

## 宿主自判内置视频能力、本地合成与模型选择

收到主图视频或讲解视频任务时，由**当前宿主 Agent 自行判断**本会话可用的生成路径，不写死宿主探测脚本：

- **只需多张实拍图轮播动效（无口播/AI 运镜需求）**：优先推荐黑灯自带的本地 ¥0 合成 `run video-handoff -- compose-local <商品包> --image <第1张> --image <第2张>`，无需任何模型额度或 API Key。
- **需要 AI 视频生成且当前宿主内置匹配的视频生成工具**（商品视频须支持传入本地商品实拍图/首尾帧做参考，禁止对在售商品脱离实物纯文生视频）：在**未配置黑灯 LTS4AI Key** 或**单条打样**时，优先询问商家是否使用宿主内置视频能力生成（说明**“黑灯侧 ¥0、免配 Key，消耗当前宿主自身额度”**；可结合本店 `image-design` 的 `channelPreference` 避免重复追问）。生成后的本地 MP4 与封面必须同样走下文的 `run video-handoff -- publish` 完整性复核与 `run video-binding` 逐 SKU 绑定回读，不绕过质检。

## 走黑灯计费通道时先让商家选模型

在安装目录运行 `python -B scripts/merchant.py video models`。默认按已配置 Key 的可见范围与实时视频档位交集报价。无 Key 或使用 `--public` 时标明仅为公开预览。商家尚未指定型号时，按需求列出匹配选项的完整型号、清晰度、秒数范围、画幅条件与人民币单价。按秒报价和按次报价分开展示。参考视频可能另按实测时长计费，最终以带齐素材后的免费报价为准。指定型号不可用时请商家另选，不自动换型号或移除附件。

## 选定后一次授权

只询价不上传。商家同意用指定文件生成后，告知临时上传至 LTS4AI，先核对本地文件与用途。用本机 UTF-8 JSON 准备 `{"prompt":"镜头平移，保持包装文字不变","seconds":15,"resolution":"768p","ratio":"9:16"}`。下列示例仅说明命令格式，按商家所选型号替换参数。

```text
python -B scripts/merchant.py video quote --model minimax-h3-15s --payload task.json --image 商品.jpg
python -B scripts/merchant.py video submit --order <原订单号> --confirm-quote <报价编号> --max-cny <已同意的人民币上限> --execute
python -B scripts/merchant.py video status --order <原订单号>
python -B scripts/merchant.py video download --order <原订单号> --output <新文件.mp4> --wait 120
```

`--image` 表示所选图片，按秒可灵的单张图为首帧。严格区分普通参考 `--reference-image`、`--reference-video`、`--reference-audio` 及首尾帧 `--first-frame`、`--last-frame`。不要把本地路径写进 URL，不上传指定范围外的素材。附件失败时停止，不能退化为纯文本生成。没有附件时仅在明确要求文生视频后报价。

把型号、时长、画幅、清晰度、素材类别和数量、合计 ¥ 金额一并交给商家。商家确认内容与金额后，沿用报价返回的 order、quote_id，执行时送入明确的 --max-cny。报价以原 Key 加密保存在本机，超过 5 小时重新核价。遗漏 --execute 只显示报价。确认前不创建付费单，提交时复核实时档位和总价。同一订单号只发一次。原任务号已知时也可用 `--task vid_…`。预占、已扣和已释放分别报告，未知状态凭原单核账，不推断退款或重新生成。

原片仅从 LTS4AI 的同一任务下载，保留音轨，不覆盖现有文件。生成与交接、京东绑定分开。已有成片和本地拼片不必调用视频模型。外部视频交接仍需原有审核和店铺授权。

## 事实与参考路径

需要实际 listing-package（对应工具的schema/status/productId/SKU集合）、候选视频/封面、真实模式/来源任务（AI时）、QC/口播信息、用户本次交接或绑定范围。

通常先读取已有包与候选，不扫描目录猜另一个文件。原 local publication 接受该run下真实候选与真实metadata，原子发布视频/封面并写回manifest；不是手填SHA/自动pass假造已完成。

- `run video-handoff -- publish <包> --run-id <真实run> --video <该run候选> --cover <真实封面> --metadata <实际复核记录>`。
- 原候选路径为 `<包>/.main-video/runs/<runId>/candidate/`，原发布实现负责完整性和唯一文件。缺真实QC/口播等字段是该交接契约的具体缺项；宿主可做实际复核/获取合法证据，不能填默认“通过”。
- 交接后按原 `run video-binding -- --manifest <包内manifest.json> --confirm BIND_MAIN_VIDEO`，沿用原规范检查、店铺/商品/SKU核对、试听（确需时）、上传保存/转码/逐SKU绑定和回读。
- 源链接视频也可由原 mover automate_main_video 处理；不是所有源包都等同于photo_video的listing-package契约，不能改schema/status伪装。

同一范围已有明确批准按原工具传递，不因“本地交接→绑定”增加黑灯层重复批准。口播试听/接受风险要求是原特定内容确认，不能用泛泛“确认”编造试听；本文件改变后原同文件确认失效。工具发现SKU已绑定其他视频时不自动覆盖。

## 完成证据与未知恢复

本地交接完成不等于店铺已绑定；上传不等于转码/审核完成；同店逐SKU绑定与对应平台关系/审核回读才证明该范围结果。记录真实 taskId/videoId/关系状态和文件SHA，不生成假任务ID。

TRANSFER/SAVE/BINDING结果未知先查原请求/已保存videoId/关系，按原状态继续；不得再次上传同一未知文件或换工具重绑。只读查看已有视频不要求生图Key或付费生成许可。

## 来源与限制

本地发布来源 jd-main-video-batch-skill 1.1.3 / 40d664e：[原发布](../mature/video/scripts/video_publication.py)、[本地入口](../mature/video/scripts/local_handoff.py)。上传绑定来自 mover 1.2.6 / 3ee08af：[photo_video](../mature/listing/scripts/photo_video.py)、[handoff](../mature/listing/scripts/video_handoff.py)。没有复制公司生成器。

本轮未执行真实生成、上传、绑定或试听验证；真实文件契约/平台审核/权限依然适用。其他合法商家已授权视频工具可由宿主使用，但不是绕过未知写入或模型/费用选择的入口。

给定商品包内已有照片时，使用 `run video-handoff -- compose-local <商品包> --image <第1张> --image <第2张>` 按传入顺序制作无声候选 MP4 和封面，不使用模型额度。需要音轨、审核或上架时分别按实际任务执行，已有视频仍可直接交接。

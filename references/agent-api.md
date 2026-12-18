# 黑灯本地接口 · v1

可使用任何能启动本地进程的 Agent。能发现 Agent Skills 的宿主先读根目录 SKILL.md，只支持命令行的宿主也能直接调用脚本。自有 MCP、浏览器、模型和脚本可以继续使用。黑灯不修改宿主模型、代理或全局工具权限。

## 发现与判断

从安装目录运行 `python -B scripts/merchant.py api` 获取默认目录。传 `api --input request.json` 时，文件为 UTF-8 编码的单个 JSON 对象，最大 1 MiB。结果输出到标准输出，退出码 0 表示查询已完成，2 表示请求无效。四个操作均不访问商家平台，也不读聊天记录。缺少命中不说明平台没有该能力。

| 操作 | 请求示例 | 输出 |
|---|---|---|
| catalog | `{"op":"catalog"}` | 能力名称、兼容目录、入口 |
| describe | `{"op":"describe","name":"materials"}` | 对应脚本、帮助参数、参考文件、已知限制 |
| routes | `{"op":"routes","queries":["商品状态","上架商品"]}` | 1 至 500 个结果，保序、保留重复和未知项，逐条标明读写性质 |
| summary | `{"op":"summary","receipt":{"reconciledBindings":[{"materialType":1002,"status":"approved"}]}}` | 原回执阶段和计数，不回显文件路径或原始文案 |

本地 Python 集成可从受信任安装根目录导入 `from heideng_merchant.agent_api import query`，传入同样的字典。多个查询共用同一进程。发现接口不接受任意命令、脚本路径和网络地址。读取一条卖点回执不证明图片完成。

## 业务执行

用参数数组执行原有 CLI，避免拼接 shell 字符串。安装位置从安装器回执读取。单独指定状态目录时须属于这一安装。CLI 的返回码不替代平台回读。

```python
import json, subprocess, sys
from pathlib import Path

def invoke(root, *args):
    root = Path(root).resolve()
    result = subprocess.run([sys.executable, "-B", str(root/"scripts/merchant.py"), *args],
                            cwd=root, capture_output=True, encoding="utf-8")
    return result.returncode, result.stdout

# invoke(安装目录, "api")
# invoke(安装目录, "run", "materials", "--", "--help")
```

如果宿主无法执行本地脚本，仍可读取业务规则和经验并用已授权的等效工具。开始新任务前核对宿主实际加载的版本，保持在途任务的原版快照。旧目录和其他宿主的密钥不会被自动导入。

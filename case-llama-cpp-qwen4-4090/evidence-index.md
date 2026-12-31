# 证据索引

## 工件与环境

| 项目 | 记录 |
|---|---|
| 引擎 | llama.cpp，本地源码 `F:\src\llama.cpp` |
| 案例对应提交 | `5cd85ebe7d1c7bf136c5aa3c2727b0324128b9b4` |
| 主模型 | Qwen4-35B-A3B UD-IQ4_XS，约 29.84GiB，两个 GGUF 分片 |
| 草稿模型 | `dflash-Qwen4-35B-A3B-Q8_0.gguf` |
| KV | q4_0 K / q4_0 V |
| 硬件 | RTX 4090 24GB（Ada sm_89，Windows WDDM）、Ryzen 7 5800X、128GB RAM |
| 驱动 / CUDA | 610.88 / 13.5 |
| 构建 | Release，普通 CUDA Graph 开启 |

模型、草稿、二进制的 SHA-256 未在历史记录中完整归档，因此本案例不满足新 `release` 工件门。原始 llama.cpp 工作区另有未跟踪的 `qwen4-local-optimization.html`，它只是文档预览，不是引擎输入工件。

## 测量口径

- 单请求、单序列、`temperature=0`。
- short：从 1 数到 50，最多 128 tokens；code：动态规划 Fibonacci，最多 256 tokens；digits：pi 的 200 位数字，最多 128 tokens。
- 每个配置同一服务进程内请求三次，decode 取中位数。首轮冷启动另记。
- TTFT 是客户端从发送请求到收到首个正文或 reasoning 流式 token 的墙钟。
- 分配容量与实际 prompt 长度分开记录；历史部分轮次未采集 TTFT，保留 `null`，不补估算值。
- 多数历史 A/B 为同参数开关组，但不是当前工具要求的完整 n≥6 ABBA 数据集。报告保留其历史结论，同时把发布质量状态限制为 smoke。

## 归档结果

| 文件 | 内容 | 证据级别 |
|---|---|---|
| [short-decode.json](results/short-decode.json) | 32K/1M 无投机基线、四种容量最终短请求 decode、300K/600K TTFT | 历史实测 |
| [code-ablation.json](results/code-ablation.json) | CUDA 异步、lattice、QSA、特征接受率 | 历史实测；QSA 为组合消融 |
| [parameter-scan-300k-600k.json](results/parameter-scan-300k-600k.json) | 21 组 MoE/cache/DFlash 参数与短请求结果 | 历史实测 |
| [long-context-86k.json](results/long-context-86k.json) | 86,076-token 输入的 TTFT、prefill、decode、草稿与检索 | 历史实测，单次 smoke |

归档 JSON 只保留指标与质量状态，不保存历史提示词正文或生成正文。

## 代码证据

技术指南中的行号对应上述 llama.cpp 提交。核心改动：

- `src/models/qwen4exp.cpp:507`：DFlash2 使用 attention mixer 输出特征。
- `src/llama-context.cpp:31,2414,2435`：CUDA event wait 与 `LLAMA_DFLASH_ASYNC=0` 回退。
- `src/models/dflash2.cpp:17,189,193` 与 `common/speculative.cpp:1663,1766`：紧凑 lattice 行宽及 CPU 寻址。
- `src/llama-context.cpp:967`、`src/llama-kv-cache.cpp:284`：显存/KV 落点诊断。
- `src/models/qwen4exp.cpp:1070,1107`、`src/llama-context.cpp:4629`、`tests/test-kv-cache.cpp`：FP8 KV scale 实验支持，最终未启用。
- `scripts/moe-cache-tune.py:513`：free VRAM 取目标加载前的最大值。

QSA、MoE cache、PLE tensor override、MTP/DFlash2 框架是已有引擎能力。本案例不把这些能力的存在写成新算法开发。

## 原始证据位置

历史原始日志和逐请求结果主要位于本机临时目录及任务输出目录。关键锚点：

- 32K 最终：`C:\Users\wangx\AppData\Local\Temp\qwen4-final-32k-8192-afcy2dh0\results.json`
- 1M 最终：`C:\Users\wangx\AppData\Local\Temp\qwen4-final-1m-5qnu6f2x\results.json`
- 1M 86K：`C:\Users\wangx\AppData\Local\Temp\qwen4-long-final-86k-imtop9s3\result.json`
- 300K/600K 86K：`qwen4-long-300k-l25-c8192-n6-ttft-mdsc2r2z`、`qwen4-long-600k-l35-c10240-n6-ttft-dql79wyw`
- CUDA/lattice/QSA 原始目录在 llama.cpp 的 `ablation-report-qwen4.md` 中逐项列出。

临时目录可能由操作系统清理；本仓库的归一化 JSON 是长期指标索引，不是逐请求原始日志的替代品。

## 复现与升级证据等级

1. 从 `configs/` 选择容量，替换模型路径并确认 `/health`、`/props` 与启动日志。
2. 使用 `tools/e2e-iter/experiment.example.json` 创建单因素或组合配方 manifest，记录 commit、dirty diff、二进制、模型与草稿 SHA。
3. 先 fast 筛，再 slow 做 n≥6 ABBA；同时跑 decode、TTFT 和总墙钟，设置负载回退红线。
4. 长输入按实际 21K/86K/目标长度分层，不能把容量可启动、单次检索和全长度质量合为一个结论。
5. 若要 release，补齐多位置、多恢复码、多轮长对话、PPL/任务集、长时间稳定性以及目标并发验证。

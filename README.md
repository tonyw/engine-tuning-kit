# 推理引擎调优知识库（Engine Tuning Kit）

一套可迁移的 **LLM 推理引擎调优知识库**：包含通用方法论、可执行工具、专项技术方案与完整案例。
目标不是记录某个引擎的私有参数，而是沉淀 **面对任意显卡、任意推理引擎都能复用的原理、判据、步骤、验收口径和反模式**。

## 包里有什么

| 模块 | 类型 | 解决什么问题 | 入口 |
|---|---|---|---|
| 调优总纲 | Skill | 怎么建基线、分瓶颈、排优先级、做 A/B、过验收 | `skills/inference-tuning-playbook/SKILL.md` |
| 内核快筛 | Skill + 工具 | 如何低成本、高可信地试成百上千个算子版本 | `skills/kernel-iteration/SKILL.md`、`tools/kernel-iter/` |
| 投机解码 | Skill | 用什么草稿器/草稿长度/min-p、如何算盈亏、如何配合验证与有损模式 | `skills/speculative-decoding/SKILL.md` |
| 4-bit KV 量化 | Skill | 长上下文 KV 显存墙，如何压到 ~4.4 bit/值仍近乎 bf16 质量 | `skills/rk4v4-kv-quantization/SKILL.md` |
| 会话水合 | Skill | 长会话重启/重新打开后，如何几秒接上而不是从头重算 | `skills/session-hydration/SKILL.md` |
| 内存分层 | Skill | 显存有限时，如何把 KV 与 MoE 专家放到主机内存并留热缓存 | `skills/host-memory-tiering/SKILL.md` |
| 端到端实验工装 | 工具 | manifest、流式 TTFT、ABBA、快慢筛、质量门与自动报告 | `tools/e2e-iter/README.md` |
| 记录模板 | 模板 | 任务书、基线、实验、显存预算、发布检查的表现成模板 | `templates/` |
| NInfer 完整案例 | Case | 一次九天调优的完整数据与口径（按主题索引，可作对照） | `case-ninfer-4080s/README.md` |
| llama.cpp Qwen4 案例 | Case | RTX 4090 上 32K/300K/600K/1M 的代码、参数与消融 | `case-llama-cpp-qwen4-4090/README.md` |
| 引擎实时看板 | 工具 | Grafana 风格的引擎、硬件、吞吐、DFlash、实验质量门与实时日志 | `tools/engine-dashboard/` |

## 按场景选路径

- **第一次系统性调优某引擎 / 某张卡**：先读总纲 → 用 `templates/baseline-record.md` 冻基线 → 按 `bottleneck-diagnosis.md` 分类 → 选杠杆 → 逐项做 A/B。
- **想快速迭代某类内核（MoE / GEMV / Attention / Norm）**：读 `kernel-iteration` skill → 按 `tools/kernel-iter/README.md` 搭快筛工装。
- **想提升 decode（单流/低并发）**：读 `speculative-decoding` skill → 先测草稿接受率与成本，再选草稿器/K/min-p/验证方式；有损档默认关闭。
- **长上下文显存不够 / 想压 KV**：读 `rk4v4-kv-quantization` skill，先跑评测矩阵再看是否移植。
- **重启后冷启动太慢、长会话反复重读**：读 `session-hydration` skill，先算带宽账和镜像大小。
- **小显存卡跑大模型 / MoE / 长上下文**：读 `host-memory-tiering` skill，先建显存预算表，再选 KV 分层或专家缓存。

## 可执行端到端调优流程

`tools/e2e-iter/` 使用 Python 标准库串联实验协议与真实 OpenAI 兼容端点：

```bash
python tools/e2e-iter/e2e.py validate --manifest experiment.json
python tools/e2e-iter/e2e.py run --manifest experiment.json
python tools/e2e-iter/e2e.py screen --manifest experiment.json --stage slow --metric decode_tps
python tools/e2e-iter/e2e.py gate --manifest experiment.json
python tools/e2e-iter/e2e.py report --manifest experiment.json --html
```

运行器分离分配容量与实际 prompt，采集 TTFT/prefill/decode/总墙钟和草稿指标，支持 cold/warmup/measurement、ABBA、断点续跑、fast/slow 筛选、正文与 reasoning 哈希质量门。默认不保存生成正文。当前版本面向 `concurrency=1`；单 GPU 进程切换由外部服务管理器负责。详见 `tools/e2e-iter/README.md`。

## 本地引擎实时看板

`tools/engine-dashboard/dashboard.py` 提供 Grafana 风格的本地页面，展示 llama.cpp 状态、prefill/decode 吞吐、请求队列、上下文高水位、DFlash 接受率、GPU/CPU/内存，以及引擎和代理实时日志。页面使用原生 SVG，无需安装 Grafana 或前端依赖；Python 环境需要 `psutil` 和 NVIDIA `nvidia-smi`。

```bash
python tools/engine-dashboard/dashboard.py --port 8083 --log-file F:\tmp\qwen4-1m-server.log
```

打开 `http://127.0.0.1:8083`。llama-server 需加 `--metrics` 才会提供吞吐和 DFlash 统计；桌面版 32K/1M 启动脚本已配置指标与日志采集。

可选传入 `--experiment-dir <e2e-iter输出目录>`，页面会增加实验协议、快慢筛、质量门、对比收益和最近请求视图。API 会过滤 manifest 中的提示词以及 runs 中的正文和 reasoning。

```bash
python tools/engine-dashboard/dashboard.py --port 8083 --experiment-dir F:\experiments\qwen4-abba
```

## 使用原则

1. **先方法、后案例**：Skill 正文不依赖任何特定引擎、显卡型号或参数名；特定实现只出现在「适配示例」或 `case-*/`。
2. **证据分级**：每项结论都标注：
   - `实测`：同口径可复现数据；
   - `推算`：由实测外推，需注明公式与锚点；
   - `设计`：方案/伪代码，未落地验证。
3. **先门后优化**：先保证正确性（逐位/双哈希）与质量（PPL/任务指标），再谈性能；有损项必须显式标注并默认关闭。
4. **不搬不可比的数据**：不同平台、不同探针、不同并发、不同语料的读数不做直接加减。

## Skill 格式

每个 `skills/<name>/SKILL.md` 使用通用 frontmatter（`name` + `description`），可直接作为 Agent Skill 使用，也可以当独立文档阅读；`references/` 放展开的细节、公式、清单与适配说明。

## 数据对齐说明

`case-ninfer-4080s/` 中的口径与 NInfer × Qwen4 公开演示材料保持一致（基线 185 / 183.5 tok/s，终点 632 / 1394 tok/s，4-bit KV 4.375 bits/值、1M 省 14.5 GiB，8/12/16 GB 小卡 100.4 / 263.0 / 366.2 tok/s 等）。凡涉及外推、模拟显存档或未落地设计，均在案例表中明确标注。

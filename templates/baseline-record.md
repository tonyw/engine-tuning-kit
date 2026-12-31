# 基线记录表（Baseline Record）

## 基本信息
- 日期/负责人：
- 引擎版本 / Git commit / dirty diff SHA-256 / 二进制 SHA-256：
- 模型与量化：模型名 / 工件文件名 / 大小 / SHA-256（多分片分别记录）
- Draft 模型与 SHA-256：
- KV 精度与容量：精度 / 上下文分配容量 / KV 每 token 字节
- 运行参数：chunk / 投机窗口 / 专家缓存 / CPU MoE 层数 / CPU 线程 / 其他开关与环境变量
- 平台：GPU 型号 / 显存 / 驱动 / CUDA / 系统内存 / OS / 是否有桌面或其他进程
- 负载：数据集/语料、实际 prompt token、输出 token、采样（greedy/temp）、并发、冷/暖/前缀命中
- 工作负载权重：真实请求比例或回归探针权重
- 实验类型：single-factor / combined-recipe / historical
- 是否允许有损：否 / 是（质量门与开关要求）

## 基线指标

| 指标 | 数值 | 口径/备注 |
|---|---:|---|
| 单流 decode (tok/s) | | 输出长度、投机配置 |
| 并发 decode 聚合 (tok/s) | | 并发数、每路长度 |
| 冷 prefill (tok/s) / TTFT | | prompt 长度、reused=0 |
| 显存峰值（进程 / 整卡） | | 是否含桌面 |
| 主机内存峰值 | | pinned 大小 |
| 质量指标（PPL / 任务集） | | 数据集与参数 |
| 正确性（SHA/逐位） | | 固定输入输出 |

## 噪声与复现
- 实验 manifest / 原始 runs.jsonl / environment.json 路径：
- 同配置重复测量的波动范围（噪声底）：
- 已知的环境干扰（后台/频率/共享）：
- 配置生效断言（health/props/命令行/日志）：
- 质量状态：not-run / smoke / candidate / release
- 容量可启动、实际输入长度验证、完整目标长度质量验证分别记录：
- 本次优化的主目标、负载权重、约束与红线：

# A/B 实验记录表（Experiment Log）

- 实验编号/日期/父实验：
- 实验 manifest 与原始结果目录：
- 假设与预期解决的问题：
- 比较类型：single-factor / combined-recipe / historical
- 杠杆层级：L1 配置 / L2 调度 / L3 数据与内存 / L4 算子
- 主目标、负载权重与允许回退红线（实验前填写）：
- 预期收益估算（占比 × 上限 × Amdahl）与最小可测收益：
- 变更内容（只列 diff，不做无关改动）：
- 基线版本 / 候选版本（commit、dirty diff、二进制 SHA）：
- 测试负载与口径：分配容量、实际 prompt token、输出长度、并发、冷/暖/前缀状态、采样、语料

## 测量（快筛探索；确认筛使用同会话交错 ABBA）

| 项 | 基线 | 候选 | 差值 | 备注 |
|---|---:|---:|---:|---|
| 单流 decode | | | | 稳态多轮，冷/暖样本分开 |
| 并发 decode 聚合 | | | | 并发数与每路长度 |
| prefill | | | | 实际 prompt token |
| TTFT | | | | 流式客户端墙钟；缺失写 not-collected |
| 总墙钟 | | | | 防止输出变短造成假加速 |
| 峰值显存 | | | | 整卡/进程 |
| 质量指标 | | | | 数据集 |

- 阶段：fast / slow；主指标：
- 样本量 n：快筛 ≥3；端到端确认筛 ≥6
- 噪声底（同配置重复）：
- p10/p90 与非重叠稳健胜：
- 配对符号胜率：
- stall/preempt 比例（>10% NOISY，>20% 暂停）：
- 配置是否生效（health/props/命令行/日志/产物确认）：
- 缺失指标与原因（不得以 0 代替）：

## 结论

- 结论：candidate / keep / drop / suspect / pause
- 判定条件与适用范围（模型/显卡/语料/并发/实际输入长度）：
- 正确性/质量门结果与状态（not-run/smoke/candidate/release）：
- 是否满足预设 SLO；若多目标冲突，Pareto 位置与选择理由：
- 是否可回滚 / 回滚方式：
- 后续动作：

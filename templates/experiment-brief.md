# 实验任务书（Experiment Brief）

## 假设
- 实验 ID / 父实验：
- 要解决的问题与观测依据：
- 假设机制：
- 比较类型：single-factor / combined-recipe / historical

## 预期账
- 目标路径占总耗时比例：
- 理论收益上限与 Amdahl 折算：
- 最小可测收益和当前噪声底：
- 预计 GPU 小时与停止条件：

## 负载与目标
- 分配上下文容量 / 实际 prompt token / 输出预算：
- 并发 / 采样 / 冷、暖与前缀状态：
- 主指标与负载权重：
- 允许回退红线（decode、TTFT、显存、质量）：

## 变量与隔离
- 基线 commit / dirty diff / 二进制 SHA：
- 候选 commit / dirty diff / 二进制 SHA：
- 唯一变量或组合配方：
- 进程、端口、GPU 和缓存隔离方式：
- 原服务恢复方式：

## 门与产物
- 快筛 / 慢筛样本与 ABBA 计划：
- 正确性、质量和正负控：
- 需要输出的 manifest、runs、summary、decision 与报告：
- keep / drop / suspect / pause 的预先判据：

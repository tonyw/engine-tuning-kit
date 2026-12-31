# e2e-iter：端到端推理实验工装

`e2e-iter` 把调优总纲中的端到端纪律变成可执行流程：统一实验 manifest、流式请求、TTFT/prefill/decode 采集、快慢筛、质量门和自动报告。核心代码只使用 Python 标准库。

## 工作流

```text
experiment.json + 真实服务端点
  -> health/props 预检与 expected_props 断言
  -> cold / warmup / measurement 分流测量
  -> runs.jsonl 原子追加与 run_state.json 断点记录
  -> fast screen（只筛候选）/ slow screen（统计确认）
  -> candidate / release 质量门
  -> report.md + report.svg + 可选自包含 report.html
```

## 快速开始

复制并按环境修改 `experiment.example.json`：

```bash
python tools/e2e-iter/e2e.py validate --manifest experiment.json
python tools/e2e-iter/e2e.py run --manifest experiment.json
python tools/e2e-iter/e2e.py screen --manifest experiment.json --stage fast --metric decode_tps
python tools/e2e-iter/e2e.py screen --manifest experiment.json --stage slow --metric decode_tps
python tools/e2e-iter/e2e.py gate --manifest experiment.json
python tools/e2e-iter/e2e.py report --manifest experiment.json --html
```

`screen` 返回码 2 表示噪声 PAUSE；`gate` 返回码 3 表示质量或性能门未通过。脚本执行成功不等于实验通过，必须同时查看 `summary.json` 和 `decision.json`。

## 实验协议

### 比较类型

- `single-factor`：除声明变量外，代码、模型、负载和其他参数保持一致。
- `combined-recipe`：整套配方对比，收益不能归给某一个开关。
- `historical`：跨会话或历史结果对照，不能作为同会话单因素证据。

### 场景字段

`context_capacity` 是分配的容量，`prompt_tokens` 是实际输入长度，两者必须分别填写。`output_tokens` 是请求的输出预算，服务端返回的实际 token 数另存为 `output_tokens_actual`。

当前运行器面向单流低延迟实验，要求 `concurrency=1`。并发实验应使用外部并发负载驱动，再把同协议结果导入报告流程；不要把单流结果标成并发结果。

### 测量

- `sequential`：适合单臂汇总和快速参数探索。
- `abba`：一个 baseline 与一个 candidate，按 base → cand → cand → base 交错；`runs` 必须为偶数。
- `cold_start=true`：额外记录冷请求，不进入稳态统计。进程重启由外部服务管理器完成。
- `warmup`：预热请求，不进入稳态统计。
- `unique_nonce=true`：在用户 prompt 末尾加入唯一请求 ID，用于避免意外前缀复用；精确输出对比时应关闭。
- `expected_props`：对 `/props` 的点分路径字段做等值断言，防止旧进程或错误配置参与测量。

运行器不会按进程名杀服务。ABBA 示例使用两个独立端点；单 GPU 的服务切换、PID 所有权和恢复原配置由外部服务管理器负责。跨进程顺序跑臂只能标为相应口径，不能冒充同会话交错。

## 输出工件

| 文件 | 内容 |
|---|---|
| `config.json` | 本次实际使用的 manifest |
| `environment.json` | health、props、端点和预检时间 |
| `run_state.json` | run ID、进度、完成或中断状态 |
| `runs.jsonl` | 每次请求的原始指标与输出哈希 |
| `summary.json` | 中位数、p10/p90、噪声、稳健胜和配对符号率 |
| `decision.json` | candidate/release 门结论与拒绝原因 |
| `report.md` / `report.svg` | 自动报告和 decode 图 |
| `report.html` | 可选自包含网页报告 |

每条原始记录包含 TTFT、总墙钟、prefill/decode、实际输入输出 token、cache 命中、draft/accepted、正文与 reasoning SHA-256。默认不保存正文；确有需要时设置 `store_content=true`，并按敏感数据处理产物。

中断后使用：

```bash
python tools/e2e-iter/e2e.py run --manifest experiment.json --resume
```

恢复使用同一个 run ID，并按确定性任务序号跳过已完成请求。

## 筛选规则

指标方向：`decode_tps` 和 `prefill_tps` 越高越好；`ttft_ms` 和 `elapsed_ms` 越低越好。

- **fast**：每臂每 prompt 至少 3 个稳态样本，质量通过且总体方向为正，结论仅为 `candidate`。
- **slow**：每臂每 prompt 至少 6 个稳态样本，总体方向为正，达到稳健胜和配对符号率阈值才可 `keep`。
- 样本不足、缺少配对或稳健性不足为 `suspect`，不能发布。
- baseline 相对跨度大于 10% 标 `NOISY`，大于 20% 为 `PAUSE`，停止出结论。
- `quality.mode=exact-output` 要求同一 prompt 各臂正文与 reasoning SHA 集合分别相同，且每臂两类输出都确定。

这些是端到端默认判据，可通过 `thresholds` 调整稳健胜数量和符号率。调整必须随 manifest 一起留证。

## 质量与发布门

质量状态：`not-run` → `smoke` → `candidate` → `release`。

发布门要求：

- `quality.status=release` 且 `release_passed=true`。
- 慢筛结论为 `keep`，没有 PAUSE。
- 至少一个 baseline/candidate 对比。
- `engine_commit`、dirty diff、二进制和模型 SHA 均已填写。

单臂汇总可以用于观察服务，但不能通过 candidate 或 release 门。容量可启动、86K 检索通过和完整目标长度质量通过应分别记录，不能共用一个“已验证”标签。

## 自测试

```bash
python tools/e2e-iter/selftest.py
python tools/kernel-iter/selftest.py
```

测试覆盖协议校验、ABBA、噪声暂停、指标方向、真实本地流式 HTTP 请求、断点续跑、报告和发布拒绝路径，无需 GPU。

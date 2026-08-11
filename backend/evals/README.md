# Auto DeepSearch Evaluation

本目录用于在固定代码、模型、搜索后端和工作流参数下，对 Auto DeepSearch 进行可重复评测。评测的目的不是获得一个孤立的“高分”，而是建立可以复算、可以比较、能够定位失败原因的工程基线。

## 目录内容

| 路径 | 用途 |
| --- | --- |
| `eval_config.yaml` | 冻结模型、搜索后端、超时和执行并发等运行条件 |
| `metrics_definition.md` | 定义指标公式、分母、缺失值、边界情况和异常分类 |
| `schemas/run_result.example.json` | 单次研究运行的结果示例 |
| `schemas/batch_summary.example.json` | 一批评测运行的汇总示例 |
| `schemas/source_annotation.example.json` | 人工来源有效性标注示例 |
| `dataset.dev.jsonl` | Runner 开发与单题调试问题集 |
| `dataset.candidates.jsonl` | 36道候选问题，冻结后不用于正式指标 |
| `candidate_review.csv` | 候选题人工评分、选择结果和试跑备注 |
| `dataset.jsonl` | 已冻结的24道正式评测问题 |
| `dataset.pilot.jsonl` | 从正式集逐字段复制的6题预评测子集 |
| `dataset_manifest.json` | 正式数据集版本、分布、基线提交和SHA-256 |
| `pilot_review.md` | 3道代表性问题的试跑审计记录 |
| `dataset.py` | 加载并校验 JSONL 问题集 |
| `validate_formal_dataset.py` | 校验正式24题的ID、难度、类别、日期和工作量规则 |
| `validate_preflight_results.py` | 验收6题预评测的事件、报告、URL、安全和汇总 |
| `runner.py` | 调用后端 SSE 接口，逐题保存并支持断点续跑 |
| `metrics.py` | 计算单次成功条件与批次聚合指标 |
| `source_checker.py` | 提取、规范化、抽样和检查来源 URL |
| `source_audit.py` | 对冻结结果离线检查URL并生成确定性人工抽检清单 |
| `results/` | 运行事件、报告和结果，不提交到 Git |
| `runtime/` | 临时日志、笔记和中间产物，不提交到 Git |

## 问题数据格式

`dataset.jsonl` 每行包含一个独立 JSON 对象。正式问题必须声明类别、难度、期望来源类型和可选的时间锚点：

```json
{"question_id":"tech001","question":"研究问题","category":"technology","difficulty":"medium","expected_source_types":["official","primary"],"time_anchor":null,"enabled":true}
```

- `difficulty` 只允许 `easy`、`medium`、`hard`；
- `expected_source_types` 必须是非空列表，允许值由 `dataset.py` 统一维护；
- `time_anchor` 使用 `YYYY-MM-DD`，稳定问题使用 `null`；
- 核心字段会进入单次运行结果，`metadata` 仅保存非核心扩展信息。

正式问题集固定为6类、每类4题；每类的 `001` 为 easy、`002` 和 `003` 为 medium、`004` 为 hard。动态技术、产品和商业问题统一使用 `2026-07-20`，并在问题正文中写明“截至2026年7月20日”。

正式24题完成后运行严格校验：

```powershell
uv run python -m evals.validate_formal_dataset `
  --dataset evals/dataset.jsonl
```

当前 `dataset.jsonl` 已冻结为 `eval-dataset-v1`，SHA-256 记录在 `dataset_manifest.json`。调试Runner时使用 `dataset.dev.jsonl`，不得用调试结果覆盖正式基线输出。

## 评测流程

```mermaid
flowchart LR
    Config[冻结配置] --> Dataset[固定问题集]
    Dataset --> Runner[评测 Runner]
    Runner --> Events[SSE 事件与原始结果]
    Events --> SourceCheck[来源自动检查与人工抽检]
    SourceCheck --> Metrics[批次指标计算]
    Metrics --> Report[基线报告]
```

1. 确认 Git 标签和提交与 `eval_config.yaml` 对应。
2. 确认本地 `.env` 中的非敏感配置与冻结条件一致。
3. 为问题创建唯一的 `run_id`，在发送请求前启动单调计时器。
4. 顺序执行正式问题，逐条保存 SSE 事件和单次运行结果。
5. 对唯一来源进行可访问性检查，并按固定规则抽取来源进行人工标注。
6. 按 `metrics_definition.md` 聚合运行完成率、任务完成率、耗时、来源、Token 和异常指标。
7. 保存原始结果、批次汇总和限制说明，不删除失败运行。

## 不可变规则

- 正式基线开始后，不修改 Agent 源码、Prompt 或评测问题。
- 不在同一批次中混用模型、搜索后端或关键工作流参数。
- 失败、超时和不完整运行必须保留并进入相应指标分母。
- 真实 Token 与估算 Token 分开记录，禁止混合计算平均值。
- 每条运行记录必须包含 `baseline_id`、`run_id`、`question_id` 和 `git_commit`。
- P95 使用 Nearest Rank 方法；24个样本的P95只作为内部基线，不作为生产SLA。
- 自动URL可访问性不等于内容有效性，语义支持关系必须经过人工标注。

## 运行 Runner

先启动后端：

```powershell
uv run uvicorn src1.main:app --host 127.0.0.1 --port 8000
```

另开终端执行一个开发问题：

```powershell
uv run python -m evals.runner `
  --dataset evals/dataset.dev.jsonl `
  --output evals/results/dev `
  --question-id dev001
```

执行整个数据集：

```powershell
uv run python -m evals.runner `
  --dataset evals/dataset.jsonl `
  --output evals/results/baseline
```

执行每类1题的预评测：

```powershell
uv run python -m evals.runner `
  --dataset evals/dataset.pilot.jsonl `
  --output evals/results/preflight-v1 `
  --repeats 1 `
  --timeout 600

uv run python -m evals.validate_preflight_results `
  --output evals/results/preflight-v1 `
  --write-report evals/results/preflight-v1/preflight_validation.json
```

预评测首轮不启用 `--check-sources`，只验收URL能否从SSE事件稳定提取。来源可访问性和人工有效性属于后续正式评测步骤。

### qwen3.7-max 独立基线

`eval-baseline-v0`继续保留`qwen3.7-plus`，不得移动旧标签或修改其冻结配置。使用`qwen3.7-max`时必须显式指定新配置和新输出目录：

```powershell
uv run python -m evals.runner `
  --config evals/eval_config.qwen37-max-v1.yaml `
  --dataset evals/dataset.pilot.jsonl `
  --output evals/results/preflight-qwen37-max-v1 `
  --repeats 1 `
  --timeout 600
```

六题预评测通过后，完整72次基线使用：

```powershell
uv run python -m evals.runner `
  --config evals/eval_config.qwen37-max-v1.yaml `
  --dataset evals/dataset.jsonl `
  --output evals/results/baseline-qwen37-max-v1 `
  --repeats 3 `
  --timeout 600
```

默认启用断点续跑，存在终态运行 JSON 时会跳过对应 `run_id`。使用 `--no-resume` 可以明确覆盖并重跑；使用 `--check-sources` 可以在 Agent 完成后追加 URL 可访问性检查。

### deepseek-v4-flash 持久化前预评测

该配置只验证新模型与现有Agent、SSE协议和Runner是否兼容，不是正式72次基线：

```powershell
uv run python -m evals.runner `
  --config evals/eval_config.deepseek-v4-flash-v1.yaml `
  --dataset evals/dataset.dev.jsonl `
  --output evals/results/dev-deepseek-v4-flash-v1 `
  --question-id dev001 `
  --repeats 1 `
  --timeout 600

uv run python -m evals.runner `
  --config evals/eval_config.deepseek-v4-flash-v1.yaml `
  --dataset evals/dataset.pilot.jsonl `
  --output evals/results/preflight-deepseek-v4-flash-v1 `
  --repeats 1 `
  --timeout 600

uv run python -m evals.validate_preflight_results `
  --output evals/results/preflight-deepseek-v4-flash-v1 `
  --write-report evals/results/preflight-deepseek-v4-flash-v1/preflight_validation.json
```

### deepseek-v4-flash 并发对照v2

第6阶段完成后，使用两份配置进行单变量对照：

- `eval_config.deepseek-v4-flash-serial-v2.yaml`：`RUN_TASK_CONCURRENCY=1`；
- `eval_config.deepseek-v4-flash-concurrent-v2.yaml`：`RUN_TASK_CONCURRENCY=3`。

模型、问题集、搜索服务、超时、全局并发上限和请求并发保持一致。Runner会在批次
开始前读取 `/evaluation/runtime-config`；实际后端配置与冻结配置不一致时立即退出，
不产生不可比较结果。

串行六题预评测：

```powershell
$env:RUN_TASK_CONCURRENCY = "1"
uv run python -m evals.runner `
  --config evals/eval_config.deepseek-v4-flash-serial-v2.yaml `
  --dataset evals/dataset.pilot.jsonl `
  --output evals/results/pilot-deepseek-v4-flash-serial-v2 `
  --repeats 1 `
  --timeout 900
```

并发六题预评测需要以 `RUN_TASK_CONCURRENCY=3` 重启后端，再执行：

```powershell
uv run python -m evals.runner `
  --config evals/eval_config.deepseek-v4-flash-concurrent-v2.yaml `
  --dataset evals/dataset.pilot.jsonl `
  --output evals/results/pilot-deepseek-v4-flash-concurrent-v2 `
  --repeats 1 `
  --timeout 900
```

预评测验收后，将数据集替换为 `evals/dataset.jsonl` 并保留配置中的3次重复，分别
写入新的正式输出目录。禁止覆盖qwen3.7-max基线或旧DeepSeek预评测。

v2对照属于持久化、并发治理和可观测性完成后的新基线，旧v1结果只保留为历史兼容性证据。

2026-08-11已完成串行与并发各72次正式运行。使用下列命令验收覆盖、事件、报告、汇总、冻结配置和敏感信息：

```powershell
uv run python -m evals.validate_batch_results `
  --dataset evals/dataset.jsonl `
  --output evals/results/baseline-deepseek-v4-flash-serial-v2 `
  --expected-repeats 3 `
  --timeout 900

uv run python -m evals.validate_batch_results `
  --dataset evals/dataset.jsonl `
  --output evals/results/baseline-deepseek-v4-flash-concurrent-v2 `
  --expected-repeats 3 `
  --timeout 900
```

两组均有67/72次严格成功。5个问题/重复配对受到主机休眠的墙钟污染；原始记录全部保留，只有明确标注的67对耗时敏感性分析排除这些配对。

Runner 会为每次运行写入：

- `events/<run_id>.jsonl`：收到后立即刷新的 SSE 事件；
- `reports/<run_id>.md`：最终报告；
- `runs/<run_id>.json`：成功或失败的单次结构化结果；
- `batch_summary.json`：当前目录全部终态结果的聚合指标。

冻结批次结束后，不重新调用Agent即可离线审计成功运行的来源：

```powershell
uv run python -m evals.source_audit `
  --runs-dir evals/results/baseline-qwen37-max-v1/runs `
  --output evals/results/baseline-qwen37-max-v1/source_audit `
  --concurrency 10 `
  --timeout 10 `
  --manual-sample-size 5
```

检查结果逐条写入`accessibility_checks.jsonl`并支持断点续跑；`manual_review_queue.jsonl`只生成空标注模板，不能把自动可访问性当成人工有效性。

在冻结报告上执行可复现的引用落点辅助审阅：

```powershell
uv run python -m evals.manual_source_review `
  --queue evals/results/baseline-qwen37-max-v1/source_audit/manual_review_queue.jsonl `
  --reports-dir evals/results/baseline-qwen37-max-v1/reports `
  --output evals/results/baseline-qwen37-max-v1/source_audit/manual_review_assisted.jsonl `
  --summary evals/results/baseline-qwen37-max-v1/source_audit/manual_review_assisted_summary.json
```

该命令只在URL自动可访问且最终报告正文存在对应引用时标记`valid=true`，并固定写入`review_method=codex_assisted_citation_grounded_review`和`human_verified=false`。它是人工复核的预标注，不是人工有效来源比例。

第7天报告产物：

- `baseline_report_deepseek_v4_flash_v2.md`：144次对照评测的正式技术报告；
- `baseline_report_deepseek_v4_flash_v2.html`：由标准报告构建器生成的自包含HTML；
- `baseline_comparison_deepseek_v4_flash_v2.json`：原始指标、67对敏感性分析和来源审计清单；
- `optimization_backlog_deepseek_v4_flash_v2.json`：基于本轮证据排序的优化清单；
- `resume_metrics_deepseek_v4_flash_v2.md`：可用于简历的量化表述和使用边界；
- `baseline_report_qwen37_max_v1.md`：完整15节基线报告；
- `baseline_report_qwen37_max_v1_artifact.json`：通过Data Analytics校验的可视化报告；
- `optimization_backlog_qwen37_max_v1.json`：按影响和工作量排序的P0–P3清单；
- `resume_metrics_qwen37_max_v1.md`：可直接用于简历的量化表述和边界说明。

`backend/scripts/run_live_e2e.py` 仍用于端到端功能验收；其 `passed` 门槛与正式评测的 `run_success` 指标用途不同。

## 安全要求

- 不提交 `.env`、API Key、访问令牌或完整私有 Base URL。
- 配置文件只记录密钥对应的环境变量名称。
- 不使用公司内部数据、个人隐私或未脱敏内容作为评测问题。
- 原始网页和模型输出如果包含敏感信息，不应进入公开仓库。

## 第二天完成判定

- 单题可绕过前端直接调用后端 SSE 接口；
- 成功、HTTP失败、超时和不完整SSE都能形成终态记录；
- 单题失败不终止后续问题；
- 每题完成后立即原子写入结果并更新批次汇总；
- 再次运行默认跳过已有 `run_id`；
- Ctrl+C 后已经写入的结果保持有效；
- 运行产物和敏感凭据不会提交到 Git。

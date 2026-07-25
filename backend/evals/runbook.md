# 评测 Runner 冻结运行手册

本手册冻结 `eval-runner-v1` 的启动方式、预评测命令、验收命令和输出目录。正式基线运行前，必须先让六题预评测通过。

## 1. 前置条件

在仓库根目录确认代码版本和数据集：

```powershell
git status --short
git rev-parse "eval-baseline-v0^{commit}"
git rev-parse "eval-dataset-v1^{commit}"

cd backend
uv sync --group dev
uv run python -m evals.validate_formal_dataset `
  --dataset evals/dataset.jsonl
```

未跟踪或未提交的个人实验文件不应加入评测提交。运行期间关闭系统自动睡眠，保持网络节点、模型、搜索后端和 `eval_config.yaml` 不变。

## 2. 启动后端

在第一个终端进入 `backend`：

```powershell
uv run uvicorn src1.main:app --host 127.0.0.1 --port 8000
```

启动日志必须与冻结配置一致：

- 模型：`qwen3.7-plus`；
- 搜索：`tavily`；
- `max_loops=3`；
- `fetch_full_page=False`；
- `tool_calling=False`；
- `task_summary_timeout=150`；
- `report_timeout=150`。

日志只能确认密钥“已配置”，不能输出真实密钥。

## 3. 执行六题预评测

在第二个终端进入 `backend`：

```powershell
uv run python -m evals.runner `
  --dataset evals/dataset.pilot.jsonl `
  --output evals/results/preflight-v1 `
  --repeats 1 `
  --timeout 600
```

首次运行不要添加 `--check-sources`，避免外部URL探测时间混入 Agent 耗时。默认启用断点续跑；重复执行相同命令会跳过已有终态JSON。需要重新验证修复版本时使用新的目录，例如 `preflight-v2`，不要覆盖原始失败证据。

## 4. 自动验收

批次结束后执行：

```powershell
uv run python -m evals.validate_preflight_results `
  --output evals/results/preflight-v1 `
  --write-report evals/results/preflight-v1/preflight_validation.json
```

验收器检查：

- 六道题均存在唯一终态JSON；
- `todo_list`、`task_status`、`sources`、`task_summary_chunk`、`final_report`、`done` 事件完整；
- `done` 是最后一个事件；
- 子任务均进入 `completed`、`skipped` 或 `error` 终态；
- 报告文件非空，并与 `final_report` 事件逐字一致；
- URL能从 `sources` 事件重新提取，数量与结果JSON一致；
- 单题成功判定可以按冻结公式复算；
- 批次完成率、平均耗时和Nearest Rank P95可独立复算；
- 所有产物未匹配常见API Key、Bearer Token和Secret模式。

验收器不判断来源内容是否真正支持报告观点。URL可访问性和人工来源有效性在正式评测阶段单独执行。

## 5. 输出目录

```text
evals/results/preflight-v1/
├── batch_summary.json
├── preflight_validation.json
├── events/
│   └── <run_id>.jsonl
├── reports/
│   └── <run_id>.md
└── runs/
    └── <run_id>.json
```

运行产物受 `.gitignore` 保护，不提交仓库。可提交的冻结证据是 `preflight_manifest.json`，其中记录运行命令、数据集哈希、汇总结果、产物哈希和已知限制。

## 6. 缺陷处理规则

- Runner 缺陷：先保留原输出目录，增加失败测试，只修改 `backend/evals`，再用新输出目录验证。
- Agent 缺陷：记录为基线结果，不为了提高预评测分数而修改 Agent、Prompt 或正式问题。
- 外部依赖异常：保留超时和失败记录，不删除、不选择性重跑。
- 环境变化：模型、搜索后端、数据集或关键超时发生变化时创建新基线版本，不能移动旧标签。

## 7. 正式评测命令

六题预评测通过并冻结 Runner 后，正式24题使用：

```powershell
uv run python -m evals.runner `
  --dataset evals/dataset.jsonl `
  --output evals/results/baseline-v1 `
  --repeats 1 `
  --timeout 600
```

正式批次仍然串行运行。需要三次重复实验时，应另建输出目录并显式设置 `--repeats 3`，不能与单次正式基线混在同一目录。

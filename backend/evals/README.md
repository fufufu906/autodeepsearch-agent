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
| `dataset.jsonl` | 计划中的正式评测问题集，第二阶段创建 |
| `results/raw/` | 原始运行结果，不提交到 Git |
| `runtime/` | 临时日志、笔记和中间产物，不提交到 Git |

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

## 与现有验收脚本的关系

`backend/scripts/run_live_e2e.py` 已经能够采集 SSE 事件、任务状态、报告、错误和总耗时，可作为正式 Runner 的基础，但其当前 `passed` 字段是端到端验收门槛，不是本目录定义的正式评测成功指标。

正式 Runner 需要进一步实现：

- 将任务成功阈值从“简单多数”改为完成比例至少 `0.80`；
- 在 Notes 关闭时，不以笔记文件是否创建作为成功条件；
- 记录明确的结束原因、异常代码、来源和 Token 字段；
- 支持批次结果聚合、P95、断点继续和人工来源标注。

## 安全要求

- 不提交 `.env`、API Key、访问令牌或完整私有 Base URL。
- 配置文件只记录密钥对应的环境变量名称。
- 不使用公司内部数据、个人隐私或未脱敏内容作为评测问题。
- 原始网页和模型输出如果包含敏感信息，不应进入公开仓库。

## 完成判定

第一天下午的指标定义工作只有在以下条件全部满足时才算完成：

- 每个指标都有明确的分子、分母和缺失值处理方式；
- 成功、失败、降级和异常可以同时被一致地描述；
- P95算法、来源去重规则和人工抽检规则固定；
- 三份示例JSON能够被标准JSON解析器读取；
- 任意实现者仅依据文档即可得到相同计算结果。

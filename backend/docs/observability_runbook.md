# 可观测性运行手册

## 目标与边界

本项目使用进程内指标和结构化日志证明运行状态，不依赖 Prometheus 或 Grafana。聚合指标在进程重启后清零；任务、报告和 Checkpoint 仍由数据库持久化。需要长期趋势时，再将相同事件接入外部指标或日志平台。

标识符语义以 [observability_contract.md](observability_contract.md) 为准：`run_id` 标识业务任务，`thread_id` 标识 LangGraph 检查点，`trace_id` 标识一次 HTTP 执行尝试。恢复同一任务时 `run_id/thread_id` 不变，`trace_id` 更新。

## 配置

```dotenv
LOG_FORMAT=json
LOG_LEVEL=INFO
ENABLE_TOKEN_ESTIMATION=true
MODEL_PRICING_CONFIG=./config/model_pricing.json
```

本地开发可使用 `LOG_FORMAT=console`；容器默认使用 JSON。价格表必须显式维护版本、币种和模型单价。模型未配置价格时，费用返回 `null`，不会猜测。

## 查询接口

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-RestMethod http://127.0.0.1:8000/health/ready
Invoke-RestMethod http://127.0.0.1:8000/metrics/runtime
Invoke-RestMethod http://127.0.0.1:8000/research/runs/<run_id>/metrics
```

- `/health/live`：进程正在响应，不检查依赖。
- `/health/ready`：应用仍接收请求，且 Repository、Checkpointer 可用。
- `/metrics/runtime`：节点、工具、运行、LLM、Token、费用和并发聚合值。
- `/research/runs/{run_id}/metrics`：指定任务的进程内执行与消耗明细；进程重启后可能返回空结果。

每个 HTTP 响应都带 `X-Trace-ID`。合法的客户端 `X-Trace-ID` 会被沿用，非法值由服务端替换。排障时先取得响应头中的 `trace_id`，再检索同值日志；研究任务继续按 `run_id` 聚合。

## 指标解释

- 节点耗时：按 `node/status` 聚合次数、总耗时、平均耗时和最大耗时。
- 工具调用：按 `tool/provider/status` 聚合；搜索重试会逐次计数。
- LLM：按 `operation/provider/model/status` 聚合请求和消耗。
- Token 来源 `provider` 表示接口真实 usage；`estimated` 只写 `estimated_tokens`；`unavailable` 表示既无真实 usage 又未启用估算。
- 费用只由 `backend/config/model_pricing.json` 计算。修改价格表时应评审并提交 Git。
- `trace_id/run_id/URL/问题文本/异常原文` 不作为聚合标签，避免高基数和敏感数据泄漏。

## 常用排障顺序

1. 查看 `/health/ready`，判断是应用故障还是研究任务故障。
2. 用客户端收到的 `trace_id` 检索 `request_started`、`request_finished` 和错误事件。
3. 用 `run_id` 查询业务状态、Checkpoint 历史和 `/metrics` 明细。
4. 比对 `node_started/node_completed`，定位未结束节点。
5. 检查 `retry_scheduled`、工具状态和 Token 来源，区分搜索、模型、资源等待与超时。
6. 只有在日志脱敏后仍不足以定位时，才在隔离环境临时提高日志级别；禁止记录 Prompt、网页正文、Authorization、Cookie 或数据库密码。

## 安全验证

自动化测试覆盖 API Key、Authorization、Cookie、数据库 URL 密码、查询参数密钥、Windows 本地路径和嵌套对象脱敏。SSE 工具事件只保留白名单元数据，结果被截断和脱敏，网页正文不会进入日志或指标。

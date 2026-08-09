# 可观测性契约

## 标识符

- `run_id`：一次研究任务的业务标识，首次执行和恢复执行保持不变。
- `thread_id`：LangGraph Checkpointer标识；当前阶段字段独立，但值等于`run_id`。
- `trace_id`：一次HTTP执行尝试的链路标识。恢复会创建新的`trace_id`。
- 不增加重复的`request_id`概念；HTTP响应使用`X-Trace-ID`、`X-Run-ID`和`X-Thread-ID`。
- 客户端提供的`X-Trace-ID`只接受1–128位字母、数字、点、下划线和连字符；非法值由服务端替换。

## 结构化事件

部署环境使用JSON日志，开发环境可使用console格式。固定事件包括：

`request_started`、`request_finished`、`run_created`、`node_started`、
`node_completed`、`tool_call_started`、`tool_call_completed`、
`llm_usage_recorded`、`retry_scheduled`、`cancel_requested`、
`run_interrupted`和`run_completed`。

研究相关日志必须包含`trace_id/run_id`；节点事件增加`node/status/duration_ms`，
工具事件增加`tool/provider/status/duration_ms`。问题文本、Prompt、网页正文、URL查询
参数和异常原文不得作为指标标签。

## Token与费用

- Provider提供usage时记录`prompt_tokens/completion_tokens/total_tokens`，来源标记为`provider`。
- Provider未提供usage时只记录`estimated_tokens`，来源标记为`estimated`。
- 估算值绝不写入`total_tokens`。
- 费用只根据受版本控制的价格配置计算；未知模型价格返回`null`，禁止猜测。
- 重试产生的调用也计入消耗。

## 脱敏边界

日志、HTTP错误、SSE错误、Checkpoint和业务投影不得包含API Key、Authorization、
Cookie、数据库密码、带密钥的查询参数、完整Prompt、完整网页正文或内部堆栈。客户端错误
只返回稳定错误码、通用消息、`trace_id`和必要的`run_id`。

## 指标基数

指标标签只允许有限集合，例如`node/tool/provider/model/operation/status/reason`。
`trace_id`、`run_id`、任务标题、URL和异常消息只进入日志或按run查询的进程内诊断数据，
不得成为聚合指标标签。

# Evaluation Metrics Definition

本文档定义 Auto DeepSearch 基线评测的统一计算口径。除非提升 `schema_version` 并重新建立基线，否则正式评测期间不得改变这些定义。

## 1. 评测基本单位

一次运行尝试从 Runner 为问题生成唯一 `run_id`、启动计时并准备发送 HTTP 请求时开始。

下列情况计入 `total_run_count`：正常完成、HTTP错误、SSE中断、请求或流程超时，以及Planner、搜索、摘要或最终报告失败。请求发出前由操作人员主动取消的任务不计入正式批次，相同 `run_id` 不得重复计数。

## 2. 运行成功与完成率

### 2.1 单次运行成功

单次运行必须同时满足：

```text
task_count >= 3
AND task_completion_ratio >= 0.80
AND received_final_report == true
AND final_report_nonempty == true
AND received_done == true
```

其中：

```text
task_completion_ratio = completed_task_count / task_count
```

当 `task_count == 0` 时，`task_completion_ratio` 固定为 `0.0`，`run_success` 固定为 `false`。阈值采用 `>= 0.80`，正好80%视为通过。

| 任务数 | 最小 completed 数 |
| ---: | ---: |
| 3 | 3 |
| 4 | 4 |
| 5 | 4 |

收到 `done` 只代表服务端关闭事件流，不能单独证明运行成功。流程级 `error`、任务 `error`、任务 `skipped` 和降级报告分别记录，不通过删除失败数据来提高成功率。

### 2.2 批次运行完成率

```text
run_completion_rate = successful_run_count / total_run_count
```

当 `total_run_count == 0` 时，该指标为 `null`。

### 2.3 批次子任务完成率

采用微平均：

```text
task_completion_rate = sum(completed_task_count) / sum(task_count)
```

当全部运行均没有生成任务时，该指标为 `null`。不得先计算每次运行比例再取算术平均作为正式任务完成率。

## 3. 耗时

持续时间使用 `time.perf_counter()` 计算；ISO 8601时间仅用于审计和展示。

开始点为Runner发送请求前。结束点按以下优先级确定：收到 `done`、HTTP连接关闭、请求异常、Runner总超时、操作人员取消。

`duration_end_reason`允许值：

```text
done
connection_closed
request_error
timeout
cancelled
```

失败、异常和超时运行仍记录 `duration_seconds`，并进入正式批次的平均耗时与P95。

### 3.1 平均耗时

```text
average_duration_seconds = sum(duration_seconds) / total_run_count
```

该指标包含成功与失败运行。可以额外报告成功运行和失败运行的平均耗时，但不得用它们替代总体平均值。

### 3.2 P95耗时

采用 Nearest Rank：

```text
sorted_values = sort(duration_seconds ascending)
rank = ceil(0.95 * len(sorted_values))
p95 = sorted_values[rank - 1]
```

当没有运行时P95为 `null`；只有一个运行时P95等于该运行耗时。24个样本时取升序排列后的第23个值。

所有报告必须注明：

> 当前P95为小规模评测集上的基线指标，不代表生产环境SLA。

## 4. 来源指标

### 4.1 URL归一化与去重

在一次运行内，先将URL归一化，再按归一化结果去重：

- Scheme与Host转为小写；
- 删除Fragment；
- 删除HTTP的80端口和HTTPS的443端口；
- 删除 `utm_source`、`utm_medium`、`utm_campaign`、`utm_term`、`utm_content`；
- 剩余查询参数按名称和值排序；
- 保留可能改变页面内容的业务查询参数；
- 同一归一化URL在一次运行中只计一次。

跨运行不去重，因为每次运行都需要独立评估来源行为。

### 4.2 自动可访问来源比例

使用HTTP GET、允许重定向、单次请求超时10秒。仅对网络错误、超时和5xx最多重试一次，每次尝试均记录。

最终状态码为200至399时 `accessible=true`。DNS失败、连接失败、SSL错误、重定向循环、4xx和5xx均判定为不可访问。

单次运行：

```text
accessible_source_ratio = accessible_source_count / unique_source_count
```

当 `unique_source_count == 0` 时，该运行比例为 `null`，并增加 `runs_without_sources`。

批次采用微平均：

```text
accessible_source_ratio = sum(accessible_source_count) / sum(unique_source_count)
```

### 4.3 人工有效来源比例

每次运行最多抽检5个唯一来源；不足5个时全部检查。为保证复现性，将来源按 `sha256(question_id + canonical_url)` 升序排列，取前5个。

标注字段：

- `accessible`：标注时网页可以访问并读取主要内容；
- `relevant`：内容与研究问题或对应子任务直接相关；
- `supports_claim`：正文能够直接支持记录的具体报告观点；
- `duplicate`：与本次运行的另一来源属于相同内容、转载或镜像；
- `official_or_primary`：官方文档、论文原文、政府、公司公告、项目仓库或第一手数据。

有效来源定义：

```text
valid = accessible AND relevant AND supports_claim AND NOT duplicate
```

`official_or_primary`作为诊断字段，不是有效性的强制条件。每条标注必须包含 `claim_text`，不能只根据报告主题判断支持关系。

```text
manually_valid_source_ratio = manually_valid_source_count / manually_checked_source_count
```

当没有可抽检来源时，该比例为 `null`。

## 5. Token与字符消耗

一次运行的真实Token包含Planner、全部任务摘要、Reporter以及所有重试调用：

```text
prompt_tokens = sum(all_llm_calls.prompt_tokens)
completion_tokens = sum(all_llm_calls.completion_tokens)
total_tokens = prompt_tokens + completion_tokens
```

重试调用产生的Token属于真实成本，必须计入。

`token_measurement_method`允许值：

```text
provider_usage
model_tokenizer
char_estimate_v1
unavailable
```

只有全部LLM调用均获得真实usage时，`token_measurement_complete`才为 `true`。不完整Token不得进入真实Token平均值。

当无法取得真实usage但能取得全部Prompt和Response文本时，`char_estimate_v1`定义为：

```text
estimated_tokens = CJK字符数 + ceil(非CJK字符数 / 4)
```

估算值只能写入 `estimated_tokens`，不能写入 `total_tokens`。如果只掌握最终报告长度，Token统计方法必须为 `unavailable`，因为最终报告不能代表完整调用成本。

Runner在收到 `run_created` 后保存后端UUID，并在研究结束后读取
`/research/runs/{run_id}/metrics`。如果一次运行同时包含Provider usage和估算值，
可以保留两组部分数据，但 `token_measurement_complete` 必须为 `false`，该运行不得进入
真实Token平均值。

### 5.1 费用

费用只能根据受版本控制的价格表计算。只有每次LLM请求都获得已验证价格时，才设置：

```text
cost_measurement_complete = true
cost_usd = 本次运行全部LLM请求费用之和
```

未知模型价格、部分请求缺少usage或混合估算时，`cost_usd`为`null`。零费用和未知费用
不得混为一谈。

## 6. 异常率

### 6.1 运行异常率

以下任一条件成立时，`run_has_unrecovered_exception=true`：

- HTTP状态不是2xx；
- 收到流程级 `error` 事件；
- HTTP客户端抛出异常；
- Runner总超时；
- SSE结束但未收到 `done`；
- 后端日志包含未捕获异常。

```text
run_exception_rate = unrecovered_exception_run_count / total_run_count
```

任务级错误如果被工作流隔离并继续生成最终报告，不自动计为运行级未恢复异常。

### 6.2 任务异常率

```text
task_failure_count = error_task_count + skipped_task_count
task_exception_rate = sum(task_failure_count) / sum(task_count)
task_error_rate = sum(error_task_count) / sum(task_count)
task_skipped_rate = sum(skipped_task_count) / sum(task_count)
```

`error`表示执行失败，`skipped`通常表示搜索结果为空，两者必须分别保留。

## 7. 异常分类

一次运行可以记录多个异常。每条异常至少包含 `scope`、`code`、`message`、`recovered`，任务级异常还必须包含 `task_id`。

| code | scope | 判定规则 |
| --- | --- | --- |
| `planner_parse_error` | run | Planner输出无法解析并触发Fallback |
| `search_empty` | task | 搜索调用正常结束但结果列表为空 |
| `search_timeout` | task | 搜索超过搜索超时 |
| `search_exception` | task | 搜索发生其他异常 |
| `summary_timeout` | task | 摘要超过 `task_summary_timeout` |
| `summary_exception` | task | 摘要发生其他异常 |
| `report_timeout` | run | Reporter超过 `report_timeout` |
| `report_exception` | run | Reporter发生其他异常 |
| `sse_incomplete` | run | SSE连接结束但没有 `done` |
| `unknown` | run或task | 无法归类的异常 |

降级报告必须通过 `final_report.degraded` 单独记录。异常被降级策略处理时 `recovered=true`，但异常记录不得删除。

## 8. SSE字段映射

| 指标字段 | SSE来源 |
| --- | --- |
| `task_count` | `todo_list.tasks` |
| 任务最终状态 | 每个 `task_status.status` 的最后一个值 |
| 来源 | `sources.latest_sources` |
| 最终报告 | `final_report.report` |
| 降级状态 | `final_report.degraded` |
| 流程错误 | `error.detail` |
| 正常结束 | `done` |

如果同一任务出现多个状态事件，以事件流中的最后状态作为最终状态。收到多个 `final_report` 或多个 `done` 属于协议异常，应记录为 `unknown`，但分别使用最后一个报告和第一次 `done` 作为持续时间结束点。

## 9. 手工验算案例

### 案例A：80%任务完成

5个任务中4个 `completed`、1个 `skipped`，最终报告非空且收到 `done`：

```text
task_completion_ratio = 4 / 5 = 0.80
run_success = true
task_failure_count = 1
```

### 案例B：收到done但任务不足

4个任务中3个 `completed`、1个 `error`，最终报告非空且收到 `done`：

```text
task_completion_ratio = 3 / 4 = 0.75
run_success = false
```

### 案例C：SSE不完整

5个任务全部 `completed`，最终报告非空，但连接结束前没有 `done`：

```text
run_success = false
run_has_unrecovered_exception = true
error_code = sse_incomplete
duration_end_reason = connection_closed
```

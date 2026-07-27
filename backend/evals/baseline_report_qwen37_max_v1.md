# AutoDeepSearch Agent qwen3.7-max 基线评测报告

> 基线 ID：`eval-baseline-qwen37-max-v1`
> 评测窗口：2026-07-26 19:18:40 至 23:07:47（Asia/Shanghai）
> 报告日期：2026-07-27
> 结论状态：已完成端到端可靠性基线，但不具备完整模型质量对比资格

## 1. 评测环境

本次评测使用 DashScope 提供的 `qwen3.7-max`，温度为 0，搜索服务为 DuckDuckGo，开启全文抓取，最大研究循环为 3。Runner 单并发执行，每题超时 600 秒，共运行 `24 道问题 × 3 次重复 = 72 次`。

正式命令：

```powershell
cd "E:\autodeepsearch agent\backend"
uv run python -m evals.runner `
  --config evals/eval_config.qwen37-max-v1.yaml `
  --dataset evals/dataset.jsonl `
  --output evals/results/baseline-qwen37-max-v1 `
  --repeats 3 `
  --timeout 600
```

## 2. Git 和数据集版本

| 项目 | 冻结值 |
|---|---|
| 基线 Git 提交 | `cd804eb2bc2e1c5c2c6c7da211e7c5e1d38b0222` |
| 基线标签 | `eval-baseline-qwen37-max-v1` |
| Runner 标签 | `eval-runner-v1` |
| 结果标签 | `eval-baseline-qwen37-max-v1-results` |
| 数据集版本 | `eval-dataset-v1` |
| 数据集 SHA-256 | `1302604905a1b9880767e7f06a3107bc20d940468c616dccee5f69720e64e55a` |
| 配置 SHA-256 | `e49de03fe889678fe9a6af4bd243ee16f8d694dd9d65bd159d0122ebd9d9cf2e` |

72 个终态 JSON、72 个事件文件、72 个报告文件均存在；24 道题均恰好有 3 次运行，且敏感信息扫描通过。

## 3. 问题集构成

问题集包含技术对比、最新技术动态、产品调研、学术研究、商业分析、事实核查 6 类，每类 4 题。难度为 easy 6 题、medium 12 题、hard 6 题。所有问题均可通过公开互联网回答；涉及时间敏感信息的问题使用冻结日期，而非“目前”或“最新”等漂移表达。

## 4. 运行完成率

运行成功数为 24，失败数为 48：

```text
运行完成率 = 24 / 72 = 33.33%
```

前两个类别共 24 次全部成功；从 `product001_001` 开始，DashScope 免费额度耗尽，其余 48 次均在 Planner 调用阶段返回 HTTP 403 `AllocationQuota.FreeTierOnly`。因此，33.33%反映本次端到端运行的实际可靠性，但不能解释为 qwen3.7-max 的正常任务完成能力。

## 5. 子任务完成率

成功创建的子任务共 102 个，全部进入 `completed`：

```text
条件子任务完成率 = 102 / 102 = 100%
```

该指标只针对“已经成功进入 Planner 并创建子任务”的运行。48 次额度失败运行均为 0 个子任务，所以 100%不能代替端到端完成率，也不能掩盖 Planner 前置失败。

## 6. 平均耗时

冻结口径要求失败任务也参与计算：

```text
全部72次平均耗时 = 63.198秒
成功24次诊断平均耗时 = 187.752秒
```

全部运行平均耗时被 48 次约 1 秒结束的额度失败显著拉低。进行模型性能比较时，应使用新基线的全量正常运行数据；成功子集 187.752 秒仅作为本次故障诊断参考。

## 7. P95 耗时

```text
全部72次 P95 = 207.626秒
成功24次诊断 P95 = 225.331秒
```

这是小规模评测集的经验分位数，不是生产 SLA。全部运行 P95 同样受到系统性失败分布影响；跨模型延迟比较必须重新完成不受额度故障污染的 72 次运行。

## 8. 来源可访问率

24 次成功运行共产生 430 个按运行计数的唯一 URL，其中 349 个返回 HTTP 2xx/3xx：

```text
来源可访问率 = 349 / 430 = 81.16%
```

状态分布为：HTTP 200 共 347、202 共 2、402 共 1、403 共 69、429 共 6、503 共 2、传输错误 3。技术对比类为 77.46%，技术动态类为 84.79%。`medium.com` 的 27 次检查全部返回 403，可能是反爬限制，不能直接解释为内容失效。

## 9. 人工有效来源比例

真正的人工逐页复核尚未完成，因此正式的“人工有效来源比例”保持为空，不能伪造。

为了给优化提供方向，已对每个成功运行确定性抽样 5 条来源，共 120 条，完成 Codex 辅助的引用落点审阅：

```text
辅助有效来源比例 = 57 / 120 = 47.50%
```

辅助有效的严格条件为：自动访问通过、URL在最终报告参考文献中出现、正文存在对应引用、且不是同一规范化 URL。120 条中 95 条可访问、67 条形成正文引用、57 条同时满足有效条件。该结果是可复现代理指标，不等同于人类逐页确认“原文确实支持观点”；人工复核可在 `manual_review_assisted.jsonl` 上逐条签字或修正。

## 10. Token 可用情况

当前模型集成未对所有调用完整暴露 `prompt_tokens`、`completion_tokens` 和 `total_tokens`，Runner 也没有稳定取得输入输出字符数。因此本基线的 Token 指标为“不可用”，未使用估算值冒充真实 usage。

## 11. 异常率与异常分布

```text
未恢复异常运行数 = 48
运行异常率 = 48 / 72 = 66.67%
任务异常率 = 0 / 102 = 0%（仅针对已创建任务）
```

48 个未恢复异常均来自同一外部故障：DashScope HTTP 403 `AllocationQuota.FreeTierOnly`。Runner 当前把该错误归为 `unknown`，说明异常分类需要增加 provider quota 类型。此外，24 个成功运行中有 2 个报告被标记为 degraded，说明报告生成阶段仍需单独监控降级和恢复路径。

## 12. 典型成功案例

`eval-baseline-qwen37-max-v1_tech001_001`：

- 4 个子任务全部完成；
- 收到非空 `final_report` 和 `done`；
- 报告长度 5,107 字符；
- 提取 18 个唯一来源；
- 耗时 200.020 秒；
- 无未恢复异常，报告未降级。

该案例证明 Runner 能完整记录 Planner、任务状态、来源、报告和终态事件，并按冻结成功定义计算结果。

## 13. 典型失败案例

`eval-baseline-qwen37-max-v1_product001_001`：

- Planner 首次模型调用返回 HTTP 403；
- 0 个子任务、0 个来源、无最终报告；
- 收到 `done`，但不满足运行成功定义；
- 耗时 1.025 秒；
- 原始 provider 错误被保留，`run_success=false`。

该案例证明“收到 done”不能等同于成功，也暴露了批处理缺少系统性故障熔断：首个明确额度错误后，Runner 仍继续产生 47 个同类失败记录。

## 14. 当前局限

1. 仅技术对比与技术动态两类在额度耗尽前完成，另外四类没有模型质量数据。
2. 全量平均耗时和 P95 被快速失败污染，不能用于正常延迟比较。
3. 100%子任务完成率是条件指标，未覆盖 Planner 前失败。
4. 来源访问检查中的 403/429可能是反爬或限流，不等同于链接无效。
5. 47.50%是 Codex 辅助引用审阅率，不是人工语义核验率。
6. Token usage 不可用。
7. 24 个成功样本不足以建立生产 SLA，也无法覆盖六类任务。
8. 两个成功报告出现降级，需要进一步定位报告超时或恢复行为。

## 15. 下一阶段优化建议

优化项按“影响 × 工作量”排序，详细验收标准见 `optimization_backlog_qwen37_max_v1.json`。

| 优先级 | 优化项 | 依据 |
|---|---|---|
| P0 | Provider 额度预检、系统性错误熔断 | 首个额度失败后又产生 47 次同类失败 |
| P0 | SSE/报告终态完整性与超时恢复 | 端到端成功依赖 final_report 与 done |
| P1 | Provider 错误分类与可观测性 | 48 次额度错误当前均被归为 unknown |
| P1 | 报告降级原因埋点与恢复测试 | 24 个成功运行中有 2 个 degraded |
| P1 | 来源质量排序、官方来源约束与去重 | 可访问率81.16%，辅助有效率47.50% |
| P2 | 真实 Token usage 埋点 | 当前无法衡量成本与上下文效率 |
| P2 | 可靠性稳定后再增加并发 | 单并发正常成功平均187.752秒 |
| P3 | UI 展示与非核心交互 | 不影响基线可信度和核心成功率 |

下一轮应先解决额度与熔断问题，再创建新的 baseline ID，从头运行全部72次；不能在原基线中选择性覆盖失败记录。

## 可复现性与交付物

- 冻结问题集：`backend/evals/dataset.jsonl`
- 72 次运行：`backend/evals/results/baseline-qwen37-max-v1/runs/`
- 汇总：`backend/evals/results/baseline-qwen37-max-v1/batch_summary.json`
- 自动来源检查：`source_audit/accessibility_checks.jsonl`
- 辅助来源标注：`source_audit/manual_review_assisted.jsonl`
- 辅助标注汇总：`source_audit/manual_review_assisted_summary.json`
- 基线清单：`backend/evals/baseline_qwen37_max_v1_manifest.json`
- 来源审计清单：`backend/evals/source_audit_qwen37_max_v1_manifest.json`
- 优化清单：`backend/evals/optimization_backlog_qwen37_max_v1.json`
- 简历量化数据：`backend/evals/resume_metrics_qwen37_max_v1.md`

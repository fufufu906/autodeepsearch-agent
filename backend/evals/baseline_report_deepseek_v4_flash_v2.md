# AutoDeepSearch Agent DeepSeek v4 Flash 正式基线报告

> 评测规模：24 道冻结问题 × 3 次重复 × 2 种并发配置 = 144 次运行
>
> Runner 提交：`c969ec51b49b3dcb2ae4cb83e1e1147d1d663e67`
>
> 数据集 SHA-256：`1302604905a1b9880767e7f06a3107bc20d940468c616dccee5f69720e64e55a`
>
> 报告日期：2026-08-11

## 技术摘要

串行与并发两组均有 67/72 次运行满足严格成功定义，完成率均为 93.06%；条件子任务完成率分别为 98.25% 和 98.24%。因此本轮证据支持“并发没有降低严格完成率”，但不支持提高完成率。

原始串行平均耗时为 300.032 秒，P95 为 385.080 秒；原始并发平均耗时为 913.617 秒，P95 为 217.115 秒。并发原始均值被 3 次主机休眠样本显著抬高，不可作为正常性能结论。

透明排除任一侧墙钟耗时超过 1800 秒的 5 个配对后，保留 67 对：并发在 60/67 对中更快，平均耗时从 181.460 秒降至 110.377 秒，下降 39.17%；中位数下降 40.89%，P95 下降 42.04%。这是环境敏感性分析，不替代 144 次原始结果。

## 评测环境与版本

- 模型：`deepseek-v4-flash`，OpenAI 兼容自定义 Provider。
- 搜索：Tavily；`fetch_full_page=false`；最大研究循环 3。
- 请求超时 900 秒；摘要与报告超时各 150 秒。
- 串行 `RUN_TASK_CONCURRENCY=1`；并发 `RUN_TASK_CONCURRENCY=3`。
- 全局上限：Search 8、LLM 4、阻塞线程 8。
- 24 道题覆盖 6 类，每类 4 题；easy 6、medium 12、hard 6。

## 运行与任务结果

| 指标 | 串行 | 并发 |
| --- | ---: | ---: |
| 严格成功运行 | 67/72（93.06%） | 67/72（93.06%） |
| 条件子任务完成率 | 337/343（98.25%） | 334/340（98.24%） |
| 原始平均耗时 | 300.032 秒 | 913.617 秒 |
| 原始中位数 | 167.569 秒 | 99.847 秒 |
| 原始 P95 | 385.080 秒 | 217.115 秒 |
| 真 Token 完整运行 | 67/72 | 69/72 |
| 完整 usage 子集平均 Token | 33049 | 32844 |

P95 使用 nearest-rank 算法，是小规模评测集指标，不是生产 SLA。

## 主机休眠污染与敏感性分析

超过 1800 秒的 5 条终态记录全部保留：串行 2 条，并发 3 条；其 `duration_end_reason=timeout`。由于 Python 进程在系统睡眠期间无法执行超时回调，恢复后墙钟一次性跃迁，导致持续时间超过 900 秒。敏感性分析只从耗时对比中排除对应的 5 个问题/重复配对，不从完成率、异常率或原始结果中删除。

| 67 对敏感性指标 | 串行 | 并发 | 变化 |
| --- | ---: | ---: | ---: |
| 平均耗时 | 181.460 秒 | 110.377 秒 | -39.17% |
| 中位数 | 165.417 秒 | 97.775 秒 | -40.89% |
| P95 | 324.686 秒 | 188.189 秒 | -42.04% |

## 来源审计

只审计成功运行产生的来源，跨运行 URL 按冻结口径分别计数。串行 1320 条中 1044 条返回 HTTP 2xx/3xx，可访问率 79.09%；并发 1290 条中 1036 条可访问，可访问率 80.31%。403 与 429 可能由反爬或限流导致，可访问失败不等于内容错误。

每个成功运行确定性抽取 3 条，共每组 201 条。Codex 辅助引用落点代理指标分别为 57/201（28.36%）和 37/201（18.41%）。该指标要求 URL 可访问且在最终报告正文存在对应引用；`human_verified=false`，不能称为人工语义有效率。

## 异常与典型案例

两组均有 5 次严格失败。串行失败包含 3 次搜索空结果/报告不足与 2 次休眠污染超时；并发失败包含 2 次搜索或报告错误与 3 次休眠污染超时。错误分类仍有 `unknown`，说明异常归因需要继续细化。

典型成功对比可选择任一未污染配对；典型失败记录和完整原始错误保存在各自 `runs/*.json`，没有删除或只重跑失败项。

## 局限与下一步

1. 144 次运行仍不足以建立生产 SLA。
2. 外部模型和搜索服务状态可能在串行、并发执行窗口间变化。
3. 5 个主机休眠样本使原始平均耗时不可直接比较；敏感性结果必须连同排除规则披露。
4. 来源可访问率不代表来源真实、相关或支持论点；真正的人工逐页复核尚未完成。
5. Token 只在 provider usage 完整的运行上求平均；费用因缺少已验证定价保持为空。

下一阶段按影响与工作量优先处理：P0 修复搜索空结果和报告降级路径、记录主机睡眠；P1 改善官方来源排序、引用落点和错误分类；P2 补充人工来源复核与价格配置。

## 可复现命令

```powershell
cd "E:\autodeepsearch agent\backend"

uv run python -m evals.runner --config evals/eval_config.deepseek-v4-flash-serial-v2.yaml --dataset evals/dataset.jsonl --output evals/results/baseline-deepseek-v4-flash-serial-v2 --repeats 3 --timeout 900
uv run python -m evals.runner --config evals/eval_config.deepseek-v4-flash-concurrent-v2.yaml --dataset evals/dataset.jsonl --output evals/results/baseline-deepseek-v4-flash-concurrent-v2 --repeats 3 --timeout 900

uv run python -m evals.validate_batch_results --dataset evals/dataset.jsonl --output evals/results/baseline-deepseek-v4-flash-serial-v2 --expected-repeats 3 --timeout 900
uv run python -m evals.validate_batch_results --dataset evals/dataset.jsonl --output evals/results/baseline-deepseek-v4-flash-concurrent-v2 --expected-repeats 3 --timeout 900
```

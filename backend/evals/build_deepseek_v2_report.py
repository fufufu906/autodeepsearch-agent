"""Build the frozen DeepSeek v4 Flash serial/concurrent comparison artifacts."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"
SERIAL_NAME = "baseline-deepseek-v4-flash-serial-v2"
CONCURRENT_NAME = "baseline-deepseek-v4-flash-concurrent-v2"
CATEGORY_LABELS = {
    "technology": "技术对比",
    "technology_trend": "技术动态",
    "product_research": "产品调研",
    "academic_research": "学术研究",
    "business_analysis": "商业分析",
    "fact_check": "事实核查",
}
HOST_SUSPEND_THRESHOLD_SECONDS = 1800.0


def read_json(path: Path) -> dict[str, Any]:
    """Read one UTF-8 JSON object."""
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    """Write one deterministic UTF-8 JSON artifact."""
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def load_runs(name: str) -> list[dict[str, Any]]:
    """Load every terminal run in a frozen result directory."""
    return [
        read_json(path)
        for path in sorted((EVALS / "results" / name / "runs").glob("*.json"))
    ]


def nearest_rank(values: list[float], percentile: float = 0.95) -> float:
    """Calculate a nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[math.ceil(percentile * len(ordered)) - 1]


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate the comparison metrics for a run subset."""
    durations = [float(row["duration_seconds"]) for row in rows]
    token_rows = [row for row in rows if row.get("token_measurement_complete")]
    return {
        "run_count": len(rows),
        "successful_run_count": sum(bool(row["run_success"]) for row in rows),
        "run_completion_rate": sum(bool(row["run_success"]) for row in rows)
        / len(rows),
        "total_task_count": sum(int(row["task_count"]) for row in rows),
        "completed_task_count": sum(int(row["completed_task_count"]) for row in rows),
        "task_completion_rate": sum(int(row["completed_task_count"]) for row in rows)
        / sum(int(row["task_count"]) for row in rows),
        "average_duration_seconds": sum(durations) / len(durations),
        "median_duration_seconds": statistics.median(durations),
        "p95_duration_seconds": nearest_rank(durations),
        "token_complete_run_count": len(token_rows),
        "average_total_tokens": (
            sum(int(row["total_tokens"]) for row in token_rows) / len(token_rows)
            if token_rows
            else None
        ),
        "unrecovered_exception_run_count": sum(
            bool(row["run_has_unrecovered_exception"]) for row in rows
        ),
    }


def file_sha256(path: Path) -> str:
    """Return a lowercase SHA-256 digest."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    """Build comparison, report, resume, backlog, and HTML input artifacts."""
    serial = load_runs(SERIAL_NAME)
    concurrent = load_runs(CONCURRENT_NAME)
    serial_by_key = {(row["question_id"], row["repeat_index"]): row for row in serial}
    concurrent_by_key = {
        (row["question_id"], row["repeat_index"]): row for row in concurrent
    }
    if set(serial_by_key) != set(concurrent_by_key) or len(serial_by_key) != 72:
        raise ValueError("expected 72 exact serial/concurrent pairs")

    contaminated = [
        {
            "mode": mode,
            "run_id": row["run_id"],
            "question_id": row["question_id"],
            "repeat_index": row["repeat_index"],
            "duration_seconds": row["duration_seconds"],
            "duration_end_reason": row["duration_end_reason"],
        }
        for mode, rows in (("serial", serial), ("concurrent", concurrent))
        for row in rows
        if float(row["duration_seconds"]) > HOST_SUSPEND_THRESHOLD_SECONDS
    ]
    excluded_keys = {
        (item["question_id"], item["repeat_index"]) for item in contaminated
    }
    clean_keys = sorted(set(serial_by_key) - excluded_keys)
    clean_serial = [serial_by_key[key] for key in clean_keys]
    clean_concurrent = [concurrent_by_key[key] for key in clean_keys]
    serial_clean_metrics = metrics(clean_serial)
    concurrent_clean_metrics = metrics(clean_concurrent)

    category_rows: list[dict[str, Any]] = []
    for category, label in CATEGORY_LABELS.items():
        serial_category = [row for row in clean_serial if row["category"] == category]
        concurrent_category = [
            row for row in clean_concurrent if row["category"] == category
        ]
        serial_avg = metrics(serial_category)["average_duration_seconds"]
        concurrent_avg = metrics(concurrent_category)["average_duration_seconds"]
        category_rows.extend(
            [
                {
                    "category": category,
                    "category_label": label,
                    "mode": "串行",
                    "pair_count": len(serial_category),
                    "average_duration_seconds": round(serial_avg, 3),
                },
                {
                    "category": category,
                    "category_label": label,
                    "mode": "并发",
                    "pair_count": len(concurrent_category),
                    "average_duration_seconds": round(concurrent_avg, 3),
                },
            ]
        )

    serial_audit = read_json(
        EVALS / "results" / SERIAL_NAME / "source_audit/source_audit_summary.json"
    )
    concurrent_audit = read_json(
        EVALS / "results" / CONCURRENT_NAME / "source_audit/source_audit_summary.json"
    )
    serial_review = read_json(
        EVALS
        / "results"
        / SERIAL_NAME
        / "source_audit/assisted_source_review_summary.json"
    )
    concurrent_review = read_json(
        EVALS
        / "results"
        / CONCURRENT_NAME
        / "source_audit/assisted_source_review_summary.json"
    )
    raw_serial = metrics(serial)
    raw_concurrent = metrics(concurrent)
    paired_wins = sum(
        concurrent_by_key[key]["duration_seconds"]
        < serial_by_key[key]["duration_seconds"]
        for key in clean_keys
    )
    reductions = {
        name: 1 - concurrent_clean_metrics[name] / serial_clean_metrics[name]
        for name in (
            "average_duration_seconds",
            "median_duration_seconds",
            "p95_duration_seconds",
        )
    }
    comparison = {
        "schema_version": 1,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "runner_git_commit": serial[0]["runner_git_commit"],
        "dataset_sha256": file_sha256(EVALS / "dataset.jsonl"),
        "pair_count": 72,
        "host_suspend_threshold_seconds": HOST_SUSPEND_THRESHOLD_SECONDS,
        "raw": {"serial": raw_serial, "concurrent": raw_concurrent},
        "host_suspend_affected_runs": contaminated,
        "paired_sensitivity": {
            "definition": (
                "Exclude a question/repeat pair only when either wall-clock duration "
                "exceeds 1800 seconds; all raw reliability metrics retain every run."
            ),
            "pair_count": len(clean_keys),
            "serial": serial_clean_metrics,
            "concurrent": concurrent_clean_metrics,
            "concurrent_faster_pair_count": paired_wins,
            "serial_faster_pair_count": len(clean_keys) - paired_wins,
            "average_duration_reduction": reductions["average_duration_seconds"],
            "median_duration_reduction": reductions["median_duration_seconds"],
            "p95_duration_reduction": reductions["p95_duration_seconds"],
            "category_duration_rows": category_rows,
        },
        "source_audit": {
            "serial": serial_audit,
            "concurrent": concurrent_audit,
            "serial_assisted_review": serial_review,
            "concurrent_assisted_review": concurrent_review,
        },
        "failure_codes": {
            "serial": dict(
                Counter(error["code"] for row in serial for error in row["errors"])
            ),
            "concurrent": dict(
                Counter(error["code"] for row in concurrent for error in row["errors"])
            ),
        },
        "limitations": [
            "Raw concurrent average duration is dominated by documented host suspension.",
            "The 67-pair sensitivity analysis is secondary and does not replace raw metrics.",
            "P95 is a small evaluation-set statistic, not a production SLA.",
            "Source accessibility does not establish semantic correctness.",
            "Assisted source review is citation-grounded but human_verified=false.",
            "Cost remains null because verified model pricing is unavailable.",
        ],
    }
    write_json(EVALS / "baseline_comparison_deepseek_v4_flash_v2.json", comparison)

    backlog = {
        "schema_version": 1,
        "items": [
            {
                "rank": 1,
                "priority": "P0",
                "title": "修复搜索空结果与最终报告降级路径",
                "impact": "high",
                "effort": "medium",
                "evidence": "两组均有5次严格失败，search_empty与unknown仍是主要错误码",
            },
            {
                "rank": 2,
                "priority": "P0",
                "title": "使用单调时钟并记录主机睡眠/恢复",
                "impact": "high",
                "effort": "small",
                "evidence": "5次墙钟耗时超过1800秒并污染原始均值",
            },
            {
                "rank": 3,
                "priority": "P1",
                "title": "改进引用落点与官方来源排序",
                "impact": "high",
                "effort": "medium",
                "evidence": "可访问率约80%，但辅助引用有效代理仅18.41%至28.36%",
            },
            {
                "rank": 4,
                "priority": "P1",
                "title": "完善错误分类和重试边界",
                "impact": "medium",
                "effort": "small",
                "evidence": "两组仍分别记录4和6个unknown错误",
            },
            {
                "rank": 5,
                "priority": "P2",
                "title": "补充人工逐页来源复核",
                "impact": "medium",
                "effort": "large",
                "evidence": "当前402条抽检均为Codex辅助标注，human_verified=false",
            },
            {
                "rank": 6,
                "priority": "P2",
                "title": "补齐模型价格并建立费用基线",
                "impact": "medium",
                "effort": "small",
                "evidence": "真实Token覆盖67/72与69/72，但费用字段仍为空",
            },
        ],
    }
    write_json(EVALS / "optimization_backlog_deepseek_v4_flash_v2.json", backlog)

    report = f"""# AutoDeepSearch Agent DeepSeek v4 Flash 正式基线报告

> 评测规模：24 道冻结问题 × 3 次重复 × 2 种并发配置 = 144 次运行
>
> Runner 提交：`{comparison["runner_git_commit"]}`
>
> 数据集 SHA-256：`{comparison["dataset_sha256"]}`
>
> 报告日期：2026-08-11

## 技术摘要

串行与并发两组均有 67/72 次运行满足严格成功定义，完成率均为 93.06%；条件子任务完成率分别为 98.25% 和 98.24%。因此本轮证据支持“并发没有降低严格完成率”，但不支持提高完成率。

原始串行平均耗时为 {raw_serial["average_duration_seconds"]:.3f} 秒，P95 为 {raw_serial["p95_duration_seconds"]:.3f} 秒；原始并发平均耗时为 {raw_concurrent["average_duration_seconds"]:.3f} 秒，P95 为 {raw_concurrent["p95_duration_seconds"]:.3f} 秒。并发原始均值被 3 次主机休眠样本显著抬高，不可作为正常性能结论。

透明排除任一侧墙钟耗时超过 1800 秒的 5 个配对后，保留 67 对：并发在 {paired_wins}/67 对中更快，平均耗时从 {serial_clean_metrics["average_duration_seconds"]:.3f} 秒降至 {concurrent_clean_metrics["average_duration_seconds"]:.3f} 秒，下降 {reductions["average_duration_seconds"]:.2%}；中位数下降 {reductions["median_duration_seconds"]:.2%}，P95 下降 {reductions["p95_duration_seconds"]:.2%}。这是环境敏感性分析，不替代 144 次原始结果。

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
| 原始平均耗时 | {raw_serial["average_duration_seconds"]:.3f} 秒 | {raw_concurrent["average_duration_seconds"]:.3f} 秒 |
| 原始中位数 | {raw_serial["median_duration_seconds"]:.3f} 秒 | {raw_concurrent["median_duration_seconds"]:.3f} 秒 |
| 原始 P95 | {raw_serial["p95_duration_seconds"]:.3f} 秒 | {raw_concurrent["p95_duration_seconds"]:.3f} 秒 |
| 真 Token 完整运行 | 67/72 | 69/72 |
| 完整 usage 子集平均 Token | {raw_serial["average_total_tokens"]:.0f} | {raw_concurrent["average_total_tokens"]:.0f} |

P95 使用 nearest-rank 算法，是小规模评测集指标，不是生产 SLA。

## 主机休眠污染与敏感性分析

超过 1800 秒的 5 条终态记录全部保留：串行 2 条，并发 3 条；其 `duration_end_reason=timeout`。由于 Python 进程在系统睡眠期间无法执行超时回调，恢复后墙钟一次性跃迁，导致持续时间超过 900 秒。敏感性分析只从耗时对比中排除对应的 5 个问题/重复配对，不从完成率、异常率或原始结果中删除。

| 67 对敏感性指标 | 串行 | 并发 | 变化 |
| --- | ---: | ---: | ---: |
| 平均耗时 | {serial_clean_metrics["average_duration_seconds"]:.3f} 秒 | {concurrent_clean_metrics["average_duration_seconds"]:.3f} 秒 | -{reductions["average_duration_seconds"]:.2%} |
| 中位数 | {serial_clean_metrics["median_duration_seconds"]:.3f} 秒 | {concurrent_clean_metrics["median_duration_seconds"]:.3f} 秒 | -{reductions["median_duration_seconds"]:.2%} |
| P95 | {serial_clean_metrics["p95_duration_seconds"]:.3f} 秒 | {concurrent_clean_metrics["p95_duration_seconds"]:.3f} 秒 | -{reductions["p95_duration_seconds"]:.2%} |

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
cd "E:\\autodeepsearch agent\\backend"

uv run python -m evals.runner --config evals/eval_config.deepseek-v4-flash-serial-v2.yaml --dataset evals/dataset.jsonl --output evals/results/{SERIAL_NAME} --repeats 3 --timeout 900
uv run python -m evals.runner --config evals/eval_config.deepseek-v4-flash-concurrent-v2.yaml --dataset evals/dataset.jsonl --output evals/results/{CONCURRENT_NAME} --repeats 3 --timeout 900

uv run python -m evals.validate_batch_results --dataset evals/dataset.jsonl --output evals/results/{SERIAL_NAME} --expected-repeats 3 --timeout 900
uv run python -m evals.validate_batch_results --dataset evals/dataset.jsonl --output evals/results/{CONCURRENT_NAME} --expected-repeats 3 --timeout 900
```
"""
    (EVALS / "baseline_report_deepseek_v4_flash_v2.md").write_text(
        report, encoding="utf-8"
    )

    resume = f"""# DeepSeek v4 Flash 简历量化口径

- 在 24 题 × 3 次 × 串行/并发两组共 144 次真实研究运行中，两组严格完成率均为 93.06%，条件子任务完成率均约 98.2%。
- 保留全部失败与 5 个主机休眠污染样本；在预先披露的 67 对敏感性分析中，任务级并发使平均耗时下降 {reductions["average_duration_seconds"]:.1%}、P95 下降 {reductions["p95_duration_seconds"]:.1%}，并在 {paired_wins}/67 对中更快。
- 审计成功运行产生的 2610 条按运行计数来源，自动可访问率为 79.09%（串行）和 80.31%（并发）；对 402 条确定性抽样来源生成引用落点辅助标注，并明确区分可访问性、代理有效性与人工复核。
- Provider usage 完整覆盖串行 67/72、并发 69/72 次运行；不对缺少真实 usage 或定价的数据宣称 Token/费用下降。

使用边界：39.2% 平均耗时下降仅来自排除墙钟超过 1800 秒配对后的敏感性分析，面试时必须同时说明原始并发平均耗时受主机休眠污染；不能把它写成生产 SLA 或无条件提速。
"""
    (EVALS / "resume_metrics_deepseek_v4_flash_v2.md").write_text(
        resume, encoding="utf-8"
    )

    source_status_rows = []
    for mode, audit in (("串行", serial_audit), ("并发", concurrent_audit)):
        for status, count in audit["status_code_counts"].items():
            source_status_rows.append({"mode": mode, "status": status, "count": count})
    headline = [
        {
            "serial_completion_rate": raw_serial["run_completion_rate"],
            "concurrent_completion_rate": raw_concurrent["run_completion_rate"],
            "paired_average_reduction": reductions["average_duration_seconds"],
            "paired_p95_reduction": reductions["p95_duration_seconds"],
        }
    ]
    sources = [
        {
            "id": "comparison",
            "label": "DeepSeek v4 Flash 对照评测清单",
            "path": "backend/evals/baseline_comparison_deepseek_v4_flash_v2.json",
            "query": {
                "description": "读取冻结对照清单中的原始指标、配对敏感性指标与来源审计汇总。",
                "engine": "duckdb",
                "language": "sql",
                "sql": "SELECT raw, paired_sensitivity, source_audit FROM read_json_auto('backend/evals/baseline_comparison_deepseek_v4_flash_v2.json');",
                "filters": ["保留全部144次原始结果", "敏感性阈值为墙钟耗时大于1800秒"],
                "metric_definitions": [
                    "严格完成率 = 成功运行数 / 72",
                    "耗时下降 = 1 - 并发耗时 / 串行耗时",
                ],
                "tables_used": [
                    "backend/evals/baseline_comparison_deepseek_v4_flash_v2.json"
                ],
            },
        },
        {
            "id": "backlog",
            "label": "优化清单",
            "path": "backend/evals/optimization_backlog_deepseek_v4_flash_v2.json",
            "query": {
                "description": "按影响优先、工作量其次读取优化项。",
                "engine": "duckdb",
                "language": "sql",
                "sql": "SELECT item.rank, item.priority, item.title, item.evidence FROM read_json_auto('backend/evals/optimization_backlog_deepseek_v4_flash_v2.json'), UNNEST(items) AS t(item) ORDER BY item.rank;",
                "filters": ["仅包含本轮正式基线证据支持的优化项"],
                "tables_used": [
                    "backend/evals/optimization_backlog_deepseek_v4_flash_v2.json"
                ],
            },
        },
    ]
    artifact = {
        "surface": "report",
        "manifest": {
            "version": 1,
            "surface": "report",
            "title": "AutoDeepSearch Agent DeepSeek v4 Flash 对照评测",
            "description": "144次正式运行、并发敏感性分析、来源审计与优化清单。",
            "generatedAt": comparison["generated_at"],
            "sources": sources,
            "cards": [
                {
                    "id": "completion",
                    "dataset": "headline",
                    "sourceId": "comparison",
                    "description": "串行与并发严格成功标准一致。",
                    "metrics": [
                        {
                            "label": "两组完成率",
                            "field": "concurrent_completion_rate",
                            "format": "percent",
                        }
                    ],
                },
                {
                    "id": "average_gain",
                    "dataset": "headline",
                    "sourceId": "comparison",
                    "description": "排除5个主机休眠污染配对后的67对敏感性分析。",
                    "metrics": [
                        {
                            "label": "平均耗时下降",
                            "field": "paired_average_reduction",
                            "format": "percent",
                        }
                    ],
                },
                {
                    "id": "p95_gain",
                    "dataset": "headline",
                    "sourceId": "comparison",
                    "description": "nearest-rank P95，仅为小样本基线。",
                    "metrics": [
                        {
                            "label": "P95下降",
                            "field": "paired_p95_reduction",
                            "format": "percent",
                        }
                    ],
                },
            ],
            "charts": [
                {
                    "id": "category_latency",
                    "title": "各类别平均耗时",
                    "subtitle": "67个未受主机休眠污染的配对；单位：秒。",
                    "type": "bar",
                    "dataset": "category_latency",
                    "sourceId": "comparison",
                    "encodings": {
                        "x": {
                            "field": "category_label",
                            "type": "nominal",
                            "label": "类别",
                        },
                        "y": {
                            "field": "average_duration_seconds",
                            "type": "quantitative",
                            "label": "平均耗时（秒）",
                        },
                        "color": {"field": "mode", "type": "nominal", "label": "模式"},
                        "tooltip": [{"field": "pair_count", "type": "quantitative"}],
                    },
                    "xAxisTitle": "问题类别",
                    "yAxisTitle": "平均耗时（秒）",
                    "maxRows": 12,
                },
                {
                    "id": "source_status",
                    "title": "来源HTTP检查状态",
                    "subtitle": "成功运行产生的URL按运行分别计数。",
                    "type": "bar",
                    "dataset": "source_status",
                    "sourceId": "comparison",
                    "encodings": {
                        "x": {"field": "status", "type": "nominal", "label": "状态"},
                        "y": {
                            "field": "count",
                            "type": "quantitative",
                            "label": "URL检查数",
                        },
                        "color": {"field": "mode", "type": "nominal", "label": "模式"},
                    },
                    "xAxisTitle": "HTTP状态",
                    "yAxisTitle": "URL检查数",
                    "maxRows": 16,
                },
            ],
            "tables": [
                {
                    "id": "backlog_table",
                    "title": "下一阶段优化清单",
                    "subtitle": "按影响优先、工作量其次排序。",
                    "dataset": "backlog",
                    "sourceId": "backlog",
                    "defaultSort": {"field": "rank", "direction": "asc"},
                    "density": "dense",
                    "columns": [
                        {"field": "rank", "label": "顺序", "type": "number"},
                        {"field": "priority", "label": "优先级", "type": "text"},
                        {"field": "title", "label": "优化项", "type": "text"},
                        {"field": "evidence", "label": "证据", "type": "text"},
                    ],
                }
            ],
            "blocks": [
                {
                    "id": "title",
                    "type": "markdown",
                    "body": "# AutoDeepSearch Agent DeepSeek v4 Flash 对照评测",
                },
                {
                    "id": "summary",
                    "type": "markdown",
                    "sourceId": "comparison",
                    "body": f"## 技术摘要\n\n串行与并发均有67/72次严格成功，完成率93.06%。原始并发均值受3次主机休眠污染；透明排除任一侧超过1800秒的5个配对后，并发在{paired_wins}/67对中更快，平均耗时下降{reductions['average_duration_seconds']:.1%}、P95下降{reductions['p95_duration_seconds']:.1%}。敏感性分析不替代144次原始结果。",
                },
                {
                    "id": "metrics",
                    "type": "metric-strip",
                    "cardIds": ["completion", "average_gain", "p95_gain"],
                },
                {
                    "id": "scope",
                    "type": "markdown",
                    "sourceId": "comparison",
                    "body": "## 范围、数据与指标\n\n24道冻结问题覆盖6类，3次重复，串行与并发各72次。严格成功要求至少3个子任务、80%以上完成、非空final_report以及done事件。失败记录参与完成率和原始耗时统计。",
                },
                {
                    "id": "latency_text",
                    "type": "markdown",
                    "sourceId": "comparison",
                    "body": f"## 并发耗时证据\n\n67对敏感性样本中，串行平均{serial_clean_metrics['average_duration_seconds']:.3f}秒，并发平均{concurrent_clean_metrics['average_duration_seconds']:.3f}秒。六个类别的平均耗时均下降，但外部服务时间窗口不同，不能解释为生产SLA。",
                },
                {"id": "latency_chart", "type": "chart", "chartId": "category_latency"},
                {
                    "id": "source_text",
                    "type": "markdown",
                    "body": "## 来源质量\n\n串行与并发可访问率分别为79.09%和80.31%。403/429可能来自反爬或限流。每组201条辅助抽样的引用落点代理指标分别为28.36%和18.41%，human_verified=false，不是人工语义有效率。",
                },
                {"id": "source_chart", "type": "chart", "chartId": "source_status"},
                {
                    "id": "limitations",
                    "type": "markdown",
                    "sourceId": "comparison",
                    "body": "## 方法、局限与稳健性\n\n原始指标保留全部144次运行。只有耗时敏感性分析排除墙钟超过1800秒的5个配对。P95是小规模评测指标；来源可访问不等于支持观点；费用因缺少验证定价保持为空。",
                },
                {
                    "id": "next",
                    "type": "markdown",
                    "body": "## 建议与后续问题\n\n先修复搜索空结果、报告降级与休眠识别，再改善引用落点、官方来源排序和错误分类。后续需要人工逐页复核来源，并在稳定常开主机上复跑独立基线。",
                },
                {"id": "backlog", "type": "table", "tableId": "backlog_table"},
            ],
        },
        "snapshot": {
            "version": 1,
            "generatedAt": comparison["generated_at"],
            "status": "ready",
            "datasets": {
                "headline": headline,
                "category_latency": category_rows,
                "source_status": source_status_rows,
                "backlog": backlog["items"],
            },
        },
    }
    write_json(EVALS / "baseline_report_deepseek_v4_flash_v2_artifact.json", artifact)


if __name__ == "__main__":
    main()

# Auto DeepSearch 简历项目描述

## 推荐版本

**Auto DeepSearch，深度研究Agent工程化项目**

技术栈：Python、FastAPI、LangGraph、SQLAlchemy、PostgreSQL、SQLite、Alembic、Vue 3、Docker、GitHub Actions

- 设计并实现 `Planner -> Search -> Summarize -> Reporter` 多阶段研究工作流，通过SSE实时返回子任务状态、来源、摘要和最终报告，并支持部分子任务失败时生成降级报告。
- 基于LangGraph Checkpointer、PostgreSQL和四张最小业务表实现任务持久化、历史查询及跨进程恢复；10个确定性进程中断场景恢复成功率100%，平均恢复耗时1.863秒，重复业务记录为0。
- 建立任务级与全局Search/LLM并发控制、请求超时、用户取消、有限重试和资源回收机制；在24题×3次×串行/并发两组共144次真实运行中，两组严格完成率均为93.06%，条件子任务完成率均约98.2%。
- 构建失败保留、断点续跑、SSE终态校验和来源审计流水线；在透明排除5个主机休眠污染配对后的67对敏感性分析中，并发平均耗时下降39.2%、P95下降42.0%，60/67对更快。
- 审计成功运行产生的2610个按运行计数URL，自动可访问率为79.09%和80.31%；对402条确定性抽样来源生成引用落点辅助标注，并明确区分HTTP可访问性、代理有效性与人工复核。
- 完成结构化日志、`trace_id/run_id`、节点/工具耗时、Provider Token统计、错误脱敏、Docker及CI门禁；本地回归与PostgreSQL专项验收覆盖恢复、幂等、迁移和并发边界。

## 一页简历压缩版

**Auto DeepSearch Agent｜Python、FastAPI、LangGraph、PostgreSQL、Docker**

- 实现支持SSE流式输出、任务持久化和跨进程恢复的多阶段研究Agent，覆盖规划、并发搜索、摘要聚合、报告生成及部分失败降级。
- 建立并发/取消/超时治理与可复现评测体系；144次真实运行中串行、并发严格完成率均为93.06%，条件子任务完成率约98.2%。
- 在披露主机休眠污染的67对敏感性分析中，并发平均耗时下降39.2%、P95下降42.0%；审计2610个来源URL，自动可访问率约80%。

## 面试口径与边界

- “100%恢复率”仅指10个确定性故障注入场景，不代表生产环境长期SLA。
- “平均1.863秒”是恢复控制器在本地测试中的端到端耗时，不是一次完整研究任务耗时。
- 串行和并发各72次的原始平均耗时分别为300.032秒和913.617秒；并发原始均值被3条主机休眠记录污染，不能直接用于性能结论。
- “平均耗时下降39.2%、P95下降42.0%”只适用于排除任一侧墙钟超过1800秒的5个配对后剩余67对的敏感性分析；必须同时说明排除规则，不能写成生产SLA或无条件提速。
- 两组严格完成率均为93.06%，因此本轮证据支持“受控并发没有降低完成率”，不支持“并发提高完成率”。
- 来源可访问率只表示HTTP 2xx/3xx；402条抽样是Codex辅助引用落点标注，`human_verified=false`，不是人工语义核验。
- Token真实usage覆盖串行67/72、并发69/72；价格未验证，因此不宣称Token或费用下降。

## 证据入口

- [正式基线报告](../evals/baseline_report_deepseek_v4_flash_v2.md)
- [HTML评测报告](../evals/baseline_report_deepseek_v4_flash_v2.html)
- [结构化对照清单](../evals/baseline_comparison_deepseek_v4_flash_v2.json)
- [简历量化口径](../evals/resume_metrics_deepseek_v4_flash_v2.md)

# Auto DeepSearch 简历项目描述

## 推荐版本

**Auto DeepSearch，深度研究Agent工程化项目**

技术栈：Python、FastAPI、LangGraph、SQLAlchemy、PostgreSQL、SQLite、Alembic、Vue 3、Docker、GitHub Actions

- 设计并实现 `Planner -> Search -> Summarize -> Reporter` 多阶段研究工作流，通过SSE实时返回子任务状态、来源、摘要和最终报告，并支持部分子任务失败时生成降级报告。
- 基于LangGraph Checkpointer、PostgreSQL和四张最小业务表实现任务持久化、历史报告查询及跨进程恢复；10个进程中断场景恢复成功率100%，平均恢复耗时1.863秒，未产生重复子任务或状态不一致。
- 建立任务级与进程级Search/LLM并发限制、请求超时、用户取消、有限重试和资源回收机制，并以自动化测试验证单任务及全局并发上限。
- 构建24题、6类别、3次重复的可复现评测体系，保留72次终态运行和430条来源审计数据；通过失败分布定位模型供应商额度故障，避免用受污染样本宣称性能提升。
- 完成结构化日志、`trace_id/run_id`、节点与工具耗时、Token/费用统计、错误脱敏、Docker及CI门禁；本地回归217项全部通过，PostgreSQL专项13项全部通过，分支覆盖率78.93%。

## 一页简历压缩版

**Auto DeepSearch Agent｜Python、FastAPI、LangGraph、PostgreSQL、Docker**

- 实现支持SSE流式输出的多阶段研究Agent，覆盖任务规划、并发搜索、摘要聚合、报告生成和部分失败降级。
- 使用LangGraph Checkpointer与PostgreSQL实现跨进程恢复；10个故障注入场景恢复成功率100%，平均恢复耗时1.863秒，重复业务记录为0。
- 建立并发/取消/超时治理、结构化日志及可复现评测流水线；217项本地回归和13项PostgreSQL专项测试全部通过，分支覆盖率78.93%。

## 面试口径

- “100%恢复率”仅指10个确定性故障注入场景，不代表生产环境长期SLA。
- “平均1.863秒”是恢复控制器在本地测试环境中的端到端耗时，不是一次完整研究任务的耗时。
- 旧版qwen3.7-max基线的24次成功运行平均187.752秒，但其余48次因供应商免费额度耗尽失败，因此不能用该基线证明当前并发版本提速。
- 旧基线没有完整Token usage；当前版本已经完成埋点，但在重跑正式基线前，不宣称Token或费用下降比例。

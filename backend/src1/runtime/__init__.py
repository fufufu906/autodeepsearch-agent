"""Runtime controls for research execution."""

from src1.runtime.blocking import BlockingExecutor, BlockingExecutorClosedError
from src1.runtime.cancellation import ResearchCancelledError, raise_if_cancelled
from src1.runtime.concurrency import (
    ConcurrencyController,
    ResourceAcquireTimeout,
    RunResources,
)
from src1.runtime.metrics import RuntimeMetrics
from src1.runtime.rate_limit import InProcessRateLimiter, RateLimitMiddleware
from src1.runtime.retry_policy import (
    is_transient_database_error,
    is_transient_error,
    retry_async,
    retry_reason,
    retry_sync,
)
from src1.runtime.run_manager import (
    RunAlreadyActiveError,
    RunManager,
    RunResourcesNotFoundError,
    RuntimeShuttingDownError,
)
from src1.runtime.timeouts import (
    ResearchRequestTimeout,
    create_deadline,
    iterate_until_deadline,
    wait_until_deadline,
)

__all__ = [
    "ConcurrencyController",
    "BlockingExecutor",
    "BlockingExecutorClosedError",
    "ResourceAcquireTimeout",
    "ResearchRequestTimeout",
    "ResearchCancelledError",
    "RunAlreadyActiveError",
    "RunManager",
    "RuntimeMetrics",
    "InProcessRateLimiter",
    "RateLimitMiddleware",
    "RunResources",
    "RunResourcesNotFoundError",
    "RuntimeShuttingDownError",
    "create_deadline",
    "iterate_until_deadline",
    "is_transient_database_error",
    "is_transient_error",
    "retry_async",
    "retry_reason",
    "retry_sync",
    "wait_until_deadline",
    "raise_if_cancelled",
]

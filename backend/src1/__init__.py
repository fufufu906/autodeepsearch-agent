"""HelloAgents Deep Research - A deep research assistant powered by HelloAgents."""

__version__ = "0.0.1"

from typing import TYPE_CHECKING, Any


__all__ = [
    "DeepResearchAgent",
    "Configuration",
    "SearchAPI",
    "SummaryState",
    "SummaryStateInput",
    "SummaryStateOutput",
    "TodoItem",
]

from src1.config import SearchAPI, Configuration
from src1.models import SummaryState, SummaryStateInput, SummaryStateOutput, TodoItem

if TYPE_CHECKING:
    from src1.agent import DeepResearchAgent


def __getattr__(name: str) -> Any:
    """Lazily expose heavy package exports without running agent imports at startup."""
    if name == "DeepResearchAgent":
        from src1.agent import DeepResearchAgent

        return DeepResearchAgent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

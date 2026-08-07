"""Real Uvicorn application configured with deterministic fault services."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import src1.main as main_module
from src1.config import Configuration
from tests.fault_injection.worker import build_agent

workspace = Path(os.environ["FAULT_WORKSPACE"])
phase = os.environ["FAULT_PHASE"]
configuration = Configuration(
    enable_notes=False,
    use_tool_calling=False,
    sqlite_checkpoint_path=str(workspace / "checkpoints.sqlite3"),
    sqlite_repository_path=str(workspace / "research.sqlite3"),
    auto_create_business_schema=True,
    task_summary_timeout=30,
    report_timeout=30,
)


def agent_factory(*, config, checkpointer, repository):
    """Build the real graph with deterministic blocking services."""
    return build_agent(
        config,
        checkpointer,
        repository,
        workspace,
        phase,
    )


_config_patch = patch.object(
    Configuration,
    "from_env",
    return_value=configuration,
)
_agent_patch = patch.object(
    main_module,
    "DeepResearchAgent",
    side_effect=agent_factory,
)
_config_patch.start()
_agent_patch.start()
app = main_module.create_app()

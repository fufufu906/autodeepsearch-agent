from __future__ import annotations

import asyncio
import io
import json
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src1.config import Configuration
from src1.main import create_app
from src1.observability import (
    TokenUsageTracker,
    bind_observability_context,
    configure_logging,
    current_log_context,
    log_event,
    normalize_trace_id,
    observe_node,
)
from src1.runtime import RuntimeMetrics
from src1.security import redact_mapping, redact_sensitive_text


def make_config(tmp_path: Path, **overrides) -> Configuration:
    values = {
        "enable_notes": False,
        "use_tool_calling": False,
        "sqlite_checkpoint_path": str(tmp_path / "checkpoints.sqlite3"),
        "sqlite_repository_path": str(tmp_path / "research.sqlite3"),
        "auto_create_business_schema": True,
        "task_summary_timeout": 10,
        "report_timeout": 10,
        "search_timeout_seconds": 10,
        "request_timeout_seconds": 10,
        "rate_limit_enabled": False,
    }
    values.update(overrides)
    return Configuration(**values)


def test_trace_header_is_validated_and_returned(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    with patch.object(Configuration, "from_env", return_value=config):
        app = create_app()
        with TestClient(app) as client:
            accepted = client.get("/health/live", headers={"X-Trace-ID": "client-123"})
            rejected = client.get("/health/live", headers={"X-Trace-ID": "bad\ntrace"})

    assert accepted.headers["X-Trace-ID"] == "client-123"
    assert rejected.headers["X-Trace-ID"] != "bad\ntrace"
    assert normalize_trace_id("valid._-1") == "valid._-1"


def test_validation_error_contains_trace_without_echoing_body(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    with patch.object(Configuration, "from_env", return_value=config):
        app = create_app()
        with TestClient(app) as client:
            response = client.post(
                "/research",
                json={"topic": {"api_key": "sk-secret-never-echo"}},
                headers={"X-Trace-ID": "validation-trace"},
            )

    assert response.status_code == 422
    assert response.json()["error"]["trace_id"] == "validation-trace"
    assert "sk-secret-never-echo" not in response.text


@pytest.mark.asyncio
async def test_contextvars_and_node_metrics_are_isolated() -> None:
    metrics = RuntimeMetrics()

    async def worker(trace_id: str, run_id: str) -> dict[str, str]:
        with bind_observability_context(trace_id=trace_id, run_id=run_id):
            async with observe_node(
                metrics,
                node="planner",
                run_id=run_id,
                trace_id=trace_id,
            ):
                await asyncio.sleep(0)
                return current_log_context()

    first, second = await asyncio.gather(
        worker("trace-a", "run-a"),
        worker("trace-b", "run-b"),
    )

    assert first == {"trace_id": "trace-a", "run_id": "run-a"}
    assert second == {"trace_id": "trace-b", "run_id": "run-b"}
    stats = metrics.snapshot()["node_duration_seconds"]["planner|completed"]
    assert stats["count"] == 2
    assert stats["total"] >= 0


def test_provider_usage_and_estimate_are_never_conflated(tmp_path: Path) -> None:
    pricing = tmp_path / "pricing.json"
    pricing.write_text(
        json.dumps(
            {
                "models": {
                    "model-a": {
                        "prompt_per_million_usd": "1.0",
                        "completion_per_million_usd": "2.0",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    metrics = RuntimeMetrics()
    tracker = TokenUsageTracker(
        metrics=metrics,
        provider="custom",
        model="model-a",
        pricing_path=pricing,
        enable_estimation=True,
    )

    actual = tracker.record(
        run_id="run-usage",
        operation="planner",
        provider_usage={
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
        },
    )
    estimated = tracker.record(
        run_id="run-usage",
        operation="reporter",
        input_text="a" * 8,
        output_text="b" * 4,
    )

    assert actual.usage_source == "provider"
    assert actual.estimated_tokens is None
    assert actual.cost_usd == Decimal("0.0002")
    assert estimated.usage_source == "estimated"
    assert estimated.total_tokens is None
    assert estimated.estimated_tokens == 3
    run = metrics.run_usage_snapshot("run-usage")
    assert run is not None
    assert run["total_tokens"] == 150
    assert run["estimated_tokens"] == 3
    assert run["usage_sources"] == ["estimated", "provider"]
    assert run["priced_requests"] == 1

    cjk_estimate = tracker.record(
        run_id="run-cjk-estimate",
        operation="planner",
        input_text="研究AI",
        output_text="结果",
    )
    assert cjk_estimate.estimated_tokens == 5


def test_sensitive_values_are_redacted_recursively() -> None:
    raw = (
        "Authorization: Bearer abc "
        "postgresql://user:password@db/app?api_key=secret "
        "C:\\private\\project\\file.py"
    )
    safe = redact_sensitive_text(raw)
    structured = redact_mapping(
        {"Authorization": "Bearer abc", "nested": {"token": "secret"}}
    )

    assert "password" not in safe
    assert "api_key=secret" not in safe
    assert "C:\\private" not in safe
    assert structured["Authorization"] == "[REDACTED]"
    assert structured["nested"]["token"] == "[REDACTED]"


def test_json_logs_are_structured_and_redacted(monkeypatch) -> None:
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    configure_logging(log_format="json", level="INFO")
    with bind_observability_context(trace_id="trace-json", run_id="run-json"):
        log_event(
            "security_test",
            authorization="Bearer secret-value",
            database="postgresql://user:password@db/app",
        )

    payload = json.loads(sink.getvalue().strip())
    extra = payload["record"]["extra"]
    assert extra["event"] == "security_test"
    assert extra["trace_id"] == "trace-json"
    assert extra["run_id"] == "run-json"
    assert "secret-value" not in sink.getvalue()
    assert "password@" not in sink.getvalue()
    configure_logging(log_format="console", level="INFO")

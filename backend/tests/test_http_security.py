from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src1.config import Configuration
from src1.main import create_app
from src1.runtime.rate_limit import InProcessRateLimiter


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
        "cors_allowed_origins": "https://allowed.example",
        "rate_limit_enabled": True,
        "rate_limit_requests": 2,
        "rate_limit_research_requests": 1,
        "rate_limit_window_seconds": 60,
    }
    values.update(overrides)
    return Configuration(**values)


def test_cors_uses_exact_origin_allowlist(tmp_path: Path) -> None:
    config = make_config(tmp_path, rate_limit_enabled=False)
    with patch.object(Configuration, "from_env", return_value=config):
        app = create_app()
        with TestClient(app) as client:
            allowed = client.options(
                "/research",
                headers={
                    "Origin": "https://allowed.example",
                    "Access-Control-Request-Method": "POST",
                },
            )
            denied = client.options(
                "/research",
                headers={
                    "Origin": "https://denied.example",
                    "Access-Control-Request-Method": "POST",
                },
            )

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "https://allowed.example"
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers


def test_research_limit_returns_429_but_cancel_is_exempt(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    with patch.object(Configuration, "from_env", return_value=config):
        app = create_app()
        with TestClient(app) as client:
            first = client.post("/research", json={})
            second = client.post("/research", json={})
            cancel = client.post(
                "/research/runs/00000000-0000-0000-0000-000000000000/cancel"
            )

    assert first.status_code == 422
    assert second.status_code == 429
    assert second.headers["Retry-After"]
    assert second.json()["error"]["code"] == "rate_limit_exceeded"
    assert cancel.status_code == 404


def test_wildcard_credentials_configuration_is_rejected() -> None:
    try:
        Configuration(
            cors_allowed_origins="*",
            cors_allow_credentials=True,
        )
    except ValueError as exc:
        assert "wildcard" in str(exc)
    else:  # pragma: no cover - assertion guard
        raise AssertionError("wildcard credentials configuration was accepted")


def test_rate_limiter_state_is_bounded() -> None:
    limiter = InProcessRateLimiter(window_seconds=60, max_entries=3)

    async def exercise() -> None:
        for index in range(10):
            await limiter.acquire(client=str(index), bucket="general", limit=1)

    import asyncio

    asyncio.run(exercise())
    assert limiter.entry_count <= 3

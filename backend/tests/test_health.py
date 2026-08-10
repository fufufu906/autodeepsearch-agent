from unittest.mock import patch

from fastapi.testclient import TestClient

from src1.config import Configuration
from src1.main import create_app


def test_healthz_returns_ok(tmp_path) -> None:
    config = Configuration(
        sqlite_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )
    app = create_app()

    with patch.object(Configuration, "from_env", return_value=config):
        with TestClient(app) as client:
            response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_evaluation_runtime_config_contains_no_secrets(tmp_path) -> None:
    config = Configuration(
        llm_provider="custom",
        llm_model_id="model-under-test",
        llm_api_key="must-not-leak",
        llm_base_url="https://provider.invalid/v1",
        search_api="tavily",
        fetch_full_page=False,
        run_task_concurrency=3,
        global_search_concurrency=8,
        global_llm_concurrency=4,
        sqlite_checkpoint_path=str(tmp_path / "checkpoints.sqlite3"),
        sqlite_repository_path=str(tmp_path / "research.sqlite3"),
        auto_create_business_schema=True,
    )

    with patch.object(Configuration, "from_env", return_value=config):
        with TestClient(create_app()) as client:
            response = client.get("/evaluation/runtime-config")

    assert response.status_code == 200
    payload = response.json()
    assert payload["llm_provider"] == "custom"
    assert payload["model"] == "model-under-test"
    assert payload["search_api"] == "tavily"
    assert payload["run_task_concurrency"] == 3
    assert payload["global_search_concurrency"] == 8
    assert payload["global_llm_concurrency"] == 4
    serialized = response.text
    assert "must-not-leak" not in serialized
    assert "provider.invalid" not in serialized

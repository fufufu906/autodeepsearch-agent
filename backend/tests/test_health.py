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

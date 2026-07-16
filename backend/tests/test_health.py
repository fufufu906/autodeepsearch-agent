from fastapi.testclient import TestClient

from src1.main import create_app


def test_healthz_returns_ok() -> None:
    app = create_app()

    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

"""健康检查接口测试。"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/health")

    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "analysis"
    assert payload["version"]
    assert payload["timestamp"]
    assert payload["environment"]


def test_root_returns_service_meta() -> None:
    response = client.get("/")

    assert response.status_code == 200

    payload = response.json()
    assert payload["service"] == "analysis"
    assert payload["phase"] == "phase-0"


def test_unknown_route_returns_404() -> None:
    assert client.get("/not-exist").status_code == 404

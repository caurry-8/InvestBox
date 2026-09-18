"""健康检查接口测试。"""

from fastapi.testclient import TestClient


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "analysis"
    assert payload["version"]
    assert payload["timestamp"]
    assert payload["environment"]


def test_root_returns_service_meta(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200

    payload = response.json()
    assert payload["service"] == "analysis"
    assert str(payload["phase"]).startswith("phase-")


def test_unknown_route_returns_404(client: TestClient) -> None:
    assert client.get("/not-exist").status_code == 404

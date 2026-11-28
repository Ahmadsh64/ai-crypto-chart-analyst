"""Health endpoint tests."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root() -> None:
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert "health" in data
    assert data["version"]


def test_health() -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] in {"ok", "degraded", "unavailable"}
    assert data["service"]
    assert data["version"]
    assert isinstance(data["components"], list)
    names = {c["name"] for c in data["components"]}
    assert "api" in names
    assert "binance" in names
    assert "bybit" in names
    assert "scanner" in names
    assert "data_freshness" in names
    assert "database" in names

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from cosmicforge_ai.main import create_app
from cosmicforge_ai.shared.config.settings import Settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    # Port 1 is closed, so both dependencies are down.
    settings = Settings(
        app_env="ci",
        database_url="postgresql+asyncpg://x:x@127.0.0.1:1/x",
        valkey_url="redis://127.0.0.1:1/0",
    )
    with TestClient(create_app(settings)) as client:
        yield client


def test_starts_and_is_live_without_dependencies(client: TestClient) -> None:
    assert client.get("/health/live").json()["status"] == "ok"


def test_not_ready_when_dependencies_are_down(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "checks": {"database": "unavailable", "valkey": "unavailable"},
    }


def test_request_id_is_kept_when_valid_and_replaced_otherwise(client: TestClient) -> None:
    kept = client.get("/health/live", headers={"X-Request-ID": "abc-123"})
    assert kept.headers["X-Request-ID"] == "abc-123"
    replaced = client.get("/health/live", headers={"X-Request-ID": "not valid!"})
    assert replaced.headers["X-Request-ID"] != "not valid!"

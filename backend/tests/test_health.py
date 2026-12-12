import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from .client import api_client
from app.main import app

client = api_client()


def test_health_returns_ok():
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"

def test_health_returns_503_when_database_is_unreachable():
    from sqlalchemy.exc import OperationalError
    from app.database import get_db

    class _BrokenSession:
        def execute(self, *_args, **_kwargs):
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    app.dependency_overrides[get_db] = lambda: _BrokenSession()
    try:
        response = client.get("/health")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json() == {"detail": "Database is not reachable"}


def test_host_header_is_limited_to_local_and_compose_names():
    for host in ("foreign.example:8000", "testserver"):
        assert client.get("/health", headers={"Host": host}).status_code == 400
    for host in ("localhost", "127.0.0.1", "api", "contentiq_api"):
        assert client.get("/health", headers={"Host": f"{host}:8000"}).status_code == 200

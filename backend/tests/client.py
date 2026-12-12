from fastapi.testclient import TestClient

from app.main import app


def api_client() -> TestClient:
    return TestClient(app, base_url="http://localhost:8000")

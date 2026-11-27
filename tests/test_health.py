from fastapi.testclient import TestClient

from tenant_ledger.main import create_app


def test_health(tmp_path):
    app = create_app(f"sqlite:///{tmp_path}/ledger.db")
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}

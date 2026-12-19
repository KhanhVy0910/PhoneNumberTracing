"""API endpoint and JSON/CSV export tests."""

import csv
import io
import json


def test_health_and_sources_endpoints(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["mode"] == "static_tracing"

    sources = client.get("/api/sources")
    assert sources.status_code == 200
    items = sources.json()
    assert len(items) >= 40

    toggle = client.patch("/api/sources/topcv", json={"enabled": False})
    assert toggle.status_code == 200
    assert toggle.json()["enabled"] is False

    missing = client.patch("/api/sources/nonexistent", json={"enabled": True})
    assert missing.status_code == 404


def test_validate_and_invalid_search_rejected(client):
    bad = client.post("/api/search", json={"phone_number": "12345", "region": "VN"})
    assert bad.status_code == 422

    ok = client.post("/api/search/validate", json={"phone_number": "0912345678", "region": "VN"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["valid"] is True
    assert body["region_code"] == "VN"


def test_export_json_and_csv_from_session(tmp_path):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    mock_settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'mock_export.db').as_posix()}",
        enable_mock_provider=True,
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
    )
    app = create_app(custom_settings=mock_settings)
    with TestClient(app) as mock_client:
        mock_client.patch("/api/sources/mock_provider", json={"enabled": True})

        # Start search restricted solely to mock_provider for deterministic offline speed
        start = mock_client.post(
            "/api/search",
            json={"phone_number": "0912345678", "region": "VN", "source_ids": ["mock_provider"]},
        )
        assert start.status_code == 200
        sid = start.json()["session_id"]

        import time

        for _ in range(30):
            st = mock_client.get(f"/api/search/{sid}/status").json()
            if st["status"] in ("completed", "cancelled", "failed"):
                break
            time.sleep(0.05)

        sess = mock_client.get(f"/api/search/{sid}")
        assert sess.status_code == 200
        data = sess.json()
        assert data["overview"]["total_results"] == 1
        # Verify plaintext phone is NOT stored in overview
        assert "0912345678" not in data["overview"]["phone_masked"]

        exp_json = mock_client.post("/api/export", json={"session_id": sid, "format": "json"})
        assert exp_json.status_code == 200
        parsed_json = json.loads(exp_json.text)
        assert parsed_json["exported_count"] == 1

        exp_csv = mock_client.post("/api/export", json={"session_id": sid, "format": "csv"})
        assert exp_csv.status_code == 200
        rows = list(csv.reader(io.StringIO(exp_csv.text.lstrip("\ufeff"))))
        assert len(rows) == 2
        assert rows[0][0] == "id"

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import parse_sse


def _session(client):
    r = client.post("/api/sessions")
    assert r.status_code == 201
    return r.json()["session_id"]


def test_health(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["mode"] == "offline"
    assert "x-request-id" in client.get("/api/health").headers


def test_upload_validate_and_chat_stream(client):
    sid = _session(client)
    files = [
        ("files", ("good.csv", b"region,revenue\nNorth,10\nSouth,30\nNorth,5\n", "text/csv")),
        ("files", ("empty.csv", b"", "text/csv")),
    ]
    r = client.post(f"/api/sessions/{sid}/files", files=files)
    assert r.status_code == 200
    results = {x["filename"]: x for x in r.json()["results"]}
    assert results["good.csv"]["ok"] and not results["empty.csv"]["ok"]
    assert r.json()["tables"][0]["name"] == "good"

    r = client.post(f"/api/sessions/{sid}/chat", json={"question": "Which region has the highest revenue?"})
    assert r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    assert events[0][0] == "start" and events[-1][0] == "done"
    assert "**South**" in events[-1][1]["answer"]

    state = client.get(f"/api/sessions/{sid}").json()
    assert len(state["turns"]) == 1


def test_samples_dashboard_preview_export(client):
    sid = _session(client)
    tables = client.post(f"/api/sessions/{sid}/sample").json()["tables"]
    assert {t["name"] for t in tables} >= {"sales_orders", "customers"}
    dash = client.get(f"/api/sessions/{sid}/dashboard").json()
    assert dash["table"] == "sales_orders" and len(dash["kpis"]) >= 4 and len(dash["charts"]) >= 3
    prev = client.get(f"/api/sessions/{sid}/tables/customers/preview?limit=3").json()
    assert len(prev["rows"]) == 3
    client.post(f"/api/sessions/{sid}/chat", json={"question": "Show monthly sales trends"})
    md = client.get(f"/api/sessions/{sid}/export?format=md")
    assert md.status_code == 200 and "Show monthly sales trends" in md.text
    html = client.get(f"/api/sessions/{sid}/export?format=html")
    assert "<!DOCTYPE html>" in html.text


def test_errors_use_envelope(client):
    r = client.get("/api/sessions/doesnotexist")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    sid = _session(client)
    r = client.post(f"/api/sessions/{sid}/chat", json={"question": ""})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_failed"
    r = client.delete(f"/api/sessions/{sid}/tables/nope")
    assert r.status_code == 404


def test_api_key_auth():
    app = create_app(Settings(offline_mode=True, app_api_key="secret", log_level="WARNING"))
    c = TestClient(app)
    assert c.get("/api/health").status_code == 200
    assert c.post("/api/sessions").status_code == 401
    assert c.post("/api/sessions", headers={"X-API-Key": "secret"}).status_code == 201

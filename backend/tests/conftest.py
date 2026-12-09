from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT_DIR, Settings
from app.core.ingest import ingest_csv
from app.core.session import Session
from app.main import create_app

SAMPLES = ROOT_DIR / "data" / "samples"


@pytest.fixture(autouse=True)
def _isolate_from_env_file(monkeypatch):
    """Tests must never read the developer's .env (real keys, provider choice)."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for var in ("LLM_PROVIDER", "GROQ_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY",
                "LLM_MODEL", "OFFLINE_MODE", "APP_API_KEY"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def settings() -> Settings:
    return Settings(offline_mode=True, anthropic_api_key=None, log_level="WARNING", log_json=False)


@pytest.fixture
def session(settings) -> Session:
    s = Session(settings)
    for name in ("sales_orders", "customers", "products", "card_transactions"):
        res = ingest_csv(s, f"{name}.csv", (SAMPLES / f"{name}.csv").read_bytes())
        assert res.ok, res.error
    return s


@pytest.fixture
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        etype = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        events.append((etype, data))
    return events

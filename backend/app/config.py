"""Application settings, read from environment variables (or a .env file)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]

DEFAULT_MODELS = {
    "anthropic": "claude-opus-5-5",
    # Groq production model with tool calling and returned reasoning; 131k context.
    "groq": "openai/gpt-oss-120b",
    "openrouter": "anthropic/claude-opus-5.5",
}
BASE_URLS = {
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(ROOT_DIR / ".env", ".env"), extra="ignore",
                                      env_ignore_empty=True)  # "KEY=" means "use the default"

    # --- LLM ---
    # anthropic: Claude via the Anthropic SDK. groq / openrouter: OpenAI-compatible APIs.
    llm_provider: Literal["anthropic", "groq", "openrouter"] = "anthropic"
    anthropic_api_key: str | None = None
    groq_api_key: str | None = None
    openrouter_api_key: str | None = None
    llm_model: str | None = None  # default depends on the provider, see DEFAULT_MODELS
    llm_base_url: str | None = None  # override for OpenAI-compatible providers
    # Provider tokens-per-minute budget. Groq's free tier reserves input + max_tokens against
    # 8K TPM, so max_tokens is sized per request to fit. 0 = no budget (paid tiers, Claude).
    llm_tpm_budget: int | None = None  # None = provider default (groq: 8000)
    llm_effort: str = "medium"  # low | medium | high (| xhigh | max on Claude)
    llm_max_tokens: int = 32000
    llm_max_tool_iterations: int = 8
    # Server-side refusal fallback (Claude API only; disable for proxies that reject it)
    llm_fallbacks: bool = True
    # Force the deterministic offline planner even when a key is present
    offline_mode: bool = False

    # --- Limits ---
    max_upload_mb: int = 100
    max_files_per_upload: int = 10
    max_tables_per_session: int = 20
    sql_timeout_s: float = 10.0
    sql_row_limit: int = 1000
    duckdb_memory_limit: str = "2GB"
    duckdb_threads: int = 4
    rows_to_model: int = 50
    rows_to_ui: int = 200
    session_ttl_minutes: int = 120
    max_sessions: int = 200

    # --- Security ---
    # If set, every /api request (except /api/health) must send X-API-Key
    app_api_key: str | None = None
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- Paths ---
    samples_dir: Path = ROOT_DIR / "data" / "samples"
    static_dir: Path = ROOT_DIR / "frontend" / "dist"

    log_level: str = "INFO"
    log_json: bool = True

    @property
    def api_key(self) -> str | None:
        return {"anthropic": self.anthropic_api_key, "groq": self.groq_api_key,
                "openrouter": self.openrouter_api_key}[self.llm_provider]

    @property
    def model(self) -> str:
        return self.llm_model or DEFAULT_MODELS[self.llm_provider]

    @property
    def base_url(self) -> str | None:
        return self.llm_base_url or BASE_URLS.get(self.llm_provider)

    @property
    def tpm_budget(self) -> int:
        if self.llm_tpm_budget is not None:
            return self.llm_tpm_budget
        return 8000 if self.llm_provider == "groq" else 0

    @property
    def llm_enabled(self) -> bool:
        return bool(self.api_key) and not self.offline_mode


@lru_cache
def get_settings() -> Settings:
    return Settings()

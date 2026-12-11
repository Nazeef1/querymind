from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root when running from a checkout; the working directory when installed as a package.
_REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = _REPO_ROOT if (_REPO_ROOT / "data").is_dir() else Path.cwd()


class Settings(BaseSettings):
    """Runtime configuration. Every field can be set with a QUERYMIND_* environment variable."""

    model_config = SettingsConfigDict(env_prefix="QUERYMIND_", env_file=".env", extra="ignore")

    # "ecommerce": the sample shop database. "telco": the multi-system telco hub with the lookup lane,
    # privacy mode, ticket intake and audit log.
    domain: Literal["ecommerce", "telco"] = "ecommerce"

    # Database the agent queries. Point this at a read-only role in production.
    database_url: str = "postgresql+psycopg://querymind_reader:querymind_reader@localhost:5432/querymind"

    # Any OpenAI-compatible chat completions endpoint with tool calling (Groq by default).
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("QUERYMIND_LLM_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY"),
    )
    llm_model: str = "openai/gpt-oss-120b"
    llm_temperature: float = 0.0
    llm_timeout_s: float = 60.0
    # reasoning models (gpt-oss): low|medium|high; set to an empty string for models without the option
    llm_reasoning_effort: str | None = "medium"

    def llm_extra_args(self) -> dict:
        return {"reasoning_effort": self.llm_reasoning_effort} if self.llm_reasoning_effort else {}

    # Schema retrieval
    embedder: str = "fastembed"  # "fastembed" (ONNX sentence embeddings) or "hash" (no model download)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    schema_retrieval: bool = True  # False puts the full schema in the prompt (baseline)
    schema_top_k: int = 5
    descriptions_path: Path | None = None  # defaults per domain, see _domain_defaults

    # Execution limits
    max_rows: int = 500
    preview_rows: int = 30
    statement_timeout_ms: int = 10_000
    max_agent_steps: int = 10

    # Optional fixed "today" so relative dates ("last month") are reproducible on static data.
    reference_date: str | None = None

    cors_origins: list[str] = ["*"]

    # Telco domain
    privacy_mode: bool = True  # tokenize identifiers before the LLM and hide PII columns from it
    audit_write_url: str | None = None  # role with INSERT only on app_db.audit_events
    audit_read_url: str | None = None  # role with SELECT only
    intake_reasoning_effort: str = "low"
    # "today" for the telco domain (the synthetic data ends here). Separate from reference_date so a
    # .env written for the e-commerce data does not shift it.
    telco_reference_date: str = "2026-11-30"

    @model_validator(mode="after")
    def _domain_defaults(self) -> Settings:
        if self.descriptions_path is None:
            name = "telco_descriptions.yaml" if self.domain == "telco" else "schema_descriptions.yaml"
            self.descriptions_path = PROJECT_ROOT / "data" / name
        if self.domain == "telco":
            self.reference_date = self.telco_reference_date
        return self

    @property
    def is_telco(self) -> bool:
        return self.domain == "telco"


@lru_cache
def get_settings() -> Settings:
    return Settings()

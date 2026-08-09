"""Environment-backed configuration for Auto DeepSearch."""

import os
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"
load_dotenv(ENV_FILE, override=False)

LLMProvider = Literal["ollama", "lmstudio", "custom"]
CheckpointBackend = Literal["sqlite", "postgres"]
LogFormat = Literal["console", "json"]


class SearchAPI(Enum):
    """Supported search providers."""

    PERPLEXITY = "perplexity"
    TAVILY = "tavily"
    DUCKDUCKGO = "duckduckgo"
    SEARXNG = "searxng"
    ADVANCED = "advanced"


class Configuration(BaseModel):
    """Validated runtime settings loaded from process environment variables."""

    max_web_research_loops: int = Field(
        default=3,
        title="Research Depth",
        description="Number of research iterations to perform",
    )
    local_llm: str = Field(
        default="llama3.2",
        title="Local Model Name",
        description="Name of the locally hosted LLM (Ollama/LMStudio)",
    )
    llm_provider: LLMProvider = Field(
        default="ollama",
        title="LLM Provider",
        description="Provider identifier (ollama, lmstudio, or custom)",
    )
    search_api: SearchAPI = Field(
        default=SearchAPI.DUCKDUCKGO,
        title="Search API",
        description="Web search API to use",
    )
    enable_notes: bool = Field(
        default=True,
        title="Enable Notes",
        description="Whether to store task progress in NoteTool",
    )
    notes_workspace: str = Field(
        default="./notes",
        title="Notes Workspace",
        description="Directory for NoteTool to persist task notes",
    )
    fetch_full_page: bool = Field(
        default=True,
        title="Fetch Full Page",
        description="Include the full page content in the search results",
    )
    ollama_base_url: str = Field(
        default="http://localhost:11434",
        title="Ollama Base URL",
        description="Base URL for Ollama API (without /v1 suffix)",
    )
    lmstudio_base_url: str = Field(
        default="http://localhost:1234/v1",
        title="LMStudio Base URL",
        description="Base URL for LMStudio OpenAI-compatible API",
    )
    strip_thinking_tokens: bool = Field(
        default=True,
        title="Strip Thinking Tokens",
        description="Whether to strip 꽁 tokens from model responses",
    )
    use_tool_calling: bool = Field(
        default=False,
        title="Use Tool Calling",
        description="Use tool calling instead of JSON mode for structured output",
    )
    llm_api_key: str | None = Field(
        default=None,
        title="LLM API Key",
        description="Optional API key when using custom OpenAI-compatible services",
    )
    llm_base_url: str | None = Field(
        default=None,
        title="LLM Base URL",
        description="Optional base URL when using custom OpenAI-compatible services",
    )
    llm_model_id: str | None = Field(
        default=None,
        title="LLM Model ID",
        description="Optional model identifier for custom OpenAI-compatible services",
    )
    llm_timeout: int = Field(
        default=60,
        title="LLM Timeout",
        description="Timeout (seconds) for LLM calls",
    )

    task_summary_timeout: int = Field(
        default=150,
        ge=10,
        title="Task Summary Timeout",
        description="Hard deadline (seconds) for one streamed task summary",
    )
    report_timeout: int = Field(
        default=150,
        ge=10,
        title="Report Timeout",
        description="Hard deadline (seconds) for final report generation",
    )

    # Concurrency limits are declared before they are wired into the runtime so
    # every execution path reads the same validated values.
    run_task_concurrency: int = Field(
        default=3,
        ge=1,
        le=32,
        title="Run Task Concurrency",
        description="Maximum concurrent subtasks within one research run",
    )
    global_search_concurrency: int = Field(
        default=8,
        ge=1,
        le=128,
        title="Global Search Concurrency",
        description="Maximum concurrent search operations in one process",
    )
    global_llm_concurrency: int = Field(
        default=4,
        ge=1,
        le=128,
        title="Global LLM Concurrency",
        description="Maximum concurrent LLM operations in one process",
    )
    global_blocking_workers: int = Field(
        default=8,
        ge=1,
        le=128,
        title="Global Blocking Workers",
        description="Maximum workers in the bounded blocking thread pool",
    )

    # A request timeout covers one initial or resumed execution attempt. It is
    # intentionally separate from the provider- and node-level deadlines.
    request_timeout_seconds: int = Field(
        default=900,
        ge=10,
        title="Request Timeout",
        description="Hard deadline for one research or resume attempt",
    )
    search_timeout_seconds: int = Field(
        default=60,
        ge=1,
        title="Search Timeout",
        description="Hard deadline for one search attempt",
    )
    resource_acquire_timeout_seconds: int = Field(
        default=60,
        ge=1,
        title="Resource Acquire Timeout",
        description="Maximum wait for a concurrency permit",
    )
    cancel_grace_period_seconds: int = Field(
        default=10,
        ge=0,
        title="Cancellation Grace Period",
        description="Grace period for cooperative resource cleanup",
    )

    # Attempt counts include the first call. Runtime retry classification is
    # implemented separately so validation errors and cancellation are never
    # retried merely because these values are greater than one.
    search_max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        title="Search Maximum Attempts",
        description="Maximum attempts for a transient search failure",
    )
    llm_max_attempts: int = Field(
        default=2,
        ge=1,
        le=10,
        title="LLM Maximum Attempts",
        description="Maximum attempts for a transient LLM failure",
    )
    retry_base_delay_seconds: float = Field(
        default=0.5,
        ge=0,
        le=60,
        title="Retry Base Delay",
        description="Initial retry backoff delay in seconds",
    )
    retry_max_delay_seconds: float = Field(
        default=8,
        ge=0,
        le=300,
        title="Retry Maximum Delay",
        description="Maximum retry backoff delay in seconds",
    )
    checkpoint_backend: CheckpointBackend = Field(
        default="sqlite",
        title="Checkpoint Backend",
        description="LangGraph checkpoint storage backend",
    )
    sqlite_checkpoint_path: str = Field(
        default="./data/checkpoints.sqlite3",
        title="SQLite Checkpoint Path",
        description="SQLite database used by the LangGraph checkpointer",
    )
    sqlite_repository_path: str = Field(
        default="./data/research.sqlite3",
        title="SQLite Repository Path",
        description="SQLite database used by the research query projection",
    )
    database_url: str | None = Field(
        default=None,
        title="PostgreSQL Database URL",
        description="PostgreSQL connection URL used by the LangGraph checkpointer",
    )
    business_database_url: str | None = Field(
        default=None,
        title="Business Database URL",
        description="SQLAlchemy async URL for the research business projection",
    )
    auto_create_business_schema: bool = Field(
        default=False,
        title="Auto-create Business Schema",
        description="Development/test-only SQLAlchemy schema bootstrap",
    )
    log_format: LogFormat = Field(
        default="console",
        title="Log Format",
        description="Human-readable console or structured JSON logs",
    )
    log_level: str = Field(default="INFO", title="Log Level")
    enable_token_estimation: bool = Field(
        default=True,
        title="Enable Token Estimation",
    )
    model_pricing_config: str = Field(
        default="./config/model_pricing.json",
        title="Model Pricing Configuration",
    )
    cors_allowed_origins: str = Field(
        default="http://localhost:3000,http://localhost:5173",
        title="CORS Allowed Origins",
    )
    cors_allow_credentials: bool = Field(
        default=False,
        title="CORS Allow Credentials",
    )
    rate_limit_enabled: bool = Field(default=False, title="Rate Limit Enabled")
    rate_limit_requests: int = Field(default=60, ge=1, le=100_000)
    rate_limit_research_requests: int = Field(default=5, ge=1, le=10_000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=86_400)

    @field_validator("llm_provider", mode="before")
    @classmethod
    def normalize_provider(cls, value: Any) -> str:
        """Normalize provider names before validation."""
        return str(value).strip().lower()

    @field_validator("checkpoint_backend", mode="before")
    @classmethod
    def normalize_checkpoint_backend(cls, value: Any) -> str:
        """Normalize the checkpoint backend before validation."""
        return str(value).strip().lower()

    @field_validator("log_format", mode="before")
    @classmethod
    def normalize_log_format(cls, value: Any) -> str:
        """Normalize the selected log encoding."""
        return str(value).strip().lower()

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: Any) -> str:
        """Accept only standard bounded log levels."""
        normalized = str(value).strip().upper()
        if normalized not in {
            "TRACE",
            "DEBUG",
            "INFO",
            "WARNING",
            "ERROR",
            "CRITICAL",
        }:
            raise ValueError("LOG_LEVEL is not supported")
        return normalized

    @field_validator("sqlite_checkpoint_path", "sqlite_repository_path")
    @classmethod
    def validate_sqlite_path(cls, value: str) -> str:
        """Reject an empty SQLite database path."""
        normalized = value.strip()
        if not normalized:
            raise ValueError("SQLite database path cannot be empty")
        return normalized

    @field_validator(
        "llm_api_key",
        "llm_base_url",
        "llm_model_id",
        "database_url",
        "business_database_url",
        mode="before",
    )
    @classmethod
    def normalize_optional_text(cls, value: Any) -> str | None:
        """Convert empty optional environment values to ``None``."""
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @model_validator(mode="after")
    def validate_runtime_requirements(self) -> "Configuration":
        """Validate provider-specific runtime requirements."""
        errors: list[str] = []

        if self.llm_provider == "custom":
            if not self.llm_base_url:
                errors.append("LLM_PROVIDER=custom 时必须配置 LLM_BASE_URL")
            if not self.llm_model_id:
                errors.append("LLM_PROVIDER=custom 时必须配置 LLM_MODEL_ID")

        if self.llm_provider == "ollama":
            if not self.local_llm.strip():
                errors.append("LLM_PROVIDER=ollama 时必须配置 LOCAL_LLM")
            if not self.ollama_base_url.strip():
                errors.append("LLM_PROVIDER=ollama 时必须配置 OLLAMA_BASE_URL")

        if self.llm_provider == "lmstudio":
            if not self.llm_model_id:
                errors.append("LLM_PROVIDER=lmstudio 时必须配置 LLM_MODEL_ID")
            if not self.lmstudio_base_url.strip():
                errors.append("LLM_PROVIDER=lmstudio 时必须配置 LMSTUDIO_BASE_URL")

        if self.enable_notes and not self.notes_workspace.strip():
            errors.append("ENABLE_NOTES=true 时必须配置 NOTES_WORKSPACE")

        if self.use_tool_calling and not self.enable_notes:
            errors.append(
                "当前项目仅注册了 NoteTool，USE_TOOL_CALLING=true 时必须同时设置 "
                "ENABLE_NOTES=true"
            )

        if self.checkpoint_backend == "postgres" and not self.database_url:
            errors.append("CHECKPOINT_BACKEND=postgres 时必须配置 DATABASE_URL")

        longest_operation_timeout = max(
            self.search_timeout_seconds,
            self.task_summary_timeout,
            self.report_timeout,
        )
        if self.request_timeout_seconds < longest_operation_timeout:
            errors.append(
                "REQUEST_TIMEOUT_SECONDS不能小于SEARCH_TIMEOUT_SECONDS、"
                "TASK_SUMMARY_TIMEOUT或REPORT_TIMEOUT"
            )

        if self.retry_max_delay_seconds < self.retry_base_delay_seconds:
            errors.append("RETRY_MAX_DELAY_SECONDS不能小于RETRY_BASE_DELAY_SECONDS")

        if self.cors_allow_credentials and "*" in self.resolved_cors_origins():
            errors.append("CORS_ALLOW_CREDENTIALS=true cannot use a wildcard origin")

        if errors:
            raise ValueError("；".join(errors))

        return self

    @classmethod
    def from_env(cls, overrides: dict[str, Any] | None = None) -> "Configuration":
        """Build validated settings from environment variables and overrides."""
        raw_values: dict[str, Any] = {}

        # Configuration 字段名是环境变量名的唯一来源，例如
        # ``task_summary_timeout`` 对应 ``TASK_SUMMARY_TIMEOUT``。
        for field_name in cls.model_fields:
            env_key = field_name.upper()
            value = os.getenv(env_key)
            if value is not None:
                raw_values[field_name] = value

        if overrides:
            raw_values.update(
                {key: value for key, value in overrides.items() if value is not None}
            )

        return cls(**raw_values)

    def sanitized_ollama_url(self) -> str:
        """确保 Ollama 基本 URL 包含 OpenAI 客户端所需的 /v1 后缀。."""
        base = self.ollama_base_url.rstrip("/")
        if not base.endswith("/v1"):
            base = f"{base}/v1"
        return base

    def resolved_base_url(self) -> str | None:
        """Resolve the active provider base URL."""
        if self.llm_provider == "ollama":
            return self.sanitized_ollama_url()
        if self.llm_provider == "lmstudio":
            return self.lmstudio_base_url
        return self.llm_base_url

    def resolved_model(self) -> str | None:
        """Resolve the configured model identifier."""
        return self.llm_model_id or self.local_llm

    def resolved_sqlite_checkpoint_path(self) -> Path:
        """Resolve a checkpoint path relative to the backend directory."""
        path = Path(self.sqlite_checkpoint_path).expanduser()
        if path.is_absolute():
            return path.resolve()
        return (BACKEND_DIR / path).resolve()

    def resolved_sqlite_repository_path(self) -> Path:
        """Resolve a business repository path relative to the backend."""
        path = Path(self.sqlite_repository_path).expanduser()
        if path.is_absolute():
            return path.resolve()
        return (BACKEND_DIR / path).resolve()

    def resolved_model_pricing_path(self) -> Path:
        """Resolve the optional pricing table relative to the backend."""
        path = Path(self.model_pricing_config).expanduser()
        if path.is_absolute():
            return path.resolve()
        return (BACKEND_DIR / path).resolve()

    def resolved_cors_origins(self) -> list[str]:
        """Return deduplicated exact CORS origins."""
        return list(
            dict.fromkeys(
                origin.strip()
                for origin in self.cors_allowed_origins.split(",")
                if origin.strip()
            )
        )

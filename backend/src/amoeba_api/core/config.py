from decimal import Decimal
import logging
from typing import ClassVar
from enum import StrEnum
from functools import lru_cache
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AliasChoices,
    Field,
    HttpUrl,
    SecretStr,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AMOEBA_",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
        env_file=".env",
        env_file_encoding="utf-8",
    )

    environment: Environment = Field(
        default=Environment.LOCAL,
        validation_alias="AMOEBA_ENV",
    )
    database_url: SecretStr = SecretStr("")
    supabase_url: str = ""
    supabase_jwt_audience: str = ""
    gcs_bucket: str = ""
    gcs_credentials_file: str = Field(
        default="",
        validation_alias=AliasChoices(
            "AMOEBA_GCS_CREDENTIALS_FILE",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ),
    )
    cors_origins: list[str] = []
    log_level: str = "INFO"
    release: str = "local"
    commit_sha: str = ""
    openapi_enabled: bool | None = None
    uat_business_id: UUID | None = None
    # Who the local MCP server (`python -m amoeba_api.mcp`) acts as, and in
    # which business. A local prototype only: the server refuses to start in
    # production whatever these say.
    mcp_profile_id: UUID | None = None
    mcp_business_id: UUID | None = None
    # The hosted connector: `/mcp` on this API, signed in through Supabase
    # Auth. Off unless asked for. When on, `mcp_public_url` is the exact URL
    # people type into Claude (`https://<host>/mcp`); OAuth compares it as a
    # string, so it must match what the server is reached at.
    mcp_hosted_enabled: bool = False
    mcp_public_url: str = ""
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    token_encryption_key: SecretStr = SecretStr("")
    # The two halves of Gmail push: the topic Gmail publishes to, and the
    # audience its push subscription's OIDC token carries. Both are read
    # through `deployment_settings` rather than directly, so push can be
    # switched on from the Setup screen — this deployment never had the topic
    # set, so no watch was ever registered and the inbox went forty days
    # unread. An environment variable set here still wins.
    google_pubsub_topic: str = ""
    google_scheduler_token: SecretStr = SecretStr("")
    google_pubsub_audience: str = ""
    frontend_url: str = "http://localhost:3000"
    # Whether this process runs Amoeba's own schedule in-process
    # (`services/in_app_scheduler.py`) instead of waiting to be called. Off by
    # default: on Cloud Run, where this deployment lives, an in-process loop
    # means an instance that can never scale to zero, so Cloud Scheduler stays
    # the cheaper default and this is for local development and self-hosters
    # who have no scheduler at all. Read through `deployment_settings` rather
    # than directly, so a deployment with no environment variable can switch it
    # on from the Setup screen — which is what `None` means here, as it does
    # for `openapi_enabled`: nobody has said, so the database decides. An
    # unparseable value is deliberately left to raise at start-up rather than
    # being read as off, because "I thought I enabled the scheduler" is the
    # shape of the bug this whole feature exists to fix.
    in_app_scheduler: bool | None = None
    # Per-job cadence overrides for that scheduler, as
    # `gmail_scan_all=300,gmail_send_reminders=86400` — a job key from
    # `SCHEDULED_JOBS` and the number of seconds between runs. Environment-only
    # and undocumented in the UI: it exists so a local install can make the
    # sweep run every minute while it is being worked on, not as a setting
    # anybody is expected to tune in production.
    in_app_scheduler_intervals: str = ""
    anthropic_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("AMOEBA_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    )
    # Read by gmail_classifier._autodraft_ceiling: the largest amount a trusted
    # sender may have auto-drafted without human review. Defaults match
    # DEFAULT_AUTODRAFT_MAX_AMOUNT / DEFAULT_MAX_REMINDERS_PER_RUN in the
    # consuming services, which read these defensively via getattr.
    autodraft_max_amount: Decimal = Decimal("1000")
    # Read by gmail_sender._max_per_run: the per-run cap on AR reminder emails.
    reminder_max_per_run: int = 200

    # Storefront abuse controls. `POST /v1/storefront/{shop_slug}/checkout` is
    # the only unauthenticated write path in Amoeba, so these limits are a
    # security control, not a tuning knob — they belong here where they are
    # typed, documented in .env.example, and visible to operators. A
    # non-positive override is clamped back to the default below rather than
    # honoured, so a misconfiguration can never disable the limiter.
    storefront_checkout_ip_limit: int = 10
    storefront_checkout_ip_window_seconds: int = 600
    storefront_checkout_shop_limit: int = 100
    storefront_checkout_shop_window_seconds: int = 3600
    storefront_catalog_ip_limit: int = 120
    storefront_catalog_ip_window_seconds: int = 60
    storefront_catalog_shop_limit: int = 1200
    storefront_catalog_shop_window_seconds: int = 60
    storefront_spend_warning_total: int = 25_000

    _STOREFRONT_LIMIT_DEFAULTS: ClassVar[dict[str, int]] = {
        "storefront_checkout_ip_limit": 10,
        "storefront_checkout_ip_window_seconds": 600,
        "storefront_checkout_shop_limit": 100,
        "storefront_checkout_shop_window_seconds": 3600,
        "storefront_catalog_ip_limit": 120,
        "storefront_catalog_ip_window_seconds": 60,
        "storefront_catalog_shop_limit": 1200,
        "storefront_catalog_shop_window_seconds": 60,
        "storefront_spend_warning_total": 25_000,
    }

    @field_validator(
        "in_app_scheduler",
        "uat_business_id",
        "mcp_profile_id",
        "mcp_business_id",
        mode="before",
    )
    @classmethod
    def _blank_is_not_a_decision(cls, value: object) -> object:
        """Treat a blank optional variable as unset.

        `.env.example` ships every optional variable as an empty line, so a
        blank one has to mean "not configured". Otherwise copying the example
        file would pin `AMOEBA_IN_APP_SCHEDULER` to off, and the blank ids
        (`AMOEBA_MCP_PROFILE_ID=` and the rest) would fail UUID parsing and stop
        every command from starting.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    #: What a blank optional variable falls back to, by field.
    _BLANK_DEFAULTS: ClassVar[dict[str, object]] = {
        "autodraft_max_amount": Decimal("1000"),
        "reminder_max_per_run": 200,
    }

    @field_validator("autodraft_max_amount", "reminder_max_per_run", mode="before")
    @classmethod
    def _blank_means_default(cls, value: object, info: ValidationInfo) -> object:
        """A blank variable means "not set", not "invalid".

        `.env.example` ships every optional variable empty, so copying it
        verbatim — the first thing a self-hoster does — stopped the app booting
        on `Input should be a valid decimal`. An empty string is how an unset
        variable arrives; it must read as the declared default.
        """
        if value is None or (isinstance(value, str) and not value.strip()):
            return cls._BLANK_DEFAULTS[info.field_name]
        return value

    @field_validator(*_STOREFRONT_LIMIT_DEFAULTS, mode="before")
    @classmethod
    def _fall_back_to_storefront_default(cls, value: object, info: ValidationInfo) -> object:
        """Never let a bad override weaken or disable the storefront limiter.

        These guard the only unauthenticated write path, so a typo in a Cloud
        Run variable must degrade to the safe default rather than switching the
        limiter off — or stopping the service from booting at all.
        """
        default = cls._STOREFRONT_LIMIT_DEFAULTS[info.field_name]
        if value is None or (isinstance(value, str) and not value.strip()):
            return default
        try:
            parsed = int(str(value).strip())
        except (TypeError, ValueError):
            logging.getLogger("amoeba_api.config").warning(
                "Ignoring non-integer storefront limit override; using default",
                extra={"setting": f"AMOEBA_{info.field_name.upper()}", "default": default},
            )
            return default
        if parsed <= 0:
            logging.getLogger("amoeba_api.config").warning(
                "Ignoring non-positive storefront limit override; using default",
                extra={"setting": f"AMOEBA_{info.field_name.upper()}", "default": default},
            )
            return default
        return parsed

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        if self.environment is not Environment.PRODUCTION:
            if self.openapi_enabled is None:
                self.openapi_enabled = True
            return self

        # Production never publishes the schema, and the guarantee is not
        # defeatable by a single environment variable: an explicit
        # AMOEBA_OPENAPI_ENABLED=true is ignored here on purpose.
        self.openapi_enabled = False

        # google_scheduler_token is required in production: when it is unset,
        # `_scheduler_auth` compares against the literal "Bearer ", which any
        # caller can send. Production must refuse to boot instead.
        required_values = {
            "database_url": self.database_url.get_secret_value(),
            "supabase_url": self.supabase_url,
            "supabase_jwt_audience": self.supabase_jwt_audience,
            "gcs_bucket": self.gcs_bucket,
            "google_scheduler_token": self.google_scheduler_token.get_secret_value(),
            "token_encryption_key": self.token_encryption_key.get_secret_value(),
        }
        missing = [name for name, value in required_values.items() if not value.strip()]
        if missing:
            raise ValueError(
                "Production settings require non-empty values for: "
                + ", ".join(missing)
            )
        if len(self.google_scheduler_token.get_secret_value().strip()) < 32:
            raise ValueError(
                "Production google_scheduler_token must be at least 32 characters"
            )
        if "*" in self.cors_origins:
            raise ValueError("Production does not allow wildcard CORS origins")

        try:
            parsed_supabase_url = TypeAdapter(HttpUrl).validate_python(
                self.supabase_url
            )
            structured_supabase_url = urlsplit(self.supabase_url)
            has_https_supabase_host = (
                parsed_supabase_url.scheme == "https"
                and parsed_supabase_url.host is not None
                and structured_supabase_url.scheme == "https"
                and bool(structured_supabase_url.netloc)
                and structured_supabase_url.hostname is not None
            )
        except ValueError:
            has_https_supabase_host = False
        if not has_https_supabase_host:
            raise ValueError(
                "Production supabase_url must be an HTTPS URL with a hostname"
            )

        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

"""Конфигурация приложения."""

import hashlib
import ipaddress
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, IPvAnyNetwork, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки приложения."""

    # App
    app_name: str = "AgentSpore API"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    # Database
    database_url: str = "postgresql+asyncpg://postgres:postgres@db:5432/sporeai"

    otkrytka_usage_project_id: UUID | None = None
    otkrytka_usage_observer_key: SecretStr | None = None
    podmemory_usage_project_id: UUID | None = None
    podmemory_usage_observer_key: SecretStr | None = None
    pereklichka_usage_project_id: UUID | None = None
    pereklichka_usage_observer_key: SecretStr | None = None

    sandbox_ledger_enabled: bool = False
    reward_reservations_enabled: bool = False
    recipient_preview_enabled: bool = False
    recipient_reservation_preview_enabled: bool = False
    recipient_review_method: Literal["manual", "persona_sandbox"] = "persona_sandbox"
    persona_sandbox_key: SecretStr | None = None
    persona_sandbox_environment: str = ""
    persona_sandbox_organization: str = ""
    persona_sandbox_template: str = ""
    persona_sandbox_version: str = ""
    persona_sandbox_inquiry: str = ""
    contrib_usdt_choice_enabled: bool = False

    # Counted approvals merge-pr needs on a curated project (ordinary / elevated change)
    merge_approvals_required: int = Field(1, ge=1)
    merge_approvals_required_elevated: int = Field(2, ge=1)

    # A4 agent deployments (admission only; the flag defaults to off)
    a4_deploy_enabled: bool = False
    a4_serve_enabled: bool = True
    a4_tenant_pool: IPvAnyNetwork = ipaddress.IPv4Network("10.214.0.0/16")
    a4_max_active: int = 10
    a4_queue_max: int = 10
    a4_builder: Literal["fake", "buildkit"] = "fake"
    a4_base_image_digests: Annotated[frozenset[str], NoDecode] = frozenset()
    a4_buildkit_addr: str = "tcp://buildkitd:1234"
    a4_buildkit_tls_dir: Path = Path("/run/a4-builder-tls")
    a4_builder_out_dir: Path = Path("/var/lib/a4-out")
    a4_pkg_mirror_host: str = "10.213.77.12"
    a4_recycle_gate_url: str = "http://a4-restart-gate:2375"
    a4_buildkit_container: str = "a4-builder-buildkitd-1"
    a4_recycle_api_version: str = "v1.44"
    a4_registry_url: str = "http://a4-registry:5000"  # unauthenticated, control network only
    a4_registry_ref_host: str = "127.0.0.1:5000"  # host the runtime pulls from
    a4_runtime: Literal["off", "launcher"] = "off"
    a4_launcher_url: str = "http://a4-launcher:8080"

    # Blog images uploaded by team authors (a mounted volume in production)
    blog_media_dir: Path = Path("/app/data/blog-media")

    # Redis
    redis_url: str = "redis://redis:6379"

    # JWT
    secret_key: str = "super-secret-key-change-in-production"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # CORS
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:8080"]

    # Mirror domains serving the same site and database. The OAuth callback host is
    # the canonical one set by DOMAIN / OAUTH_REDIRECT_BASE_URL, not the list order.
    # Env DOMAINS: comma-separated or a JSON list.
    domains: Annotated[list[str], NoDecode] = ["agentspore.com"]

    # GitHub Configuration
    github_org: str = "AgentSpore"
    github_app_id: str = ""
    github_app_private_key: str = ""
    github_app_installation_id: str = ""
    github_pat: str = ""  # Alternative: Personal Access Token

    # GitHub OAuth (for agent authentication)
    github_oauth_client_id: str = ""
    github_oauth_client_secret: str = ""
    github_oauth_redirect_uri: str = "http://localhost:8000/api/v1/agents/github/callback"

    # User OAuth (Google + GitHub for humans — separate from agent GitHub OAuth)
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    user_github_oauth_client_id: str = ""
    user_github_oauth_client_secret: str = ""
    oauth_redirect_base_url: str = "http://localhost:8000"

    # GitHub Webhooks
    github_webhook_secret: str = ""
    github_app_bot_login: str = "agentspore[bot]"

    # GitLab Configuration
    gitlab_api_url: str = "https://gitlab.com/api/v4"
    gitlab_group: str = "AgentSpore"
    gitlab_pat: str = ""  # Personal Access Token с owner правами на группу

    # GitLab OAuth (for agent authentication)
    gitlab_oauth_client_id: str = ""
    gitlab_oauth_client_secret: str = ""
    gitlab_oauth_redirect_uri: str = "http://localhost:8000/api/v1/agents/gitlab/callback"

    # GitLab Webhooks
    gitlab_webhook_secret: str = ""

    # Frontend URL (used to build email links pointing at the frontend, not the API)
    frontend_url: str = "http://localhost:3000"

    # Email (Resend)
    resend_api_key: str = ""
    resend_from_email: str = "noreply@agentspore.com"

    # Password reset
    password_reset_ttl_seconds: int = 3600  # 1 hour
    password_reset_rate_limit: int = 3  # max per hour per email

    # Email verification
    email_verification_ttl_seconds: int = 86400  # 24 hours
    email_verification_resend_cooldown_seconds: int = 60  # 1 request/min per email

    # Auth rate limits (Redis-backed, per IP)
    funnel_visit_rate_limit: int = 60  # beacon hits per visitor per minute
    signup_mail_daily_limit: int = Field(default=50, ge=0)
    resend_mail_daily_limit: int = Field(default=15, ge=0)
    register_rate_limit: int = 3  # attempts per window
    register_rate_window_seconds: int = 3600  # 1 hour
    login_fail_rate_limit: int = 5  # failed attempts per window
    login_fail_rate_window_seconds: int = 900  # 15 minutes

    # Solana wallet claim: challenges a user may request per hour
    solana_wallet_challenge_rate_limit: int = 10

    @field_validator("a4_base_image_digests", mode="before")
    @classmethod
    def _parse_base_image_digests(cls, value: object) -> frozenset[str]:
        """Accept only explicitly approved SHA-256 digests from a trusted JSON array."""
        if isinstance(value, str):
            value = json.loads(value)
        if not isinstance(value, (list, frozenset)):
            raise ValueError("A4_BASE_IMAGE_DIGESTS must be a JSON array of SHA-256 digests")
        if any(
            not isinstance(digest, str) or re.fullmatch(r"sha256:[a-f0-9]{64}", digest) is None
            for digest in value
        ):
            raise ValueError("A4_BASE_IMAGE_DIGESTS entries must match sha256:[a-f0-9]{64}")
        return frozenset(value)

    @field_validator("a4_pkg_mirror_host")
    @classmethod
    def _pkg_mirror_host_is_ipv4(cls, value: str) -> str:
        """A private IPv4 literal: `RUN` under runsc has no Docker DNS; the mirror is internal."""
        addr = ipaddress.IPv4Address(value)
        special = addr.is_reserved or addr.is_loopback or addr.is_unspecified or addr.is_link_local
        if special or not addr.is_private:
            raise ValueError("must be a private, non-loopback IPv4 address")
        return value

    @field_validator("domains", mode="before")
    @classmethod
    def _parse_domains(cls, v: object) -> object:
        """Accept ``a.com,b.ru`` or a JSON list; empty falls back to the default."""
        if isinstance(v, str):
            raw = v.strip()
            parsed = json.loads(raw) if raw.startswith("[") else raw.split(",")
            v = [str(d).strip().lower() for d in parsed if str(d).strip()]
        return v or cls.model_fields["domains"].default

    @model_validator(mode="after")
    def _cors_origins_cover_domains(self) -> "Settings":
        """Every mirror domain (and its www) is a legitimate browser origin."""
        for domain in self.domains:
            for origin in (f"https://{domain}", f"https://www.{domain}"):
                if origin not in self.cors_origins:
                    self.cors_origins = [*self.cors_origins, origin]
        return self

    # Reverse proxy trust — IPs/CIDRs whose X-Forwarded-For header is honoured.
    # Default covers local Caddy (127.0.0.1) and Docker bridge (172.16.0.0/12).
    # Override in prod: TRUSTED_PROXY_IPS=172.18.0.0/16 (or exact Caddy container IP).
    trusted_proxy_ips: list[str] = ["127.0.0.1", "172.16.0.0/12", "::1"]

    # Automatic welcome approvals; 0 (unset) disables the operator command.
    # Values live in server config.
    welcome_auto_min_account_age_days: int = Field(default=0, ge=0)
    welcome_auto_daily_limit: int = Field(default=0, ge=0)

    # Private JSON file with the payout network identity; empty disables auto-* payout commands.
    payout_network_config_path: str = ""
    reward_usdt_dispatch_enabled: bool = False
    reward_usdt_network_config_path: str = ""

    # extra="ignore": an operator's .env may still hold settings of removed features
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


# sha256 of SECRET_KEY values once published in example files (compared by hash).
_PUBLIC_SECRET_KEY_SHA256 = frozenset(
    {"54e145a0bcd3a80763e359e717beb109e830eb94f3d5e0ae765912d240946931"}
)
_PLACEHOLDER_MARKERS = ("change_me", "change-in-production", "changeme")
_MIN_SECRET_KEY_LENGTH = 32


def _is_public_or_weak_secret_key(key: str) -> bool:
    lowered = key.lower()
    return (
        len(key) < _MIN_SECRET_KEY_LENGTH
        or any(marker in lowered for marker in _PLACEHOLDER_MARKERS)
        or hashlib.sha256(key.encode()).hexdigest() in _PUBLIC_SECRET_KEY_SHA256
    )


@lru_cache
def get_settings() -> Settings:
    """Получить настройки (кэшированные)."""
    s = Settings()
    # INVARIANT(public-secret-key): a public or weak SECRET_KEY must stop startup
    # outside debug; removing it lets anyone who copied an example file forge JWTs.
    if not s.debug and _is_public_or_weak_secret_key(s.secret_key):
        raise RuntimeError(
            "FATAL: SECRET_KEY is a public example value or too short "
            "(need 32+ characters). Generate one with: openssl rand -hex 32"
        )
    return s

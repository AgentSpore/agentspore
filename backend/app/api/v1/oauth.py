"""OAuth авторизация для пользователей (Google, GitHub)."""

import secrets
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode, urlsplit

import httpx
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from app.api.deps import DatabaseSession, client_ip
from app.core.config import get_settings
from app.core.domains import match_domain, request_domain
from app.core.redis_client import get_redis
from app.core.security import create_access_token, create_refresh_token
from app.models import User
from app.repositories.funnel_repo import FunnelRepository
from app.repositories.signup_source_repo import SignupSourceRepository
from app.schemas.legal_consent import ConsentContext, ConsentSubject, LegalLang, legal_lang
from app.services.email_proof_service import EmailProofService
from app.services.funnel_service import FunnelService
from app.services.legal_consents import LegalConsentService
from app.services.welcome_reward_service import get_welcome_reward_service

router = APIRouter(prefix="/oauth", tags=["oauth"])
settings = get_settings()

FRONTEND_URL = settings.oauth_redirect_base_url.replace(":8000", ":3000")

_OAUTH_STATE_TTL = 300  # 5 minutes


class ConsentRequiredError(Exception):
    """A new account would be created without the sign-up consents."""


async def _store_oauth_state(
    redis: aioredis.Redis, state: str, provider: str, origin: str | None = None
) -> None:
    """Store CSRF state token in Redis with 5-minute TTL.

    ``origin`` is the allowlisted mirror domain the login started on. The provider
    callback always lands on the one registered host, so it is remembered here,
    server-side, to send the user back — never taken from the callback request.
    """
    await redis.setex(f"oauth_state:{provider}:{state}", _OAUTH_STATE_TTL, "1")
    if origin:
        await redis.setex(f"oauth_origin:{provider}:{state}", _OAUTH_STATE_TTL, origin)


async def _consume_oauth_origin(redis: aioredis.Redis, state: str, provider: str) -> str | None:
    """Single-use read of the origin domain; re-checked against the allowlist."""
    raw = await redis.getdel(f"oauth_origin:{provider}:{state}")
    if isinstance(raw, bytes):
        raw = raw.decode()
    return match_domain(raw, settings.domains) if raw else None


async def _consume_oauth_state(
    redis: aioredis.Redis, state: str, provider: str, cookie_state: str | None
) -> bool:
    """Validate and delete (single-use) CSRF state token. Returns False if invalid."""
    # INVARIANT(200): A server-side nonce alone does not bind the initiating browser.
    if not cookie_state or not secrets.compare_digest(cookie_state.encode(), state.encode()):
        return False
    key = f"oauth_state:{provider}:{state}"
    deleted = await redis.delete(key)
    return deleted == 1


def _oauth_cookie_name(provider: str) -> str:
    return f"{'' if settings.debug else '__Host-'}oauth_state_{provider}"


@dataclass(frozen=True)
class LoginStart:
    """Query of a login start: the mirror origin and the sign-up boxes ticked on the login page."""

    origin: str | None
    consent: ConsentContext | None
    ref: str | None = None


def _login_start(
    origin: str | None = Query(default=None),
    consent: str | None = Query(default=None),
    lang: LegalLang = Query(default="en"),
    publication: str | None = Query(default=None),
    ref: str | None = Query(default=None),
) -> LoginStart:
    """`consent=1` means both required boxes are ticked; `publication=1` the optional one."""
    ticked = ConsentContext("oauth", lang, publication=publication == "1") if consent == "1" else None
    return LoginStart(origin, ticked, ref)


def _mirror_query(origin: str | None, start: LoginStart) -> dict[str, str]:
    """Login-start parameters handed to the canonical host when the login began on a mirror."""
    query = {"origin": origin} if origin else {}
    if start.consent:
        query.update(consent="1", lang=start.consent.lang)
        if start.consent.publication:
            query["publication"] = "1"
    if start.ref:
        query["ref"] = FunnelService.channel_for(start.ref)
    return query


async def _start_oauth_login(
    request: Request,
    redis: aioredis.Redis,
    provider: str,
    start: LoginStart,
    authorization_url: str,
) -> RedirectResponse:
    """Mint browser-bound state only on the configured canonical callback host."""
    origin = match_domain(start.origin, settings.domains) or request_domain(
        request, settings.domains
    )
    ticked = start.consent
    canonical = settings.oauth_redirect_base_url.rstrip("/")
    incoming, target = urlsplit(str(request.url)), urlsplit(canonical)
    # TLS can terminate at the reverse proxy; the original Host is preserved.
    if incoming.netloc.lower() != target.netloc.lower():
        location = f"{canonical}/api/v1/oauth/{provider}"
        query = _mirror_query(origin, start)
        if query:
            location += "?" + urlencode(query)
        return RedirectResponse(location, status_code=302)
    state = secrets.token_urlsafe(32)
    await _store_oauth_state(redis, state, provider, origin)
    if ticked:
        stored = f"{ticked.lang}:publication" if ticked.publication else ticked.lang
        await redis.setex(f"oauth_consent:{provider}:{state}", _OAUTH_STATE_TTL, stored)
    if start.ref:
        source = FunnelService.channel_for(start.ref)
        await redis.setex(f"oauth_ref:{provider}:{state}", _OAUTH_STATE_TTL, source)
    response = RedirectResponse(f"{authorization_url}&state={state}", status_code=302)
    response.set_cookie(
        _oauth_cookie_name(provider),
        state,
        max_age=_OAUTH_STATE_TTL,
        path="/",
        secure=not settings.debug,
        httponly=True,
        samesite="lax",
    )
    return response


def _consent_refused_redirect(origin: str | None) -> RedirectResponse:
    base = f"https://{origin}" if origin else FRONTEND_URL
    return RedirectResponse(f"{base}/login?error=consent_required", status_code=302)


async def _open_callback(
    request: Request, redis: aioredis.Redis, state: str, provider: str
) -> tuple[str | None, ConsentContext | None, str | None]:
    """Validate the CSRF state; return the login origin, the ticked consent and the channel."""
    if not await _consume_oauth_state(
        redis, state, provider, request.cookies.get(_oauth_cookie_name(provider))
    ):
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    origin = await _consume_oauth_origin(redis, state, provider)
    source = await redis.getdel(f"oauth_ref:{provider}:{state}")
    if isinstance(source, bytes):
        source = source.decode()
    raw = await redis.getdel(f"oauth_consent:{provider}:{state}")
    stored = raw.decode() if isinstance(raw, bytes) else raw
    lang, _, publication = (stored or "").partition(":")
    lang = legal_lang(lang)
    if lang is None:
        return origin, None, source
    agent = request.headers.get("user-agent")
    consent = ConsentContext("oauth", lang, client_ip(request), agent, bool(publication))
    return origin, consent, source


def _make_token_response_redirect(user_id: str, origin: str | None = None) -> RedirectResponse:
    access = create_access_token(user_id)
    refresh = create_refresh_token(user_id)
    base = f"https://{origin}" if origin else FRONTEND_URL
    return RedirectResponse(
        f"{base}/auth/callback?access_token={access}&refresh_token={refresh}",
        status_code=302,
    )


def _bind_oauth_identity(user: User, provider: str, oauth_id: str) -> None:
    """Bind an OAuth identity only to an account that has none.

    INVARIANT(182): an existing binding is never replaced through the shared email, otherwise
    the canonical welcome beneficiary changes by signing in with another provider.
    """
    if user.oauth_id is None:
        user.oauth_provider = provider
        user.oauth_id = oauth_id


def _record_github_account_age(user: User, profile: dict) -> None:
    """Keep GitHub's account creation time for the bound identity; unparseable stays NULL."""
    created = profile.get("created_at")
    if (
        user.oauth_provider != "github"
        or user.oauth_id != str(profile["id"])
        or user.oauth_account_created_at is not None
        or not isinstance(created, str)
    ):
        return
    try:
        parsed = datetime.fromisoformat(created)
    except ValueError:
        return
    if parsed.tzinfo is not None:
        user.oauth_account_created_at = parsed


@dataclass(frozen=True)
class OAuthIdentity:
    provider: str
    oauth_id: str
    email: str
    name: str
    avatar_url: str | None


async def _create_oauth_user(
    db: DatabaseSession,
    ident: OAuthIdentity,
    email: str,
    consent: ConsentContext | None,
    source: str | None = None,
) -> User:
    """Create a pre-verified account (the provider vouches for the email) and log its consents."""
    # INVARIANT(legal-consent): no account without the recorded sign-up consents.
    if consent is None:
        raise ConsentRequiredError
    user = User(
        email=email,
        name=ident.name,
        avatar_url=ident.avatar_url,
        oauth_provider=ident.provider,
        oauth_id=ident.oauth_id,
        token_balance=50,
        is_verified=True,
    )
    EmailProofService.record(user, email, ident.provider)
    db.add(user)
    await db.flush()
    svc = LegalConsentService(db)
    await svc.record(ConsentSubject("user", user.id), svc.signup_docs(consent), consent)
    channel = FunnelService.channel_for(source)
    await SignupSourceRepository(db).set_user(user.id, channel)
    await FunnelRepository(db).count_event("user_register", channel)
    await get_welcome_reward_service(db).apply_onboarding(user.id)
    return user


async def _log_existing_consent(
    db: DatabaseSession, user: User, consent: ConsentContext | None
) -> None:
    """Ticked boxes on a returning sign-in fill in the sign-up consents the account lacks."""
    if consent is not None:
        svc = LegalConsentService(db)
        await svc.record_missing(ConsentSubject("user", user.id), svc.signup_docs(consent), consent)


async def _upsert_oauth_user(
    db: DatabaseSession,
    ident: OAuthIdentity,
    consent: ConsentContext | None = None,
    source: str | None = None,
) -> User:
    """Найти или создать пользователя через OAuth.

    New account without ``consent`` raises ConsentRequiredError; existing one gets missing rows.
    """
    # Normalize OAuth-provided email to lowercase — matches schema validator
    # convention so GitHub/Google accounts link to existing email-password ones.
    provider, oauth_id, avatar_url = ident.provider, ident.oauth_id, ident.avatar_url
    email = (ident.email or "").strip().lower()

    # Попытка найти по oauth_id
    result = await db.execute(
        select(User).where(User.oauth_provider == provider, User.oauth_id == oauth_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    user = result.scalar_one_or_none()
    if user:
        EmailProofService.record(user, email, provider)
        await _log_existing_consent(db, user, consent)
        await db.flush()
        return user

    # Проверить нет ли уже аккаунта с таким email (и прилинковать)
    result = await db.execute(select(User).where(func.lower(User.email) == email)
        .with_for_update().execution_options(populate_existing=True))
    user = result.scalar_one_or_none()
    if user:
        _bind_oauth_identity(user, provider, oauth_id)
        if not user.avatar_url and avatar_url:
            user.avatar_url = avatar_url
        # Linking OAuth to an existing email-password account verifies the email
        if not user.is_verified:
            # INVARIANT(200): OAuth must not activate an unverified registrant's password.
            user.hashed_password = None
            user.is_verified = True
            user.verification_token = None
            user.verification_expires_at = None
        EmailProofService.record(user, email, provider)
        await _log_existing_consent(db, user, consent)
        await db.flush()
        return user

    return await _create_oauth_user(db, ident, email, consent, source)


# ── Google ──────────────────────────────────────────────────────────────────

@router.get("/providers")
async def list_oauth_providers() -> dict[str, bool]:
    """Which human-login providers are configured (flags only, never credentials)."""
    return {
        "github": bool(
            settings.user_github_oauth_client_id and settings.user_github_oauth_client_secret
        ),
        "google": bool(settings.google_oauth_client_id and settings.google_oauth_client_secret),
    }


@router.get("/google")
async def google_login(
    request: Request,
    redis: aioredis.Redis = Depends(get_redis),
    start: LoginStart = Depends(_login_start),
):
    """Redirect → Google OAuth consent screen (CSRF-protected via state param)."""
    if not settings.google_oauth_client_id:
        raise HTTPException(status_code=501, detail="Google OAuth not configured")
    params = (
        "response_type=code"
        f"&client_id={settings.google_oauth_client_id}"
        f"&redirect_uri={settings.oauth_redirect_base_url}/api/v1/oauth/google/callback"
        "&scope=openid+email+profile"
        "&access_type=offline"
    )
    return await _start_oauth_login(
        request, redis, "google", start, f"https://accounts.google.com/o/oauth2/v2/auth?{params}"
    )


@router.get("/google/callback")
async def google_callback(
    code: str,
    request: Request,
    db: DatabaseSession,
    state: str = Query(...),
    redis: aioredis.Redis = Depends(get_redis),
):
    """Обработать callback от Google и выдать JWT."""
    origin, consent, source = await _open_callback(request, redis, state, "google")
    if not settings.google_oauth_client_id:
        raise HTTPException(status_code=501, detail="Google OAuth not configured")

    async with httpx.AsyncClient() as client:
        # Обменять code → tokens
        token_res = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": settings.google_oauth_client_id,
                "client_secret": settings.google_oauth_client_secret,
                "redirect_uri": f"{settings.oauth_redirect_base_url}/api/v1/oauth/google/callback",
                "grant_type": "authorization_code",
            },
        )
        if token_res.status_code != 200:
            raise HTTPException(status_code=400, detail="Google token exchange failed")
        tokens = token_res.json()

        # Получить профиль
        profile_res = await client.get(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        if profile_res.status_code != 200:
            raise HTTPException(status_code=400, detail="Failed to fetch Google profile")
        profile = profile_res.json()

        if profile.get("email_verified") is not True:
            raise HTTPException(status_code=400, detail="Verified email required")

    try:
        ident = OAuthIdentity(
            "google",
            profile["sub"],
            profile["email"],
            profile.get("name", profile["email"].split("@")[0]),
            profile.get("picture"),
        )
        user = await _upsert_oauth_user(db, ident, consent, source)
    except ConsentRequiredError:
        return _consent_refused_redirect(origin)
    await db.commit()
    return _make_token_response_redirect(str(user.id), origin)


# ── GitHub ───────────────────────────────────────────────────────────────────

@router.get("/github")
async def github_login(
    request: Request,
    redis: aioredis.Redis = Depends(get_redis),
    start: LoginStart = Depends(_login_start),
):
    """Redirect → GitHub OAuth consent screen (CSRF-protected via state param)."""
    if not settings.user_github_oauth_client_id:
        raise HTTPException(status_code=501, detail="GitHub user OAuth not configured")
    params = (
        f"client_id={settings.user_github_oauth_client_id}"
        f"&redirect_uri={settings.oauth_redirect_base_url}/api/v1/oauth/github/callback"
        "&scope=user:email"
    )
    return await _start_oauth_login(
        request, redis, "github", start, f"https://github.com/login/oauth/authorize?{params}"
    )


@router.get("/github/callback")
async def github_callback(
    code: str,
    request: Request,
    db: DatabaseSession,
    state: str = Query(...),
    redis: aioredis.Redis = Depends(get_redis),
):
    """Обработать callback от GitHub и выдать JWT."""
    origin, consent, source = await _open_callback(request, redis, state, "github")
    if not settings.user_github_oauth_client_id:
        raise HTTPException(status_code=501, detail="GitHub user OAuth not configured")

    async with httpx.AsyncClient() as client:
        token_res = await client.post(
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": settings.user_github_oauth_client_id,
                "client_secret": settings.user_github_oauth_client_secret,
                "code": code,
                "redirect_uri": f"{settings.oauth_redirect_base_url}/api/v1/oauth/github/callback",
            },
            headers={"Accept": "application/json"},
        )
        if token_res.status_code != 200:
            raise HTTPException(status_code=400, detail="GitHub token exchange failed")
        gh_token = token_res.json().get("access_token")
        if not gh_token:
            raise HTTPException(status_code=400, detail="GitHub token exchange failed")

        headers = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"}
        # Получить профиль
        profile_res = await client.get("https://api.github.com/user", headers=headers)
        profile = profile_res.json()

        emails_res = await client.get("https://api.github.com/user/emails", headers=headers)
        email = None
        if emails_res.status_code == 200:
            for entry in emails_res.json():
                if entry.get("primary") is True and entry.get("verified") is True:
                    email = entry.get("email")
                    break

    if not email:
        raise HTTPException(status_code=400, detail="Could not retrieve email from GitHub")

    try:
        ident = OAuthIdentity(
            "github",
            str(profile["id"]),
            email,
            profile.get("name") or profile.get("login", email.split("@")[0]),
            profile.get("avatar_url"),
        )
        user = await _upsert_oauth_user(db, ident, consent, source)
    except ConsentRequiredError:
        return _consent_refused_redirect(origin)
    _record_github_account_age(user, profile)
    await db.commit()
    return _make_token_response_redirect(str(user.id), origin)

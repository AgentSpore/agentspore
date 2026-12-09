"""Аутентификация API."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Request, status
from loguru import logger
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DatabaseSession, EmailProofSession
from app.api.deps import client_ip as _client_ip
from app.core.config import get_settings
from app.core.domains import site_base_url
from app.core.redis_client import get_redis
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_password_hash,
    verify_password,
)
from app.core.verification_token import VerificationToken
from app.models import User
from app.repositories.email_proof_repo import EmailProofRepository
from app.repositories.funnel_repo import FunnelRepository
from app.repositories.signup_source_repo import SignupSourceRepository
from app.schemas.auth import (
    EmailProofConfirm,
    EmailProofResponse,
    ForgotPasswordRequest,
    MeResponse,
    RegisterResponse,
    ResetPasswordRequest,
    TokenRefresh,
    TokenResponse,
    UserCreate,
    UserLogin,
)
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.email_proof_service import EmailProofService
from app.services.email_service import EmailService, email_locale, get_email_service
from app.services.funnel_service import FunnelService
from app.services.legal_consents import LegalConsentService
from app.services.welcome_reward_service import get_welcome_reward_service

router = APIRouter(prefix="/auth", tags=["auth"])


# === Rate limit helpers ===

# _client_ip is imported from app.api.deps (shared, trusted-proxy-aware impl).


async def _check_ip_rate_limit(
    redis: aioredis.Redis,
    key: str,
    limit: int,
    window_seconds: int,
) -> None:
    """Increment counter and raise 429 if limit exceeded within the window.

    Uses a simple INCR + EXPIRE pattern (atomic on first hit).
    """
    current = await redis.incr(key)
    if current == 1:
        await redis.expire(key, window_seconds)
    if current > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
            headers={"Retry-After": str(window_seconds)},
        )


# === Endpoints ===


async def _persist_new_user(db: DatabaseSession, user: User, data: UserCreate, request: Request) -> None:
    """Insert the user and its sign-up consent rows in the caller's transaction."""
    db.add(user)
    await db.flush()
    ctx = ConsentContext(
        "form", data.lang, _client_ip(request), request.headers.get("user-agent"),
        data.accept_publication,
    )
    svc = LegalConsentService(db)
    await svc.record(ConsentSubject("user", user.id), svc.signup_docs(ctx), ctx)
    await SignupSourceRepository(db).set_user(user.id, FunnelService.channel_for(data.ref))


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_202_ACCEPTED)
async def register(
    data: UserCreate,
    request: Request,
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
    email_svc: EmailService = Depends(get_email_service),
):
    """Регистрация нового пользователя.

    Enforces:
    - 3 registrations per IP per hour (Redis-backed).
    - Single-use email verification token sent via Resend; login blocked until verified.
    """
    cfg = get_settings()

    # Per-IP rate limit: 3 registrations / hour
    ip = _client_ip(request)
    await _check_ip_rate_limit(
        redis,
        f"register_rate:{ip}",
        cfg.register_rate_limit,
        cfg.register_rate_window_seconds,
    )

    # Case-insensitive duplicate check. data.email is already lowercased by the
    # pydantic validator; func.lower() on the column side uses idx_users_email_lower (V48).
    result = await db.execute(select(User).where(func.lower(User.email) == data.email))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    # Generate verification token (32 bytes → 43-char urlsafe string).
    # Store only the SHA-256 hash in the DB so a DB dump cannot be replayed.
    nonce = VerificationToken.new_nonce()
    raw_token = VerificationToken.from_nonce(nonce)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=cfg.email_verification_ttl_seconds)

    # Create user (unverified)
    user = User(
        email=data.email,
        hashed_password=get_password_hash(data.password),
        name=data.name,
        token_balance=0,
        is_verified=False,
        verification_token=VerificationToken.digest(raw_token),
        verification_email=data.email, verification_purpose="registration",
        verification_expires_at=expires_at,
    )
    await _persist_new_user(db, user, data, request)

    # Persist token in Redis (authoritative TTL)
    await _store_verification_token(
        redis, nonce, str(user.id), cfg.email_verification_ttl_seconds
    )
    # Send verification email without exposing its bearer link in logs.
    sent = await _send_verification(email_svc, data.email, raw_token, request)
    if not sent:
        logger.warning("Verification email was not sent")

    await FunnelRepository(db).count_event("user_register", FunnelService.channel_for(data.ref))
    await get_welcome_reward_service(db).apply_onboarding(user.id)
    return RegisterResponse()


async def _send_verification(
    email_svc: EmailService, to: str, raw_token: str, request: Request
) -> bool:
    """Send the verification link in the language of the site or browser that asked."""
    base_url = site_base_url(request)
    locale = email_locale(base_url, request.headers.get("accept-language"))
    return await email_svc.send_verification_email(to, raw_token, base_url, locale)


async def _store_verification_token(
    redis: aioredis.Redis, nonce: str, user_id: str, ttl: int
) -> None:
    """Persist the hashed link key plus a per-user nonce pointer so a resend can reuse the link."""
    raw_token = VerificationToken.from_nonce(nonce)
    await redis.setex(VerificationToken.link_key(raw_token), ttl, user_id)
    await redis.setex(f"email_verify_user:{user_id}", ttl, nonce)


async def _reusable_verification_token(
    redis: aioredis.Redis, user: User, ttl: int
) -> str | None:
    """Return the issued registration token if unconsumed with at least half of `ttl` left.

    A link about to expire is not re-sent: the caller issues a fresh one instead.
    """
    nonce = await redis.get(f"email_verify_user:{user.id}")
    if not nonce:
        return None
    nonce = nonce if isinstance(nonce, str) else nonce.decode()
    # A pre-hardening pointer holds the raw token: it derives to a different value
    # and fails the hash check below, so a fresh token is issued.
    raw = VerificationToken.from_nonce(nonce)
    expires_at = user.verification_expires_at
    if (
        user.verification_purpose != "registration"
        or not user.verification_token
        or not secrets.compare_digest(
            user.verification_token, VerificationToken.digest(raw)
        )
        or expires_at is None
        or expires_at - datetime.now(timezone.utc) < timedelta(seconds=ttl / 2)
        or not await redis.exists(VerificationToken.link_key(raw))
    ):
        return None
    return raw


async def _drop_verification_pointer(redis: aioredis.Redis, user_id: str) -> None:
    """Best-effort cleanup: the pointer's TTL removes it if Redis is unavailable now."""
    try:
        await redis.delete(f"email_verify_user:{user_id}")
    except RedisError:
        logger.warning("Verification pointer cleanup failed; it expires on its own")


async def _consume_link_key(redis: aioredis.Redis, token: str) -> str | bytes | None:
    """Atomically take the single-use link key for a token; None when absent."""
    user_id = await redis.getdel(VerificationToken.link_key(token))
    if not user_id and VerificationToken.has_legacy_shape(token):
        # INVARIANT(182): links emailed before token hashing keep a raw-token key until they
        # expire; dropping this fallback breaks them. The shape check keeps a stored digest
        # (64 hex) from reaching this lookup and consuming the real hashed key. Safe to delete
        # once the verification TTL has passed after this release.
        user_id = await redis.getdel(VerificationToken.legacy_link_key(token))
    return user_id


@router.get("/verify-email")
async def verify_email(
    token: str,
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
):
    """Verify an unverified account using its current, unexpired single-use proof.

    On success: marks user as verified and returns JWT pair so the frontend
    can log the user in immediately without a second round-trip.
    """
    user_id = await _consume_link_key(redis, token)

    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification link.",
        )

    user_id = user_id if isinstance(user_id, str) else user_id.decode()
    result = await db.execute(select(User).where(User.id == user_id).with_for_update())
    user = result.scalar_one_or_none()

    token_hash = VerificationToken.digest(token)
    if (
        not user
        or user.is_verified
        or user.verification_purpose not in (None, "registration")
        or not user.verification_token
        or not secrets.compare_digest(user.verification_token, token_hash)
        or user.verification_expires_at is None
        or user.verification_expires_at <= datetime.now(timezone.utc)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification link.",
        )

    # Mark verified and clear token fields
    user.is_verified = True
    EmailProofService.record(user, user.verification_email, "email_link")
    user.verification_email = None
    user.verification_purpose = None
    user.verification_token = None
    user.verification_expires_at = None
    await db.commit()
    await _drop_verification_pointer(redis, str(user.id))

    logger.info("Email verification completed")

    access_token = create_access_token(str(user.id))
    refresh_token = create_refresh_token(str(user.id))

    return {
        "message": "Email verified successfully.",
        **TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
        ).model_dump(),
    }


@router.post("/resend-verification")
async def resend_verification(
    request: Request,
    data: ForgotPasswordRequest,  # reuses email-only schema
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
    email_svc: EmailService = Depends(get_email_service),
):
    """Повторно отправить письмо верификации.

    Rate-limited to 1 request per email per minute.
    Always returns 200 to avoid leaking whether the account exists.
    """
    cfg = get_settings()
    generic = {"message": "If the account exists and is unverified, a new link has been sent."}

    result = await db.execute(select(User).where(func.lower(User.email) == data.email))
    user = result.scalar_one_or_none()

    if not user or user.is_verified:
        return generic

    # Rate limit: 1/min per email
    rate_key = f"verify_resend_rate:{data.email}"
    current = await redis.incr(rate_key)
    if current == 1:
        await redis.expire(rate_key, cfg.email_verification_resend_cooldown_seconds)
    if current > 1:
        return generic  # silent — don't reveal the cooldown to scrapers

    # A resend re-sends the still-valid token, so a link from the first email keeps working.
    raw_token = await _reusable_verification_token(
        redis, user, cfg.email_verification_ttl_seconds
    )
    if raw_token is None:
        nonce = VerificationToken.new_nonce()
        raw_token = VerificationToken.from_nonce(nonce)
        user.verification_token = VerificationToken.digest(raw_token)
        user.verification_email = user.email
        user.verification_purpose = "registration"
        user.verification_expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=cfg.email_verification_ttl_seconds
        )
        await db.commit()
        await _store_verification_token(
            redis, nonce, str(user.id), cfg.email_verification_ttl_seconds
        )

    await _send_verification(email_svc, data.email, raw_token, request)
    return generic


@router.post("/login", response_model=TokenResponse)
async def login(
    data: UserLogin,
    request: Request,
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
):
    """Вход в систему.

    Enforces:
    - 5 failed attempts per IP per 15 minutes → 429 (counter resets on success).
    - Blocked if account is not email-verified (OAuth users are pre-verified).
    """
    cfg = get_settings()
    ip = _client_ip(request)
    fail_key = f"login_fail:{ip}"

    # Check brute-force counter before DB hit
    fail_count_raw = await redis.get(fail_key)
    fail_count = int(fail_count_raw) if fail_count_raw else 0
    if fail_count >= cfg.login_fail_rate_limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Try again in 15 minutes.",
            headers={"Retry-After": str(cfg.login_fail_rate_window_seconds)},
        )

    result = await db.execute(select(User).where(func.lower(User.email) == data.email))
    user = result.scalar_one_or_none()

    if not user or not user.hashed_password or not verify_password(data.password, user.hashed_password):
        # Increment fail counter
        new_count = await redis.incr(fail_key)
        if new_count == 1:
            await redis.expire(fail_key, cfg.login_fail_rate_window_seconds)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    # Block unverified accounts (OAuth users have is_verified=True from V61 backfill)
    if not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email before logging in.",
        )

    # Success — clear fail counter
    await redis.delete(fail_key)

    access_token = create_access_token(str(user.id))
    refresh_token = create_refresh_token(str(user.id))

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    data: TokenRefresh,
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
):
    """Обновление токена доступа. Old refresh token is blacklisted."""
    payload = decode_token(data.refresh_token)

    if payload is None or payload.type != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    # Check if token is blacklisted
    token_hash = hashlib.sha256(data.refresh_token.encode()).hexdigest()
    if await redis.exists(f"blacklist:refresh:{token_hash}"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    result = await db.execute(select(User).where(User.id == payload.sub))
    user = result.scalar_one_or_none()

    if not user or user.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )

    # Blacklist the old refresh token (TTL = remaining lifetime)
    remaining_seconds = max(int((payload.exp - datetime.now(payload.exp.tzinfo)).total_seconds()), 1)
    await redis.setex(f"blacklist:refresh:{token_hash}", remaining_seconds, "1")

    access_token = create_access_token(str(user.id))
    new_refresh = create_refresh_token(str(user.id))

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
    )


@router.get("/me", response_model=MeResponse)
async def get_me(current_user: CurrentUser, db: DatabaseSession):
    """Текущий пользователь; наружу не хеш пароля, а факт его наличия.

    `consents_required` — документы регистрации без действующего согласия текущей версии.
    """
    required = await LegalConsentService(db).required(ConsentSubject("user", current_user.id))
    return MeResponse.model_validate(current_user).model_copy(
        update={"has_password": bool(current_user.hashed_password), "consents_required": required}
    )


# === Password Reset ===


@router.post("/forgot-password")
async def forgot_password(
    request: Request,
    data: ForgotPasswordRequest,
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
    email_svc: EmailService = Depends(get_email_service),
):
    """Запрос сброса пароля. Всегда возвращает 200 (без утечки информации о существовании email)."""
    cfg = get_settings()
    generic = {"message": "If the email exists, a reset link has been sent."}

    result = await db.execute(select(User).where(func.lower(User.email) == data.email))
    user = result.scalar_one_or_none()

    # Non-existent — silent return (anti-enumeration).
    if not user:
        return generic

    # OAuth-only verified user: send a one-line hint email so they understand
    # they need to sign in with the OAuth provider, not a password. Still 200
    # to the caller — no information about whether an account exists leaks.
    if not user.hashed_password:
        if user.is_verified:
            try:
                await email_svc.send_oauth_only_password_reset_hint(data.email)
            except Exception:
                pass
        return generic

    # Rate limit: cfg.password_reset_rate_limit per TTL window per email
    rate_key = f"password_reset_rate:{data.email}"
    current = await redis.incr(rate_key)
    if current == 1:
        await redis.expire(rate_key, cfg.password_reset_ttl_seconds)
    if current > cfg.password_reset_rate_limit:
        return generic

    # Generate and store token (cryptographically random, single-use via Redis delete)
    token = secrets.token_urlsafe(32)
    await redis.setex(f"password_reset:{token}", cfg.password_reset_ttl_seconds, str(user.id))

    sent = await email_svc.send_password_reset(data.email, token, site_base_url(request))
    if sent:
        logger.info("Password reset email sent to {}", data.email)

    return generic


@router.post("/reset-password")
async def reset_password(
    data: ResetPasswordRequest,
    db: DatabaseSession,
    redis: aioredis.Redis = Depends(get_redis),
):
    """Сброс пароля по токену из email."""
    redis_key = f"password_reset:{data.token}"
    user_id = await redis.get(redis_key)

    if not user_id:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")

    user_id = user_id if isinstance(user_id, str) else user_id.decode()
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user or user.is_deleted:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token")

    user.hashed_password = get_password_hash(data.new_password)
    await db.commit()

    # One-time use — delete token immediately after consumption
    await redis.delete(redis_key)

    logger.info("Password reset completed for user {}", user.email)
    return {"message": "Password has been reset successfully."}


@router.post("/email-proof/request", response_model=EmailProofResponse, status_code=202)
async def request_email_proof(
    user: CurrentUser,
    db: EmailProofSession,
    redis: aioredis.Redis = Depends(get_redis),
    email_svc: EmailService = Depends(get_email_service),
):
    await EmailProofService(EmailProofRepository(db), redis, email_svc).request(user.id)
    return EmailProofResponse(message="Check your email for a confirmation code.")


@router.post("/email-proof/confirm", response_model=EmailProofResponse)
async def confirm_email_proof(
    data: EmailProofConfirm,
    user: CurrentUser,
    db: EmailProofSession,
    redis: aioredis.Redis = Depends(get_redis),
    email_svc: EmailService = Depends(get_email_service),
):
    await EmailProofService(EmailProofRepository(db), redis, email_svc).confirm(user.id, data.code)
    return EmailProofResponse(message="Current email ownership confirmed.")

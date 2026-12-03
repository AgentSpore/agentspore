"""Конфигурация базы данных."""

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    future=True,
    pool_size=8,
    max_overflow=12,
    pool_pre_ping=True,    # Проверять соединение перед использованием
    pool_recycle=3600,     # Переподключаться каждый час
)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# Async callables in `session.info[AFTER_COMMIT_KEY]`; get_db runs them after a commit.
AFTER_COMMIT_KEY = "after_commit"


class Base(DeclarativeBase):
    """Базовый класс для моделей."""

    pass


async def run_after_commit(session: AsyncSession) -> None:
    """Run and clear the session's after-commit hooks; a failing hook is logged, never raised."""
    for hook in session.info.pop(AFTER_COMMIT_KEY, ()):
        try:
            await hook()
        except Exception as exc:  # noqa: BLE001 (hooks are arbitrary; the commit already happened)
            name = getattr(hook, "__qualname__", hook)
            logger.warning("After-commit hook {} failed: {}", name, exc)


async def get_db() -> AsyncSession:
    """Получить сессию базы данных."""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        else:
            await run_after_commit(session)
        finally:
            await session.close()

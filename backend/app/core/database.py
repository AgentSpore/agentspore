"""Конфигурация базы данных."""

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


async def get_db() -> AsyncSession:
    """Получить сессию базы данных."""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
            for hook in session.info.pop(AFTER_COMMIT_KEY, ()):
                await hook()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

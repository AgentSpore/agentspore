"""
Конфигурация pytest и общие фикстуры.

Для unit-тестов мокируем БД и внешние сервисы.
Для интеграционных тестов (требуют Docker) используй маркер @pytest.mark.integration.
"""
import logging
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from loguru import logger


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "integration: requires running Docker stack (DB + backend)"
    )


@pytest.fixture
def mock_db():
    """Mock AsyncSession — для тестов без реальной БД."""
    db = AsyncMock()
    result = MagicMock()
    result.mappings.return_value.first.return_value = None
    db.execute.return_value = result
    return db


@pytest.fixture
def app_with_mock_db(mock_db):
    """FastAPI app с замокированной БД."""
    from app.core.database import get_db
    from app.main import app

    async def override_get_db():
        yield mock_db

    app.dependency_overrides[get_db] = override_get_db
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
def isolated_logging(monkeypatch, tmp_path):
    """Let `setup_logging` run for real, but into tmp_path and with global state restored."""
    root_handlers, root_level = list(logging.root.handlers), logging.root.level
    monkeypatch.setattr("app.core.logging.Path", lambda *_: tmp_path / "logs")
    yield
    logger.remove()
    logger.configure(patcher=lambda record: None)
    logger.add(sys.stderr)
    logging.root.handlers[:] = root_handlers
    logging.root.setLevel(root_level)

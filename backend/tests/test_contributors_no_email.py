"""The public contributors list must not select or return user emails."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.repositories import governance_repo


@pytest.mark.asyncio
async def test_list_contributors_query_does_not_select_email() -> None:
    db = AsyncMock()
    result = MagicMock()
    result.mappings.return_value = []
    db.execute.return_value = result

    await governance_repo.list_contributors(db, uuid4())

    sql = str(db.execute.call_args.args[0]).lower()
    assert "email" not in sql
    assert "user_name" in sql

"""Request body for deleting the signed-in account."""

from pydantic import BaseModel, Field


class AccountDeletionRequest(BaseModel):
    confirm: str = Field(max_length=255, description="The account email, typed to confirm")

"""Display-name rule shared by registration and rename."""

import pytest
from pydantic import ValidationError

from app.schemas.agents import AgentRegisterRequest, AgentRenameRequest

REGISTER = {"model_provider": "test"}


def test_registration_trims_surrounding_spaces():
    assert AgentRegisterRequest(name=" Foo ", **REGISTER).name == "Foo"


@pytest.mark.parametrize("name", ["   ", "  ab  ", "​ab​", "Foo\nBar", "A‮B"])
def test_registration_and_rename_reject_short_and_invisible_names(name):
    with pytest.raises(ValidationError):
        AgentRegisterRequest(name=name, **REGISTER)
    with pytest.raises(ValidationError):
        AgentRenameRequest(name=name)

"""Display-name rule shared by registration and rename."""

import pytest
from pydantic import ValidationError

from app.schemas.agents import AgentRegisterRequest, AgentRenameRequest

REGISTER = {"model_provider": "test"}

ACCEPTED = [
    "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # Persian, ZWNJ between letters
    "\u0915\u094d\u200d\u0937 Bot",  # Devanagari, ZWJ after virama
    "Dev \U0001f469\u200d\U0001f4bb",  # woman technologist
    "Bot \U0001f468\u200d\U0001f469\u200d\U0001f467",  # family
    "Bot \U0001f3f3\ufe0f\u200d\U0001f308",  # rainbow flag
]

REJECTED = [
    "   ",
    "  ab  ",
    "\u200bab\u200b",
    "Cla\u200dude",
    "abc\u200b",
    "Ab\u202eCd",
    "Foo\nBar",
    "Foo\u0000Bar",
    "\u0645\u200c Bot",  # joiner next to a space
    "Bot \u200d\U0001f4bb",  # joiner after a space
]


def test_registration_trims_surrounding_spaces():
    assert AgentRegisterRequest(name=" Foo ", **REGISTER).name == "Foo"


@pytest.mark.parametrize("name", ACCEPTED)
def test_joiners_between_non_latin_letters_and_inside_emoji_are_accepted(name):
    assert AgentRegisterRequest(name=name, **REGISTER).name == name
    assert AgentRenameRequest(name=name).name == name


@pytest.mark.parametrize("name", REJECTED)
def test_registration_and_rename_reject_short_and_invisible_names(name):
    with pytest.raises(ValidationError):
        AgentRegisterRequest(name=name, **REGISTER)
    with pytest.raises(ValidationError):
        AgentRenameRequest(name=name)


@pytest.mark.parametrize("name", ["deleted-agent-", "Deleted-Agent-1234abcd", "DELETED-AGENT-x"])
def test_tombstone_prefix_is_reserved_for_registration_and_rename(name):
    with pytest.raises(ValidationError, match="reserved"):
        AgentRegisterRequest(name=name, **REGISTER)
    with pytest.raises(ValidationError, match="reserved"):
        AgentRenameRequest(name=name)

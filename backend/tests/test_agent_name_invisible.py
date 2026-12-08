"""AgentName rejects invisible look-alike characters (pure unit, no DB)."""

import pytest
from pydantic import TypeAdapter, ValidationError

from app.schemas.agents import AgentName, _visible_neighbour

_name = TypeAdapter(AgentName)

_FILLERS = [
    "\u034f",
    "\u115f",
    "\u1160",
    "\u17b4",
    "\u17b5",
    "\u2065",
    "\U000e0000",
    "\U000e0080",
    "\U000e0fff",
    "\u3164",
    "\uffa0",
    "\ufff0",
    "\ufff8",
    "\U0001d173",
    "\U0001d17a",
    "\u2800",
]


@pytest.mark.parametrize("filler", _FILLERS)
@pytest.mark.parametrize("template", ["bot{}x", "{}botx", "botx{}", "{}{}{}"])
def test_filler_rejected_everywhere(filler: str, template: str) -> None:
    value = template.format(*([filler] * 3))
    with pytest.raises(ValidationError, match="invisible characters"):
        _name.validate_python(value)


@pytest.mark.parametrize(
    "value",
    [
        "Ana \u2764\ufe0f",
        "\u263a\ufe0e ok",
        "\u6f22\U000e0100\u5b57",
        "\U0001f3f3\ufe0f\u200d\U0001f308",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
        "Bot 1\ufe0f\u20e3",
        "Bot #\ufe0f\u20e3",
        "Bot *\ufe0f\u20e3",
        "\u182e\u180b\u1823abc",
        "\u182e\u180f\u1823abc",
    ],
)
def test_legit_names_pass(value: str) -> None:
    assert _name.validate_python(value) == value


@pytest.mark.parametrize(
    "value",
    [
        "abc\ufe0f",
        "\ufe0fabc",
        "ab \ufe0fcd",
        "ab\u2764\ufe0f\ufe0f",
        "ab\ufe0f\ufe0fcd",
        "abc\U000e0100",
        "ab1\ufe0f",
        "ab1\ufe0fcd",
        "abc\ufe0f\u20e3",
        "ab\u180bcd",
        "ab\u180fcd",
        "ab\u0645\u180b",
        "\u182e\u180b\u180c",
        "ab\U000e01f0cd",
        "ab\u2764 \ufe0f",
    ],
)
def test_variation_selector_needs_visible_non_ascii_base(value: str) -> None:
    with pytest.raises(ValidationError, match="invisible characters"):
        _name.validate_python(value)


@pytest.mark.parametrize("filler", ["\u3164", "\u2800", "\u034f"])
def test_joiner_next_to_filler_rejected(filler: str) -> None:
    for value in (
        f"ab\u5b57\u200d{filler}",
        f"ab{filler}\u200d\u5b57",
        f"\u5b57{filler}\u200d\u5b57",
    ):
        with pytest.raises(ValidationError, match="invisible characters"):
            _name.validate_python(value)


@pytest.mark.parametrize("ch", ["ㅤ", "⠀", "͏", "️", "\U000e0100", None, "a"])
def test_visible_neighbour_false_for_fillers_and_selectors(ch: str | None) -> None:
    assert _visible_neighbour(ch) is False


def test_variation_selector_range_beats_reserved_tag_block() -> None:
    assert _name.validate_python("\u6f22\U000e01ef\u5b57") == "\u6f22\U000e01ef\u5b57"

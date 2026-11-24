import pytest

from muninn.cli.common import visible

BIDI_CONTROLS = [
    "؜",
    "‎",
    "‏",
    "‪",
    "‫",
    "‬",
    "‭",
    "‮",
    "⁦",
    "⁧",
    "⁨",
    "⁩",
]


@pytest.mark.parametrize("control", BIDI_CONTROLS)
def test_a_bidirectional_control_character_is_written_out(control: str) -> None:
    shown = visible(f"safe{control}txt.exe")

    assert control not in shown
    assert shown == f"safe\\u{ord(control):04x}txt.exe"


def test_a_zero_width_joiner_in_an_emoji_is_left_alone() -> None:
    family = "\U0001f468‍\U0001f469‍\U0001f467"

    assert visible(family) == family


def test_control_characters_are_still_written_out_and_line_breaks_kept() -> None:
    assert visible("a\x1b[2Jb\n\tc") == "a\\x1b[2Jb\n\tc"

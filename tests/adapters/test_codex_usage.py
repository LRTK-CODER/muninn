from datetime import UTC, datetime

import pytest

from muninn.adapters.codex import codex_usage
from muninn.core.usage import UsageWindow

FIVE_HOURS_END = 1_900_000_000
WEEK_END = 1_900_400_000


def headers(**overrides: str) -> dict[str, str]:
    base = {
        "x-codex-primary-window-minutes": "300",
        "x-codex-primary-used-percent": "63",
        "x-codex-primary-reset-at": str(FIVE_HOURS_END),
        "x-codex-secondary-window-minutes": "10080",
        "x-codex-secondary-used-percent": "20",
        "x-codex-secondary-reset-at": str(WEEK_END),
    }
    return {**base, **{key.replace("_", "-"): value for key, value in overrides.items()}}


def test_both_windows_become_ratios_with_reset_times() -> None:
    assert codex_usage(headers()) == (
        UsageWindow(300, 0.63, datetime.fromtimestamp(FIVE_HOURS_END, tz=UTC)),
        UsageWindow(10080, 0.20, datetime.fromtimestamp(WEEK_END, tz=UTC)),
    )


def test_a_window_of_zero_minutes_is_absent() -> None:
    usage = codex_usage(
        headers(
            x_codex_secondary_window_minutes="0",
            x_codex_secondary_used_percent="0",
            x_codex_secondary_reset_at="",
        )
    )

    assert usage == (UsageWindow(300, 0.63, datetime.fromtimestamp(FIVE_HOURS_END, tz=UTC)),)


def test_two_absent_windows_are_measured_as_empty() -> None:
    assert (
        codex_usage(
            headers(x_codex_primary_window_minutes="0", x_codex_secondary_window_minutes="0")
        )
        == ()
    )


def test_a_ratio_over_one_hundred_percent_is_kept() -> None:
    usage = codex_usage(headers(x_codex_primary_used_percent="104.5"))

    assert usage is not None
    assert usage[0].used_ratio == pytest.approx(1.045)


def test_a_missing_slot_means_not_measured() -> None:
    partial = {k: v for k, v in headers().items() if "secondary" not in k}

    assert codex_usage(partial) is None
    assert codex_usage({}) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"x-codex-primary-window-minutes": "five"},
        {"x-codex-primary-window-minutes": "-300"},
        {"x-codex-primary-window-minutes": "3.5"},
        {"x-codex-primary-used-percent": "lots"},
        {"x-codex-primary-used-percent": "-1"},
        {"x-codex-primary-used-percent": "nan"},
        {"x-codex-primary-used-percent": "inf"},
        {"x-codex-primary-used-percent": ""},
        {"x-codex-primary-reset-at": ""},
        {"x-codex-primary-reset-at": "soon"},
        {"x-codex-primary-reset-at": "1e400"},
        {"x-codex-secondary-reset-at": "99999999999999999999"},
    ],
)
def test_any_unreadable_value_means_not_measured(bad: dict[str, str]) -> None:
    assert codex_usage({**headers(), **bad}) is None


def test_a_missing_value_of_a_present_window_means_not_measured() -> None:
    without_percent = {k: v for k, v in headers().items() if k != "x-codex-primary-used-percent"}
    without_reset = {k: v for k, v in headers().items() if k != "x-codex-secondary-reset-at"}

    assert codex_usage(without_percent) is None
    assert codex_usage(without_reset) is None

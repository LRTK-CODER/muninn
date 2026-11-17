import itertools

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from muninn.core.cvss import _SPECS as SPECS
from muninn.core.cvss import CvssScore, CvssVectorError, CvssVersion, Rating, base_score

V31 = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
V40 = "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"

V3_1_EXAMPLES = [
    ("CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:N/A:N", 3.1, "low"),
    ("CVSS:3.1/AV:L/AC:L/PR:H/UI:N/S:U/C:L/I:L/A:L", 4.2, "medium"),
    ("CVSS:3.1/AV:P/AC:L/PR:N/UI:N/S:U/C:N/I:H/A:N", 4.6, "medium"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:L/I:N/A:N", 5.8, "medium"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1, "medium"),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:L/I:L/A:N", 6.4, "medium"),
    ("CVSS:3.1/AV:N/AC:H/PR:N/UI:N/S:C/C:N/I:H/A:N", 6.8, "medium"),
    ("CVSS:3.1/AV:N/AC:L/PR:H/UI:N/S:U/C:H/I:H/A:H", 7.2, "high"),
    ("CVSS:3.1/AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:H/A:N", 7.4, "high"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N", 7.5, "high"),
    ("CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H", 7.8, "high"),
    ("CVSS:3.1/AV:L/AC:L/PR:H/UI:N/S:C/C:H/I:H/A:H", 8.2, "high"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:L/A:L", 8.6, "high"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H", 8.8, "high"),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:R/S:C/C:H/I:H/A:H", 9.0, "critical"),
    ("CVSS:3.1/AV:A/AC:L/PR:N/UI:N/S:C/C:H/I:N/A:H", 9.3, "critical"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:H/I:H/A:H", 9.6, "critical"),
    (V31, 9.8, "critical"),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:H/I:H/A:H", 9.9, "critical"),
]

V4_0_EXAMPLES = [
    ("CVSS:4.0/AV:L/AC:L/AT:N/PR:N/UI:A/VC:L/VI:N/VA:N/SC:N/SI:N/SA:N", 4.6, "medium"),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:A/VC:N/VI:L/VA:N/SC:N/SI:N/SA:N", 5.1, "medium"),
    ("CVSS:4.0/AV:P/AC:L/AT:P/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N", 5.4, "medium"),
    ("CVSS:4.0/AV:L/AC:L/AT:N/PR:H/UI:N/VC:N/VI:N/VA:N/SC:H/SI:N/SA:N", 5.9, "medium"),
    ("CVSS:4.0/AV:A/AC:L/AT:N/PR:N/UI:N/VC:N/VI:L/VA:N/SC:H/SI:N/SA:H", 6.4, "medium"),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:H/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N", 6.9, "medium"),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N", 7.1, "high"),
    ("CVSS:4.0/AV:L/AC:L/AT:P/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N", 7.3, "high"),
    ("CVSS:4.0/AV:N/AC:L/AT:P/PR:L/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N", 7.7, "high"),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:L/VA:N/SC:L/SI:N/SA:H", 7.8, "high"),
    ("CVSS:4.0/AV:N/AC:L/AT:P/PR:N/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N", 8.2, "high"),
    ("CVSS:4.0/AV:L/AC:L/AT:N/PR:N/UI:P/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N", 8.5, "high"),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N", 8.7, "high"),
    (V40, 9.3, "critical"),
    ("CVSS:4.0/AV:L/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:H/SI:H/SA:H", 9.4, "critical"),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:H/VA:H/SC:H/SI:H/SA:H", 9.4, "critical"),
]


@pytest.mark.parametrize(("vector", "score", "rating"), V3_1_EXAMPLES)
def test_cvss_3_1_examples_score_as_the_specification_states(
    vector: str, score: float, rating: Rating
) -> None:
    assert base_score(CvssVersion.V3_1, vector) == CvssScore(score, rating)


@pytest.mark.parametrize(("vector", "score", "rating"), V4_0_EXAMPLES)
def test_cvss_4_0_examples_score_as_the_specification_states(
    vector: str, score: float, rating: Rating
) -> None:
    assert base_score(CvssVersion.V4_0, vector) == CvssScore(score, rating)


def test_cvss_3_1_metrics_may_come_in_any_order() -> None:
    shuffled = "CVSS:3.1/A:H/I:H/C:H/S:U/UI:N/PR:N/AC:L/AV:N"
    assert base_score(CvssVersion.V3_1, shuffled) == base_score(CvssVersion.V3_1, V31)


def test_a_vector_without_impact_scores_zero_and_none() -> None:
    vector = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N"
    assert base_score(CvssVersion.V3_1, vector) == CvssScore(0.0, "none")


def message(version: CvssVersion, vector: str) -> str:
    with pytest.raises(CvssVectorError) as raised:
        base_score(version, vector)
    return str(raised.value)


def test_a_missing_metric_is_named() -> None:
    text = message(CvssVersion.V3_1, "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H")
    assert "missing" in text
    assert "A" in text.split("missing base metrics:")[1]
    assert "VA" in message(CvssVersion.V4_0, V40.replace("/VA:H", ""))


def test_a_value_that_is_not_allowed_names_the_metric_and_its_values() -> None:
    text = message(CvssVersion.V3_1, V31.replace("AC:L", "AC:X"))
    assert "AC" in text
    assert "L, H" in text
    assert "missing" not in text


def test_the_wrong_version_prefix_is_named() -> None:
    assert "CVSS:3.1" in message(CvssVersion.V3_1, V40)
    assert "CVSS:4.0" in message(CvssVersion.V4_0, V31)
    assert "CVSS:3.1" in message(CvssVersion.V3_1, V31.replace("3.1", "3.0"))


def test_a_vector_without_a_prefix_is_rejected() -> None:
    assert "CVSS:3.1" in message(CvssVersion.V3_1, V31.removeprefix("CVSS:3.1/"))


@pytest.mark.parametrize(
    ("version", "vector", "metric"),
    [
        (CvssVersion.V3_1, V31 + "/E:F", "E"),
        (CvssVersion.V3_1, V31 + "/MAV:N", "MAV"),
        (CvssVersion.V4_0, V40 + "/E:A", "E"),
        (CvssVersion.V4_0, V40 + "/CR:H", "CR"),
        (CvssVersion.V4_0, V40 + "/MAV:N", "MAV"),
        (CvssVersion.V4_0, V40 + "/S:P", "S"),
    ],
)
def test_a_threat_temporal_or_environmental_metric_is_rejected(
    version: CvssVersion, vector: str, metric: str
) -> None:
    assert f"'{metric}' is not a base metric" in message(version, vector)


def test_a_repeated_metric_is_named() -> None:
    assert "metric AV is given more than once" in message(CvssVersion.V3_1, V31 + "/AV:L")


def test_a_malformed_part_is_named() -> None:
    assert "'AV' is not a NAME:VALUE" in message(CvssVersion.V3_1, V31.replace("AV:N", "AV"))
    assert "'' is not a NAME:VALUE" in message(CvssVersion.V3_1, V31 + "/")


def test_every_problem_is_in_one_message() -> None:
    text = message(CvssVersion.V3_1, "CVSS:3.0/AV:X/AC:L/AC:H/E:F/PR:N")
    for named in (
        "CVSS:3.1",
        "AV",
        "more than once",
        "'E'",
        "missing base metrics: UI, S, C, I, A",
    ):
        assert named in text


def test_cvss_4_0_metrics_must_be_in_the_specified_order() -> None:
    swapped = V40.replace("/AC:L/AT:N", "/AT:N/AC:L")
    assert "order" in message(CvssVersion.V4_0, swapped)


def test_an_empty_vector_is_rejected() -> None:
    assert "CVSS:4.0" in message(CvssVersion.V4_0, "")


def test_every_cvss_3_1_vector_the_table_builds_scores_between_0_and_10() -> None:
    metrics = SPECS[CvssVersion.V3_1].metrics
    vectors = [
        "CVSS:3.1/"
        + "/".join(f"{name}:{value}" for name, value in zip(metrics, values, strict=True))
        for values in itertools.product(*metrics.values())
    ]
    assert len(vectors) == 2592
    for vector in vectors:
        scored = base_score(CvssVersion.V3_1, vector)
        assert 0.0 <= scored.score <= 10.0
        assert (scored.rating == "none") == (scored.score == 0.0)


@given(st.tuples(*(st.sampled_from(values) for values in SPECS[CvssVersion.V4_0].metrics.values())))
@settings(max_examples=300, deadline=None)
def test_sampled_cvss_4_0_vectors_score_between_0_and_10(values: tuple[str, ...]) -> None:
    metrics = SPECS[CvssVersion.V4_0].metrics
    vector = "CVSS:4.0/" + "/".join(f"{n}:{v}" for n, v in zip(metrics, values, strict=True))
    assert 0.0 <= base_score(CvssVersion.V4_0, vector).score <= 10.0

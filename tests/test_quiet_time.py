"""A loss_over_time question states how long a run stays without events before it counts as settled."""

from fractions import Fraction
from typing import Any

import pytest
from test_timed_capture import attach_time, diamond, healthy_result

import netlab_model as n


def _asked(quiet_time: object | None) -> tuple[n.Request, dict[str, Any]]:
    doc, _, _ = diamond()
    if quiet_time is not None:
        doc["questions"]["q"]["quiet_time"] = quiet_time
    request = n.ask(n.build_model(doc), "q")
    row = healthy_result(request)
    # The run's last event is at 0 and its routing settles at exactly 1/20 of its horizon of 1/10.
    row["convergence"].update(stable_from="1/20", last_fib_update="1/20")
    return request, row


def test_an_omitted_quiet_time_is_zero() -> None:
    request, row = _asked(None)
    assert request.time is not None and request.time.quiet_time == 0
    assert attach_time(request, row).value("stable_from", 0) == Fraction(1, 20)


def test_the_run_states_the_quiet_time_of_its_question() -> None:
    request, row = _asked(0.05)
    assert request.time is not None and request.time.quiet_time == Fraction(1, 20)
    # Stable from 1/20 to the end of coverage at 1/10: exactly the quiet time.
    row["run"]["quiet_time"] = "1/20"
    assert attach_time(request, row).value("stable_from", 0) == Fraction(1, 20)
    row["run"]["quiet_time"] = 0
    with pytest.raises(ValueError) as refused:
        attach_time(request, row)
    assert str(refused.value) == (
        "answers /answers/0/result/studies/0/runs/0/run/quiet_time: "
        "time run quiet_time does not match the request"
    )


def test_a_stable_stretch_shorter_than_the_quiet_time_does_not_converge() -> None:
    request, row = _asked(0.06)
    # 1/10 - 1/20 = 1/20 of stable coverage is less than the quiet time of 3/50.
    row["run"]["quiet_time"] = "3/50"
    with pytest.raises(n.Refused, match="at least the quiet time"):
        attach_time(request, row)


@pytest.mark.parametrize(("value", "rule"), [(-1, "range"), ("long", "type")])
def test_a_quiet_time_is_a_time_of_zero_or_more(value: object, rule: str) -> None:
    doc, _, _ = diamond()
    doc["questions"]["q"]["quiet_time"] = value
    with pytest.raises(n.Refused) as refused:
        n.build_model(doc)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.places[0].key_path) == (rule, ("questions", "q", "quiet_time"))


@pytest.mark.parametrize("quiet_time", [0.1, 0.2])
def test_a_quiet_time_at_or_beyond_the_horizon_is_refused(quiet_time: float) -> None:
    # The diamond's horizon is 0.1: no stretch inside [0, 0.1) lasts 0.1 or longer, so no run could converge.
    doc, _, _ = diamond()
    doc["questions"]["q"]["quiet_time"] = quiet_time
    with pytest.raises(n.Refused) as refused:
        n.build_model(doc)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements, issue.places[0].key_path) == (
        "range",
        f"question 'q': quiet_time {quiet_time} must be less than the horizon 0.1; "
        "no run could stay quiet that long within it",
        ("q",),
        ("questions", "q", "quiet_time"),
    )
    # Just below the horizon, a run that settles at once can still converge.
    doc["questions"]["q"]["quiet_time"] = 0.099
    assert n.ask(n.build_model(doc), "q").time is not None


def test_only_a_time_question_states_a_quiet_time() -> None:
    doc, _, _ = diamond()
    doc["questions"]["fit"] = {"type": "placement", "demands": "d", "quiet_time": 1}
    with pytest.raises(n.Refused) as refused:
        n.build_model(doc)
    (issue,) = refused.value.refusals
    assert issue.places[0].key_path == ("questions", "fit", "quiet_time")

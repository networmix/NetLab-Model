"""A result study reports a failed case by one typed diagnostic and reads its cases from the request."""

from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest
from test_questions import _solution  # pyright: ignore[reportPrivateUsage]

import netlab_model as n

DOC: dict[str, Any] = {
    "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 3}}},
    "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
    "demands": {"d": {"source": "a", "destination": "b", "rate": 5}},
    "failures": {"cut": {"links": "ab", "any": 1, "effect": "down"}},
    "questions": {"fit": {"type": "placement", "demands": "d", "failures": "cut", "max_loss": 5}},
}


def _setup(
    status: str = "ok", outputs: n.CaseOutputs | None = None
) -> tuple[n.Model, n.Request, n.ResultStudy]:
    model = n.build_model(DOC)
    request = n.ask(model, "fit")
    (spec,) = request.studies
    # Case 0 is healthy: capacity 3 carries 3 of 5 units. Case 1 has ab down: none arrive, a loss of 5
    # that meets the bound. A case with no answer reports no counts.
    offered = 5 if status == "ok" else 0
    study = _solution(request, spec, [[5], [offered]], [[3], [0]])
    return model, request, replace(study, status=("ok", status), case_outputs=outputs)


def _attach(model: n.Model, request: n.Request, study: n.ResultStudy) -> n.Answer[n.Study]:
    return n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))


def _failed(kind: str, message: str) -> n.CaseOutputs:
    return n.CaseOutputs(2, failures={1: n.ForwardingFailure(kind, message)})


@pytest.mark.parametrize("name", ["cases", "message", "messages"])
def test_a_result_study_carries_no_case_axis_or_text_diagnostic(name: str) -> None:
    _, _, study = _setup()
    with pytest.raises(TypeError, match=name):
        replace(study, **{name: None})


def test_an_attached_study_reads_the_request_cases() -> None:
    model, request, study = _setup()
    answer = _attach(model, request, study)
    assert answer.verdict == "held"
    assert answer.studies[0].cases is request.studies[0].cases
    assert answer.studies[0].cases.cause_rows == ((), (("down", ("cut", "links", 0)),))


def test_a_failed_case_reports_its_typed_diagnostic() -> None:
    model, request, failed = _setup("failed", _failed("reaction", "no route computation"))
    with pytest.raises(n.BoundRefused) as refused:
        _attach(model, request, failed)
    (issue,) = refused.value.refusals
    assert issue.message == "question 'fit', state (), study 'cut', case 1: no route computation"
    assert refused.value.studies[0].failure(0) is None
    assert refused.value.studies[0].failure(1) == n.ForwardingFailure("reaction", "no route computation")


@pytest.mark.parametrize(
    ("status", "outputs", "message"),
    [
        ("ok", _failed("reaction", "spurious"), "case 1 is ok but carries a forwarding failure"),
        ("failed", None, "case 1 failed without a forwarding failure"),
        (
            "reaction",
            _failed("loss_iteration", "loop"),
            "case 1 has status 'reaction' and a loss_iteration failure",
        ),
        ("failed", _failed("other", "x"), "case 1: unknown forwarding failure kind 'other'"),
        ("failed", _failed("reaction", ""), "case 1 needs a forwarding failure message"),
        (
            "failed",
            n.CaseOutputs(2, failures={1: {"kind": "reaction", "message": "x"}}),  # pyright: ignore[reportArgumentType]
            "case 1: give a ForwardingFailure, not {'kind': 'reaction', 'message': 'x'}",
        ),
        (
            "failed",
            n.CaseOutputs(2, failures={1: n.ForwardingFailure("reaction", "x", in_source="false")}),  # pyright: ignore[reportArgumentType]
            "case 1: in_source is True or False, not 'false'",
        ),
    ],
)
def test_case_status_and_diagnostic_agree(status: str, outputs: n.CaseOutputs | None, message: str) -> None:
    model, request, study = _setup(status, outputs)
    with pytest.raises(ValueError, match=f"^result study 0 \\('cut', state 0\\) {message}$"):
        _attach(model, request, study)

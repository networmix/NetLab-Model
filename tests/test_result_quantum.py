"""A static result answers at the fixed or inherited quantum; an automatic resolution takes any."""

import re
from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest
from test_questions import _proved, _solution  # pyright: ignore[reportPrivateUsage]

import netlab_model as n


def _doc(*, scaled: bool = False, **units: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 3}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 5}},
        "questions": {"fit": {"type": "placement", "demands": "d", "max_loss": 2}},
    }
    if scaled:
        doc["questions"].update(
            most={"type": "max_scale", "demands": "d", "resolution": 0.5},
            scaled={"type": "placement", "demands": "d", "scale": "most"},
        )
    if units:
        doc["units"] = units
    return doc


def _result(request: n.Request, q: object, offered: int, delivered: int) -> n.Result[n.ResultStudy]:
    (spec,) = request.studies
    return n.Result(request.token, q, (_solution(request, spec, [[offered]], [[delivered]]),))  # pyright: ignore[reportArgumentType]


def _report(q: Fraction) -> n.StaticEvidence:
    return n.StaticEvidence(
        n.UnitsReport(q, "manual", Fraction(1, 1000), True, "declared", None, None, None, None, 3, 0, ())
    )


def test_a_fixed_resolution_refuses_another_quantum() -> None:
    model = n.build_model(_doc(resolution=1))
    request = n.ask(model, "fit")
    # At q = 1 the rate 5 is 5 units on capacity 3: 3 delivered, 2 lost, the bound of 2 holds.
    assert n.attach(model, request, _result(request, 1, 5, 3)).verdict == "held"
    # The same counts at q = 2 would mean 10 offered and 6 delivered on capacity 3.
    with pytest.raises(ValueError, match="^Result quantum 2 differs from units.resolution 1$"):
        n.attach(model, request, _result(request, 2, 5, 3))


def test_an_automatic_resolution_takes_the_solver_quantum() -> None:
    model = n.build_model(_doc())
    request = n.ask(model, "fit")
    # At q = 1/2 the rate 5 is 10 units, of which capacity 3 carries 6.
    answer = n.attach(model, request, _result(request, Fraction(1, 2), 10, 6))
    assert answer.verdict == "held"


def test_an_inherited_quantum_refuses_another() -> None:
    model = n.build_model(_doc(scaled=True))
    most = n.ask(model, "most")
    (spec,) = most.studies
    supplied = _proved(most, _solution(most, spec, [[10]], [[6]]), (Fraction(1, 2),), Fraction(1, 2))
    answer = n.attach(model, most, n.Result(most.token, Fraction(1, 2), (supplied,)))
    request = n.ask(model, "scaled", answers={"most": answer})
    with pytest.raises(
        ValueError, match=r"^Result quantum 1 differs from the quantum 1/2 of scale answer 'most'$"
    ):
        n.attach(model, request, _result(request, 1, 3, 3))


def test_the_units_report_states_the_result_quantum() -> None:
    model = n.build_model(_doc())
    request = n.ask(model, "fit")
    result = _result(request, Fraction(1, 2), 10, 6)
    assert n.attach(model, request, replace(result, evidence=_report(Fraction(1, 2)))).verdict == "held"
    with pytest.raises(ValueError, match="^units report quantum 1 differs from the result quantum 1/2$"):
        n.attach(model, request, replace(result, evidence=_report(Fraction(1))))


@pytest.mark.parametrize("q", [True, 1.0, Fraction(0)])
def test_the_units_report_states_an_exact_quantum(q: object) -> None:
    # True and 1.0 compare equal to the result's 1, but neither is an exact quantum: export refuses them too.
    model = n.build_model(_doc(resolution=1))
    request = n.ask(model, "fit")
    result = replace(_result(request, 1, 5, 3), evidence=_report(q))  # pyright: ignore[reportArgumentType]
    with pytest.raises(
        ValueError, match=f"^{re.escape(f'a units report requires a positive exact q, not {q!r}')}$"
    ):
        n.attach(model, request, result)

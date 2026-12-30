"""The grid of a max_scale answer: whole multiples of `resolution`, at most `up_to`."""

import json
import math
import re
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from test_answers_document import VERSIONS, placement_row, totals, units
from test_questions import _proof, _proved, _refused, _solution  # pyright: ignore[reportPrivateUsage]

import netlab_model as n


def _doc(**fields: Any) -> dict[str, Any]:
    return {
        "network": {
            "nodes": {"s": {}, "t": {}},
            "links": {"st": {"ends": ["s", "t"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "s", "destination": "t", "rate": 1}},
        "questions": {
            "most": {"type": "max_scale", "demands": "d", **fields},
            "fit": {"type": "placement", "demands": "d"},
        },
    }


def _attach(model: n.Model, name: str, factor: object) -> n.Answer[n.Study]:
    request = n.ask(model, name)
    (spec,) = request.studies
    # At the quantum 1/8, rate 1 offers 2 units more at each step of 1/4: no two multiples offer alike.
    q = Fraction(1, 8)
    study = _proved(request, _solution(request, spec, [[1]], [[1]]), (factor,), q)
    return n.attach(model, request, n.Result(request.token, q, (study,)))


def test_the_request_carries_the_exact_grid() -> None:
    # 0.25 is read as the exact decimal 1/4; 3 is twelve steps of it.
    request = n.ask(n.build_model(_doc(resolution=0.25, up_to=3)), "most")
    assert (request.scale_resolution, request.scale_up_to) == (Fraction(1, 4), 3)
    unbounded = n.ask(n.build_model(_doc(resolution=2)), "most")
    assert (unbounded.scale_resolution, unbounded.scale_up_to) == (2, None)
    placement = n.ask(n.build_model(_doc(resolution=2)), "fit")
    assert (placement.scale_resolution, placement.scale_up_to) == (None, None)


def test_a_max_scale_question_without_resolution_is_refused_when_asked() -> None:
    model = n.build_model(_doc())
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "most")
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "presence",
        "question 'most' must state resolution, the step of its scale factors",
        ("most",),
    )
    assert issue.places[0].key_path == ("questions", "most")


def test_up_to_off_the_grid_is_refused_at_up_to() -> None:
    # 5/4 is two and a half steps of 1/2.
    model = n.build_model(_doc(resolution=0.5, up_to=1.25))
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "most")
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "range",
        "question 'most': up_to 5/4 is not a whole multiple of resolution 1/2",
    )
    assert issue.places[0].key_path == ("questions", "most", "up_to")


@pytest.mark.parametrize(("field", "value"), [("resolution", 0), ("resolution", -1), ("up_to", 0)])
def test_a_grid_amount_must_be_positive(tmp_path: Path, field: str, value: int) -> None:
    fields = {"resolution": 1} | {field: value}
    _refused(_doc(**fields), tmp_path / "grid.yaml", "range", "", ("questions", "most", field))


@pytest.mark.parametrize("field", ["resolution", "up_to"])
def test_a_grid_field_belongs_to_max_scale(tmp_path: Path, field: str) -> None:
    doc = _doc(resolution=1)
    doc["questions"]["fit"][field] = 1
    _refused(
        doc,
        tmp_path / "placement.yaml",
        "rule-refused",
        f"placement does not take {field}",
        ("questions", "fit", field),
    )


def test_attach_takes_factors_on_the_grid_up_to_the_bound() -> None:
    model = n.build_model(_doc(resolution=0.25, up_to=3))
    assert _attach(model, "most", Fraction(3, 4)).scalar == Fraction(3, 4)
    assert _attach(model, "most", 3).scalar == 3


@pytest.mark.parametrize(
    ("factor", "reason"),
    [
        (Fraction(3, 8), "is no positive whole multiple of resolution 1/4"),
        (0, "is no positive whole multiple of resolution 1/4"),
        (Fraction(-1, 4), "is no positive whole multiple of resolution 1/4"),
        (True, "is no positive whole multiple of resolution 1/4"),
        (0.5, "is no positive whole multiple of resolution 1/4"),
        (Fraction(13, 4), "is above up_to 3"),
    ],
)
def test_attach_refuses_a_factor_off_the_grid(factor: object, reason: str) -> None:
    model = n.build_model(_doc(resolution=0.25, up_to=3))
    with pytest.raises(ValueError, match=reason):
        _attach(model, "most", factor)


def test_attach_refuses_a_factor_on_another_question() -> None:
    model = n.build_model(_doc(resolution=1))
    with pytest.raises(ValueError, match="gives scale factors to a placement question"):
        _attach(model, "fit", 1)


def test_a_case_without_its_search_is_refused_at_the_case() -> None:
    model = n.build_model(_doc(resolution=0.5, up_to=2))
    request = n.ask(model, "most")
    (spec,) = request.studies
    proved = _proved(request, _solution(request, spec, [[1]], [[1]]), (1,))
    n.attach(model, request, n.Result(request.token, Fraction(1), (proved,)))
    unproved = (replace(proved, evidence=None), replace(proved, evidence=(n.CaseEvidence(),)))
    for study in (*unproved, replace(proved, scale=(None,), evidence=None)):
        with pytest.raises(
            ValueError,
            match=re.escape("result study 0 (None, state 0) case 0: a max_scale case gives its search"),
        ):
            n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))


def test_the_answer_owns_its_factors_in_case_order() -> None:
    model = n.build_model(_doc(resolution=0.5, up_to=2))
    request = n.ask(model, "most")
    (spec,) = request.studies
    solved = _solution(request, spec, [[1]], [[1]])
    factors: list[object] = [1]
    answer = n.attach(
        model,
        request,
        n.Result(
            request.token, Fraction(1), (replace(solved, scale=factors, evidence=(_proof(request, 1),)),)
        ),
    )
    # 7/3 is off the grid; changing the list given to the result changes nothing the answer reads.
    factors[0] = Fraction(7, 3)
    assert (answer.scalar, answer.studies[0].value("scale", 0)) == (1, 1)
    for unordered in ({1}, {1: "not a factor"}):
        with pytest.raises(
            ValueError, match=r"^scale gives one factor or None per case, in case order, not "
        ):
            replace(solved, scale=unordered)


def _scaled(**fields: Any) -> n.Model:
    doc = _doc(**fields)
    doc["questions"]["fit"]["scale"] = "most"
    return n.build_model(doc)


def test_a_scale_answer_is_read_only_on_the_grid_it_searched() -> None:
    # 5/2 lies on the grid of 1/2 up to 3. Read again, the same model takes it; with another step or bound
    # the question would find another factor (5/2 is not even on the grid of 1 up to 1).
    model = _scaled(resolution=0.5, up_to=3)
    answer = _attach(model, "most", Fraction(5, 2))
    assert n.ask(n.build_model(n.model_document(model)), "fit", answers={"most": answer}).scale == Fraction(
        5, 2
    )
    for fields, now in (
        ({"resolution": 1, "up_to": 1}, "resolution 1 up to 1"),
        ({"resolution": 1, "up_to": 3}, "resolution 1 up to 3"),
        ({"resolution": 0.5}, "resolution 1/2"),
    ):
        changed = _scaled(**fields)
        with pytest.raises(n.Refused) as refused:
            n.ask(changed, "fit", answers={"most": answer})
        (issue,) = refused.value.refusals
        searched = "The answer given for 'most' searched resolution 1/2 up to 3"
        assert (issue.rule, issue.message, issue.elements) == (
            "invalid-question",
            f"{searched}; 'most' states {now}. Ask 'most' again",
            ("most",),
        )
        assert issue.places[0].key_path == ("questions", "fit", "scale")
    with pytest.raises(n.Refused, match="searched no request"):
        n.ask(model, "fit", answers={"most": replace(answer, request=None)})


def _rate_four(rate: int = 4, **fields: Any) -> n.Model:
    # Rate 4 on one link of capacity 10: a factor fits while 4 x factor, in whole units rounded up, is at
    # most 10. The document is read as captured text, so a refusal can name its place.
    doc = _doc(**fields)
    doc["demands"]["d"]["rate"] = rate
    return n.build_model(n.read_document(json.dumps(doc), name="most.yaml"))


def _probe(index: int, factor: Fraction | int) -> n.ScaleProbe:
    asked = math.ceil(4 * factor)
    outcome = "feasible" if asked <= 10 else "infeasible"
    return n.ScaleProbe(index, factor, outcome, totals(asked, min(asked, 10)))


def _searched(
    model: n.Model,
    factor: Fraction | int | None,
    stop: str,
    history: list[n.ScaleProbe],
    bound: Fraction | int | None = None,
) -> n.Answer[n.Study]:
    request = n.ask(model, "most")
    best = next((p.index for p in history if p.scale == factor and p.outcome == "feasible"), None)
    count = 0 if factor is None else math.ceil(4 * factor)
    evidence = n.CaseEvidence(
        None if best is None else (placement_row(count, count),),
        None if best is None else totals(count, count),
        search=n.ScaleSearch(cast(Any, stop), best, tuple(history), bound=bound),
    )
    zero = np.zeros((1, 1), dtype=np.int64)
    rate = request.demands.rate.value_at(0)
    study = n.ResultStudy(
        None,
        ("ok",),
        zero,
        zero,
        zero,
        zero,
        zero,
        None,
        None,
        (rate,),
        (rate,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts={},
        state=0,
        scale=(factor,),
        evidence=(evidence,),
    )
    return n.attach(
        model, request, n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
    )


HALVES = [Fraction(k, 2) for k in range(1, 7)]  # 1/2 .. 3 on the grid of 1/2 up to 3


def test_a_search_that_establishes_its_scale_is_the_answer() -> None:
    model = _rate_four(resolution=0.5, up_to=3)
    # 5/2 asks 10 units and fits; 3 asks 12 and does not.
    found = _searched(model, Fraction(5, 2), "resolution", [_probe(i, f) for i, f in enumerate(HALVES)])
    assert found.scalar == Fraction(5, 2)
    beyond = n.ScaleProbe(
        1, 3, "range", range_refusal=n.RangeRefusal("demands.d.rate", "amount", "too many units", 12, 1, 11)
    )
    assert _searched(
        model, Fraction(5, 2), "offer_range", [_probe(0, Fraction(5, 2)), beyond]
    ).scalar == Fraction(5, 2)
    bounded = _rate_four(resolution=0.5, up_to=2)
    assert _searched(bounded, 2, "up_to", [_probe(0, 2)]).scalar == 2
    # Even the first step of 3 asks 12 units: no factor fits, and the answer says so.
    # 4 x factor fits in 10 only up to 5/2, which the solver states as its bound.
    alone = _rate_four(resolution=3)
    assert _searched(alone, None, "resolution", [_probe(0, 3)], Fraction(5, 2)).scalar is None


@pytest.mark.parametrize(
    ("factor", "stop", "history", "reason"),
    [
        (
            1,
            "up_to",
            [_probe(0, 1)],
            "stop 'up_to' does not establish scale 1 as the largest on resolution 1/2 up to 3",
        ),
        (1, "resolution", [_probe(0, 1)], "stop 'resolution' does not establish scale 1 as the largest"),
        (
            1,
            "resolution",
            [
                _probe(0, 1),
                n.ScaleProbe(
                    1, Fraction(3, 2), "failed", failure=n.ForwardingFailure("loss_iteration", "loop")
                ),
            ],
            "stop 'resolution' does not establish scale 1 as the largest",
        ),
        (
            2,
            "resolution",
            [_probe(0, 2), _probe(1, 3)],
            "stop 'resolution' does not establish scale 2 as the largest",
        ),
        (
            1,
            "resolution",
            [_probe(0, 1), _probe(1, Fraction(3, 2))],
            "probe scale 3/2 fits above its scale 1",
        ),
        (
            Fraction(5, 2),
            "resolution",
            [_probe(0, Fraction(1, 3)), *(_probe(i + 1, f) for i, f in enumerate(HALVES))],
            "probe 0: scale Fraction(1, 3) is off the grid of resolution 1/2 up to 3",
        ),
        (
            Fraction(5, 2),
            "resolution",
            [*(_probe(i, f) for i, f in enumerate(HALVES)), _probe(6, 4)],
            "probe 6: scale 4 is off the grid of resolution 1/2 up to 3",
        ),
        (
            Fraction(5, 2),
            "resolution",
            [*(_probe(i, f) for i, f in enumerate(HALVES)), n.ScaleProbe(6, Fraction(1, 2), "failed")],
            "probe 6 is failed, so it gives failure",
        ),
    ],
)
def test_a_search_that_does_not_establish_its_scale_is_refused(
    factor: Fraction | int, stop: str, history: list[n.ScaleProbe], reason: str
) -> None:
    model = _rate_four(resolution=0.5, up_to=3)
    with pytest.raises(
        ValueError, match=re.escape(f"result study 0 (None, state 0) case 0{reason}"[: -len(reason)])
    ) as error:
        _searched(model, factor, stop, history)
    assert reason in str(error.value)


def _eighths(index: int, eighths: int) -> n.ScaleProbe:
    return _probe(index, Fraction(eighths, 8))


def test_a_search_shows_that_no_multiple_up_to_its_bound_fits() -> None:
    # On the grid of 1/8, rate 4 offers ceil(k / 2) units at k/8: 21/8 and 11/4 offer 11, 23/8 and 3 offer 12.
    # 5/2 offers 10 and fits; 3 is the solver's bound.
    model = _rate_four(resolution=0.125)
    honest = [_eighths(0, 24), _eighths(1, 22), _eighths(2, 20), _eighths(3, 21)]
    assert _searched(model, Fraction(5, 2), "resolution", honest, 3).scalar == Fraction(5, 2)
    # Without the probe at 3, nothing shows that 23/8 does not fit.
    unproved = "scale 23/8 was not shown not to fit, so the search up to 3 does not establish scale 5/2"
    with pytest.raises(ValueError, match=re.escape(unproved)):
        _searched(model, Fraction(5, 2), "resolution", [_eighths(0, 22), _eighths(1, 20), _eighths(2, 21)], 3)
    # 3 offers 12 units and 11/4 offers 11: the probe at 3 says nothing about 11/4.
    with pytest.raises(ValueError, match=re.escape("scale 11/4 was not shown not to fit")):
        _searched(model, Fraction(5, 2), "resolution", [_eighths(0, 24), _eighths(1, 20), _eighths(2, 21)], 3)
    with pytest.raises(ValueError, match=re.escape("bound 2 is below its scale 5/2")):
        _searched(model, Fraction(5, 2), "resolution", honest, 2)


def test_a_search_that_stops_at_the_first_multiple_that_does_not_fit_proves_nothing_above() -> None:
    # Where a smaller factor can fail while a larger one fits, 1 not fitting says nothing about 3/2 or 2.
    model = _rate_four(resolution=0.5)
    stopped = [
        n.ScaleProbe(0, 1, "infeasible", totals(4, 3)),
        n.ScaleProbe(1, Fraction(1, 2), "feasible", totals(2, 2)),
    ]
    for bound, reach in ((None, "with no bound"), (Fraction(5, 2), "up to 5/2")):
        with pytest.raises(
            ValueError, match=re.escape(f"scale 3/2 was not shown not to fit, so the search {reach}")
        ):
            _searched(model, Fraction(1, 2), "resolution", stopped, bound)
    with pytest.raises(ValueError, match=re.escape("scale 1 was not shown not to fit")):
        _searched(model, None, "resolution", [n.ScaleProbe(0, Fraction(1, 2), "infeasible", totals(2, 1))])


def test_a_probe_agrees_with_its_totals_at_its_own_scale() -> None:
    model = _rate_four(resolution=0.5, up_to=3)
    good = [_probe(i, f) for i, f in enumerate(HALVES)]
    contradicted = [*good[:4], replace(good[4], totals=totals(10, 9)), good[5]]
    with pytest.raises(ValueError, match=re.escape("probe 4 is feasible but its totals say feasible=False")):
        _searched(model, Fraction(5, 2), "resolution", contradicted)
    # 12 units are what 3 asks; 5/2 asks 10.
    elsewhere = [*good[:4], replace(good[4], totals=totals(12, 12)), good[5]]
    with pytest.raises(
        ValueError, match=re.escape("probe 4: its totals ask 12 units, but the case asks 10 at scale 5/2")
    ):
        _searched(model, Fraction(5, 2), "resolution", elsewhere)


def test_a_question_whose_cases_all_fit_every_multiple_is_refused_at_the_question() -> None:
    # Rate 0 asks nothing at any factor, so every multiple fits.
    with pytest.raises(n.Refused) as refused:
        _searched(_rate_four(0, resolution=0.5), None, "unbounded", [])
    (issue,) = refused.value.refusals
    assert issue.rule == "invalid-question" and issue.message.endswith("write up_to to bound it")
    assert [(place.source, place.key_path) for place in issue.places] == [
        ("most.yaml", ("questions", "most"))
    ]


def test_a_probe_cannot_fail_as_an_unfinished_search() -> None:
    model = _rate_four(resolution=0.5, up_to=3)
    failed = n.ScaleProbe(1, 3, "failed", failure=n.ForwardingFailure("search", "budget"))
    with pytest.raises(ValueError, match=re.escape("probe 1: unknown forwarding failure kind 'search'")):
        _searched(model, Fraction(5, 2), "resolution", [_probe(0, Fraction(5, 2)), failed])


def test_a_failed_case_leaves_the_largest_scale_unknown() -> None:
    model = _rate_four(resolution=0.5, up_to=3)
    request = n.ask(model, "most")
    (spec,) = request.studies
    failed = replace(
        _solution(request, spec, [[0]], [[0]]),
        status=("reaction",),
        case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", "no route")}),
    )

    def attach(factor: object) -> n.Answer[n.Study]:
        result = n.Result(request.token, Fraction(1), (replace(failed, scale=(factor,)),))
        return n.attach(model, request, result)

    with pytest.raises(
        ValueError, match=re.escape("result study 0 (None, state 0) case 0 has no answer but gives scale 1")
    ):
        attach(1)
    with pytest.raises(n.BoundRefused) as refused:
        attach(None)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "engine-refused",
        "question 'most', state (), study None, case 0: no route",
    )
    assert [(place.source, place.key_path) for place in issue.places] == [
        ("most.yaml", ("questions", "most"))
    ]
    assert refused.value.cases == ((0, 0),)


def _line(rate: int, capacity: int, step: Fraction | int, failure: dict[str, str] | None = None) -> n.Model:
    # One demand from A to B over one link, at the quantum 1.
    question: dict[str, Any] = {"type": "max_scale", "demands": "**", "resolution": float(step)}
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {"nodes": {"A": {}, "B": {}}, "links": {"L": {"ends": ["A", "B"], "capacity": capacity}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": rate}},
        "questions": {"most": question},
    }
    if failure is not None:
        doc["failures"] = {"cut": failure}
        question["failures"] = "cut"
    return n.build_model(doc)


def _scale_result(
    model: n.Model, *cases: tuple[Fraction | int | None, n.CaseEvidence]
) -> tuple[n.Request, n.Result[n.ResultStudy]]:
    """A request for `most`, and a result answering each case with a factor and the evidence of its search."""
    request = n.ask(model, "most")
    (planned,) = request.studies
    count = len(request.demands.rows)
    zero = np.zeros((len(cases), count), dtype=np.int64)
    rates = tuple(request.demands.rate.value_at(i) for i in range(count))
    study = n.ResultStudy(
        planned.name,
        ("ok",) * len(cases),
        zero,
        zero,
        zero,
        zero,
        zero,
        None,
        None,
        rates,
        rates,
        (0,) * count,
        (None,) * count,
        leaves=request.leaves,
        leaf_amounts={},
        state=0,
        scale=tuple(factor for factor, _ in cases),
        evidence=tuple(evidence for _, evidence in cases),
    )
    return request, n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))


def _attach_scale(model: n.Model, *cases: tuple[Fraction | int | None, n.CaseEvidence]) -> n.Answer[n.Study]:
    return n.attach(model, *_scale_result(model, *cases))


def _best(search: n.ScaleSearch) -> n.CaseEvidence:
    """The case evidence of `search`, with its best placement when it has one."""
    if search.best_probe is None:
        return n.CaseEvidence(search=search)
    asked = cast(n.PlacementTotals, search.history[search.best_probe].totals)
    units_asked = asked.reference_request_units
    return n.CaseEvidence((placement_row(units_asked, units_asked),), asked, search=search)


def _te_turn() -> n.Model:
    # Rate 4 from a to d, then rate 2 from b to c, on links of capacity 4. At factor 1 the first demand takes
    # b-c on its cheapest path and the second does not fit; at 2 it fills a-b-d and a-c-d and frees b-c. Only
    # 8 units leave a, so 2 is the largest factor: 1 and 3/2 do not fit below it.
    links = {
        "ab": ("a", "b", 1),
        "bc": ("b", "c", 1),
        "cd": ("c", "d", 1),
        "ac": ("a", "c", 3),
        "bd": ("b", "d", 3),
    }
    return n.build_model(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {name: dict[str, object]() for name in "abcd"},
                "links": {k: {"ends": [s, t], "capacity": 4, "metric": m} for k, (s, t, m) in links.items()},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "centralized_te"}}},
            "demands": {
                "all": {
                    "exclude": [{"links": k, "from": t} for k, (_, t, _) in links.items()],
                    "demands": {
                        "high": {"source": "a", "destination": "d", "rate": 4, "priority": 0},
                        "next": {"source": "b", "destination": "c", "rate": 2, "priority": 1},
                    },
                }
            },
            "questions": {"most": {"type": "max_scale", "demands": "**", "resolution": 0.5}},
        }
    )


def test_a_probe_asks_exactly_what_its_case_asks_at_its_scale() -> None:
    # At k/2 the demands offer 2k and k units. Measured: 1/2 fits (3 units), 1 does not (6), 3/2 does not (9),
    # 2 fits (12), 5/2 does not (15); the solver's bound 5/2 is right.
    model = _te_turn()
    probe = {
        Fraction(1, 2): n.ScaleProbe(0, Fraction(1, 2), "feasible", totals(3, 3)),
        Fraction(1): n.ScaleProbe(0, 1, "infeasible", totals(6, 4)),
        Fraction(3, 2): n.ScaleProbe(0, Fraction(3, 2), "infeasible", totals(9, 8)),
        Fraction(2): n.ScaleProbe(0, 2, "feasible", totals(12, 12)),
        Fraction(5, 2): n.ScaleProbe(0, Fraction(5, 2), "infeasible", totals(15, 12)),
    }

    def search(scales: list[Fraction], best: int, **changed: Any) -> n.ScaleSearch:
        history = tuple(
            replace(probe[s], index=i, **(changed if i == len(scales) - 1 else {}))
            for i, s in enumerate(scales)
        )
        return n.ScaleSearch("resolution", best, history, bound=Fraction(5, 2))

    honest = search([Fraction(5, 2), Fraction(2)], 1)
    assert _attach_scale(model, (2, _best(honest))).scalar == 2
    # The probe at 2 repeats what 3/2 measured: 9 units asked, 8 delivered. 2 offers 8 and 4 units, so 12.
    order = [Fraction(5, 2), Fraction(1), Fraction(1, 2), Fraction(3, 2), Fraction(2)]
    stale = search(order, 2, outcome="infeasible", totals=totals(9, 8))
    with pytest.raises(
        ValueError,
        match=re.escape("case 0: probe 4: its totals ask 9 units, but the case asks 12 at scale 2"),
    ):
        _attach_scale(model, (Fraction(1, 2), _best(stale)))
    with pytest.raises(ValueError, match=re.escape("probe scale 2 fits above its scale 1/2")):
        _attach_scale(model, (Fraction(1, 2), _best(search(order, 2))))


def test_probes_with_the_same_offers_fit_alike() -> None:
    # Rate 1 at the quantum 1: 1/4, 1/2 and 1 all offer one unit, 5/4 offers two.
    model = _line(1, 1, Fraction(1, 4))
    history = (
        n.ScaleProbe(0, Fraction(1, 4), "feasible", totals(1, 1)),
        n.ScaleProbe(1, Fraction(1, 2), "infeasible", totals(1, 0)),
        n.ScaleProbe(2, 1, "infeasible", totals(1, 0)),
        n.ScaleProbe(3, Fraction(5, 4), "infeasible", totals(2, 1)),
    )
    contradicted = n.ScaleSearch("resolution", 0, history, bound=Fraction(5, 4))
    with pytest.raises(
        ValueError,
        match=re.escape(
            "probe 1 is infeasible at scale 1/2, but probe 0 has the same offers and is feasible"
        ),
    ):
        _attach_scale(model, (Fraction(1, 4), _best(contradicted)))
    honest = n.ScaleSearch(
        "resolution",
        1,
        (replace(history[3], index=0), replace(history[2], index=1, outcome="feasible", totals=totals(1, 1))),
        bound=Fraction(5, 4),
    )
    assert _attach_scale(model, (1, _best(honest))).scalar == 1


def _range(index: int, scale: Fraction | int, q: Fraction | int = 1) -> n.ScaleProbe:
    refusal = n.RangeRefusal("demands.d.rate", "amount", "too many units", 2**62, q, 2**62)
    return n.ScaleProbe(index, scale, "range", range_refusal=refusal)


def test_no_probe_fits_at_or_above_one_that_cannot_be_offered() -> None:
    # Rate 2 on capacity 6 at the grid of 1: 3 fits (6 units), 4 does not (8).
    model = _line(2, 6, 1)
    honest = (n.ScaleProbe(0, 4, "infeasible", totals(8, 6)), n.ScaleProbe(1, 3, "feasible", totals(6, 6)))
    assert _attach_scale(model, (3, _best(n.ScaleSearch("resolution", 1, honest, bound=4)))).scalar == 3
    # Offers only grow with the factor: a refusal at 2 contradicts 3 fitting.
    below = n.ScaleSearch("resolution", 1, (*honest, _range(2, 2)), bound=4)
    with pytest.raises(
        ValueError,
        match=re.escape("probe 1 is feasible at scale 3, but probe 2 could not be offered at scale 2"),
    ):
        _attach_scale(model, (3, _best(below)))
    # A refusal at another quantum says nothing about this case's offers.
    foreign = n.ScaleSearch("offer_range", None, (_range(0, 1, Fraction(1, 2)),), bound=4)
    with pytest.raises(
        ValueError,
        match=re.escape("probe 0 could not be offered at quantum 1/2, but the case's quantum is 1"),
    ):
        _attach_scale(model, (None, _best(foreign)))


UNBOUNDED = n.CaseEvidence(search=n.ScaleSearch("unbounded", None, (), bound=None))


def test_every_multiple_fits_only_where_nothing_is_asked() -> None:
    proof = n.ScaleSearch(
        "resolution",
        1,
        (n.ScaleProbe(0, 4, "infeasible", totals(8, 6)), n.ScaleProbe(1, 3, "feasible", totals(6, 6))),
        bound=4,
    )
    # With L cut, A and B are both live: the demand asks more at each multiple and no network fits it all.
    cut = _line(2, 6, 1, {"links": "L"})
    with pytest.raises(
        ValueError,
        match=re.escape(
            "case 1: stop 'unbounded' says every multiple fits, but a demand with live ends grows without "
            "bound"
        ),
    ):
        _attach_scale(cut, (3, _best(proof)), (None, UNBOUNDED))
    # With A failed, the demand is excused: nothing is asked, so every multiple fits. A probe the solver
    # kept, asking nothing, is published with it.
    down = _line(2, 6, 1, {"nodes": "A"})
    asked_nothing = n.ScaleProbe(0, 1, "feasible", totals(0, 0))
    kept = n.CaseEvidence(search=n.ScaleSearch("unbounded", None, (asked_nothing,), bound=None))
    answer = _attach_scale(down, (3, _best(proof)), (None, kept))
    assert answer.scalar == 3
    document = n.project_answers(down, [answer], versions=VERSIONS)
    assert document["answers"][0]["result"]["studies"][0]["cases"][1]["history"][0]["outcome"] == "feasible"
    # Read without the model, a probe of such a case still asks nothing.
    asking = deepcopy(document)
    asking["answers"][0]["result"]["studies"][0]["cases"][1]["history"][0]["totals"].update(
        reference_request_units=2, delivered_units=2
    )
    with pytest.raises(
        ValueError, match=re.escape("stop 'unbounded' says nothing is asked, but probe 0 asks")
    ):
        n.build_answers(asking)


def test_attach_requires_the_evidence_each_probe_outcome_gives() -> None:
    model = _line(2, 6, 1)
    infeasible, feasible = (
        n.ScaleProbe(0, 4, "infeasible", totals(8, 6)),
        n.ScaleProbe(1, 3, "feasible", totals(6, 6)),
    )
    for history, reason in (
        ((replace(infeasible, totals=None), feasible), "probe 0 is infeasible, so it gives totals"),
        ((n.ScaleProbe(0, 4, "range"), feasible), "probe 0 is range, so it gives range_refusal"),
        (
            (replace(infeasible, failure=n.ForwardingFailure("reaction", "loop")), feasible),
            "probe 0 is infeasible, so it gives no failure",
        ),
    ):
        search = n.ScaleSearch(
            "resolution" if history[0].outcome != "range" else "offer_range", 1, history, bound=4
        )
        with pytest.raises(ValueError, match=re.escape(f"case 0: {reason}")):
            _attach_scale(model, (3, _best(search)))
    honest = n.ScaleSearch("resolution", 1, (infeasible, feasible), bound=4)
    # The best placement's totals are those of its probe.
    stale = replace(_best(honest), totals=totals(3, 3))
    with pytest.raises(ValueError, match=re.escape("its best placement totals differ from those of probe 1")):
        _attach_scale(model, (3, stale))
    # Without the detailed evidence, the search alone is checked and accepted.
    assert _attach_scale(model, (3, n.CaseEvidence(search=honest))).scalar == 3


def _excusing() -> tuple[n.Model, n.Answer[n.Study]]:
    """A pair and a pairwise demand of three routers. Router B fails in case 1, and everything in case 2."""
    model = n.build_model(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {"A": {}, "B": {}, "C": {}},
                "links": {name: {"ends": list(name), "capacity": 100} for name in ("AB", "BC", "AC")},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "pair": {"source": "A", "destination": "B", "rate": 40},
                "mesh": {"source": "**", "destination": "**", "mode": "pairwise", "rate": 5},
                "self": {"source": "A", "destination": "A", "rate": 7},
            },
            "failures": {"one": {"nodes": "B"}, "all": {"nodes": "**", "any": "all"}},
            "questions": {
                "most": {"type": "max_scale", "demands": "**", "resolution": 1, "failures": ["one", "all"]}
            },
        }
    )
    request = n.ask(model, "most")
    assert request.demand_names == ("mesh", "pair", "self")
    q = Fraction(1)
    studies: list[n.ResultStudy] = []
    for planned in request.studies:
        blank = replace(
            _solution(request, planned, [[]] * 2, [[]] * 2),
            declared=(5, 40, 7),
            resolved=(5, 40, 0),
            discarded=(0, 0, 7),
            discard_reason=(None, None, "self_pair"),
        )
        proved = _proved(request, blank, (None, None), q)
        if planned.name == "all":
            assert proved.evidence is not None
            proved = replace(proved, evidence=(proved.evidence[0], UNBOUNDED))
        studies.append(proved)
    result = n.Result(request.token, q, tuple(studies), evidence=units(request, q))
    return model, n.attach(model, request, result)


def test_a_scale_case_says_what_it_offers_and_what_it_excuses() -> None:
    _, answer = _excusing()
    one, everything = answer.studies
    # The rate that a demand to itself discards is in neither.
    assert one.offer(0) == n.ScaleOffer(45, 0)
    # Without B, the pair and four of the six router pairs lose an end.
    assert one.offer(1) == n.ScaleOffer(Fraction(5, 3), Fraction(130, 3))
    assert everything.offer(1) == n.ScaleOffer(0, 45)
    request = n.ask(n.build_model(_doc()), "fit")
    result = _solution(request, request.studies[0], [[1]], [[1]])
    placed = n.attach(request.model, request, n.Result(request.token, Fraction(1), (result,)))
    with pytest.raises(ValueError, match="did not search for a scale"):
        placed.studies[0].offer(0)


@pytest.mark.parametrize(
    ("study", "offer", "detached"),
    [
        (0, {"offered": 45, "excused": 1}, "offers or excuses the whole resolved rate of 45"),
        (1, {"offered": 1, "excused": 44}, "stop 'unbounded' contradicts an offer of 1"),
        (0, {"offered": 5, "excused": 40}, None),
    ],
)
def test_a_document_with_another_offer_is_refused(
    study: int, offer: dict[str, Any], detached: str | None
) -> None:
    model, answer = _excusing()
    document = n.project_answers(model, [answer], versions=VERSIONS)
    assert n.build_answers(document) == n.build_answers(document, model=model) == document
    case = document["answers"][0]["result"]["studies"][study]["cases"][1]
    case["offer"] = offer
    if detached is None:
        n.build_answers(document)
        with pytest.raises(ValueError, match="cases/1/offer/offered: must be 5/3, by question 'most'"):
            n.build_answers(document, model=model)
    else:
        with pytest.raises(ValueError, match=detached):
            n.build_answers(document)


@pytest.mark.parametrize("search", [{}, n.CaseEvidence(), "unbounded"])
def test_a_search_of_another_type_is_refused_at_its_case(search: object) -> None:
    model = _line(2, 6, 1)
    reason = f"case 0: give its search as a ScaleSearch, not {type(search).__name__}"
    with pytest.raises(ValueError, match=f"^result study 0 \\(None, state 0\\) {re.escape(reason)}$"):
        _attach_scale(model, (3, n.CaseEvidence(search=cast(n.ScaleSearch, search))))


def test_projection_runs_the_search_check_on_a_study_built_by_hand() -> None:
    model = _line(2, 6, 1)
    honest = n.ScaleSearch(
        "resolution",
        1,
        (n.ScaleProbe(0, 4, "infeasible", totals(8, 6)), n.ScaleProbe(1, 3, "feasible", totals(6, 6))),
        bound=4,
    )
    request, result = _scale_result(model, (3, _best(honest)))
    answer = n.attach(model, request, result)
    assert n.project_answers(model, [answer], versions=VERSIONS)["answers"][0]["result"]["scale"] == 3
    (study,) = result.studies
    # Only `attach` compares the search with the demands, so a document shows less.
    raw = replace(study, evidence=(_best(replace(honest, bound=1)),))
    hand = n.Study(raw, request, Fraction(1), answer.view_digest, request.studies[0])
    with pytest.raises(ValueError, match="/cases/0/bound: bound 1 is below its scale 3"):
        n.project_answers(model, [replace(answer, studies=(hand,))], versions=VERSIONS)


def test_a_detached_document_keeps_the_relations_of_its_search() -> None:
    # Read without its model, a document cannot say what a case asks, but its fields must agree.
    model = _line(2, 6, 1)
    honest = n.ScaleSearch(
        "resolution",
        1,
        (n.ScaleProbe(0, 4, "infeasible", totals(8, 6)), n.ScaleProbe(1, 3, "feasible", totals(6, 6))),
        bound=4,
    )
    document = n.project_answers(model, [_attach_scale(model, (3, _best(honest)))], versions=VERSIONS)
    assert n.build_answers(document) == document

    def edited(**fields: Any) -> dict[str, Any]:
        changed = deepcopy(document)
        changed["answers"][0]["result"]["studies"][0]["cases"][0].update(fields)
        return changed

    unlimited = edited(stop_reason="unbounded", scale=None, best_probe=None, history=[], bound=None)
    del unlimited["answers"][0]["result"]["studies"][0]["cases"][0]["rows"]
    del unlimited["answers"][0]["result"]["studies"][0]["cases"][0]["totals"]
    unlimited["answers"][0]["result"]["scale"] = None
    unlimited["answers"][0]["result"]["studies"][0]["cases"][0]["offer"] = {"offered": 0, "excused": 2}
    case = document["answers"][0]["result"]["studies"][0]["cases"][0]
    # Stop up_to with no probe that fits: the case has no factor, so up_to cannot be it.
    missing = edited(
        stop_reason="up_to",
        scale=None,
        best_probe=None,
        bound=None,
        history=[
            {
                **case["history"][1],
                "index": 0,
                "scale": 1,
                "outcome": "infeasible",
                "totals": case["history"][0]["totals"],
            }
        ],
    )
    del missing["answers"][0]["result"]["studies"][0]["cases"][0]["rows"]
    del missing["answers"][0]["result"]["studies"][0]["cases"][0]["totals"]
    missing["answers"][0]["result"]["scale"] = None
    at = "/answers/0/result/studies/0/cases/0"
    for bad, reason in (
        (
            edited(stop_reason="up_to", bound=None),
            f"{at}/history/0/scale: stop 'up_to' says scale 3 is up_to, but probe 0 lies above it",
        ),
        (missing, f"{at}/stop_reason: stop 'up_to' needs a feasible probe at its scale"),
        (
            edited(history=[*case["history"], {**case["history"][0], "index": 2, "scale": 3}]),
            f"{at}/history/2/outcome: probe 2 is infeasible at scale 3, but probe 1 has the same scale and "
            "is feasible",
        ),
        (edited(bound=1), f"{at}/bound: bound 1 is below its scale 3"),
        (edited(bound=-1), f"{at}/bound: bound Fraction(-1, 1) is no exact number at least 0"),
        (edited(stop_reason="unbounded"), f"{at}: stop 'unbounded' gives no scale, best probe or bound"),
        (
            edited(best_probe=0, history=[{**case["history"][1], "index": 0}]),
            f"{at}/stop_reason: stop 'resolution' has no infeasible probe above scale 3",
        ),
        (
            edited(
                history=[*case["history"], {**case["history"][0], "index": 2, "scale": 2, "outcome": "range"}]
            ),
            f"{at}/history/2/totals: probe 2 is range, so it gives no totals",
        ),
        (unlimited, "/answers/0/result/scale: every judged case fits every multiple of resolution"),
    ):
        with pytest.raises(ValueError, match=re.escape(reason)):
            n.build_answers(bad)

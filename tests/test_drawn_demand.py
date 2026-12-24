"""Uncertain demand: what is drawn, what a question asks, and what its answer keeps."""

import json
from copy import deepcopy
from fractions import Fraction as F
from math import log
from pathlib import Path
from statistics import fmean, stdev
from typing import Any

import numpy as np
import pytest
from test_answers_document import VERSIONS, placement_row, totals, units
from test_delay_bounds import snapshot, verdict

import netlab_model as n

SPREAD = {"mean": 1, "distribution": "lognormal", "sigma": 0.3}


def triangle(**question: object) -> dict[str, Any]:
    """Two demands under one drawn set. Cutting ab or ac is the only failure."""
    fields = {"iterations": 6, "seed": 11, **question}
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"a": {}, "b": {}, "c": {}},
            "links": {x: {"ends": list(x), "capacity": 100} for x in ("ab", "bc", "ac")},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {
            "m": {
                "scale": SPREAD,
                "demands": {
                    "ab": {"source": "a", "destination": "b", "rate": 80, "priority": 0},
                    "ac": {"source": "a", "destination": "c", "rate": 40, "priority": 1},
                },
            }
        },
        "failures": {"cut": {"links": ["ab", "ac"], "any": 1}},
        "questions": {"q": {"type": "placement", "demands": "m", **fields}},
    }


def ask(doc: dict[str, Any], name: str = "q") -> n.Request:
    return n.ask(n.build_model(doc), name)


def factors(request: n.Request) -> list[tuple[int | F, ...]]:
    return list(request.studies[0].demand_factors)


def refusal(doc: dict[str, Any]) -> n.Refusal:
    with pytest.raises(n.Refused) as error:
        ask(doc)
    return error.value.refusals[0]


def test_each_draw_is_a_case_and_the_whole_set_moves_together() -> None:
    request = ask(triangle())
    (study,) = request.studies
    assert (study.name, study.kind, study.iterations, study.seed) == (None, "drawn", 6, 11)
    assert study.cases.occurrences == (0, 1, 1, 1, 1, 1, 1)
    assert request.case_amounts(0, 0) == (80, 40)
    drawn = factors(request)
    assert drawn[0] == (1,) and len(set(drawn)) == 7
    for case, (factor,) in enumerate(drawn):
        assert request.case_amounts(0, case) == (80 * factor, 40 * factor)
    one = request.for_case(0, 4)
    assert one.studies[0].demand_factors == (drawn[0], drawn[4])
    assert one.case_amounts(0, 1) == request.case_amounts(0, 4)


def test_factors_have_the_written_mean_and_spread() -> None:
    doc = triangle(iterations=4000)
    doc["demands"]["m"]["scale"] = {"mean": 2, "distribution": "lognormal", "sigma": 0.5}
    request = ask(doc)
    assert request.case_amounts(0, 0) == (160, 80)
    logs = [log(factor) for (factor,) in factors(request)[1:]]
    # A mean of one needs ln to centre on -sigma^2/2. Both tolerances are four standard errors.
    assert fmean(logs) == pytest.approx(-0.125, abs=4 * 0.5 / 4000**0.5)
    assert stdev(logs) == pytest.approx(0.5, abs=4 * 0.5 / 8000**0.5)


def test_a_draw_depends_only_on_seed_number_and_address() -> None:
    expected = factors(ask(triangle()))
    doc = triangle(iterations=9, failures="cut")
    doc["demands"]["m"]["demands"]["bc"] = {"source": "b", "destination": "c", "rate": 1, "priority": 2}
    doc["demands"]["other"] = {"source": "a", "destination": "b", "rate": 1, "priority": 3, "scale": SPREAD}
    doc["questions"]["q"]["demands"] = ["m", "other"]
    request = ask(doc)
    column = [scale.address for scale in request.demands.drawn_scales].index("m")
    assert [(row[column],) for row in factors(request)][:7] == expected
    assert factors(ask(triangle(seed=12)))[1:] != expected[1:]


def test_nested_scales_multiply_and_a_rule_gives_each_demand_its_own() -> None:
    doc = triangle()
    doc["rules"] = [{"demands": "m/*", "set": {"scale": SPREAD}}]
    request = ask(doc)
    scales, sources = request.demands.drawn_scales, request.demands.drawn_by
    named = [{scales[i].address for i in row} for row in sources]
    assert named == [{"m", "m/ab"}, {"m", "m/ac"}]
    row = dict(zip((scale.address for scale in scales), factors(request)[1], strict=True))
    assert len(set(row.values())) == 3
    assert request.case_amounts(0, 1) == (80 * row["m"] * row["m/ab"], 40 * row["m"] * row["m/ac"])


def test_failures_are_drawn_as_without_uncertain_demand_in_every_plan_state() -> None:
    doc = triangle(failures="cut", iterations=20)
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {"p": {"select": {"links": "bc"}, "drain": "hard"}}
    doc["questions"]["q"]["maintenance"] = ["p"]
    constant = deepcopy(doc)
    constant["demands"]["m"]["scale"] = 1
    request, plain = ask(doc), ask(constant)
    assert [state.tasks for state in request.states] == [state.tasks for state in plain.states]
    assert len(request.studies) == 2
    for study, other in zip(request.studies, plain.studies, strict=True):
        assert study.demand_factors == request.studies[0].demand_factors
        assert other.demand_factors == () and other.cases.occurrences is not None
        counted = {
            causes: study.cases.causes[1:].count(causes) for causes in dict.fromkeys(study.cases.causes[1:])
        }
        assert counted == dict(zip(other.cases.causes[1:], other.cases.occurrences[1:], strict=True))


def test_only_the_question_that_reads_the_demand_draws_it() -> None:
    doc = triangle()
    doc["demands"]["fixed"] = {"source": "a", "destination": "b", "rate": 1}
    doc["questions"]["f"] = {"type": "placement", "demands": "fixed"}
    request = ask(doc, "f")
    assert request.studies[0].demand_factors == () and request.demands.drawn_scales == ()


TE = {"routing": "centralized_te"}
FORECAST = {**TE, "traffic_matrix": "forecast"}


@pytest.mark.parametrize(
    ("forwarding", "rule", "field"),
    [
        (TE, "missing-rule", "routing"),
        ({**TE, "headroom": 2}, "rule-refused", "headroom"),
        ({**TE, "traffic_matrix": "measured", "headroom": 2}, "rule-refused", "headroom"),
        ({**FORECAST, "headroom": 0.9}, "range", "headroom"),
        ({"routing": "shortest_paths", "traffic_matrix": "forecast"}, "unknown-key", "traffic_matrix"),
        ({"routing": "shortest_paths", "allocation": "optimized"}, "release-1", "allocation"),
        ({"routing": "shortest_paths", "tie_break": "higher_headroom"}, "release-1", "tie_break"),
    ],
)
def test_forwarding_that_needs_or_cannot_take_the_traffic_matrix(
    forwarding: dict[str, object], rule: str, field: str
) -> None:
    doc = triangle()
    doc["domains"]["net"]["forwarding"] = forwarding
    issue = refusal(doc)
    assert (issue.rule, issue.places[0].key_path) == (rule, ("domains", "net", "forwarding", field))


def test_the_model_hands_the_traffic_matrix_and_headroom_to_the_solver() -> None:
    doc = triangle()
    doc["domains"]["net"]["forwarding"] = {**FORECAST, "headroom": 1.8}
    (policy,) = ask(doc).forwarding_models
    assert (policy.options["traffic_matrix"], policy.headroom) == ("forecast", F(9, 5))
    mesh = {"demands": "m/ab", "count": 2, **TE}
    doc["domains"]["net"]["meshes"] = {"t": {**mesh, "traffic_matrix": "measured"}}
    assert refusal(doc).rule == "release-1"  # Who takes the spare capacity first is not stated.
    doc["domains"]["net"]["forwarding"]["headroom"] = 1
    assert sorted(str(p.options["traffic_matrix"]) for p in ask(doc).forwarding_models) == [
        "forecast",
        "measured",
    ]
    del doc["domains"]["net"]["meshes"]["t"]["traffic_matrix"]
    assert refusal(doc).rule == "missing-rule"


@pytest.mark.parametrize(
    ("change", "rule", "field"),
    [
        ({"iterations": None, "seed": None}, "presence", "q"),
        ({"type": "max_scale", "resolution": 1}, "release-1", "iterations"),
        ({"type": "loss_over_time", "horizon": 1, "failures": "cut"}, "release-1", "q"),
    ],
)
def test_questions_that_cannot_draw_the_demand(change: dict[str, object], rule: str, field: str) -> None:
    doc = triangle()
    fields = {**doc["questions"]["q"], **change}
    doc["questions"]["q"] = {key: value for key, value in fields.items() if value is not None}
    issue = refusal(doc)
    assert (issue.rule, issue.places[0].key_path[-1]) == (rule, field)


def test_a_question_over_constant_demand_still_needs_failures_to_draw() -> None:
    doc = triangle()
    doc["demands"]["m"]["scale"] = 1
    with pytest.raises(n.Refused, match="write failures for the drawn study"):
        n.build_model(doc)


@pytest.mark.parametrize(
    "scale",
    [
        {"distribution": "lognormal", "sigma": 0.3},
        {"mean": 1, "sigma": 0.3},
        {"mean": 1, "distribution": "lognormal"},
        {**SPREAD, "sigma": 0},
        {**SPREAD, "mean": -1},
        {**SPREAD, "distribution": "constant"},
    ],
)
def test_an_incomplete_or_impossible_spread_is_refused(scale: dict[str, object]) -> None:
    doc = triangle()
    doc["demands"]["m"]["scale"] = scale
    with pytest.raises(n.Refused) as error:
        n.build_model(doc)
    assert error.value.refusals[0].places[0].key_path[:3] == ("demands", "m", "scale")


def test_two_statements_of_one_scale_agree_or_are_refused(tmp_path: Path) -> None:
    doc = triangle()
    repeated: dict[str, object] = dict(SPREAD)
    doc["rules"] = [{"demands": "m", "set": {"scale": repeated}}]
    model = n.build_model(doc)
    assert model.demands.column("scale").value_at(0) == SPREAD
    path = tmp_path / "written.yaml"
    path.write_text(n.write_model(model), encoding="utf-8")
    assert n.read_model(path) == model
    assert factors(n.ask(n.read_model(path), "q")) == factors(ask(triangle()))
    repeated["sigma"] = 0.4
    with pytest.raises(n.Refused, match="conflicting statements for scale"):
        n.build_model(doc)


def by_class(**limits: object) -> dict[str, Any]:
    """Constant demand of three classes over one link of 100: 40 of class 0, 60 of class 1, 25 of class 2."""
    doc = triangle(**limits)
    del doc["questions"]["q"]["iterations"], doc["questions"]["q"]["seed"]
    ends = {"source": "a", "destination": "b"}
    doc["demands"] = {
        "m": {
            "demands": {
                "gold": {**ends, "rate": 40, "priority": 0},
                "web": {**ends, "rate": 60, "priority": 1},
                "bulk": {**ends, "rate": 25, "priority": 2},
            }
        }
    }
    return doc


UPPER = {"match": {"priority": {"<=": 1}}}


def test_a_loss_ratio_counts_the_selected_demands_together() -> None:
    limits = [
        {"demands": UPPER, "limit": 0.1},
        {"demands": "m/bulk", "limit": 0.8},
        {"demands": "m", "limit": 0.24},
    ]
    model = n.build_model(by_class(max_loss_ratio=limits, max_loss=[{"demands": "m/web", "limit": 10}]))
    request = n.ask(model, "q")
    assert request.max_loss_ratio == (
        n.DemandBound(0, F(1, 10), (0, 1)),
        n.DemandBound(1, F(4, 5), (2,)),
        n.DemandBound(2, F(6, 25), (0, 1, 2)),
    )
    offered = [(40, 60, 25)]
    # web loses 10 of 60 and bulk 20 of 25: 10/100, 20/25 and 30/125. All meet their limits exactly.
    held = n.attach(model, request, snapshot(request, offered, [(40, 50, 5)], None))
    assert held.verdict == "held"
    broken = n.attach(model, request, snapshot(request, offered, [(40, 49, 4)], None))
    assert verdict(broken) == [
        (0, "max_loss", 0, 11, 10),
        (0, "max_loss_ratio", 0, F(11, 100), F(1, 10)),
        (0, "max_loss_ratio", 1, F(21, 25), F(4, 5)),
        (0, "max_loss_ratio", 2, F(32, 125), F(6, 25)),
    ]
    # Traffic of an end that is down is not offered, and a class with nothing offered meets its limit.
    idle = snapshot(request, [(0, 0, 0)], [(0, 0, 0)], None, excused=[(40, 60, 25)])
    assert n.attach(model, request, idle).verdict == "held"
    # A class that no limit selects may lose everything.
    doc = by_class(max_loss_ratio=[{"demands": UPPER, "limit": 0}])
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert n.attach(model, request, snapshot(request, offered, [(40, 60, 0)], None)).verdict == "held"


def test_a_limit_must_select_a_demand_of_the_question() -> None:
    doc = by_class(max_loss_ratio=[{"demands": "m/bulk", "limit": 0}], demands="m/gold")
    with pytest.raises(n.Refused) as error:
        n.build_model(doc)
    (issue,) = error.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert issue.places[0].key_path == ("questions", "q", "max_loss_ratio", n.Index(0), "demands")


def test_the_document_keeps_the_limits_and_checks_the_violations(tmp_path: Path) -> None:
    model = n.build_model(by_class(max_loss_ratio=[{"demands": UPPER, "limit": 0.1}]))
    request = n.ask(model, "q")
    answer = n.attach(model, request, snapshot(request, [(40, 60, 25)], [(40, 40, 0)], None))
    document = n.project_answers(model, [answer], versions=VERSIONS)
    assert document["schema"] == "netlab-answers/7"
    (row,) = document["answers"]
    assert row["result"]["loss_bounds"] == [
        {"bound": "max_loss_ratio", "key": 0, "limit": "1/10", "demands": ["m/gold", "m/web"]}
    ]
    assert row["violations"] == [
        {
            "state": [],
            "study": None,
            "case": 0,
            "bound": "max_loss_ratio",
            "key": 0,
            "value": "1/5",
            "limit": "1/10",
        }
    ]
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    row["violations"][0]["value"] = "1/4"
    with pytest.raises(ValueError, match="loss violations disagree with the measured losses"):
        n.build_answers(document)


def test_the_document_keeps_every_draw_of_the_demand() -> None:
    model = n.build_model(triangle(max_loss_ratio=0.01, iterations=2, failures="cut"))
    request = n.ask(model, "q")
    rows = [(80, 40), (81, 40), (77, 38)]
    answer = n.attach(model, request, snapshot(request, rows, [(80, 40), (81, 40), (77, 28)], None))
    assert verdict(answer) == [(2, "max_loss_ratio", None, F(10, 115), F(1, 100))]
    document = n.project_answers(model, [answer], versions=VERSIONS)
    result = document["answers"][0]["result"]
    assert document["schema"] == "netlab-answers/7"
    assert result["drawn_scales"] == [
        {"address": "m", "distribution": "lognormal", "sigma": "3/10", "demands": ["m/ab", "m/ac"]}
    ]
    cases = result["studies"][0]["cases"]
    assert [case["occurrences"] for case in cases] == [0, 1, 1]
    written = [F(case["demand_factors"]["m"]) for case in cases]
    assert written == [factor for (factor,) in factors(request)]
    bad = deepcopy(document)
    del bad["answers"][0]["result"]["studies"][0]["cases"][1]["demand_factors"]["m"]
    with pytest.raises(ValueError, match="one factor for each drawn scale"):
        n.build_answers(bad)
    bad = deepcopy(document)
    bad["answers"][0]["result"]["studies"][0]["cases"][0]["demand_factors"]["m"] = 2
    with pytest.raises(ValueError, match="case 0 has the mean demand"):
        n.build_answers(bad)


def test_a_scale_search_says_that_it_read_the_mean() -> None:
    doc = triangle()
    doc["domains"]["net"]["forwarding"] = {**FORECAST, "headroom": 1.8}
    doc["demands"]["m"]["demands"].pop("ac")
    doc["questions"]["q"] = {"type": "max_scale", "demands": "m", "resolution": 1, "up_to": 1}
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert request.studies[0].kind == "exact" and request.case_amounts(0, 0) == (80,)
    zero = np.zeros((1, 1), dtype=np.int64)
    probe = n.ScaleSearch("up_to", 0, (n.ScaleProbe(0, 1, "feasible", totals(80, 80)),), bound=None)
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
        (80,),
        (80,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts={},
        state=0,
        scale=(1,),
        evidence=(n.CaseEvidence((placement_row(80, 80),), totals(80, 80), search=probe),),
    )
    answer = n.attach(model, request, n.Result(request.token, F(1), (study,), evidence=units(F(1))))
    document = n.project_answers(model, [answer], versions=VERSIONS)
    result = document["answers"][0]["result"]
    assert (result["demand"], result["traffic_matrix"]) == ("mean", "measured")
    assert [scale["address"] for scale in result["drawn_scales"]] == ["m"]
    del result["demand"]
    with pytest.raises(ValueError, match="demand: required field when 'drawn_scales' is present"):
        n.build_answers(document)


def test_a_gate_can_judge_drawn_demand_by_class() -> None:
    from test_ask_base import gated

    def drawn(doc: dict[str, Any]) -> None:
        del doc["questions"]["operating"]["questions"]["g"]["max_loss"]
        doc["demands"]["d"]["scale"] = 1
        doc["demands"]["spread"] = {"source": "A", "destination": "D", "rate": 10, "scale": SPREAD}

    gate = {"demands": "spread", "max_loss_ratio": [{"demands": "spread", "limit": 0.1}]}
    model, time = gated({**gate, "iterations": 3, "seed": 1}, drawn)
    request = n.ask(model, "operating/g", base=n.TimeCaseResolver(model).resolve(()))
    assert request.studies[0].cases.occurrences == (0, 1, 1, 1)
    offered = [(10,), (9,), (8,), (10,)]
    answer = n.attach(model, request, snapshot(request, offered, [(10,), (9,), (8,), (5,)], None))
    check = n.gate_violations(answer)
    assert [(v["case"], v["bound"], v.get("key"), v["value"]) for v in check["violations"]] == [
        (3, "max_loss_ratio", 0, "1/2")
    ]
    assert n.gate_reason((check,))["kind"] == "gate"
    assert time.type == "loss_over_time"

"""Uncertain demand: what is drawn, what a question asks, and what its answer keeps."""

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction as F
from math import ceil, exp, log
from pathlib import Path
from random import Random
from statistics import NormalDist, fmean, stdev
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
    normal = NormalDist()
    sigma = 0.3
    for i, row in enumerate(expected[1:]):
        uniform = Random(f'[11,{i},["demands","m"]]'.encode()).random()
        factor = exp(sigma * normal.inv_cdf(uniform) - sigma * sigma / 2)
        assert row == (F(repr(factor)),)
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
    doc["maintenance"] = {"p": {"select": {"links": "bc"}, "phases": [{"drain": "hard"}]}}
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
        ({"routing": "shortest_paths", "allocation": "optimized"}, "not-implemented", "allocation"),
        ({"routing": "shortest_paths", "tie_break": "higher_headroom"}, "not-implemented", "tie_break"),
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
    assert refusal(doc).rule == "not-implemented"  # Who takes the spare capacity first is not stated.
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
        ({"type": "max_scale", "resolution": 1}, "not-implemented", "iterations"),
        ({"type": "loss_over_time", "horizon": 1, "iterations": None, "seed": None}, "presence", "q"),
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


def test_excused_traffic_has_its_own_limit(tmp_path: Path) -> None:
    limits = [{"demands": UPPER, "limit": 50}, {"demands": "m/bulk", "limit": 0}]
    doc = by_class(max_excused=limits, max_loss=0)
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert request.max_excused == (n.DemandBound(0, 50, (0, 1)), n.DemandBound(1, 0, (2,)))
    # An end of gold is down: its 40 are excused, nothing is lost, and 40 is within 50.
    held = snapshot(request, [(0, 60, 25)], [(0, 60, 25)], None, excused=[(40, 0, 0)])
    assert n.attach(model, request, held).verdict == "held"
    # Everything is excused. max_loss sees nothing, and both limits on excused traffic break.
    idle = snapshot(request, [(0, 0, 0)], [(0, 0, 0)], None, excused=[(40, 60, 25)])
    answer = n.attach(model, request, idle)
    assert verdict(answer) == [(0, "max_excused", 0, 100, 50), (0, "max_excused", 1, 25, 0)]
    # In a published case, every excused demand has a down endpoint.
    doc["failures"]["down"] = {"nodes": "b"}
    doc["questions"]["q"]["failures"] = ["down"]
    model = n.build_model(doc)
    request = n.ask(model, "q")
    offered = [(40, 60, 25), (0, 0, 0)]
    result = snapshot(request, offered, offered, None, excused=[(0, 0, 0), (40, 60, 25)])
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    violations = document["answers"][0]["violations"]
    excused = [row for row in violations if row["bound"] == "max_excused"]
    assert [(row["key"], row["value"]) for row in excused] == [(0, 100), (1, 25)]
    excused[0]["value"] = 99
    with pytest.raises(ValueError, match="loss violations disagree with the measured losses"):
        n.build_answers(document)
    # One number covers all the demands together.
    model = n.build_model(by_class(max_excused=124))
    request = n.ask(model, "q")
    idle = snapshot(request, [(0, 0, 0)], [(0, 0, 0)], None, excused=[(40, 60, 25)])
    assert verdict(n.attach(model, request, idle)) == [(0, "max_excused", None, 125, 124)]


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


@pytest.mark.parametrize("field", ["loss", "delay"])
@pytest.mark.parametrize("keys", [(99, 1), (1, 0), (0, 0), (0, 2), (None, 1), ("m/gold", 1)])
def test_the_limits_of_a_list_name_their_places_in_order(field: str, keys: tuple[object, object]) -> None:
    limits = [{"demands": "m/gold", "limit": 0}, {"demands": "m/web", "limit": 0}]
    if field == "loss":
        # The lists of two limits are numbered apart.
        doc = by_class(max_loss=[{"demands": "m/bulk", "limit": 25}], max_loss_ratio=limits)
    else:
        doc = by_class(max_delay=limits, delay_percentile=90)
        for link in doc["network"]["links"].values():
            link["delay"] = 1
    model = n.build_model(doc)
    request = n.ask(model, "q")
    # Neither gold nor web arrives, so both limits break. Nothing delivered has no delay to judge.
    supplied = snapshot(request, [(40, 60, 25)], [(0, 0, 0)], None)
    if field == "delay":
        supplied = replace(supplied, studies=(replace(supplied.studies[0], delay_within=((0, 0),)),))
    document = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)
    (row,) = document["answers"]
    assert n.build_answers(document) == document
    bounds = row["result"][f"{field}_bounds"][-2:]
    readings = row["result"]["studies"][0]["cases"][0].get("delay_within", ({}, {}))
    assert [bound["key"] for bound in bounds] == [0, 1]
    for key, *records in zip(keys, bounds, row["violations"], readings, strict=True):
        for record in records:
            record["key"] = key
    if keys[0] is None:
        # A broken limit that is no part of a list has no key.
        del row["violations"][0]["key"]
    with pytest.raises(ValueError, match=r"/answers/0/.*(key|_bounds/\d):"):
        n.build_answers(document)


def test_a_loss_limit_of_a_file_is_checked_with_its_demands() -> None:
    model = n.build_model(by_class(max_loss=10))
    request = n.ask(model, "q")
    answer = n.attach(model, request, snapshot(request, [(40, 60, 25)], [(40, 45, 25)], None))
    document = n.project_answers(model, [answer], versions=VERSIONS)
    (row,) = document["answers"]
    assert row["result"]["loss_bounds"] == [
        {"bound": "max_loss", "key": None, "limit": 10, "demands": ["m/gold", "m/web", "m/bulk"]}
    ]
    violation = row["violations"][0]
    for changes in ({"value": 14}, {"value": 14, "demands": "phantom"}, {"key": 0}):
        row["violations"] = [{**violation, **changes}]
        with pytest.raises(ValueError, match="/violations"):
            n.build_answers(document)
    row["violations"] = [violation]
    del row["result"]["loss_bounds"]
    with pytest.raises(ValueError, match="loss violations disagree with the measured losses"):
        n.build_answers(document)


def test_the_document_keeps_every_draw_of_the_demand() -> None:
    model = n.build_model(triangle(max_loss_ratio=0.01, iterations=2, failures="cut"))
    request = n.ask(model, "q")
    rows = [(80, 40), (53, 27), (120, 60)]  # 52.46, 26.23, 119.80 and 59.90 rounded up.
    answer = n.attach(model, request, snapshot(request, rows, [(80, 40), (53, 27), (120, 42)], None))
    assert verdict(answer) == [(2, "max_loss_ratio", None, F(1, 10), F(1, 100))]
    document = n.project_answers(model, [answer], versions=VERSIONS)
    result = document["answers"][0]["result"]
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
    bad = deepcopy(document)
    reads = bad["answers"][0]["result"]["studies"][0]["cases"][0]["readings"]
    reads["demand.excused_units"]["values"][0] += 1
    with pytest.raises(ValueError, match="excused units disagree with the leaves"):
        n.build_answers(bad)


def drawn_answer() -> tuple[n.Request, dict[str, Any]]:
    """Three draws of one demand with failures. Only the last draw breaks the limit."""
    model = n.build_model(triangle(max_loss_ratio=0.01, iterations=3, failures="cut"))
    request = n.ask(model, "q")
    rows = whole_offers(request)
    delivered = [*rows[:3], (rows[3][0], rows[3][1] - 10)]
    answer = n.attach(model, request, snapshot(request, rows, delivered, None))
    assert answer.verdict == "violated"
    return request, n.project_answers(model, [answer], versions=VERSIONS)


def whole_offers(request: n.Request) -> list[tuple[int, ...]]:
    cases = range(len(request.studies[0].demand_factors))
    return [tuple(map(ceil, request.case_amounts(0, case))) for case in cases]


@pytest.mark.parametrize("kept", [0, 1, 2])
def test_an_answer_cannot_lose_a_draw(kept: int) -> None:
    _, document = drawn_answer()
    (row,) = document["answers"]
    cases = row["result"]["studies"][0]["cases"]
    del cases[kept + 1 :]
    # The weight of the lost draws moves to case 0, so the other totals of the study still agree.
    cases[0].update(occurrences=3 - kept, cause_weights=[{"causes": [], "weight": f"{3 - kept}/1"}])
    row.update(verdict="held", violations=[])
    with pytest.raises(ValueError, match="case 0 is not a draw"):
        n.build_answers(document)


def test_one_case_keeps_the_range_of_every_draw() -> None:
    """A solver that chooses its quantum by the range measures one case as it measured the whole question."""
    doc = triangle(iterations=9, failures="cut")
    doc["demands"]["m"]["demands"]["ab"]["scale"] = {**SPREAD, "sigma": 4}
    request = ask(doc)
    offers = [request.case_amounts(0, case) for case in range(10)]
    whole = tuple((min(column), max(column)) for column in zip(*offers, strict=True))
    assert whole[0][1] > 1000 * whole[0][0]  # The draws of ab are far apart.
    assert request.offer_range() == whole
    for case in range(10):
        assert request.for_case(0, case).offer_range() == whole
    doubled = replace(request, scale=2)
    assert doubled.offer_range() == tuple((2 * least, 2 * most) for least, most in whole)


def test_constant_demand_has_one_offer() -> None:
    doc = triangle(failures="cut")
    doc["demands"]["m"]["scale"] = 1
    assert ask(doc).offer_range() == ((80, 80), (40, 40))


def test_an_answer_keeps_its_draws_in_order() -> None:
    _, document = drawn_answer()
    cases = document["answers"][0]["result"]["studies"][0]["cases"]
    assert [case["trace"]["draw"] for case in cases[1:]] == [0, 1, 2]
    cases[1]["trace"]["draw"], cases[2]["trace"]["draw"] = 1, 0
    with pytest.raises(ValueError, match="the cases must follow the draws"):
        n.build_answers(document)


def test_an_answer_cannot_repeat_a_draw() -> None:
    """The last draw breaks the limit. A copy of the one before it, without its trace, would hide that."""
    _, document = drawn_answer()
    (row,) = document["answers"]
    cases = row["result"]["studies"][0]["cases"]
    cases[3] = {**deepcopy(cases[2]), "index": 3}
    del cases[3]["trace"]
    row.update(verdict="held", violations=[])
    with pytest.raises(ValueError, match="this trace must name draw 2"):
        n.build_answers(document)


def test_the_case_of_the_mean_demand_has_no_trace() -> None:
    _, document = drawn_answer()
    cases = document["answers"][0]["result"]["studies"][0]["cases"]
    cases[0]["trace"] = deepcopy(cases[1]["trace"])
    with pytest.raises(ValueError, match="cases/0/trace: case 0 is not a draw"):
        n.build_answers(document)


@pytest.mark.parametrize("status", ["reaction", "loss_iteration"])
@pytest.mark.parametrize("limit", [None, 0.5])
def test_a_case_without_an_answer_keeps_its_diagnostic(status: str, limit: float | None) -> None:
    model = n.build_model(triangle(iterations=2, **({} if limit is None else {"max_loss_ratio": limit})))
    request = n.ask(model, "q")
    rows = [*whole_offers(request)[:2], (0, 0)]
    failure = n.ForwardingFailure(status, "not converged")
    result = snapshot(request, rows, rows, None, failed={2: failure})
    study = replace(result.studies[0], status=("ok", "ok", status))
    result = replace(result, studies=(study,))
    if limit is None:
        assert n.attach(model, request, result).studies[0].failure(2) == failure
    else:
        with pytest.raises(n.BoundRefused, match="case 2: not converged"):
            n.attach(model, request, result)


@pytest.mark.parametrize("change", ["mean", "nothing", "one unit less"])
def test_a_solver_that_did_not_read_the_draw_gives_no_answer(change: str) -> None:
    model = n.build_model(triangle(max_loss_ratio=0.5, iterations=2))
    request = n.ask(model, "q")
    rows = whole_offers(request)
    n.attach(model, request, snapshot(request, rows, rows, None))
    rows[2] = {"mean": (80, 40), "nothing": (0, 0), "one unit less": (rows[2][0], rows[2][1] - 1)}[change]
    with pytest.raises(ValueError, match=r"case 2 offers and excuses \d+ units of demand 'm/a[bc]'"):
        n.attach(model, request, snapshot(request, rows, rows, None))


def test_a_demand_without_a_flow_offers_no_draw() -> None:
    doc = triangle(iterations=2)
    doc["demands"]["m"]["demands"]["ac"]["destination"] = "a"
    model = n.build_model(doc)
    request = n.ask(model, "q")
    # Draws of 52.46 and 119.80 round up to whole units of ab. The demand from a to a has no flow.
    sent = np.array([(80, 0), (53, 0), (120, 0)])
    zero = np.zeros_like(sent)
    leaves = {name: zero[:, :1] for name in ("lost_capacity", "lost_path", "excused")}
    study = n.ResultStudy(
        None,
        ("ok",) * 3,
        sent,
        sent,
        zero,
        zero,
        zero,
        None,
        None,
        (80, 40),
        (80, 0),
        (0, 40),
        (None, "self_pair"),
        kind="drawn",
        state=0,
        leaves=request.leaves,
        leaf_amounts={"offered": sent[:, :1], "delivered": sent[:, :1], **leaves},
    )
    answer = n.attach(model, request, n.Result(request.token, F(1), (study,)))
    assert [answer.studies[0].value("offered", case) for case in range(3)] == sent.tolist()


def test_a_factor_too_small_for_the_calculation_is_refused() -> None:
    doc = triangle()
    doc["demands"]["m"]["scale"] = {**SPREAD, "sigma": 50}
    issue = refusal(doc)
    assert (issue.rule, issue.places[0].key_path) == ("range", ("demands", "m", "scale"))
    assert "The language sets no limit on sigma" in issue.message


def two_domains() -> dict[str, Any]:
    """Drawn demand on shortest paths, and constant demand on tunnels between two other nodes."""
    doc = triangle()
    doc["network"]["nodes"].update(d={}, e={})
    doc["network"]["links"]["de"] = {"ends": ["d", "e"], "capacity": 30}
    doc["domains"]["net"]["nodes"] = ["a", "b", "c"]
    doc["domains"]["far"] = {"nodes": ["d", "e"], "forwarding": TE}
    doc["demands"]["fixed"] = {"source": "d", "destination": "e", "rate": 10, "priority": 1}
    doc["questions"]["q"]["demands"] = "**"
    return doc


def test_only_tunnels_that_a_draw_can_affect_need_the_traffic_matrix() -> None:
    assert [p.routing for p in ask(two_domains()).forwarding_models] == ["shortest_paths", "centralized_te"]
    joined = two_domains()
    joined["network"]["links"]["cd"] = {"ends": ["c", "d"], "capacity": 30}
    # The draw takes capacity from demand of its own priority and later ones.
    issue = refusal(joined)
    assert (issue.rule, issue.places[0].key_path[:2]) == ("missing-rule", ("domains", "far"))
    joined["demands"]["m"]["demands"]["ab"]["priority"] = 2
    joined["demands"]["m"]["demands"]["ac"]["priority"] = 2
    ask(joined)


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
    answer = n.attach(model, request, n.Result(request.token, F(1), (study,), evidence=units(request, F(1))))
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
    offered = [(10,), (11,), (7,), (8,)]  # 10.01, 6.76 and 7.92 rounded up.
    answer = n.attach(model, request, snapshot(request, offered, [(10,), (11,), (7,), (4,)], None))
    check = n.gate_violations(answer)
    assert [(v["case"], v["bound"], v.get("key"), v["value"]) for v in check["violations"]] == [
        (3, "max_loss_ratio", 0, "1/2")
    ]
    check["at"] = 0
    assert n.gate_reason((check,))["kind"] == "gate"
    assert time.type == "loss_over_time"

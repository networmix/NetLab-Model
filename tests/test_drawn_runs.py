"""Drawn demand in time: one draw per run, what the answer keeps of it, and losses by class."""

from __future__ import annotations

import json
from copy import deepcopy
from fractions import Fraction
from math import ceil
from pathlib import Path
from typing import Any

import pytest
from test_drawn_demand import refusal, triangle

import netlab_model as n


def timed(**question: Any) -> dict[str, Any]:
    """The triangle of the placement tests with timers, two classes and a question over 100 s."""
    doc = triangle()
    doc["rules"] = [{"nodes": "**", "set": {"detection_time": 0, "fib_update_time": 0}}]
    doc["domains"]["net"].update(spf_delay=0)
    doc["domains"]["net"]["forwarding"]["admission"] = "none"
    doc["demands"]["m"]["demands"]["ab"]["attrs"] = {"class": "gold"}
    doc["demands"]["m"]["demands"]["ac"]["attrs"] = {"class": "bulk"}
    doc["demands"]["plain"] = {"source": "b", "destination": "c", "rate": 10, "priority": 1}
    fields = {"type": "loss_over_time", "demands": "**", "horizon": 100, "failures": "cut", "iterations": 6}
    doc["questions"]["t"] = {**fields, "seed": 11, **question}
    return doc


def result(request: n.Request, **changes: Any) -> n.Result[n.TimeStudy]:
    """Runs that lose 1 Gb/s of ab for 100 s and 2 Gb/s of bc for 50 s, and offer what was drawn."""
    assert request.time is not None
    model = request.model
    names = model.demands.address(request.demands.rows)
    studies: list[n.TimeStudy] = []
    for i, study in enumerate(request.studies):
        runs: list[n.TimeRunResult] = []
        for k, run in enumerate(study.time_runs):
            context: dict[str, Any] = {
                "model": {
                    "digest": n.view_digest(model),
                    "document_digest": model._answer_document_digest(),  # pyright: ignore[reportPrivateUsage]
                },
                "question": request.question,
                "study": study.name,
                "case": run.case,
            }
            if run.occurrence is not None:
                context["occurrence"] = run.occurrence
            if run.control:
                context["control"] = True
            lost = {"m/ab": 100, "m/ac": 0, "plain": 100}
            row: dict[str, Any] = {
                "context": context,
                "run": {
                    "status": "deadline_exceeded",
                    "horizon": 100,
                    "covered": [0, 100],
                    "time_unit": "s",
                    "rate_unit": request.network.units.rate,
                    "precision": request.network.units.precision,
                    "quiet_time": request.time.quiet_time,
                },
                "loss": [
                    {"period": [0, 100], "leaf": {"demand": name, "expansion": 0}, "volume": lost[name]}
                    for name in names
                ],
                "downtime": [
                    {"period": [0, 100], "demand": name, "duration": 100 if lost[name] else 0}
                    for name in names
                ],
                "peak": None,
                "convergence": {},
                "events": [],
                "delivery": [
                    {
                        "interval": [0, 100],
                        "leaf": {"demand": name, "expansion": 0},
                        "offered": ceil(amount),
                        "delivered": ceil(amount),
                        "excused": 0,
                        "loss": {},
                    }
                    for name, amount in zip(names, request.run_amounts(i, k), strict=True)
                ],
            }
            runs.append(n.TimeRunResult(**{**row, **changes}))
        studies.append(n.TimeStudy(tuple(runs)))
    return n.Result(request.token, Fraction(1), tuple(studies))


def test_a_run_has_the_demand_and_the_failures_of_the_placement_draw_of_its_number() -> None:
    model = n.build_model(timed())
    doc = timed()
    doc["questions"]["q"].update(demands="**", failures="cut")
    static = n.ask(n.build_model(doc), "q")
    request = n.ask(model, "t")
    (study,) = request.studies
    assert [run.occurrence for run in study.time_runs] == [None, 0, 1, 2, 3, 4, 5]
    assert study.time_runs[0].control and not any(run.control for run in study.time_runs[1:])
    assert request.run_amounts(0, 0) == (80, 40, 10)
    for i, run in enumerate(study.time_runs):
        assert request.run_amounts(0, i) == static.case_amounts(0, i)
        assert study.cases.causes[run.case] == static.studies[0].cases.causes[i]
    drawn = [request.run_amounts(0, i) for i in range(1, 7)]
    # One factor moves the whole set, and the plain demand stays.
    assert len(set(drawn)) == 6
    assert all(ab == 2 * ac and plain == 10 for ab, ac, plain in drawn)


def test_a_failure_in_the_run_does_not_change_its_demand() -> None:
    quiet = n.ask(n.build_model(timed()), "t")
    doc = timed(outages=[{"failures": "one", "start": 1, "end": 2}])
    doc["failures"]["one"] = {"links": "bc"}
    busy = n.ask(n.build_model(doc), "t")
    assert [busy.run_amounts(0, i) for i in range(7)] == [quiet.run_amounts(0, i) for i in range(7)]


def test_runs_and_cases_are_read_by_their_own_call() -> None:
    model = n.build_model(timed())
    request = n.ask(model, "t")
    with pytest.raises(ValueError, match="Read run_amounts"):
        request.case_amounts(0, 0)
    with pytest.raises(ValueError, match="Read case_amounts"):
        n.ask(model, "q").run_amounts(0, 0)
    for index in (-1, 7):
        with pytest.raises(ValueError, match="Choose a run"):
            request.run_amounts(0, index)
    doc = timed()
    del doc["demands"]["m"]["scale"], doc["questions"]["q"]
    # Constant demand keeps one run per case.
    constant = n.ask(n.build_model(doc), "t")
    assert sum(run.count or 0 for run in constant.studies[0].time_runs) == 6
    assert all(run.occurrence is None for run in constant.studies[0].time_runs)
    assert constant.run_amounts(0, 1) == (80, 40, 10)


def ask_timed(doc: dict[str, Any]) -> n.Refusal:
    doc["questions"]["q"] = doc["questions"].pop("t")
    return refusal(doc)


def test_drawn_runs_need_their_number_and_a_controller_that_reads_the_traffic() -> None:
    doc = timed()
    del doc["questions"]["t"]["iterations"], doc["questions"]["t"]["seed"]
    refused = ask_timed(doc)
    assert (refused.rule, refused.message.split(". ")[-1]) == ("presence", "Write iterations and seed")

    doc = timed()
    domain = doc["domains"]["net"]
    domain["controller_delay"] = 1
    domain["meshes"] = {
        "te": {"demands": "m/ab", "count": 1, "routing": "centralized_te", "admission": "none"}
    }
    assert ask_timed(deepcopy(doc)).rule == "missing-rule"
    domain["meshes"]["te"]["traffic_matrix"] = "forecast"
    refused = ask_timed(deepcopy(doc))
    assert refused.rule == "release-1" and "traffic_matrix: measured" in refused.message
    domain["meshes"]["te"]["traffic_matrix"] = "measured"
    assert n.ask(n.build_model(doc), "t").controller is not None


def test_the_answer_keeps_the_factors_of_each_run(tmp_path: Path) -> None:
    model = n.build_model(timed())
    request = n.ask(model, "t")
    document = n.project_answers(
        model, [n.attach(model, request, result(request))], versions={"netlab-sim": "0"}
    )
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    assert document["schema"] == "netlab-answers/7"
    body = document["answers"][0]["result"]
    (scale,) = body["drawn_scales"]
    assert scale["address"] == "m" and scale["demands"] == ["m/ab", "m/ac"]
    rows = body["studies"][0]["runs"]
    assert rows[0]["demand_factors"] == {"m": 1}
    for i, row in enumerate(rows):
        assert Fraction(row["demand_factors"]["m"]) * 80 == request.run_amounts(0, i)[0]

    def broken(message: str) -> tuple[dict[str, Any], Any]:
        bad = deepcopy(document)
        return bad["answers"][0]["result"], (bad, message)

    def refused(case: Any) -> None:
        bad, message = case
        with pytest.raises(ValueError, match=message):
            n.build_answers(bad)

    changed, case = broken("the control has the mean demand")
    changed["studies"][0]["runs"][0]["demand_factors"]["m"] = 2
    refused(case)
    changed, case = broken("one factor for each drawn scale")
    del changed["studies"][0]["runs"][2]["demand_factors"]
    refused(case)
    changed, case = broken("one factor for each drawn scale")
    del changed["drawn_scales"]
    refused(case)
    changed, case = broken("duplicate drawn scale")
    changed["drawn_scales"] *= 2
    refused(case)


def test_attachment_refuses_a_run_that_offered_another_demand() -> None:
    model = n.build_model(timed())
    request = n.ask(model, "t")
    good = result(request)
    n.attach(model, request, good)
    # Every run offers the mean, as if the solver had read the demand of the first.
    mean = good.studies[0].runs[0].delivery
    with pytest.raises(ValueError, match="runs/1/delivery: the run offers and excuses 80 of demand 'm/ab'"):
        n.attach(model, request, result(request, delivery=mean))


def test_losses_add_up_by_any_field_of_the_demand() -> None:
    model = n.build_model(timed())
    request = n.ask(model, "t")
    answer = n.attach(model, request, result(request))
    (runs,) = answer.lost_by("attrs.class")
    assert runs == ({"gold": 100, "bulk": 0, None: 100},) * 7
    (runs,) = answer.lost_by("priority")
    assert runs[0] == {0: 100, 1: 100}
    assert answer.studies[0].value("lost", 0, control=True) == 200
    with pytest.raises(n.Refused, match="not one value"):
        answer.lost_by("attrs")
    with pytest.raises(ValueError, match="time answer"):
        n.Answer("q", "Gb/s", Fraction(1), (), None, (), view_digest="", document_digest="").lost_by(
            "priority"
        )


def test_a_run_that_measured_nothing_has_no_losses_by_class() -> None:
    model = n.build_model(timed())
    request = n.ask(model, "t")
    supplied = result(request)
    first = supplied.studies[0].runs[0]
    status = {**first.run, "status": "incomplete_baseline", "covered": [0, 0]}
    empty = result(request, run=status, loss=[], downtime=[], delivery=None)
    assert n.attach(model, request, empty).lost_by("priority") == ((None,) * 7,)


def test_the_offer_range_covers_every_run() -> None:
    request = n.ask(n.build_model(timed()), "t")
    offers = [request.run_amounts(0, run) for run in range(7)]
    assert request.offer_range() == tuple((min(column), max(column)) for column in zip(*offers, strict=True))


@pytest.mark.parametrize(("left", "right"), [(True, 1), (1, True), (False, 0), (0.0, False)])
def test_a_flag_and_an_equal_number_are_not_one_class(left: Any, right: Any) -> None:
    doc = timed()
    doc["demands"]["m"]["demands"]["ab"]["attrs"]["class"] = left
    doc["demands"]["plain"]["attrs"] = {"class": right}
    model = n.build_model(doc)
    request = n.ask(model, "t")
    answer = n.attach(model, request, result(request))
    with pytest.raises(n.Refused, match="attrs.class") as error:
        answer.lost_by("attrs.class")
    (issue,) = error.value.refusals
    assert issue.rule == "invalid-condition" and set(issue.elements) == {"m/ab", "plain"}


def test_equal_numbers_are_one_class() -> None:
    doc = timed()
    doc["demands"]["m"]["demands"]["ab"]["attrs"]["class"] = 1
    doc["demands"]["plain"]["attrs"] = {"class": 1.0}
    model = n.build_model(doc)
    request = n.ask(model, "t")
    lost = n.attach(model, request, result(request)).lost_by("attrs.class")[0][0]
    assert lost is not None and set(lost) == {1, "bulk"}

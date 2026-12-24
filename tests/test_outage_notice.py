"""Outages announced ahead: when a run learns of them, and what its answer says about it."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from test_campaigns import bad, refusals
from test_drawn_runs import result

import netlab_model as n


def document(*outages: dict[str, Any], **question: Any) -> dict[str, Any]:
    """Three links between S and T over 100 s, of which `cut` takes y and `both` takes x and y."""
    return {
        "units": {"time": "s", "rate": "Gb/s", "resolution": 1},
        "vars": {"lead": 3},
        "network": {
            "nodes": {"S": {}, "T": {}},
            "links": {name: {"ends": ["S", "T"], "capacity": 10} for name in "xyz"},
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0, "fib_update_time": 0}}],
        "domains": {"net": {"nodes": "**", "spf_delay": 0, "forwarding": {"routing": "shortest_paths"}}},
        "failures": {"cut": {"links": "y"}, "both": {"links": ["x", "y"], "any": "all", "effect": "drop"}},
        "demands": {"plain": {"source": "S", "destination": "T", "rate": 3}},
        "questions": {
            "q": {
                "type": "loss_over_time",
                "demands": "plain",
                "horizon": 100,
                "outages": list(outages),
                **question,
            }
        },
    }


def asked(*outages: dict[str, Any], **values: Any) -> n.Request:
    return n.ask(n.build_model(document(*outages)).with_vars(values), "q")


@pytest.mark.parametrize(
    ("notice", "known"),
    [
        ({}, None),
        ({"notice": 0}, 5),
        ({"notice": 3}, 2),
        ({"notice": 0.1}, Fraction(49, 10)),
        ({"notice": 5}, 0),
        ({"notice": 80}, 0),
        ({"notice": "$lead"}, 2),
    ],
)
def test_an_outage_is_known_from_its_notice_on(notice: dict[str, Any], known: Any) -> None:
    time = asked({"failures": "cut", "start": 5, "end": 9, **notice}).time
    assert time is not None
    (fault,) = time.outages
    assert (fault.start, fault.end, fault.known_from) == (5, 9, known)


def test_a_variable_changes_the_notice() -> None:
    time = asked({"failures": "cut", "start": 5, "end": 9, "notice": "$lead"}, lead=0).time
    assert time is not None and time.outages[0].known_from == 5


@pytest.mark.parametrize("notice", [-1, "soon", None])
def test_a_notice_is_a_time_of_zero_or_more(notice: Any) -> None:
    doc = document({"failures": "cut", "start": 5, "notice": notice})
    ((_, places),) = refusals(doc)
    assert places == (("questions", "q", "outages", n.Index(0), "notice"),)


@pytest.mark.parametrize(
    "form",
    [
        {"while": "matches"},
        {"while": "matches", "start": 5},
        {"after": {"mean": 5}, "time_to_repair": {"mean": 5}},
        {"start": 5, "end": 9},
    ],
)
def test_a_failure_by_value_takes_no_notice(form: dict[str, Any]) -> None:
    doc = bad(runs=1, **form, notice=1)
    assert refusals(doc) == [("rule-refused", (("questions", "q", "outages", n.Index(0), "notice"),))]


def notice(instant: Any, link: str = "y", position: int = 0, **fields: Any) -> dict[str, Any]:
    element = {"link": link}
    return {
        "instant": instant,
        "position": position,
        "element": element,
        "kind": "outage_notice",
        "cause": {"failure": "cut", "effect": "down", "element": element},
        "start": 5,
        "end": 9,
        **fields,
    }


def begins(instant: Any = 5, position: int = 1, start: Any = 5, end: Any = 9) -> dict[str, Any]:
    element = {"link": "y"}
    return {
        "instant": instant,
        "position": position,
        "element": element,
        "kind": "outage_start",
        "cause": {
            "cause": {"failure": "cut", "effect": "down", "element": element},
            "interval": [start, end],
        },
        "change": {"down": {"links": ["y"]}},
    }


def attach(request: n.Request, *events: dict[str, Any]) -> n.Answer[n.TimeStudy]:
    sent = result(request, events=events)
    (run,) = sent.studies[0].runs
    context = dict(run.context)
    del context["study"]
    study = n.TimeStudy((replace(run, context=context),))
    return n.attach(request.model, request, replace(sent, studies=(study,)))


def export(request: n.Request, *events: dict[str, Any]) -> dict[str, Any]:
    return n.project_answers(request.model, [attach(request, *events)], versions={"netlab-sim": "0"})


def events_of(answers: dict[str, Any]) -> list[dict[str, Any]]:
    return answers["answers"][0]["result"]["studies"][0]["runs"][0]["events"]


def test_a_notice_is_kept_in_the_answers_document(tmp_path: Path) -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9, "notice": 3})
    # The simulator may write a wire in any form that names it.
    sent = notice(2, cause={"failure": "cut", "effect": "down", "element": {"links": "/y"}})
    answers = export(request, sent, begins())
    assert events_of(answers)[0] == notice(2)
    assert answers["schema"] == "netlab-answers/7"
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(answers), encoding="utf-8")
    assert n.read_answers(path) == answers
    (run,) = attach(request, sent, begins()).studies[0].runs
    assert n.build_results({"time_runs": [run.record()]}).time_runs == (run,)


def test_a_notice_at_the_start_comes_before_it() -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9, "notice": 0})
    answers = export(request, notice(5), begins())
    with pytest.raises(ValueError, match="events/1: an outage's notice comes before its start"):
        export(request, begins(position=0), notice(5, position=1))
    first, start = events_of(answers)
    events_of(answers)[:] = [{**start, "position": 0}, {**first, "position": 1}]
    with pytest.raises(ValueError, match="events/1: an outage's notice comes before its start"):
        n.build_answers(answers)


@pytest.mark.parametrize("outage", [{}, {"end": 100}, {"end": 130}])
def test_a_notice_promises_no_repair_that_the_run_does_not_reach(outage: dict[str, Any]) -> None:
    request = asked({"failures": "cut", "start": 5, "notice": 3, **outage})
    unpromised = notice(2)
    del unpromised["end"]
    assert events_of(export(request, unpromised))[0] == unpromised
    with pytest.raises(ValueError, match="outage_notice"):
        attach(request, notice(2, end=100))


def test_every_element_of_an_outage_has_its_notice() -> None:
    request = asked({"failures": "both", "start": 5, "end": 9, "notice": 3})
    x, y = (
        notice(2, link, cause={"failure": "both", "effect": "drop", "element": {"link": link}})
        for link in "xy"
    )
    assert events_of(export(request, x, y)) == [x, y]
    with pytest.raises(ValueError, match="runs/0/events: .*outage_notice"):
        attach(request, x)
    for wrong in ({**x, "position": 1}, {**y, "cause": x["cause"]}):
        with pytest.raises(ValueError, match="runs/0/events: each element of an announced outage"):
            export(request, x, wrong)


def test_outages_of_one_link_have_their_own_notices() -> None:
    request = asked(
        {"failures": "cut", "start": 5, "end": 9, "notice": 5},
        {"failures": "cut", "start": 20, "end": 30, "notice": 40},
        {"failures": "cut", "start": 20, "end": 30, "notice": 10},
    )
    rows = [notice(0), notice(0, position=1, start=20, end=30), notice(10, start=20, end=30)]
    assert events_of(export(request, *rows)) == rows


def test_parallel_wires_have_their_own_notices() -> None:
    doc = document({"failures": "cut", "start": 5, "end": 9, "notice": 3})
    doc["network"]["nodes"] = {"S": {"count": 2}, "T": {}}
    doc["failures"]["cut"]["any"] = "all"
    doc["network"]["links"]["y"]["ends"] = ["S", "T"]
    doc["demands"]["plain"]["source"] = "S[1]"
    for name in "xz":
        doc["network"]["links"][name]["ends"][0] = "S[1]"
    request = n.ask(n.build_model(doc), "q")
    wires = [{"link": "y", "ends": [f"S[{i}]", "T"]} for i in (1, 2)]
    rows = [
        notice(2, element=wire, cause={"failure": "cut", "effect": "down", "element": wire}) for wire in wires
    ]
    assert events_of(export(request, *rows)) == rows


@pytest.mark.parametrize(
    "wrong",
    [
        [],
        [notice(3)],
        [notice(2, start=6)],
        [notice(2, end=10)],
        [notice(2, cause={"failure": "both", "effect": "down", "element": {"link": "y"}})],
        [notice(2), notice(2, position=1)],
    ],
)
def test_the_notices_of_a_run_are_those_of_its_question(wrong: list[dict[str, Any]]) -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9, "notice": 3})
    with pytest.raises(ValueError, match="runs/0/events: .*outage_notice"):
        attach(request, *wrong)
    silent = asked({"failures": "cut", "start": 5, "end": 9})
    attach(silent)
    with pytest.raises(ValueError, match="runs/0/events: .*outage_notice"):
        attach(silent, notice(2))


def test_a_run_has_the_notices_of_its_coverage() -> None:
    # The first outage is over the horizon, so the run never has it.
    request = asked(
        {"failures": "cut", "start": 120, "end": 130, "notice": 90},
        {"failures": "cut", "start": 80, "end": 90, "notice": 10},
        {"failures": "cut", "start": 60, "end": 65, "notice": 20},
    )
    attach(request, notice(40, start=60, end=65), notice(70, start=80, end=90))
    assert request.time is not None
    assert [at for at, *_ in request.time.notices(50)] == [40]
    assert [at for at, *_ in request.time.notices(40)] == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"start": 1}, "events/0: an outage's notice comes before its start"),
        ({"end": 5}, "events/0/end: an outage ends after its start"),
        ({"end": 100}, "events/0/end: a notice names no repair at the horizon or later"),
        ({"element": {"link": "x"}}, "events/0/element: a notice is about the element of its cause"),
    ],
)
def test_the_reader_checks_the_times_of_a_notice(change: dict[str, Any], message: str) -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9, "notice": 3})
    answers = deepcopy(export(request, notice(2)))
    events_of(answers)[0].update(change)
    with pytest.raises(ValueError, match=message):
        n.build_answers(answers)


def with_ends(event: dict[str, Any]) -> dict[str, Any]:
    """The same event with the ends of its only wire written out."""
    wire = {"link": "y", "ends": ["S", "T"]}
    cause = event["cause"]
    inner = {**(cause["cause"] if "interval" in cause else cause), "element": wire}
    return {**event, "element": wire, "cause": {**cause, "cause": inner} if "interval" in cause else inner}


def test_a_wire_is_the_same_with_or_without_its_ends() -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9, "notice": 0})
    short = export(request, notice(5), begins())
    assert export(request, with_ends(notice(5)), begins()) == short
    assert export(request, notice(5), with_ends(begins())) == short
    late, early = notice(5, position=1), begins(position=0)
    for start, told in ((with_ends(early), late), (early, with_ends(late))):
        with pytest.raises(ValueError, match="events/1: an outage's notice comes before its start"):
            attach(request, start, told)


@pytest.mark.parametrize("form", [dict, with_ends])
@pytest.mark.parametrize(
    ("event", "place"),
    [
        (begins(start=4), "events/0"),
        (begins(end=7), "events/0"),
        (begins(instant=6), "events/0"),
        ({**begins(instant=8), "kind": "outage_end"}, "events/0"),
        ({**begins(), "kind": "outage_end"}, "events/0"),
    ],
)
def test_an_outage_starts_and_ends_when_the_question_says(
    form: Any, event: dict[str, Any], place: str
) -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9})
    attach(request, form(begins()), form({**begins(instant=9), "kind": "outage_end"}))
    with pytest.raises(ValueError, match=f"{place}: no outage of the question"):
        attach(request, form(event))


def test_an_outage_starts_once() -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9})
    again = {**begins(position=2), "batch": 1}
    del again["change"]
    with pytest.raises(ValueError, match="events/1: no outage of the question"):
        attach(request, begins(), with_ends(again))


@pytest.mark.parametrize("start", [100, 101])
def test_the_reader_refuses_a_notice_of_what_the_run_never_reaches(start: int) -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9, "notice": 3})
    answers = export(request, notice(2))
    row = events_of(answers)[0]
    del row["end"]
    row["start"] = start
    with pytest.raises(ValueError, match="events/0/start: a notice names no outage at the horizon or later"):
        n.build_answers(answers)


@pytest.mark.parametrize(("kind", "instant"), [("outage_start", 6), ("outage_end", 8)])
def test_the_reader_checks_an_outage_against_its_interval(kind: str, instant: int) -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9})
    at = 5 if kind == "outage_start" else 9
    answers = export(request, {**begins(instant=at), "kind": kind})
    events_of(answers)[0]["instant"] = instant
    with pytest.raises(ValueError, match="events/0/instant: an outage starts and ends with its interval"):
        n.build_answers(answers)


def test_an_outage_event_is_about_the_element_of_its_cause() -> None:
    request = asked({"failures": "cut", "start": 5, "end": 9})
    with pytest.raises(
        ValueError, match="events/0/element: an outage event is about the element of its cause"
    ):
        attach(request, {**begins(), "element": {"node": "S"}})

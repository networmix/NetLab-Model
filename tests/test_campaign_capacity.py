"""Campaigns that give links another capacity, and what a run's state and a question on it read of it."""

from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest

import netlab_model as n


def network(**links: Any) -> dict[str, Any]:
    """Two links of 10 between `a` and `b`, which one plan takes to 20 one after another."""
    return {
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {name: {"ends": ["a", "b"], "capacity": 10, **links.get(name, {})} for name in "xy"},
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0}}],
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 12}},
        "maintenance": {"swap": {"duration": 4, "phases": [{"effect": "down"}], "max_parallel": 1}},
        "campaigns": {
            "up": {
                "select": {"links": ["x", "y"]},
                "set": {"capacity": 20},
                "start": 0,
                "stages": [{"first": "100%", "order": ["name"]}],
                "via": ["swap"],
            }
        },
        "questions": {
            "q": {"type": "loss_over_time", "demands": "d", "horizon": 100, "campaigns": ["up"]},
            "fit": {"type": "placement", "demands": "d", "max_loss": 0},
        },
    }


def timed(doc: dict[str, Any]) -> tuple[n.Model, n.Request, n.TimeRequest]:
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert request.time is not None
    return model, request, request.time


def row(model: n.Model, name: str) -> int:
    return int(model.links.rows((name,))[0])


def directions(request: n.Request) -> dict[str, tuple[n.Number, n.Number]]:
    network, names = request.network, request.model.links.addresses
    return {
        names[int(link)]: (network.capacity.from_a.value_at(i), network.capacity.from_b.value_at(i))
        for i, link in enumerate(network.link_rows)
    }


@pytest.mark.parametrize("written", [20, 20.0, "$rate"])
def test_the_capacity_is_a_field_of_the_request(written: object) -> None:
    doc = network(y={"capacity": 12.5})
    doc["vars"] = {"rate": 20}
    doc["campaigns"]["up"]["set"] = {"capacity": written}
    _, _, time = timed(doc)
    (field,) = time.fields
    assert (field.name, field.values, field.initial) == ("capacity", (10, Fraction(25, 2), 20), (0, 1))
    assert field.forms == ({"value": 10}, {"number": "25/2"}, {"value": 20})
    assert time.campaigns[0].set == ((0, 2),)


def test_a_link_that_has_the_capacity_starts_with_it() -> None:
    _, _, time = timed(network(y={"capacity": {"a": 20, "b": 20}}))
    (field,) = time.fields
    assert [field.values[value] for value in field.initial] == [10, 20]


@pytest.mark.parametrize(
    ("change", "links", "rule", "places"),
    [
        (
            {"select": {"nodes": "a"}},
            {},
            "wrong-kind",
            [("campaigns", "up", "select"), ("campaigns", "up", "set", "capacity")],
        ),
        *(
            ({"set": {"capacity": wrong}}, {}, "range", [("campaigns", "up", "set", "capacity")])
            for wrong in (0, -1, True, "20", {"a": 20, "b": 20})
        ),
        (
            {},
            {"y": {"capacity": {"a": 10, "b": 20}}},
            "rule-refused",
            [("campaigns", "up", "set", "capacity"), ("network", "links", "y", "capacity")],
        ),
        (
            {},
            {"y": {"capacity": 0}},
            "rule-refused",
            [("campaigns", "up", "set", "capacity"), ("network", "links", "y", "capacity")],
        ),
    ],
)
def test_a_capacity_that_no_link_can_get_is_refused_at_its_field(
    change: dict[str, Any], links: dict[str, Any], rule: str, places: list[tuple[str, ...]]
) -> None:
    doc = network(**links)
    doc["campaigns"]["up"].update(change)
    with pytest.raises(n.Refused) as error:
        timed(doc)
    (issue,) = error.value.refusals
    assert (issue.rule, [place.key_path for place in issue.places]) == (rule, places)


def bundled(select: object) -> dict[str, Any]:
    doc = network()
    wires = {name: {"ends": ["a", "b"], "capacity": 10} for name in ("one", "two")}
    doc["network"]["links"]["bun"] = {"ends": ["a", "b"], "links": wires}
    doc["campaigns"]["up"]["select"] = {"links": select}
    return doc


def test_a_bundle_gets_its_capacity_from_its_links() -> None:
    with pytest.raises(n.Refused) as error:
        timed(bundled("bun"))
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("rule-refused", ("up", "bun (a, b)"))
    for select in ("bun/*", "**", ["bun", "bun/**"]):
        _, _, time = timed(bundled(select))
        assert {"bun/one", "bun/two"} <= {str(target.name) for target in time.targets}
        assert "bun" not in {str(target.name) for target in time.targets}


def test_a_state_holds_the_capacities_that_work_gave() -> None:
    model, _, _ = timed(network())
    x, y = row(model, "x"), row(model, "y")
    resolver = n.TimeCaseResolver(model)
    before, after = resolver.resolve(()), resolver.resolve((), capacities=[(y, 10), (x, 20.0)])
    assert (before.capacities, after.capacities) == ((), ((x, 20),))
    assert before == resolver.resolve((), capacities=[(x, 10), (y, 10)]) != after
    assert after == resolver.resolve((), capacities=((x, Fraction(20)),))
    for wrong in ([(x, 0)], [(x, True)], [(x, float("nan"))], [(99, 5)], [(x, 20), (x, 30)]):
        with pytest.raises(ValueError, match=r"capacit"):
            resolver.resolve((), capacities=wrong)


def test_a_link_in_circuits_keeps_the_share_of_its_new_capacity() -> None:
    doc = network(x={"via": {"p": 1, "q": 1}})
    law = {
        "time_to_failure": {"mean": 50, "distribution": "constant"},
        "time_to_repair": {"mean": 9, "distribution": "constant"},
    }
    ends = {"ends": ["A", "B"]}
    doc["physical"] = {"A": {}, "B": {}, "p": {**ends, **law}, "q": ends}
    doc["network"]["nodes"] = {"a": {"location": "A"}, "b": {"location": "B"}}
    doc["questions"]["q"].update(random_failures={"physical": "p"}, seed=1, iterations=1)
    model, request, time = timed(doc)
    x, y = row(model, "x"), row(model, "y")
    fault, *_ = request.studies[0].time_runs[-1].process_faults(model, time)
    cut = n.TimeCaseResolver(model).resolve((fault,), capacities=[(x, 20), (y, 40)])
    # One of the two circuits is lost: half of 10 before the work, and half of 20 after it.
    assert n.case_capacities(request.model, request.network, cut.failures.circuits) == {x: (5, 5)}
    assert n.case_capacities(request.model, request.network, cut.failures.circuits, cut.capacities) == {
        x: (10, 10),
        y: (40, 40),
    }
    assert n.case_capacities(request.model, request.network, (), cut.capacities) == {x: (20, 20), y: (40, 40)}
    on_base = n.ask(model, "fit", base=cut)
    assert directions(on_base) == {"x": (20, 20), "y": (40, 40)}
    assert n.case_capacities(on_base.model, on_base.network, on_base.studies[0].cases.circuits[0]) == {
        x: (10, 10)
    }


def test_a_question_on_a_state_reads_its_capacities() -> None:
    doc = network(y={"capacity": {"a": 10, "b": 30}})
    doc["campaigns"]["up"]["select"] = {"links": "x"}
    model = n.build_model(doc)
    resolver, x = n.TimeCaseResolver(model), row(model, "x")
    base = resolver.resolve((), capacities=[(x, 20)])
    request = n.ask(model, "fit", base=base)
    assert directions(request) == {"x": (20, 20), "y": (10, 30)}
    assert directions(n.ask(model, "fit")) == {"x": (10, 10), "y": (10, 30)}
    assert request != n.ask(model, "fit", base=resolver.resolve(()))
    with pytest.raises(ValueError, match="differs by direction"):
        resolver.resolve((), capacities=[(row(model, "y"), 20)])
    for wrong in (((x, 10),), ((x, 20), (x, 20))):
        with pytest.raises(n.Refused) as error:
            n.ask(model, "fit", base=replace(base, capacities=wrong))
        assert [issue.rule for issue in error.value.refusals] == ["invalid-question"]


@pytest.mark.parametrize("other", [{}, {"z": {"ends": ["a", "b"], "capacity": {"a": 1, "b": 20}}}])
def test_a_failure_follows_the_capacity(other: dict[str, Any]) -> None:
    doc = network(y={"capacity": 20})
    doc["network"]["links"] |= other
    doc["failures"] = {"bad": {"links": ["x", "y"], "match": {"capacity": 20}, "any": "all"}}
    doc["questions"]["q"]["outages"] = [
        {"failures": "bad", "while": "matches", "after": {"mean": 5, "distribution": "constant"}}
    ]
    model, request, time = timed(doc)
    faults = request.run_value_faults(0, 0)
    assert [str(time.targets[fault.target].name) for fault in faults] == ["x", "y"]
    # Either link fails only while it has 20, five seconds after it gets it.
    (field,) = time.fields
    assert all(fault.carriers == {(field.values.index(20),)} and fault.after == 5 for fault in faults)
    assert model.links.effective("capacity").value.value_at(row(model, "x")) == 10


def test_a_failure_cannot_follow_the_sum_of_a_bundle() -> None:
    doc = bundled("bun/*")
    doc["failures"] = {"bad": {"links": ["bun", "bun/*"], "match": {"capacity": 20}, "any": "all"}}
    doc["questions"]["q"]["outages"] = [
        {"failures": "bad", "while": "matches", "after": {"mean": 5, "distribution": "constant"}}
    ]
    with pytest.raises(n.Refused) as error:
        timed(doc)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("not-implemented", ("bad", "bun (a, b)"))
    assert issue.places[0].key_path == ("failures", "bad", "match")
    doc["failures"]["bad"]["links"] = "bun/*"
    assert timed(doc)[1].run_value_faults(0, 0)


@pytest.mark.parametrize("given", [{"value": 20}, {"number": "25/2"}, {"value": 17}])
def test_an_answer_keeps_the_capacities_over_time(given: dict[str, Any]) -> None:
    model, request, time = timed(network(y={"capacity": 12.5}))
    old = {"x": {"value": 10}, "y": {"number": "25/2"}}

    def job(name: str, start: int, form: dict[str, Any]) -> list[dict[str, Any]]:
        task = {"task": ("swap", "links", name)}
        change = {"cause": "swap", "set": {"capacity": form}, "change": {}, "work_effect": "network"}
        return [
            {"instant": start, "element": task, "kind": "task_start", "campaigns": ["up"], **change},
            {"instant": start + 4, "element": task, "kind": "task_end", **change},
        ]

    begun = {"instant": 0, "element": {"campaign": "up"}, "kind": "campaign_stage", "stage": 0}
    done = {"instant": 8, "element": {"campaign": "up"}, "kind": "campaign_finished", "stage": 0}
    events = [
        {**event, "position": i}
        for i, event in enumerate([begun, *job("x", 0, given), *job("y", 4, {"value": 20}), done], 1)
    ]
    run = n.TimeRunResult(
        context={
            "model": {
                "digest": n.view_digest(model),
                "document_digest": model._answer_document_digest(),  # pyright: ignore[reportPrivateUsage]
            },
            "question": "q",
            "case": 0,
        },
        run={
            "status": "deadline_exceeded",
            "horizon": 100,
            "covered": (0, 100),
            "time_unit": time.unit,
            "rate_unit": request.network.units.rate,
            "precision": request.network.units.precision,
            "quiet_time": time.quiet_time,
        },
        loss=({"period": (0, 100), "leaf": {"demand": "d", "expansion": 0}, "volume": 8},),
        downtime=({"period": (0, 100), "demand": "d", "duration": 0},),
        peak=None,
        convergence={},
        events=tuple(events),
        tasks=({"plan": "swap", "done": 2, "not_started": 0, "not_finished": 0, "end": 8},),
    )
    result = n.Result(request.token, Fraction(1), (n.TimeStudy((run,)),))
    if given != {"value": 20}:
        # The campaign gives 20, and only `y` had 12.5.
        with pytest.raises(ValueError, match="did not have at the start"):
            n.attach(model, request, result)
        return
    answer = n.attach(model, request, result)
    (values,) = answer.studies[0].runs[0].values
    steps: Any = values["steps"]
    new = {"value": 20}
    assert [(step["start"], step["counts"]) for step in steps] == [
        (0, [{**old["x"], "count": 1}, {**old["y"], "count": 1}]),
        (4, [{**old["y"], "count": 1}, {**new, "count": 1}]),
        (8, [{**new, "count": 2}]),
    ]
    document = n.project_answers(model, [answer], versions={"netlab-sim": "sim"})
    assert document["answers"][0]["result"]["fields"][0]["field"] == "capacity"
    assert n.build_answers(json.loads(json.dumps(document))) == document

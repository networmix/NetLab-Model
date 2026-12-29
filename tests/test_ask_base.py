"""A static question asked on a time run's state: `ask(model, name, base=...)`."""

import json
import pickle
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import fields, replace
from fractions import Fraction
from math import exp
from pathlib import Path
from random import Random
from statistics import NormalDist
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _case_labels import case_labels
from _netgraph import netgraph_replay
from test_answers_accounting import scheduled_row
from test_answers_contract import run
from test_answers_contract import time_document as contract_time
from test_answers_document import VERSIONS, placement_row, totals, units
from test_timed_capture import diamond, healthy_result

import netlab_model as n
from netlab_model._placement import gate_coordinates

GATE = "operating/one-more"
PATHS = {"B": ("A-B", "B-D"), "C": ("A-C", "C-D"), "E": ("A-E", "E-D")}
CUTS = ("A-B", "A-C", "A-E", "B-D", "C-D", "E-D")


def watch(select: dict[str, Any]) -> dict[str, Any]:
    """Drain hard whatever stops passing traffic."""
    return {**select, "require": {"min_passing": "100%"}, "phases": [{"drain": "hard"}]}


def e10() -> dict[str, Any]:
    """A reaches D over B, C and E; each path holds 10, gold asks 8, and one more cut must lose nothing."""
    return {
        "units": {"resolution": 1, "time": "s"},
        "network": {
            "nodes": {
                name: {"detection_time": 0, "fib_update_time": 0, "attrs": {"rank": i}}
                for i, name in enumerate("ABCDE")
            },
            "links": {link: {"ends": link.split("-"), "capacity": 10} for link in CUTS},
        },
        "domains": {
            "net": {
                "nodes": "**",
                "spf_delay": 0,
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"hard": "exclude"},
            }
        },
        "demands": {"gold": {"source": "A", "destination": "D", "rate": 8}},
        "failures": {"cut": {"links": "**", "any": 1}},
        "maintenance": {
            "upgrade": {
                "select": {"nodes": ["B", "C", "E"]},
                "phases": [{"drain": "hard"}],
                "duration": 60,
                "order": ["attrs.rank"],
                "gate": ["operating"],
            }
        },
        "questions": {
            "time": {"type": "loss_over_time", "demands": "gold", "horizon": 200, "maintenance": ["upgrade"]},
            "operating": {
                "questions": {
                    "one-more": {
                        "type": "placement",
                        "demands": "gold",
                        "failures": ["cut"],
                        "max_loss": [{"demands": "gold", "limit": 0}],
                    }
                }
            },
        },
    }


def drained(model: n.Model, *nodes: str) -> n.EffectiveTimeCase:
    time = n.ask(model, "time")
    assert time.time is not None
    tasks = {task.identity[-1]: task for task in time.time.maintenance[0].tasks}
    return n.TimeCaseResolver(model).resolve((), tasks=tuple((tasks[node], 0) for node in nodes))


def result(
    request: n.Request, delivered: list[int], rate: int = 8, offered: list[int] | None = None
) -> n.Result[n.ResultStudy]:
    """One placement study with `delivered` units of the one demand per case; an engine supplies these.

    On a request with a replay plan, each case replays its planned table with the plan's admission, admits
    the whole offer and drops the rest; its replay amounts repeat the study's counts.
    """
    size = len(delivered)
    offers = [rate] * size if offered is None else offered
    asked = np.array(offers, dtype=np.int64).reshape(size, 1)
    got = np.array(delivered, dtype=np.int64).reshape(size, 1)
    zero = np.zeros_like(asked)
    plan = request.replays[0] if request.replays else ()
    amounts = dict(offered=asked, delivered=got, lost_capacity=asked - got, lost_path=zero, excused=zero)
    if plan:
        amounts.update(admitted=asked, unadmitted=zero, dropped=asked - got)
    study = n.ResultStudy(
        request.studies[0].name,
        ("ok",) * size,
        asked,
        got,
        asked - got,
        zero,
        zero,
        None,
        None,
        (rate,),
        (rate,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts=amounts,
        kind=request.studies[0].kind,
        state=0,
        replay=tuple(
            n.ReplayAmounts(
                {name: tuple(map(int, values[i])) for name, values in amounts.items()},
                # Recorded offers are sent as recorded; a walked capture admits as the forwarding does.
                item.target.admission if item.offers is None else ("none",) * len(item.target.admission),
            )
            for i, item in enumerate(plan)
        )
        if plan
        else None,
        tables=tuple(item.table for item in plan),
        evidence=tuple(
            n.CaseEvidence((placement_row(o, d),), totals(o, d), n.OutputUnavailable("scope"))
            for o, d in zip(offers, delivered, strict=True)
        ),
    )
    return n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))


def cause_names(model: n.Model, study: n.RequestStudy) -> list[str]:
    return ["+".join(name for _, name in causes) for causes in case_labels(model, study.cases)]


@pytest.mark.parametrize(
    ("nodes", "broken"),
    [
        (("B",), []),
        (("C",), []),
        (("B", "C"), ["A-E", "E-D"]),
        (("B", "E"), ["A-C", "C-D"]),
        (("C", "E"), ["A-B", "B-D"]),
    ],
)
def test_e10_gate_asks_on_the_drained_state(nodes: tuple[str, ...], broken: list[str]) -> None:
    model = n.build_model(e10())
    request = n.ask(model, GATE, base=drained(model, *nodes))
    (state,) = request.states
    assert state.tasks == tuple(("upgrade", "nodes", node) for node in nodes)
    assert model.nodes.address(state.exclude.nodes) == list(nodes)
    (study,) = request.studies
    # Case 0 is the run's state with no added cause; one case per cut follows.
    assert cause_names(model, study) == ["", *CUTS]
    assert study.cases.chances == (0, *[Fraction(1, 6)] * 6)
    # Hand reading: gold keeps 8 while one undrained path survives the cut.
    live = [path for node, path in PATHS.items() if node not in nodes]
    delivered = [8 if any(cut not in path for path in live) else 0 for cut in ("", *CUTS)]
    answer = n.attach(model, request, result(request, delivered))
    assert answer.verdict == ("violated" if broken else "held")
    assert sorted(cause_names(model, study)[v.case] for v in answer.violating) == broken
    if broken:
        checks: Any = n.gate_reason(({**n.gate_violations(answer), "at": 0},))["checks"]
        (check,) = checks
        assert check["question"] == GATE
        assert {
            (tuple(tuple(task) for task in v["state"]), v["value"], v["limit"], v["key"])
            for v in check["violations"]
        } == {(state.tasks, 8, 0, 0)}
        assert sorted(v["case"] for v in check["violations"]) == [1 + CUTS.index(cut) for cut in broken]


def test_e10_intact_ask_is_not_gate_evidence() -> None:
    model = n.build_model(e10())
    intact = n.ask(model, GATE)
    assert intact.base is None and intact.states[0].tasks == ()
    # With nothing drained every single cut leaves two paths: the intact reading always holds.
    answer = n.attach(model, intact, result(intact, [8] * len(intact.studies[0].cases.causes)))
    assert answer.verdict == "held"
    broken = n.attach(model, intact, result(intact, [0] + [8] * (len(intact.studies[0].cases.causes) - 1)))
    assert broken.verdict == "violated"
    with pytest.raises(
        ValueError, match=r"ask gate question 'operating/one-more' on the run's state with base="
    ):
        n.gate_violations(broken)


def test_inert_base_reads_the_intact_rows() -> None:
    model = n.build_model(e10())
    healthy = n.TimeCaseResolver(model).resolve(())
    based = n.ask(model, GATE, base=healthy)
    intact = n.ask(model, GATE)
    assert based.states[0].tasks == () and based != intact
    rows = {
        name: tuple(model.links.address(study.cases.links.targets_at(i)))
        for study in based.studies
        for i, name in enumerate(cause_names(model, study))
    }
    assert rows == {"": (), **{cut: (cut,) for cut in CUTS}}
    intact_rows = {
        name: tuple(model.links.address(study.cases.links.targets_at(i)))
        for study in intact.studies
        for i, name in enumerate(cause_names(model, study))
    }
    assert {name: rows[name] for name in intact_rows} == intact_rows


def test_question_without_failures_reads_the_base_alone() -> None:
    doc = e10()
    del doc["questions"]["operating"]["questions"]["one-more"]["failures"]
    doc["failures"]["fixed"] = {"links": "A-E"}
    doc["questions"]["time"]["failures"] = ["fixed"]
    model = n.build_model(doc)
    time = n.ask(model, "time")
    assert time.time is not None
    (cut,) = [run.initial for run in time.studies[0].time_runs if run.initial.causes]
    tasks = {task.identity[-1]: task for task in time.time.maintenance[0].tasks}
    base = n.TimeCaseResolver(model).resolve((cut,), tasks=((tasks["B"], 0), (tasks["C"], 0)))
    request = n.ask(model, GATE, base=base)
    (study,) = request.studies
    assert study.name is None and study.cases.causes == ((),) and study.cases.chances == (1,)
    # The one case is the base itself: its cut link and its drains.
    assert model.links.address(study.cases.links.targets_at(0)) == ["A-E"]
    assert request.states[0].tasks == (("upgrade", "nodes", "B"), ("upgrade", "nodes", "C"))


def rails() -> dict[str, Any]:
    """l3 runs over one route whose single segment has two rails: either rail alone keeps it up."""
    return {
        "physical": {
            "DC1": {},
            "DC2": {},
            "path-a": {"ends": ["DC1", "DC2"], "physical": {"rail": {"count": 2}}},
            "route": {"segments": ["path-a"]},
        },
        "network": {
            "nodes": {
                "r1": {"location": "DC1", "detection_time": 0},
                "r2": {"location": "DC2", "detection_time": 0},
            },
            "links": {"l3": {"ends": ["r1", "r2"], "capacity": 10, "via": "route"}},
        },
        "domains": {"net": {"nodes": "**", "spf_delay": 0, "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "r1", "destination": "r2", "rate": 5}},
        "failures": {"one-rail": {"physical": ["path-a/rail[1]", "path-a/rail[2]"], "any": 1}},
        "questions": {
            "q": {"type": "placement", "demands": "d", "failures": ["one-rail"], "max_loss": 0},
            "t": {"type": "loss_over_time", "demands": "d", "horizon": 1, "failures": ["one-rail"]},
        },
    }


def rail_bases(model: n.Model) -> dict[str, n.EffectiveTimeCase]:
    resolver = n.TimeCaseResolver(model)
    runs = n.ask(model, "t").studies[0].time_runs
    return {
        "+".join(
            model.physical.address([cast(int, row)])[0] for _, (_, _, row) in run.initial.causes
        ): resolver.resolve((run.initial,))
        for run in runs
        if run.initial.causes
    }


def test_based_cases_are_keyed_by_causes_not_merged_by_effect() -> None:
    model = n.build_model(rails())
    (static,) = n.ask(model, "q").studies
    # Alone, either rail leaves l3 up: the static study has one case with both causes.
    assert len(static.cases.causes) == 1
    bases = rail_bases(model)
    assert set(bases) == {"path-a/rail[1]", "path-a/rail[2]"}
    first, second = bases["path-a/rail[1]"], bases["path-a/rail[2]"]
    assert first == second and first.causes != second.causes
    request = n.ask(model, "q", base=second)
    (study,) = request.studies
    assert cause_names(model, study) == ["", "path-a/rail[1]", "path-a/rail[2]"]
    assert study.cases.chances == (0, Fraction(1, 2), Fraction(1, 2))
    assert [tuple(model.links.address(study.cases.links.targets_at(i))) for i in range(3)] == [
        (),
        ("l3",),
        (),
    ]
    assert request != n.ask(model, "q", base=first)
    answer = n.attach(model, request, result(request, [5, 0, 5], rate=5))
    assert answer.verdict == "violated"
    assert [(v.case, v.value) for v in answer.violating] == [(1, 5)]


def composed(failure: dict[str, Any], case: dict[str, Any], extra: dict[str, Any] | None = None) -> n.Model:
    """`t` writes the base's cause and `q` the added one."""
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"r1": {"detection_time": 0}, "r2": {"detection_time": 0}},
            "links": {"ab": {"ends": ["r1", "r2"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {"d": {"source": "r1", "destination": "r2", "rate": 5}},
        "failures": {"base": failure, "added": case},
        "questions": {
            "t": {"type": "loss_over_time", "demands": "d", "horizon": 1, "failures": ["base"]},
            "q": {"type": "placement", "demands": "d", "failures": ["added"]},
        },
    }
    for key, value in (extra or {}).items():
        doc[key] = value | doc.get(key, {}) if key == "physical" else value
    return n.build_model(doc)


def run_base(model: n.Model) -> n.EffectiveTimeCase:
    (study,) = n.ask(model, "t").studies
    (run,) = [run for run in study.time_runs if run.initial.causes]
    return n.TimeCaseResolver(model).resolve((run.initial,))


def added_rows(model: n.Model, cause: str) -> n.CaseRows:
    request = n.ask(model, "q", base=run_base(model))
    (study,) = request.studies
    assert cause_names(model, study) == ["", cause]
    cases = study.cases
    return n.CaseRows(
        nodes=tuple(map(int, cases.nodes.targets_at(1))),
        links=tuple(map(int, cases.links.targets_at(1))),
        circuits=cases.circuits[1],
        drop_nodes=tuple(map(int, cases.drop_nodes.targets_at(1))),
        drop_links=tuple(map(int, cases.drop_links.targets_at(1))),
        edges=cases.edges[1],
        drop_edges=cases.drop_edges[1],
    )


def test_added_cause_resolves_with_the_base_circuits() -> None:
    # spare rides 2 circuits on rail[2] of path-a and 1 on path-b.
    # Base path-b, case path-a: both carriers fail.
    model = composed(
        {"physical": "path-b"},
        {"physical": "path-a"},
        {
            "physical": {
                "DC1": {},
                "DC2": {},
                "path-a": {"ends": ["DC1", "DC2"], "physical": {"rail": {"count": 2}}},
                "path-b": {"ends": ["DC1", "DC2"]},
            },
            "network": {
                "nodes": {
                    "r1": {"location": "DC1", "detection_time": 0},
                    "r2": {"location": "DC2", "detection_time": 0},
                },
                "links": {
                    "main": {"ends": ["r1", "r2"], "capacity": 100, "via": "path-a/rail[1]"},
                    "spare": {
                        "ends": ["r1", "r2"],
                        "capacity": 75,
                        "via": {"path-a/rail[2]": 2, "path-b": 1},
                    },
                },
            },
        },
    )
    base = run_base(model)
    spare = model.links.rows(["spare"])[0]
    assert base.failures.links == () and [w for w, _, _ in base.failures.circuits] == [spare]
    rows = added_rows(model, "path-a")
    assert model.links.address(rows.links) == ["main", "spare"]
    # A union of the two resolved cases keeps spare up with every circuit lost.
    assert rows.circuits == ()


def test_added_cut_supersedes_the_base_drop() -> None:
    model = composed({"links": "ab", "effect": "drop"}, {"links": "ab"})
    assert run_base(model).failures == n.CaseRows(drop_links=(0,))
    assert added_rows(model, "ab") == n.CaseRows(links=(0,))


def test_added_cut_supersedes_a_directed_base_failure() -> None:
    model = composed({"links": "ab", "from": "r1"}, {"links": "ab"})
    assert run_base(model).failures.edges != ()
    assert added_rows(model, "ab") == n.CaseRows(links=(0,))


MEMBER_FIELDS = {
    "maintenance": ({"maintenance": ["upgrade"]}, ("maintenance",)),
    "forwarding.from": ({"forwarding": {"from": "/healthy"}}, ("forwarding", "from")),
    "scale from another question": ({"scale": "/most"}, ("scale",)),
}


@pytest.mark.parametrize("field", MEMBER_FIELDS)
def test_gate_member_writes_nothing_beside_its_base(field: str) -> None:
    written, path = MEMBER_FIELDS[field]
    doc = e10()
    doc["questions"].update(
        healthy={"type": "placement", "demands": "gold"}, most={"type": "max_scale", "demands": "gold"}
    )
    doc["questions"]["operating"]["questions"]["one-more"].update(deepcopy(written))
    at = ("questions", "operating", "questions", "one-more", *path)
    rule = (
        "a gate question is asked on the run's state, so it writes no maintenance, forwarding.from or scale"
    )
    with pytest.raises(n.Refused) as gated:
        n.build_model(doc)
    (issue,) = gated.value.refusals
    assert (
        issue.message
        == f"Gate 'operating': 'operating/one-more' writes {field}; {rule} from another question"
    )
    assert [place.key_path for place in issue.places] == [("maintenance", "upgrade", "gate", n.Index(0)), at]
    del doc["maintenance"]["upgrade"]["gate"]
    model = n.build_model(doc)
    n.ask(model, "time")
    with pytest.raises(n.Refused) as based:
        n.ask(model, GATE, base=n.TimeCaseResolver(model).resolve(()))
    (issue,) = based.value.refusals
    assert issue.message == (
        f"Question 'operating/one-more' writes {field}; a question asked on a base writes no maintenance, "
        "forwarding.from or scale from another question"
    )
    assert [place.key_path for place in issue.places] == [at]


@pytest.mark.parametrize("field", ["max_loss", "max_delay"])
@pytest.mark.parametrize("used", [False, True], ids=["declared", "scheduled"])
def test_gate_rejects_an_empty_bound_at_its_field(field: str, used: bool) -> None:
    doc = e10()
    if not used:
        del doc["questions"]["time"]
    member = doc["questions"]["operating"]["questions"]["one-more"]
    del member["max_loss"]
    member[field] = []
    with pytest.raises(n.Refused) as refused:
        n.build_model(doc)
    (issue,) = refused.value.refusals
    assert issue.rule == "invalid-question"
    assert issue.message == f"Gate 'operating': '{GATE}' has an empty {field} list. Write at least one limit"
    assert issue.elements == ("operating", GATE)
    assert [place.key_path for place in issue.places] == [
        ("questions", "operating", "questions", "one-more", field)
    ]

    for limit in (0, [{"demands": "gold", "limit": 0}]):
        member[field] = limit
        model = n.build_model(doc)
        if used:
            time = n.ask(model, "time").time
            assert time is not None and time.maintenance[0].gate == (GATE,)


def test_unused_gate_checks_nested_members_only_in_its_group() -> None:
    doc = e10()
    del doc["questions"]["time"]
    doc["maintenance"]["upgrade"]["gate"] = ["/operating"]
    groups = doc["questions"]
    groups["operating-extra"] = deepcopy(groups["operating"])
    groups["operating-extra"]["questions"]["one-more"]["max_loss"] = []
    member: dict[str, object] = {"type": "placement", "demands": "gold", "max_utilization": 0}
    groups["operating"]["questions"]["nested"] = {"questions": {"check": member}}
    n.build_model(doc)
    member["max_delay"] = []
    with pytest.raises(n.Refused) as refused:
        n.build_model(doc)
    (issue,) = refused.value.refusals
    assert issue.elements == ("/operating", "operating/nested/check")
    assert issue.places[0].key_path == (
        "questions",
        "operating",
        "questions",
        "nested",
        "questions",
        "check",
        "max_delay",
    )


def test_base_is_a_resolved_run_state_for_a_static_question() -> None:
    model = n.build_model(e10())
    healthy = n.TimeCaseResolver(model).resolve(())
    n.ask(model, GATE, base=healthy)
    assert drained(model, "B").drains != healthy.drains
    n.ask(model, GATE, base=drained(model, "B"))
    with pytest.raises(n.Refused) as time:
        n.ask(model, "time", base=healthy)
    assert [(i.rule, i.message) for i in time.value.refusals] == [
        ("invalid-question", "Question 'time' is a time question; base applies to a static question")
    ]
    for base, rule, message in (
        (
            replace(healthy, failures=n.CaseRows(links=(0,))),
            "invalid-question",
            "ask: the base's failures, drains or capacities differ from the joint resolution of its "
            "causes, tasks and reactions; build the base with TimeCaseResolver.resolve",
        ),
        # Drains no task gave: a healthy base with B's drain written in.
        (
            replace(healthy, drains=drained(model, "B").drains),
            "invalid-question",
            "ask: the base's failures, drains or capacities differ from the joint resolution of its "
            "causes, tasks and reactions; build the base with TimeCaseResolver.resolve",
        ),
        # A task's drains without the task.
        (
            replace(drained(model, "B"), tasks=()),
            "invalid-question",
            "ask: the base's failures, drains or capacities differ from the joint resolution of its "
            "causes, tasks and reactions; build the base with TimeCaseResolver.resolve",
        ),
        (
            n.EffectiveTimeCase(n.CaseRows(links=(0,)), n.PlanState()),
            "invalid-question",
            "ask: the base was not resolved on this model; build it with TimeCaseResolver(model).resolve",
        ),
        ("B", "type", "ask: base must be an EffectiveTimeCase from TimeCaseResolver.resolve"),
    ):
        with pytest.raises(n.Refused) as refused:
            n.ask(model, GATE, base=base)  # pyright: ignore[reportArgumentType]
        assert [(i.rule, i.message) for i in refused.value.refusals] == [(rule, message)]


def test_a_base_keeps_the_reactions_that_drain_it() -> None:
    doc = e10()
    doc["health"] = {"watch": watch({"links": "A-B"})}
    doc["failures"]["dropped"] = {"links": "A-B", "effect": "drop"}
    doc["questions"]["time"]["outages"] = [{"failures": "dropped", "start": 0}]
    model = n.build_model(doc)
    time = n.ask(model, "time").time
    assert time is not None
    (drop,) = time.outages
    mitigated = n.TimeCaseResolver(model).resolve((drop,), drains=((time.groups[0], 0),))
    assert mitigated.drains.exclude == n.ActionTargets(links=(model.links.rows(["A-B"])[0],))
    n.ask(model, GATE, base=mitigated)
    with pytest.raises(n.Refused) as refused:
        n.ask(model, GATE, base=replace(mitigated, reactions=()))
    assert [i.rule for i in refused.value.refusals] == ["invalid-question"]


def test_tasks_of_another_model_are_refused_before_their_rows_are_read() -> None:
    first = n.build_model(e10())
    doc = e10()
    # AA sorts before B, so B, C, D and E each take the next node row in this model.
    doc["network"]["nodes"]["AA"] = {"detection_time": 0, "fib_update_time": 0, "attrs": {"rank": 5}}
    other = n.build_model(doc)
    own = drained(other, "B", "C")
    assert other.nodes.address(own.drains.exclude.nodes) == ["B", "C"]
    foreign = drained(first, "B", "C").tasks
    # Read by row, the first model's tasks would drain AA and B here.
    message = (
        "task 0 ('upgrade', 'nodes', 'B') comes from another model; take tasks from this model's time request"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        n.TimeCaseResolver(other).resolve((), tasks=foreign)
    with pytest.raises(n.Refused) as refused:
        n.ask(other, GATE, base=replace(own, tasks=foreign))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == ("invalid-question", f"ask: the base's {message}")
    assert [place.key_path for place in issue.places] == [("questions", "operating", "questions", "one-more")]
    n.ask(other, GATE, base=n.TimeCaseResolver(n.build_model(doc)).resolve((), tasks=own.tasks))


def _faulted(*, extra: bool) -> n.Model:
    # Each source of a fault: an outage that downs B, one that drops C (which a policy watches), the inline
    # set of policy p that downs D, and a random failure process on E.
    doc = e10()
    if extra:
        doc["network"]["nodes"]["AA"] = {"detection_time": 0, "fib_update_time": 0, "attrs": {"rank": 5}}
    nodes = doc["network"]["nodes"]
    doc["health"] = {"watch": watch({"nodes": "C"})}
    constant = {"mean": 50, "distribution": "constant"}
    nodes["E"].update(time_to_failure=constant, time_to_repair={**constant, "mean": 10})
    doc["failures"].update(
        {
            "down-b": {"nodes": "B"},
            "drop-c": {"nodes": "C", "effect": "drop"},
            "p": {"modes": [{"weight": 1, "failures": [{"nodes": "D"}]}]},
        }
    )
    doc["questions"]["time"].update(
        outages=[{"failures": "down-b", "start": 0}, {"failures": "drop-c", "start": 0}],
        random_failures={"nodes": "E"},
        failures="p",
        seed=3,
        iterations=2,
    )
    return n.build_model(doc)


def _faults(model: n.Model) -> tuple[n.TimedFault, ...]:
    request = n.ask(model, "time")
    time = request.time
    assert time is not None
    run = next(run for run in request.studies[0].time_runs if run.initial.causes)
    return (*time.outages, run.initial, next(iter(run.process_faults(model, time))))


def test_faults_and_groups_of_another_model_are_refused_before_their_rows_are_read() -> None:
    first, other = _faulted(extra=False), _faulted(extra=True)
    own, foreign = _faults(other), _faults(first)
    # AA takes node row 1 here, so B, C, D and E each sit one row later than in the first model.
    assert [fault.causes for fault in foreign] == [
        (("down", ("down-b", "nodes", 1)),),
        (("drop", ("drop-c", "nodes", 2)),),
        (("down", ("p/modes/[0]/failures/[0]", "nodes", 3)),),
        (("down", ("E", "nodes", 4)),),
    ]
    resolver = n.TimeCaseResolver(other)
    _, drop, *_ = own
    for fault in own:
        resolver.resolve((fault,))
    (group,), (stranger,) = _groups(other), _groups(first)
    mitigated = resolver.resolve((drop,), drains=((group, 0),))
    assert other.nodes.address(mitigated.drains.exclude.nodes) == ["C"]

    def message(kind: str, fault: n.TimedFault) -> str:
        return (
            f"{kind} 0 {fault.causes!r} comes from another model; take faults from this model's time request"
        )

    for fault in foreign:
        with pytest.raises(ValueError, match=f"^{re.escape(message('active fault', fault))}$"):
            resolver.resolve((fault,))
    with pytest.raises(ValueError, match=r"^drain 0 \('watch', 'nodes', 'C'\) comes from another model"):
        resolver.resolve((drop,), drains=((stranger, 0),))
    with pytest.raises(n.Refused) as refused:
        n.ask(other, GATE, base=replace(mitigated, causes=(foreign[0],)))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "invalid-question",
        f"ask: the base's {message('active fault', foreign[0])}",
    )
    assert [place.key_path for place in issue.places] == [("questions", "operating", "questions", "one-more")]
    # A fault made by hand names no model.
    with pytest.raises(ValueError, match="^active fault 0 .* comes from another model"):
        resolver.resolve((n.TimedFault(0, 200, own[0].causes),))
    # The faults of an equal model read again are this model's.
    n.TimeCaseResolver(_faulted(extra=True)).resolve(_faults(_faulted(extra=True)), drains=((group, 0),))


def _groups(model: n.Model) -> tuple[n.HealthGroup, ...]:
    time = n.ask(model, "time").time
    assert time is not None
    return time.groups


def _occurrence(request: n.Request) -> n.TimedRun:
    return next(run for run in request.studies[0].time_runs if run.occurrence is not None)


def _refused(call: str, what: str) -> str:
    return f"^{re.escape(f'{call}: the {what} comes from another model; ask this model for it')}$"


TIMERS: dict[str, Callable[[n.TimeRequest, n.Model], object]] = {
    "detection_time": lambda time, model: time.detection_time(model, 2),
    "fib_update_time": lambda time, model: time.fib_update_time(model, 2),
    "spf_delay": lambda time, model: time.spf_delay(model, 0),
}


def test_a_time_run_and_its_request_are_read_only_on_their_model(tmp_path: Path) -> None:
    first, other = _faulted(extra=False), _faulted(extra=True)
    old, new = n.ask(first, "time"), n.ask(other, "time")
    assert old.time is not None and new.time is not None
    # E's process is node row 4 in the first model; with AA inserted, row 4 is D.
    assert [p.row for p in old.time.processes] == [4] and [p.row for p in new.time.processes] == [5]
    with pytest.raises(ValueError, match=_refused("process_faults", "run")):
        _occurrence(old).process_faults(other, new.time)
    with pytest.raises(ValueError, match=_refused("process_faults", "time request")):
        _occurrence(new).process_faults(other, old.time)
    for name, read in TIMERS.items():
        with pytest.raises(ValueError, match=_refused(name, "time request")):
            read(old.time, other)
    # A run or a time request made by hand names no model.
    with pytest.raises(ValueError, match=_refused("process_faults", "run")):
        replace(_occurrence(new), model=None).process_faults(other, new.time)
    with pytest.raises(ValueError, match=_refused("fib_update_time", "time request")):
        replace(new.time, model=None).fib_update_time(other, 2)
    # The same model, and the same file read again, are accepted with the same answers.
    saved = tmp_path / "model.netlab"
    n.save_model(other, saved)
    faults = list(_occurrence(new).process_faults(other, new.time))
    assert [fault.causes for fault in faults] == [(("down", ("E", "nodes", 5)),)] * len(faults) and faults
    for model in (other, _faulted(extra=True), n.load_model(saved)):
        assert list(_occurrence(new).process_faults(model, new.time)) == faults
        assert {name: read(new.time, model) for name, read in TIMERS.items()} == dict.fromkeys(TIMERS, 0)


def test_a_time_run_is_read_only_on_the_model_with_its_seed() -> None:
    model = _faulted(extra=True)
    reseeded = model.with_seed("time", 4)
    own, other = n.ask(model, "time"), n.ask(reseeded, "time")
    assert own.time is not None and other.time is not None
    with pytest.raises(ValueError, match=_refused("process_faults", "run")):
        _occurrence(other).process_faults(model, own.time)
    with pytest.raises(ValueError, match=_refused("process_faults", "time request")):
        _occurrence(own).process_faults(model, other.time)
    assert list(_occurrence(other).process_faults(reseeded, other.time))


def test_resolver_reads_refuse_faults_of_another_model() -> None:
    first, other = _faulted(extra=False), _faulted(extra=True)
    own, foreign = _faults(other), _faults(first)
    resolver = n.TimeCaseResolver(other)
    message = f"^active fault 0 {re.escape(repr(foreign[0].causes))} comes from another model"
    with pytest.raises(ValueError, match=message):
        resolver.validate((foreign[0],))
    base = resolver.resolve((own[0],))
    with pytest.raises(ValueError, match=message):
        resolver.on_base(replace(base, causes=(foreign[0],)), ())
    assert other.nodes.address(resolver.validate((own[0],)).nodes) == ["B"]
    assert other.nodes.address(resolver.on_base(base, ()).nodes) == ["B"]


def test_a_cause_is_read_only_with_its_event_of_this_model() -> None:
    # In the first model drop-c drops node row 2, which is B once AA is inserted: a bare cause would drop B.
    # The cause travels with its fault, and the fault names its model.
    first, other = _faulted(extra=False), _faulted(extra=True)
    (_, drop, *_), (_, foreign, *_) = _faults(other), _faults(first)
    resolver = n.TimeCaseResolver(other)
    reseeded = n.TimeCaseResolver(other.with_seed("time", 4))
    for reader, fault in ((resolver, foreign), (reseeded, drop)):
        message = f"^active fault 0 {re.escape(repr(fault.causes))} comes from another model"
        with pytest.raises(ValueError, match=message):
            reader.broken((fault,))
    base = resolver.resolve(())
    for added in (foreign, replace(foreign, expand_groups=True)):
        with pytest.raises(ValueError, match=f"^added fault 0 {re.escape(repr(added.causes))} comes from"):
            resolver.on_base(base, (added,))
    for added in (drop, replace(drop, expand_groups=True)):
        assert other.nodes.address(resolver.on_base(base, (added,)).drop_nodes) == ["C"]


def test_a_process_and_a_set_named_after_its_node_both_fail_that_node() -> None:
    # E's process downs E, and the set named E drops it: both are events of this model, whatever the names.
    doc = e10()
    doc["questions"]["time"].pop("maintenance")
    doc.pop("maintenance")
    constant = {"mean": 50, "distribution": "constant"}
    doc["network"]["nodes"]["E"].update(time_to_failure=constant, time_to_repair={**constant, "mean": 10})
    doc["health"] = {"watch": watch({"nodes": "E"})}
    doc["failures"]["E"] = {"nodes": "E", "effect": "drop"}
    doc["questions"]["time"].update(
        random_failures={"nodes": "E"},
        seed=3,
        iterations=1,
        outages=[{"failures": "E", "start": 0, "end": 10}],
    )
    model = n.build_model(doc)
    request = n.ask(model, "time")
    time = request.time
    assert time is not None
    (drop,) = time.outages
    process = next(fault for run in request.studies[0].time_runs for fault in run.process_faults(model, time))
    assert (process.causes, drop.causes) == ((("down", ("E", "nodes", 4)),), (("drop", ("E", "nodes", 4)),))
    resolver = n.TimeCaseResolver(model)
    assert model.nodes.address(resolver.resolve((process,)).failures.nodes) == ["E"]
    mitigated = resolver.resolve((drop,), drains=((time.groups[0], 0),))
    assert model.nodes.address(mitigated.drains.exclude.nodes) == ["E"]


def test_an_equal_fault_of_another_model_is_still_refused() -> None:
    # Pool B and C fails one. With AA inserted, the old model's fault on C (row 2) equals this model's on B.
    def pool(*, extra: bool) -> tuple[n.Model, dict[str, n.TimedFault]]:
        doc = e10()
        if extra:
            doc["network"]["nodes"]["AA"] = {"detection_time": 0, "fib_update_time": 0, "attrs": {"rank": 5}}
        doc["failures"]["pool"] = {"nodes": ["B", "C"], "any": 1}
        doc["questions"]["time"]["failures"] = "pool"
        model = n.build_model(doc)
        runs = n.ask(model, "time").studies[0].time_runs
        faults = {
            model.nodes.address([cast(int, run.initial.causes[0][1][2])])[0]: run.initial
            for run in runs
            if run.initial.causes
        }
        return model, faults

    _, old = pool(extra=False)
    model, new = pool(extra=True)
    assert old["C"] == new["B"]
    with pytest.raises(ValueError, match="comes from another model"):
        n.TimeCaseResolver(model).resolve((old["C"],))
    assert model.nodes.address(n.TimeCaseResolver(model).resolve((new["B"],)).failures.nodes) == ["B"]


def missing_table() -> dict[str, Any]:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"]["forwarding"] = {"table": "missing"}
    return doc


PRE_CASE: dict[str, Any] = {
    "kind": "gate_refused",
    "question": GATE,
    "message": "Write the address of one forwarding result. 'missing' names no result",
    "places": [["questions", "operating", "questions", "one-more", "forwarding", "table"]],
}


def test_pre_case_refusal_keeps_where_it_is_in_the_model(tmp_path: Path) -> None:
    doc = missing_table()
    text = yaml.safe_dump(doc)
    reasons: list[n.GateRefusal] = []
    for folder in ("one", "two"):
        path = tmp_path / folder / "model.yaml"
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
        model = n.read_model(path)
        n.ask(model, "time")
        with pytest.raises(n.Refused) as refused:
            n.ask(model, GATE, base=drained(model, "B"))
        assert all(
            str(path) in str(place.source) for issue in refused.value.refusals for place in issue.places
        )
        reasons.append(n.gate_refusal_reason(GATE, refused.value))
    built = n.build_model(doc)
    with pytest.raises(n.Refused) as refused:
        n.ask(built, GATE, base=drained(built, "B"))
    reasons.append(n.gate_refusal_reason(GATE, refused.value))
    # Two checkouts and a built model write the same evidence: no path or line depends on the caller.
    plain = [yaml.safe_load(yaml.safe_dump(dict(reason))) for reason in reasons]
    assert plain == [PRE_CASE] * 3
    asked: n.GateRefusal = {**reasons[0], "at": 5}
    assert n.gate_reason((asked,)) == {"kind": "gate", "checks": (asked,)}
    with pytest.raises(ValueError, match="/reason/checks/0/at: required field is missing"):
        n.gate_reason((reasons[0],))


def test_refusal_forms_do_not_mix() -> None:
    measured: dict[str, Any] = {
        "kind": "gate_refused",
        "question": GATE,
        "at": 0,
        "q": 1,
        "message": "no placement",
        "cases": [{"state": [], "study": "cut", "case": 0}],
    }
    n.gate_reason((measured,))  # pyright: ignore[reportArgumentType]
    before = {**PRE_CASE, "at": 0}
    n.gate_reason((before,))  # pyright: ignore[reportArgumentType]
    forms: list[dict[str, Any]] = [
        {**before, "q": 1},
        {**before, "cases": []},
        {key: value for key, value in measured.items() if key != "cases"},
        {**before, "places": [[]]},
        {**before, "places": [["questions", -1]]},
        {**before, "places": [["questions"], ["questions"]]},
    ]
    for mixed in forms:
        with pytest.raises(ValueError):
            n.gate_reason((mixed,))  # pyright: ignore[reportArgumentType]


def test_measured_refusal_needs_the_based_ask_of_its_question() -> None:
    model = n.build_model(e10())
    for base in (None, drained(model, "B")):
        request = n.ask(model, GATE, base=base)
        size = len(request.studies[0].cases.causes)
        study = result(request, [0] + [8] * (size - 1), offered=[0] + [8] * (size - 1)).studies[0]
        failed = n.ResultStudy(
            study.name,
            ("failed",) + ("ok",) * (size - 1),
            study.offered,
            study.delivered,
            study.lost_capacity,
            study.lost_path,
            study.excused,
            None,
            None,
            (8,),
            (8,),
            (0,),
            (None,),
            leaves=request.leaves,
            leaf_amounts=study.leaf_amounts,
            state=0,
            case_outputs=n.CaseOutputs(size, failures={0: n.ForwardingFailure("reaction", "no placement")}),
        )
        with pytest.raises(n.BoundRefused) as refused:
            n.attach(model, request, n.Result(request.token, Fraction(1), (failed,)))
        if base is None:
            with pytest.raises(ValueError, match="on the run's state with base="):
                n.gate_refusal_reason(GATE, refused.value)
            continue
        with pytest.raises(ValueError, match="the refusal belongs to 'operating/one-more', not 'other'"):
            n.gate_refusal_reason("other", refused.value)
        reason: dict[str, Any] = dict(n.gate_refusal_reason(GATE, refused.value))
        assert reason["q"] == 1 and "places" not in reason
        assert list(reason["cases"]) == [{"state": [["upgrade", "nodes", "B"]], "study": "cut", "case": 0}]


def test_based_answer_has_no_document_form() -> None:
    model = n.build_model(e10())
    for base in (None, n.TimeCaseResolver(model).resolve(())):
        request = n.ask(model, GATE, base=base)
        answer = n.attach(model, request, result(request, [8] * len(request.studies[0].cases.causes)))
        if base is None:
            n.project_answers(model, [answer], versions=VERSIONS)
            continue
        with pytest.raises(ValueError, match="was asked on a base; it is gate evidence, not a document"):
            n.project_answers(model, [answer], versions=VERSIONS)


def test_drawn_gate_on_a_base_numbers_draws_by_cause() -> None:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"].update(seed=1, iterations=4)
    model = n.build_model(doc)
    request = n.ask(model, GATE, base=drained(model, "B"))
    (study,) = request.studies
    # Independent reading of the draw: stream [["gate", seed], i], one mode, then one of six links in order.
    picks: list[str] = []
    for i in range(4):
        stream = Random(json.dumps([["gate", 1], i], separators=(",", ":")).encode())
        stream.random()
        picks.append(CUTS[stream.sample(range(6), 1)[0]])
    order = list(dict.fromkeys(picks))
    assert cause_names(model, study) == ["", *order]
    assert study.cases.occurrences == (0, *(picks.count(cut) for cut in order))
    assert study.seed == 1 and study.iterations == 4


def test_recorded_table_replays_on_the_base_as_on_drained_rows() -> None:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"]["forwarding"] = {"table": "cap"}
    doc["maintenance"]["only-b"] = {"select": {"nodes": "B"}, "phases": [{"drain": "hard"}], "duration": 60}
    doc["questions"]["twin"] = {
        "type": "placement",
        "demands": "gold",
        "failures": ["cut"],
        "maintenance": {"only-b": {"any": 1}},
        "forwarding": {"table": "cap"},
    }
    doc["network"]["nodes"]["A"]["local_repair"] = True
    model = n.build_model(doc)
    ecmp = [{"link": link} for link in ("A-B", "A-C", "A-E")]
    capture = {
        "model": {"digest": n.view_digest(model)},
        "case": {},
        "forwarding": [
            {"node": "A", "domain": "net", "destination": "D", "next_hops": ecmp},
            *(
                {"node": node, "domain": "net", "destination": "D", "next_hops": [{"link": f"{node}-D"}]}
                for node in "BCE"
            ),
            {"node": "D", "domain": "net", "destination": "D", "action": "receive"},
        ],
        "offers": {
            "q": 1,
            "rows": [{"demand": "gold", "expansion": 0, "sources": [{"node": "A", "units": 8}]}],
        },
    }
    results = n.build_results({"results": {"cap": capture}})
    based = n.ask(model, GATE, base=drained(model, "B"), results=results)
    twin = n.ask(model, "twin", results=results)
    assert based.states[0].exclude == twin.states[0].exclude
    by_cause = {}
    for request in (based, twin):
        (study,) = request.studies
        (computed,) = netgraph_replay(request, 1).studies
        by_cause[request.question] = {
            name: computed.delivered[i].tolist() for i, name in enumerate(cause_names(model, study)) if name
        }
    assert by_cause[GATE] == by_cause["twin"]
    # A drops its drained member and splits over C and E; a cut behind C or E loses that half.
    assert by_cause[GATE] == {cut: [4 if cut in ("C-D", "E-D") else 8] for cut in CUTS}


@pytest.mark.parametrize("embedded", [True, False])
def test_gate_evidence_from_two_directories_is_byte_equal(tmp_path: Path, embedded: bool) -> None:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"]["forwarding"] = {"table": "cap"}
    other: dict[str, Any] = {
        "model": {"digest": "sha256:" + "0" * 64},
        "case": {},
        "forwarding": [],
        "offers": {"q": 1, "rows": []},
    }
    if embedded:
        # The model and the passed results both state cap: the name names two tables.
        doc["results"] = {"cap": other}
    evidence: list[bytes] = []
    for folder in ("one", "two"):
        model_path, results_path = tmp_path / folder / "model.yaml", tmp_path / folder / "results.yaml"
        model_path.parent.mkdir()
        model_path.write_text(yaml.safe_dump(doc), encoding="utf-8")
        results_path.write_text(yaml.safe_dump({"results": {"cap": other}}), encoding="utf-8")
        model = n.read_model(model_path)
        with pytest.raises(n.Refused) as refused:
            n.ask(model, GATE, base=drained(model, "B"), results=n.read_results(results_path))
        # A person's terminal text keeps the files; the evidence does not.
        assert str(results_path) in str(refused.value)
        reason = n.gate_refusal_reason(GATE, refused.value)
        evidence.append(
            json.dumps(n.gate_reason(({**reason, "at": 0},)), default=list, sort_keys=True).encode()
        )
        assert str(tmp_path).encode() not in evidence[-1]
    assert evidence[0] == evidence[1]
    (check,) = json.loads(evidence[0])["checks"]
    if embedded:
        assert check["message"] == (
            "Write the address of one forwarding result. 'cap' names cap at results/cap, cap at results/cap"
        )
        assert check["places"] == [["questions", "operating", "questions", "one-more", "forwarding", "table"]]
    else:
        assert check["message"].startswith("This table was computed on another model.")
        assert check["places"] == [["results", "cap", "model", "digest"]]


def test_a_base_belongs_to_its_model() -> None:
    model = n.build_model(e10())
    base = drained(model, "B", "C")
    doc = e10()
    # AA sorts first: B and C's rows on this model name AA and B.
    doc["network"]["nodes"]["AA"] = {"detection_time": 0, "fib_update_time": 0}
    other = n.build_model(doc)
    with pytest.raises(n.Refused) as refused:
        n.ask(other, GATE, base=base)
    assert [(i.rule, i.message) for i in refused.value.refusals] == [
        (
            "invalid-question",
            "ask: the base was not resolved on this model; build it with TimeCaseResolver(model).resolve",
        )
    ]
    assert other.nodes.address(n.ask(other, GATE, base=drained(other, "B", "C")).states[0].exclude.nodes) == [
        "B",
        "C",
    ]
    # The same model read again is the same view: its base reads the same rows.
    reload = n.build_model(e10())
    assert reload is not model
    assert n.ask(reload, GATE, base=base).states[0].exclude == n.ask(model, GATE, base=base).states[0].exclude
    # The empty state fits every model.
    n.ask(other, GATE, base=n.EffectiveTimeCase(n.CaseRows(), n.PlanState()))


def test_a_base_belongs_to_its_physical_rows(tmp_path: Path) -> None:
    doc = rails()
    doc["failures"]["first"] = {"physical": "path-a/rail[1]"}
    doc["questions"]["q"]["failures"] = ["first"]
    model = n.build_model(doc)
    base = rail_bases(model)["path-a/rail[2]"]
    changed = deepcopy(doc)
    # AA sorts first: the network is the same, and the row rail[2] had names rail[1] here.
    changed["physical"]["AA"] = {}
    other = n.build_model(changed)
    row = cast(int, base.causes[0].causes[0][1][2])
    assert model.physical.address([row]) == ["path-a/rail[2]"]
    assert other.physical.address([row]) == ["path-a/rail[1]"]
    assert n.view_digest(other) == n.view_digest(model)
    with pytest.raises(n.Refused, match="the base was not resolved on this model"):
        n.ask(other, "q", base=base)
    # The same model read again from a file is accepted, with the same rows.
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    reload = n.read_model(path)
    assert n.ask(reload, "q", base=base).states == n.ask(model, "q", base=base).states


def test_a_based_ask_draws_with_the_seed_of_its_model() -> None:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"].update(seed=4, iterations=1)
    model = n.build_model(doc)
    # One draw each: seed 4 cuts C-D, seed 3 cuts B-D.
    assert cause_names(model, n.ask(model, GATE, base=drained(model, "B", "C")).studies[0]) == ["", "C-D"]
    reseeded = model.with_seed(GATE, 3)
    again = n.ask(reseeded, GATE, base=drained(reseeded, "B", "C"))
    assert cause_names(reseeded, again.studies[0]) == ["", "B-D"]
    with pytest.raises(n.Refused, match="the base was not resolved on this model"):
        n.ask(reseeded, GATE, base=drained(model, "B", "C"))


def test_pre_case_refusal_names_the_ask_it_came_from(tmp_path: Path) -> None:
    model = n.build_model(missing_table())
    with pytest.raises(n.Refused) as intact:
        n.ask(model, GATE)
    with pytest.raises(
        ValueError, match="ask gate question 'operating/one-more' on the run's state with base="
    ):
        n.gate_refusal_reason(GATE, intact.value)
    with pytest.raises(n.Refused) as based:
        n.ask(model, GATE, base=drained(model, "B"))
    with pytest.raises(ValueError, match="the refusal belongs to 'operating/one-more', not 'other'"):
        n.gate_refusal_reason("other", based.value)
    assert n.gate_refusal_reason(GATE, based.value) == PRE_CASE
    # The origin crosses a worker with the refusal.
    for protocol in (0, pickle.HIGHEST_PROTOCOL):
        assert n.gate_refusal_reason(GATE, pickle.loads(pickle.dumps(based.value, protocol))) == PRE_CASE
    # A refusal raised before ask, here while reading its results argument, has no question.
    with pytest.raises(n.Refused) as unrelated:
        n.read_results(tmp_path / "table.yaml")
    with pytest.raises(ValueError, match="this refusal was not raised by ask"):
        n.gate_refusal_reason(GATE, unrelated.value)


def test_failing_ask_records_the_question_it_resolved() -> None:
    good = n.build_model(e10())
    assert n.ask(good, "/" + GATE, base=drained(good, "B")).question == GATE
    model = n.build_model(missing_table())
    with pytest.raises(n.Refused, match="names no result") as refused:
        n.ask(model, "/" + GATE, base=drained(model, "B"))
    # The gate names its question as written in maintenance; the caller's spelling is the same question.
    assert n.gate_refusal_reason(GATE, refused.value) == PRE_CASE


def unverified() -> dict[str, Any]:
    return {
        "model": {"digest": "sha256:" + "0" * 64},
        "case": {},
        "forwarding": [],
        "offers": {"q": 1, "rows": []},
    }


@pytest.mark.parametrize("address", ["cap[1]", "cap[2]"])
@pytest.mark.parametrize("failure", ["digest", "offers"])
def test_counted_result_places_name_the_table_read(address: str, failure: str) -> None:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"]["forwarding"] = {"table": address}
    model = n.build_model(doc)
    record = unverified()
    if failure == "offers":
        # The table verifies; its offers have no row for gold, which replay preparation finds.
        record["model"]["digest"] = n.view_digest(model)
    tail = ["model", "digest"] if failure == "digest" else ["offers", "rows"]
    results = n.build_results({"results": {"cap": {"count": 2, **record}}})
    with pytest.raises(n.Refused) as refused:
        n.ask(model, GATE, base=drained(model, "B"), results=results)
    # The person reads the declaration; the evidence names which of its two tables was read.
    assert [place.key_path for issue in refused.value.refusals for place in issue.places] == [
        ("results", "cap", *tail)
    ]
    assert n.gate_refusal_reason(GATE, refused.value).get("places") == [["results", address, *tail]]


def test_gate_evidence_keeps_the_variable_it_read(tmp_path: Path) -> None:
    assert "evidence" not in {field.name for field in fields(n.Refusal)}
    doc = e10()
    doc["results"] = {"cap": unverified()}
    doc["questions"]["operating"]["questions"]["one-more"]["forwarding"] = {"table": "$tab"}
    doc["vars"] = {"tab": "cap"}
    names = "'cap' names cap at results/cap, cap at results/cap. Read $tab ('cap' from vars)"
    table = ["questions", "operating", "questions", "one-more", "forwarding", "table"]
    saved: dict[str, list[str]] = {"written": [], "overridden": []}
    for folder in ("one", "two"):
        model_path, results_path = tmp_path / folder / "model.yaml", tmp_path / folder / "results.yaml"
        model_path.parent.mkdir()
        model_path.write_text(yaml.safe_dump(doc), encoding="utf-8")
        results_path.write_text(yaml.safe_dump({"results": {"cap": unverified()}}), encoding="utf-8")
        written = n.read_model(model_path)
        for label, model in (("written", written), ("overridden", written.with_vars({"tab": "cap"}))):
            with pytest.raises(n.Refused) as refused:
                n.ask(model, GATE, base=drained(model, "B"), results=n.read_results(results_path))
            assert str(results_path) in str(refused.value)
            reason = n.gate_refusal_reason(GATE, refused.value)
            saved[label].append(json.dumps(reason, sort_keys=True))
            assert str(tmp_path) not in saved[label][-1]
    written_reason, overridden = (json.loads(texts[0]) for texts in saved.values())
    assert all(texts[0] == texts[1] for texts in saved.values())
    assert written_reason["message"] == "Write the address of one forwarding result. " + names
    assert written_reason["places"] == [table]
    # A value from with_vars has no place in a file, in the terminal text and in the evidence alike.
    assert (
        overridden["message"]
        == "with_vars value for $tab: Write the address of one forwarding result. " + names
    )
    assert overridden["places"] == []


def gated(gate: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> tuple[n.Model, n.Request]:
    """Diamond with a time question q whose task u drains B under gate operating/g."""
    doc, _, _ = diamond()
    doc["units"]["resolution"] = "auto"
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["questions"]["operating"] = {
        "questions": {"g": {"type": "placement", "demands": "d", "max_loss": 0, **gate}}
    }
    doc["maintenance"] = {
        "u": {"select": {"nodes": "B"}, "phases": [{"drain": "hard"}], "duration": 1, "gate": ["operating"]}
    }
    doc["questions"]["q"]["maintenance"] = ["u"]
    change(doc)
    model = n.build_model(doc)
    return model, n.ask(model, "q")


def test_stopped_run_keeps_a_gate_that_stopped_at_case_generation() -> None:
    def twenty(doc: dict[str, Any]) -> None:
        doc["network"]["links"]["x"] = {"count": 20, "ends": ["A", "D"], "capacity": 1}
        doc["failures"]["big"] = {"links": "x", "probability": 0.5}

    model, time = gated({"failures": ["big"]}, twenty)
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "operating/g", base=n.TimeCaseResolver(model).resolve(()))
    check = n.gate_refusal_reason("operating/g", refused.value)
    assert "1048576 exact outcomes" in check["message"]
    check["at"] = 0
    reason = n.gate_reason((check,))
    row = healthy_result(time)
    row.update(loss=[], downtime=[], peak=None, convergence={"reason": reason}, events=[])
    del row["delivery"]
    row["run"].update(covered=[0, 0], status="gate_refused", reason=reason)
    # Attaching checks the entry's shape and question; it does not enumerate the million outcomes again.
    (saved,) = run(contract_time(time, row))["run"]["reason"]["checks"]
    assert saved == json.loads(json.dumps(check))


def test_measured_violation_is_read_on_the_case_the_gate_measured() -> None:
    # B-D rides 2 circuits on P and 1 on Q. Dropping P alone is refused on an intact wire.
    # With Q cut, dropping P affects every live circuit.
    def carriers(doc: dict[str, Any]) -> None:
        doc["physical"] = {"pb": {}, "pd": {}, "P": {"ends": ["pb", "pd"]}, "Q": {"ends": ["pb", "pd"]}}
        doc["network"]["nodes"]["B"]["location"] = "pb"
        doc["network"]["nodes"]["D"]["location"] = "pd"
        doc["network"]["links"]["B-D"]["via"] = {"P": 2, "Q": 1}
        doc["failures"].update(p={"physical": "P", "effect": "drop"}, q={"physical": "Q"})

    model, time = gated({"failures": ["p"]}, carriers)
    with pytest.raises(n.Refused, match="only some circuits"):
        n.ask(model, "operating/g", base=n.TimeCaseResolver(model).resolve(()))
    for case, accepted in ((1, True), (2, False)):
        row = scheduled_row(time, 5)
        (violation,) = row["events"][-1]["reason"]["checks"][0]["violations"]
        violation.update(study="p", case=case)
        if not accepted:
            with pytest.raises(ValueError, match="the gate study has no such case"):
                contract_time(time, row)
            continue
        (check,) = run(contract_time(time, row))["events"][-1]["reason"]["checks"]
        assert [(v["study"], v["case"], v["value"]) for v in check["violations"]] == [("p", 1, 5)]


def test_a_gate_draws_apart_from_the_run_it_admits() -> None:
    """Who admits work with the run's own seed must not learn the run's demand or failures."""
    sigma, seed, draws = 0.3, 11, 64
    doc = e10()
    doc["demands"]["gold"]["scale"] = {"mean": 1, "distribution": "lognormal", "sigma": sigma}
    doc["failures"]["half"] = {"links": "**", "probability": 0.5}
    drawn = {"failures": ["half"], "iterations": draws, "seed": seed}
    questions = doc["questions"]["operating"]["questions"]
    questions["one-more"].update(drawn)
    questions["alone"] = {**questions["one-more"]}
    doc["questions"]["time"].update(drawn)
    model = n.build_model(doc)
    timed = n.ask(model, "time").studies[0]
    alone = n.ask(model, "operating/alone").studies[0]
    gate = n.ask(model, GATE, base=n.TimeCaseResolver(model).resolve(())).studies[0]

    def expected(root: str) -> tuple[list[float], list[set[str]]]:
        """Each draw's factor and failed links, by the documented streams."""
        factors: list[float] = []
        failed: list[set[str]] = []
        for draw in range(draws):
            uniform = Random(f'[{root},{draw},["demands","gold"]]'.encode()).random()
            factors.append(exp(sigma * NormalDist().inv_cdf(uniform) - sigma * sigma / 2))
            stream = Random(f"[{root},{draw}]".encode())
            stream.random()  # the mode
            failed.append({link for link in sorted(CUTS) if stream.random() < 0.5})
        return factors, failed

    def found(study: n.RequestStudy) -> tuple[list[float], list[set[str]]]:
        assert study.seed == seed and study.demand_factors[0] == (1,)
        factors = [float(factor) for (factor,) in study.demand_factors[1:]]
        return factors, [{link for _, link in causes} for causes in case_labels(model, study.cases)[1:]]

    ours, admission = expected(str(seed)), expected(f'["gate",{seed}]')
    assert found(alone) == (pytest.approx(ours[0], rel=1e-12), ours[1])
    assert [float(factor) for (factor,) in timed.demand_factors[1:]] == pytest.approx(ours[0], rel=1e-12)
    assert found(gate) == (pytest.approx(admission[0], rel=1e-12), admission[1])


def test_the_cases_of_a_drawn_gate_are_counted_from_its_own_draws() -> None:
    """The reader of a gate's reason knows how many different cases its draws gave."""
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"].update(seed=0, iterations=4)
    model = n.build_model(doc)
    for seed in range(20):
        seeded = model.with_seed(GATE, seed)
        (study,) = n.ask(seeded, GATE, base=n.TimeCaseResolver(seeded).resolve(())).studies
        assert gate_coordinates(seeded, GATE).cases == {"cut": len(study.cases.causes)}


@pytest.mark.parametrize("selected", ["A-C", "B-D"])
def test_a_gate_names_a_case_of_its_question_also_when_campaigns_change_capacity(selected: str) -> None:
    """Whatever the work, `B-D` alone fails, so there are case 0 and case 1."""

    def change(doc: dict[str, Any]) -> None:
        doc["failures"]["fixed"] = {"links": "B-D", "match": {"capacity": {">": 0}}, "any": "all"}
        doc["maintenance"]["install"] = {"duration": 2, "phases": []}
        doc["campaigns"] = {
            "other": {
                "select": {"links": selected},
                "set": {"capacity": 22},
                "start": 0,
                "via": ["install"],
                "stages": [{"first": "100%", "order": ["name"]}],
            }
        }

    _, time = gated({"failures": ["fixed"]}, change)
    for case in (1, 2, 999):
        row = scheduled_row(time, 5)
        (violation,) = row["events"][-1]["reason"]["checks"][0]["violations"]
        violation.update(study="fixed", case=case)
        if case == 1:
            assert n.build_answers(contract_time(time, row))
        else:
            with pytest.raises(ValueError, match="the gate study has no such case"):
                contract_time(time, row)

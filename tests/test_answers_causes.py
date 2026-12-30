"""One cause record and one consequence form in static and time answers, without a solver."""

import json
import re
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_answers_document import units

import netlab_model as n

TIME_FACTS = {"detection_time": 0, "fib_update_time": 0.05, "local_repair": False}
DOMAIN = {"nodes": "**", "spf_delay": 0, "forwarding": {"routing": "shortest_paths", "admission": "none"}}


def diamond_document(failures: dict[str, Any]) -> dict[str, Any]:
    """A-B-D and A-C-D, and a node X with a failure domain also named X that holds the link D-X."""
    links = ("A-B", "A-C", "B-D", "C-D", "D-X")
    return {
        "units": {"resolution": 1, "time": "s", "precision": 0.001},
        "network": {
            "nodes": {name: dict(TIME_FACTS) for name in "ABCDX"},
            "links": {name: {"ends": name.split("-"), "capacity": 11} for name in links},
        },
        "domains": {"net": DOMAIN, "X": {"links": ["D-X"], "failure": {}}},
        "demands": {"d": {"source": "A", "destination": "D", "rate": 10}},
        "failures": failures,
    }


def diamond(failures: dict[str, Any], studies: list[str]) -> n.Model:
    return n.build_model(
        {
            **diamond_document(failures),
            "questions": {
                "flow": {"type": "max_flow", "source": "A", "destination": "D", "failures": studies},
                "time": {"type": "loss_over_time", "demands": "d", "horizon": 0.1, "failures": studies},
            },
        }
    )


def static_document(model: n.Model, question: str = "flow") -> dict[str, Any]:
    """Every case delivers nothing; only the cases' consequences and causes are of interest."""
    request = n.ask(model, question)
    flow, nodes = request.flows, model.nodes
    assert flow is not None and flow.mode == "combine"
    studies: list[n.ResultStudy] = []
    for planned in request.studies:
        size = len(planned.cases.causes)
        zero = np.zeros((size, len(request.demands.rows)), dtype=np.int64)
        roster = (0,) * len(request.demands.rows)
        row = n.RowEvidence(n.RowDelivery(None, None, None, 0, 0, 0, 0, 0, "delivered"))
        studies.append(
            n.ResultStudy(
                planned.name,
                ("ok",) * size,
                zero,
                zero,
                zero,
                zero,
                zero,
                None,
                None,
                roster,
                roster,
                roster,
                (None,) * len(roster),
                kind=planned.kind,
                leaves=request.leaves,
                leaf_amounts={},
                state=0,
                pairs=((tuple(nodes.address(flow.source)), tuple(nodes.address(flow.destination))),),
                flow=np.zeros((size, 1), dtype=np.int64),
                evidence=tuple(n.CaseEvidence((row,)) for _ in range(size)),
            )
        )
    result = n.Result(request.token, Fraction(1), tuple(studies), evidence=units(request, Fraction(1)))
    answer = n.attach(model, request, result)
    return n.project_answers(model, [answer], versions={"ngraph": "t", "netgraph-core": "t"})


def healthy_runs(request: n.Request, **extra: Any) -> tuple[n.TimeStudy, ...]:
    """One undisturbed run per planned run, as a simulator writes it: coordinates, never the case."""
    model = request.model
    assert request.time is not None
    horizon = str(request.time.horizon)
    digest = "sha256:" + sha256(n.write_model(model).encode()).hexdigest()
    names = model.demands.address(request.demands.rows)
    studies: list[n.TimeStudy] = []
    for planned in request.studies:
        rows: list[dict[str, Any]] = []
        for timed in planned.time_runs:
            context: dict[str, Any] = {
                "model": {"digest": n.view_digest(model), "document_digest": digest},
                "question": request.question,
                "case": timed.case,
            }
            if planned.name is not None:
                context["study"] = planned.name
            if timed.control:
                context["control"] = True
            if timed.occurrence is not None:
                context["occurrence"] = timed.occurrence
            if request.states[0].tasks:
                context["task"] = request.states[0].tasks[0]
            rows.append(
                {
                    "context": context,
                    "run": {
                        "status": "converged",
                        "horizon": horizon,
                        "covered": [0, horizon],
                        "time_unit": request.time.unit,
                        "rate_unit": request.network.units.rate,
                        "precision": str(request.network.units.precision),
                        "quiet_time": 0,
                    },
                    "loss": [
                        {
                            "period": [0, horizon],
                            "leaf": {"demand": names[leaf.demand], "expansion": leaf.expansion},
                            "volume": 0,
                        }
                        for leaf in request.leaves
                    ],
                    "downtime": [{"period": [0, horizon], "demand": name, "duration": 0} for name in names],
                    "convergence": {"stable_from": 0},
                    "events": [],
                    **extra,
                }
            )
        studies.append(n.TimeStudy(n.build_results({"time_runs": rows}).time_runs))
    return tuple(studies)


def time_document(model: n.Model, question: str = "time", **extra: Any) -> dict[str, Any]:
    request = n.ask(model, question)
    result = n.Result(request.token, Fraction(1), healthy_runs(request, **extra))
    return n.project_answers(model, [n.attach(model, request, result)], versions={"netlab-sim": "t"})


def static_studies(model: n.Model) -> dict[str, list[dict[str, Any]]]:
    studies = static_document(model)["answers"][0]["result"]["studies"]
    return {study["name"]: study["cases"] for study in studies}


def time_studies(model: n.Model) -> dict[str, list[dict[str, Any]]]:
    studies = time_document(model)["answers"][0]["result"]["studies"]
    return {study["runs"][0]["context"]["study"]: [run["case"] for run in study["runs"]] for study in studies}


def cause(failure: str, effect: str, **element: Any) -> dict[str, Any]:
    return {"failure": failure, "effect": effect, "element": element}


def targets(
    nodes: list[str] | None = None, links: list[Any] | None = None, edges: list[Any] | None = None
) -> Any:
    return {"nodes": nodes or [], "links": links or [], "edges": edges or []}


GATE = {"cut": {"links": "B-D", "effect": "down"}}


def test_the_release_gate_case_is_one_record_in_both_answers() -> None:
    model = diamond(GATE, ["cut"])
    record = [cause("cut", "down", link="B-D")]
    (static,) = static_studies(model).values()
    (timed,) = time_studies(model).values()
    assert static[1]["causes"] == timed[1]["causes"] == record
    assert static[1]["down"] == timed[1]["down"] == targets(links=[{"link": "B-D"}])
    assert static[1]["drop"] == timed[1]["drop"] == targets()
    assert static[0]["causes"] == timed[0]["causes"] == []
    assert (
        not {"down_nodes", "down_links", "down_edges", "drop_nodes", "drop_links", "drop_edges"}
        & static[1].keys()
    )


WORDS = {
    "node-x": {"nodes": "X"},
    "dom-x": {"domains": "X"},
    "bd": {"links": "B-D"},
    "both": {
        "modes": [
            {"weight": 1, "effect": "down", "failures": ["bd"]},
            {"weight": 1, "effect": "drop", "failures": ["bd"]},
        ]
    },
    "first": {"links": "B-D"},
    "second": {"links": "B-D"},
    "either": {"modes": [{"weight": 1, "failures": ["first"]}, {"weight": 3, "failures": ["second"]}]},
    "gray-back": {"links": "B-D", "from": "D", "effect": "drop"},
    "cutbd": {"links": "B-D", "effect": "down"},
    "mix": {
        "modes": [
            {"weight": 1, "effect": "down", "failures": ["bd"]},
            {"weight": 1, "effect": "drop", "failures": ["bd", "cutbd"]},
        ]
    },
    "p": {"links": ["B-D", "C-D"], "probability": 0.5},
    "q": {"links": "B-D"},
    "amb": {"modes": [{"weight": 1, "failures": ["p"]}, {"weight": 1, "failures": ["q"]}]},
    "f": {"links": ["B-D", "C-D"], "any": 1},
    "h": {"links": ["B-D", "C-D"], "any": 2, "effect": "down"},
    "spread": {
        "modes": [
            {"weight": 1, "effect": "down", "failures": ["f", "h"]},
            {"weight": 1, "effect": "drop", "failures": ["f", "h"]},
        ]
    },
}
WORD_STUDIES = ["node-x", "dom-x", "both", "either", "gray-back", "mix", "amb", "spread"]


@pytest.fixture(scope="module")
def words() -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    model = diamond(WORDS, WORD_STUDIES)
    return static_studies(model), time_studies(model)


def test_a_node_and_a_domain_of_one_address_keep_their_kind(words: Any) -> None:
    static, timed = words
    assert (
        static["node-x"][1]["causes"] == timed["node-x"][1]["causes"] == [cause("node-x", "down", node="X")]
    )
    assert static["dom-x"][1]["causes"] == timed["dom-x"][1]["causes"] == [cause("dom-x", "down", domain="X")]
    # The node takes its link with it; the domain holds only the link.
    assert static["node-x"][1]["down"] == targets(nodes=["X"], links=[{"link": "D-X"}])
    assert static["dom-x"][1]["down"] == targets(links=[{"link": "D-X"}])


def test_each_case_keeps_the_effect_of_its_pick(words: Any) -> None:
    static, timed = words
    # Static orders cases by consequences: the drop (nothing down) before the cut; time keeps mode order.
    dropped, cut = static["both"][1:]
    assert dropped["causes"] == [cause("bd", "drop", link="B-D")]
    assert dropped["drop"] == targets(links=[{"link": "B-D"}]) and dropped["down"] == targets()
    assert cut["causes"] == [cause("bd", "down", link="B-D")]
    assert [run["causes"] for run in timed["both"][1:]] == [cut["causes"], dropped["causes"]]
    assert [run["drop"] for run in timed["both"][1:]] == [targets(), targets(links=[{"link": "B-D"}])]
    assert (
        static["gray-back"][1]["causes"]
        == timed["gray-back"][1]["causes"]
        == [cause("gray-back", "drop", link="B-D", **{"from": "D"})]
    )
    assert static["gray-back"][1]["drop"] == targets(edges=[{"link": "B-D", "from": "D"}])


def test_a_merged_case_lists_every_pick_with_its_effect_in_one_order(words: Any) -> None:
    static, timed = words
    # Both modes leave B-D down; the second also drops it, which down hides. Order: failure, effect.
    (merged,) = static["mix"][1:]
    assert merged["causes"] == [
        cause("bd", "down", link="B-D"),
        cause("bd", "drop", link="B-D"),
        cause("cutbd", "down", link="B-D"),
    ]
    assert merged["chance"] == 1 and merged["down"] == targets(links=[{"link": "B-D"}])
    assert merged["cause_weights"] == [
        {"causes": [0], "weight": "1/2"},
        {"causes": [1, 2], "weight": "1/2"},
    ]
    assert [run["causes"] for run in timed["mix"][1:]] == [
        [cause("bd", "down", link="B-D")],
        [cause("bd", "drop", link="B-D"), cause("cutbd", "down", link="B-D")],
    ]
    (either,) = static["either"][1:]
    assert either["causes"] == [cause("first", "down", link="B-D"), cause("second", "down", link="B-D")]
    assert either["cause_weights"] == [
        {"causes": [0], "weight": "1/4"},
        {"causes": [1], "weight": "3/4"},
    ]
    assert [(run["causes"], run["chance"]) for run in timed["either"][1:]] == [
        ([cause("first", "down", link="B-D")], "1/4"),
        ([cause("second", "down", link="B-D")], "3/4"),
    ]


def test_effect_orders_one_failure_before_its_element(words: Any) -> None:
    static, _ = words
    # h takes both links down in every outcome, so f's picks of either link under either effect merge.
    (merged,) = static["spread"][1:]
    assert merged["down"] == targets(links=[{"link": "B-D"}, {"link": "C-D"}])
    assert merged["causes"] == [
        cause("f", "down", link="B-D"),
        cause("f", "down", link="C-D"),
        cause("f", "drop", link="B-D"),
        cause("f", "drop", link="C-D"),
        cause("h", "down", link="B-D"),
        cause("h", "down", link="C-D"),
    ]


def _consequences(case: dict[str, Any]) -> tuple[Any, ...]:
    return case["down"], case["drop"], case["circuits"]


def _amount(value: int | str) -> Fraction:
    return Fraction(value)


@pytest.mark.parametrize("name", WORD_STUDIES)
def test_time_runs_join_static_cases_on_consequences(words: Any, name: str) -> None:
    static, timed = words
    by_consequences = {repr(_consequences(case)): case for case in static[name]}
    assert len(by_consequences) == len(static[name])
    joined: dict[int, Fraction] = {}
    for run in timed[name]:
        case = by_consequences[repr(_consequences(run))]
        assert all(item in case["causes"] for item in run["causes"])
        joined[case["index"]] = joined.get(case["index"], Fraction(0)) + _amount(run["chance"])
    assert joined == {case["index"]: _amount(case["chance"]) for case in static[name]}


def test_a_run_whose_causes_are_part_of_two_cases_joins_one_of_them(words: Any) -> None:
    static, timed = words
    # p fails each of B-D and C-D with chance 1/2 in one mode; q fails B-D in the other.
    healthy, bd, both, cd = static["amb"]
    assert (bd["chance"], both["chance"], cd["chance"], healthy["chance"]) == ("5/8", "1/8", "1/8", "1/8")
    assert bd["causes"] == [cause("p", "down", link="B-D"), cause("q", "down", link="B-D")]
    assert both["causes"] == [cause("p", "down", link="B-D"), cause("p", "down", link="C-D")]
    (run,) = [run for run in timed["amb"] if run["causes"] == [cause("p", "down", link="B-D")]]
    assert run["chance"] == "1/8" and _consequences(run) == _consequences(bd)


def wires() -> n.Model:
    """The link record `up` makes two wires, s-m[1] and s-m[2]."""
    return n.build_model(
        {
            "units": {"resolution": 1, "time": "s", "precision": 0.001},
            "network": {
                "nodes": {"s": dict(TIME_FACTS), "m": {"count": 2, **TIME_FACTS}, "t": dict(TIME_FACTS)},
                "links": {
                    "up": {"ends": ["s", "m"], "capacity": 11},
                    "dn": {"ends": ["m", "t"], "capacity": 11},
                },
            },
            "domains": {"net": DOMAIN},
            "demands": {"d": {"source": "s", "destination": "t", "rate": 10}},
            "failures": {
                "one-up": {"links": "up", "any": 1},
                "one-up-back": {"links": "up", "from": "s", "any": 1, "effect": "drop"},
            },
            "questions": {
                "flow": {
                    "type": "max_flow",
                    "source": "s",
                    "destination": "t",
                    "failures": ["one-up", "one-up-back"],
                },
                "time": {
                    "type": "loss_over_time",
                    "demands": "d",
                    "horizon": 0.1,
                    "failures": ["one-up", "one-up-back"],
                },
            },
        }
    )


def test_a_wire_of_a_record_of_several_names_its_ends_or_its_direction() -> None:
    model = wires()
    static, timed = static_studies(model), time_studies(model)
    for i, member in ((1, "m[1]"), (2, "m[2]")):
        wire = {"link": "up", "ends": [member, "s"]}
        assert (
            static["one-up"][i]["causes"] == timed["one-up"][i]["causes"] == [cause("one-up", "down", **wire)]
        )
        assert static["one-up"][i]["down"]["links"] == [wire]
        direction = {"link": "up", "from": "s", "to": member}
        assert (
            static["one-up-back"][i]["causes"]
            == timed["one-up-back"][i]["causes"]
            == [cause("one-up-back", "drop", **direction)]
        )
        assert static["one-up-back"][i]["drop"]["edges"] == [direction]


def test_failure_choices_return_the_exact_public_cause_for_each_wire() -> None:
    model = wires()
    effects = n.FailureEffects(model)
    for name, cases in static_studies(model).items():
        for case in cases[1:]:
            (recorded,) = case["causes"]
            hit = effects.resolve(recorded)
            assert hit is not None and hit.cause == recorded
            (matching,) = effects.choices("flow", name, like=recorded)
            assert matching.cause == recorded


def physical() -> n.Model:
    return n.build_model(
        {
            "units": {"resolution": 1, "time": "s", "precision": 0.001},
            "physical": {
                "DC1": {"attrs.kind": "site"},
                "DC2": {"attrs.kind": "site"},
                "path-a": {"ends": ["DC1", "DC2"], "length": 40, "physical": {"rail": {"count": 2}}},
                "path-b": {"ends": ["DC1", "DC2"], "length": 55},
            },
            "network": {
                "nodes": {
                    "r1": {"location": "DC1", **TIME_FACTS},
                    "r2": {"location": "DC2", **TIME_FACTS},
                    "r3": dict(TIME_FACTS),
                },
                "links": {
                    "main": {"ends": ["r1", "r2"], "capacity": 100, "via": "path-a/rail[1]"},
                    "spare": {
                        "ends": ["r1", "r2"],
                        "capacity": 75,
                        "via": {"path-a/rail[2]": 2, "path-b": 1},
                    },
                    "r1-r3": {"ends": ["r1", "r3"], "capacity": 50},
                    "r3-r2": {"ends": ["r3", "r2"], "capacity": 50},
                },
            },
            "failures": {
                "cut-a": {"physical": "path-a"},
                "storm": {"modes": [{"weight": 1, "failures": [{"links": "r1-r3"}, "cut-a"]}]},
                "pair": {"failures": {"pb": {"physical": "path-b"}, "rr": {"links": "r3-r2"}}},
            },
            "domains": {"net": DOMAIN},
            "demands": {"d": {"source": "r1", "destination": "r2", "rate": 150}},
            "questions": {
                "flow": {
                    "type": "max_flow",
                    "source": "r1",
                    "destination": "r2",
                    "failures": ["storm", "pair"],
                },
                "time": {
                    "type": "loss_over_time",
                    "demands": "d",
                    "horizon": 0.1,
                    "failures": ["storm", "pair"],
                },
            },
        }
    )


def test_physical_inline_and_held_sets_are_named_by_their_failure_paths() -> None:
    model = physical()
    static, timed = static_studies(model), time_studies(model)
    assert static.keys() == timed.keys() == {"storm", "pair/pb", "pair/rr"}
    storm = [
        cause("cut-a", "down", physical="path-a"),
        cause("storm/modes/[0]/failures/[0]", "down", link="r1-r3"),
    ]
    assert static["storm"][1]["causes"] == timed["storm"][1]["causes"] == storm
    # path-a carries main whole and two of spare's three circuits: spare loses two, main goes down.
    assert static["storm"][1]["down"]["links"] == [{"link": "main"}, {"link": "r1-r3"}]
    assert (
        static["storm"][1]["circuits"]
        == timed["storm"][1]["circuits"]
        == [{"link": {"link": "spare"}, "carrier": "path-a/rail[2]", "down": 2}]
    )
    assert (
        static["pair/pb"][1]["causes"]
        == timed["pair/pb"][1]["causes"]
        == [cause("pair/pb", "down", physical="path-b")]
    )
    assert (
        static["pair/rr"][1]["causes"]
        == timed["pair/rr"][1]["causes"]
        == [cause("pair/rr", "down", link="r3-r2")]
    )


def test_a_drawn_trace_keeps_draw_order_and_the_case_keeps_cause_order() -> None:
    failures = {
        "z": {"links": "C-D"},
        "a": {"links": "B-D"},
        "za": {"modes": [{"weight": 1, "failures": ["z", "a"]}]},
    }
    flow = {
        "type": "max_flow",
        "source": "A",
        "destination": "D",
        "failures": ["za"],
        "iterations": 2,
        "seed": 0,
    }
    model = n.build_model({**diamond_document(failures), "questions": {"flow": flow}})
    document = static_document(model)
    healthy, both = document["answers"][0]["result"]["studies"][0]["cases"]
    assert (healthy["occurrences"], both["occurrences"]) == (0, 2)
    assert both["causes"] == [cause("a", "down", link="B-D"), cause("z", "down", link="C-D")]
    assert both["trace"] == {
        "draw": 0,
        "mode": 0,
        "causes": [cause("z", "down", link="C-D"), cause("a", "down", link="B-D")],
    }


OLD_SPELLINGS = [
    pytest.param({"policy": "cut", "address": {"link": "B-D"}}, id="policy-address"),
    pytest.param({"failure": "cut", "effect": "down", "target": {"link": "B-D"}}, id="target"),
    pytest.param({"failure": "cut", "element": {"link": "B-D"}}, id="no-effect"),
    pytest.param({"failure": "cut", "effect": "cut", "element": {"link": "B-D"}}, id="other-effect"),
    pytest.param({"failure": "cut", "effect": "down", "element": "B-D"}, id="bare-element"),
    pytest.param({"failure": "cut", "effect": "down", "element": {"task": ["x", "links", "B-D"]}}, id="task"),
]


@pytest.mark.parametrize("record", OLD_SPELLINGS)
@pytest.mark.parametrize("kind", ["static", "time"])
def test_the_reader_takes_only_the_cause_record(kind: str, record: dict[str, Any]) -> None:
    model = diamond(GATE, ["cut"])
    document = static_document(model) if kind == "static" else time_document(model)
    study = document["answers"][0]["result"]["studies"][0]
    case = study["cases"][1] if kind == "static" else study["runs"][1]["case"]
    n.build_answers(document)
    case["causes"] = [record]
    with pytest.raises(ValueError, match="/causes/0"):
        n.build_answers(document)


@pytest.mark.parametrize("field", ["down_links", "drop_edges"])
def test_the_reader_takes_only_the_consequence_targets(field: str) -> None:
    document = static_document(diamond(GATE, ["cut"]))
    case = document["answers"][0]["result"]["studies"][0]["cases"][1]
    case[field] = case["down"]["links"]
    with pytest.raises(ValueError, match=field):
        n.build_answers(document)
    del case[field], case["drop"]
    with pytest.raises(ValueError, match="drop"):
        n.build_answers(document)


def test_runs_of_one_case_share_its_causes_and_consequences() -> None:
    from test_time_attach import e1_model

    model = e1_model(drawn=True)
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), healthy_runs(request))
    document = n.project_answers(model, [n.attach(model, request, result)], versions={"netlab-sim": "t"})
    runs = document["answers"][0]["result"]["studies"][0]["runs"]
    assert [run["case"]["count"] for run in runs] == [0, 1, 1]
    assert (
        runs[1]["case"]
        == runs[2]["case"]
        == {
            "down": targets(links=[{"link": "B-D"}]),
            "drop": targets(),
            "circuits": [],
            "causes": [cause("cut-bd", "down", link="B-D")],
            "count": 1,
        }
    )
    n.build_answers(document)
    runs[2]["case"]["down"] = targets()
    with pytest.raises(ValueError, match="share its causes and consequences"):
        n.build_answers(document)


@pytest.mark.parametrize(
    ("run", "change", "message"),
    [
        (0, {"count": 1}, "undrawn control must have zero weight"),
        (1, {"count": 2}, "drawn occurrence counts once"),
        (1, {"chance": 1}, "do not mix exact case chances and draw counts"),
    ],
)
def test_the_reader_checks_a_run_weight_against_its_coordinates(run: int, change: Any, message: str) -> None:
    from test_time_attach import e1_model

    model = e1_model(drawn=True)
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), healthy_runs(request))
    document = n.project_answers(model, [n.attach(model, request, result)], versions={"netlab-sim": "t"})
    case = document["answers"][0]["result"]["studies"][0]["runs"][run]["case"]
    case.pop("count")
    case.update(change)
    with pytest.raises(ValueError, match=message):
        n.build_answers(document)


def test_an_exact_chance_outside_zero_to_one_is_refused() -> None:
    document = time_document(diamond(GATE, ["cut"]))
    healthy, cut = (run["case"] for run in document["answers"][0]["result"]["studies"][0]["runs"])
    healthy["chance"], cut["chance"] = -1, 2
    with pytest.raises(ValueError, match=r"case chance must be in \[0, 1\]"):
        n.build_answers(document)


def test_a_simulator_does_not_send_the_case() -> None:
    model = diamond(GATE, ["cut"])
    request = n.ask(model, "time")
    (study,) = healthy_runs(request)
    run = study.runs[1]
    sent: dict[str, Any] = {
        "context": run.context,
        "run": run.run,
        "loss": run.loss,
        "downtime": run.downtime,
    }
    sent.update(peak=run.peak, convergence=run.convergence, events=run.events)
    case: dict[str, Any] = {"causes": [], "chance": "1"}
    with pytest.raises(TypeError, match="case"):
        sent["case"] = case
        n.TimeRunResult(**sent)
    with pytest.raises(n.Refused, match="case"):
        n.build_results({"time_runs": [{**run.record(), "case": case}]})


OUTAGE = {"cutbd": {"links": "B-D", "effect": "down"}}


def wrapped(record: dict[str, Any]) -> dict[str, Any]:
    return {"cause": record, "interval": ["1/50", "3/50"]}


def outage_document(sent: Any, kind: str = "outage_start") -> dict[str, Any]:
    """An outage of B-D over [0.02, 0.06); `sent` is the event's whole cause, None to leave it out."""
    question = {
        "type": "loss_over_time",
        "demands": "d",
        "horizon": 0.1,
        "outages": [{"failures": "cutbd", "start": 0.02, "end": 0.06}],
    }
    model = n.build_model({**diamond_document(OUTAGE), "questions": {"outage": question}})
    start = kind == "outage_start"
    event: dict[str, Any] = {
        "instant": "1/50" if start else "3/50",
        "position": 1,
        "element": {"link": "B-D"},
        "kind": kind,
        "change": {"down": {"links": ["B-D"] if start else []}},
    }
    if sent is not None:
        event["cause"] = sent
    return time_document(model, "outage", events=[event])


def test_an_outage_event_names_its_cause_with_the_same_record() -> None:
    record = cause("cutbd", "down", link="B-D")
    (run,) = outage_document(wrapped(record))["answers"][0]["result"]["studies"][0]["runs"]
    assert run["case"]["causes"] == [] and run["case"]["down"] == targets()
    assert run["events"][0]["cause"] == {"cause": record, "interval": ["1/50", "3/50"]}
    with pytest.raises(n.Refused, match="events/0/cause/cause/element: required field is missing"):
        outage_document(wrapped({"failure": "cutbd", "effect": "down", "target": {"link": "B-D"}}))
    with pytest.raises(ValueError, match="network element"):
        outage_document(wrapped(cause("cutbd", "down", task=["x", "links", "B-D"])))


def test_the_documented_case_is_what_both_answers_write() -> None:
    page = (Path(__file__).resolve().parents[1] / "docs" / "results.md").read_text(encoding="utf-8")
    examples = [
        json.loads(block) for block in re.findall(r"^```json\n(.*?)^```$", page, re.MULTILINE | re.DOTALL)
    ]
    (documented,) = [example for example in examples if "causes" in example]
    model = diamond({"cut": {"links": "B-D"}}, ["cut"])
    (static,) = static_studies(model).values()
    (timed,) = time_studies(model).values()
    fields = documented.keys()
    assert {key: static[1][key] for key in fields} == {key: timed[1][key] for key in fields} == documented


def test_a_drawn_time_case_counts_its_draws() -> None:
    failures = {
        "z": {"links": "C-D"},
        "a": {"links": "B-D"},
        "za": {"modes": [{"weight": 1, "failures": ["z", "a"]}]},
    }
    time = {
        "type": "loss_over_time",
        "demands": "d",
        "horizon": 0.1,
        "failures": ["za"],
        "iterations": 2,
        "seed": 0,
    }
    model = n.build_model({**diamond_document(failures), "questions": {"time": time}})
    study = time_document(model)["answers"][0]["result"]["studies"][0]
    assert (study["seed"], study["iterations"]) == (0, 2)
    healthy, both = (run["case"] for run in study["runs"])
    assert (healthy["count"], both["count"]) == (0, 2)
    assert both["causes"] == [cause("a", "down", link="B-D"), cause("z", "down", link="C-D")]


def carrier_model(failures: dict[str, Any], questions: dict[str, Any]) -> n.Model:
    """Link `main` rides two circuits on carrier red and one on blue; losing blue alone drops part of it."""
    facts = {"detection_time": 0, "fib_update_time": 0.01, "local_repair": False}
    return n.build_model(
        {
            "units": {"resolution": 1, "time": "s", "precision": 0.001},
            "physical": {
                "west": {},
                "east": {},
                "red": {"ends": ["west", "east"], "length": 10},
                "blue": {"ends": ["west", "east"], "length": 20},
            },
            "network": {
                "nodes": {
                    "A": {"location": "west", **facts},
                    "B": dict(facts),
                    "C": {"location": "east", **facts},
                },
                "links": {
                    "main": {"ends": ["A", "C"], "capacity": 9, "via": {"red": 2, "blue": 1}},
                    "ab": {"ends": ["A", "B"], "capacity": 5},
                    "bc": {"ends": ["B", "C"], "capacity": 5},
                },
            },
            "domains": {"net": DOMAIN},
            "demands": {"d": {"source": "A", "destination": "C", "rate": 3}},
            "failures": {
                "gray": {"physical": "blue", "effect": "drop"},
                "blackout": {"links": "main"},
                **failures,
            },
            "questions": questions,
        }
    )


GRAY = cause("gray", "drop", physical="blue")


def outage_at_zero(mask: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """`gray` picked under the fixed outage `redcut` over the whole run, and the static case of both."""
    failures = {"redcut": mask, "pair": {"modes": [{"weight": 1, "failures": ["redcut", "gray"]}]}}
    time = {
        "type": "loss_over_time",
        "demands": "d",
        "horizon": 1,
        "failures": ["gray"],
        "outages": [{"failures": "redcut", "start": 0, "end": 1}],
    }
    pair = {"type": "max_flow", "source": "A", "destination": "C", "failures": ["pair"]}
    model = carrier_model(failures, {"time": time, "flow": pair})
    control, picked = (
        run["case"] for run in time_document(model)["answers"][0]["result"]["studies"][0]["runs"]
    )
    (static,) = static_studies(model).values()
    return control, picked, static[1]


SOURCE = ("down", "drop", "circuits", "causes")


def test_a_fixed_outage_at_zero_is_part_of_the_source_case_that_masks_a_drop() -> None:
    redcut = cause("redcut", "down", link="main")
    control, picked, static = outage_at_zero({"links": "main"})
    down = targets(links=[{"link": "main"}])
    assert control == {"down": down, "drop": targets(), "circuits": [], "causes": [redcut], "chance": 0}
    assert picked == {"down": down, "drop": targets(), "circuits": [], "causes": [GRAY, redcut], "chance": 1}
    assert {key: static[key] for key in SOURCE} == {key: picked[key] for key in SOURCE}


def test_a_drop_on_the_last_live_circuit_drops_the_link_in_both_answers() -> None:
    redcut = cause("redcut", "down", physical="red")
    control, picked, static = outage_at_zero({"physical": "red"})
    red = [{"link": {"link": "main"}, "carrier": "red", "down": 2}]
    assert control == {"down": targets(), "drop": targets(), "circuits": red, "causes": [redcut], "chance": 0}
    assert picked == {
        "down": targets(),
        "drop": targets(links=[{"link": "main"}]),
        "circuits": red,
        "causes": [GRAY, redcut],
        "chance": 1,
    }
    assert {key: static[key] for key in SOURCE} == {key: picked[key] for key in SOURCE}


def test_the_planned_run_takes_its_source_case_by_keyword() -> None:
    (planned,) = n.ask(diamond(GATE, ["cut"]), "time").studies
    timed = planned.time_runs[1]
    with pytest.raises(TypeError, match="source"):
        n.TimedRun(timed.case, timed.initial, Fraction(1))  # pyright: ignore[reportCallIssue]
    assert n.TimedRun(timed.case, timed.initial, Fraction(1), source=timed.source).chance == 1


def test_a_drop_masked_inside_the_case_publishes_equal_causes_in_both_answers() -> None:
    both = {"modes": [{"weight": 1, "failures": ["gray", "blackout"]}]}
    questions = {
        "flow": {"type": "max_flow", "source": "A", "destination": "C", "failures": ["both"]},
        "time": {"type": "loss_over_time", "demands": "d", "horizon": 1, "failures": ["both"]},
    }
    model = carrier_model({"both": both}, questions)
    (static,) = static_studies(model).values()
    (timed,) = time_studies(model).values()
    expected = {
        "down": targets(links=[{"link": "main"}]),
        "drop": targets(),
        "circuits": [],
        "causes": [cause("blackout", "down", link="main"), GRAY],
    }
    assert {key: static[1][key] for key in expected} == {key: timed[1][key] for key in expected} == expected


def test_a_repeated_pick_is_one_published_cause_and_stays_in_the_plan() -> None:
    failures = {"cut": {"links": "B-D"}, "twice": {"modes": [{"weight": 1, "failures": ["cut", "cut"]}]}}
    model = diamond(failures, ["twice"])
    (static,) = static_studies(model).values()
    (timed,) = time_studies(model).values()
    assert static[1]["causes"] == timed[1]["causes"] == [cause("cut", "down", link="B-D")]
    (planned,) = n.ask(model, "time").studies
    assert len(planned.time_runs[1].initial.causes) == 2
    flow = {
        "type": "max_flow",
        "source": "A",
        "destination": "D",
        "failures": ["twice"],
        "iterations": 1,
        "seed": 0,
    }
    drawn = n.build_model({**diamond_document(failures), "questions": {"flow": flow}})
    _, case = static_document(drawn)["answers"][0]["result"]["studies"][0]["cases"]
    assert case["causes"] == [cause("cut", "down", link="B-D")]
    assert case["trace"]["causes"] == [cause("cut", "down", link="B-D")] * 2


HALF: dict[str, Any] = {
    "cut": {"links": "B-D"},
    "half": {"modes": [{"weight": 1, "failures": ["cut"]}, {"weight": 1, "failures": []}]},
}


@pytest.mark.parametrize(
    ("failures", "study"), [(GATE, "cut"), (HALF, "half")], ids=["chance-1", "chance-1/2"]
)
def test_an_occurrence_needs_a_drawn_study(failures: dict[str, Any], study: str) -> None:
    document = time_document(diamond(failures, [study]))
    run = document["answers"][0]["result"]["studies"][0]["runs"][1]
    assert "chance" in run["case"]
    n.build_answers(document)
    run["context"]["occurrence"] = 0
    with pytest.raises(
        ValueError, match=r"runs/1/context/occurrence: an occurrence belongs to a drawn study"
    ):
        n.build_answers(document)


def test_a_counted_occurrence_is_read() -> None:
    from test_time_attach import e1_model

    model = e1_model(drawn=True)
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), healthy_runs(request))
    document = n.project_answers(model, [n.attach(model, request, result)], versions={"netlab-sim": "t"})
    runs = document["answers"][0]["result"]["studies"][0]["runs"]
    assert [(run["context"].get("occurrence"), run["case"]["count"]) for run in runs] == [
        (None, 0),
        (0, 1),
        (1, 1),
    ]
    n.build_answers(document)


@pytest.mark.parametrize(
    ("sent", "message"),
    [
        pytest.param("cutbd", "cause: expected object", id="string"),
        pytest.param(None, "cause: required field is missing", id="omitted"),
        pytest.param(
            cause("cutbd", "down", link="B-D"), "cause/cause: required field is missing", id="bare-record"
        ),
        pytest.param(
            {"cause": cause("cutbd", "down", link="B-D")},
            "cause/interval: required field is missing",
            id="no-interval",
        ),
        pytest.param(
            {"interval": ["1/50", "3/50"]}, "cause/cause: required field is missing", id="interval-only"
        ),
    ],
)
@pytest.mark.parametrize("kind", ["outage_start", "outage_end"])
def test_an_outage_event_needs_its_wrapped_cause(kind: str, sent: Any, message: str) -> None:
    record = cause("cutbd", "down", link="B-D")
    valid = outage_document(wrapped(record), kind)
    event = valid["answers"][0]["result"]["studies"][0]["runs"][0]["events"][0]
    if sent is None:
        del event["cause"]
    else:
        event["cause"] = sent
    with pytest.raises(ValueError, match=f"events/0/{message}"):
        n.build_answers(valid)
    with pytest.raises(ValueError, match=f"events/0/{message}"):
        outage_document(sent, kind)


def failing(**question: Any) -> tuple[n.Model, dict[str, Any], dict[str, Any]]:
    """A document with a run in which the link B-D fails. The failure set of its case has the same name."""
    source = diamond_document({"B-D": {"links": "B-D"}})
    source["network"]["links"]["B-D"] |= {"time_to_failure": {"mean": 1}, "time_to_repair": {"mean": 1}}
    asked = {"type": "loss_over_time", "demands": "d", "horizon": 0.1, "failures": "B-D"}
    asked = {name: value for name, value in (asked | question).items() if value is not None}
    model = n.build_model({**source, "questions": {"q": asked}})
    document = time_document(model, "q")
    return model, document, document["answers"][0]["result"]["studies"][0]["runs"][-1]


def failure_event(cause: Any, kind: str = "failed", instant: Any = 0) -> dict[str, Any]:
    return {
        "instant": instant,
        "position": 1,
        "element": {"link": "B-D"},
        "kind": kind,
        "cause": cause,
        "change": {"down": targets(links=[{"link": "B-D"}] if kind == "failed" else [])},
    }


OF_CASE = {"kind": "case", "failure": "B-D"}
RANDOM: dict[str, Any] = {"random_failures": {"links": "B-D"}, "iterations": 1, "seed": 1}


def test_a_failure_event_says_what_caused_it() -> None:
    model, document, run = failing(**RANDOM)
    # The failure set and the link have one name, and the events still tell the case from the process.
    run["events"] = [
        failure_event(OF_CASE),
        failure_event({"kind": "process"}, instant="1/50"),
        failure_event({"kind": "process"}, "repaired", "1/20"),
    ]
    assert n.build_answers(document) == n.build_answers(document, model=model) == document


@pytest.mark.parametrize(
    ("event", "message"),
    [
        (failure_event("B-D"), "events/0/cause: expected object"),
        (failure_event({"kind": "case"}), "events/0/cause/failure: required field is missing"),
        (failure_event({"kind": "process", "failure": "B-D"}), "events/0/cause/kind: expected one of"),
        (failure_event({"kind": "case", "failure": "other"}), "the case of this run has no such failure"),
        (failure_event(OF_CASE, instant="1/50"), "a failure of the case begins at 0 and is not repaired"),
        (failure_event(OF_CASE, "repaired"), "a failure of the case begins at 0 and is not repaired"),
    ],
)
def test_a_wrong_cause_of_a_failure_is_refused_without_the_model(event: dict[str, Any], message: str) -> None:
    _, document, run = failing()
    run["events"] = [event]
    with pytest.raises(ValueError, match=message):
        n.build_answers(document)


@pytest.mark.parametrize("cause", [{"kind": "process"}, {"kind": "value", "failure": "B-D"}])
def test_a_question_has_what_makes_an_element_fail(cause: dict[str, str]) -> None:
    model, document, run = failing()
    run["events"] = [failure_event(cause)]
    n.build_answers(document)
    with pytest.raises(ValueError, match="events/0/cause: nothing in this run makes the element fail"):
        n.build_answers(document, model=model)


def test_no_random_process_acts_in_the_control_run() -> None:
    _, document, _ = failing(**RANDOM)
    control = document["answers"][0]["result"]["studies"][0]["runs"][0]
    assert control["context"]["control"] is True
    control["events"] = [failure_event({"kind": "process"}, instant="1/50")]
    with pytest.raises(ValueError, match="events/0/cause: no random process acts in the control run"):
        n.build_answers(document)


def test_an_outage_at_zero_is_not_a_failure_of_the_case() -> None:
    outage = {"failures": "B-D", "start": 0, "end": 0.05}
    model, document, run = failing(outages=[outage], failures=None)
    assert [cause["failure"] for cause in run["case"]["causes"]] == ["B-D"]
    run["events"] = [failure_event(OF_CASE)]
    with pytest.raises(ValueError, match="events/0/cause: nothing in this run makes the element fail"):
        n.build_answers(document, model=model)

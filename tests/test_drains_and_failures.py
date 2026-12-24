"""Failure and maintenance operands for placement and capacity requests."""

from dataclasses import replace
from fractions import Fraction
from inspect import Parameter, signature
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from _answer_inputs import zero_deliveries
from _case_labels import case_labels, trace_labels

import netlab_model as n
from netlab_model._maintenance import BASE, plan_states
from netlab_model._placement import case_capacities

_DOC = Path(__file__).parents[1] / "docs" / "language.md"


def _example(name: str) -> dict[str, Any]:
    text = _DOC.read_text().split(f"# {name}.yaml\n", 1)[1].split("\n```", 1)[0]
    return yaml.safe_load(text)  # pyright: ignore[reportUnknownMemberType]


def _doors(doc: dict[str, Any], tmp_path: Path) -> tuple[n.Model, n.Model]:
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")  # pyright: ignore[reportUnknownMemberType]
    a, b = n.read_model(path), n.build_model(doc)
    assert a == b
    return a, b


def _both_refuse(
    doc: dict[str, Any],
    tmp_path: Path,
    rule: str,
    message: str,
    *,
    question: str = "fit",
    elements: tuple[str, ...] | None = None,
    key_path: tuple[str, ...] | None = None,
) -> None:
    path = tmp_path / "refused.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")  # pyright: ignore[reportUnknownMemberType]
    found: list[tuple[tuple[str, str, tuple[str, ...]], ...]] = []
    for build in (lambda: n.read_model(path), lambda: n.build_model(doc)):
        with pytest.raises(n.Refused) as refused:
            n.ask(build(), question)
        if key_path is not None:
            assert tuple(place.key_path for place in refused.value.refusals[0].places) == (key_path,)
        found.append(tuple((e.rule, e.message, e.elements) for e in refused.value.refusals))
    assert found[0] == found[1]
    assert len(found[0]) == 1
    assert found[0][0][:2] == (rule, message)
    if elements is not None:
        assert found[0][0][2] == elements


def _amount(model: n.Model, request: n.Request, amount: int) -> None:
    assert request.demands.rate.decode([0]) == [amount]
    assert model.nodes.address(request.demands.source.targets_at(0)) == ["a"]
    assert model.nodes.address(request.demands.destination.targets_at(0)) == ["c"]


def test_effect_separates_routing_and_delivery_masks(tmp_path: Path) -> None:
    for model in _doors(_example("effect"), tmp_path):
        request = n.ask(model, "fit")
        _amount(model, request, 10)
        assert tuple(s.tasks for s in request.states) == ((),)
        cut, gray, reverse = request.studies
        assert [(s.name, s.state, s.cases.chances) for s in request.studies] == [
            ("cut", 0, (0, 1)),
            ("gray", 0, (0, 1)),
            ("gray-back", 0, (0, 1)),
        ]
        wire = int(model.links.rows(("ac",))[0])
        c = int(model.nodes.rows(("c",))[0])
        assert [s.cases.links.targets_at(1).tolist() for s in request.studies] == [[wire], [], []]
        assert [s.cases.drop_links.targets_at(1).tolist() for s in request.studies] == [[], [wire], []]
        assert cut.cases.drop_edges == gray.cases.drop_edges == ((), ())
        assert reverse.cases.drop_edges == ((), ((wire, c),))
        # Expected order is (delivered, lost_path, lost_capacity, excused).
        # cut (10, 0, 0, 0), gray (0, 6, 4, 0), gray-back (6, 0, 4, 0).


def test_mode_effect_precedence_and_down_wins(tmp_path: Path) -> None:
    doc = _example("effect")
    doc["failures"] = {
        "named-down": {"links": "ab", "effect": "down"},
        "named-default": {"links": "bc"},
        "p": {
            "modes": [
                {
                    "weight": 1,
                    "effect": "drop",
                    "failures": [
                        "named-down",
                        "named-default",
                        {"links": "ab"},
                        {"links": "ac", "from": "a"},
                        {"links": "ac", "from": "a", "effect": "down"},
                        {"links": "ac", "from": "c"},
                    ],
                }
            ]
        },
    }
    doc["questions"]["fit"]["failures"] = ["p"]
    for model in _doors(doc, tmp_path):
        (study,) = n.ask(model, "fit").studies
        cases = study.cases
        assert model.links.address(cases.links.targets_at(1)) == ["ab"]
        assert model.links.address(cases.drop_links.targets_at(1)) == ["bc"]
        assert cases.edges == ((), ((1, 0),))
        assert cases.drop_edges == ((), ((1, 2),))
        assert cases.chances == (0, 1)
        assert case_labels(model, cases)[1] == (
            ("named-default", "bc"),
            ("named-down", "ab"),
            ("p/modes/[0]/failures/[2]", "ab"),
            ("p/modes/[0]/failures/[3]", "ac (a, c) from a"),
            ("p/modes/[0]/failures/[4]", "ac (a, c) from a"),
            ("p/modes/[0]/failures/[5]", "ac (a, c) from c"),
        )


@pytest.mark.parametrize("role", ["source", "destination"])
def test_a_drop_or_hard_drain_does_not_remove_the_demand_offer(tmp_path: Path, role: str) -> None:
    doc = _example("effect")
    del doc["network"]["links"]["ab"], doc["network"]["links"]["bc"]
    doc["demands"]["d"]["rate"] = 6
    end = "a" if role == "source" else "c"
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {"work": {"select": {"nodes": end}, "phases": [{"drain": "hard"}]}}
    doc["failures"] = {"down": {"nodes": end}, "drop": {"nodes": end, "effect": "drop"}}
    doc["questions"]["fit"]["failures"] = ["down", "drop"]
    doc["questions"]["fit"]["maintenance"] = ["work"]
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        _amount(model, request, 6)
        row = 0 if role == "source" else 2
        assert [s.exclude.nodes for s in request.states] == [(), (row,)]
        assert [(s.state, s.name) for s in request.studies] == [
            (0, "down"),
            (0, "drop"),
            (1, "down"),
            (1, "drop"),
        ]
        assert [s.cases.nodes.targets_at(1).tolist() for s in request.studies] == [[row], [], [row], []]
        assert [s.cases.drop_nodes.targets_at(1).tolist() for s in request.studies] == [[], [row], [], [row]]
        # Down excuses 6. Drop and the hard-only base excuse 0 and lose 6 to path.


@pytest.mark.parametrize("policy", [{"metric": 1000}, "last_resort", "exclude"])
def test_three_drain_realizations(tmp_path: Path, policy: dict[str, int] | str) -> None:
    doc = _example("drain")
    if policy == "exclude":
        doc["maintenance"]["upgrade"]["phases"] = [{"drain": "hard"}]
        doc["domains"]["net"]["drain"] = {"hard": policy}
    else:
        doc["domains"]["net"]["drain"] = {"soft": policy}
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        assert len(request.states) == 8
        state = request.states[-1]
        assert state.tasks == (
            ("upgrade", "nodes", "A"),
            ("upgrade", "nodes", "B"),
            ("upgrade", "nodes", "C"),
        )
        assert [s.state for s in request.studies] == list(range(8))
        if policy == "exclude":
            assert state.exclude == n.ActionTargets(nodes=(0, 1, 2))
            assert not state.metric and state.last_resort == n.ActionTargets()
            assert state.prefix_metric == ()
            # No path remains, so none of the 8 units arrive.
        elif policy == "last_resort":
            assert not state.exclude.nodes and not state.metric
            assert state.last_resort == n.ActionTargets(
                nodes=(0, 1, 2), links=(1,), edges=((0, 0), (2, 2), (3, 0), (4, 1))
            )
            assert state.prefix_metric == ()
            # The ordinary cost 15 wins among last-resort paths (8 on sb, bc, ct).
        else:
            assert state.exclude == state.last_resort == n.ActionTargets()
            assert state.metric == (
                (0, 0, 1010),
                (1, 1, 1005),
                (1, 2, 1005),
                (2, 2, 1005),
                (3, 0, 1010),
                (4, 1, 1005),
            )
            assert state.prefix_metric == ((0, 1000), (1, 1000), (2, 1000))
            # 1020 beats 2015 (8 on sa, at). No metric changes from the healthy routers.


@pytest.mark.parametrize("policy", [{"metric": 10}, "last_resort"])
@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize(
    ("routing", "mesh"),
    [
        ("shortest_paths", None),
        ("wcmp_controller", None),
        ("centralized_te", None),
        ("centralized_te", "te"),
        ("distributed_te", "te"),
        ("pinned", None),
    ],
)
def test_soft_node_at_a_destination(
    pooled: bool, policy: dict[str, int] | str, routing: str, mesh: str | None
) -> None:
    doc = _example("effect")
    del doc["network"]["links"]["bc"]
    for link in doc["network"]["links"].values():
        link.update(metric=3, capacity=10)
    domain = doc["domains"]["net"]
    domain["drain"] = {"soft": policy}
    if mesh is None:
        forwarding: dict[str, Any] = {"routing": routing}
        domain["forwarding"] = forwarding
        if routing == "wcmp_controller":
            forwarding.update(igp_domain={"nodes": "a"}, bgp_edge={"nodes": ["b", "c"]})
        elif routing == "pinned":
            routes = {"ab": {"nodes": ["a", "b"]}}
            if pooled:
                routes["ac"] = {"nodes": ["a", "c"]}
            forwarding["routes"] = routes
    else:
        domain["meshes"] = {mesh: {"demands": "d", "count": 1, "routing": routing}}
    doc["maintenance"] = {"work": {"select": {"nodes": "b"}, "phases": [{"drain": "soft"}]}}
    doc["demands"]["d"]["destination"] = "b"
    if pooled:
        doc["demands"]["d"].update(destination=["b", "c"], mode="combine")
    doc["questions"]["fit"] = {"type": "placement", "demands": "d", "maintenance": ["work"], "scale": 1}
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    carrier = request.forwarding_models[request.demands.forwarding[0]]
    assert (carrier.routing, carrier.mesh) == (routing, mesh)
    assert request.network.metric.from_a.decode([0, 1]) == [3, 3]
    assert request.network.metric.from_b.decode([0, 1]) == [3, 3]
    assert request.demands.rate.decode([0]) == [10]
    assert model.nodes.address(request.demands.destination.targets_at(0)) == (["b", "c"] if pooled else ["b"])
    base, state = request.states
    assert base == BASE
    assert state.soft == n.ActionTargets(nodes=(1,)) and state.exclude == n.ActionTargets()
    if policy == "last_resort":
        assert state.last_resort == n.ActionTargets(nodes=(1,), edges=((0, 1),))
        assert state.metric == state.prefix_metric == ()
    else:
        assert state.metric == ((0, 1, 13),) and state.last_resort == n.ActionTargets()
        assert state.prefix_metric == ((1, 10),)


@pytest.mark.parametrize("policy", [{"metric": 1000}, "last_resort"])
@pytest.mark.parametrize(("links", "edges"), [("sa", ((3, 0),)), (["at", "sa"], ((0, 0), (3, 0)))])
def test_explicit_link_drains_do_not_change_node_addresses(
    policy: dict[str, int] | str, links: str | list[str], edges: tuple[tuple[int, int], ...]
) -> None:
    doc = _example("drain")
    doc["domains"]["net"]["drain"] = {"soft": policy}
    upgrade = doc["maintenance"]["upgrade"]
    upgrade["select"] = {"nodes": "A"}
    node = n.ask(n.build_model(doc), "fit").states[-1]
    upgrade["select"] = {"links": links, "from": "A"}
    directed = n.ask(n.build_model(doc), "fit").states[-1]
    if policy == "last_resort":
        assert directed.last_resort == n.ActionTargets(edges=edges)
        assert node.last_resort == n.ActionTargets(nodes=(0,), edges=((0, 0), (3, 0)))
    else:
        assert directed.metric == tuple((wire, sender, 1010) for wire, sender in edges)
        assert node.metric == ((0, 0, 1010), (3, 0, 1010))
        assert node.prefix_metric == ((0, 1000),)
    assert directed.prefix_metric == ()


@pytest.mark.parametrize("metric", [0, 10])
def test_repeated_node_drain_only_raises_its_prefix_once(metric: int) -> None:
    doc = _example("drain")
    doc["domains"]["net"]["drain"]["soft"]["metric"] = metric
    doc["maintenance"] = {
        name: {"select": {"nodes": "A"}, "phases": [{"drain": "soft"}]} for name in ("first", "second")
    }
    doc["questions"]["fit"]["maintenance"] = ["first", "second"]
    state = n.ask(n.build_model(doc), "fit").states[-1]
    assert state.metric == ((0, 0, 10 + metric), (3, 0, 10 + metric))
    assert state.prefix_metric == ((0, metric),)
    doc["maintenance"]["second"]["phases"] = [{"drain": "hard"}]
    state = n.ask(n.build_model(doc), "fit").states[-1]
    assert state.exclude == n.ActionTargets(nodes=(0,)) and state.soft == n.ActionTargets()
    assert state.metric == state.prefix_metric == ()


def test_plan_limits_and_work_with_draws_and_stored_models(tmp_path: Path) -> None:
    doc = _example("maintenance")
    question = doc["questions"]["plan-worst"]
    doc["failures"] = {"picked": {"links": "ab", "effect": "drop"}}
    question.update(failures=["picked"], iterations=2, seed=3)
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "plan-worst")
        expected = [(), ("B",), ("C",), ("E",), ("B", "E"), ("C", "E")]
        assert [tuple(t[2] for t in s.tasks) for s in request.states] == expected
        assert [model.nodes.address(s.exclude.nodes) for s in request.states] == [list(t) for t in expected]
        assert [s.state for s in request.studies] == list(range(6))
        assert all(s.cases.occurrences == (0, 2) for s in request.studies)
        assert all(
            trace_labels(request.model, s.cases) == (None, (0, 0, (("picked", "ab"),)))
            for s in request.studies
        )
        stored = tmp_path / "plan.nm"
        n.save_model(model, stored)
        assert n.ask(n.load_model(stored), "plan-worst").states == request.states
        assert [tuple(t[2] for t in s.tasks) for s in n.ask(model, "each-task").states] == expected[1:4]
    del doc["domains"]["west"]["max_unavailable"]
    assert [tuple(t[2] for t in s.tasks) for s in n.ask(n.build_model(doc), "plan-worst").states] == [
        (),
        ("B",),
        ("C",),
        ("E",),
        ("B", "C"),
        ("B", "E"),
        ("C", "E"),
        ("B", "C", "E"),
    ]


def test_refuse_an_unbounded_plan(tmp_path: Path) -> None:
    doc = _example("maintenance")
    del doc["domains"]["west"]["max_unavailable"]
    doc["network"]["nodes"].update({f"N{i}": {"attrs": {"site": "same"}} for i in range(20)})
    doc["maintenance"]["upgrade"]["select"]["nodes"] = [f"N{i}" for i in range(20)]
    _both_refuse(
        doc,
        tmp_path,
        "not-implemented",
        "Question 'plan-worst' takes more than one million maintenance states. "
        "Write a lower max_unavailable on a domain or select each task alone with {plan: {any: 1}}",
        question="plan-worst",
    )
    doc["domains"]["same"] = {"nodes": [f"N{i}" for i in range(20)], "max_unavailable": {"nodes": 1}}
    assert len(n.ask(n.build_model(doc), "plan-worst").states) == 21


def test_two_tasks_one_direction_and_hard_wins(tmp_path: Path) -> None:
    doc = _example("effect")
    doc["network"]["links"]["ac"]["metric"] = 3
    doc["domains"]["net"]["drain"] = {"soft": {"metric": 10}, "hard": "exclude"}
    doc["maintenance"] = {
        name: {"select": {"links": "ac", "from": "a"}, "phases": [{"drain": "soft"}]}
        for name in ("two", "one")
    }
    doc["questions"]["fit"].update(maintenance=["two", "one"])
    for model in _doors(doc, tmp_path):
        state = n.ask(model, "fit").states[-1]
        assert state.tasks == (
            ("one", "links", {"link": "ac", "from": "a"}),
            ("two", "links", {"link": "ac", "from": "a"}),
        )
        assert state.metric == ((1, 0, 13),)
        assert state.soft.edges == ((1, 0),)
    doc["maintenance"]["two"]["phases"] = [{"drain": "hard"}]
    state = n.ask(n.build_model(doc), "fit").states[-1]
    assert state.exclude.edges == ((1, 0),)
    assert not state.metric and not state.soft.edges
    doc["maintenance"]["two"].update(select={"nodes": "a"}, phases=[{"drain": "soft"}])
    state = n.ask(n.build_model(doc), "fit").states[-1]
    assert state.metric == ((0, 0, 11), (1, 0, 23))


def test_partial_circuit_drop_refused_while_down_reduces_capacity(tmp_path: Path) -> None:
    doc = _example("effect")
    for node, place in (("a", "A"), ("c", "C")):
        doc["network"]["nodes"][node]["location"] = place
    doc["physical"] = {"A": {}, "C": {}, "P": {"ends": ["A", "C"]}, "Q": {"ends": ["A", "C"]}}
    doc["network"]["links"]["ac"].update(capacity=75, via={"P": 2, "Q": 1})
    failures: dict[str, dict[str, Any]] = {"cut": {"physical": "P", "effect": "drop"}}
    doc["failures"] = failures
    doc["questions"]["fit"]["failures"] = ["cut"]
    _both_refuse(
        doc,
        tmp_path,
        "not-implemented",
        "Dropping P would drop only some circuits of ac (a, c); this release has no partial loss. "
        "Write the circuits as member links of ac, or effect: down if routing sees the loss",
        elements=("cut", "P", "ac (a, c)"),
        key_path=("failures", "cut"),
    )
    failures["cut"]["effect"] = "down"
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        circuits = request.studies[0].cases.circuits
        assert circuits == ((), ((1, 2, 2),))
        assert case_capacities(request.model, request.network, circuits[1]) == {1: (25, 25)}
    failures["both"] = {"modes": [{"weight": 1, "failures": [{"physical": "P", "effect": "drop"}, "cut"]}]}
    doc["questions"]["fit"]["failures"] = ["both"]
    request = n.ask(n.build_model(doc), "fit")
    assert request.studies[0].cases.circuits == ((), ((1, 2, 2),))
    assert request.studies[0].cases.drop_links.targets.size == 0
    failures["both"] = {"modes": [{"weight": 1, "failures": [{"physical": "Q", "effect": "drop"}, "cut"]}]}
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        (study,) = request.studies
        assert study.cases.links.targets.size == 0
        assert study.cases.drop_links.targets_at(1).tolist() == [1]
        assert study.cases.circuits == ((), ((1, 2, 2),))
        assert case_capacities(request.model, request.network, study.cases.circuits[1]) == {1: (25, 25)}
    doc["questions"]["fit"]["failures"] = ["cut"]
    failures["cut"] = {"physical": ["P", "Q"], "any": "all", "effect": "drop"}
    request = n.ask(n.build_model(doc), "fit")
    assert request.studies[0].cases.drop_links.targets_at(1).tolist() == [1]


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ("choice", "failures 'cut': undeclared field 'choice'"),
        ("active_only", "failures 'cut': undeclared field 'active_only'"),
        ("disabled", "node 'a': undeclared field 'disabled'"),
        ("failure_trace", "question 'fit': undeclared field 'failure_trace'"),
        ("silent", "failures 'cut': undeclared field 'silent'"),
        ("attrs", "failures 'cut': undeclared field 'modes.attrs'"),
    ],
)
def test_other_failure_forms_are_ordinary_refusals(tmp_path: Path, form: str, message: str) -> None:
    doc = _example("effect")
    assert n.ask(n.build_model(doc), "fit").studies[0].cases.chances == (0, 1)
    if form == "attrs":
        doc["failures"]["cut"] = {"modes": [{"weight": 1, "attrs": {}, "failures": [{"links": "ac"}]}]}
    elif form == "disabled":
        doc["network"]["nodes"]["a"][form] = True
    else:
        entry = doc["questions"]["fit"] if form == "failure_trace" else doc["failures"]["cut"]
        entry[form] = True
    _both_refuse(doc, tmp_path, "unknown-key", message)


def test_max_flow_uses_the_same_maintenance_actions(tmp_path: Path) -> None:
    doc = _example("effect")
    doc["network"]["links"]["ac"]["metric"] = {"a": 7, "c": 2}
    doc["domains"]["net"]["drain"] = {"soft": {"metric": 10}}
    doc["maintenance"] = {"work": {"select": {"links": "ac", "from": "a"}, "phases": [{"drain": "soft"}]}}
    doc["questions"]["fit"] = {"type": "max_flow", "source": "a", "destination": "c", "maintenance": ["work"]}
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        assert request.network.metric.from_a.decode([1]) == [7]
        assert request.network.metric.from_b.decode([1]) == [2]
        assert [state.metric for state in request.states] == [(), ((1, 0, 17),)]
        assert [study.state for study in request.studies] == [0, 1]


def test_metric_overflow_and_no_drain_policy(tmp_path: Path) -> None:
    doc = _example("effect")
    doc["network"]["links"]["ac"]["metric"] = 2**62 - 2
    doc["domains"]["net"]["drain"] = {"soft": {"metric": 1}}
    doc["maintenance"] = {"work": {"select": {"links": "ac", "from": "a"}, "phases": [{"drain": "soft"}]}}
    doc["questions"]["fit"]["maintenance"] = ["work"]
    assert n.ask(n.build_model(doc), "fit").states[-1].metric == ((1, 0, 2**62 - 1),)
    doc["domains"]["net"]["drain"]["soft"]["metric"] = 2
    _both_refuse(
        doc,
        tmp_path,
        "engine-refused",
        f"metrics: ac (a, c) from a has metric {2**62} after drains ac (a, c) from a; "
        "write a metric below 2**62",
    )
    del doc["domains"]["net"]["drain"]
    _both_refuse(
        doc,
        tmp_path,
        "no-drain-policy",
        "Cannot drain 'ac (a, c) from a': domains ('net',) must agree on drain.soft. "
        "Write the domain's drain.soft policy",
    )


def test_node_and_whole_link_metric_drains_stack(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"X": {}, "Y": {}},
            "links": {"xy": {"ends": ["X", "Y"], "capacity": 10, "metric": 3}},
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths"},
                "drain": {"soft": {"metric": 10}},
            },
        },
        "maintenance": {
            "node": {"select": {"nodes": "X"}, "phases": [{"drain": "soft"}]},
            "wire": {"select": {"links": "xy"}, "phases": [{"drain": "soft"}]},
        },
        "demands": {"d": {"source": "Y", "destination": "X", "rate": 10}},
        "questions": {"fit": {"type": "placement", "demands": "d", "maintenance": ["node", "wire"]}},
    }
    for model in _doors(doc, tmp_path):
        states = n.ask(model, "fit").states
        assert [state.metric for state in states] == [
            (),
            ((0, 0, 13),),
            ((0, 0, 13), (0, 1, 13)),
            ((0, 0, 23), (0, 1, 13)),
        ]
        assert [state.prefix_metric for state in states] == [(), ((0, 10),), (), ((0, 10),)]


@pytest.mark.parametrize("metric", [2**62 - 1, 2**62])
def test_prefix_metric_bounds(tmp_path: Path, metric: int) -> None:
    doc = _example("effect")
    doc["network"]["nodes"]["X"] = {}
    doc["domains"]["net"]["drain"] = {"soft": {"metric": metric}}
    doc["maintenance"] = {"work": {"select": {"nodes": "X"}, "phases": [{"drain": "soft"}]}}
    doc["questions"]["fit"]["maintenance"] = ["work"]
    if metric < 2**62:
        for model in _doors(doc, tmp_path):
            state = n.ask(model, "fit").states[-1]
            assert state.metric == () and state.prefix_metric == ((0, 2**62 - 1),)
    else:
        _both_refuse(
            doc,
            tmp_path,
            "engine-refused",
            f"metrics: X has prefix metric {2**62} after drain; write a metric below 2**62",
            elements=("X",),
            key_path=("network", "nodes", "X"),
        )


def test_holder_and_domain_include_their_contents_but_keep_the_task_identity(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"rack": {"nodes": {"a": {}, "b": {}}}, "T": {}},
            "links": {"at": {"ends": ["rack/a", "T"], "capacity": 10}},
        },
        "domains": {
            "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}, "drain": {"hard": "exclude"}},
            "sub": {"nodes": ["rack/a", "rack/b"], "links": "at"},
        },
        "maintenance": {
            "rack-work": {"select": {"nodes": "rack"}, "phases": [{"drain": "hard"}]},
            "domain-work": {"select": {"domains": "sub"}, "phases": [{"drain": "hard"}]},
        },
        "demands": {"d": {"source": "rack/a", "destination": "T", "rate": 6}},
        "questions": {
            "fit": {"type": "placement", "demands": "d", "maintenance": ["rack-work", "domain-work"]}
        },
    }
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        a, b = map(int, model.nodes.rows(("rack/a", "rack/b")))
        assert [state.tasks for state in request.states] == [
            (),
            (("domain-work", "domains", "sub"),),
            (("rack-work", "nodes", "rack"),),
            (("domain-work", "domains", "sub"), ("rack-work", "nodes", "rack")),
        ]
        assert [state.exclude.nodes for state in request.states] == [(), (a, b), (a, b), (a, b)]
        assert [state.exclude.links for state in request.states] == [(), (0,), (), (0,)]


def test_a_named_wire_and_sender_remain_distinct_task_identity(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"a": {}, "b": {}, "c": {}},
            "links": {"up": {"ends": ["a", ["b", "c"]], "capacity": 10}},
        },
        "domains": {
            "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}, "drain": {"hard": "exclude"}}
        },
        "maintenance": {
            "work": {
                "select": {"links": {"link": "up", "from": "a", "to": "c"}, "from": "a"},
                "phases": [{"drain": "hard"}],
            }
        },
        "demands": {"d": {"source": "a", "destination": "c", "rate": 6}},
        "questions": {"fit": {"type": "placement", "demands": "d", "maintenance": ["work"]}},
    }
    for model in _doors(doc, tmp_path):
        state = n.ask(model, "fit").states[-1]
        assert state.tasks == (("work", "links", {"link": "up", "from": "a", "to": "c"}),)
        assert state.exclude.edges == ((1, 0),)
    del doc["maintenance"]["work"]["select"]["from"]
    whole = n.ask(n.build_model(doc), "fit").states[-1]
    assert whole.tasks == (("work", "links", {"link": "up", "ends": ("a", "c")}),)
    assert whole.exclude.links == (1,)


def test_a_failed_place_applies_its_effect_to_nodes_standing_at_it(tmp_path: Path) -> None:
    doc = _example("effect")
    doc["network"]["nodes"]["b"]["location"] = "S"
    doc["physical"] = {"S": {}}
    doc["failures"] = {"down": {"physical": "S"}, "drop": {"physical": "S", "effect": "drop"}}
    doc["questions"]["fit"]["failures"] = ["down", "drop"]
    for model in _doors(doc, tmp_path):
        down, drop = n.ask(model, "fit").studies
        assert down.cases.chances == drop.cases.chances == (0, 1)
        assert model.nodes.address(down.cases.nodes.targets_at(1)) == ["b"]
        assert model.links.address(down.cases.links.targets_at(1)) == ["ab", "bc"]
        assert not drop.cases.nodes.targets.size and not drop.cases.links.targets.size
        assert model.nodes.address(drop.cases.drop_nodes.targets_at(1)) == ["b"]
        assert not drop.cases.drop_links.targets.size
        assert case_labels(model, drop.cases) == ((), (("drop", "S"),))


def _sites() -> dict[str, Any]:
    return {
        "physical": {"DC1": {}, "DC2": {}, "path-a": {"ends": ["DC1", "DC2"], "length": 40}},
        "network": {
            "nodes": {"r1": {"location": "DC1"}, "r2": {"location": "DC2"}},
            "links": {"main": {"ends": ["r1", "r2"], "capacity": 100, "via": "path-a"}},
        },
        "domains": {
            "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}, "drain": {"hard": "exclude"}}
        },
        "demands": {"d": {"source": "r1", "destination": "r2", "rate": 10}},
        "questions": {"fit": {"type": "placement", "demands": "d"}},
    }


def test_dropped_sites_and_their_span_have_distinct_cases(tmp_path: Path) -> None:
    doc = _sites()
    doc["failures"] = {
        "drop-any": {"physical": "**", "any": 1, "effect": "drop"},
        "site-drop": {"physical": "DC1", "effect": "drop"},
    }
    doc["questions"]["fit"]["failures"] = ["drop-any", "site-drop"]
    for model in _doors(doc, tmp_path):
        any_drop, site = n.ask(model, "fit").studies
        cases = any_drop.cases
        assert cases.chances == (0, Fraction(1, 3), Fraction(1, 3), Fraction(1, 3))
        assert not cases.nodes.targets.size and not cases.links.targets.size
        assert [model.nodes.address(cases.drop_nodes.targets_at(i)) for i in range(4)] == [
            [],
            [],
            ["r1"],
            ["r2"],
        ]
        assert [model.links.address(cases.drop_links.targets_at(i)) for i in range(4)] == [
            [],
            ["main"],
            ["main"],
            ["main"],
        ]
        assert case_labels(model, cases) == (
            (),
            (("drop-any", "path-a"),),
            (("drop-any", "DC1"),),
            (("drop-any", "DC2"),),
        )
        assert site.cases.chances == (0, 1)
        assert model.nodes.address(site.cases.drop_nodes.targets_at(1)) == ["r1"]
        assert model.links.address(site.cases.drop_links.targets_at(1)) == ["main"]
        assert case_labels(model, site.cases) == ((), (("site-drop", "DC1"),))


@pytest.mark.parametrize("include_router", [False, True])
def test_work_on_physical_elements_drains_the_links_they_carry(tmp_path: Path, include_router: bool) -> None:
    doc = _sites()
    doc["domains"]["work"] = {"physical": "path-a"}
    if include_router:
        doc["physical"]["path-b"] = {"ends": ["DC1", "DC2"], "length": 50}
        doc["network"]["nodes"]["r3"] = {"location": "DC2"}
        doc["network"]["links"]["alt"] = {"ends": ["r1", "r3"], "capacity": 100, "via": "path-b"}
        doc["domains"]["work"]["nodes"] = "r3"
    doc["questions"]["fit"]["maintenance"] = ["w"]
    nodes = {"r3"} if include_router else set[str]()
    for select, drained in (
        ({"links": "main"}, set[str]()),
        ({"physical": "path-a"}, set[str]()),
        ({"domains": "work"}, nodes),
    ):
        doc["maintenance"] = {"w": {"select": select, "phases": [{"drain": "hard"}]}}
        for model in _doors(doc, tmp_path):
            idle, busy = n.ask(model, "fit").states
            assert (idle.exclude.links, idle.exclude.nodes) == ((), ())
            assert model.links.address(busy.exclude.links) == ["main"]
            assert set(model.nodes.address(busy.exclude.nodes)) == drained


def test_work_on_a_site_drains_its_routers_with_the_links(tmp_path: Path) -> None:
    doc = _sites()
    doc["questions"]["fit"]["maintenance"] = {"w": {"any": 1}}
    doc["maintenance"] = {"w": {"select": {"physical": "DC1"}, "phases": [{"drain": "hard"}]}}
    for model in _doors(doc, tmp_path):
        (state,) = n.ask(model, "fit").states
        assert state.tasks == (("w", "physical", "DC1"),)
        assert model.nodes.address(state.exclude.nodes) == ["r1"]
        assert model.links.address(state.exclude.links) == ["main"]


def _solver_result(request: n.Request) -> n.Result[n.ResultStudy]:
    result: list[n.ResultStudy] = []
    for study in request.studies:
        count = len(study.cases.causes)
        amounts = np.zeros((count, len(request.demands.rows)), dtype=np.int64)
        result.append(
            n.ResultStudy(
                study.name,
                ("ok",) * count,
                amounts,
                amounts,
                amounts,
                amounts,
                amounts,
                None,
                None,
                (),
                (),
                (),
                (),
                kind=study.kind,
                state=study.state,
                leaves=request.leaves,
                leaf_amounts=zero_deliveries(request, count),
            )
        )
    return n.Result(request.token, Fraction(1), tuple(result))


def test_result_study_requires_a_keyword_state() -> None:
    state = signature(n.ResultStudy).parameters["state"]
    assert state.kind == Parameter.KEYWORD_ONLY
    assert state.default is Parameter.empty


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("missing", "missing result study 1 ('picked', state 1)"),
        ("extra", "unexpected result study 6 ('picked', state 5)"),
        (
            "all-zero",
            "result study 1 ('picked', state 1) expects ('picked', 'exact', 1), got ('picked', 'exact', 0)",
        ),
        (
            "reversed",
            "result study 0 ('picked', state 0) expects ('picked', 'exact', 0), got ('picked', 'exact', 5)",
        ),
        ("out-of-range", "result study 0 ('picked', state 0) has an invalid maintenance state 6"),
        ("bool-index", "result study 0 ('picked', state 0) has an invalid maintenance state False"),
        (
            "name",
            "result study 0 ('picked', state 0) expects ('picked', 'exact', 0), got ('other', 'exact', 0)",
        ),
        (
            "kind",
            "result study 0 ('picked', state 0) expects ('picked', 'exact', 0), got ('picked', 'drawn', 0)",
        ),
        ("status-count", "result study 0 ('picked', state 0) expects 2 cases"),
    ],
)
def test_attach_refuses_an_inconsistent_plan_study(damage: str, message: str) -> None:
    doc = _example("maintenance")
    doc["failures"] = {"picked": {"links": "ab"}}
    doc["questions"]["plan-worst"]["failures"] = ["picked"]
    model = n.build_model(doc)
    request = n.ask(model, "plan-worst")
    result = _solver_result(request)
    studies = result.studies
    answer = n.attach(model, request, result)
    assert [tuple(task[2] for task in s.state) for s in answer.studies] == [
        (),
        ("B",),
        ("C",),
        ("E",),
        ("B", "E"),
        ("C", "E"),
    ]
    first, *rest = studies
    if damage == "missing":
        wrong = studies[:1]
    elif damage == "extra":
        wrong = (*studies, studies[-1])
    elif damage == "all-zero":
        wrong = tuple(replace(s, state=0) for s in studies)
    elif damage == "reversed":
        wrong = studies[::-1]
    else:
        if damage == "out-of-range":
            first = replace(first, state=6)
        elif damage == "bool-index":
            first = replace(first, state=False)
        elif damage == "name":
            first = replace(first, name="other")
        elif damage == "kind":
            first = replace(first, kind="drawn")
        elif damage == "status-count":
            first = replace(first, status=first.status[:1])
        wrong = (first, *rest)
    with pytest.raises(ValueError) as caught:
        n.attach(model, request, replace(result, studies=wrong))
    assert str(caught.value) == message


def test_attached_study_distinguishes_soft_and_hard_drains() -> None:
    doc = _example("drain")
    doc["maintenance"] = {
        "soft-job": {"select": {"nodes": "A"}, "phases": [{"drain": "soft"}]},
        "hard-job": {"select": {"nodes": "B"}, "phases": [{"drain": "hard"}]},
    }
    doc["questions"]["fit"]["maintenance"] = ["soft-job", "hard-job"]
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    study = n.attach(model, request, _solver_result(request)).studies[-1]
    assert study.state == (("hard-job", "nodes", "B"), ("soft-job", "nodes", "A"))
    assert study.drained == {"soft": n.ActionTargets(nodes=(0,)), "hard": n.ActionTargets(nodes=(1,))}


def test_down_node_is_not_reported_dropped_by_another_set() -> None:
    doc = _example("effect")
    doc["failures"] = {
        "mix": {
            "modes": [
                {
                    "weight": 1,
                    "failures": [
                        {"nodes": "b", "effect": "drop"},
                        {"nodes": "b", "effect": "down"},
                    ],
                }
            ]
        }
    }
    doc["questions"]["fit"]["failures"] = ["mix"]
    model = n.build_model(doc)
    cases = n.ask(model, "fit").studies[0].cases
    assert cases.chances == (0, 1)
    assert model.nodes.address(cases.nodes.targets_at(1)) == ["b"]
    assert not cases.drop_nodes.targets.size


def test_states_times_exact_cases_ceiling_does_not_limit_drawn_cases() -> None:
    doc = _example("effect")
    doc["network"]["nodes"]["r"] = {"count": 100}
    doc["network"]["links"]["left"] = {"count": 99, "ends": ["a", "b"], "capacity": 1}
    doc["network"]["links"]["right"] = {"count": 100, "ends": ["b", "c"], "capacity": 1}
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["domains"]["one"] = {"nodes": "r", "max_unavailable": {"nodes": 1}}
    doc["maintenance"] = {
        "work": {
            "select": {"nodes": "r"},
            "phases": [{"drain": "hard"}],
        }
    }
    modes: list[dict[str, int | list[str]]] = [{"weight": 1, "failures": ["left-pick", "right-pick"]}]
    doc["failures"] = {
        "left-pick": {"links": "left", "any": 1},
        "right-pick": {"links": "right", "any": 1},
        "picked": {"modes": modes},
    }
    doc["questions"]["fit"].update(maintenance=["work"], failures=["picked"])
    # 101 states times (99 * 100 + 1) cases is 1,000,001.
    with pytest.raises(n.Refused) as caught:
        n.ask(n.build_model(doc), "fit")
    (issue,) = caught.value.refusals
    assert issue.rule == "not-implemented"
    assert issue.message == (
        "Question 'fit' takes more than one million maintenance states times exact failure cases. "
        "Write a lower max_unavailable on a domain, select each task alone with {plan: {any: 1}}, "
        "or write iterations and seed for drawn failures"
    )
    assert issue.elements == ("fit",)
    assert issue.places[0].key_path == ("questions", "fit", "maintenance")
    doc["questions"]["fit"].update(iterations=1, seed=3)
    request = n.ask(n.build_model(doc), "fit")
    assert len(request.states) == 101
    assert [(s.state, s.cases.occurrences) for s in request.studies] == [(i, (0, 1)) for i in range(101)]

    # 100 states times (99 * 100 two-cut cases + 99 one-cut cases + 1 healthy case).
    doc["network"]["nodes"]["r"]["count"] = 99
    modes.append({"weight": 1, "failures": ["left-pick"]})
    del doc["questions"]["fit"]["iterations"], doc["questions"]["fit"]["seed"]
    request = n.ask(n.build_model(doc), "fit")
    assert len(request.states) == 100
    assert [(s.kind, s.state, len(s.cases.causes)) for s in request.studies] == [
        ("exact", i, 10_000) for i in range(100)
    ]


def test_nineteen_unconstrained_tasks_are_below_the_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _example("effect")
    doc["network"]["nodes"]["r"] = {"count": 19}
    doc["maintenance"] = {"work": {"select": {"nodes": "r"}, "phases": [{"drain": "hard"}]}}

    # Enumerate and count the real subsets without constructing half a million drain payloads.
    def omit_actions(*_: object) -> n.PlanState:
        return BASE

    monkeypatch.setattr("netlab_model._maintenance.DrainActions.state", omit_actions)
    states = plan_states(n.build_model(doc), ("work",), "fit", n.Place("<test>"))
    assert len(states) == 524_288

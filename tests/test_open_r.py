"""Settled Open/R uses link costs from both ends of each adjacency."""

from typing import Any

import pytest
from _case_labels import case_labels

import netlab_model as n


def network() -> dict[str, Any]:
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {"ab": {"ends": ["B", "A"], "metric": {"A": 1, "B": 9}, "capacity": 100}},
        },
        "domains": {
            "d": {
                "nodes": "**",
                "forwarding": {"routing": "open_r"},
                "drain": {"soft": {"metric": 5}},
            }
        },
        "demands": {"d": {"source": "A", "destination": "B", "rate": 12}},
        "maintenance": {
            "router": {"select": {"nodes": "A"}, "phases": [{"drain": "soft"}]},
            "port": {"select": {"links": "ab", "from": "A"}, "phases": [{"drain": "soft"}]},
            "other": {"select": {"links": "ab", "from": "B"}, "phases": [{"drain": "soft"}]},
        },
        "questions": {"q": {"type": "placement", "demands": "d", "maintenance": ["router", "port", "other"]}},
    }


def selected(mesh: bool) -> dict[str, Any]:
    doc = network()
    if mesh:
        doc["domains"]["d"]["meshes"] = {
            "gold": {"demands": "d", "routing": "centralized_te", "admission": "none", "count": 1}
        }
    return doc


@pytest.mark.parametrize("mesh", [False, True])
def test_maximum_after_summing_increments_per_sender(mesh: bool) -> None:
    model = n.build_model(selected(mesh))
    request = n.ask(model, "q")
    assert request.network.metric.from_a.value_at(0) == request.network.metric.from_b.value_at(0) == 9
    assert request.forwarding_models[0].routing == ("centralized_te" if mesh else "open_r")
    assert len(request.states) == 8
    for state in request.states:
        names = {task[0] for task in state.tasks}
        cost = max(1 + 5 * len(names & {"router", "port"}), 9 + 5 * ("other" in names))
        assert not state.prefix_metric
        assert state.metric == (((0, 0, cost), (0, 1, cost)) if names else ())
    raw = n.resolved_network(model).metric
    assert [raw.from_a.value_at(0), raw.from_b.value_at(0)] == [1, 9]


@pytest.mark.parametrize("policy", [{"soft": "last_resort"}, {"hard": "exclude"}])
def test_unsupported_drains(policy: dict[str, str]) -> None:
    doc = network()
    doc["domains"]["d"]["drain"] = policy
    with pytest.raises(n.Refused, match="only drain.soft.metric"):
        n.build_model(doc)


def test_open_r_as_the_igp_of_bgp_leaves_its_costs_to_the_solver() -> None:
    doc = network()
    domain = doc["domains"]["d"]
    domain["forwarding"] = {"routing": "bgp", "igp": "open_r", "admission": "none"}
    for node in doc["network"]["nodes"].values():
        node["asn"] = 1
    domain["drain"]["soft"]["as_path_prepend"] = 1
    request = n.ask(n.build_model(doc), "q")
    assert request.bgp is not None and request.bgp.igp_links == (0,)
    assert request.network.metric.from_a.value_at(0) == 1
    assert any(state.metric for state in request.states)


def test_time_agents_receive_the_original_costs_and_static_base_takes_the_maximum() -> None:
    doc = network()
    doc["domains"]["d"]["spf_delay"] = 1
    doc["network"]["links"]["ab"]["delay"] = 1
    doc["maintenance"]["router"].update(duration=100, order=[])
    doc["questions"]["time"] = {
        "type": "loss_over_time",
        "demands": "d",
        "horizon": 200,
        "maintenance": ["router"],
    }
    del doc["questions"]["q"]["maintenance"]
    model = n.build_model(doc)
    request = n.ask(model, "time")
    assert request.time is not None
    assert request.network.metric.from_a.value_at(0) == 1
    assert request.network.metric.from_b.value_at(0) == 9
    base = n.TimeCaseResolver(model).resolve(
        (), tasks=[(task, 0) for task in request.time.maintenance[0].tasks]
    )
    assert base.drains.metric == ((0, 0, 6),)
    assert base.drains.prefix_metric == ()
    assert n.ask(model, "q", base=base).states[0].metric == ((0, 0, 9), (0, 1, 9))


@pytest.mark.parametrize(
    ("routing", "effect", "edges", "drops"),
    [
        ("open_r", "down", ((0, 0), (0, 1)), ()),
        ("open_r", "drop", (), ((0, 1),)),
        ("shortest_paths", "down", ((0, 1),), ()),
    ],
)
@pytest.mark.parametrize("mesh", [False, True])
def test_adjacency_requires_both_directions(
    mesh: bool,
    routing: str,
    effect: str,
    edges: tuple[tuple[int, int], ...],
    drops: tuple[tuple[int, int], ...],
) -> None:
    doc = selected(mesh)
    doc["domains"]["d"]["forwarding"]["routing"] = routing
    doc["failures"] = {"cut": {"links": "ab", "from": "B", "effect": effect}}
    doc["questions"]["q"] = {"type": "placement", "demands": "d", "failures": ["cut"]}
    model = n.build_model(doc)
    (study,) = n.ask(model, "q").studies
    assert study.cases.edges == ((), edges)
    assert study.cases.drop_edges == ((), drops)
    assert case_labels(model, study.cases)[1] == (("cut", "ab (A, B) from B"),)


def test_table_installed_before_outage_keeps_the_working_direction() -> None:
    doc = network()
    doc["questions"]["healthy"] = {"type": "placement", "demands": "d"}
    doc["questions"]["q"] = {
        "type": "placement",
        "demands": "d",
        "failures": ["cut"],
        "forwarding": {"from": "/healthy"},
    }
    doc["failures"] = {"cut": {"links": "ab", "from": "B", "effect": "down"}}
    (study,) = n.ask(n.build_model(doc), "q").studies
    assert study.cases.edges == ((), ((0, 1),))


@pytest.mark.parametrize("routing", ["open_r", "shortest_paths"])
@pytest.mark.parametrize("capacity", [{"A": 0, "B": 100}, {"A": 100, "B": 0}, {"A": 10, "B": 100}])
@pytest.mark.parametrize("mesh", [False, True])
def test_static_adjacency_needs_capacity_in_both_directions(
    mesh: bool, routing: str, capacity: dict[str, int]
) -> None:
    doc = selected(mesh)
    doc["network"]["links"]["ab"]["capacity"] = capacity
    doc["domains"]["d"]["forwarding"]["routing"] = routing
    request = n.ask(n.build_model(doc), "q")
    excluded = (0,) if routing == "open_r" and not all(capacity.values()) else ()
    assert all(state.exclude.links == excluded for state in request.states)
    assert request.network.capacity.from_a.value_at(0) == capacity["A"]
    assert request.network.capacity.from_b.value_at(0) == capacity["B"]

"""What a domain routed by BGP writes, what the model derives from it, and what it refuses."""

import itertools
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

import netlab_model as n
from netlab_model import _bgp  # pyright: ignore[reportPrivateUsage]

# Each leaf has its own AS, and both spines share one.
FABRIC = """\
units: {rate: Gb/s, time: ms, resolution: 1}
network:
  nodes:
    leaf: {expand: {vars: [{as: [65001, 65002, 65003]}]}, asn: $as}
    spine: {count: 2, asn: 64512}
  links:
    up: {ends: [leaf, spine], capacity: 100, delay: 1}
rules:
  - {nodes: '**', set: {detection_time: 20, fib_update_time: 50}}
domains:
  dc:
    nodes: '**'
    decision_delay: 10
    forwarding: {routing: bgp, admission: none}
    drain: {soft: {as_path_prepend: 1}}
demands:
  web: {source: 'leaf[65002]', destination: 'leaf[65001]', rate: 80}
failures:
  cut: {links: {link: up, from: 'leaf[65001]', to: 'spine[1]'}, effect: down}
maintenance:
  work: {select: {nodes: 'spine[1]'}, phases: [{drain: soft}], duration: 600, order: []}
questions:
  time: {type: loss_over_time, demands: web, failures: cut, horizon: 1000}
  drain: {type: loss_over_time, demands: web, horizon: 1000, maintenance: [work]}
  still: {type: placement, demands: web}
  flow: {type: max_flow, source: 'leaf[65002]', destination: 'leaf[65001]'}
"""

# R, P1, P2, E1 and E2 are AS 65000 and run an IGP. X is outside, behind both exits.
BACKBONE = """\
units: {rate: Gb/s, time: ms, resolution: 1}
network:
  nodes:
    R: {asn: 65000}
    P1: {asn: 65000}
    P2: {asn: 65000}
    E1: {}
    E2: {asn: 65000}
    X: {asn: 65100}
  links:
    R-P1: {ends: [R, P1], metric: 10}
    R-P2: {ends: [R, P2], metric: 10}
    P1-P2: {ends: [P1, P2], metric: 5}
    P1-E1: {ends: [P1, E1], metric: 5}
    P2-E1: {ends: [P2, E1], metric: 9}
    P2-E2: {ends: [P2, E2], metric: 15}
    E1-X: {ends: [E1, X]}
    E2-X: {ends: [E2, X]}
rules:
  - {nodes: '**', set: {detection_time: 20, fib_update_time: 50}}
  - {nodes: E1, set: {asn: 65000}}
  - {links: '**', set: {capacity: 100, delay: 1}}
domains:
  wan:
    nodes: '**'
    spf_delay: 5
    decision_delay: 10
    forwarding: {routing: bgp, igp: shortest_paths, admission: none}
    drain: {soft: {metric: 1000, as_path_prepend: 2}}
demands:
  out: {source: R, destination: X, rate: 80}
questions:
  time: {type: loss_over_time, demands: out, horizon: 1000}
"""


def _document(text: str, *swaps: tuple[str, str]) -> dict[str, Any]:
    for old, new in swaps:
        assert old in text, old
        text = text.replace(old, new)
    return yaml.safe_load(text)


def _plan(model: n.Model, question: str = "time") -> n.BgpPlan:
    plan = n.ask(model, question).bgp
    assert plan is not None
    return plan


def _sessions(model: n.Model, plan: n.BgpPlan) -> tuple[set[tuple[str, str, str]], set[tuple[str, str]]]:
    """The eBGP sessions as (link, end, end) and the iBGP sessions as (end, end), by address."""
    names, wires = model.nodes.addresses, model.links.addresses
    external: set[tuple[str, str, str]] = set()
    internal: set[tuple[str, str]] = set()
    runs = plan.sessions
    for a, b, link in zip(map(int, runs.a), map(int, runs.b), map(int, runs.link), strict=True):
        if link < 0:
            assert a < b
            internal.add((names[a], names[b]))
        else:
            external.add((wires[link], names[a], names[b]))
    assert len(external) + len(internal) == len(plan.sessions.link)
    return external, internal


def _drains(text: str, *selected: dict[str, Any]) -> tuple[n.Model, n.PlanState]:
    """The state with every selected element in soft maintenance at once."""
    document = _document(text)
    plans: dict[str, Any] = {
        f"m{i}": {"select": select, "phases": [{"drain": "soft"}], "duration": 1, "order": []}
        for i, select in enumerate(selected)
    }
    document["maintenance"] = plans
    document["questions"] = {"time": {**document["questions"]["time"], "maintenance": list(plans)}}
    model = n.build_model(document)
    time = n.ask(model, "time").time
    assert time is not None
    tasks = [task for plan in time.maintenance for task in plan.tasks]
    return model, n.TimeCaseResolver(model).resolve((), tasks=[(task, 0) for task in tasks]).drains


def test_a_fabric_runs_one_external_session_per_link() -> None:
    model = n.build_model(_document(FABRIC))
    plan = _plan(model)
    external, internal = _sessions(model, plan)
    assert external == {
        ("up", f"leaf[{leaf}]", f"spine[{spine}]") for leaf in (65001, 65002, 65003) for spine in (1, 2)
    }
    assert plan.sessions.link.tolist() == sorted(plan.sessions.link.tolist())
    # The spines share an AS, but no IGP joins them.
    assert internal == set() and plan.igp_links == ()
    assert {model.nodes.addresses[row]: asn for row, asn in plan.asn.items()} == {
        "leaf[65001]": 65001,
        "leaf[65002]": 65002,
        "leaf[65003]": 65003,
        "spine[1]": 64512,
        "spine[2]": 64512,
    }
    assert model.domains.addresses[plan.domain] == "dc"
    assert (plan.decision_delay, plan.spf_delay) == (10, None)


def test_a_backbone_runs_an_internal_mesh_over_its_igp() -> None:
    model = n.build_model(_document(BACKBONE))
    plan = _plan(model)
    external, internal = _sessions(model, plan)
    assert external == {("E1-X", "E1", "X"), ("E2-X", "E2", "X")}
    assert {frozenset(pair) for pair in internal} == {
        frozenset(pair)
        for pair in (
            ("R", "P1"),
            ("R", "P2"),
            ("R", "E1"),
            ("R", "E2"),
            ("P1", "P2"),
            ("P1", "E1"),
            ("P1", "E2"),
            ("P2", "E1"),
            ("P2", "E2"),
            ("E1", "E2"),
        )
    }
    assert {model.links.addresses[row] for row in plan.igp_links} == {
        "R-P1",
        "R-P2",
        "P1-P2",
        "P1-E1",
        "P2-E1",
        "P2-E2",
    }
    assert (plan.decision_delay, plan.spf_delay) == (10, 5)
    for column in (plan.sessions.a, plan.sessions.b, plan.sessions.link):
        assert column.dtype == np.int64 and not column.flags.writeable


def test_the_plan_names_the_routers_that_announce_only_their_own_as() -> None:
    document = _document(BACKBONE)
    model = n.build_model(document)
    assert _plan(model).own_only == frozenset()
    document["rules"].append({"nodes": ["E1", "E2"], "set": {"ebgp_export": "$export"}})
    document["vars"] = {"export": "own"}
    model = n.build_model(document)
    assert {model.nodes.addresses[row] for row in _plan(model).own_only} == {"E1", "E2"}
    document["vars"] = {"export": "all"}
    assert _plan(n.build_model(document)).own_only == frozenset()


def test_the_plan_has_the_limit_of_every_router_for_its_own_as_number() -> None:
    document = _document(BACKBONE)
    routers = {"P1", "P2", "E1", "E2", "R", "X"}
    assert set(_plan(n.build_model(document)).allowas_in.values()) == {0}
    document["rules"].append({"nodes": ["E1", "E2"], "set": {"allowas_in": "$accepted"}})
    for accepted in 0, 1, 300:
        document["vars"] = {"accepted": accepted}
        model = n.build_model(document)
        limits = {model.nodes.addresses[row]: limit for row, limit in _plan(model).allowas_in.items()}
        assert limits == dict.fromkeys(routers, 0) | {"E1": accepted, "E2": accepted}
    for wrong in -1, 1.5, "all", True:
        document["vars"] = {"accepted": wrong}
        with pytest.raises(n.Refused, match="allowas_in"):
            n.build_model(document)


def test_divided_systems_names_the_numbers_of_several_parts_without_a_question() -> None:
    document = _document(BACKBONE)
    assert n.divided_systems(n.build_model(document)) == frozenset()
    # Without this link the AS falls apart, as below. A node without a number does not count.
    document["rules"][1]["set"]["asn"] = 65200
    del document["network"]["links"]["P2-E2"]
    model = n.build_model(document)
    plan = _plan(model)
    numbers = [plan.asn[first] for first in set(plan.part.values())]
    assert n.divided_systems(model) == {number for number in numbers if numbers.count(number) > 1} == {65000}
    nodes = {"A": {"asn": 1}, "B": {}, "C": {"asn": 1}}
    assert n.divided_systems(n.build_model({"network": {"nodes": nodes}})) == {1}
    assert n.divided_systems(n.build_model({"network": {"nodes": {"B": {}}}})) == frozenset()


def test_one_as_in_two_places_is_two_meshes() -> None:
    document = _document(BACKBONE)
    # With E1 outside the AS, and E2 reached only through it, AS 65000 falls apart.
    document["rules"][1]["set"]["asn"] = 65200
    del document["network"]["links"]["P2-E2"]
    model = n.build_model(document)
    external, internal = _sessions(model, _plan(model))
    assert {link for link, _, _ in external} == {"P1-E1", "P2-E1", "E1-X", "E2-X"}
    assert {frozenset(pair) for pair in internal} == {
        frozenset(("R", "P1")),
        frozenset(("R", "P2")),
        frozenset(("P1", "P2")),
    }


def test_the_plan_tells_the_parts_of_one_as_apart() -> None:
    model = n.build_model(_document(BACKBONE))
    assert {
        model.nodes.addresses[row]: model.nodes.addresses[at] for row, at in _plan(model).part.items()
    } == {
        **dict.fromkeys(("E1", "E2", "P1", "P2", "R"), "E1"),
        "X": "X",
    }
    # The spines share an AS and no link.
    model = n.build_model(_document(FABRIC))
    plan = _plan(model)
    assert dict(plan.part) == {row: row for row in plan.asn} and len(set(plan.asn.values())) == 4


@pytest.mark.parametrize("igp", ["shortest_paths", "open_r"])
@pytest.mark.parametrize(
    ("capacities", "parts"),
    [
        ({"SM": 100, "MT": 100}, {"shortest_paths": 1, "open_r": 1}),
        # A link without capacity carries neither the IGP nor iBGP.
        ({"SM": 100, "MT": 0}, {"shortest_paths": 2, "open_r": 2}),
        ({"SM": 100, "MT": {"M": 100, "T": 0}}, {"shortest_paths": 2, "open_r": 2}),
        # Round a ring of single directions each router has a way to the others, but no adjacency of Open/R.
        (
            {"SM": {"S": 100, "M": 0}, "MT": {"M": 100, "T": 0}, "TS": {"T": 100, "S": 0}},
            {"shortest_paths": 1, "open_r": 3},
        ),
    ],
    ids=["whole", "none", "one way", "ring"],
)
def test_a_part_of_an_as_is_what_its_igp_has_paths_through(
    igp: str, capacities: dict[str, Any], parts: dict[str, int]
) -> None:
    nodes = {"S": {"asn": 65100}, "M": {"asn": 65100}, "T": {"asn": 65100}, "P": {"asn": 65001}}
    links = {"SP": 100, "PT": 100, **capacities}
    document = {
        "network": {
            "nodes": nodes,
            "links": {name: {"ends": list(name), "capacity": value} for name, value in links.items()},
        },
        "domains": {
            "wan": {"nodes": "**", "forwarding": {"routing": "bgp", "igp": igp, "admission": "none"}}
        },
        "demands": {"d": {"source": "S", "destination": "T", "rate": 8}},
        "questions": {"now": {"type": "placement", "demands": "d"}},
    }
    model = n.build_model(document)
    plan = n.ask(model, "now").bgp
    assert plan is not None
    assert len(set(plan.part.values())) == parts[igp] + 1
    assert n.divided_systems(model) == ({65100} if parts[igp] > 1 else frozenset())
    _, internal = _sessions(model, plan)
    names = model.nodes.addresses
    assert {frozenset(pair) for pair in internal} == {
        frozenset((names[a], names[b]))
        for a in plan.part
        for b in plan.part
        if a < b and plan.part[a] == plan.part[b]
    }


def test_an_edited_variable_changes_the_sessions() -> None:
    model = n.build_model(
        _document(
            BACKBONE,
            ("units:", "vars: {exit_as: 65000}\nunits:"),
            ("{asn: 65000}}\n  - {links", "{asn: $exit_as}}\n  - {links"),
        )
    )
    assert len(_plan(model).igp_links) == 6
    changed = model.with_vars({"exit_as": 65200})
    plan = _plan(changed)
    external, internal = _sessions(changed, plan)
    assert plan.asn[changed.nodes.addresses.index("E1")] == 65200
    assert {link for link, _, _ in external} == {"P1-E1", "P2-E1", "E1-X", "E2-X"}
    assert len(internal) == 6 and len(plan.igp_links) == 4


@pytest.mark.parametrize(
    ("taken", "number"),
    [((), 4294967294), ((4294967294,), 4294967293), ((4294967293, 4294967294), 4294967292)],
)
def test_the_drain_number_belongs_to_no_node(taken: tuple[int, ...], number: int) -> None:
    document = _document(FABRIC)
    for i, asn in enumerate(taken):
        document["network"]["nodes"][f"other{i}"] = {"asn": asn}
    assert _plan(n.build_model(document)).drain_asn == number


def test_a_saved_model_runs_the_same_bgp(tmp_path: Path) -> None:
    for text in (FABRIC, BACKBONE):
        model = n.build_model(_document(text))
        n.save_model(model, tmp_path / "model.netlab")
        (tmp_path / "model.yaml").write_text(n.write_model(model))
        expected = _plan(model)
        for read in (n.load_model(tmp_path / "model.netlab"), n.read_model(tmp_path / "model.yaml")):
            assert read == model
            plan = _plan(read)
            assert _sessions(read, plan) == _sessions(model, expected)
            assert (dict(plan.asn), plan.igp_links) == (dict(expected.asn), expected.igp_links)


def test_a_drained_router_repeats_its_number_and_raises_only_its_igp_links() -> None:
    model, state = _drains(BACKBONE, {"nodes": "E1"})
    nodes, links = model.nodes.addresses.index, model.links.addresses.index
    assert state.as_path_prepend == ((nodes("E1"), 2),)
    assert state.link_as_path_prepend == ()
    assert state.prefix_metric == ((nodes("E1"), 1000),)
    # E1-X joins two ASes: no IGP runs on it, so it has no metric to raise.
    assert state.metric == tuple(
        sorted(((links("P1-E1"), nodes("E1"), 1005), (links("P2-E1"), nodes("E1"), 1009)))
    )
    assert state.soft.nodes == (nodes("E1"),)

    fabric, state = _drains(FABRIC, {"nodes": "spine[1]"})
    assert state.as_path_prepend == ((fabric.nodes.addresses.index("spine[1]"), 1),)
    assert (state.link_as_path_prepend, state.metric, state.prefix_metric) == ((), (), ())


def test_a_drained_link_changes_what_its_kind_of_routing_reads() -> None:
    model, state = _drains(BACKBONE, {"links": "E1-X"})
    nodes, links = model.nodes.addresses.index, model.links.addresses.index
    outside, inside = links("E1-X"), links("P1-E1")
    assert state.link_as_path_prepend == tuple(sorted((outside, nodes(end), 2) for end in ("E1", "X")))
    assert (state.as_path_prepend, state.metric, state.prefix_metric) == ((), (), ())

    _, state = _drains(BACKBONE, {"links": "P1-E1"})
    assert state.metric == tuple(sorted((inside, nodes(end), 1005) for end in ("P1", "E1")))
    assert (state.as_path_prepend, state.link_as_path_prepend) == ((), ())

    # Traffic from E1 to X follows what X announces, so X repeats its number.
    _, state = _drains(BACKBONE, {"links": "E1-X", "from": "E1"})
    assert state.link_as_path_prepend == ((outside, nodes("X"), 2),)

    _, state = _drains(BACKBONE, {"nodes": "E1"}, {"links": "E1-X"})
    assert state.as_path_prepend == ((nodes("E1"), 2),)
    assert len(state.link_as_path_prepend) == 2


# Name: the text and its edits, then the rule, the message and the place of the refusal.
_REFUSED: dict[str, tuple[str, dict[str, str], str, str, str]] = {
    "no-asn": (
        FABRIC,
        {"spine: {count: 2, asn: 64512}": "spine: {count: 2}"},
        "missing-fact",
        "Write asn on 'spine[1]'",
        "network/nodes/spine/asn",
    ),
    "no-decision-delay": (
        FABRIC,
        {"    decision_delay: 10\n": ""},
        "missing-fact",
        "Write decision_delay on 'dc'",
        "domains/dc/decision_delay",
    ),
    "no-spf-delay": (
        BACKBONE,
        {"    spf_delay: 5\n": ""},
        "missing-fact",
        "Write spf_delay on 'wan'",
        "domains/wan/spf_delay",
    ),
    "zero-delay": (
        FABRIC,
        {", delay: 1}": ", delay: 0}"},
        "range",
        "up (leaf[65001], spine[1]): a BGP message needs a positive delay to cross the link",
        "network/links/up/delay",
    ),
    "zero-delay-one-way": (
        BACKBONE,
        {
            "{links: '**', set: {capacity: 100, delay: 1}}": "{links: '**', set: {capacity: 100}}",
            "E1-X: {ends: [E1, X]}": "E1-X: {ends: [E1, X], delay: {E1: 1, X: 0}}",
            "E2-X: {ends: [E2, X]}": "E2-X: {ends: [E2, X], delay: 1}",
            "metric: 10}": "metric: 10, delay: 1}",
            "metric: 5}": "metric: 5, delay: 1}",
            "metric: 9}": "metric: 9, delay: 1}",
            "metric: 15}": "metric: 15, delay: 1}",
        },
        "range",
        "E1-X (E1, X): a BGP message needs a positive delay to cross the link",
        "network/links/E1-X/delay",
    ),
    "same-as-without-igp": (
        BACKBONE,
        {"igp: shortest_paths, ": "", "metric: 1000, ": ""},
        "rule-refused",
        "P1-E1 (E1, P1) joins two routers of AS 65000. Write igp: shortest_paths in the forwarding of "
        "'wan', or give 'E1' and 'P1' different asn values",
        "network/links/P1-E1",
    ),
    "node-outside": (
        FABRIC,
        {"    nodes: '**'\n    decision": "    nodes: [leaf, 'spine[1]']\n    decision"},
        "not-implemented",
        "dc: bgp needs one routing domain that holds every node. Outside it: spine[2]",
        "domains/dc/forwarding/routing",
    ),
    "field-of-another-routing": (
        FABRIC,
        {"{routing: bgp,": "{routing: bgp, allocation: weighted,"},
        "unknown-key",
        "allocation is not read by bgp",
        "domains/dc/forwarding/allocation",
    ),
    "igp-without-bgp": (
        BACKBONE,
        {"routing: bgp": "routing: shortest_paths", "{metric: 1000, as_path_prepend: 2}": "last_resort"},
        "unknown-key",
        "igp is not read by shortest_paths",
        "domains/wan/forwarding/igp",
    ),
    "asn-zero": (
        FABRIC,
        {"asn: 64512": "asn: 0"},
        "range",
        "node 'spine' asn must be a whole number from 1 to 4294967295",
        "network/nodes/spine/asn",
    ),
    "asn-too-large": (
        FABRIC,
        {"asn: 64512": "asn: 4294967296"},
        "range",
        "node 'spine' asn must be a whole number from 1 to 4294967295",
        "network/nodes/spine/asn",
    ),
    "metric-alone": (
        FABRIC,
        {"{as_path_prepend: 1}": "{metric: 100}"},
        "no-drain-policy",
        "dc: write drain.soft.as_path_prepend under bgp",
        "domains/dc/drain/soft",
    ),
    "last-resort": (
        FABRIC,
        {"{as_path_prepend: 1}": "last_resort"},
        "no-drain-policy",
        "dc: write drain.soft.as_path_prepend under bgp",
        "domains/dc/drain/soft",
    ),
    "metric-without-igp": (
        FABRIC,
        {"{as_path_prepend: 1}": "{as_path_prepend: 1, metric: 100}"},
        "no-drain-policy",
        "dc: drain.soft.metric needs an igp",
        "domains/dc/drain/soft/metric",
    ),
    "igp-without-metric": (
        BACKBONE,
        {"{metric: 1000, as_path_prepend: 2}": "{as_path_prepend: 2}"},
        "no-drain-policy",
        "wan: write drain.soft.metric with an igp",
        "domains/wan/drain/soft",
    ),
    "hard": (
        FABRIC,
        {"{soft: {as_path_prepend: 1}}": "{soft: {as_path_prepend: 1}, hard: exclude}"},
        "no-drain-policy",
        "dc: a hard drain is unavailable under bgp",
        "domains/dc/drain/hard",
    ),
    "too-many-copies": (
        FABRIC,
        {"as_path_prepend: 1": "as_path_prepend: 256"},
        "range",
        "domains 'dc' drain.soft.as_path_prepend must be a whole number from 1 to 255",
        "domains/dc/drain/soft/as_path_prepend",
    ),
    "prepend-without-bgp": (
        FABRIC,
        {"routing: bgp": "routing: shortest_paths"},
        "no-drain-policy",
        "dc: drain.soft.as_path_prepend is not read by shortest_paths",
        "domains/dc/drain/soft/as_path_prepend",
    ),
    "prepend-without-routing": (
        FABRIC,
        {"    forwarding: {routing: bgp, admission: none}\n": ""},
        "no-drain-policy",
        "dc: drain.soft.as_path_prepend needs routing: bgp",
        "domains/dc/drain/soft/as_path_prepend",
    ),
    "own-export-without-bgp": (
        FABRIC,
        {
            "spine: {count: 2, asn: 64512}": "spine: {count: 2, ebgp_export: own}",
            "routing: bgp": "routing: shortest_paths",
            "    drain: {soft: {as_path_prepend: 1}}\n": "",
        },
        "rule-refused",
        "ebgp_export: own is not read by shortest_paths. It has no effect on 'spine[1]' and 1 more",
        "network/nodes/spine/ebgp_export",
    ),
    "own-export-by-rule-without-routing": (
        FABRIC,
        {
            "rules:\n": "rules:\n  - {nodes: leaf, set: {ebgp_export: own}}\n",
            "    forwarding: {routing: bgp, admission: none}\n": "",
            "    drain: {soft: {as_path_prepend: 1}}\n": "",
        },
        "rule-refused",
        "ebgp_export: own needs routing: bgp. It has no effect on 'leaf[65001]' and 2 more",
        "rules/Index(position=0)/set/ebgp_export",
    ),
    "own-as-accepted-without-bgp": (
        FABRIC,
        {
            "spine: {count: 2, asn: 64512}": "spine: {count: 2, allowas_in: 3}",
            "routing: bgp": "routing: shortest_paths",
            "    drain: {soft: {as_path_prepend: 1}}\n": "",
        },
        "rule-refused",
        "allowas_in: 3 is not read by shortest_paths. It has no effect on 'spine[1]' and 1 more",
        "network/nodes/spine/allowas_in",
    ),
    "own-export-without-asn": (
        FABRIC,
        {"asn: 64512": "ebgp_export: own"},
        "missing-fact",
        "Write asn on 'spine[1]'",
        "network/nodes/spine/asn",
    ),
    "empty-soft": (
        FABRIC,
        {"{as_path_prepend: 1}": "{}"},
        "presence",
        "domains 'dc' drain.soft must state metric, or as_path_prepend under bgp",
        "domains/dc/drain/soft",
    ),
    "empty-drain": (
        FABRIC,
        {"{soft: {as_path_prepend: 1}}": "{}"},
        "no-drain-policy",
        "dc: write drain.soft.as_path_prepend under bgp",
        "domains/dc/drain",
    ),
    "empty-soft-without-bgp": (
        FABRIC,
        {"routing: bgp": "routing: shortest_paths", "{as_path_prepend: 1}": "{}"},
        "presence",
        "domains 'dc' drain.soft must state metric, or as_path_prepend under bgp",
        "domains/dc/drain/soft",
    ),
}


@pytest.mark.parametrize(("field", "value", "usual"), [("ebgp_export", "own", "all"), ("allowas_in", 1, 0)])
def test_a_policy_stands_if_one_router_that_it_is_written_for_runs_bgp(
    field: str, value: object, usual: object
) -> None:
    edge = ("nodes:\n    leaf", "nodes:\n    host: {}\n    leaf")
    link = ("links:\n", "links:\n    out: {ends: [host, 'leaf[65001]'], capacity: 9}\n")
    domain = ("    nodes: '**'\n    decision", "    nodes: [leaf, spine]\n    decision")
    document = _document(FABRIC, edge, link, domain)
    # The host is outside the domain. One rule for all nodes is no mistake.
    document["rules"].append({"nodes": "**", "set": {field: value}})
    model = n.build_model(document)
    column = model.nodes.column(field)
    assert all(column.value_at(row) == value for row in range(len(model.nodes)))
    document["rules"][-1]["nodes"] = "host"
    with pytest.raises(n.Refused, match="has no effect on 'host' [(]"):
        n.build_model(document)
    # The default says nothing that BGP would have to carry out, so a study can switch both together.
    document["rules"][-1]["set"][field] = usual
    n.build_model(document)


def test_the_order_of_equal_export_rules_does_not_decide_whether_they_stand() -> None:
    edge = ("nodes:\n    leaf", "nodes:\n    host: {}\n    leaf")
    link = ("links:\n", "links:\n    out: {ends: [host, 'leaf[65001]'], capacity: 9}\n")
    domain = ("    nodes: '**'\n    decision", "    nodes: [leaf, spine]\n    decision")
    own = [{"nodes": nodes, "set": {"ebgp_export": "own"}} for nodes in ("**", "leaf[65001]", "host")]
    for rules in itertools.permutations(own):
        document = _document(FABRIC, edge, link, domain)
        document["rules"] += rules
        n.build_model(document)


def test_an_export_policy_inside_an_as_or_behind_failed_links_is_no_mistake() -> None:
    document = _document(BACKBONE)
    # P1 has no session to another AS, and every session of E1 can fail.
    for name in "P1", "E1":
        document["network"]["nodes"][name]["ebgp_export"] = "own"
    document["failures"] = {"cut": {"links": "E1-X", "effect": "down"}}
    for question in document["questions"].values():
        if question["type"] == "loss_over_time":
            question["failures"] = "cut"
    model = n.build_model(document)
    assert {model.nodes.addresses[row] for row in _plan(model).own_only} == {"P1", "E1"}


@pytest.mark.parametrize("name", _REFUSED)
def test_what_bgp_cannot_use_is_refused_at_its_place(name: str) -> None:
    text, edits, rule, message, path = _REFUSED[name]
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(_document(text, *edits.items())), "time")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message, "/".join(map(str, issue.places[0].key_path))) == (rule, message, path)


@pytest.mark.parametrize(
    ("routing", "fields", "rule_soft"),
    [
        ("shortest_paths", {}, {"metric": 42}),
        ("shortest_paths", {"count": 0}, {}),
        ("shortest_paths", {"nodes": "missing"}, {}),
        ("bgp", {}, {"metric": 42, "as_path_prepend": 2}),
    ],
)
def test_empty_soft_drain_is_refused_before_rules_or_expansion(
    routing: str, fields: dict[str, Any], rule_soft: dict[str, int]
) -> None:
    forwarding = {"routing": routing}
    if routing == "bgp":
        forwarding["igp"] = "shortest_paths"
    domain: dict[str, Any] = {"nodes": "a", "forwarding": forwarding, "drain": {"soft": {}}, **fields}
    document: dict[str, Any] = {"network": {"nodes": {"a": {}}}, "domains": {"d": domain}}
    if rule_soft:
        document["rules"] = [{"domains": "d", "set": {"drain": {"soft": rule_soft}}}]
    with pytest.raises(n.Refused) as error:
        n.build_model(document)
    issue = error.value.refusals[0]
    assert (issue.rule, issue.message, issue.places[0].key_path) == (
        "presence",
        "domains 'd' drain.soft must state metric, or as_path_prepend under bgp",
        ("domains", "d", "drain", "soft"),
    )


def test_ask_refuses_a_link_without_a_delay_in_each_direction() -> None:
    model = n.build_model(_document(FABRIC, (", delay: 1}", "}")))
    with pytest.raises(n.Refused) as error:
        n.ask(model, "time")
    assert [(issue.rule, *issue.elements) for issue in error.value.refusals][:2] == [
        ("missing-fact", "up (leaf[65001], spine[1])", sender) for sender in ("leaf[65001]", "spine[1]")
    ]
    assert {issue.places[0].key_path[:3] for issue in error.value.refusals} == {("network", "links", "up")}


def test_a_policy_cannot_drain_hard_under_bgp() -> None:
    document = _document(FABRIC)
    document["health"] = {
        "watch": {"nodes": "spine", "require": {"min_passing": "100%"}, "phases": [{"drain": "hard"}]}
    }
    document["failures"] = {"silent": {"nodes": "spine[1]", "effect": "drop"}}
    question = document["questions"]["time"]
    del question["failures"]
    question["outages"] = [{"failures": "silent", "start": 0}]
    model = n.build_model(document)
    time = n.ask(model, "time").time
    assert time is not None
    resolver = n.TimeCaseResolver(model)
    assert resolver.resolve(time.outages).drains.exclude.nodes == ()
    with pytest.raises(n.Refused) as error:
        resolver.resolve(time.outages, drains=((time.groups[0], 0),))
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message) == (
        "no-drain-policy",
        "Cannot drain 'spine[1]': dc: a hard drain is unavailable under bgp",
    )
    assert issue.places[0].key_path == ("domains", "dc", "drain")


def test_a_static_question_over_bgp_needs_no_timers() -> None:
    document = _document(FABRIC)
    del document["domains"]["dc"]["decision_delay"]
    model = n.build_model(document)
    plan = _plan(model, "still")
    assert (plan.decision_delay, plan.spf_delay) == (None, None)
    assert plan.forwarding.routing == "bgp" and len(plan.sessions.a) == 6
    # A maximum flow computes no routing.
    assert n.ask(model, "flow").bgp is None


def test_ask_refuses_two_routing_domains_under_bgp() -> None:
    document = _document(FABRIC)
    document["domains"]["failure_only"] = {"nodes": "spine[1]", "failure": {}}
    assert _plan(n.build_model(document)).domain == 0
    # This domain owns one wire but does not hold the demand's source.
    document["domains"]["other"] = {
        "links": {"link": "up", "from": "leaf[65003]", "to": "spine[2]"},
        "forwarding": {"routing": "shortest_paths"},
    }
    model = n.build_model(document)
    with pytest.raises(n.Refused) as error:
        n.ask(model, "time")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements, issue.places[0].key_path) == (
        "not-implemented",
        ("time", "dc", "other"),
        ("domains", "dc", "forwarding", "routing"),
    )
    assert "dc" in issue.message and "other" in issue.message


PLANES = """\
network:
  nodes: {a: {asn: 1}, b: {asn: 2}, p1: {asn: 11}, p2: {asn: 12}}
  links:
    a1: {ends: [a, p1], capacity: 10, delay: 1}
    a2: {ends: [a, p2], capacity: 10, delay: 1}
    b1: {ends: [p1, b], capacity: 10, delay: 1}
    b2: {ends: [p2, b], capacity: 10, delay: 1}
domains:
  wan:
    nodes: '**'
    forwarding: {routing: bgp, admission: none}
    decision_delay: 1
    meshes: {te: {demands: tunneled, count: 1, routing: centralized_te, admission: none}}
demands:
  plain: {source: a, destination: b, rate: 1}
  tunneled: {source: a, destination: b, rate: 10}
questions:
  place: {type: placement, demands: tunneled}
  scale: {type: max_scale, demands: tunneled, resolution: 1}
  before: {type: placement, demands: tunneled, forwarding: {from: /place}}
  mixed: {type: placement, demands: '**'}
  flow: {type: max_flow, source: a, destination: b}
"""


@pytest.mark.parametrize("igp", [None, "shortest_paths", "open_r"])
@pytest.mark.parametrize("question", ["place", "scale", "mixed"])
def test_a_static_question_gives_the_solver_the_sessions_below_a_mesh(question: str, igp: str | None) -> None:
    document = _document(PLANES)
    if igp is not None:
        document["domains"]["wan"]["forwarding"]["igp"] = igp
    model = n.build_model(document)
    plan = _plan(model, question)
    assert plan.forwarding.options.get("igp") == igp and len(plan.sessions.link) == 4
    assert {policy.mesh for policy in n.ask(model, question).forwarding_models} == (
        {None, "te"} if question == "mixed" else {"te"}
    )


_MESH = "{te: {demands: tunneled, count: 1, routing: centralized_te, admission: none}}"
_ABOUT = "a static question over bgp"
# The edits of PLANES and the question, then the message and the place.
_UNSETTLED: dict[str, tuple[dict[str, str], str, str, str]] = {
    "admission-of-the-domain": (
        {"{routing: bgp, admission: none}": "{routing: bgp}", "demands: '**'": "demands: plain"},
        "mixed",
        f"wan: {_ABOUT} needs admission: none",
        "domains/wan/forwarding",
    ),
    "admission-of-the-domain-below-a-mesh": (
        {"{routing: bgp, admission: none}": "{routing: bgp}"},
        "place",
        f"wan: {_ABOUT} needs admission: none",
        "domains/wan/forwarding",
    ),
    "admission-of-a-mesh": (
        {_MESH: _MESH.replace(", admission: none", "")},
        "place",
        f"wan: mesh 'te': {_ABOUT} needs admission: none",
        "domains/wan/meshes/te",
    ),
    "distributed": (
        {_MESH: _MESH.replace("centralized", "distributed")},
        "scale",
        f"wan: mesh 'te': {_ABOUT} needs routing: centralized_te",
        "domains/wan/meshes/te/routing",
    ),
    "forecast": (
        {_MESH: _MESH.replace("admission", "traffic_matrix: forecast, admission")},
        "place",
        f"wan: mesh 'te': {_ABOUT} needs traffic_matrix: measured",
        "domains/wan/meshes/te/traffic_matrix",
    ),
    "kept-paths": (
        {},
        "before",
        f"wan: {_ABOUT} computes the paths of each state again. Remove forwarding.from, or give it a table",
        "questions/before",
    ),
    "exclude": (
        {"destination: b, rate: 10": "destination: b, rate: 10, exclude: {nodes: p1}"},
        "place",
        f"wan: {_ABOUT} cannot use exclude on a demand",
        "questions/place",
    ),
    "max-delay": (
        {"{type: placement, demands: tunneled}": "{type: placement, demands: tunneled, max_delay: 5}"},
        "place",
        f"wan: {_ABOUT} cannot use max_delay",
        "questions/place",
    ),
    "groups": (
        {"destination: b, rate: 10": "destination: [b, p1], mode: combine, rate: 10"},
        "place",
        "Demand 'tunneled' is between groups of routers, and over bgp each pair has paths of its own. "
        "Write mode: pairwise",
        "questions/place",
    ),
}


@pytest.mark.parametrize("name", _UNSETTLED)
def test_what_a_settled_state_of_bgp_cannot_answer_is_refused(name: str) -> None:
    edits, question, message, path = _UNSETTLED[name]
    model = n.build_model(_document(PLANES, *edits.items()))
    with pytest.raises(n.Refused) as error:
        n.ask(model, question)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message, "/".join(map(str, issue.places[0].key_path))) == (
        "not-implemented",
        message,
        path,
    )


def _backbone_with_te() -> dict[str, Any]:
    document = _document(BACKBONE)
    document["demands"]["tunnel"] = document["demands"]["out"].copy()
    document["domains"]["wan"]["meshes"] = {
        "te": {"demands": "tunnel", "count": 1, "routing": "centralized_te", "admission": "none"}
    }
    document["questions"]["placement"] = {"type": "placement", "demands": "tunnel"}
    return document


def _work_base(model: n.Model) -> n.EffectiveTimeCase:
    time = n.ask(model, "time").time
    assert time is not None
    (work,) = time.maintenance
    return n.TimeCaseResolver(model).resolve((), tasks=[(task, 0) for task in work.tasks])


@pytest.mark.parametrize("element", [{"links": "E1-X"}, {"nodes": "E1"}])
def test_a_placement_below_a_mesh_reads_the_prepends_of_its_base(element: dict[str, str]) -> None:
    document = _backbone_with_te()
    document["maintenance"] = {
        "work": {"select": element, "phases": [{"drain": "soft"}], "duration": 1, "order": []}
    }
    document["questions"]["time"]["maintenance"] = ["work"]
    model = n.build_model(document)
    base = _work_base(model)
    request = n.ask(model, "placement", base=base)
    assert request.bgp is not None and request.states == (base.drains,)
    assert base.drains.as_path_prepend or base.drains.link_as_path_prepend


def test_a_te_question_names_the_prepend_in_its_owning_domain() -> None:
    document = _backbone_with_te()
    domains = document["domains"]
    network = document["network"]
    domains["wan"]["nodes"] = list(network["nodes"])
    network["nodes"].update(y={}, z={})
    network["links"]["yz"] = {"ends": ["y", "z"]}
    domains["access"] = {"nodes": ["y", "z"], "meshes": domains["wan"].pop("meshes")}
    document["demands"]["tunnel"].update(source="y", destination="z")
    document["maintenance"] = {"work": {"select": {"links": "E1-X"}, "phases": [{"drain": "soft"}]}}
    document["questions"]["placement"]["maintenance"] = ["work"]

    with pytest.raises(
        n.Refused, match="wan: drain.soft.as_path_prepend is not read by centralized_te"
    ) as error:
        n.ask(n.build_model(document), "placement")
    (issue,) = error.value.refusals
    assert tuple(place.key_path for place in issue.places) == (
        ("domains", "wan", "drain", "soft", "as_path_prepend"),
        ("domains", "access", "meshes", "te", "routing"),
    )


def test_a_recorded_table_answers_a_static_question() -> None:
    document = _document(FABRIC)
    document["network"] = {
        "nodes": {"a": {}, "b": {}},
        "links": {"ab": {"ends": ["a", "b"], "capacity": 10}},
    }
    for section in ("failures", "maintenance"):
        del document[section]
    document["demands"] = {"web": {"source": "a", "destination": "b", "rate": 5}}
    document["domains"]["dc"]["meshes"] = {"te": {"demands": "web", "count": 1, "routing": "centralized_te"}}
    document["questions"] = {
        "replay": {
            "type": "placement",
            "demands": "web",
            "forwarding": {"table": "seen", "domain": {"a": "dc"}},
        }
    }
    digest = n.view_digest(n.build_model(document))
    document["results"] = {
        "seen": {
            "model": {"digest": digest},
            "forwarding": [
                {"node": "a", "domain": "dc", "destination": "b", "next_hops": [{"link": "ab"}]},
                {"node": "b", "domain": "dc", "destination": "b", "action": "receive"},
            ],
        }
    }
    request = n.ask(n.build_model(document), "replay")
    assert isinstance(request.forwarding, n.BoundTable) and request.bgp is None
    assert request.forwarding_models[0].mesh == "te"


def test_a_mesh_over_the_row_limit_is_refused_before_it_is_made(monkeypatch: pytest.MonkeyPatch) -> None:
    # A chain of 30 routers in one AS has 30 nodes and 29 links, and 30 * 29 / 2 = 435 sessions.
    document = _document(BACKBONE)
    document["network"] = {
        "nodes": {"R": {"count": 30, "asn": 65000}},
        "links": {f"w{i}": {"ends": [f"R[{i}]", f"R[{i + 1}]"]} for i in range(1, 30)},
    }
    document["rules"] = [
        {"nodes": "**", "set": {"detection_time": 20, "fib_update_time": 50}},
        {"links": "**", "set": {"capacity": 100, "delay": 1}},
    ]
    document["demands"] = {"out": {"source": "R[1]", "destination": "R[30]", "rate": 80}}
    assert len(_plan(n.build_model(document, max_rows=435)).sessions.link) == 435

    def built(*_: object) -> None:
        pytest.fail("the sessions were made")

    monkeypatch.setattr(_bgp, "_sessions", built)
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(document, max_rows=434), "time")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("too-large", ("wan",))
    assert "435" in issue.message and "434" in issue.message
    assert issue.places[0].key_path == ("domains", "wan", "forwarding", "routing")


def test_open_r_with_and_without_bgp() -> None:
    doc = _document(BACKBONE, ("igp: shortest_paths", "igp: open_r"))
    domain = doc["domains"]["wan"]
    domain.update(hold_time=125, route_delete_delay=0)
    model = n.build_model(doc)
    request = n.ask(model, "time")
    assert request.bgp is not None and len(request.bgp.igp_links) == 6
    assert request.forwarding_models[0].options["igp"] == "open_r"
    assert request.time is not None
    assert request.time.open_r_timers(model, 0) == {"hold_time": 125, "route_delete_delay": 0}
    domain["forwarding"] = {"routing": "open_r", "admission": "none"}
    del domain["drain"]
    doc["questions"]["static"] = {"type": "placement", "demands": "out"}
    model = n.build_model(doc)
    request = n.ask(model, "time")
    assert request.bgp is None and request.forwarding_models[0].routing == "open_r"
    assert n.ask(model, "static").solver == "netgraph"
    del domain["spf_delay"]
    with pytest.raises(n.Refused, match="spf_delay"):
        n.ask(n.build_model(doc), "time")
    domain["spf_delay"] = 0
    doc["rules"][-1]["set"]["delay"] = 0
    with pytest.raises(n.Refused, match="positive delay"):
        n.ask(n.build_model(doc), "time")

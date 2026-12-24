"""Routing policy is resolved by the model before a solver receives the request."""

from collections.abc import Iterator
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
import yaml
from _answer_inputs import one_leaf_per_demand

from netlab_model import (
    DemandFlow,
    DemandSplit,
    DemandTree,
    Index,
    Model,
    Refusal,
    Refused,
    Result,
    ResultStudy,
    ScopeKey,
    ask,
    attach,
    build_model,
    model_cost,
    read_model,
)
from netlab_model._routing import drain_policy


def _model_text() -> str:
    return """
network:
  nodes: {s: {}, x: {}, t: {}}
  links:
    sx: {ends: [s, x], capacity: 10, metric: 1}
    xt: {ends: [x, t], capacity: 10, metric: 1}
    st: {ends: [s, t], capacity: 4, metric: 10}
domains:
  left: {nodes: s, forwarding: {routing: shortest_paths}}
  middle: {nodes: x, transit: false}
  right: {nodes: t, forwarding: {routing: shortest_paths}}
demands:
  d: {source: s, destination: t, rate: 10}
questions:
  fit: {type: placement, demands: d}
"""


def _models(tmp_path: Path, text: str) -> tuple[Model, Model]:
    file = tmp_path / "model.yaml"
    file.write_text(text)
    return read_model(file), build_model(yaml.safe_load(text))


@pytest.mark.parametrize("routing", ["false", "true"])
def test_transit_reaches_the_request(tmp_path: Path, routing: str) -> None:
    text = _model_text().replace("transit: false", f"transit: {routing}")
    requests = [ask(model, "fit") for model in _models(tmp_path, text)]
    assert requests[0] == requests[1]
    for request in requests:
        flow = request.demand_trees[0]
        assert isinstance(flow, DemandFlow)
        assert request.model.nodes.address(flow.targets) == ["t"]
        assert request.network.routing_domains[0].transit is False
        assert [
            (request.model.nodes.address(domain.nodes), domain.transit)
            for domain in request.network.routing_domains
        ] == [(["s"], False), (["x"], routing == "true"), (["t"], False)]


def test_cost_needs_no_forwarding(tmp_path: Path) -> None:
    text = _model_text().replace(
        "left: {nodes: s, forwarding: {routing: shortest_paths}}", "left: {nodes: s, transit: false}"
    )
    for model in _models(tmp_path, text):
        model_cost(model)
        with pytest.raises(Refused) as caught:
            ask(model, "fit")
        (issue,) = caught.value.refusals
        assert issue.rule == "no-forwarding"
        assert set(issue.elements) == {"d", "left"}


def _refusal(tmp_path: Path, text: str, *, question: str | None = None) -> Refusal:
    path = tmp_path / "model.yaml"
    path.write_text(text)
    issues: list[Refusal] = []
    for build in (lambda: read_model(path), lambda: build_model(yaml.safe_load(text))):
        with pytest.raises(Refused) as caught:
            model = build()
            if question is not None:
                ask(model, question)
        (issue,) = caught.value.refusals
        issues.append(issue)
    a, b = issues
    assert (a.rule, a.elements, a.message, tuple(p.key_path for p in a.places)) == (
        b.rule,
        b.elements,
        b.message,
        tuple(p.key_path for p in b.places),
    )
    return a


def _mesh_text() -> str:
    return (Path(__file__).parent / "data/l3-meshes.yaml").read_text()


def test_mesh_placement_request_has_the_four_scopes_and_directed_network(tmp_path: Path) -> None:
    for model in _models(tmp_path, _mesh_text()):
        request = ask(model, "fit")
        demands = request.demands
        assert model.demands.address(demands.rows) == ["web", "search", "backup", "logs"]
        assert demands.rate.decode(range(4)) == [300, 200, 500, 100]
        assert demands.priority.decode(range(4)) == [0, 1, 2, 3]
        network = request.network
        assert list(
            zip(
                model.links.address(network.link_rows),
                model.nodes.address(network.a),
                model.nodes.address(network.b),
                network.capacity.from_a.decode(range(3)),
                network.metric.from_a.decode(range(3)),
                strict=True,
            )
        ) == [("direct", "DC1", "DC2", 400, 10), ("down", "DC2", "M", 400, 10), ("up", "DC1", "M", 400, 10)]
        assert network.capacity.from_b.decode(range(3)) == [400, 400, 400]
        assert network.metric.from_b.decode(range(3)) == [10, 10, 10]
        assert demands.forwarding == (0, 1, 2, 3)
        assert [(p.mesh, p.routing, p.count, p.up_to) for p in request.forwarding_models] == [
            ("gold", "centralized_te", 16, False),
            ("silver", "centralized_te", 16, False),
            ("bronze", "centralized_te", 8, True),
            (None, "shortest_paths", None, False),
        ]
        assert [p.options["source_allocation"] for p in request.forwarding_models] == [
            "optimized",
            "optimized",
            "optimized",
            "equal",
        ]


def test_mesh_refusals_name_the_conflict(tmp_path: Path) -> None:
    text = _mesh_text().replace("{match: {priority: 1}}", "{match: {priority: 0}}")
    issue = _refusal(tmp_path, text, question="fit")
    assert issue.rule == "two-meshes"
    assert issue.elements == ("web", "backbone/gold", "backbone/silver")
    assert {p.key_path[-2:] for p in issue.places} == {("gold", "demands"), ("silver", "demands")}
    text = _mesh_text().replace("{match: {priority: 0}}", "[web, search]")
    issue = _refusal(tmp_path, text, question="fit")
    assert issue.rule == "rule-refused"
    assert "priorities 1 and 0" in issue.message
    assert set(issue.elements) == {"web", "search", "backbone/gold"}


@pytest.mark.parametrize(
    ("left", "right", "want"),
    [
        (", priority: 1", "", "priority 1 from 'a' and no written priority from 'b'"),
        ("", ", priority: 1", "no written priority from 'a' and priority 1 from 'b'"),
    ],
)
def test_mesh_conflict_names_an_unwritten_priority_without_normalizing_it(
    tmp_path: Path, left: str, right: str, want: str
) -> None:
    text = f"""
network: {{nodes: {{s: {{}}, t: {{}}}}}}
domains:
  net:
    nodes: '**'
    meshes:
      gold: {{demands: '**', count: 1, routing: centralized_te}}
demands:
  a: {{source: s, destination: t, rate: 1{left}}}
  b: {{source: s, destination: t, rate: 1{right}}}
questions: {{fit: {{type: placement, demands: {"b" if left else "a"}}}}}
"""
    issue = _refusal(tmp_path, text, question="fit")
    assert (issue.rule, issue.message, issue.elements) == (
        "rule-refused",
        f"Mesh net/gold carries {want}. Select one priority per mesh",
        ("a", "b", "net/gold"),
    )


@pytest.mark.parametrize(
    ("written", "rule", "hint"),
    [
        ("routing: {}", "unknown-key", "domains 'left': undeclared field 'routing'"),
        (
            "forwarding: {routing: shortest_paths, source_allocation: weighted}",
            "not-implemented",
            "source weights",
        ),
        ("forwarding: {routing: centralized_te, prefer_headroom: true}", "unknown-key", "mesh"),
        ("forwarding: {routing: pinned, allocation: optimized}", "unknown-key", "equal or weighted"),
    ],
)
def test_unknown_and_inapplicable_domain_fields(tmp_path: Path, written: str, rule: str, hint: str) -> None:
    text = _model_text().replace("forwarding: {routing: shortest_paths}", written, 1)
    issue = _refusal(tmp_path, text, question="fit")
    assert issue.rule == rule
    assert hint in issue.message
    assert issue.places[0].key_path[:2] == ("domains", "left")


def test_mesh_routing_is_required(tmp_path: Path) -> None:
    issue = _refusal(tmp_path, _mesh_text().replace(", routing: centralized_te", "", 1))
    assert issue.rule == "presence" and "routing" in issue.message
    assert issue.places[0].key_path == ("domains", "backbone", "meshes", "gold")


@pytest.mark.parametrize(
    ("selection", "rule", "needle"),
    [
        ("{match: {attrs.clas: bulk}}", "selection-finds-nothing", "attrs.clas"),
        ("[]", "selection-finds-nothing", "[]"),
        ("nosuch", "name-does-not-resolve", "nosuch"),
    ],
)
def test_mesh_demand_selection_is_resolved_when_read(
    tmp_path: Path, selection: str, rule: str, needle: str
) -> None:
    issue = _refusal(tmp_path, _mesh_text().replace("{match: {attrs.class: bulk}}", selection))
    assert issue.rule == rule
    assert issue.elements[0] == "backbone/bronze"
    assert "backbone/bronze" in issue.message and needle in issue.message
    assert issue.places[0].key_path == ("domains", "backbone", "meshes", "bronze", "demands")


@pytest.mark.parametrize(("count", "suffix"), [("10001", ()), ("{up_to: 10001}", ("up_to",))])
def test_mesh_count_refusal_names_the_upper_bound(
    tmp_path: Path, count: str, suffix: tuple[str, ...]
) -> None:
    issue = _refusal(tmp_path, _mesh_text().replace("count: 16", f"count: {count}", 1))
    assert issue.rule == "range"
    assert "a whole number from 1 to 10000" in issue.message
    assert issue.places[0].key_path == ("domains", "backbone", "meshes", "gold", "count", *suffix)


def test_mesh_filters_domains_and_expands_a_selected_set(tmp_path: Path) -> None:
    text = """
network: {nodes: {a: {}, b: {}, t: {}}}
domains:
  left:
    nodes: a
    forwarding: {routing: shortest_paths}
    meshes:
      fast:
        routing: centralized_te
        count: 3
        demands: {demands: [set, east], match: {priority: 0, scale: 6}}
  right: {nodes: b, forwarding: {routing: centralized_te}}
demands:
  set:
    priority: 0
    scale: 2
    demands:
      west: {source: a, destination: t, rate: 10, scale: 3}
      overridden: {source: a, destination: t, rate: 2, priority: 1, scale: 0}
  east: {source: b, destination: t, rate: 4, priority: 0, scale: 6}
questions: {fit: {type: placement, demands: '**'}}
"""
    for model in _models(tmp_path, text):
        request = ask(model, "fit")
        assert model.demands.address(request.demands.rows) == ["east", "set/west", "set/overridden"]
        assert request.demands.scale == (6, 6, 0)
        assert request.pairs.demand_units(1) == (24, 60, 0)
        assert [
            (None if p.domain is None else model.domains.addresses[p.domain], p.mesh)
            for p in request.forwarding_models
        ] == [("right", None), ("left", "fast"), ("left", None)]


def test_mesh_matches_authored_zero_not_the_implicit_answer_coordinate(tmp_path: Path) -> None:
    text = """
network: {nodes: {s: {}, t: {}}}
domains:
  net:
    nodes: '**'
    forwarding: {routing: shortest_paths}
    meshes:
      gold: {demands: {match: {priority: 0}}, count: 3, routing: centralized_te}
demands:
  implicit: {source: s, destination: t, rate: 3}
  stated: {source: s, destination: t, rate: 4, priority: 0}
  set:
    priority: 0
    demands: {inherited: {source: s, destination: t, rate: 5}}
questions:
  fit: {type: placement, demands: [stated, set]}
  default: {type: placement, demands: implicit}
"""
    for model in _models(tmp_path, text):
        default = ask(model, "default")
        assert default.demands.priority.decode([0]) == [0]
        assert default.forwarding_models[0].mesh is None
        fit = ask(model, "fit")
        assert model.demands.address(fit.demands.rows) == ["set/inherited", "stated"]
        assert fit.demands.priority.decode([0, 1]) == [0, 0]
        assert fit.demands.forwarding == (0, 0)
        (mesh,) = fit.forwarding_models
        assert (mesh.mesh, mesh.count) == ("gold", 3)
        assert fit.pairs.units(1).tolist() == [5, 4]
        assert [(leaf.demand, leaf.source, leaf.destination) for leaf in fit.leaves] == [
            (0, (0,), (1,)),
            (1, (0,), (1,)),
        ]


def _flows(tree: DemandTree) -> Iterator[DemandFlow]:
    if isinstance(tree, DemandFlow):
        yield tree
    elif isinstance(tree, DemandSplit):
        for child in tree.children:
            yield from _flows(child)


def test_transit_uses_each_expanded_flow_and_not_its_parent_demands_ends(tmp_path: Path) -> None:
    text = """
network:
  nodes: {s: {}, x: {}, y: {}, t1: {}, t2: {}}
  links:
    sx: {ends: [s, x], capacity: 10}
    x1: {ends: [x, t1], capacity: 10}
    x2: {ends: [x, t2], capacity: 10}
    sy: {ends: [s, y], capacity: 5, metric: 10}
    y2: {ends: [y, t2], capacity: 5, metric: 10}
domains:
  source: {nodes: s, forwarding: {routing: shortest_paths}}
  middle: {nodes: [t1, x], transit: false}
  tail: {nodes: t2, forwarding: {routing: centralized_te}}
demands:
  both: {source: s, destination: [t1, t2], mode: pairwise, rate: 10}
  separate: {source: s, destination: t2, rate: 5}
questions: {fit: {type: placement, demands: '**'}}
"""
    for model in _models(tmp_path, text):
        request = ask(model, "fit")
        flat = [flow for tree in request.demand_trees for flow in _flows(tree)]
        assert [model.nodes.address(flow.targets) for flow in flat] == [["t1"], ["t2"], ["t2"]]
        x = int(model.nodes.rows(("x",))[0])
        (middle,) = [d for d in request.network.routing_domains if x in d.nodes]
        assert model.nodes.address(middle.nodes) == ["t1", "x"]
        assert not middle.transit
        assert [not set(middle.nodes).isdisjoint((*f.sources, *f.targets)) for f in flat] == [
            True,
            False,
            False,
        ]
        assert len(request.forwarding_models) == 1
        assert request.forwarding_models[0].routing == "shortest_paths"
        assert request.demands.forwarding == (0, 0)


def test_one_grouped_end_forms_each_branch_without_group_mode(tmp_path: Path) -> None:
    text = """
network:
  nodes: {x: {attrs: {site: east}}, y: {attrs: {site: west}}, t: {}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  d: {source: {nodes: [x, y], group_by: attrs.site}, destination: t, mode: combine, rate: 10}
questions:
  fit: {type: placement, demands: d}
  out: {type: max_flow, source: {nodes: [x, y], group_by: attrs.site}, destination: t, mode: combine}
"""
    for model in _models(tmp_path, text):
        placement, out = ask(model, "fit"), ask(model, "out")
        flows = tuple(_flows(placement.demand_trees[0]))
        assert [f.branch for f in flows] == [("east",), ("west",)]
        assert [model.nodes.address(f.sources) for f in flows] == [["x"], ["y"]]
        assert out.flows is not None and out.flows.pairs == tuple((f.sources, f.targets) for f in flows)
    issue = _refusal(tmp_path, text.split("  out:", 1)[0].replace("{site: west}", "{}"))
    assert any(p.key_path[-1] == "group_by" for p in issue.places)
    assert issue.rule == "missing-fact" and issue.elements == ("y",)


def test_no_retained_demand_endpoint_names_its_field(tmp_path: Path) -> None:
    issue = _refusal(
        tmp_path, _model_text().replace("destination: t", "destination: {match: {attrs.site: missing}}")
    )
    assert issue.rule == "selection-finds-nothing"
    assert issue.places[0].key_path == ("demands", "d", "destination")


@pytest.mark.parametrize("permuted", [False, True])
def test_address_order_keeps_two_before_ten(tmp_path: Path, permuted: bool) -> None:
    text = """
network: {nodes: {s: {}, t: {}}, links: {st: {ends: [s, t], capacity: 1}}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  x: {count: 10, source: s, destination: t, rate: 1}
ROWS
questions: {fit: {type: placement, demands: REFS}}
"""
    refs = "['x[10]', 'x[2]']" if permuted else "['x[2]', 'x[10]']"
    rows = ["  'x[10]': {attrs: {label: ten}}", "  'x[2]': {attrs: {label: two}}"]
    if permuted:
        rows.reverse()
    for model in _models(tmp_path, text.replace("REFS", refs).replace("ROWS", "\n".join(rows))):
        request = ask(model, "fit")
        assert model.demands.address(request.demands.rows) == ["x[2]", "x[10]"]
        assert request.pairs.demand_units(1) == (1, 1)


def test_drains_read_only_the_requested_policy(tmp_path: Path) -> None:
    text = """
network:
  nodes: {l: {}, x: {}, r: {}}
  links: {lx: {ends: [l, x], capacity: 1}, xr: {ends: [x, r], capacity: 1}}
domains:
  left: {nodes: [l, x], drain: {soft: {metric: 10}, hard: exclude}}
  right: {nodes: [x, r], drain: {soft: last_resort, hard: exclude}}
"""
    for model in _models(tmp_path, text):
        left, right, x = map(int, model.nodes.rows(("l", "r", "x")))
        lx = int(model.links.rows(("lx",))[0])
        xr = int(model.links.rows(("xr",))[0])
        assert drain_policy(model, "nodes", x, "hard") == "exclude"
        assert drain_policy(model, "links", lx, "soft", from_=left) == {"metric": 10}
        assert drain_policy(model, "links", xr, "soft", from_=right) == "last_resort"
        with pytest.raises(Refused) as caught:
            drain_policy(model, "links", lx, "soft", from_=x)
        (issue,) = caught.value.refusals
        assert issue.rule == "no-drain-policy"
        assert issue.elements == ("lx (l, x) from x", "left", "right")
        assert tuple(p.key_path for p in issue.places) == (
            ("domains", "left", "drain"),
            ("domains", "right", "drain"),
        )


def test_missing_drain_action_is_not_inferred(tmp_path: Path) -> None:
    text = _model_text().replace(
        "middle: {nodes: x, transit: false}", "middle: {nodes: x, drain: {soft: last_resort}}"
    )
    for model in _models(tmp_path, text):
        x = int(model.nodes.rows(("x",))[0])
        assert drain_policy(model, "nodes", x, "soft") == "last_resort"
        with pytest.raises(Refused) as caught:
            drain_policy(model, "nodes", x, "hard")
        (issue,) = caught.value.refusals
        assert issue.rule == "no-drain-policy"
        assert issue.elements == ("x", "middle")
        assert issue.places[0].key_path == ("domains", "middle", "drain")


def test_scope_loads_attach_by_identity_and_scale_at_quantum(tmp_path: Path) -> None:
    model, _ = _models(tmp_path, _mesh_text())
    request = ask(model, "fit")
    keys: tuple[ScopeKey, ...] = (
        ("domain", "backbone"),
        ("mesh", "backbone/bronze"),
        ("mesh", "backbone/gold"),
        ("mesh", "backbone/silver"),
    )
    counts = np.asarray([[1200, 800, 1200, 0]], dtype=np.int64)
    scoped = np.asarray([[[0, 0, 0], [0, 0, 1200], [1200, 0, 0], [400, 0, 400]]], dtype=np.int64)
    reverse = np.asarray([[[0, 0, 0], [0, 1200, 0], [0, 0, 0], [0, 400, 0]]], dtype=np.int64)
    zeros = np.zeros_like(counts)
    offered = np.asarray([[1200, 800, 2000, 400]], dtype=np.int64)
    lost = offered - counts
    result_study = ResultStudy(
        None,
        ("ok",),
        offered,
        counts,
        lost,
        zeros,
        zeros,
        scoped.sum(axis=1),
        reverse.sum(axis=1),
        (),
        (),
        (),
        (),
        load_scopes=keys,
        leaves=request.leaves,
        leaf_amounts=one_leaf_per_demand(
            request, offered=offered, delivered=counts, lost_capacity=lost, lost_path=zeros, excused=zeros
        ),
        scope_from_a=scoped,
        scope_from_b=reverse,
        state=0,
    )
    result = Result(request.token, Fraction(1, 4), (result_study,))
    (study,) = attach(model, request, result).studies
    assert study.scopes == keys
    assert study.scope_of == (2, 3, 1, 0)
    assert study.value("delivered", 0, scope=keys[1]) == 300
    assert [study.value("lost_capacity", 0, scope=key) for key in keys] == [100, 200, 0, 0]
    assert study.loads(0, [0, 1, 2], scope=keys[3]) == [
        {0: 100, 1: 0},
        {1: 0, 2: 100},
        {0: 100, 2: 0},
    ]
    assert study.loads(0, [0, 1, 2]) == [{0: 400, 1: 0}, {1: 0, 2: 400}, {0: 400, 2: 0}]
    with pytest.raises(ValueError, match="do not sum"):
        attach(
            model,
            request,
            replace(result, studies=(replace(result_study, scope_from_a=np.zeros_like(scoped)),)),
        )


@pytest.mark.parametrize(
    ("body", "rule", "message"),
    [
        ("forwarding: SHORTEST_PATHS_ECMP", "type", "domains 'left' forwarding must be a map"),
        (
            "forwarding: {routing: {type: shortest_paths}}",
            "type",
            "domains 'left' forwarding.routing: invalid value {'type': 'shortest_paths'}",
        ),
        (
            "forwarding: {routing: centralized_te, tunnel_count: 16}",
            "unknown-key",
            "domains 'left': undeclared field 'forwarding.tunnel_count'",
        ),
        (
            "forwarding: {routing: shortest_paths, weight_basis: capacity}",
            "unknown-key",
            "domains 'left': undeclared field 'forwarding.weight_basis'",
        ),
        (
            "forwarding: {routing: shortest_paths, admission: lossless}",
            "type",
            "domains 'left' forwarding.admission: invalid value 'lossless'. Write one of: controlled, none",
        ),
        (
            "forwarding: {routing: pinned, routes: {r: {head: s, edges: [st]}}}",
            "unknown-key",
            "domains 'left': undeclared field 'forwarding.routes.edges'",
        ),
        (
            "forwarding: {routing: pinned, routes: {r: {head: s, support: p}}, "
            "supports: {p: {edges: [{link: st, direction: forward}]}}}",
            "unknown-key",
            "domains 'left': undeclared field 'forwarding.supports.edges.direction'",
        ),
    ],
)
def test_other_forwarding_spellings_are_ordinary_refusals(
    tmp_path: Path, body: str, rule: str, message: str
) -> None:
    issue = _refusal(tmp_path, _model_text().replace("forwarding: {routing: shortest_paths}", body, 1))
    # Missing fields can be reported on the enclosing value, but never on the question.
    assert (issue.rule, issue.message) == (rule, message)
    assert issue.places[0].key_path[:3] == ("domains", "left", "forwarding")


def test_weight_and_support_identify_the_sending_node_not_end_order(tmp_path: Path) -> None:
    base = _model_text()
    weighted = """{routing: shortest_paths, allocation: weighted, edge_weights: v,
          weights: {v: {entries: [{router: s, link: st, value: 3}]}}}"""
    pinned = """{routing: pinned, routes: {r: {head: s, support: p}},
          supports: {p: {edges: [{link: st, from: s}]}}}"""
    for policy in (weighted, pinned):
        for ends in ("[s, t]", "[t, s]"):
            text = base.replace("ends: [s, t]", f"ends: {ends}").replace(
                "{routing: shortest_paths}", policy, 1
            )
            for model in _models(tmp_path, text):
                (forwarding,) = ask(model, "fit").forwarding_models
                if forwarding.routing == "pinned":
                    (hop,) = forwarding.supports["p"].edges
                    assert forwarding.routes["r"].support == "p"
                else:
                    ((hop, weight),) = forwarding.weights["v"].entries
                    assert weight == 3
                assert model.nodes.addresses[hop.from_] == "s"
                assert model.links.addresses[hop.link] == "st"


def test_controller_groups_use_their_router_and_explicit_device_sets(tmp_path: Path) -> None:
    policy = """{routing: wcmp_controller, scope: group, igp_domain: {nodes: s}, bgp_edge: {nodes: t},
          forwarding_groups: {g: {router: s, groups: [{children: [{link: st, share: 4}]}]}}}"""
    text = _model_text().replace("{routing: shortest_paths}", policy, 1)
    for model in _models(tmp_path, text):
        (forwarding,) = ask(model, "fit").forwarding_models
        wc = forwarding.wcmp_controller
        assert wc is not None and wc.scope == "group"
        assert model.nodes.address(wc.igp_domain) == ["s"]
        assert model.nodes.address(wc.bgp_edge) == ["t"]
        group = forwarding.forwarding_groups["g"]
        leaf = group.groups[0].children[0]
        assert leaf.edge is not None and leaf.edge.from_ == group.router and leaf.share == 4
    issue = _refusal(
        tmp_path, text.replace("link: st, share:", "link: {link: st, from: t}, share:"), question="fit"
    )
    assert issue.rule == "not-its-end" and issue.places[0].key_path[-1] == "from"


@pytest.mark.parametrize("allocation", ["equal", "optimized"])
def test_mesh_pooling_request_is_controlled_by_source_allocation(tmp_path: Path, allocation: str) -> None:
    text = f"""
network:
  nodes: {{s1: {{}}, s2: {{}}, t: {{}}}}
  links: {{a: {{ends: [s1, t], capacity: 2}}, b: {{ends: [s2, t], capacity: 10}}}}
domains:
  net:
    nodes: '**'
    meshes:
      m:
        demands: d
        count: 16
        routing: centralized_te
        source_allocation: {allocation}
        prefer_headroom: true
demands: {{d: {{source: [s1, s2], destination: t, rate: 12, mode: combine}}}}
questions: {{fit: {{type: placement, demands: d}}}}
"""
    for model in _models(tmp_path, text):
        request = ask(model, "fit")
        (policy,) = request.forwarding_models
        (flow,) = request.demand_trees
        assert isinstance(flow, DemandFlow)
        assert model.nodes.address(flow.sources) == ["s1", "s2"]
        assert model.nodes.address(flow.targets) == ["t"]
        assert policy.count == 16 and policy.options["source_allocation"] == allocation
        assert policy.options["prefer_headroom"] is True


@pytest.mark.parametrize(
    ("old", "new", "rule", "message"),
    [
        (
            "source: s, destination: t, rate: 10",
            "source: s, target: t, rate: 10",
            "unknown-key",
            "demand 'd': undeclared field 'target'",
        ),
        (
            "rate: 10}",
            "rate: 10, forwarding: SHORTEST_PATHS_ECMP}",
            "unknown-key",
            "demand 'd': undeclared field 'forwarding'",
        ),
        (
            "rate: 10}",
            "rate: 10, admission: none}",
            "unknown-key",
            "demand 'd': undeclared field 'admission'",
        ),
        (
            "demands: d}",
            "demands: d, forwarding: {routing: shortest_paths}}",
            "unknown-key",
            "question 'fit': undeclared field 'forwarding.routing'",
        ),
        (
            "demands: d}",
            "demands: d, admission: none}",
            "unknown-key",
            "question 'fit': undeclared field 'admission'",
        ),
        (
            "demands: d}",
            "demands: d, forwarding: {table: cut, admission: lossy}}",
            "unknown-key",
            "question 'fit': undeclared field 'forwarding.admission'",
        ),
        (
            "rate: 10}",
            "rate: 10, group_mode: flatten}",
            "type",
            "demand 'd' group_mode: invalid value 'flatten'. Write one of: per_group, group_pairwise",
        ),
        ("questions:", "routing: {peers: {}}\nquestions:", "unknown-key", "undeclared section 'routing'"),
        (
            "nodes: x, transit: false",
            "nodes: x, prefer: []",
            "unknown-key",
            "domains 'middle': undeclared field 'prefer'",
        ),
        (
            "nodes: x, transit: false",
            "nodes: x, exports: []",
            "unknown-key",
            "domains 'middle': undeclared field 'exports'",
        ),
    ],
)
def test_other_model_spellings_are_refused_in_both_input_forms(
    tmp_path: Path, old: str, new: str, rule: str, message: str
) -> None:
    issue = _refusal(tmp_path, _model_text().replace(old, new))
    assert (issue.rule, issue.message) == (rule, message)


def test_several_carrying_domains_name_both_with_no_forwarding(tmp_path: Path) -> None:
    text = _model_text().replace("nodes: s, forwarding:", "nodes: [s, x], forwarding:")
    text = text.replace(
        "middle: {nodes: x, transit: false}", "middle: {nodes: [s, t], forwarding: {routing: shortest_paths}}"
    )
    text = text.replace("  right: {nodes: t, forwarding: {routing: shortest_paths}}\n", "")
    issue = _refusal(tmp_path, text, question="fit")
    assert issue.rule == "no-forwarding"
    assert issue.elements == ("d", "left", "middle")
    assert issue.places[0].key_path == ("demands", "d", "source")


def test_overlap_in_transit_domains_is_preserved_in_the_request(tmp_path: Path) -> None:
    text = _model_text().replace(
        "  middle: {nodes: x, transit: false}", "  middle: {nodes: [x, t], transit: false}"
    )
    text = text.replace(
        "  right: {nodes: t, forwarding: {routing: shortest_paths}}",
        "  right: {nodes: [s, x], transit: true}",
    )
    text = text.replace("  left: {nodes: s, forwarding: {routing: shortest_paths}}\n", "")
    text = text.replace(
        "right: {nodes: [s, x], transit: true}",
        "right: {nodes: [s, x], transit: true, forwarding: {routing: shortest_paths}}",
    )
    for model in _models(tmp_path, text):
        request = ask(model, "fit")
        x = int(model.nodes.rows(("x",))[0])
        assert [domain.transit for domain in request.network.routing_domains if x in domain.nodes] == [
            False,
            True,
        ]


@pytest.mark.parametrize("priority", ["", ", priority: 0"])
@pytest.mark.parametrize("mesh", [False, True])
def test_mixed_admissions_in_one_priority_are_refused(tmp_path: Path, priority: str, mesh: bool) -> None:
    text = f"""
network: {{nodes: {{s: {{}}, t: {{}}}}}}
domains:
  net:
    nodes: '**'
    forwarding: {{routing: shortest_paths, admission: none}}
    meshes:
      gold: {{demands: web, count: 1, routing: centralized_te}}
demands:
  web: {{source: s, destination: t, rate: 1{priority}}}
  search: {{source: s, destination: t, rate: 1{priority}}}
questions: {{fit: {{type: placement, demands: '**'}}}}
"""
    if mesh:
        text = text.replace(
            "demands:\n  web",
            (
                "      silver: {demands: search, count: 1, routing: centralized_te, admission: none}\n"
                "demands:\n  web"
            ),
        )
    issue = _refusal(tmp_path, text, question="fit")
    assert issue.rule == "rule-refused"
    none_at = "mesh 'net/silver'" if mesh else "default forwarding of 'net'"
    assert issue.elements == ("search", "web", "net/silver" if mesh else "net", "net/gold")
    assert issue.message == (
        f"Priority 0 mixes admissions: demand 'search' uses none from {none_at}; "
        "demand 'web' uses controlled from mesh 'net/gold'"
    )
    assert tuple(place.key_path for place in issue.places) == (
        ("domains", "net", "meshes", "silver", "admission")
        if mesh
        else ("domains", "net", "forwarding", "admission"),
        ("domains", "net", "meshes", "gold"),
    )


@pytest.mark.parametrize(("old", "new"), [("lossy", "none"), ("lossless", "controlled")])
def test_other_admission_values_are_invalid_values(tmp_path: Path, old: str, new: str) -> None:
    text = _model_text().replace("routing: shortest_paths", f"routing: shortest_paths, admission: {old}", 1)
    issue = _refusal(tmp_path, text, question="fit")
    assert issue.rule == "type"
    assert (
        issue.message
        == f"domains 'left' forwarding.admission: invalid value {old!r}. Write one of: controlled, none"
    )
    assert issue.places[0].key_path == ("domains", "left", "forwarding", "admission")
    for model in _models(tmp_path, text.replace(f"admission: {old}", f"admission: {new}")):
        assert ask(model, "fit").forwarding_models[0].admission == new


def test_rule_supplied_scale_multiplies_and_keeps_both_origins(tmp_path: Path) -> None:
    text = """
network: {nodes: {s: {}, t: {}}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  set:
    demands: {d: {source: s, destination: t, rate: 10, scale: 3}}
rules:
  - {demands: set, set: {scale: 2}}
questions: {fit: {type: placement, demands: set}}
"""
    for model in _models(tmp_path, text):
        request = ask(model, "fit")
        assert request.demands.scale == (6,)
        assert request.pairs.demand_units(1) == (60,)
        scale = model.demands.effective("scale")
        row = int(request.demands.rows[0])
        assert scale.value.value_at(row) == 6
        assert {model.place(int(place)).key_path for place in scale.places.targets_at(row)} == {
            ("rules", Index(0), "set", "scale"),
            ("demands", "set", "demands", "d", "scale"),
        }


@pytest.mark.parametrize(
    ("forwarding", "rule", "path"),
    [
        pytest.param(
            "{routing: pinned, routes: {r: {nodes: [a, zz, t]}}}",
            "name-does-not-resolve",
            ("routes", "r", "nodes", Index(1)),
            id="route-node-unknown",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {nodes: [a]}}}",
            "shape",
            ("routes", "r", "nodes"),
            id="route-one-node",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, nodes: [a, b, t]}}}",
            "rule-refused",
            ("routes", "r", "head"),
            id="route-nodes-with-head",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {nodes: [a, b], links: [ab]}}}",
            "shape",
            ("routes", "r"),
            id="route-two-kinds",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {links: []}}}",
            "shape",
            ("routes", "r", "links"),
            id="route-no-links",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, links: [ab, bt]}}}",
            "rule-refused",
            ("routes", "r", "head"),
            id="route-links-with-head",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: t, links: [ab]}}}",
            "not-its-end",
            ("routes", "r", "head"),
            id="route-head-not-an-end",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {links: [ab]}}}",
            "presence",
            ("routes", "r"),
            id="route-one-link-no-head",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, links: [zz]}}}",
            "name-does-not-resolve",
            ("routes", "r", "links", Index(0)),
            id="route-unknown-link",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, links: [{link: ab, from: t}]}}}",
            "not-its-end",
            ("routes", "r", "links", Index(0), "from"),
            id="route-link-from-not-end",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, links: [{link: ab, from: a, to: t}]}}}",
            "not-its-end",
            ("routes", "r", "links", Index(0), "to"),
            id="route-link-to-not-end",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, links: [p]}}}",
            "names-two",
            ("routes", "r", "links", Index(0)),
            id="route-link-two-members",
        ),
        pytest.param(
            "{routing: pinned, routes: {}}",
            "presence",
            (),
            id="pinned-no-routes",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, support: s}}}",
            "name-does-not-resolve",
            ("routes", "r", "support"),
            id="pinned-unknown-support",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {nodes: [a, b, t]}}, supports: {s: {edges: [{link: ab, from:"
            " a}]}}}",
            "unknown-key",
            ("supports", "s"),
            id="unused-support",
        ),
        pytest.param(
            "{routing: pinned, routes: {r: {head: a, support: s}}, supports: {s: {edges: []}}}",
            "presence",
            ("supports", "s", "edges"),
            id="empty-support",
        ),
        pytest.param(
            "{routing: shortest_paths, allocation: weighted, edge_weights: v}",
            "name-does-not-resolve",
            ("edge_weights",),
            id="unknown-weights",
        ),
        pytest.param(
            "{routing: shortest_paths, allocation: weighted, weights: {v: {entries: [{router: a, link:"
            " ab, value: 2}]}}}",
            "unknown-key",
            ("weights", "v"),
            id="unused-weights",
        ),
        pytest.param(
            "{routing: shortest_paths, allocation: weighted, edge_weights: v, weights: {v: {entries:"
            " [{router: t, link: ab, value: 2}]}}}",
            "not-its-end",
            ("weights", "v", "entries", Index(0), "link"),
            id="weight-link-not-router's",
        ),
        pytest.param(
            "{routing: shortest_paths, edge_weights: v, weights: {v: {entries: [{router: a, link: ab,"
            " value: 2}]}}}",
            "unknown-key",
            ("edge_weights",),
            id="edge_weights-equal",
        ),
        pytest.param(
            "{routing: wcmp_controller, bgp_edge: {nodes: [a, t]}}",
            "presence",
            (),
            id="wcmp-no-igp",
        ),
        pytest.param(
            "{routing: wcmp_controller, igp_domain: {nodes: [], }, bgp_edge: {nodes: [a, t]}}",
            "wrong-kind",
            ("igp_domain",),
            id="wcmp-empty-igp",
        ),
        pytest.param(
            "{routing: wcmp_controller, igp_domain: {nodes: [a, b]}, bgp_edge: {nodes: [a, t]}}",
            "rule-refused",
            ("bgp_edge",),
            id="wcmp-overlap",
        ),
        pytest.param(
            "{routing: wcmp_controller, igp_domain: {nodes: [b]}, bgp_edge: {nodes: [a, t]},"
            " forwarding_groups: {g: {router: a, groups: [{link: ab}]}, h: {router: a, groups: [{link:"
            " ab}]}}}",
            "rule-refused",
            ("forwarding_groups", "h"),
            id="wcmp-two-groups-one-router",
        ),
        pytest.param(
            "{routing: wcmp_controller, igp_domain: {nodes: [b]}, bgp_edge: {nodes: [a, t]},"
            " forwarding_groups: {g: {router: a, groups: [{link: ab, children: [{link: ab}]}]}}}",
            "shape",
            ("forwarding_groups", "g", "groups", Index(0)),
            id="group-link-and-children",
        ),
        pytest.param(
            "{routing: wcmp_controller, igp_domain: {nodes: [b]}, bgp_edge: {nodes: [a, t]},"
            " forwarding_groups: {g: {router: a, groups: []}}}",
            "shape",
            ("forwarding_groups", "g", "groups"),
            id="group-empty",
        ),
        pytest.param(
            "{routing: wcmp_controller, igp_domain: {nodes: [b]}, bgp_edge: {nodes: [a, t]},"
            " forwarding_groups: {g: {router: a, groups: [{link: {link: ab, from: b}}]}}}",
            "not-its-end",
            ("forwarding_groups", "g", "groups", Index(0), "link", "from"),
            id="group-leaf-from-other",
        ),
        pytest.param(
            None,
            "presence",
            ("meshes", "m"),
            id="mesh-no-count",
        ),
    ],
)
def test_forwarding_reader_refuses_invalid_operands(
    tmp_path: Path, forwarding: str | None, rule: str, path: tuple[str | Index, ...]
) -> None:
    text = """
network:
  nodes: {a: {}, b: {}, t: {}}
  links:
    ab: {ends: [a, b], capacity: 10}
    bt: {ends: [b, t], capacity: 10}
    p: {ends: [a, t], capacity: 10, count: 2}
domains:
  net: {nodes: '**', FWD}
demands:
  d: {source: a, destination: t, rate: 1}
questions: {fit: {type: placement, demands: d}}
"""
    if forwarding is None:
        issue = _refusal(tmp_path, text.replace("FWD", "meshes: {m: {routing: centralized_te, demands: d}}"))
        prefix = ("domains", "net")
    else:
        issue = _refusal(tmp_path, text.replace("FWD", f"forwarding: {forwarding}"), question="fit")
        prefix = ("domains", "net", "forwarding")
    assert issue.rule == rule
    assert issue.places[0].key_path == (*prefix, *path)

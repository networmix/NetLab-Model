from __future__ import annotations

import re
from fractions import Fraction
from pathlib import Path

import pytest
from _composition_inputs import compose_files

from netlab_model import (
    Absent,
    Index,
    Model,
    Place,
    Refused,
    Request,
    ask,
    build_model,
    read_model,
    write_model,
)

EXAMPLE = Path(__file__).parent / "data" / "three_node.yaml"


def _write(tmp_path: Path, text: str, filename: str = "question.yaml") -> Path:
    path = tmp_path / filename
    path.write_text(text, encoding="utf-8")
    return path


def _wire_keys(request: Request) -> list[tuple[str, str, str]]:
    cols = request.network
    return list(
        zip(
            request.model.links.address(cols.link_rows),
            request.model.nodes.address(cols.a),
            request.model.nodes.address(cols.b),
            strict=True,
        )
    )


def test_three_node_request(tmp_path: Path) -> None:
    a = _write(
        tmp_path,
        "network: {nodes: {A: {}, B: {}}, links: {ab-small: {ends: [A, B], capacity: 4}}}",
        "left.yaml",
    )
    b = _write(
        tmp_path,
        """network:
  nodes: {C: {}}
  links:
    ab-large: {ends: [B, A], capacity: 6}
    bc: {ends: [B, C], capacity: 8}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {ac: {source: A, destination: C, rate: 9}}
questions: {fit: {type: placement, demands: ac}}
""",
        "right.yaml",
    )
    original = ask(read_model(EXAMPLE), "fit")
    for paths in ([EXAMPLE], [a, b], [b, a]):
        model = compose_files(paths)
        request = ask(model, "fit")
        assert request == original and request.token is not original.token
        assert request.model is model
        assert (request.question, request.type, request.solver) == (
            "fit",
            "placement",
            "netgraph",
        )
        network = request.network
        assert network.link_rows.tolist() == [0, 1, 2]
        assert network.leaves.tolist() == [0, 1, 2]
        assert network.a.tolist() == [0, 0, 1]
        assert network.b.tolist() == [1, 1, 2]
        assert network.capacity.from_a.decode([0, 1, 2]) == [6, 4, 8]
        assert network.capacity.from_b.decode([0, 1, 2]) == [6, 4, 8]
        assert network.metric.from_a.decode([0, 1, 2]) == [1, 1, 1]
        assert network.metric.from_b.decode([0, 1, 2]) == [1, 1, 1]
        assert (network.units.rate, network.units.resolution, network.units.precision) == (
            "Gb/s",
            "auto",
            Fraction(1, 1000),
        )
        assert request.demands.rows.tolist() == [0]
        assert request.demands.source.targets.tolist() == [0]
        assert request.demands.destination.targets.tolist() == [2]
        assert request.demands.rate.decode([0]) == [9]
        assert request.demands.priority.decode([0]) == [0]
        assert request.demands.mode == request.demands.group_mode == (Absent(),)
        assert request.demands.forwarding == (0,)
        assert request.forwarding is None
        assert request.forwarding_models[0].routing == "shortest_paths"
        assert request.forwarding_models[0].admission == "controlled"
        assert tuple(state.tasks for state in request.states) == ((),)
        study = request.studies[0]
        assert (study.name, study.kind, study.iterations, study.seed) == (None, "exact", None, None)
        assert study.cases is not None
        assert study.cases.nodes.offsets.tolist() == study.cases.links.offsets.tolist() == [0, 0]


def test_unwritten_link_capacity_refuses_the_model_before_placement(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    assert ask(read_model(EXAMPLE), "fit").network.capacity.from_a.decode([1]) == [4]
    assert ask(read_model(EXAMPLE), "fit").network.capacity.from_b.decode([1]) == [4]
    path = _write(tmp_path, text.replace(", capacity: 8", ""))
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "presence"
    assert issue.message == "Write capacity on this forwarding link"
    assert issue.elements == ("bc (B, C)",)
    assert issue.places == (Place(str(path), 6, 9, ("network", "links", "bc")),)
    path = _write(tmp_path, text.replace(", capacity: 4", "").replace(", capacity: 8", ""))
    with pytest.raises(Refused) as error:
        read_model(path)
    assert [(issue.rule, issue.elements) for issue in error.value.refusals] == [
        ("presence", ("ab-small (A, B)",)),
        ("presence", ("bc (B, C)",)),
    ]


@pytest.mark.parametrize(
    ("path", "value", "allowed"),
    [
        (("units", "rate"), "Gbps", "kb/s, Mb/s, Gb/s, Tb/s"),
        (("demands", "d", "mode"), "pairs", "pairwise, combine"),
        (("demands", "d", "group_mode"), "per_pair", "per_group, group_pairwise"),
    ],
)
def test_option_refusals_list_allowed_words(path: tuple[str, ...], value: str, allowed: str) -> None:
    key = path[-1]
    document: dict[str, object]
    if path[0] == "units":
        document = {"units": {key: value}}
    elif path[0] == "questions":
        document = {"questions": {"q": {"type": "placement", key: value}}}
    else:
        document = {"demands": {"d": {"source": "A", "destination": "B", "rate": 1, key: value}}}
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "type"
    assert issue.places[0].key_path == path
    assert repr(value) in issue.message
    if key == "workers":
        assert issue.message.endswith("Write auto or a positive whole number")
    else:
        assert issue.message.endswith(f"Write one of: {allowed}")


@pytest.mark.parametrize(
    ("line", "replacement", "scope", "key", "value"),
    [
        ("questions:", "units: {rate: Mb/s}\nquestions:", "units", "rate", "Mb/s"),
        ("questions:", "units: {resolution: 1}\nquestions:", "units", "resolution", 1),
        (
            "routing: shortest_paths",
            "routing: shortest_paths, allocation: optimized",
            "domain",
            "source_allocation",
            "optimized",
        ),
    ],
)
def test_written_request_options(
    tmp_path: Path, line: str, replacement: str, scope: str, key: str, value: str | int
) -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    model = read_model(_write(tmp_path, text.replace(line, replacement)))
    assert read_model(_write(tmp_path, write_model(model), "written.yaml")) == model
    request = ask(model, "fit")
    if scope == "units":
        assert getattr(request.network.units, key) == value
    else:
        assert request.forwarding is None
        assert request.forwarding_models[0].options[key] == value


def test_request_refusal_is_distinct_from_bad_input(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    with pytest.raises(Refused, match="must state rate"):
        read_model(_write(tmp_path, text.replace(", rate: 9", "")))
    assert ask(read_model(EXAMPLE), "fit").demands.rate.decode([0]) == [9]


@pytest.mark.parametrize(
    ("original", "changed", "field", "place"),
    [
        ("capacity: 4", "capacity: -4", "capacity", (4, 40, ("network", "links", "ab-small", "capacity"))),
        ("rate: 9", "rate: -5", "rate", (9, 41, ("demands", "ac", "rate"))),
    ],
)
def test_negative_amounts_refused_at_read(
    tmp_path: Path, original: str, changed: str, field: str, place: tuple[int, int, tuple[str, ...]]
) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace(original, changed)
    path = _write(tmp_path, text)
    with pytest.raises(Refused, match=f"{field} must be a nonnegative number") as error:
        read_model(path)
    assert len(error.value.refusals) == 1
    refusal = error.value.refusals[0]
    assert refusal.rule == "range" and refusal.places == (Place(str(path), *place),)
    assert ask(read_model(EXAMPLE), "fit").demands.rate.decode([0]) == [9]


@pytest.mark.parametrize("metric", [0, 1.5])
def test_metric_range_at_read(tmp_path: Path, metric: float) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace("capacity: 4}", f"capacity: 4, metric: {metric}}}")
    path = _write(tmp_path, text)
    if metric == 0:
        request = ask(read_model(path), "fit")
        assert request.network.metric.from_a.decode([1]) == [0]
        assert request.network.metric.from_b.decode([1]) == [0]
    else:
        with pytest.raises(Refused) as error:
            read_model(path)
        assert error.value.refusals[0].rule == "range"
        assert error.value.refusals[0].places == (
            Place(str(path), 4, 51, ("network", "links", "ab-small", "metric")),
        )
    assert ask(read_model(EXAMPLE), "fit").network.metric.from_a.decode([0, 1, 2]) == [1, 1, 1]
    assert ask(read_model(EXAMPLE), "fit").network.metric.from_b.decode([0, 1, 2]) == [1, 1, 1]


def test_stated_zero_capacity_reaches_the_request(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace("capacity: 4", "capacity: 0")
    request = ask(read_model(_write(tmp_path, text)), "fit")
    assert _wire_keys(request)[1] == ("ab-small", "A", "B")
    assert request.network.capacity.from_a.decode([0, 1, 2]) == [6, 0, 8]
    assert request.network.capacity.from_b.decode([0, 1, 2]) == [6, 0, 8]


def test_request_orders_members_before_ends(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """network:
  nodes: {A: {}, B: {}, C: {}, P: {count: 2, nodes: {a: {count: 2}, z: {}}}}
  links:
    z: {ends: [A, B], capacity: 1}
    cross: {ends: ['P/z', 'P[1]/a'], capacity: 1}
    a: {ends: [B, C], capacity: 1}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: A, destination: C, rate: 1}}
questions: {fit: {type: placement, demands: d}}
""",
    )
    request = ask(read_model(path), "fit")
    assert _wire_keys(request) == [
        ("a", "B", "C"),
        ("cross", "P[1]/a[1]", "P[1]/z"),
        ("cross", "P[1]/a[1]", "P[2]/z"),
        ("cross", "P[1]/a[2]", "P[1]/z"),
        ("cross", "P[1]/a[2]", "P[2]/z"),
        ("z", "A", "B"),
    ]
    assert request.network.a.tolist() == [1, 4, 4, 5, 5, 0]
    assert request.network.b.tolist() == [2, 6, 10, 6, 10, 1]


def test_invalid_end_place_keeps_index(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "network: {nodes: {A: {}, B: {}}, links: {w: {ends: [A, C], capacity: 10}}}",
    )
    with pytest.raises(Refused) as error:
        read_model(path)
    assert error.value.refusals[0].places == (
        Place(str(path), 1, 56, ("network", "links", "w", "ends", Index(1))),
    )
    path.write_text(path.read_text(encoding="utf-8").replace("[A, C]", "[A, B]"), encoding="utf-8")
    assert read_model(path).links[0]["end_b"] == "B"


@pytest.mark.parametrize("link", ["xt", "X1|T|0", "T|X1|0", "xt (X1, T)", "xt (T, X1)"])
def test_forwarding_groups_bind_a_record_address_and_refuse_other_link_text(link: str) -> None:
    def placement(ends: tuple[str, str]) -> Model:
        return build_model(
            {
                "network": {"nodes": {"X1": {}, "T": {}}, "links": {"xt": {"ends": ends, "capacity": 10}}},
                "domains": {
                    "inside": {
                        "nodes": "X1",
                        "forwarding": {
                            "routing": "wcmp_controller",
                            "scope": "group",
                            "igp_domain": {"nodes": "X1"},
                            "bgp_edge": {"nodes": "T"},
                            "forwarding_groups": {
                                "hop": {"router": "X1", "groups": [{"children": [{"link": link}]}]}
                            },
                        },
                    },
                },
                "demands": {"d": {"source": "X1", "destination": "T", "rate": 1}},
                "questions": {"fit": {"type": "placement", "demands": "d"}},
            }
        )

    first = placement(("X1", "T"))
    if link != "xt":
        with pytest.raises(
            Refused, match=f"Write an existing link address, got {re.escape(repr(link))}"
        ) as error:
            ask(first, "fit")
        assert error.value.refusals[0].rule == "name-does-not-resolve"
        return
    second = placement(("T", "X1"))
    assert first == second
    for model in (first, second):
        (forwarding,) = ask(model, "fit").forwarding_models
        group = forwarding.forwarding_groups["hop"]
        assert model.nodes.address([group.router]) == ["X1"]
        edge = group.groups[0].children[0].edge
        assert edge is not None
        assert model.links.address([edge.link]) == ["xt"]
        assert model.nodes.address([edge.from_]) == ["X1"]


@pytest.mark.parametrize("definition", ["routes", "supports", "weights"])
def test_directed_link_definitions_use_sender_for_both_end_spellings(definition: str) -> None:
    edge = {"link": "chosen", "from": "X1"}
    forwarding: dict[str, object] = {"routing": "pinned"}
    if definition == "routes":
        forwarding["routes"] = {"path": {"head": "X1", "links": ["chosen"]}}
    elif definition == "supports":
        forwarding["routes"] = {"path": {"head": "X1", "support": "dag"}}
        forwarding["supports"] = {"dag": {"edges": [edge]}}
    else:
        forwarding.update(routing="shortest_paths", allocation="weighted", edge_weights="w")
        forwarding["weights"] = {"w": {"entries": [{"router": "X1", "link": "chosen", "value": 1}]}}
    first, second = (
        build_model(
            {
                "network": {
                    "nodes": {"X1": {}, "T": {}},
                    "links": {
                        "chosen": {"ends": ends, "capacity": 10},
                        "other": {"ends": ["T", "X1"], "capacity": 10},
                    },
                },
                "domains": {"net": {"nodes": "**", "forwarding": forwarding}},
                "demands": {"d": {"source": "X1", "destination": "T", "rate": 3}},
                "questions": {"q": {"type": "placement", "demands": "d"}},
            }
        )
        for ends in (("X1", "T"), ("T", "X1"))
    )
    assert first == second
    for model in (first, second):
        (resolved,) = ask(model, "q").forwarding_models
        if definition == "routes":
            route = resolved.routes["path"]
            assert route.links is not None and route.head is not None
            (wire,) = route.links
            sender = route.head
        else:
            if definition == "supports":
                assert resolved.routes["path"].support == "dag"
                (hop,) = resolved.supports["dag"].edges
            else:
                ((hop, weight),) = resolved.weights["w"].entries
                assert weight == 1
            wire, sender = hop.link, hop.from_
        assert model.links.address([wire]) == ["chosen"]
        assert model.nodes.address([sender]) == ["X1"]


def test_weights_name_the_declared_sender_independent_of_numeric_address_order() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"r": {"count": 10}},
                "links": {
                    "large": {"ends": ["r[10]", "r[2]"], "capacity": 30},
                    "small": {"ends": ["r[2]", "r[10]"], "capacity": 10},
                },
            },
            "domains": {
                "net": {
                    "nodes": "**",
                    "forwarding": {
                        "routing": "shortest_paths",
                        "allocation": "weighted",
                        "edge_weights": "split",
                        "weights": {
                            "split": {
                                "entries": [
                                    {"router": "r[2]", "link": "large", "value": 3},
                                    {"router": "r[2]", "link": "small", "value": 1},
                                ]
                            }
                        },
                    },
                },
            },
            "demands": {"d": {"source": "r[2]", "destination": "r[10]", "rate": 40}},
            "questions": {"q": {"type": "placement", "demands": "d"}},
        }
    )
    request = ask(model, "q")
    (resolved,) = request.forwarding_models
    assert [
        (model.links.address([edge.link])[0], model.nodes.address([edge.from_])[0], weight)
        for edge, weight in resolved.weights["split"].entries
    ] == [("large", "r[2]", 3), ("small", "r[2]", 1)]
    assert model.nodes.address(request.network.a) == ["r[2]", "r[2]"]
    assert model.nodes.address(request.network.b) == ["r[10]", "r[10]"]

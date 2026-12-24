"""A sending node identifies a direction of one concrete wire."""

from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _answer_inputs import zero_deliveries
from _case_labels import case_labels

import netlab_model as n

_DIRECTIONS = Path(__file__).parent / "data" / "directions.yaml"


def _doors(document: dict[str, Any], tmp_path: Path) -> tuple[n.Model, n.Model]:
    source = tmp_path / "input.yaml"
    source.write_text(yaml.safe_dump(document, sort_keys=False))
    written, built = n.read_model(source), n.build_model(document)
    assert written == built
    return written, built


def _refusal(
    document: dict[str, Any],
    tmp_path: Path,
    path: tuple[str | n.Index, ...],
    rule: str,
    *messages: str,
    question: str | None = None,
) -> None:
    source = tmp_path / "refused.yaml"
    source.write_text(yaml.safe_dump(document, sort_keys=False))
    issues: list[n.Refusal] = []
    for load in (lambda: n.read_model(source), lambda: n.build_model(document)):
        with pytest.raises(n.Refused) as refused:
            model = load()
            if question is not None:
                n.ask(model, question)
        (issue,) = refused.value.refusals
        assert issue.rule == rule
        assert issue.places[0].key_path == path
        assert all(message in issue.message for message in messages)
        issues.append(issue)
    assert issues[0].message == issues[1].message
    assert issues[0].elements == issues[1].elements


def _link() -> dict[str, Any]:
    return {
        "network": {
            "nodes": {"a": {}, "b": {}, "x": {}},
            "links": {"ab": {"ends": ["b", "a"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "questions": {"fit": {"type": "placement", "demands": "d"}},
    }


def _location(*path: str) -> tuple[str, ...]:
    return ("network", "links", *path)


def test_directions_example_reaches_the_engine_by_sender(tmp_path: Path) -> None:
    """Check directional inputs and how the attached study reads the resulting loads."""
    doc = cast(dict[str, Any], yaml.safe_load(_DIRECTIONS.read_text()))
    expected_request = {
        "sat-down": {"GW": (0, 1), "SAT": (100, 1)},
        "te-asym": {"X": (100, 10), "Y": (100, 30)},
        "xz": {"X": (100, 10), "Z": (100, 10)},
        "zy": {"Y": (100, 10), "Z": (100, 10)},
    }
    # SAT can deliver 100 of 150 and GW has no route. X takes the metric-10 direct
    # wire; Y takes the two metric-10 wires rather than the metric-30 reverse.
    expected_loads = {
        "sat-down": {"GW": 0, "SAT": 100},
        "te-asym": {"X": 50, "Y": 0},
        "xz": {"X": 0, "Z": 50},
        "zy": {"Y": 50, "Z": 0},
    }
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        network = request.network
        transfer: dict[str, dict[str, tuple[int | float | Fraction, int | float | Fraction]]] = {}
        for i, wire in enumerate(network.link_rows):
            ends = model.nodes.address([network.a[i], network.b[i]])
            values = (
                (network.capacity.from_a.value_at(i), network.metric.from_a.value_at(i)),
                (network.capacity.from_b.value_at(i), network.metric.from_b.value_at(i)),
            )
            transfer[model.links.address([wire])[0]] = dict(zip(ends, values, strict=True))
        assert transfer == expected_request
        assert list(request.demands.rate.values()) == [150, 10, 50, 50]
        assert [model.demands.address([i])[0] for i in request.demands.rows] == ["down", "up", "x2y", "y2x"]
        assert [
            (
                model.nodes.address(request.demands.source.targets_at(i)),
                model.nodes.address(request.demands.destination.targets_at(i)),
            )
            for i in range(len(request.demands.rows))
        ] == [(["SAT"], ["GW"]), (["GW"], ["SAT"]), (["X"], ["Y"]), (["Y"], ["X"])]
        assert _attach_loads(model, request, tuple(expected_loads), expected_loads) == expected_loads


def _attach_loads(
    model: n.Model, request: n.Request, names: tuple[str, ...], oracle: dict[str, dict[str, int]]
) -> dict[str, dict[str, int | Fraction]]:
    network = request.network
    labels = model.links.address(network.link_rows)
    amounts = np.zeros((1, len(request.demands.rows)), dtype=np.int64)
    left = np.array(
        [[oracle[key][model.nodes.address([row])[0]] for key, row in zip(labels, network.a, strict=True)]]
    )
    right = np.array(
        [[oracle[key][model.nodes.address([row])[0]] for key, row in zip(labels, network.b, strict=True)]]
    )
    got = n.Result(
        request.token,
        Fraction(1),
        (
            n.ResultStudy(
                None,
                ("ok",),
                amounts,
                amounts,
                amounts,
                amounts,
                amounts,
                from_a=left,
                from_b=right,
                scope_from_a=left[:, None, :],
                scope_from_b=right[:, None, :],
                load_scopes=(("domain", "net"),),
                declared=(),
                resolved=(),
                discarded=(),
                discard_reason=(),
                state=0,
                leaves=request.leaves,
                leaf_amounts=zero_deliveries(request, 1),
            ),
        ),
    )
    (study,) = n.attach(model, request, got).studies
    rows = model.links.rows(names)
    return {
        key: {model.nodes.address([node])[0]: amount for node, amount in loads.items()}
        for key, loads in zip(names, study.loads(0, rows), strict=True)
    }


@pytest.mark.parametrize("field", ["capacity", "metric"])
def test_by_sender_requires_exactly_the_ends(field: str, tmp_path: Path) -> None:
    doc = _link()
    wire = doc["network"]["links"]["ab"]
    wire[field] = {"a": 6, "b": 3, "x": 4}
    _refusal(doc, tmp_path, _location("ab", field, "x"), "not-its-end", "x", "ab (a, b)", "a, b")
    wire[field] = {"a": 6}
    _refusal(doc, tmp_path, _location("ab", field), "presence", "both sending ends", "Write b")
    wire[field]["b"] = 3
    for model in _doors(doc, tmp_path):
        assert model.links.effective(field).value.decode([0]) == [{"a": 6, "b": 3}]


def test_failure_from_only_cuts_one_end_and_round_trips(tmp_path: Path) -> None:
    doc = _link()
    doc["questions"]["fit"]["failures"] = "send-a"
    doc["failures"] = {"send-a": {"links": "ab", "from": "a"}}
    for model in _doors(doc, tmp_path):
        path = tmp_path / "roundtrip.yaml"
        path.write_text(n.write_model(model))
        stored = tmp_path / "roundtrip.nm"
        n.save_model(model, stored)
        for restored in (model, n.read_model(path), n.load_model(stored)):
            assert model == restored
            request = n.ask(restored, "fit")
            (study,) = request.studies
            (wire,) = map(int, restored.links.rows(["ab"]))
            (a,) = map(int, restored.nodes.rows(["a"]))
            assert study.cases.edges == ((), ((wire, a),))
            assert study.cases.links.targets_at(1).tolist() == []
            assert case_labels(request.model, study.cases)[1] == (("send-a", "ab (a, b) from a"),)
            assert request == n.ask(model, "fit")
    doc["failures"]["send-a"]["from"] = "x"
    _refusal(doc, tmp_path, ("failures", "send-a", "from"), "not-its-end", "x", "ab (a, b)")


def test_match_filters_links_before_sender_validation(tmp_path: Path) -> None:
    doc = _link()
    doc["network"]["links"]["xb"] = {"ends": ["x", "b"], "capacity": 10, "attrs": {"out": True}}
    doc["network"]["links"]["ab"]["attrs"] = {"out": False}
    doc["failures"] = {"only": {"links": "**", "from": "a", "any": 1, "match": {"attrs.out": False}}}
    doc["questions"]["fit"]["failures"] = "only"
    for model in _doors(doc, tmp_path):
        cases = n.ask(model, "fit").studies[0].cases
        assert [(model.links.identity(w), model.nodes.address([s])[0]) for w, s in cases.edges[1]] == [
            ("ab (a, b)", "a")
        ]
    del doc["failures"]["only"]["match"]
    _refusal(doc, tmp_path, ("failures", "only", "from"), "not-its-end", "xb (b, x)")


def _fabric() -> dict[str, Any]:
    doc = _link()
    doc["network"] = {
        "nodes": {"leaf": {"count": 2}, "spine": {"count": 2}},
        "links": {"up": {"ends": ["leaf", "spine"], "capacity": 10}},
    }
    doc["demands"]["d"].update({"source": "leaf[1]", "destination": "spine[2]"})
    return doc


def test_single_directed_reference_must_choose_a_concrete_wire(tmp_path: Path) -> None:
    doc = _fabric()
    edge = {"link": "up", "from": "leaf[1]"}
    doc["domains"]["net"]["forwarding"] = {
        "routing": "pinned",
        "routes": {"p": {"head": "leaf[1]", "support": "dag"}},
        "supports": {"dag": {"edges": [edge]}},
    }
    path = ("domains", "net", "forwarding", "supports", "dag", "edges", n.Index(0), "link")
    _refusal(
        doc, tmp_path, path, "names-two", "up (leaf[1], spine[1])", "up (leaf[1], spine[2])", question="fit"
    )
    edge["to"] = "spine[2]"
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        (forwarding,) = request.forwarding_models
        (directed,) = forwarding.supports["dag"].edges
        assert model.links.identity(directed.link) == "up (leaf[1], spine[2])"
        assert model.nodes.address([directed.from_]) == ["leaf[1]"]


def test_swapped_loads_from_one_sender_change_both_wire_keys(tmp_path: Path) -> None:
    doc = _fabric()
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        network = request.network
        amounts = np.zeros((1, 1), dtype=np.int64)
        left = np.array([[3, 7, 0, 0]], dtype=np.int64)
        right = np.array([[0, 2, 0, 0]], dtype=np.int64)
        ask_for = model.links.link_rows([("up", "spine[2]", "leaf[1]"), ("up", "spine[1]", "leaf[1]")])

        def attached(
            loads: np.ndarray[tuple[int, ...], np.dtype[np.int64]],
        ) -> dict[str, dict[str, int | Fraction]]:
            result = n.Result(
                request.token,
                Fraction(1),
                (
                    n.ResultStudy(
                        None,
                        ("ok",),
                        amounts,
                        amounts,
                        amounts,
                        amounts,
                        amounts,
                        loads,
                        right,
                        (),
                        (),
                        (),
                        (),
                        scope_from_a=loads[:, None, :],
                        scope_from_b=right[:, None, :],
                        load_scopes=(("domain", "net"),),
                        state=0,
                        leaves=request.leaves,
                        leaf_amounts=zero_deliveries(request, 1),
                    ),
                ),
            )
            (study,) = n.attach(model, request, result).studies
            return {
                model.links.identity(int(row)): {
                    model.nodes.address([node])[0]: value for node, value in reading.items()
                }
                for row, reading in zip(ask_for, study.loads(0, ask_for), strict=True)
            }

        assert len(network.link_rows) == 4
        expected = {
            "up (leaf[1], spine[1])": {"leaf[1]": 3, "spine[1]": 0},
            "up (leaf[1], spine[2])": {"leaf[1]": 7, "spine[2]": 2},
        }
        assert attached(left) == expected
        swapped = attached(left[:, [1, 0, 2, 3]])
        assert swapped == {
            "up (leaf[1], spine[1])": {"leaf[1]": 7, "spine[1]": 0},
            "up (leaf[1], spine[2])": {"leaf[1]": 3, "spine[2]": 2},
        }


def _nested() -> dict[str, Any]:
    return {
        "network": {
            "nodes": {"A": {"nodes": {"B": {"nodes": {"r": {}, "s": {}}}}}},
            "links": {
                "h": {
                    "ends": ["A", "A/B"],
                    "metric": 20,
                    "links": {"wire": {"ends": ["A/B/r", "A/B/s"], "capacity": 100}},
                }
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A/B/r", "destination": "A/B/s", "rate": 1}},
        "questions": {"fit": {"type": "placement", "demands": "d", "failures": "cut"}},
        "failures": {"cut": {"links": "h"}},
    }


@pytest.mark.parametrize("use", ["capacity", "metric", "directed failure"])
def test_nested_holder_refuses_only_the_ambiguous_directional_use(use: str, tmp_path: Path) -> None:
    doc = _nested()
    for model in _doors(doc, tmp_path):
        assert model.links.effective("capacity").value.decode([0, 1]) == [100, 100]
        assert model.links.effective("metric").value.decode([0, 1]) == [20, 20]
        case = n.ask(model, "fit").studies[0].cases
        assert case.links.targets_at(1).tolist() == [0, 1]
    h = doc["network"]["links"]["h"]
    if use == "capacity":
        h["links"]["wire"]["capacity"] = {"A/B/r": 100, "A/B/s": 5}
        path = _location("h", "links", "wire", "capacity")
    elif use == "metric":
        h["metric"] = {"A": 10, "A/B": 30}
        path = _location("h", "metric")
    else:
        doc["failures"]["cut"]["from"] = "A"
        path = ("failures", "cut", "from")
    _refusal(doc, tmp_path, path, "ambiguous-ends", "h (A, A/B)", "h/wire (A/B/r, A/B/s)")


def test_holder_projects_capacity_metric_and_failure_to_its_own_sides(tmp_path: Path) -> None:
    doc = _nested()
    doc["network"]["nodes"] = {"A": {"nodes": {"r": {}}}, "Z": {"nodes": {"s": {}}}}
    doc["network"]["links"]["h"].update(
        {
            "ends": ["Z", "A"],
            "metric": {"Z": 30, "A": 10},
            "links": {"wire": {"ends": ["Z/s", "A/r"], "capacity": {"A/r": 100, "Z/s": 5}}},
        }
    )
    doc["demands"]["d"].update({"source": "A/r", "destination": "Z/s"})
    doc["failures"]["cut"]["from"] = "Z"
    for model in _doors(doc, tmp_path):
        assert model.links.effective("capacity").value.decode([0, 1]) == [
            {"A": 100, "Z": 5},
            {"A/r": 100, "Z/s": 5},
        ]
        assert model.links.effective("metric").value.decode([0, 1]) == [
            {"A": 10, "Z": 30},
            {"A/r": 10, "Z/s": 30},
        ]
        study = n.ask(model, "fit").studies[0]
        assert [(model.links.identity(w), model.nodes.address([s])[0]) for w, s in study.cases.edges[1]] == [
            ("h/wire (A/r, Z/s)", "Z/s")
        ]


@pytest.mark.parametrize("value", ["forward", "reverse", "a_to_b", "b_to_a"])
def test_a_support_direction_is_no_field(value: str, tmp_path: Path) -> None:
    doc = _link()
    doc["domains"]["net"]["forwarding"] = {
        "routing": "pinned",
        "supports": {"s": {"edges": [{"link": "ab", "direction": value}]}},
    }
    path = ("domains", "net", "forwarding", "supports", "s", "edges", n.Index(0), "direction")
    _refusal(
        doc,
        tmp_path,
        path,
        "unknown-key",
        "domains 'net': undeclared field 'forwarding.supports.edges.direction'",
    )


def test_a_one_way_flag_and_failure_edges_are_no_fields(tmp_path: Path) -> None:
    doc = _link()
    doc["network"]["links"]["ab"]["unidirectional"] = True
    _refusal(
        doc, tmp_path, _location("ab", "unidirectional"), "unknown-key", "undeclared field 'unidirectional'"
    )
    del doc["network"]["links"]["ab"]["unidirectional"]
    doc["failures"] = {"cut": {"edges": [{"link": "ab", "direction": "forward"}]}}
    _refusal(
        doc, tmp_path, ("failures", "cut", "edges"), "unknown-key", "failures 'cut': undeclared field 'edges'"
    )


def test_expanded_wires_take_the_values_of_their_concrete_senders(tmp_path: Path) -> None:
    doc = _fabric()
    doc["network"]["links"]["up"]["capacity"] = {"leaf[1]": 13, "leaf[2]": 11, "spine[1]": 7, "spine[2]": 5}
    for model in _doors(doc, tmp_path):
        wire_values = model.links.effective("capacity").value.decode(range(4))
        assert wire_values == [
            {"leaf[1]": 13, "spine[1]": 7},
            {"leaf[1]": 13, "spine[2]": 5},
            {"leaf[2]": 11, "spine[1]": 7},
            {"leaf[2]": 11, "spine[2]": 5},
        ]
        stored = tmp_path / "directional-fabric.nm"
        n.save_model(model, stored)
        recovered = n.load_model(stored)
        assert recovered == model
        assert n.view_digest(recovered) == n.view_digest(model)
        assert recovered.links.effective("capacity").value.decode(range(4)) == wire_values


def test_rules_and_live_circuits_apply_to_each_sending_end(tmp_path: Path) -> None:
    from netlab_model._placement import case_capacities

    doc = _link()
    wire = doc["network"]["links"]["ab"]
    del wire["capacity"]
    wire["via"] = {"f": 1, "g": 1}
    doc["network"]["nodes"]["a"]["location"] = "p"
    doc["network"]["nodes"]["b"]["location"] = "q"
    doc["physical"] = {
        "p": {},
        "q": {},
        "f": {"ends": ["p", "q"], "length": 1},
        "g": {"ends": ["p", "q"], "length": 1},
    }
    doc["rules"] = [{"links": "ab", "set": {"capacity": {"b": 6, "a": 10}, "metric": {"b": 40, "a": 2}}}]
    doc["failures"] = {"cut": {"physical": "f"}}
    doc["questions"]["fit"]["failures"] = "cut"
    for model in _doors(doc, tmp_path):
        request = n.ask(model, "fit")
        assert request.network.metric.from_a.decode([0]) == [2]
        assert request.network.metric.from_b.decode([0]) == [40]
        assert request.network.capacity.from_a.decode([0]) == [10]
        assert request.network.capacity.from_b.decode([0]) == [6]
        assert case_capacities(request.model, request.network, request.studies[0].cases.circuits[1]) == {
            0: (5, 3)
        }


def test_both_failures_of_one_wire_stay_distinct_until_the_whole_wire_fails(tmp_path: Path) -> None:
    doc = _link()
    doc["failures"] = {
        "separate": {
            "modes": [
                {"weight": 1, "failures": [{"links": "ab", "from": "a"}]},
                {"weight": 1, "failures": [{"links": "ab", "from": "b"}]},
                {"weight": 1, "failures": [{"links": "ab", "from": "a"}, {"links": "ab"}]},
            ]
        },
    }
    doc["questions"]["fit"]["failures"] = "separate"
    for model in _doors(doc, tmp_path):
        cases = n.ask(model, "fit").studies[0].cases
        assert cases.edges == ((), ((0, 0),), ((0, 1),), ())
        assert cases.chances == (0, Fraction(1, 3), Fraction(1, 3), Fraction(1, 3))
        assert [cases.links.targets_at(i).tolist() for i in range(4)] == [[], [], [], [0]]
        stored = tmp_path / "policy.nm"
        n.save_model(model, stored)
        assert n.ask(n.load_model(stored), "fit").studies[0].cases.edges == cases.edges


def test_link_walk_infers_sender_and_ignores_end_order_in_wire_reference(tmp_path: Path) -> None:
    doc = _link()
    doc["network"]["links"]["bx"] = {"ends": ["x", "b"], "capacity": 10}
    doc["demands"]["d"].update({"source": "a", "destination": "x"})
    routes = {
        "infer": {"links": ["ab", "bx"]},
        "reverse-ref": {"links": [{"link": "ab", "from": "b", "to": "a"}, "bx"]},
    }
    doc["domains"]["net"]["forwarding"] = {"routing": "pinned", "routes": routes}
    for model in _doors(doc, tmp_path):
        (forwarding,) = n.ask(model, "fit").forwarding_models
        for route in forwarding.routes.values():
            assert route.links is not None
            assert route.head is None
            assert [model.links.identity(row) for row in route.links] == ["ab (a, b)", "bx (b, x)"]


def test_directed_result_rejects_a_label_instead_of_a_sender_row() -> None:
    assert n.DirectedEdge(3, 5).from_ == 5
    with pytest.raises(ValueError, match="from_ as the sending node row"):
        n.DirectedEdge(3, cast(int, "a_to_b"))


@pytest.mark.parametrize(
    ("forwarding", "field_path", "message"),
    [
        (
            {"routes": {"p": {"head": "a", "edges": [{"link": "ab", "direction": "forward"}]}}},
            ("routes", "p", "edges"),
            "undeclared field 'forwarding.routes.edges'",
        ),
        (
            {"weights": {"w": {"entries": [{"edge": {"link": "ab", "from": "a"}, "value": 2}]}}},
            ("weights", "w", "entries", n.Index(0), "edge"),
            "undeclared field 'forwarding.weights.entries.edge'",
        ),
        (
            {
                "forwarding_groups": {
                    "g": {"router": "a", "groups": [{"children": [{"edge": {"link": "ab", "from": "a"}}]}]}
                }
            },
            ("forwarding_groups", "g", "groups", n.Index(0), "children", n.Index(0), "edge"),
            "undeclared field 'forwarding.forwarding_groups.groups.children.edge'",
        ),
    ],
)
def test_old_forwarding_hop_fields_are_no_fields(
    forwarding: dict[str, Any], field_path: tuple[str | n.Index, ...], message: str, tmp_path: Path
) -> None:
    doc = _link()
    doc["domains"]["net"]["forwarding"] = {"routing": "pinned", **forwarding}
    _refusal(doc, tmp_path, ("domains", "net", "forwarding", *field_path), "unknown-key", message)


def test_rules_take_relative_and_absolute_sending_end_addresses(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {
                "a": {},
                "garden": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {"ab": {"ends": ["a", "b"], "capacity": {"a": 5, "b": 3}}},
                },
            }
        },
    }
    for model in _doors(doc, tmp_path):
        assert model.links.effective("capacity").value.decode([0]) == [{"garden/a": 5, "garden/b": 3}]
    del doc["network"]["nodes"]["garden"]["links"]["ab"]["capacity"]
    capacity = {"a": 5, "/garden/b": 3}
    doc["rules"] = [{"links": "garden/ab", "set": {"capacity": capacity}}]
    for model in _doors(doc, tmp_path):
        assert model.links.effective("capacity").value.decode([0]) == [{"garden/a": 5, "garden/b": 3}]
    capacity["/a"] = capacity.pop("a")
    _refusal(
        doc,
        tmp_path,
        ("rules", n.Index(0), "set", "capacity", "/a"),
        "not-its-end",
        "garden/ab (garden/a, garden/b)",
    )


@pytest.mark.parametrize("sender", ["A", "z"])
def test_directional_failure_weights_use_sending_capacity(sender: str, tmp_path: Path) -> None:
    doc = _link()
    doc["network"] = {
        "nodes": {sender: {}, "a": {}, "b": {}},
        "links": {
            "first": {"ends": [sender, "a"], "capacity": {sender: 1, "a": 9}},
            "second": {"ends": ["b", sender], "capacity": {"b": 9, sender: 3}},
        },
    }
    doc["demands"]["d"].update(source=sender, destination="a")
    doc["failures"] = {"w": {"links": ["first", "second"], "from": sender, "any": 1, "weight_by": "capacity"}}
    doc["questions"]["fit"]["failures"] = "w"
    for model in _doors(doc, tmp_path):
        study = n.ask(model, "fit").studies[0]
        assert study.cases.chances == (0, Fraction(1, 4), Fraction(3, 4))
        (node,) = map(int, model.nodes.rows([sender]))
        assert study.cases.edges == ((), ((0, node),), ((1, node),))


def test_crossed_holder_sides_swap_both_child_column_addresses(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"A": {"nodes": {"x": {}, "B": {"nodes": {"r": {}}}}}},
            "links": {
                "h": {
                    "ends": ["A", "A/B"],
                    "metric": {"A": 5, "A/B": 9},
                    "links": {"w": {"ends": ["A/x", "A/B/r"], "capacity": {"A/x": 7, "A/B/r": 1}}},
                }
            },
        }
    }
    for model in _doors(doc, tmp_path):
        assert model.links.identity(1) == "h/w (A/B/r, A/x)"
        assert model.links.effective("capacity").value.decode([0, 1]) == [
            {"A": 7, "A/B": 1},
            {"A/x": 7, "A/B/r": 1},
        ]
        assert model.links.effective("metric").value.decode([0, 1]) == [
            {"A": 5, "A/B": 9},
            {"A/x": 5, "A/B/r": 9},
        ]


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
@pytest.mark.parametrize("predicate", [10, {">": 5}])
def test_match_refuses_directional_values_in_the_pool(
    field: str, predicate: int | dict[str, int], tmp_path: Path
) -> None:
    doc = _link()
    doc["network"]["nodes"].update(c={}, d={})
    doc["network"]["links"]["ab"]["metric"] = 10
    if field == "delay":
        doc["network"]["links"]["ab"]["delay"] = 10
    doc["network"]["links"]["cd"] = {"ends": ["c", "d"], "capacity": 10, field: {"c": 10, "d": 2}}
    for model in _doors(doc, tmp_path):
        assert model.links.address(n.select(model, {"links": "ab", "match": {field: predicate}}).rows) == [
            "ab"
        ]
        assert model.links.address(
            n.select(model, {"links": "**", "match": {field: {"exists": True}}}).rows
        ) == [
            "ab",
            "cd",
        ]
        with pytest.raises(n.Refused, match="not a matchable field") as dotted:
            n.select(model, {"links": "cd", "match": {f"{field}.c": 10}})
        assert dotted.value.refusals[0].rule == "type"

    doc["failures"] = {"slow": {"links": "**", "match": {field: predicate}, "any": 1}}
    _refusal(
        doc,
        tmp_path,
        ("failures", "slow", "match", field),
        "type",
        f"'{field}' on 'cd (c, d)' differs by direction. Compare a field with one value",
    )


def test_grouped_directional_field_reports_plain_coordinates(tmp_path: Path) -> None:
    doc = _link()
    doc["network"]["links"]["ab"]["capacity"] = {"a": 10, "b": 2}
    doc["rules"] = [
        {
            "expand": {"vars": [{"n": {"links": "ab", "group_by": "capacity"}}]},
            "links": "ab",
            "set": {"attrs.v": "$n"},
        }
    ]
    _refusal(
        doc,
        tmp_path,
        ("rules", n.Index(0), "expand", "vars", n.Index(0), "n"),
        "invalid-expand",
        "grouped field has invalid coordinate {a: 10, b: 2}",
    )


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
def test_rule_directional_map_uses_union_of_links_in_different_holders(field: str, tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {
                "a": {},
                "p1": {"nodes": {"a": {}, "b": {}}, "links": {"l": {"ends": ["a", "b"]}}},
                "p2": {"nodes": {"a": {}, "b": {}}, "links": {"l": {"ends": ["a", "b"]}}},
            }
        },
    }
    if field != "capacity":
        for pod in ("p1", "p2"):
            doc["network"]["nodes"][pod]["links"]["l"]["capacity"] = 10
    values = {"p1/a": 1, "p1/b": 2, "p2/a": 3, "p2/b": 4}
    doc["rules"] = [{"links": "**/l", "set": {field: values}}]
    for model in _doors(doc, tmp_path):
        assert model.links.effective(field).value.decode([0, 1]) == [
            {"p1/a": 1, "p1/b": 2},
            {"p2/a": 3, "p2/b": 4},
        ]
    values["/a"] = 9
    _refusal(
        doc, tmp_path, ("rules", n.Index(0), "set", field, "/a"), "not-its-end", "'/a' is not a sending end"
    )


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
@pytest.mark.parametrize("supplier", ["record", "rule"])
@pytest.mark.parametrize("form", ["family", "shared", "column"])
def test_directional_maps_read_record_end_keys_on_each_concrete_wire(
    field: str, form: str, supplier: str, tmp_path: Path
) -> None:
    doc = _fabric()
    spec = doc["network"]["links"]["up"]
    if field == "delay":
        spec["capacity"] = 20
    if form != "family":
        spec["ends"] = ["leaf[$i]", "spine[$i]"]
        spec[field] = {"leaf[$i]": 10, "spine[$i]": 40}
        pairs = [(1, 1), (2, 2)]
        if form == "column":
            spec["expand"] = {"vars": [{"i": [1, 2]}]}
    else:
        spec[field] = {"leaf": 10, "spine": 40}
        pairs = [(1, 1), (1, 2), (2, 1), (2, 2)]
    if supplier == "rule":
        doc["rules"] = [{"links": "up", "set": {field: spec.pop(field)}}]
    expected = [{f"leaf[{a}]": 10, f"spine[{b}]": 40} for a, b in pairs]
    for model in _doors(doc, tmp_path):
        assert model.links.effective(field).value.decode(range(len(pairs))) == expected
        if form != "family":
            path = tmp_path / "bound.nm"
            n.save_model(model, path)
            assert n.load_model(path).links.effective(field).value.decode(range(len(pairs))) == expected


@pytest.mark.parametrize("supplier", ["record", "rule"])
def test_a_map_key_that_names_both_ends_of_one_wire_is_refused(supplier: str, tmp_path: Path) -> None:
    doc = _fabric()
    spec = {"ends": ["leaf", "leaf"], "capacity": {"leaf": 10}}
    doc["network"]["links"]["up"] = spec
    path: tuple[str | n.Index, ...] = _location("up", "capacity", "leaf")
    if supplier == "rule":
        doc["rules"] = [{"links": "up", "set": {"capacity": spec.pop("capacity")}}]
        path = ("rules", n.Index(0), "set", "capacity", "leaf")
    _refusal(
        doc,
        tmp_path,
        path,
        "names-two",
        "'leaf' names both sending ends of up (leaf[1], leaf[2])",
    )


def test_two_directional_keys_for_one_end_are_refused_once_per_key_and_end(tmp_path: Path) -> None:
    doc = _fabric()
    spec = doc["network"]["links"]["up"]
    spec["capacity"] = {"leaf": 10, "leaf[1]": 20, "spine": 40}
    _refusal(
        doc,
        tmp_path,
        _location("up", "capacity", "leaf[1]"),
        "stated-twice",
        "Write just one capacity for sending end 'leaf[1]'",
    )

    spec["ends"] = ["leaf[$i]", "spine[$i]"]
    spec["capacity"] = {"leaf[$i]": 10, "leaf": 5, "spine": 20}
    source = tmp_path / "duplicate-bound-keys.yaml"
    source.write_text(yaml.safe_dump(doc, sort_keys=False))
    for load in (lambda: n.read_model(source), lambda: n.build_model(doc)):
        with pytest.raises(n.Refused) as refused:
            load()
        assert [
            (issue.rule, issue.places[0].key_path, issue.elements) for issue in refused.value.refusals
        ] == [
            ("stated-twice", _location("up", "capacity", "leaf"), ("leaf[1]",)),
            ("stated-twice", _location("up", "capacity", "leaf"), ("leaf[2]",)),
        ]


def test_directional_request_preserves_fractional_and_wide_capacity(tmp_path: Path) -> None:
    doc = _link()
    doc["network"]["links"] = {
        "ab": {"ends": ["b", "a"], "capacity": {"a": 0.1, "b": 2.5}},
        "ax": {"ends": ["x", "a"], "capacity": {"a": 2**63 + 7, "x": 2**64 + 13}},
    }
    for model in _doors(doc, tmp_path):
        network = n.ask(model, "fit").network
        assert model.links.address(network.link_rows) == ["ab", "ax"]
        assert network.capacity.from_a.decode(range(2)) == [Fraction(1, 10), 2**63 + 7]
        assert network.capacity.from_b.decode(range(2)) == [Fraction(5, 2), 2**64 + 13]

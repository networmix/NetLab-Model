"""Written decimals and exact Python arguments have distinct boundaries."""

from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
import yaml
from _netgraph import netgraph_replay
from test_ask_base import result
from test_replay_capacity import (
    _network,  # pyright: ignore[reportPrivateUsage]
    _seal,  # pyright: ignore[reportPrivateUsage]
    _snapshot,  # pyright: ignore[reportPrivateUsage]
)

import netlab_model as n


@pytest.fixture(params=["yaml", "records"])
def document(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[dict[str, Any]], n.Model]:
    def read(data: dict[str, Any]) -> n.Model:
        if request.param == "records":
            return n.build_model(data)
        path = tmp_path / "model.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return n.read_model(path)

    return read


def test_written_utilization_bound_holds_on_decimal_equality(
    document: Callable[[dict[str, Any]], n.Model],
) -> None:
    data = _network(10, 6, 1)
    data["questions"]["replay"]["max_utilization"] = 0.6
    _snapshot(data)
    _seal(data)
    model = document(data)
    request = n.ask(model, "replay")
    answer = n.attach(model, request, netgraph_replay(request))
    assert request.max_utilization == Fraction(3, 5)
    assert answer.studies[0].value("delivered", 0) == [6]
    assert answer.verdict == "held" and answer.violating == ()


def test_written_prices_multiply_by_model_length_exactly(
    document: Callable[[dict[str, Any]], n.Model],
) -> None:
    model = document(
        {
            "units": {"length": "m"},
            "components": {"cable": {"capex_per_length": 0.02, "power": 0, "power_max": 0}},
            "physical": {
                "A": {},
                "B": {},
                "span": {"ends": ["A", "B"], "length": 2500, "hardware": {"component": "cable"}},
            },
        }
    )
    cost = n.model_cost(model)
    assert (cost.capex, cost.power, cost.power_max) == (50, 0, 0)


def test_written_probabilities_are_decimal_products(document: Callable[[dict[str, Any]], n.Model]) -> None:
    data = _network(10, 1, 1)
    data["network"]["links"]["parallel"] = {"ends": ["s", "t"], "capacity": 10}
    data["failures"] = {"cuts": {"links": "**", "probability": 0.1}}
    data["questions"] = {"q": {"type": "placement", "demands": "traffic", "failures": "cuts"}}
    request = n.ask(document(data), "q")
    cases = request.studies[0].cases
    assert cases is not None
    assert cases.chances == (Fraction(81, 100), Fraction(9, 100), Fraction(1, 100), Fraction(9, 100))


@pytest.mark.parametrize(("rate", "scale", "expected"), [(0.145, 100, 15), (0.375, 4, 2)])
def test_written_rates_round_once(
    document: Callable[[dict[str, Any]], n.Model], rate: float, scale: int, expected: int
) -> None:
    data = _network(100, rate, 1)
    data["demands"]["traffic"]["scale"] = scale
    _snapshot(data)
    _seal(data)
    request = n.ask(document(data), "replay")
    assert request.pairs.units().tolist() == [expected]


def _resolution(model: n.Model) -> object:
    # The quantum a solver replays at.
    return n.ask(model, "replay").network.units.resolution


def test_fixed_resolution_validates_the_written_decimal(tmp_path: Path) -> None:
    data = _network(10, 1, "auto")
    _snapshot(data)
    _seal(data)
    path = tmp_path / "resolution.yaml"
    template = yaml.safe_dump(data).replace("resolution: auto", "resolution: QUANTUM")
    q = Fraction(1, 16777216)
    for spelling in ("5.960464477539063e-08", "0.000000059604644775390625"):
        text = template.replace("QUANTUM", spelling)
        path.write_text(text, encoding="utf-8")
        model = n.read_model(path)
        mapped = n.build_model(yaml.safe_load(text))
        assert _resolution(model) == _resolution(mapped) == q
    bad = template.replace("QUANTUM", "0.13")
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(n.Refused, match="a power of two") as exc:
        n.read_model(path)
    assert exc.value.refusals[0].places[0].key_path == ("units", "resolution")
    written = n.write_model(model)
    assert Fraction(yaml.safe_load(written)["units"]["resolution"]) == q
    path.write_text(written, encoding="utf-8")
    assert _resolution(n.read_model(path)) == q
    stored = tmp_path / "model.netlab"
    n.save_model(model, stored)
    assert _resolution(n.load_model(stored)) == q


@pytest.mark.parametrize("written", [1, 0.5, 0.25, 0.125])
def test_short_exact_dyadic_resolutions_are_unchanged(written: int | float) -> None:
    data = _network(10, 1, written)
    _snapshot(data)
    _seal(data)
    assert n.ask(n.build_model(data), "replay").network.units.resolution == Fraction(written)


def test_file_and_mapping_use_the_same_decimal_after_binary64(tmp_path: Path) -> None:
    data = _network(100, 1, 1)
    data["demands"]["traffic"]["scale"] = 100
    _snapshot(data)
    _seal(data)
    text = yaml.safe_dump(data).replace("rate: 1", "rate: 0.144999999999999999")
    path = tmp_path / "rate.yaml"
    path.write_text(text, encoding="utf-8")
    file_model, mapped = n.read_model(path), n.build_model(yaml.safe_load(text))
    assert n.view_digest(file_model) == n.view_digest(mapped)
    for model in (file_model, mapped):
        request = n.ask(model, "replay")
        assert request.demands.rate.value_at(0) == Fraction(29, 200)
        assert netgraph_replay(request).studies[0].delivered.tolist() == [[15]]


@pytest.mark.parametrize("nested", [False, True])
def test_equal_decimal_labels_group_and_hash_as_one_value(nested: bool) -> None:
    number = 1_000_000_000_000_000_100

    def model(right: int | float) -> n.Model:
        def label(value: int | float) -> object:
            return {"rack": [value]} if nested else value

        return n.build_model(
            {
                "network": {
                    "nodes": {
                        "s": {"attrs": {"g": label(number)}},
                        "t": {"attrs": {"g": label(right)}},
                        "u": {},
                    },
                    "links": {
                        "su": {"ends": ["s", "u"], "capacity": 10},
                        "tu": {"ends": ["t", "u"], "capacity": 10},
                    },
                },
                "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
                "demands": {
                    "d": {
                        "source": {"nodes": ["s", "t"], "group_by": "attrs.g"},
                        "destination": "u",
                        "mode": "combine",
                        "rate": 3,
                    }
                },
                "questions": {"q": {"type": "placement", "demands": "d"}},
            }
        )

    same, mixed = model(number), model(1.0000000000000001e18)
    for value in (same, mixed):
        (leaf,) = n.ask(value, "q").leaves
        assert value.nodes.address(leaf.source) == ["s", "t"]
    assert n.view_digest(same) == n.view_digest(mixed)


def test_decimal_group_order_assigns_the_remainder_to_the_smallest_label(tmp_path: Path) -> None:
    path = tmp_path / "groups.yaml"
    path.write_text(
        """\
units: {resolution: 1}
network:
  nodes: {s: {attrs: {g: 0.100000000000000001}}, t: {attrs: {g: 2}}, u: {}}
  links: {su: {ends: [s, u], capacity: 10}, tu: {ends: [t, u], capacity: 10}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: {nodes: [s, t], group_by: attrs.g}, destination: u, mode: pairwise, rate: 3}}
questions: {q: {type: placement, demands: d}}
""",
        encoding="utf-8",
    )
    request = n.ask(n.read_model(path), "q")
    assert dict(zip(request.model.nodes.address(request.pairs.source), request.pairs.units().tolist())) == {
        "s": 2,
        "t": 1,
    }


def test_model_numbers_cross_the_solver_boundary_as_exact_values() -> None:
    model = n.build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 0.1}}},
            "domains": {
                "net": {
                    "nodes": "**",
                    "meshes": {
                        "m": {"demands": "d", "routing": "distributed_te", "count": 1, "max_stretch": 1.2}
                    },
                }
            },
            "demands": {"d": {"source": "a", "destination": "b", "rate": 0.145}},
            "questions": {"q": {"type": "placement", "demands": "d"}},
        }
    )
    request = n.ask(model, "q")
    stretch = request.forwarding_models[0].options["max_stretch"]
    assert isinstance(stretch, Fraction) and stretch == Fraction(6, 5)
    assert 12 <= 10 * stretch
    assert request.network.capacity.from_a.value_at(0) == Fraction(1, 10)
    assert request.demands.rate.value_at(0) == Fraction(29, 200)


def test_default_precision_and_select_use_model_decimal_values() -> None:
    data = _network(10, 1, 1)
    data["network"]["nodes"]["s"]["attrs"] = {"g": 0.1}
    _snapshot(data)
    _seal(data)
    # The report reads the model's units; any answer carries it, here one an engine would supply.
    data["questions"]["placed"] = {"type": "placement", "demands": "traffic"}
    for extra in ({}, {"precision": 0.001}):
        data["units"] = {"resolution": 1, **extra}
        model = n.build_model(data)
        # 0.001 read as binary64 is 1152921504606847/2^60, not 1/1000.
        for name in ("replay", "placed"):
            assert n.ask(model, name).network.units.precision == Fraction(1, 1000)
        request = n.ask(model, "placed")
        answer = n.attach(model, request, result(request, [1], rate=1))
        published = n.project_answers(model, [answer], versions={"ngraph": "t", "netgraph-core": "t"})
        assert published["answers"][0]["units_report"]["precision"] == "1/1000"
        assert (
            model.nodes.address(n.select(model, {"nodes": "s", "match": {"attrs.g": {"<": 0.1}}}).rows) == []
        )


def test_select_reads_a_file_attribute_by_its_model_number(tmp_path: Path) -> None:
    path = tmp_path / "select.yaml"
    path.write_text("network: {nodes: {a: {attrs: {g: 0.100000000000000001}}}}", encoding="utf-8")
    model = n.read_model(path)
    assert n.select(model, {"nodes": "a", "match": {"attrs.g": {">": 0.1}}}).rows.tolist() == []
    assert n.select(model, {"nodes": "a", "match": {"attrs.g": {">=": 0.1}}}).rows.tolist() == [0]


@pytest.mark.parametrize("from_file", [False, True])
def test_directional_capacities_cross_the_solver_boundary_as_exact_values(
    from_file: bool, tmp_path: Path
) -> None:
    data = _network(10, 1, 1)
    data["network"]["links"]["st"]["capacity"] = {"s": 0.1, "t": 0.145}
    _snapshot(data)
    _seal(data)
    if from_file:
        path = tmp_path / "directional.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        model = n.read_model(path)
    else:
        model = n.build_model(data)
    capacity = n.ask(model, "replay").network.capacity
    assert capacity.from_a.value_at(0) == Fraction(1, 10)
    assert capacity.from_b.value_at(0) == Fraction(29, 200)

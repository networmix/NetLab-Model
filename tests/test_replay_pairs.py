"""Check replay unit boundaries and demand grouping."""

from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import cast

import pytest
import yaml
from _netgraph import netgraph_replay

from netlab_model import (
    DemandFlow,
    Model,
    Place,
    Refusal,
    Refused,
    Request,
    ask,
    attach,
    build_model,
    build_results,
    read_model,
    view_digest,
)
from netlab_model._integer_text import exact_number


def _request(
    demand: dict[str, object], *, resolution: int | str = 1, group: str = "A", disable_u: bool = False
) -> Request:
    return ask(
        build_model(
            {
                "units": {"resolution": resolution},
                "network": {
                    "nodes": {
                        "s": {"attrs": {"g": "A"}},
                        "t": {"attrs": {"g": group}},
                        "u": {"disabled": True} if disable_u else {},
                    },
                    "links": {"st": {"ends": ["s", "t"], "capacity": 1}},
                },
                "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
                "demands": {"d": {"source": "s", "destination": "t", **demand}},
                "questions": {"fit": {"type": "placement", "demands": "d"}},
            }
        ),
        "fit",
    )


def test_written_resolution_refuses_overflow_at_the_rate() -> None:
    maximum = 2**63 - 1
    assert _request({"rate": maximum}).pairs.units().tolist() == [maximum]
    with pytest.raises(Refused) as error:
        _request({"rate": 2**63})
    (refusal,) = error.value.refusals
    assert refusal.rule == "range"
    assert refusal.elements == ("d",)
    assert refusal.places[0].key_path == ("demands", "d", "rate")
    assert "coarser units.resolution" in refusal.message
    assert _request({"rate": 2**63}, resolution=2).pairs.units().tolist() == [2**62]


def test_range_is_on_the_pair_after_the_split() -> None:
    request = _request({"destination": ["t", "u"], "mode": "pairwise", "rate": 2**63})
    pairs = request.pairs
    assert request.pairs is pairs
    assert pairs.units().tolist() == [2**62, 2**62]
    assert pairs.demand_units() == (2**63,)
    assert pairs.discarded() == (0,)


def test_a_quantum_supplied_after_ask_checks_the_same_range() -> None:
    pairs = _request({"rate": 2**63}, resolution="auto").pairs
    with pytest.raises(Refused) as error:
        pairs.units(Fraction(1))
    (refusal,) = error.value.refusals
    assert refusal.rule == "range"
    assert refusal.places[0].key_path == ("demands", "d", "rate")
    assert pairs.units(Fraction(2)).tolist() == [2**62]


def test_scaled_amount_outside_pair_range_names_the_rate() -> None:
    with pytest.raises(Refused) as error:
        _request({"rate": 1e200, "scale": 1e200})
    (refusal,) = error.value.refusals
    assert refusal.rule == "range"
    assert refusal.places[0].key_path == ("demands", "d", "rate")
    assert "coarser units.resolution" in refusal.message


@pytest.mark.parametrize(
    ("rate", "scale", "units"),
    [(0, 3, 0), (0.25, 1, 1), (0.375, 3, 2), (0.3, 5, 2), (0.145, 100, 15), (3, 2, 6)],
)
def test_exact_offer_rounds_up_after_scaling(rate: float, scale: int, units: int) -> None:
    request = _request({"rate": rate, "scale": scale})
    assert request.pairs.units().tolist() == [units]


def test_fractional_remainder_at_the_pair_range_refuses() -> None:
    maximum = 2**63 - 1
    assert _request({"rate": 4 * maximum, "scale": 0.25}).pairs.units().tolist() == [maximum]
    inputs: dict[str, object] = {"rate": 4 * maximum + 1, "scale": 0.25}
    with pytest.raises(Refused) as refused:
        _request(inputs)
    (refusal,) = refused.value.refusals
    assert refusal.rule == "range"
    assert refusal.places[0].key_path == ("demands", "d", "rate")
    request = _request(inputs, resolution="auto")
    with pytest.raises(Refused, match="coarser units.resolution"):
        request.pairs.units(1)
    assert request.pairs.units(2).tolist() == [2**62]


def test_large_whole_float_keeps_its_binary_integer() -> None:
    value = exact_number(1.0e23)
    assert type(value) is int and value == 99_999_999_999_999_991_611_392


def test_singleton_combine_still_filters_equal_groups() -> None:
    demand: dict[str, object] = {
        "source": {"nodes": "s", "group_by": "attrs.g"},
        "destination": {"nodes": "t", "group_by": "attrs.g"},
        "rate": 1,
        "mode": "combine",
        "group_mode": "group_pairwise",
    }
    with pytest.raises(Refused, match="finds no pair of different labels"):
        _request(demand)
    different = _request(demand, group="B").pairs
    assert different.units().tolist() == [1]
    assert different.branch == (("A", "B"),)
    assert different.discarded() == (0,)


def test_singleton_per_group_combine_uses_the_source_group() -> None:
    pairs = _request(
        {
            "source": {"nodes": "s", "group_by": "attrs.g"},
            "rate": 1,
            "mode": "combine",
        }
    ).pairs
    assert pairs.units().tolist() == [1]
    assert pairs.branch == (("A",),)


def test_singleton_ungrouped_source_has_one_per_group_branch() -> None:
    pairs = _request(
        {
            "source": "s",
            "destination": {"nodes": "t", "group_by": "attrs.g"},
            "rate": 1,
        }
    ).pairs
    assert pairs.units().tolist() == [1]
    assert pairs.branch == (("A",),)


def test_combine_refuses_a_multileaf_declared_end() -> None:
    request = _request({"source": ["s", "u"], "destination": "t", "rate": 1, "mode": "combine"})
    with pytest.raises(Refused) as error:
        _ = request.pairs
    assert error.value.refusals[0].rule == "missing-rule"
    assert error.value.refusals[0].elements == ("d",)


_REPLAY_MODEL = """\
units: {resolution: 1}
network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    ac: {ends: [a, c], capacity: 10}
    bc: {ends: [b, c], capacity: 10}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  pooled:
    source: [a, b]
    destination: c
    rate: 10
    mode: combine
questions:
  replay: {type: placement, demands: pooled, forwarding: {table: snap}}
"""
_REPLAY_HINT = "write mode: pairwise to replay a demand with several leaves on one end"


def _recorded_replay(model: Model) -> list[int | Fraction]:
    results = build_results(
        {
            "results": {
                "snap": {
                    "model": {"digest": view_digest(model)},
                    "forwarding": [
                        {"node": "a", "domain": "net", "destination": "c", "next_hops": [{"link": "ac"}]},
                        {"node": "b", "domain": "net", "destination": "c", "next_hops": [{"link": "bc"}]},
                        {"node": "c", "domain": "net", "destination": "c", "action": "receive"},
                    ],
                },
            },
        }
    )
    request = ask(model, "replay", results=results)
    return attach(model, request, netgraph_replay(request)).studies[0].leaf_value("delivered", 0)


@pytest.mark.parametrize("written", ["combine", "$replay_mode"])
def test_recorded_replay_points_to_the_mode_field(tmp_path: Path, written: str) -> None:
    text = _REPLAY_MODEL.replace("mode: combine", f"mode: {written}") + "vars: {replay_mode: combine}\n"
    path = tmp_path / "study.yaml"
    path.write_text(text)
    for model, places in (
        (read_model(path), (Place(str(path), 14, 11, ("demands", "pooled", "mode")),)),
        (build_model(cast(dict[str, object], yaml.safe_load(text))), ()),
    ):
        with pytest.raises(Refused) as exc:
            _recorded_replay(model)
        assert exc.value.refusals == (
            Refusal("missing-rule", _REPLAY_HINT, places, ("pooled",), _REPLAY_HINT),
        )

    path.write_text(_REPLAY_MODEL.replace("mode: combine", "mode: pairwise"))
    assert _recorded_replay(read_model(path)) == [5, 5]


def test_recorded_replay_distinguishes_file_mode_from_an_override(tmp_path: Path) -> None:
    text = _REPLAY_MODEL.replace("mode: combine", "mode: $way").replace("rate: 10", "rate: $amount")
    path = tmp_path / "study.yaml"
    path.write_text(text + "vars: {way: pairwise, amount: 10}\n")
    good = read_model(path)
    with pytest.raises(Refused) as exc:
        _recorded_replay(good.with_vars({"way": "combine"}))
    expected = Refusal("missing-rule", _REPLAY_HINT, elements=("pooled",), missing_rule=_REPLAY_HINT)
    assert exc.value.refusals == (expected,)

    path.write_text(text + "vars: {way: combine, amount: 10}\n")
    bad = read_model(path)
    point = Place(str(path), 14, 11, ("demands", "pooled", "mode"))
    for model in (bad, bad.with_vars({"amount": 12})):
        with pytest.raises(Refused) as exc:
            _recorded_replay(model)
        assert exc.value.refusals == (replace(expected, places=(point,)),)
    assert _recorded_replay(good) == [5, 5]


def test_replay_without_a_mode_place_points_to_the_demand(tmp_path: Path) -> None:
    text = _REPLAY_MODEL.replace(", forwarding: {table: snap}", "")
    path = tmp_path / "study.yaml"
    path.write_text(text)
    plural = ask(read_model(path), "replay")
    path.write_text(text.replace("source: [a, b]", "source: a").replace("    mode: combine\n", ""))
    request = ask(read_model(path), "replay")
    assert request.pairs.units().tolist() == [10]
    # A model with several leaves must state a mode at read time. Exercise
    # the replay guard with a plural roster and the file's unstated mode.
    request = replace(request, demands=replace(request.demands, source=plural.demands.source))
    with pytest.raises(Refused) as exc:
        _ = request.pairs
    assert exc.value.refusals == (
        Refusal(
            "missing-rule",
            _REPLAY_HINT,
            (Place(str(path), 11, 5, ("demands", "pooled")),),
            ("pooled",),
            _REPLAY_HINT,
        ),
    )


def test_answer_scale_multiplies_demand_scale_before_the_rate() -> None:
    request = replace(_request({"rate": 0.6, "scale": 9}), scale=Fraction(5, 2))
    assert request.pairs.units().tolist() == [14]


@pytest.mark.parametrize(
    ("source", "target", "keys"),
    [
        ({"nodes": ["s", "t"], "group_by": "attrs.g"}, "u", (("A",), ("B",))),
        ("u", {"nodes": ["s", "t"], "group_by": "attrs.g"}, (("A",), ("B",))),
    ],
)
def test_group_pairwise_with_one_ungrouped_end(
    source: object, target: object, keys: tuple[tuple[str, ...], ...]
) -> None:
    request = _request(
        {
            "source": source,
            "destination": target,
            "mode": "pairwise",
            "rate": 3,
        },
        group="B",
    )
    pairs = request.pairs
    assert pairs.branch == keys
    assert pairs.units().tolist() == [2, 1]
    assert pairs.reasons == (None,)
    assert pairs.discarded() == (0,)


def test_ungrouped_leaves_share_one_group_pairwise_branch() -> None:
    request = _request(
        {
            "source": {"nodes": "s", "group_by": "attrs.g"},
            "destination": ["u", "t"],
            "mode": "pairwise",
            "rate": 3,
        }
    )
    pairs = request.pairs
    assert pairs.branch == (("A",),) * 2
    assert request.model.nodes.address(pairs.target) == ["t", "u"]
    assert pairs.units().tolist() == [2, 1]


def test_ungrouped_address_is_distinct_from_a_written_group_label() -> None:
    request = _request(
        {
            "source": "u",
            "destination": {"nodes": ["s", "t"], "group_by": "attrs.g"},
            "mode": "pairwise",
            "rate": 3,
        },
        group="u",
    )
    assert request.pairs.branch == (("A",), ("u",))
    assert request.pairs.units().tolist() == [2, 1]


def test_per_group_without_a_match_is_refused() -> None:
    with pytest.raises(Refused) as caught:
        _request(
            {
                "source": {"nodes": "s", "group_by": "attrs.g"},
                "destination": {"nodes": "t", "group_by": "attrs.g"},
                "mode": "pairwise",
                "group_mode": "per_group",
                "rate": 3,
            },
            group="B",
        )
    (issue,) = caught.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert "source.group_by (attrs.g) and destination.group_by (attrs.g)" in issue.message
    assert issue.places[0].key_path == ("demands", "d", "group_mode")


def test_combine_builds_a_multisource_flow_for_the_engine() -> None:
    request = _request({"source": ["s", "u"], "rate": 3, "mode": "combine"})
    assert request.demand_trees is request.demand_trees
    source = tuple(map(int, request.model.nodes.rows(("s", "u"))))
    target = tuple(map(int, request.model.nodes.rows(("t",))))
    assert request.demand_trees == (DemandFlow(source, target),)
    assert not hasattr(request.demand_trees[0], "ingress")
    with pytest.raises(Refused, match="write mode: pairwise to replay a demand with several leaves"):
        _ = request.pairs


def test_replay_groups_maps_by_value() -> None:
    model = build_model(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {
                    "a": {"attrs": {"g": {"z": 2, "x": 1}}},
                    "b": {"attrs": {"g": {"x": 1, "z": 2}}},
                    "c": {"attrs": {"g": {"x": 3}}},
                }
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "d": {
                    "source": {"nodes": "a", "group_by": "attrs.g"},
                    "destination": {"nodes": ["b", "c"], "group_by": "attrs.g"},
                    "rate": 3,
                    "mode": "pairwise",
                    "group_mode": "group_pairwise",
                }
            },
            "questions": {"q": {"type": "placement", "demands": "d"}},
        }
    )
    pairs = ask(model, "q").pairs
    assert pairs.units().tolist() == [3]
    assert model.nodes.address(pairs.target) == ["c"]


def test_replay_orders_map_labels_by_canonical_spelling() -> None:
    model = build_model(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {
                    "a": {"attrs": {"g": {"m": 1}}},
                    "b": {"attrs": {"g": {"z": 0, "a": 1}}},
                    "t": {},
                }
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "d": {
                    "source": {"nodes": ["a", "b"], "group_by": "attrs.g"},
                    "destination": "t",
                    "rate": 3,
                    "mode": "pairwise",
                }
            },
            "questions": {"q": {"type": "placement", "demands": "d"}},
        }
    )
    request = ask(model, "q")
    pairs = request.pairs
    assert dict(zip(model.nodes.address(pairs.source), pairs.units().tolist(), strict=True)) == {
        "a": 1,
        "b": 2,
    }
    assert model.nodes.address(pairs.target) == ["t", "t"]
    assert isinstance(hash(request.demand_trees), int)

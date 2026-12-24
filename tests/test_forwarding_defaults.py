"""A request states the value of every forwarding option that the language gives a default."""

from __future__ import annotations

from typing import Any

import pytest

import netlab_model as n

SPLITS = {"multipath": True, "parallel_edges": True, "tie_break": "fewer_hops"}


def _options(domain: dict[str, Any]) -> dict[str, Any]:
    document: dict[str, Any] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 1}}},
        "domains": {"net": {"nodes": "**", **domain}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }
    (forwarding,) = n.ask(n.build_model(document), "q").forwarding_models
    return dict(forwarding.options)


@pytest.mark.parametrize(
    ("written", "options"),
    [
        ({"routing": "shortest_paths"}, {"allocation": "equal", "source_allocation": "equal", **SPLITS}),
        (
            {"routing": "shortest_paths", "allocation": "optimized", "multipath": False},
            {"allocation": "optimized", "source_allocation": "optimized", **SPLITS, "multipath": False},
        ),
        ({"routing": "open_r"}, {}),
        ({"routing": "centralized_te"}, {"source_allocation": "optimized"}),
        (
            {"routing": "centralized_te", "traffic_matrix": "forecast"},
            {"source_allocation": "optimized", "traffic_matrix": "forecast", "headroom": 1},
        ),
        ({"routing": "pinned", "routes": {"r": {"nodes": ["a", "b"]}}}, {}),
        (
            {
                "routing": "pinned",
                "routes": {"r": {"head": "a", "support": "s"}},
                "supports": {"s": {"edges": [{"link": "ab", "from": "a"}]}},
            },
            {"allocation": "equal"},
        ),
    ],
)
def test_forwarding_of_a_domain(written: dict[str, Any], options: dict[str, Any]) -> None:
    assert _options({"forwarding": written}) == options


@pytest.mark.parametrize(
    ("routing", "options"),
    [
        ("centralized_te", {"source_allocation": "optimized", "prefer_headroom": False}),
        (
            "distributed_te",
            {"min_unreserved_bandwidth": 0, "parallel_edges": True, "tie_break": "fewer_hops"},
        ),
    ],
)
def test_forwarding_of_a_mesh(routing: str, options: dict[str, Any]) -> None:
    assert _options({"meshes": {"m": {"demands": "d", "count": 1, "routing": routing}}}) == options

from collections.abc import Mapping
from pathlib import Path

import pytest

from netlab_model import Model, RecordValue, UnreadField, build_model, load_model, save_model


def _model(domains: Mapping[str, RecordValue], **nodes: RecordValue) -> Model:
    links: Mapping[str, RecordValue] = {"ab": {"ends": ["A", "B"], "capacity": 10, "metric": 1}}
    return build_model(
        {
            "network": {"nodes": {"A": {}, "B": {}, **nodes}, "links": links},
            "domains": domains,
            "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
        }
    )


def _unread(model: Model) -> list[tuple[str, str, int]]:
    return [(w.field, w.record, w.others) for w in model.warnings if isinstance(w, UnreadField)]


def test_an_as_number_without_bgp_is_named_once_for_all_nodes(tmp_path: Path) -> None:
    nodes: Mapping[str, RecordValue] = {"A": {"asn": 65001}, "B": {"asn": 65002}}
    model = _model({"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}}, **nodes)
    (warning,) = model.warnings
    assert isinstance(warning, UnreadField)
    assert (warning.code, warning.field, warning.record, warning.others) == ("unread-field", "asn", "A", 1)
    assert warning.place.key_path == ("network", "nodes", "A", "asn")
    assert "routing: bgp" in warning.message
    save_model(model, tmp_path / "saved.model")
    assert load_model(tmp_path / "saved.model").warnings == model.warnings

    assert _unread(_model({}, **nodes)) == [("asn", "A", 1)]
    bgp: RecordValue = {"routing": "bgp"}
    assert _unread(_model({"net": {"nodes": "**", "forwarding": bgp}}, **nodes)) == []


def test_a_bgp_domain_reads_the_as_numbers_of_its_own_routers_only() -> None:
    model = _model(
        {"net": {"nodes": ["A", "B"], "forwarding": {"routing": "bgp"}}},
        A={"asn": 65001},
        B={"asn": 65002},
        outside={"asn": 65003},
    )
    assert _unread(model) == [("asn", "outside", 0)]


_MESH: RecordValue = {"m": {"routing": "centralized_te", "count": 1, "demands": "d"}}
_ALL = {"spf_delay", "decision_delay", "controller_period", "controller_delay", "hold_time", "debounce_max"}


@pytest.mark.parametrize(
    ("domain", "read"),
    [
        ({"forwarding": {"routing": "shortest_paths"}}, {"spf_delay"}),
        ({"forwarding": {"routing": "open_r"}}, {"spf_delay", "hold_time", "debounce_max"}),
        ({"forwarding": {"routing": "bgp"}}, {"decision_delay"}),
        ({"forwarding": {"routing": "bgp", "igp": "shortest_paths"}}, {"decision_delay", "spf_delay"}),
        (
            {"forwarding": {"routing": "bgp", "igp": "open_r"}},
            {"decision_delay", "spf_delay", "hold_time", "debounce_max"},
        ),
        ({"forwarding": {"routing": "centralized_te"}}, set[str]()),
        (
            {"forwarding": {"routing": "shortest_paths"}, "meshes": _MESH},
            {"spf_delay", "controller_period", "controller_delay"},
        ),
        ({}, set[str]()),
    ],
)
def test_a_timer_warns_where_the_routing_of_its_domain_does_not_read_it(
    domain: Mapping[str, RecordValue], read: set[str]
) -> None:
    timers: Mapping[str, RecordValue] = dict.fromkeys(sorted(_ALL), 1)
    model = _model({"net": {"nodes": "**", **timers, **domain}, "plain": {"nodes": "**"}})
    assert {field for field, _, _ in _unread(model)} == _ALL - read


def test_a_timer_is_named_once_for_the_domains_that_leave_it_unread() -> None:
    body: RecordValue = {"decision_delay": 5, "forwarding": {"routing": "shortest_paths"}}
    model = _model({"one": {"nodes": "A", **body}, "two": {"nodes": "B", **body}})  # type: ignore[dict-item]
    assert _unread(model) == [("decision_delay", "one", 1)]

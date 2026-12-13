"""Regression checks for scope, stated facets, and independent domain faults."""

from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
import yaml

from netlab_model import Index, Model, Refused, build_model, read_model


@pytest.fixture(params=("file", "records"))
def read_domain_model(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Callable[[Mapping[str, object]], Model]:
    def read(document: Mapping[str, object]) -> Model:
        if request.param == "records":
            return build_model(document)
        source = tmp_path / "model.yaml"
        source.write_text(yaml.safe_dump(document, sort_keys=False))
        return read_model(source)

    return read


@pytest.mark.parametrize("same_row", [False, True])
def test_routing_commit_preserves_other_writes_in_the_same_level(
    read_domain_model: Callable[[Mapping[str, object]], Model], same_row: bool
) -> None:
    document: dict[str, object] = {
        "domains": {"core": {}, "site": {"transit": False} if same_row else {}},
        "rules": [
            {"domains": "core", "set": {"transit": True}},
            {"domains": "core" if same_row else "site", "set": {"drain": {"hard": "exclude"}}},
            {"domains": "*", "match": {"transit": {"exists": True}}, "set": {"attrs.routed": True}},
        ],
    }
    model = read_domain_model(document)
    core, site = model.domains.column("transit").decode([0, 1])
    assert core is True
    assert model.domains.column("attrs.routed").decode([0])[0] is True
    assert model.domains.column("drain").decode([0 if same_row else 1]) == [{"hard": "exclude"}]
    if same_row:
        assert site is False


def test_domain_construction_mode_is_not_a_selector_column(
    read_domain_model: Callable[[Mapping[str, object]], Model],
) -> None:
    document: dict[str, object] = {
        "domains": {"a": {"expand": {"vars": [{"x": ["one", "two"]}], "mode": "zip"}}},
    }
    with pytest.raises(Refused, match="expand.mode") as faults:
        read_domain_model(
            document
            | {"rules": [{"domains": "a", "match": {"expand.mode": "zip"}, "set": {"attrs.hit": True}}]}
        )
    assert [fault.rule for fault in faults.value.refusals] == ["invalid-condition"]
    model = read_domain_model(
        {"domains": {"a": {"expand": {"vars": [{"x": ["one", "two"]}]}, "attrs.te": {"placement": True}}}}
    )
    for field in ("expand.mode", "expand.vars"):
        with pytest.raises(Refused, match=field):
            model.domains.column(field)
    assert [
        model.place(int(place)).key_path for place in model.domains.column("attrs.te.placement").place
    ] == [("domains", "a", "attrs", "te", "placement")] * 2


@pytest.mark.parametrize("key", [3, "3"])
def test_view_key_validation_rejects_unknown_producer_values(
    read_domain_model: Callable[[Mapping[str, object]], Model], key: int | str
) -> None:
    result = [{"domains": ["core", "site"], "at": "router", "ports": {key: "fabric"}}]
    with pytest.raises(Refused, match="results 'observed': undeclared field 'meetings'"):
        read_domain_model({"results": {"observed": {"meetings": result}}})

    for document, place, message in (
        (
            {"domains": {"a": {"te": {"placement": {key: "fabric"}}}}},
            ("domains", "a", "te"),
            "undeclared field 'te'",
        ),
        (
            {"network": {"nodes": {"a": {"detect_ms": {key: "fabric"}}}}},
            ("network", "nodes", "a", "detect_ms"),
            "undeclared field 'detect_ms'",
        ),
    ):
        with pytest.raises(Refused, match=message) as errors:
            read_domain_model(document)
        (error,) = errors.value.refusals
        assert error.rule == "unknown-key"
        assert error.places[0].key_path == place


@pytest.mark.parametrize("missing_on", ["a", "c"])
@pytest.mark.parametrize("with_rule", [False, True])
def test_missing_roster_precedes_containment_cycle(
    read_domain_model: Callable[[Mapping[str, object]], Model], missing_on: str, with_rule: bool
) -> None:
    domains: dict[str, dict[str, object]] = {"a": {"domains": ["b", "c"]}, "b": {"domains": "a"}, "c": {}}
    domains[missing_on]["nodes"] = "missing"
    document: dict[str, object] = {"domains": domains}
    if with_rule:
        document["rules"] = [{"domains": "c", "set": {"attrs.touched": True}}]
    with pytest.raises(Refused) as problems:
        read_domain_model(document)
    (missing,) = problems.value.refusals
    assert missing.rule == "name-does-not-resolve"
    assert missing.places[0].key_path == ("domains", missing_on, "nodes")


def test_shared_rosters_preserve_distinct_targets_and_contributing_places() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}, "c": {}}},
            "domains": {
                "left": {"nodes": ["a", "b"]},
                "right": {"nodes": ["a", "b"]},
                "overlap": {"nodes": ["b", "c"]},
                "p": {"domains": ["left", "overlap"]},
                "q": {"domains": ["left", "right", "overlap"]},
            },
            "rules": [{"domains": "p", "set": {"domains": ["right"]}}],
        }
    )
    contains = model.domains.relation("contains_nodes")
    p, q = map(int, model.domains.rows(["p", "q"]))
    for row in (p, q):
        assert model.nodes.address(contains.targets_at(row)) == ["a", "b", "c"]
    assert {model.place(code).key_path for code in contains.pool[int(contains.places[p])]} == {
        ("domains", "p", "domains"),
        ("rules", Index(0), "set", "domains"),
    }


def _panel_selection(reference: str, library: bool) -> tuple[dict[str, object], list[dict[str, object]]]:
    expansion: dict[str, object] = {
        "expand": {"vars": [{"panel": {"links": reference, "group_by": "attrs.panel"}}]}
    }
    if library:
        return {"blueprint": "Panel"}, [{"blueprints": {"Panel": expansion}}]
    return expansion, []


@pytest.mark.parametrize("library", [False, True])
@pytest.mark.parametrize(
    ("nested", "reference", "reads"),
    [
        (False, "uplink", False),
        (False, "/uplink", True),
        (False, "/site/uplink", False),
        (True, "uplink", True),
        (True, "/site/uplink", True),
        (True, "/uplink", False),
    ],
)
def test_relative_link_selection_uses_the_nearest_holder(
    library: bool, nested: bool, reference: str, reads: bool
) -> None:
    uplink = {"ends": ["/site/a", "/site/b"], "capacity": 10, "attrs": {"panel": "east"}}
    panel, libraries = _panel_selection(reference, library)
    site: dict[str, object] = {"nodes": {"a": {}, "b": {}, "panel": panel}}
    if nested:
        site["links"] = {"uplink": uplink}
    document: dict[str, object] = {
        "network": {
            "nodes": {"site": site},
            "links": {} if nested else {"uplink": uplink},
        },
    }
    if not reads:
        with pytest.raises(Refused) as wrong:
            build_model(document, libraries=libraries)
        assert [issue.rule for issue in wrong.value.refusals] == ["name-does-not-resolve"]
        return
    model = build_model(document, libraries=libraries)
    assert model.links.address([0]) == ["site/uplink" if nested else "uplink"]
    assert model.nodes.address(model.nodes.rows(["site/panel"])) == ["site/panel[east]"]


@pytest.mark.parametrize("binding", ["count", "expand"])
@pytest.mark.parametrize("library", [False, True])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("absolute", [False, True])
def test_bound_link_selection_uses_the_literal_links_scope(
    binding: str, library: bool, nested: bool, absolute: bool
) -> None:
    scope = "/" if absolute else ""
    family = (
        {"expand": {"vars": [{"i": [1]}]}, "location": "room[$i]"}
        if binding == "count"
        else {"expand": {"vars": [{"i": [1]}]}}
    )
    uplink = {"count": 1, "ends": ["/site[1]/a", "/site[1]/b"], "capacity": 10, "attrs": {"panel": "east"}}
    for index in ("1", "$i"):
        reference = f"{scope}uplink[{index}]"
        panel, libraries = _panel_selection(reference, library)
        site: dict[str, object] = {**family, "nodes": {"a": {}, "b": {}, "panel": panel}}
        if nested:
            site["links"] = {"uplink": uplink}
        document: dict[str, object] = {
            "network": {"nodes": {"site": site}, "links": {} if nested else {"uplink": uplink}}
        }
        if binding == "count":
            document["physical"] = {"room": {"count": 1}}
        if nested == absolute:
            with pytest.raises(Refused) as wrong:
                build_model(document, libraries=libraries)
            assert [issue.rule for issue in wrong.value.refusals] == ["name-does-not-resolve"]
        else:
            model = build_model(document, libraries=libraries)
            assert model.links.address([0]) == ["site[1]/uplink[1]" if nested else "uplink[1]"]
            assert model.nodes.address(model.nodes.rows(["site[1]/panel"])) == ["site[1]/panel[east]"]

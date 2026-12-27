"""Shared end variables diagnose partial coverage at the written link."""

from pathlib import Path

import pytest

from netlab_model import (
    Index,
    Refused,
    UnpairedEnd,
    UnpairedLinkEnds,
    build_model,
    load_model,
    read_document,
    read_model,
    save_model,
    view_digest,
    write_model,
)


def test_partial_number_match_reports_the_written_end(tmp_path: Path) -> None:
    source = tmp_path / "fabric.yaml"
    source.write_text(
        """network:
  nodes:
    fabric: {count: 16}
    plane: {count: 4, nodes: {spine: {count: 2}}}
  links:
    trunk: {ends: ['fabric[$p]', 'plane[$p]/spine'], capacity: 100}
    other: {ends: ['fabric[5..16]', 'plane/spine'], capacity: 100}
"""
    )
    model = read_model(source)
    (warning,) = model.warnings
    assert isinstance(warning, UnpairedLinkEnds)
    assert (warning.code, warning.record, warning.variables, warning.instances) == (
        "unpaired-link-ends",
        "trunk",
        ("p",),
        1,
    )
    assert warning.place.source == str(source)
    assert warning.place.line == 6
    assert warning.place.key_path == ("network", "links", "trunk", "ends", Index(0))
    assert warning.ends == (UnpairedEnd(1, 12, 16, tuple(f"fabric[{i}]" for i in range(5, 9))),)
    assert str(warning) == (
        f"{warning.place}: 12 of 16 nodes at end 1 of link 'trunk' have no match for $p: "
        "fabric[5], fabric[6], fabric[7], fabric[8] and 8 more"
    )
    assert len(model.links) == 8 + 12 * 8

    archive = tmp_path / "model.nlm"
    save_model(model, archive)
    restored = load_model(archive)
    assert restored.warnings == ()
    assert view_digest(model) == view_digest(restored)
    assert write_model(model) == write_model(restored)


def test_explicit_ranges_limit_the_population() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "a": {"count": 16, "nodes": {"p": {"count": 2}}},
                    "b": {"count": 4, "nodes": {"p": {"count": 2}}},
                },
                "links": {
                    "w": {"ends": ["a[1..4]/p[position $i in cycles of 2]", "b[1..2]/p[$i]"], "capacity": 10}
                },
            }
        }
    )
    assert model.warnings == ()


def test_multiple_shared_variables_are_joined_as_a_tuple() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "a": {"count": 6, "nodes": {"p": {"count": 5}}},
                    "b": {"count": 6, "nodes": {"p": {"count": 4}}},
                },
                "links": {"w": {"ends": ["a[$i]/p[$j]", "b[$j]/p[$i]"], "capacity": 10}},
            }
        }
    )
    (warning,) = model.warnings
    assert isinstance(warning, UnpairedLinkEnds)
    assert warning.variables == ("i", "j")
    assert tuple((end.end, end.unmatched, end.total) for end in warning.ends) == ((1, 10, 30), (2, 4, 24))


def test_position_joins_compare_the_captured_value() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {"count": 6}, "b": {"count": 3}},
                "links": {
                    "w": {
                        "ends": ["a[position $i in cycles of 2]", "b[$i]"],
                        "capacity": 10,
                    }
                },
            }
        }
    )
    (warning,) = model.warnings
    assert isinstance(warning, UnpairedLinkEnds)
    assert warning.ends == (UnpairedEnd(2, 1, 3, ("b[3]",)),)


def test_expansion_binds_context_and_blueprint_instances_share_a_warning() -> None:
    model = build_model(
        read_document(
            b"""
blueprints:
  Site:
    nodes:
      a: {count: 3}
      b: {count: 2}
    links:
      uplink: {ends: ['a[$i]', 'b[$i]'], capacity: 10}
network:
  nodes:
    site: {count: 30, blueprint: Site}
  links:
    within:
      expand: {vars: [{s: [1, 2]}]}
      ends: ['site[$s]/a[$i]', 'site[$s]/b[$i]']
      capacity: 10
""",
            name="blueprint.yaml",
        )
    )
    warnings = {warning.record: warning for warning in model.warnings}
    assert set(warnings) == {"uplink", "within"}
    uplink = warnings["uplink"]
    assert isinstance(uplink, UnpairedLinkEnds)
    assert uplink.place.key_path == ("blueprints", "Site", "links", "uplink", "ends", Index(0))
    assert uplink.instances == 30
    assert str(uplink).endswith(" (30 affected instances)")
    assert uplink.ends == (UnpairedEnd(1, 30, 90, tuple(f"site[{i}]/a[3]" for i in range(1, 5))),)
    within = warnings["within"]
    assert isinstance(within, UnpairedLinkEnds)
    assert within.variables == ("i",)
    assert within.instances == 2
    assert within.ends == (UnpairedEnd(1, 2, 6, ("site[1]/a[3]", "site[2]/a[3]")),)


def test_record_without_a_single_pair_is_still_refused() -> None:
    with pytest.raises(Refused, match="makes no pair"):
        build_model(
            {
                "network": {
                    "nodes": {"a": {"count": 3}},
                    "links": {"w": {"ends": ["a[$i]", "a[$i]"], "capacity": 10}},
                }
            }
        )


def test_field_conditions_restrict_the_selection_before_pairing() -> None:
    model = build_model(
        read_document(
            b"""
network:
  nodes:
    a: {count: 4, attrs.tier: 1}
    'a[4]': {attrs.tier: 2}
    b: {count: 2}
  links:
    w:
      ends: [{nodes: 'a[$i]', match: {attrs.tier: 1}}, 'b[$i]']
      capacity: 10
""",
            name="filter.yaml",
        )
    )
    (warning,) = model.warnings
    assert isinstance(warning, UnpairedLinkEnds)
    assert warning.ends == (UnpairedEnd(1, 1, 3, ("a[3]",)),)


def test_overlapping_ends_need_a_different_node_as_a_partner() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {"count": 2}, "b": {"count": 1}},
                "links": {"w": {"ends": ["a[$i]", ["a[$i]", "b[$i]"]], "capacity": 10}},
            }
        }
    )
    (warning,) = model.warnings
    assert isinstance(warning, UnpairedLinkEnds)
    assert warning.ends == (UnpairedEnd(1, 1, 2, ("a[2]",)), UnpairedEnd(2, 2, 3, ("a[1]", "a[2]")))
    assert str(warning) == (
        f"{warning.place}: 1 of 2 nodes at end 1 of link 'w' has no match for $i: a[2]; "
        "2 of 3 nodes at end 2 of link 'w' have no match for $i: a[1], a[2]"
    )


def test_warning_place_does_not_depend_on_how_places_are_read(tmp_path: Path) -> None:
    network = (
        '"network":{"nodes":{"a":{"count":3},"b":{"count":2}},'
        '"links":{"w":{"ends":["a[$i]","b[$i]"],"capacity":10}}}'
    )
    # Places with numbers are read in runs only in compact text of 64 KiB and more.
    places = ",".join(f'"c{i}":{{"attrs":{{"lat":{i / 100},"lon":-{i}}}}}' for i in range(3000))
    source = tmp_path / "large.json"
    source.write_text(f'{{"physical":{{{places}}},{network}}}')
    text = source.read_text()
    assert len(text) > 65536
    (warning,) = read_model(source).warnings
    assert isinstance(warning, UnpairedLinkEnds)
    assert warning.ends == (UnpairedEnd(1, 1, 3, ("a[3]",)),)
    assert (warning.place.line, warning.place.column) == (1, text.index('"a[$i]"') + 1)

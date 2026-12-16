"""Check member blueprints, rule assignments and selections across table rebuilds."""

from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
import yaml
from _composition_inputs import compose_records

from netlab_model import Index, Place, Refusal, Refused, _evaluation, _facts, build_model, read_model
from netlab_model._addressing import Addresses, LinkAddresses
from netlab_model._columns import ReferenceColumn
from netlab_model._identity import RebuildMaps
from netlab_model._records import Entry, RecordValue, fields, producer_entry, read_entry


def _document(text: str) -> dict[str, object]:
    return cast(dict[str, object], yaml.safe_load(text))


_SITE = """
blueprints:
  Site: {params: {leaf.count: 1}, nodes: {leaf: {count: required}}}
  Other: {nodes: {aux: {}}}
network:
  nodes:
    site: {count: 2, blueprint: Site}
rules: [{nodes: site, set: {attrs.owner: ops}}]
"""


def test_blueprint_uses_the_keyed_members_parameters_before_expansion() -> None:
    model = compose_records(
        _document(_SITE), _document("network: {nodes: {'site[2]': {params: {leaf.count: 2}}}}")
    )
    assert list(model.nodes.addresses) == [
        "site[1]",
        "site[1]/leaf[1]",
        "site[2]",
        "site[2]/leaf[1]",
        "site[2]/leaf[2]",
    ]


def test_keyed_member_and_family_blueprints_must_agree() -> None:
    with pytest.raises(Refused) as error:
        compose_records(_document(_SITE), _document("network: {nodes: {'site[2]': {blueprint: Other}}}"))
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert tuple(place.key_path for place in issue.places) == (
        ("network", "nodes", "site", "blueprint"),
        ("network", "nodes", "site[2]", "blueprint"),
    )


def test_named_blueprint_instances_do_not_restart_the_declaration_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    visits = 0

    def count(entry: Entry, label: str) -> dict[str, Entry]:
        nonlocal visits
        visits += 1
        return fields(entry, label)

    monkeypatch.setattr(_evaluation, "fields", count)
    size = 32
    model = build_model(
        {
            "blueprints": {"Site": {"attrs.model": "router"}},
            "network": {"nodes": {f"site-{i}": {"blueprint": "Site"} for i in range(size)}},
            "rules": [{"nodes": "*", "set": {"attrs.owner": "ops"}}],
        }
    )
    assert model.nodes.column("attrs.model").decode(range(size)) == ["router"] * size
    assert model.nodes.column("attrs.owner").decode(range(size)) == ["ops"] * size
    assert visits <= 3 * size


def test_bound_rule_reference_kept_as_written_substitutes_each_member() -> None:
    model = build_model(
        _document("""
questions:
  probe: {count: 2, type: max_scale}
  sla: {count: 2, type: placement}
rules: [{questions: 'sla[$x]', set: {scale: 'probe[$x]'}}]
""")
    )
    column = model.questions.column("scale")
    assert column.decode(model.questions.rows(["sla"])) == ["probe[1]", "probe[2]"]


def test_tag_batch_rewrites_each_distinct_previous_map_once(monkeypatch: pytest.MonkeyPatch) -> None:
    inserts = 0
    insert = _facts._insert_leaf  # pyright: ignore[reportPrivateUsage]

    def count(value: RecordValue, path: tuple[str, ...], raw: RecordValue) -> RecordValue:
        nonlocal inserts
        inserts += 1
        return insert(value, path, raw)

    monkeypatch.setattr(_facts, "_insert_leaf", count)
    model = build_model(
        _document("""
network:
  nodes: {a: {}, b: {}}
  links: {l: {count: 256, ends: [a, b], capacity: 10}}
rules:
  - {links: 'l[1..128]', set: {attrs.tier: x}}
  - {links: 'l[129..256]', set: {attrs.tier: y}}
""")
    )
    assert model.links.column("attrs.tier").decode(range(256)) == ["x"] * 128 + ["y"] * 128
    assert inserts == 2


@pytest.mark.parametrize(("kind", "family"), [("nodes", "sw"), ("links", "w")])
def test_large_selection_survives_a_relation_rebuild_without_rendering_its_rows(
    monkeypatch: pytest.MonkeyPatch, kind: str, family: str
) -> None:
    rendered = 0
    node_renderer = Addresses._renderer  # pyright: ignore[reportPrivateUsage]
    link_renderer = LinkAddresses._renderer  # pyright: ignore[reportPrivateUsage]

    def counted(render: Callable[[int], str]) -> Callable[[int], str]:
        def address(row: int) -> str:
            nonlocal rendered
            rendered += 1
            return render(row)

        return address

    def render_node(addresses: Addresses) -> Callable[[int], str]:
        return counted(node_renderer(addresses))

    def render_link(addresses: LinkAddresses) -> Callable[[int], str]:
        return counted(link_renderer(addresses))

    monkeypatch.setattr(Addresses, "_renderer", render_node)
    monkeypatch.setattr(LinkAddresses, "_renderer", render_link)
    model = compose_records(
        _document("""
network: {nodes: {a: {}, b: {}, sw: {count: 256}}, links: {w: {count: 256, ends: [a, b], capacity: 10}}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: a, destination: b, rate: 1}}
questions: {q: {type: placement, demands: d}}
"""),
        {"rules": [{kind: family, "set": {"attrs.checked": True}}]},
    )
    assert rendered < 64
    table = model.tables()[kind]
    assert table.column("attrs.checked").decode(table.rows([family])) == [True] * 256


def test_rebuilt_selection_aligns_coordinates_and_wire_ends_without_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial = _document("""
network:
  nodes:
    a: {}
    z: {expand: {vars: [{tag: [west, east]}, {index: [2, 9223372036854775808]}]}}
  links:
    w: {ends: [a, 'z[east][*]'], capacity: 10}
""")
    newer = _document("""
network:
  nodes:
    a: {}
    added: {}
    z: {expand: {vars: [{tag: [east, west]}, {index: [9223372036854775808, '02']}]}}
  links:
    first: {ends: [a, added], capacity: 10}
    w: {ends: [a, 'z[east][*]'], capacity: 10}
""")
    old, new = build_model(initial), build_model(newer)
    old_rows = old.nodes.rows(["z[west][2]", "z[east][9223372036854775808]"])
    argument = Place("<argument>")
    node_rows = _evaluation.SelectedRows(old.nodes.addresses, None, old_rows, argument)
    node_expected = list(map(int, new.nodes.rows(["z[west][2]", "z[east][9223372036854775808]"])))
    ends = (
        cast(ReferenceColumn, old.links.column("end_a")),
        cast(ReferenceColumn, old.links.column("end_b")),
    )
    wire_rows = _evaluation.SelectedRows(old.links.addresses, ends, old.links.rows(["w", "w"]), argument)
    wire_expected = list(map(int, new.links.rows(["w", "w"])))

    def unexpected(_: object) -> Callable[[int], str]:
        raise AssertionError("a rebuilt row identity was rendered as text")

    monkeypatch.setattr(Addresses, "_renderer", unexpected)
    monkeypatch.setattr(LinkAddresses, "_renderer", unexpected)
    maps = RebuildMaps()
    assert list(node_rows.on(new.nodes, maps)) == node_expected
    assert list(wire_rows.on(new.links, maps)) == wire_expected


def test_rebuilt_selection_points_to_the_rule_if_a_row_disappears(tmp_path: Path) -> None:
    text = """\
network: {nodes: {a: {}, b: {}}}
rules:
  - nodes: b
    set: {attrs.checked: true}
"""
    path = tmp_path / "layout.yaml"
    path.write_text(text)
    records = _document(text)
    revised = build_model({"network": {"nodes": {"a": {}}}})
    for old, entry, places in (
        (
            read_model(path),
            read_entry(path, [])[0],
            (Place(str(path), 3, 12, ("rules", Index(0), "nodes")),),
        ),
        (build_model(records), producer_entry(records, Place("<records#1>"), []), ()),
    ):
        rules = cast(tuple[Entry, ...], fields(entry, "document")["rules"].value)
        place = fields(rules[0], "rule")["nodes"].place
        rows = _evaluation.SelectedRows(old.nodes.addresses, None, old.nodes.rows(["b"]), place)
        maps = RebuildMaps()
        assert old.nodes.address(rows.on(old.nodes, maps)) == ["b"]
        with pytest.raises(Refused) as exc:
            rows.on(revised.nodes, maps)
        assert exc.value.refusals == (
            Refusal("name-does-not-resolve", "nodes address 'b' does not resolve", places, ("b",)),
        )

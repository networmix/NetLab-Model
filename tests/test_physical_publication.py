"""Publish physical declarations at their level without rereading earlier ones."""

from collections import Counter
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from netlab_model import (
    Absent,
    Index,
    Place,
    Refusal,
    Refused,
    _assembly,
    _order,
    build_model,
    read_document,
    read_model,
)
from netlab_model import _sections as sections
from netlab_model._columns import Ints
from netlab_model._field_rules import Receiver
from netlab_model._layout import Layout, Population, RowsFill
from netlab_model._records import Entry
from netlab_model._resolution import population_address
from netlab_model._tables import Table
from netlab_model._traffic import Traffic


def layered_physical(*, bad_port: bool = False) -> dict[str, object]:
    return {
        "physical": {
            "a": {},
            "j": {},
            "b": {},
            "s1": {"ends": ["a", "j"], "length": 2},
            "s2": {"ends": ["j", "b"], "length": 3},
            "route": {
                "segments": ["s1", "s2"],
                "ends": ["a", "b"],
                "physical": {"port": {"ends": ["/a", "/missing" if bad_port else "/b"]}},
            },
        },
        "network": {"nodes": {"device": {}}},
        "rules": [{"nodes": "device", "set": {"attrs.seen": True}}],
    }


def test_only_new_physical_operands_are_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    original = sections._reference_block  # pyright: ignore[reportPrivateUsage]
    calls: Counter[tuple[str, str]] = Counter()

    def count(
        writer: Population | None,
        receiver: Receiver,
        value: Entry,
        tables: Mapping[str, Table],
        fills: Mapping[str, RowsFill],
        layouts: Mapping[str, Layout],
    ) -> Ints:
        if writer is not None and receiver.target == "physical":
            assert isinstance(value.value, str)
            calls[population_address(writer), value.value] += 1
        return original(writer, receiver, value, tables, fills, layouts)

    monkeypatch.setattr(sections, "_reference_block", count)
    with patch("netlab_model._sections.segments_column", wraps=sections.segments_column) as pack:
        model = build_model(layered_physical())
    assert pack.call_count == 1
    table = model.physical
    route, port = table.rows(["route", "route/port"]).tolist()
    assert table.address(table.relation("segments").targets_at(route)) == ["s1", "s2"]
    assert table.effective("length").value.decode([route]) == [5]
    assert table.effective("ends").value.decode([route, port]) == [("a", "b"), ("a", "b")]
    assert model.nodes.column("attrs.seen").decode(model.nodes.rows(["device"])) == [True]
    assert calls == Counter(
        (owner, operand)
        for owner, operands in (
            ("s1", ("a", "j")),
            ("s2", ("j", "b")),
            ("route", ("s1", "s2", "a", "b")),
            ("route/port", ("/a", "/b")),
        )
        for operand in operands
    )


def test_late_physical_refusal_keeps_its_operand() -> None:
    with pytest.raises(Refused) as refused:
        build_model(layered_physical(bad_port=True))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.elements) == ("name-does-not-resolve", ("missing",))
    assert tuple(place.key_path for place in issue.places) == (
        ("physical", "route", "physical", "port", "ends", Index(1)),
    )


def test_a_course_cannot_name_itself_as_a_segment() -> None:
    source = "physical:\n  x: {}\n  y: {}\n  loop: {ends: [x, y], segments: [loop]}\n"
    with pytest.raises(Refused) as refused:
        build_model(read_document(source, name="cycle.yaml"))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "cycle",
        "physical dependency cycle: loop",
        ("loop",),
    )
    assert issue.places == (Place("cycle.yaml", 4, 34, ("physical", "loop", "segments")),)
    assert issue.missing_rule is None and issue.owner is None


def test_a_cycle_preserves_an_earlier_broken_chain_refusal() -> None:
    source = """physical:
  aa: {ends: [x, y], segments: [aa, zz]}
  zz: {ends: [x, y], segments: [wire, wire]}
  wire: {ends: [x, y], length: 7}
  x: {}
  y: {}
"""
    name = "prefix.yaml"
    with pytest.raises(Refused) as refused:
        build_model(read_document(source, name=name))
    assert refused.value.refusals == (
        Refusal(
            "cycle",
            "physical dependency cycle: aa",
            (Place(name, 2, 32, ("physical", "aa", "segments")),),
            ("aa",),
        ),
        Refusal(
            "broken-chain",
            "zz: segments do not chain between its ends",
            (Place(name, 3, 32, ("physical", "zz", "segments")),),
            ("zz",),
        ),
    )
    assert all(issue.owner is None for issue in refused.value.refusals)


def test_bound_rosters_and_frozen_ends_keep_their_source(tmp_path: Path) -> None:
    source = tmp_path / "bound.yaml"
    source.write_text(
        """physical:
  a: {count: 2}
  b: {count: 2}
  j: {count: 2}
  s1: {expand: {vars: [{k: [1, 2]}]}, ends: ['a[$k]', 'j[$k]'], length: 2}
  s2: {expand: {vars: [{k: [1, 2]}]}, ends: ['j[$k]', 'b[$k]'], length: 3}
  route:
    expand: {vars: [{k: [1, 2]}]}
    ends: ['a[$k]', 'b[$k]']
    segments: ['s1[$k]', 's2[$k]']
    physical: {port: {ends: ['/a[$k]', '/b[$k]']}}
network: {nodes: {n: {}}}
rules: [{nodes: n, set: {attrs.seen: true}}]
""",
        encoding="utf-8",
    )
    with patch("netlab_model._assembly.publish_ends", wraps=sections.publish_ends) as reader:
        model = read_model(source)
    table = model.physical
    routes = table.rows(["route[1]", "route[2]"]).tolist()
    ports = table.rows(["route[1]/port", "route[2]/port"]).tolist()
    roster = table.relation("segments")
    assert [table.address(roster.targets_at(row)) for row in routes] == [
        ["s1[1]", "s2[1]"],
        ["s1[2]", "s2[2]"],
    ]
    assert table.column("segments").decode(routes) == [("s1[1]", "s2[1]"), ("s1[2]", "s2[2]")]
    for row in routes:
        (site,) = roster.pool[int(roster.places[row])]
        origin = model.place(site)
        assert (origin.source, origin.line, origin.key_path) == (
            str(source),
            10,
            ("physical", "route", "segments"),
        )
    earlier = reader.call_args.args[-1]
    assert isinstance(earlier, sections.EndPublication)
    segments = table.rows(["s1[1]", "s1[2]", "s2[1]", "s2[2]"]).tolist()
    assert earlier.columns["end_a"].decode(segments) == ["a[1]", "a[2]", "j[1]", "j[2]"]
    assert earlier.columns["end_a"].decode(routes) == ["a[1]", "a[2]"]
    assert earlier.columns["end_a"].decode(ports) == [Absent(), Absent()]
    assert not earlier.columns["end_a"].targets.flags.writeable
    assert table.effective("ends").value.decode(ports) == [("a[1]", "b[1]"), ("a[2]", "b[2]")]
    for row in ports:
        assert model.place(int(table.column("end_a").place[row])).key_path == (
            "physical",
            "route",
            "physical",
            "port",
            "ends",
            Index(0),
        )


def test_rule_written_segment_list_and_length_predicate() -> None:
    model = build_model(
        yaml.safe_load("""
physical:
  a: {length: 2}
  c: {length: 4}
  j: {}
  b: {}
  z_first: {ends: [{physical: [a, c], match: {length: 2, attrs.mark: true}}, j], length: 2}
  a_last: {ends: [j, b], length: 3}
  route: {ends: [a, b], physical: {port: {ends: [/a, /b]}}}
  empty: {}
rules:
  - {physical: a, set: {attrs.mark: true}}
  - {physical: route, set: {segments: [z_first, a_last]}}
  - {physical: empty, set: {segments: []}}
""")
    )
    table = model.physical
    first, route, port, empty = table.rows(["z_first", "route", "route/port", "empty"]).tolist()
    assert table.effective("ends").value.decode([first, route, port]) == [
        ("a", "j"),
        ("a", "b"),
        ("a", "b"),
    ]
    assert table.effective("length").value.decode([route, port]) == [5, 5]
    roster = table.relation("segments")
    assert table.address(roster.targets_at(route)) == ["z_first", "a_last"]
    assert table.column("segments").decode([route, first, empty]) == [("z_first", "a_last"), Absent(), ()]
    (site,) = roster.pool[int(roster.places[route])]
    assert model.place(site).key_path == ("rules", Index(1), "set", "segments")


def test_physical_shape_change_rebinds_resolved_rows() -> None:
    model = build_model(
        yaml.safe_load("""
physical:
  src: {}
  z: {}
  a: {expand: {vars: [{p: {physical: src, group_by: attrs.zone}}]}}
  segment: {ends: [src, z], length: 2}
  route: {segments: [segment], ends: [src, z], physical: {port: {ends: [/src, /z]}}}
rules:
  - {physical: src, set: {attrs.zone: east}}
""")
    )
    table = model.physical
    assert list(table.addresses) == ["a[east]", "route", "route/port", "segment", "src", "z"]
    route, port = table.rows(["route", "route/port"]).tolist()
    assert table.address(table.relation("segments").targets_at(route)) == ["segment"]
    assert table.effective("ends").value.decode([route, port]) == [("src", "z"), ("src", "z")]


LATE_PLAN = """
network:
  nodes: {n1: {}, n2: {}, n3: {}, gx: {attrs.zone: east}}
  links:
    l: {ends: [{nodes: [n1, n2], match: {attrs.role: core}}, n3], capacity: 10}
"""


def test_earlier_ends_keep_their_operand_places() -> None:
    model = build_model(layered_physical())
    table = model.physical
    marks: list[int] = []
    for name, path in (
        ("s1", ("physical", "s1", "ends")),
        ("s2", ("physical", "s2", "ends")),
        ("route", ("physical", "route", "ends")),
        ("route/port", ("physical", "route", "physical", "port", "ends")),
    ):
        (row,) = table.rows([name]).tolist()
        for position, field in enumerate(("end_a", "end_b")):
            marks.append(int(table.column(field).place[row]))
            assert model.place(marks[-1]).key_path == (*path, Index(position))
    # Operands take their place numbers in declaration order, whatever level resolves them.
    assert marks == list(range(marks[0], marks[0] + len(marks)))


def test_an_end_chosen_before_late_rule_writes_is_chosen_again() -> None:
    model = build_model(
        yaml.safe_load(
            """
physical:
  z: {}
  e: {attrs: {tl: true}}
  p: {}
  fam:
    expand: {vars: [{g: {nodes: gx, group_by: attrs.zone}}]}
    ends: [{physical: [e, p], match: {attrs.tm: {exists: false}, attrs.tl: true}}, z]
    length: 1
"""
            + LATE_PLAN
            + """
rules:
  - {nodes: n1, set: {attrs.role: core}}
  - {physical: e, set: {attrs.e0: true}}
  - {physical: e, match: {attrs.e0: true}, set: {attrs.e1: true}}
  - {physical: e, match: {attrs.e1: true}, set: {attrs.e2: true}}
  - {physical: e, match: {attrs.e2: true}, set: {attrs.tm: true}}
  - {physical: p, set: {attrs.p0: true}}
  - {physical: p, match: {attrs.p0: true}, set: {attrs.p1: true}}
  - {physical: p, match: {attrs.p1: true}, set: {attrs.p2: true}}
  - {physical: p, match: {attrs.p2: true}, set: {attrs.tl: true}}
  - {physical: '*', match: {ends: [p, z]}, set: {attrs.seen: true}}
"""
        )
    )
    table = model.physical
    rows = table.rows(["fam[east]"])
    assert table.effective("ends").value.decode(rows.tolist()) == [("p", "z")]
    assert table.column("attrs.seen").decode(rows) == [True]


def test_an_end_chosen_before_a_late_segment_list_is_chosen_again() -> None:
    with pytest.raises(Refused) as refused:
        build_model(
            yaml.safe_load(
                """
physical:
  src: {}
  z: {}
  w: {length: 7}
  fa:
    expand: {vars: [{p: {nodes: gx, group_by: attrs.zone}}]}
    ends: [src, z]
    length: 1
  q: {segments: ['fa[east]'], physical: {inner: {}}}
  fb:
    expand: {vars: [{p: {nodes: gx, group_by: attrs.zone}}]}
    ends: [{physical: [q/inner, w], match: {length: {exists: false}}}, z]
    length: 1
"""
                + LATE_PLAN
                + """
rules:
  - {nodes: n1, set: {attrs.role: core}}
"""
            )
        )
    (issue,) = refused.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert tuple(place.key_path for place in issue.places) == (("physical", "fb", "ends", Index(0)),)


def physical_lookups(monkeypatch: pytest.MonkeyPatch) -> Counter[tuple[str, str]]:
    original = sections._reference_block  # pyright: ignore[reportPrivateUsage]
    calls: Counter[tuple[str, str]] = Counter()

    def count(
        writer: Population | None,
        receiver: Receiver,
        value: Entry,
        tables: Mapping[str, Table],
        fills: Mapping[str, RowsFill],
        layouts: Mapping[str, Layout],
    ) -> Ints:
        if writer is not None and receiver.target == "physical":
            assert isinstance(value.value, str)
            calls[population_address(writer), value.value] += 1
        return original(writer, receiver, value, tables, fills, layouts)

    monkeypatch.setattr(sections, "_reference_block", count)
    return calls


def test_a_new_plan_reuses_independent_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = physical_lookups(monkeypatch)
    model = build_model(
        yaml.safe_load(
            """
physical:
  src: {}
  z: {}
  fam:
    expand: {vars: [{g: {nodes: gx, group_by: attrs.zone}}]}
    ends: [src, z]
    length: 1
"""
            + LATE_PLAN
            + """
rules:
  - {nodes: n1, set: {attrs.role: core}}
"""
        )
    )
    table = model.physical
    assert table.effective("ends").value.decode(table.rows(["fam[east]"]).tolist()) == [("src", "z")]
    # The new plan keeps the same physical membership and the same literal operands.
    assert calls == Counter({("fam[east]", "src"): 1, ("fam[east]", "z"): 1})


def test_static_chain_is_outside_the_plan_and_assembled_once() -> None:
    data = layered_physical()
    data["network"] = {"nodes": {"device": {"location": "a"}, "peer": {"location": "b"}}}
    data["demands"] = {"d": {"source": "device", "destination": "peer", "rate": 4}}
    data["questions"] = {"q": {"type": "placement", "demands": "d"}}
    plans: list[list[str]] = []
    levels = _order.Order.levels

    def observe(order: _order.Order) -> tuple[tuple[int, ...], ...]:
        plans.append([step.operation for step in order.steps])
        return levels(order)

    with (
        patch.object(_order.Order, "levels", observe),
        patch.object(Traffic, "freeze", autospec=True, side_effect=Traffic.freeze) as traffic,
        patch("netlab_model._evaluation.assemble_tables", wraps=_assembly.assemble_tables) as assemble,
        patch.object(
            _assembly.Geometry, "evaluate", autospec=True, side_effect=_assembly.Geometry.evaluate
        ) as survey,
    ):
        model = build_model(data)
    assert plans == [["rule"]]
    assert assemble.call_count == survey.call_count == traffic.call_count == 1
    assert model.nodes.effective("location").value.decode([0, 1]) == ["a", "b"]
    assert model.demands.relation("source").targets_at(0).tolist() == [0]
    assert model.demands.relation("destination").targets_at(0).tolist() == [1]
    assert model.questions.relation("demands").targets_at(0).tolist() == [0]
    table = model.physical
    assert table.effective("length").value.decode(table.rows(["route", "route/port"])) == [5, 5]
    # The rule and segment ends are visible before the route, then its port.
    paths = [place.key_path for place in model.places]
    route = paths.index(("physical", "route", "ends"))
    assert paths.index(("physical", "s1", "ends")) < route
    assert paths.index(("rules", Index(0), "set", "attrs", "seen")) < route
    assert route < paths.index(("physical", "route", "physical", "port", "ends"))


def test_simultaneous_bad_references_stop_at_the_first_failing_level() -> None:
    doc = yaml.safe_load("""
physical:
  a: {}
  b: {}
  s: {ends: [missing, b]}
  route:
    segments: [s]
    ends: [a, b]
    physical: {port: {ends: [/a, /later]}}
network: {nodes: {n: {location: missing}}}
rules: [{nodes: n, set: {attrs.seen: true}}]
""")
    with pytest.raises(Refused) as refused:
        build_model(doc)
    assert [(r.rule, r.message, r.places[0].key_path, r.elements) for r in refused.value.refusals] == [
        ("name-does-not-resolve", "reference: 'missing' names no record", path, ("missing",))
        for path in (("network", "nodes", "n", "location"), ("physical", "s", "ends", Index(0)))
    ]
    doc["physical"]["s"]["ends"][0] = doc["network"]["nodes"]["n"]["location"] = "a"
    with pytest.raises(Refused) as refused:
        build_model(doc)
    (issue,) = refused.value.refusals
    assert issue.elements == ("later",)
    assert issue.places[0].key_path == ("physical", "route", "physical", "port", "ends", Index(1))
    doc["physical"]["route"]["physical"]["port"]["ends"][1] = "/b"
    model = build_model(doc)
    assert model.nodes.effective("location").value.decode([0]) == ["a"]


@pytest.mark.parametrize(
    ("length", "total"),
    [(None, Absent()), (0, 1), (2**63, 2**63 + 1), (1.32, Fraction(58, 25))],
)
def test_literal_forward_references_keep_exact_lengths(
    length: int | float | None, total: int | Fraction | Absent
) -> None:
    first: dict[str, object] = {"ends": ["a", "middle"]}
    if length is not None:
        first["length"] = length
    model = build_model(
        {
            "physical": {
                "route": {"segments": ["first", "last"]},
                "last": {"ends": ["middle", "b"], "length": 1},
                "first": first,
                "middle": {},
                "b": {},
                "a": {},
            },
            "network": {"nodes": {"device": {}}},
            "rules": [{"nodes": "device", "set": {"attrs.ready": True}}],
        }
    )
    table = model.physical
    route = table.rows(["route"])
    assert table.effective("length").value.decode(route) == [total]
    assert table.effective("ends").value.decode(route) == [("a", "b")]


@pytest.mark.parametrize("kind", ["nodes", "failures", "domains"])
def test_relation_match_reads_inherited_length_during_assembly(kind: str) -> None:
    data: dict[str, object] = {"physical": {"site": {"length": 2, "physical": {"floor": {}}}}}
    match = {"physical": "site/floor", "match": {"length": 2}}
    if kind == "nodes":
        data["network"] = {"nodes": {"router": {"location": match}}}
    elif kind == "failures":
        data[kind] = {"cut": match}
    else:
        data[kind] = {"area": {"physical": match}}
    model = build_model(data)
    if kind == "nodes":
        assert model.nodes.column("location").decode([0]) == ["site/floor"]
    else:
        selected = model.tables()[kind].relation("physical").targets_at(0)
        assert model.physical.address(selected) == ["site/floor"]

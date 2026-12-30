"""Check that order and replay follow the declared dependency recipes."""

from collections.abc import MutableMapping
from copy import deepcopy
from pathlib import Path
from random import Random
from typing import Any, cast
from unittest.mock import patch

import pytest
import yaml
from _composition_inputs import compose_records

from netlab_model import Absent, Index, Place, Refused, build_model, read_model, write_model
from netlab_model._dependencies import Dependencies
from netlab_model._evaluation import assemble_tables
from netlab_model._order import Access, Computation, Expansions, Order, PrefixBuckets, Reads
from netlab_model._patterns import MemberIndices, Pattern, fixed_shape, overlaps
from netlab_model._records import CountingForm, Entry, StepIndex
from netlab_model._schema import COMPUTATIONS, field_steps, mapping

_INVENTORY: dict[str, object] = {"network": {"nodes": {"seed": {}, "target": {}}}}
_RULES = {
    "rules": [
        {
            "expand": {"vars": [{"v": {"nodes": "seed", "group_by": "attrs.tag"}}]},
            "nodes": "target",
            "set": {"attrs.label": "$v"},
        },
        {"nodes": "seed", "set": {"attrs.tag": "blue"}},
    ],
}


def test_grouped_assignment_reads_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    model = compose_records(_INVENTORY, _RULES)
    assert model.nodes.column("attrs.label").decode(model.nodes.rows(["target"])) == ["blue"]

    registry = cast(MutableMapping[str, object], COMPUTATIONS)
    assignments = deepcopy(dict(mapping(registry["assignments"])))
    reads = cast(list[dict[str, object]], assignments["reads"])
    group = next(row for row in reads if row["over"] == "column" and row["field"] == "group_by")
    group["field"] = "count"
    monkeypatch.setitem(registry, "assignments", assignments)

    model = compose_records(_INVENTORY, _RULES)
    assert model.nodes.column("attrs.tag").decode(model.nodes.rows(["seed"])) == ["blue"]
    assert model.nodes.column("attrs.label").decode(model.nodes.rows(["target"])) == [Absent()]


def test_missing_recipe_refuses_the_statement(monkeypatch: pytest.MonkeyPatch) -> None:
    control = compose_records(_INVENTORY, _RULES)
    assert control.nodes.column("attrs.label").decode(control.nodes.rows(["target"])) == ["blue"]

    registry = cast(MutableMapping[str, object], COMPUTATIONS)
    monkeypatch.delitem(registry, "assignments")
    with pytest.raises(Refused) as error:
        compose_records(_INVENTORY, _RULES)
    (refusal,) = error.value.refusals
    assert refusal.rule == "missing-rule"
    assert refusal.missing_rule == "the dependency recipe 'assignments'"
    assert refusal.places[0].key_path == ("rules", Index(0))


@pytest.mark.parametrize("reverse", [False, True])
def test_disjoint_index_ranges_do_not_form_a_cycle(reverse: bool) -> None:
    nodes = {"s": {"count": 4}, "s[1..2]": {"attrs.u": 1}, "s[3..4]": {"attrs.t": 1}}
    rules = [
        {"nodes": "s[1..2]", "match": {"attrs.u": 1}, "set": {"attrs.t": 1}},
        {"nodes": "s[3..4]", "match": {"attrs.t": 1}, "set": {"attrs.u": 1}},
    ]
    result = build_model({"network": {"nodes": nodes}, "rules": rules[::-1] if reverse else rules})
    assert result.nodes.column("attrs.t").decode(range(4)) == [1] * 4
    assert result.nodes.column("attrs.u").decode(range(4)) == [1] * 4


@pytest.mark.parametrize("sites", [50, 100, 200])
@pytest.mark.parametrize("form", ["names", "members", "ranges"])
def test_rules_with_disjoint_wildcard_prefixes_only_compare_local_populations(sites: int, form: str) -> None:
    names = [f"site{k}" if form == "names" else f"site[{k + 1}]" for k in range(sites)]
    site = {"nodes": {"r": {"count": 2}}}
    nodes = {name: site for name in names}
    members_per_rule = 1
    selectors = names
    if form == "members":
        nodes = {"site": {**site, "count": sites}}
    elif form == "ranges":
        members_per_rule = 2
        nodes = {"site": {**site, "count": 2 * sites}}
        names = [f"site[{k + 1}]" for k in range(2 * sites)]
        selectors = [f"site[{2 * k + 1}..{2 * k + 2}]" for k in range(sites)]
    rules = [
        rule
        for k, site in enumerate(selectors)
        for rule in (
            {"nodes": f"{site}/**", "set": {"attrs.tag": k}},
            {"nodes": f"{site}/**", "match": {"attrs.tag": k}, "set": {"attrs.seen": True}},
        )
    ]
    with (
        patch("netlab_model._order.overlaps", wraps=overlaps) as ordering,
        patch("netlab_model._dependencies.overlaps", wraps=overlaps) as dependencies,
    ):
        model = build_model({"network": {"nodes": nodes}, "rules": rules})
    assert 0 < ordering.call_count + dependencies.call_count <= 4 * len(rules)
    leaves = model.nodes.rows([f"{site}/r[{i}]" for site in names for i in (1, 2)])
    assert model.nodes.column("attrs.tag").decode(leaves) == [
        k for k in range(sites) for _ in range(2 * members_per_rule)
    ]
    assert model.nodes.column("attrs.seen").decode(leaves) == [True] * (2 * len(names))


def test_population_index_matches_full_comparison_over_random_patterns() -> None:
    random = Random(20261129)
    names = ("site", "r", "*", "**", "$site")
    coordinates: tuple[StepIndex | MemberIndices, ...] = (
        None,
        1,
        2,
        3,
        ("2",),
        ("blue",),
        ((1, 2),),
        ((2, 4),),
        ("*",),
        ("$i",),
        (2, 3),
        ((1, 2), "blue"),
        (1, "blue"),
        (3, "red"),
        (CountingForm(2, 2, True, 8),),
        (CountingForm(2, 3, False, 9),),
        MemberIndices(frozenset({(1,), (4,)})),
    )
    patterns: list[Pattern] = [
        (),
        (("site", 1), ("**", None)),
        (("site", ((1, 2),)), ("r", None)),
        (("site", 2), ("r", 1)),
        (("site", ("$i",)),),
        *(
            tuple((random.choice(names), random.choice(coordinates)) for _ in range(random.randrange(1, 5)))
            for _ in range(252)
        ),
    ]
    index = PrefixBuckets[int]()
    # Query between insertions as well, after the range and point lookup caches have been built.
    for count in (128, len(patterns)):
        for row in range(0 if count == 128 else 128, count):
            population = patterns[row]
            index.add(population, fixed_shape(population), (population, row))
        nonempty = 0
        for query in patterns:
            candidates = [
                row for bucket in index.candidates(query) for group in bucket.values() for _, row in group
            ]
            assert len(candidates) == len(set(candidates))
            expected = {row for row, candidate in enumerate(patterns[:count]) if overlaps(query, candidate)}
            found = {row for row in candidates if overlaps(query, patterns[row])}
            assert found == expected
            nonempty += bool(found)
        assert nonempty > 100


def test_agreement_checks_every_wire_selected_by_one_rule() -> None:
    document: dict[str, object] = {
        "network": {
            "nodes": {"a": {}, "b": {}, "z": {}},
            "links": {
                "first": {"ends": ["a", "z"], "metric": 5},
                "second": {"ends": ["b", "z"], "metric": 6},
            },
        },
        "rules": [{"links": "**", "set": {"metric": 5}}],
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice" and issue.elements == ("second (b, z)",)
    assert tuple(place.key_path for place in issue.places) == (
        ("network", "links", "second", "metric"),
        ("rules", Index(0), "set", "metric"),
    )


def test_a_conflicting_assignment_names_both_bindings() -> None:
    doc = cast(
        dict[str, object],
        yaml.safe_load("""
physical: {A: {}, B: {}, duct: {count: 2, ends: [A, B]}}
network: {nodes: {plane: {count: 2}}, links: {x: {ends: ['plane[1]', 'plane[2]']}}}
rules: [{links: '**', match: {ends: ['plane[$k]', plane]}, set: {via: 'duct[$k]'}}]
"""),
    )
    with pytest.raises(Refused) as error:
        build_model(doc)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert "$k = 1" in issue.message and "$k = 2" in issue.message
    assert len(issue.places) == 1


@pytest.mark.parametrize("owner", ["links", "demands"])
def test_leaf_positions_wait_for_the_members_of_a_holder(owner: str) -> None:
    selection: dict[str, object] = {owner: "/w" if owner == "links" else "w", "group_by": "attrs.seed"}
    holder = {"nodes": {"d": {"expand": {"vars": [{"v": selection}]}}}}
    network: dict[str, object] = {"nodes": {"n": holder, "other": {}}}
    document: dict[str, object] = {"network": network}
    if owner == "links":
        network["links"] = {"w": {"ends": ["n", "other"], "attrs.seed": "blue"}}
    else:
        selection["match"] = {"source": "n"}
        document["demands"] = {"w": {"source": "n", "destination": "other", "rate": 1, "attrs.seed": "blue"}}
    with pytest.raises(Refused) as error:
        build_model(document)
    assert {issue.rule for issue in error.value.refusals} == {"cycle"}


def test_question_roster_reads_the_rule_values_on_demands() -> None:
    doc = cast(
        dict[str, object],
        yaml.safe_load("""
network: {nodes: {a: {}, b: {}}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: a, destination: b, rate: 1}}
questions: {q: {type: placement, demands: {demands: d, match: {priority: 1}}}}
rules: [{demands: d, set: {priority: 1}}]
"""),
    )
    model = build_model(doc)
    roster = model.questions.relation("demands")
    assert model.demands.address(roster.targets_at(0)) == ["d"]


def test_unknown_rule_keys_in_either_rule_order_are_ordinary_refusals() -> None:
    document = cast(
        dict[str, object],
        yaml.safe_load("""
network: {nodes: {S: {nodes: {a: {}}}, b: {}}}
rules:
  - {nodes: [S/a, b], extra_option: true, set: {attrs.live: true}}
  - {nodes: S, set: {extra_field: true}}
"""),
    )
    rules = cast(list[object], document["rules"])
    for order in (rules, rules[::-1]):
        with pytest.raises(Refused) as error:
            build_model({**document, "rules": order})
        assert {
            (issue.rule, issue.places[0].key_path[-1], issue.message) for issue in error.value.refusals
        } == {
            ("unknown-key", "extra_option", "undeclared rule key 'extra_option'"),
            ("unknown-key", "extra_field", "undeclared nodes field 'extra_field'"),
        }


@pytest.mark.parametrize(
    ("document", "address", "field", "value", "absent"),
    [
        (
            """
network: {nodes: {a: {}}}
physical:
  src: {}
  room: {expand: {vars: [{z: {physical: src, group_by: attrs.zone}}]}}
rules:
  - {nodes: a, set: {location: 'room[east]'}}
  - {physical: src, set: {attrs.zone: east}}
""",
            "a",
            "location",
            "room[east]",
            "",
        ),
        (
            """
network:
  nodes:
    s: {}
    g: {nodes: {x: {expand: {vars: [{p: {nodes: /s, match: {attrs.c2: 1}, group_by: attrs.c1}}]}}}}
rules:
  - {nodes: [g, s], match: {forwards: true}, set: {attrs.fwd: true}}
  - {nodes: s, set: {attrs.c1: 1}}
  - {nodes: s, match: {attrs.c1: 1}, set: {attrs.c2: 1}}
""",
            "s",
            "attrs.fwd",
            True,
            "g",
        ),
        (
            """
physical: {r: {}}
network: {nodes: {h: {location: r, nodes: {d: {}}}}}
rules:
  - {nodes: 'h/*', match: {location.attrs.kind: cold}, set: {attrs.mark: true}}
  - {physical: r, match: {attrs.c2: 1}, set: {attrs.kind: cold}}
  - {physical: r, set: {attrs.c1: 1}}
  - {physical: r, match: {attrs.c1: 1}, set: {attrs.c2: 1}}
""",
            "h/d",
            "attrs.mark",
            True,
            "",
        ),
        (
            """
physical: {r: {attrs.kind: cold}, q: {attrs.kind: warm}}
network:
  nodes:
    h: {location: {physical: '**', match: {attrs.main: true}}, nodes: {d: {}}}
rules:
  - {nodes: 'h/*', match: {location.attrs.kind: cold}, set: {attrs.mark: true}}
  - {physical: r, match: {attrs.c2: 1}, set: {attrs.main: true}}
  - {physical: r, set: {attrs.c1: 1}}
  - {physical: r, match: {attrs.c1: 1}, set: {attrs.c2: 1}}
""",
            "h/d",
            "attrs.mark",
            True,
            "",
        ),
    ],
)
def test_small_order_witnesses(document: str, address: str, field: str, value: object, absent: str) -> None:
    declared = cast(dict[str, object], yaml.safe_load(document))
    rules = cast(list[object], declared["rules"])
    for order in (rules, rules[::-1]):
        nodes = build_model({**declared, "rules": order}).nodes
        assert nodes.column(field).decode(nodes.rows([address])) == [value]
        if absent:
            assert nodes.column(field).decode(nodes.rows([absent])) == [Absent()]


def test_replayed_assignment_retains_its_original_place(tmp_path: Path) -> None:
    document = tmp_path / "fabric.yaml"
    document.write_text(
        """network:
  nodes:
    a: {}
    b: {}
    c: {expand: {vars: [{v: {links: w0, group_by: attrs.stage}}]}}
    d: {expand: {vars: [{v: {links: w1, group_by: attrs.stage}}]}}
  links:
    w0: {ends: [a, b], capacity: 10}
    w1: {ends: [a, {nodes: c, match: {forwards: true}}], capacity: 10}
    w2: {ends: [a, {nodes: d, match: {forwards: true}}], capacity: 10}
rules:
  - {links: w0, set: {metric: 7, attrs.stage: red}}
  - {links: w1, set: {metric: 8, attrs.stage: blue}}
  - {links: w2, set: {metric: 9}}
""",
        encoding="utf-8",
    )
    result = read_model(document)
    assert [result.links.identity(i) for i in range(3)] == ["w0 (a, b)", "w1 (a, c[red])", "w2 (a, d[blue])"]
    metric = result.links.column("metric")
    assert metric.decode([0, 1, 2]) == [7, 8, 9]
    initial = Place(str(document), 12, 31, ("rules", Index(0), "set", "metric"))
    mark = result.place(int(metric.place[0]))
    assert mark == initial and mark.key_path == initial.key_path
    effective = result.links.effective("metric")
    assert effective.places.pool[int(effective.places.places[0])] == (int(metric.place[0]),)


def test_independent_conditional_records_share_a_rebuild() -> None:
    nodes: dict[str, object] = {"root": {}}
    links: dict[str, object] = {}
    rules: list[dict[str, object]] = []
    for i in range(1, 5):
        node = f"site-{i}"
        nodes[node] = {}
        links[f"up-{i}"] = {
            "ends": ["root", {"nodes": node, "match": {"attrs.role": "edge"}}],
            "capacity": 10,
        }
        rules.append({"nodes": node, "set": {"attrs.role": "edge"}})

    with patch("netlab_model._evaluation.assemble_tables", wraps=assemble_tables) as assembly:
        model = build_model({"network": {"nodes": nodes, "links": links}, "rules": rules})
    assert assembly.call_count <= 2
    assert [model.links.identity(i) for i in range(len(model.links))] == [
        f"up-{i} (root, site-{i})" for i in range(1, 5)
    ]
    places = model.nodes.column("attrs.role").place
    assert [model.place(int(places[i])).key_path for i in range(1, 5)] == [
        ("rules", Index(i), "set", "attrs", "role") for i in range(4)
    ]


def test_membership_change_remaps_earlier_node_assignments() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "z": {},
                    "a": {"expand": {"vars": [{"v": {"nodes": "z", "group_by": "attrs.tag"}}]}},
                }
            },
            "rules": [{"nodes": "z", "set": {"attrs.tag": "blue"}}],
        }
    )
    assert list(model.nodes.addresses) == ["a[blue]", "z"]
    tag = model.nodes.column("attrs.tag")
    assert tag.decode([0, 1]) == [Absent(), "blue"]
    assert model.place(int(tag.place[1])).key_path == ("rules", Index(0), "set", "attrs", "tag")


def test_write_keeps_rule_occurrences_and_source_order(tmp_path: Path) -> None:
    inventory: dict[str, object] = {"network": {"nodes": {"a": {}, "b": {}}}}
    first = {"nodes": "*", "set": {"attrs.site": "west"}}
    second = {"nodes": "b", "match": {"attrs.site": "west"}, "set": {"attrs.marked": True}}
    merged = build_model({"network": {"nodes": {"a": {}, "b": {}, "c": {}}}, "rules": [first, second, first]})
    reversed_rule_sources = compose_records(
        inventory,
        {"rules": [second, first]},
        {
            "rules": [first],
            "network": {"nodes": {"c": {}}},
        },
    )
    assert reversed_rule_sources == merged
    assert compose_records(inventory, {"rules": [first, second]}, {"network": {"nodes": {"c": {}}}}) != merged
    assert merged.nodes.column("attrs.site").decode([0, 1, 2]) == ["west"] * 3
    for model, authored in (
        (merged, [first, second, first]),
        (reversed_rule_sources, [second, first, first]),
    ):
        output = write_model(model)
        written = yaml.safe_load(output)
        assert written["rules"] == authored
        doc = tmp_path / "written.yaml"
        doc.write_text(output, encoding="utf-8")
        reread = read_model(doc)
        assert reread == model
        written["network"]["nodes"]["d"] = {}
        later = build_model(written)
        assert later.nodes.column("attrs.site").decode(later.nodes.rows(["d"])) == ["west"]


def test_expansions_that_read_each_other_give_their_readers_one_level_and_the_same_reads() -> None:
    statement = Entry("rule", Place("records"))
    tag, capacity, written = (
        Access("nodes", "attrs.tag", ()),
        Access("links", "capacity", ()),
        Access("nodes", "attrs.written", ()),
    )
    expansions = Expansions()
    expansions.index.update({tag: 0, capacity: 1})
    expansions.own.extend([(tag,), (capacity, written)])
    expansions.shared.extend([(1,), (0,)])
    writer, first, second = (Computation("rule", "nodes", statement, name) for name in ("w", "a", "b"))
    writer.writes.add(written)
    first.reads.shared.add(0)
    second.reads.shared.add(1)
    order = Order([writer, first, second], expansions)
    # The first expansion reaches the written tag only through the second, which reads the first in turn.
    assert order.levels() == ((0,), (1, 2))
    assert order.reads(1) == order.reads(2) == {tag, capacity, written}
    assert order.link_fields(1) == order.link_fields(2) == frozenset({"capacity"})
    assert order.reads(0) == set() and order.link_fields(0) == frozenset()


@pytest.mark.parametrize("routes", (400, 2000))
def test_a_long_chain_of_routes_is_read(routes: int, tmp_path: Path) -> None:
    names = [f"w{i:04d}" for i in range(routes)]
    physical: dict[str, object] = {
        name: {"segments": [following]} for name, following in zip(names, [*names[1:], "leaf"], strict=True)
    }
    physical[names[0]] = {"segments": [names[1]], "physical": {"port": {"ends": ["/p", "/q"]}}}
    physical.update({"leaf": {"ends": ["p", "q"], "length": 1}, "p": {}, "q": {}})
    records: dict[str, object] = {
        "physical": physical,
        "network": {"nodes": {"node": {}}},
        "rules": [{"nodes": "node", "set": {"attrs.ok": True}}],
    }
    document = tmp_path / "chain.model.yaml"
    document.write_text(yaml.safe_dump(records, sort_keys=False), encoding="utf-8")
    # Each route is one segment long: the next route. The port reads its route's ends through them all.
    model = read_model(document)
    rows = model.physical.rows([names[0], names[-1], f"{names[0]}/port"])
    assert model.physical.effective("length").value.decode(rows) == [1, 1, 1]
    assert model.physical.effective("ends").value.decode(rows) == [("p", "q")] * 3
    assert model.nodes.column("attrs.ok").decode(model.nodes.rows(["node"])) == [True]


def _location_model() -> dict[str, Any]:
    return {
        "physical": {"p": {}},
        "network": {"nodes": {"a": {"location": "p"}}},
        "rules": [{"nodes": "a", "set": {"attrs.checked": True}}],
    }


def _wire_model() -> dict[str, Any]:
    return {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"w": {"ends": ["a", "b"], "capacity": 5}}},
        "rules": [{"links": "w", "match": {"ends": ["b", "a"]}, "set": {"attrs.checked": True}}],
    }


@pytest.mark.parametrize("recipe", ["relation", "selection"])
def test_literal_inputs_require_their_recipes(monkeypatch: pytest.MonkeyPatch, recipe: str) -> None:
    doc: dict[str, Any]
    if recipe == "relation":
        doc = _location_model()
        path = ("network", "nodes", "a", "location")
    else:
        doc = _wire_model()
        path = ("network", "links", "w", "ends", Index(0))
    model = build_model(doc)
    assert (model.nodes if recipe == "relation" else model.links).column("attrs.checked").decode([0]) == [
        True
    ]
    monkeypatch.delitem(cast(MutableMapping[str, object], COMPUTATIONS), recipe)
    with pytest.raises(Refused) as refused:
        build_model(doc)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.places) == (
        "missing-rule",
        f"the field schema must give the dependency recipe {recipe!r}",
        (Place("<records#1>", key_path=path),),
    )


def test_literal_location_waits_for_a_new_registry_read(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _location_model()
    doc["rules"][0]["match"] = {"location": "p"}
    assert build_model(doc).nodes.column("attrs.checked").decode([0]) == [True]
    recipe = deepcopy(dict(mapping(COMPUTATIONS["relation"])))
    cast(list[dict[str, object]], recipe["reads"]).append(
        {"kind": "node", "field": "attrs.checked", "over": "itself"}
    )
    monkeypatch.setitem(cast(MutableMapping[str, object], COMPUTATIONS), "relation", recipe)
    with pytest.raises(Refused) as refused:
        build_model(doc)
    (issue,) = refused.value.refusals
    rule = "{'nodes': 'a', 'match': {'location': 'p'}}"
    assert (issue.rule, issue.message, tuple(p.key_path for p in issue.places)) == (
        "cycle",
        f"dependency cycle: network/nodes/a location reads nodes.attrs.checked from {rule}; "
        f"{rule} reads nodes.relation:location from network/nodes/a location",
        (("network", "nodes", "a", "location"), ("rules", Index(0))),
    )


@pytest.mark.parametrize("conditional", [False, True])
def test_location_publication_keeps_the_layout(conditional: bool) -> None:
    doc = _location_model()
    if conditional:
        doc["network"]["nodes"]["a"]["location"] = {"physical": "p", "match": {"attrs.site": True}}
    field = "attrs.site" if conditional else "attrs.checked"
    doc["rules"] = [{"physical": "p", "set": {field: True}}]
    with patch("netlab_model._evaluation.assemble_tables", wraps=assemble_tables) as tables:
        model = build_model(doc)
    assert tables.call_count == 1
    assert model.nodes.effective("location").value.decode([0]) == ["p"]
    assert model.physical.column(field).decode([0]) == [True]


@pytest.mark.parametrize("missing", [("missing",), ("z", "b")])
def test_preview_refusals_do_not_rebuild_an_unrelated_location(missing: tuple[str, ...]) -> None:
    doc = _location_model()
    names = {name: "w" if len(missing) == 1 else name for name in missing}
    doc["network"]["links"] = {link: {"ends": ["a", name], "capacity": 5} for name, link in names.items()}
    with patch("netlab_model._evaluation.assemble_tables", wraps=assemble_tables) as tables:
        with pytest.raises(Refused) as refused:
            build_model(doc)
    assert [(r.rule, r.message, r.places[0].key_path) for r in refused.value.refusals] == [
        (
            "name-does-not-resolve",
            f"link {names[name]!r} end: {name!r} names no record",
            ("network", "links", names[name], "ends", Index(1)),
        )
        for name in sorted(missing)
    ]
    assert tables.call_count == 1


def test_literal_wire_batch_honours_a_new_selection_read(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _wire_model()
    assert build_model(doc).links.column("attrs.checked").decode([0]) == [True]
    recipe = deepcopy(dict(mapping(COMPUTATIONS["selection"])))
    cast(list[dict[str, object]], recipe["reads"]).append(
        {"kind": "link", "field": "attrs.checked", "over": "selected"}
    )
    monkeypatch.setitem(cast(MutableMapping[str, object], COMPUTATIONS), "selection", recipe)
    with pytest.raises(Refused) as refused:
        build_model(doc)
    (issue,) = refused.value.refusals
    rule = "{'links': 'w', 'match': {'ends': ['b', 'a']}}"
    assert (issue.rule, issue.message, issue.places[0].key_path) == (
        "cycle",
        f"dependency cycle: {rule} reads links.attrs.checked from {rule}",
        ("rules", Index(0)),
    )


def test_literal_demand_source_reads_priority_when_declared(monkeypatch: pytest.MonkeyPatch) -> None:
    doc: dict[str, Any] = {
        "network": {"nodes": {"a": {}, "b": {}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "rules": [{"demands": "d", "match": {"source": "a"}, "set": {"priority": 4}}],
    }
    assert build_model(doc).demands.column("priority").decode([0]) == [4]
    recipe = deepcopy(dict(mapping(COMPUTATIONS["relation"])))
    cast(list[dict[str, object]], recipe["reads"]).append(
        {"kind": "demand", "field": "priority", "over": "itself"}
    )
    monkeypatch.setitem(cast(MutableMapping[str, object], COMPUTATIONS), "relation", recipe)
    with pytest.raises(Refused) as refused:
        build_model(doc)
    (issue,) = refused.value.refusals
    rule = "{'demands': 'd', 'match': {'source': 'a'}}"
    assert (issue.rule, issue.message, tuple(place.key_path for place in issue.places)) == (
        "cycle",
        f"dependency cycle: demands/d source reads demands.priority from {rule}; "
        f"{rule} reads demands.relation:source from demands/d source",
        (("demands", "d", "source"), ("rules", Index(0))),
    )


def _orders(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Dependencies, Order]]:
    found: list[tuple[Dependencies, Order]] = []
    order = Dependencies.order

    def kept(dependencies: Dependencies, pending: Any = None) -> Order:
        result = order(dependencies, pending)
        found.append((dependencies, result))
        return result

    monkeypatch.setattr(Dependencies, "order", kept)
    return found


_TOUCHING = """
blueprints:
  Pod: {nodes: {leaf: {count: 2}, top: {}}, links: {up: {ends: [leaf, top], capacity: 4}}}
physical:
  A: {attrs.role: x, physical: {room: {}}}
  B: {attrs.role: y}
  s1: {ends: [A, B], length: 3}
  s2: {ends: [{physical: '*', match: {attrs.role: x}}, B], length: 2}
  route: {segments: [s1], physical: {port: {}, trace: {segments: [port]}}}
network:
  nodes:
    pod: {count: 2, blueprint: Pod}
    n: {location: A, attrs.role: x, nodes: {inner: {attrs.kind: edge}}}
    m: {location: {physical: '*', match: {attrs.role: y}}}
  links:
    l: {ends: [n/inner, m], via: route/trace, attrs.tag: t, links: {w1: {capacity: 2}, w2: {capacity: 3}}}
    k: {ends: [{nodes: '**', match: {attrs.kind: edge, location: A}}, m], capacity: 5}
domains:
  D: {nodes: 'pod/**', domains: E}
  E: {links: {match: {via.attrs.mark: 1}}}
  by: {expand: {vars: [{t: {links: '**', group_by: attrs.tag}}]}, links: {match: {attrs.tag: $t}}}
demands: {d: {source: pod/leaf, destination: m, rate: 1, mode: pairwise}}
failures: {f: {links: '**', any: 1}, g: {domains: D}}
questions: {q: {type: placement, demands: {match: {source: pod}}}}
rules:
- {physical: route/trace, set: {attrs.mark: 1}}
- {links: '**', match: {via.attrs.mark: 1, capacity: {'>': 1}}, set: {metric: 2}}
- {physical: route, match: {length: {'>': 2}}, set: {attrs.long: 1}}
"""


def test_the_recipes_foresee_every_field_that_an_access_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    # A field missed here would let a literal relation run before a step that it depends on.
    found = _orders(monkeypatch)
    build_model(yaml.safe_load(_TOUCHING))
    pairs: set[tuple[str, str, str, str]] = set()
    for dependencies, _ in found:
        expansions = dependencies.expansions
        for access, index in expansions.index.items():
            for read in expansions.flat(Reads(dependencies.document, shared={index})):
                pairs.add((access.kind, access.field, read.kind, field_steps(read.field)[0]))
        for kind, path, *written in pairs:
            dependencies._written = frozenset({cast(tuple[str, str], tuple(written))})  # pyright: ignore[reportPrivateUsage]
            dependencies._reaches.clear()  # pyright: ignore[reportPrivateUsage]
            assert dependencies._reaches_written(kind, path, dependencies.document), (kind, path, written)  # pyright: ignore[reportPrivateUsage]
    assert ("physical", "ends", "physical", "relation:segments") in pairs


_UNCONDITIONAL = """
physical: {p: {}}
network:
  nodes: {a: {location: {physical: '*', match: {attrs.ok: 1}}}, b: {}}
  links: {w: {ends: [a, b], links: {x: {capacity: 4, ends: [a, b]}}}}
domains: {D: {links: w/x, attrs.tag: 1}}
rules:
- {nodes: a, set: {attrs.tag: 1}}
"""
_CLOSED = """
- physical: p
  expand: {vars: [{t: {domains: D, match: {links: w/x}, group_by: attrs.tag}}]}
  set: {attrs.ok: $t}
"""


@pytest.mark.parametrize(
    "extra",
    [
        None,
        ("selection", {"kind": "node", "field": "location", "over": "selected"}),
        ("selection", {"kind": "node", "field": "relation", "over": "selected"}),
        ("wires", {"kind": "node", "field": "location", "over": "ends"}),
        ("wires", {"kind": "node", "field": "attrs.tag", "over": "ends"}),
        ("held_by", {"kind": "link", "field": "attrs.tag", "over": "holders"}),
    ],
)
@pytest.mark.parametrize("text", [_TOUCHING, _UNCONDITIONAL, _UNCONDITIONAL + _CLOSED])
def test_a_new_registry_read_orders_the_literal_relations(
    monkeypatch: pytest.MonkeyPatch, text: str, extra: tuple[str, dict[str, object]] | None
) -> None:
    # The recipes decide which reads can be left out, so nothing may change when none is left out.
    if extra is not None:
        name, row = extra
        recipe = deepcopy(dict(mapping(COMPUTATIONS[name])))
        cast(list[dict[str, object]], recipe["reads"]).append(row)
        monkeypatch.setitem(cast(MutableMapping[str, object], COMPUTATIONS), name, recipe)
    found = _orders(monkeypatch)

    def outcome() -> tuple[object, ...]:
        found.clear()
        try:
            result: object = write_model(build_model(yaml.safe_load(text)))
        except Refused as error:
            result = error.refusals
        return result, [
            (order.fixed, [step.selector for step in order.steps], order._depth)  # pyright: ignore[reportPrivateUsage]
            for _, order in found
        ]

    foreseen = outcome()

    def everything(*_: object) -> bool:
        return True

    monkeypatch.setattr(Dependencies, "_reaches_written", everything)
    assert foreseen == outcome()


def test_a_selection_that_reads_a_location_closes_a_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    document = _UNCONDITIONAL.replace("- {nodes: a, set: {attrs.tag: 1}}\n", "") + _CLOSED.lstrip()
    recipe = deepcopy(dict(mapping(COMPUTATIONS["selection"])))
    cast(list[dict[str, object]], recipe["reads"]).append(
        {"kind": "node", "field": "location", "over": "selected"}
    )
    build_model(yaml.safe_load(document))
    monkeypatch.setitem(cast(MutableMapping[str, object], COMPUTATIONS), "selection", recipe)
    with pytest.raises(Refused) as refused:
        build_model(yaml.safe_load(document))
    (issue,) = refused.value.refusals
    assert issue.rule == "cycle"
    assert "domains/D links reads nodes.relation:location from network/nodes/a location" in issue.message
    assert len(issue.places) == 4


def test_a_rule_does_not_order_the_literal_relations_it_cannot_touch(monkeypatch: pytest.MonkeyPatch) -> None:
    def document(size: int) -> dict[str, Any]:
        cables = {
            f"c{i}": {
                "ends": ["A", "B"],
                "length": 1,
                "physical": {"port": {}, "end": {"ends": ["/A", "/B"]}},
            }
            for i in range(size)
        }
        nodes = {f"n{i}": {"location": "A"} for i in range(size)}
        links = {f"l{i}": {"ends": [f"n{i}", "hub"], "capacity": 1, "via": f"c{i}/port"} for i in range(size)}
        return {
            "physical": {"A": {}, "B": {}, **cables},
            "network": {"nodes": {"hub": {"location": "B"}, **nodes}, "links": links},
            "rules": [{"nodes": "hub", "set": {"attrs.seen": True}}],
        }

    found = _orders(monkeypatch)
    model = build_model(document(8))
    build_model(document(32))
    (small, first), (large, second) = found
    assert len(small.expansions.own) == len(large.expansions.own)
    assert [step.operation for step in first.steps] == [step.operation for step in second.steps] == ["rule"]
    assert len(large.fixed.levels) > 32
    assert model.nodes.column("attrs.seen").decode(model.nodes.rows(["hub"])) == [True]

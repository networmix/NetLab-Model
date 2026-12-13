"""Hand values for the order of family and blueprint composition."""

from itertools import permutations
from pathlib import Path

import pytest
import yaml
from _composition_inputs import compose_files, compose_records

from netlab_model import (
    Absent,
    Index,
    Model,
    Refused,
    Table,
    build_model,
    read_model,
    write_model,
)

Document = dict[str, object]
Rule = list[Document]
SHAPES = ("count", "list", "grouped")
MODES = ("none", "unrelated", "family")
COORDINATES = ("east", "north", "south", "west")


@pytest.mark.parametrize(
    ("field", "text"),
    [
        (
            "ends",
            "network: {nodes: {a: {}, b: {}, c: {}}, links: "
            "{up: {count: 2, ends: [a, b], capacity: 1}, 'up[2]': {ends: [a, c]}}}",
        ),
        (
            "rate",
            "network: {nodes: {a: {}, b: {}, c: {}}}\n"
            "demands: {m: {expand: {vars: [{t: [b, c]}]}, source: a, destination: $t, "
            "rate: 10}, 'm[c]': {rate: 40}}",
        ),
        ("count", "network: {nodes: {leaf: {count: 4}, 'leaf[3]': {count: 2}}}"),
        (
            "destination",
            "network: {nodes: {a: {}, b: {}, c: {}}}\n"
            "demands: {d: {count: 2, source: a, destination: b, rate: 1}, 'd[2]': {destination: c}}",
        ),
    ],
)
def test_member_defining_conflict_suggests_writing_on_or_splitting_the_family(field: str, text: str) -> None:
    with pytest.raises(Refused) as error:
        build_model(yaml.safe_load(text))
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert [place.key_path[-1] for place in issue.places] == [field, field]
    assert "write it on the family, or split the family" in issue.message


def test_keyed_carrier_maps_disagree_at_one_level_inside_a_held_link() -> None:
    document = yaml.safe_load("""
physical:
  p: {}
  q: {}
  x: {ends: [p, q], physical: {lane: {count: 1}}}
  y: {ends: [p, q], physical: {lane: {count: 1}}}
  z: {ends: [p, q], physical: {lane: {count: 1}}}
network:
  nodes: {a: {location: p}, b: {location: q}}
  links:
    bundle:
      count: 2
      ends: [a, b]
      links: {w: {capacity: 10, via: {'x/lane[1]': 1}}}
    'bundle[2]': {links: {w: {via: {'y/lane[1]': 1}}}}
    'bundle[02]': {links: {w: {via: {'z/lane[1]': 1}}}}
""")
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.elements == ("bundle[2]/w",)
    assert [place.key_path for place in issue.places] == [
        ("network", "links", "bundle[02]", "links", "w", "via", "z/lane[1]"),
        ("network", "links", "bundle[2]", "links", "w", "via", "y/lane[1]"),
    ]


@pytest.mark.parametrize("spelling", ["dotted", "family", "rules", "files"])
def test_carrier_map_statements_each_name_the_whole_map(spelling: str, tmp_path: Path) -> None:
    text = (
        "physical: {p: {}, q: {}, x: {ends: [p, q]}, y: {ends: [p, q]}}\n"
        "network: {nodes: {a: {location: p}, b: {location: q}}, links: {LINKS}}\n"
    )
    via_x = "capacity: 10, via: {x: 1}"
    base = text.replace("LINKS", "l: {ends: [a, b], " + via_x + "}")
    if spelling == "dotted":
        first, second = base, "rules: [{links: l, set: {via.y: 1}}]"
    elif spelling == "family":
        first = text.replace("LINKS", "l: {count: 1, ends: [a, b], " + via_x + "}")
        second = "rules: [{links: 'l[1]', set: {via: {y: 1}}}]"
    elif spelling == "rules":
        first = text.replace("LINKS", "l: {ends: [a, b]}")
        second = "rules: [{links: l, set: {" + via_x + "}}, {links: l, set: {via: {y: 1}}}]"
    else:
        first, second = base, "network: {links: {l: {via: {y: 1}}}}"
    with pytest.raises(Refused) as error:
        if spelling == "files":
            left, right = tmp_path / "left.yaml", tmp_path / "right.yaml"
            left.write_text(first)
            right.write_text(second)
            compose_files([left, right])
        else:
            build_model(yaml.safe_load(first + second))
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.elements == ("l[1]" if spelling == "family" else "l",)
    assert issue.message.endswith("Write one map: the carriers this link runs over")


def test_parameter_replaces_ingress_map_inside_a_forwarding_record() -> None:
    model = build_model(
        yaml.safe_load("""
network: {nodes: {a: {}, b: {}}}
domains: {D1: {transit: false}, D2: {transit: false}}
results: {T: {}}
blueprints:
  Q:
    params: {forwarding: {table: T, domain: {a: D1}}}
    forwarding: required
questions:
  q: {type: placement, blueprint: Q, params: {forwarding: {domain: {b: D2}}}}
""")
    )
    assert model.questions.column("forwarding").decode([0]) == [{"table": "T", "domain": {"b": "D2"}}]


def _shape(form: str) -> tuple[Document, tuple[str, ...]]:
    if form == "count":
        return {"count": 4}, ("1", "2", "3", "4")
    column = list(COORDINATES) if form == "list" else {"nodes": "/inventory", "group_by": "attrs.zone"}
    return {"expand": {"vars": [{"z": column}]}}, COORDINATES


def _inventory() -> Document:
    return {
        "inventory": {"expand": {"vars": [{"z": list(COORDINATES)}]}, "attrs.zone": "$z"},
        "guard": {},
    }


def _rules(mode: str, selection: str = "site", *, kind: str = "nodes") -> Rule:
    target = "guard" if mode == "unrelated" else selection
    return [] if mode == "none" else [{kind: target, "set": {"attrs.test": True}}]


def _check_rule(model: Model, table: Table, mode: str, family: list[str], source: str) -> None:
    wanted: set[str] = set(family) if mode == "family" else {"guard"} if mode == "unrelated" else set()
    written = table.column("attrs.test")
    assert written.decode(range(len(table))) == [
        True if address in wanted else Absent() for address in table.addresses
    ]
    for row, address in enumerate(table.addresses):
        if address in wanted:
            place = model.place(int(written.place[row]))
            assert place.source == source
            assert place.key_path == ("rules", Index(0), "set", "attrs", "test")


def _check(
    model: Model,
    expected: list[str],
    tagged: list[str],
    mode: str,
    *,
    family_depth: int = 0,
    rule_source: str = "<records#1>",
) -> None:
    assert [address for address in model.nodes.addresses if "site" in address] == expected
    tag = model.nodes.column("attrs.mark")
    assert [
        address
        for address, value in zip(model.nodes.addresses, tag.decode(range(len(model.nodes))), strict=True)
        if value is True
    ] == tagged
    members = [address for address in expected if address.count("/") == family_depth]
    _check_rule(model, model.nodes, mode, members, rule_source)


@pytest.mark.parametrize("shape_owner", ("record", "blueprint"))
@pytest.mark.parametrize("form", SHAPES)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "change",
    (
        "none",
        "tag",
        "member-params",
        "same-blueprint",
        "other-blueprint",
        "missing-key",
        "matching-params",
        "different-params",
        "matching-field",
        "different-field",
        "two-edits",
    ),
)
def test_family_members_are_composed_before_instantiation(
    shape_owner: str, form: str, mode: str, change: str
) -> None:
    shape, coordinates = _shape(form)
    template: Document = {
        "params": {"port.count": 1},
        "attrs.vendor": "x",
        "nodes": {
            "port": {"count": "required"},
            "seed": {},
            "rack": {"expand": {"vars": [{"r": {"nodes": "seed", "group_by": "attrs.zone"}}]}},
            "cab": {"blueprint": "Cabinet"},
        },
    }
    family: Document = {"blueprint": "Site"}
    (family if shape_owner == "record" else template).update(shape)
    nodes = {**_inventory(), "site": family}
    first, second, third, _ = (f"site[{coordinate}]" for coordinate in coordinates)
    wanted_ports = dict.fromkeys(coordinates, 1)
    tags: list[str] = []
    refused = None
    if change == "tag":
        nodes[second] = {"attrs.mark": True}
        tags.append(second)
    elif change == "member-params":
        nodes[second] = {"params": {"port.count": 2}}
        wanted_ports[coordinates[1]] = 2
    elif change == "same-blueprint":
        nodes[second] = {"blueprint": "Site"}
    elif change == "other-blueprint":
        nodes[second] = {"blueprint": "Cabinet"}
        refused = "stated-twice"
    elif change == "missing-key":
        nodes["site[99]" if form == "count" else "site[missing]"] = {"attrs.mark": True}
        refused = "name-does-not-resolve"
    elif change in {"matching-params", "different-params"}:
        different = change == "different-params"
        family["params"] = {"port.count": 2}
        nodes[second] = {"params": {"port.count": 3 if different else 2}}
        wanted_ports = dict.fromkeys(coordinates, 2)
        refused = "stated-twice" if different else None
    elif change in {"matching-field", "different-field"}:
        different = change == "different-field"
        nodes[second] = {"attrs.vendor": "y" if different else "x"}
        refused = "stated-twice" if different else None
    elif change == "two-edits":
        nodes[first] = {"attrs.mark": True, "nodes": {"seed": {"attrs.zone": "blue"}}}
        nodes[third] = {"params": {"port.count": 2}}
        tags.append(first)
        wanted_ports[coordinates[2]] = 2
    if change == "two-edits":
        for coordinate in coordinates[1:]:
            overlay = nodes.setdefault(f"site[{coordinate}]", {})
            assert isinstance(overlay, dict)
            overlay["nodes"] = {"seed": {"attrs.zone": "red"}}
    else:
        family["nodes"] = {"seed": {"attrs.zone": "red"}}
    document: Document = {
        "blueprints": {"Site": template, "Cabinet": {"nodes": {"inside": {}}}},
        "network": {"nodes": nodes},
        "rules": _rules(mode),
    }
    if refused:
        with pytest.raises(Refused) as error:
            build_model(document)
        assert {issue.rule for issue in error.value.refusals} == {refused}
        if refused == "stated-twice":
            assert all(len(issue.places) == 2 for issue in error.value.refusals)
        return
    expected: list[str] = []
    for coordinate, port_count in wanted_ports.items():
        site = f"site[{coordinate}]"
        zone = "blue" if site == first and change == "two-edits" else "red"
        expected.extend((site, f"{site}/cab", f"{site}/cab/inside"))
        expected.extend(f"{site}/port[{index}]" for index in range(1, port_count + 1))
        expected.extend((f"{site}/rack[{zone}]", f"{site}/seed"))
    _check(build_model(document), expected, tags, mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("kind", "body"),
    (
        ("links", {"ends": ["a", "b"], "capacity": 10}),
        ("physical", {}),
        ("domains", {}),
        ("demands", {"source": "a", "destination": "b", "rate": 1}),
        ("failures", {"nodes": "a"}),
        ("questions", {"type": "placement"}),
        ("components", {}),
        ("results", {}),
        ("candidates", {}),
    ),
)
def test_composition_in_other_sections(mode: str, kind: str, body: Document) -> None:
    document: dict[str, Document] = {
        "network": {"nodes": {"a": {}, "b": {}, "guard": {}}},
        "domains": {"ad": {"transit": False}, "bd": {"transit": False}},
        "questions": {"q": {"type": "placement"}},
        "blueprints": {"Group": {"count": 4, "attrs.vendor": "x"}},
    }
    family = {
        "guard": body,
        "site": {"blueprint": "Group", **body},
        "site[2..3]": {"attrs.mark": True},
    }
    if kind == "links":
        document["network"][kind] = family
    elif kind in {"peers", "candidates"}:
        document["routing" if kind == "peers" else "plan"] = {kind: family}
    else:
        document.setdefault(kind, {}).update(family)
    if kind == "candidates":
        with pytest.raises(Refused, match="undeclared section 'plan'") as error:
            compose_records(document, {"rules": _rules(mode, "candidates/site", kind="plan")})
        assert any(issue.places[0].key_path == ("plan",) for issue in error.value.refusals)
        return
    section, name = kind, "site"
    rules = _rules(mode, name, kind=section)
    if kind == "results" and rules:
        with pytest.raises(Refused) as error:
            compose_records(document, {"rules": rules})
        (issue,) = error.value.refusals
        assert issue.rule == "not-settable"
        place = issue.places[0]
        assert place.source == "<records#2>"
        assert place.key_path == ("rules", Index(0), "set", "attrs", "test")
        return
    model = compose_records(document, {"rules": rules})
    table = model.tables()[section]
    rows = table.rows([name])
    members = [f"{name}[{index}]" for index in range(1, 5)]
    assert table.address(rows) == members
    assert table.column("attrs.vendor").decode(rows) == ["x"] * 4
    assert table.column("attrs.mark").decode(rows) == [Absent(), True, True, Absent()]
    _check_rule(model, table, mode, members, "<records#2>")
    if kind == "links":
        assert table.column("end_a").decode(rows) == ["a"] * 4
        assert table.column("end_b").decode(rows) == ["b"] * 4


@pytest.mark.parametrize("form", SHAPES)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("holders", (1, 2))
@pytest.mark.parametrize("entrypoint", ("records", "files"))
def test_composed_children_are_the_same_across_input_boundaries(
    tmp_path: Path, form: str, mode: str, holders: int, entrypoint: str
) -> None:
    shape, coordinates = _shape(form)
    base = {
        "blueprints": {
            "Site": {**shape, "params": {"leaf.count": 1}, "nodes": {"leaf": {"count": "required"}}}
        },
        "network": {
            "nodes": {**_inventory(), "dc": {"count": holders, "nodes": {"site": {"blueprint": "Site"}}}}
        },
        "rules": _rules(mode, "dc/site"),
    }

    def overlay(fields: Document) -> Document:
        return {"network": {"nodes": {"dc": {"nodes": {f"site[{coordinates[1]}]": fields}}}}}

    documents = [base, overlay({"attrs.mark": True}), overlay({"params": {"leaf.count": 2}})]
    expected: list[str] = []
    tags: list[str] = []
    for parent in range(1, holders + 1):
        for index, coordinate in enumerate(coordinates):
            site = f"dc[{parent}]/site[{coordinate}]"
            expected.extend((site, f"{site}/leaf[1]"))
            if index == 1:
                expected.append(f"{site}/leaf[2]")
                tags.append(site)
    if entrypoint == "files":
        paths = [tmp_path / f"{index}.yaml" for index in range(len(documents))]
        for path, document in zip(paths, documents, strict=True):
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
        for file_order in permutations(paths):
            _check(compose_files(file_order), expected, tags, mode, family_depth=1, rule_source=str(paths[0]))
    else:
        for document_order in permutations(documents):
            source = f"<records#{document_order.index(base) + 1}>"
            _check(compose_records(*document_order), expected, tags, mode, family_depth=1, rule_source=source)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("shape_owner", ("record", "blueprint"))
@pytest.mark.parametrize("form", ("list", "grouped"))
@pytest.mark.parametrize(
    ("key", "refusal"),
    (
        ("site[north][*]", None),
        ("site[*][a]", None),
        ("site[*][*]", "invalid-name"),
        ("site[north][a]", "selection-finds-nothing"),
        ("site[east][a]", "name-does-not-resolve"),
        ("site[north]", "index-arity"),
    ),
)
def test_partial_stars_and_holes_in_a_zipped_family(
    mode: str, shape_owner: str, form: str, key: str, refusal: str | None
) -> None:
    column: object = (
        {"nodes": "/inventory", "group_by": "attrs.zone"} if form == "grouped" else ["north", "south"]
    )
    shape: Document = {"expand": {"vars": [{"z": column}, {"p": ["b", "a"]}], "mode": "zip"}}
    nodes: Document = {
        "guard": {},
        "inventory": {"expand": {"vars": [{"z": ["north", "south"]}]}, "attrs.zone": "$z"},
        "site": {"blueprint": "Site"} if shape_owner == "blueprint" else shape,
        key: {"attrs.mark": True},
    }
    document: Document = {
        "network": {"nodes": nodes},
        "rules": _rules(mode),
    }
    if shape_owner == "blueprint":
        document["blueprints"] = {"Site": shape}
    if refusal is not None:
        with pytest.raises(Refused) as error:
            build_model(document)
        (issue,) = error.value.refusals
        assert issue.rule == refusal
        assert issue.places[0].key_path == ("network", "nodes", key)
    else:
        expected = ["site[north][b]", "site[south][a]"]
        _check(build_model(document), expected, [expected[key == "site[*][a]"]], mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("key", "overlays", "refusal"),
    (
        ("site[2..3]", {"site[3]": {"attrs.mark": True}}, None),
        ("site[2..3]", {"site[3]": {"attrs.mark": False}}, "stated-twice"),
        ("site[group 1 of size 2]", {}, None),
        ("site[*]", {}, "invalid-name"),
        ("site[2]", {"site[3]": {"blueprint": "Shape"}}, "rule-refused"),
    ),
)
def test_counted_overlays(mode: str, key: str, overlays: Document, refusal: str | None) -> None:
    document = {
        "network": {"nodes": {"guard": {}, "site": {"count": 4}, key: {"attrs.mark": True}, **overlays}},
        "blueprints": {"Shape": {"count": 2}},
        "rules": _rules(mode),
    }
    if refusal is not None:
        with pytest.raises(Refused) as error:
            build_model(document)
        assert {issue.rule for issue in error.value.refusals} == {refusal}
    else:
        first = 1 if key == "site[group 1 of size 2]" else 2
        _check(
            build_model(document),
            [f"site[{i}]" for i in range(1, 5)],
            [f"site[{first}]", f"site[{first + 1}]"],
            mode,
        )


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("filled", (True, False))
def test_blueprint_top_count_gap(mode: str, filled: bool) -> None:
    family = {"blueprint": "Site", **({"count": 4} if filled else {})}
    base = {
        "blueprints": {"Site": {"count": "required", "nodes": {"unit": {"count": 1}}}},
        "network": {"nodes": {"guard": {}, "site": family, "site[2]": {"attrs.mark": True}}},
        "rules": _rules(mode),
    }
    if filled:
        expected = [path for index in range(1, 5) for path in (f"site[{index}]", f"site[{index}]/unit[1]")]
        _check(build_model(base), expected, ["site[2]"], mode)
    else:
        with pytest.raises(Refused) as error:
            build_model(base)
        (issue,) = error.value.refusals
        assert issue.rule == "presence"
        assert issue.elements == ("site",)
        assert any(place.key_path == ("network", "nodes", "site") for place in issue.places)


@pytest.mark.parametrize("template", (False, True))
@pytest.mark.parametrize("mode", MODES)
def test_a_keyed_grouped_family_is_settled_separately_under_each_holder(template: bool, mode: str) -> None:
    holdings: Document = {
        "seed": {"count": 2},
        "seed[1]": {"attrs.zone": "red"},
        "rack": {
            "expand": {"vars": [{"r": {"nodes": "seed", "group_by": "attrs.zone"}}]},
            "nodes": {"leaf": {}},
        },
        "rack[red]": {"attrs.mark": True},
    }
    site = {"count": 2, **({"blueprint": "Site"} if template else {"nodes": holdings})}
    nodes: Document = {"guard": {}, "site": site}
    zones = ("blue", "green")
    for index, zone in enumerate(zones, 1):
        nodes[f"site[{index}]"] = {"nodes": {"seed[2]": {"attrs.zone": zone}}}
    blueprints: Document = {"Site": {"nodes": holdings}} if template else {}
    document: Document = {
        "blueprints": blueprints,
        "network": {
            "nodes": nodes,
            "links": {"up": {"ends": ["guard", "site/rack[red]/leaf"], "capacity": 10}},
        },
        "rules": _rules(mode, "site/rack"),
    }
    model = build_model(document)
    expected = [
        f"site[{index}]/rack[{zone}]" for index, other in enumerate(zones, 1) for zone in (other, "red")
    ]
    rows = model.nodes.rows(["site/rack"])
    assert model.nodes.address(rows) == expected
    assert model.nodes.column("attrs.mark").decode(rows) == [Absent(), True, Absent(), True]
    _check_rule(model, model.nodes, mode, expected, "<records#1>")
    assert model.links.column("end_a").decode(range(len(model.links))) == ["guard", "guard"]
    assert model.links.column("end_b").decode(range(len(model.links))) == [
        "site[1]/rack[red]/leaf",
        "site[2]/rack[red]/leaf",
    ]


@pytest.mark.parametrize("form", ("count", "zip"))
@pytest.mark.parametrize("cycle", (False, True))
def test_location_dependencies_use_the_receiving_members(form: str, cycle: bool) -> None:
    shape: Document
    if form == "count":
        shape = {"count": 4}
        chosen = "site[2]"
    else:
        shape = {
            "expand": {
                "mode": "zip",
                "vars": [{"r": ["east", "north", "south", "west"]}, {"c": ["a", "b", "c", "d"]}],
            }
        }
        chosen = "site[north][b]"
    document: Document = {
        "blueprints": {"Site": {"location": "required", "params": {"location": "other"}}},
        "network": {
            "nodes": {
                "site": {"blueprint": "Site", **shape},
                chosen: {"params": {"location": "other" if cycle else "chosen"}},
            }
        },
        "physical": {"chosen": {"attrs.zone": "green"}, "other": {}},
        "rules": [
            {"nodes": chosen, "match": {"location.attrs.zone": "green"}, "set": {"attrs.seen": "ok"}},
            {
                "expand": {"vars": [{"v": {"nodes": chosen, "group_by": "attrs.seen"}}]},
                "physical": "other",
                "set": {"attrs.zone": "$v"},
            },
        ],
    }
    if cycle:
        with pytest.raises(Refused) as error:
            build_model(document)
        (issue,) = error.value.refusals
        assert issue.rule == "cycle"
        assert "physical.attrs.zone" in issue.message
        return
    model = build_model(document)
    assert model.nodes.column("location").decode(model.nodes.rows(["site"])) == [
        "other",
        "chosen",
        "other",
        "other",
    ]
    assert model.nodes.column("attrs.seen").decode(model.nodes.rows([chosen])) == ["ok"]
    assert model.physical.column("attrs.zone").decode(model.physical.rows(["other"])) == ["ok"]


@pytest.mark.parametrize("mode", MODES[:2])
@pytest.mark.parametrize("form", ("count", "grouped"))
def test_an_empty_shape_has_no_blueprint_instance_to_complete(mode: str, form: str) -> None:
    shape = (
        {"count": 0}
        if form == "count"
        else {"expand": {"vars": [{"r": {"nodes": "guard", "group_by": "attrs.unset"}}]}}
    )
    model = build_model(
        {
            "blueprints": {"Site": {**shape, "location": "required"}},
            "network": {"nodes": {"guard": {}, "site": {"blueprint": "Site"}}},
            "rules": _rules(mode),
        }
    )
    assert list(model.nodes.addresses) == ["guard"]
    _check_rule(model, model.nodes, mode, [], "<records#1>")


@pytest.mark.parametrize("form", ("count", "grouped"))
def test_empty_holders_do_not_instantiate_their_children(form: str) -> None:
    shape = (
        {"count": 0}
        if form == "count"
        else {"expand": {"vars": [{"r": {"nodes": "guard", "group_by": "attrs.unset"}}]}}
    )
    model = build_model(
        {
            "blueprints": {"Device": {"location": "required"}},
            "network": {
                "nodes": {"guard": {}, "site": {**shape, "nodes": {"switch": {"blueprint": "Device"}}}}
            },
        }
    )
    assert list(model.nodes.addresses) == ["guard"]


def test_grouping_waits_for_links_that_the_family_creates() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {}, "b": {}, "gateway": {"blueprint": "Gateway"}},
                    "links": {"feed": {"ends": ["a", "b"], "attrs.zone": "east"}},
                },
                "blueprints": {
                    "Gateway": {
                        "expand": {"vars": [{"z": {"links": "**", "group_by": "attrs.zone"}}]},
                        "links": {"uplink": {"ends": ["/a", "/b"]}},
                    }
                },
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "cycle"
    assert "links.members" in issue.message


@pytest.mark.parametrize("override", (0, 1))
def test_grouping_waits_for_nonzero_holder_parameter_overrides(override: int) -> None:
    document = {
        "network": {
            "nodes": {
                "a": {},
                "b": {},
                "gateway": {"blueprint": "Gateway"},
                "gateway[east]": {"params": {"uplink.count": override}},
            },
            "links": {"feed": {"ends": ["a", "b"], "attrs.zone": "east", "capacity": 10}},
        },
        "blueprints": {
            "Gateway": {
                "params": {"uplink.count": 0},
                "expand": {"vars": [{"z": {"links": "**", "group_by": "attrs.zone"}}]},
                "links": {"uplink": {"ends": ["/a", "/b"], "count": "required", "capacity": 10}},
            }
        },
    }
    if override:
        with pytest.raises(Refused) as error:
            build_model(document)
        (issue,) = error.value.refusals
        assert issue.rule == "cycle"
        assert "links.members" in issue.message
    else:
        model = build_model(document)
        assert list(model.nodes.addresses) == ["a", "b", "gateway[east]"]
        assert list(model.links.addresses) == ["feed"]


def test_blueprint_rosters_can_unite_when_the_receiving_kind_is_known(tmp_path: Path) -> None:
    inventory: Document = {"network": {"nodes": {"a": {}, "b": {}}}}
    first = {"blueprints": {"Area": {"nodes": "a"}}}
    second = {"blueprints": {"Area": {"nodes": "b"}}}
    assert compose_records(inventory, first) != compose_records(inventory, second)
    for a, b in ((first, second), (second, first)):
        with pytest.raises(Refused) as error:
            compose_records(inventory, a, b)
        (issue,) = error.value.refusals
        assert issue.rule == "missing-rule"
        assert {(place.source, place.key_path) for place in issue.places} == {
            ("<records#2>", ("blueprints", "Area", "nodes")),
            ("<records#3>", ("blueprints", "Area", "nodes")),
        }
    instanced = compose_records(inventory, first, second, {"domains": {"D": {"blueprint": "Area"}}})
    output = tmp_path / "area.yaml"
    written = write_model(instanced)
    assert yaml.safe_load(written)["blueprints"]["Area"]["nodes"] == ["a", "b"]
    output.write_text(written, encoding="utf-8")
    reread = read_model(output)
    assert reread == instanced
    assert reread.nodes.address(reread.domains.relation("nodes").targets_at(0)) == ["a", "b"]


def test_grouped_members_keep_distinct_family_and_keyed_end_statements() -> None:
    base = {
        "blueprints": {
            "Pair": {
                "capacity": 10,
                "expand": {"vars": [{"z": {"nodes": "inventory", "group_by": "attrs.zone"}}, {"i": [1, 2]}]},
            }
        },
        "network": {"nodes": {"edge": {"count": 2}, "spine": {}, "inventory": {"attrs.zone": "east"}}},
    }
    bound = compose_records(
        base, {"network": {"links": {"up": {"blueprint": "Pair", "ends": ["edge[$i]", "spine"]}}}}
    )
    keyed = compose_records(
        base,
        {
            "network": {
                "links": {
                    "up": {"blueprint": "Pair"},
                    "up[east][1]": {"ends": ["spine", "edge[1]"]},
                    "up[east][2]": {"ends": ["spine", "edge[2]"]},
                }
            }
        },
    )
    assert [bound.links.identity(row) for row in range(len(bound.links))] == [
        keyed.links.identity(row) for row in range(len(keyed.links))
    ]
    assert bound != keyed and keyed != bound


@pytest.mark.parametrize(("mark", "count"), ((2, 2), (1, 3)))
def test_bound_holder_location_preserves_child_declaration_differences(mark: int, count: int) -> None:
    def site(port: int, total: int) -> Document:
        return {
            "network": {
                "nodes": {
                    "site": {
                        "expand": {"vars": [{"k": [1, 2]}]},
                        "location": "room[$k]",
                        "nodes": {"port": {"count": total}, f"port[{port}]": {"attrs.role": "spare"}},
                    }
                }
            }
        }

    physical = {"physical": {"room": {"count": 2}}}
    first = compose_records(physical, site(1, 2))
    second = compose_records(site(mark, count), physical)
    assert len(first.nodes) == 6 and len(second.nodes) == 2 * (1 + count)
    assert first != second and second != first


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("form", ("count", "grouped"))
def test_a_blueprint_parameter_can_supply_its_top_shape(mode: str, form: str) -> None:
    shape, coordinates = _shape(form)
    key = f"site[{coordinates[1]}]"
    model = build_model(
        {
            "blueprints": {"Site": {"params": shape}},
            "network": {"nodes": {**_inventory(), "site": {"blueprint": "Site"}, key: {"attrs.mark": True}}},
            "rules": _rules(mode),
        }
    )
    _check(model, [f"site[{coordinate}]" for coordinate in coordinates], [key], mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("form", SHAPES)
def test_a_member_can_take_its_own_blueprint_without_a_shape(mode: str, form: str) -> None:
    shape, coordinates = _shape(form)
    key = f"site[{coordinates[1]}]"
    model = build_model(
        {
            "blueprints": {"Cabinet": {"nodes": {"unit": {"count": 2}}}},
            "network": {"nodes": {**_inventory(), "site": shape, key: {"blueprint": "Cabinet"}}},
            "rules": _rules(mode),
        }
    )
    expected = [f"site[{coordinate}]" for coordinate in coordinates]
    expected[2:2] = [f"{key}/unit[1]", f"{key}/unit[2]"]
    _check(model, expected, [], mode)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("form", SHAPES)
def test_blueprint_shape_and_record_shape_agree_when_both_are_written(mode: str, form: str) -> None:
    shape, coordinates = _shape(form)
    key = f"site[{coordinates[1]}]"
    model = build_model(
        {
            "blueprints": {"Site": shape},
            "network": {
                "nodes": {**_inventory(), "site": {"blueprint": "Site", **shape}, key: {"attrs.mark": True}},
            },
            "rules": _rules(mode),
        }
    )
    _check(model, [f"site[{coordinate}]" for coordinate in coordinates], [key], mode)


def test_rules_with_counting_cycles_only_intersect_inside_the_family() -> None:
    model = build_model(
        {
            "network": {"nodes": {"item": {"count": 5}}},
            "rules": [
                {
                    "nodes": "item[position 1 in cycles of 3]",
                    "match": {"attrs.right": {"exists": False}},
                    "set": {"attrs.left": True},
                },
                {
                    "nodes": "item[position 2 in cycles of 4]",
                    "match": {"attrs.left": {"exists": False}},
                    "set": {"attrs.right": True},
                },
            ],
        }
    )
    assert model.nodes.column("attrs.left").decode(range(5)) == [True, Absent(), Absent(), True, Absent()]
    assert model.nodes.column("attrs.right").decode(range(5)) == [
        Absent(),
        True,
        Absent(),
        Absent(),
        Absent(),
    ]


def test_selection_coordinate_cannot_supply_a_step_name() -> None:
    document: Document = {
        "physical": {"p": {"count": 2}},
        "network": {"nodes": {"n": {"expand": {"vars": [{"site": ["p"]}]}}}},
        "rules": [{"nodes": "n[$k]", "set": {"location": "$k[1]"}}],
    }
    with pytest.raises(Refused) as failure:
        build_model(document)
    (issue,) = failure.value.refusals
    assert issue.rule == "binding-not-allowed"
    assert issue.places[0].key_path[-2:] == ("set", "location")

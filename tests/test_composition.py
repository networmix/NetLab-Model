"""Observable composition and member identity through the public entry points."""

from __future__ import annotations

from pathlib import Path

import pytest
from _composition_inputs import compose_files, compose_records

from netlab_model import (
    Absent,
    CoordinateKind,
    Index,
    Model,
    Place,
    Refused,
    build_model,
    read_model,
    select,
    write_model,
)


def file(tmp_path: Path, text: str, name: str = "model.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def addresses(model: Model, kind: str) -> list[str]:
    table = model.tables()[kind]
    return table.address(range(len(table)))


def test_routes_match_only_when_every_segment_matches(tmp_path: Path) -> None:
    path = file(
        tmp_path,
        """physical:
  A: {}
  B: {}
  C: {}
  s1: {ends: [A, B], attrs.owner: x}
  s2: {ends: [B, C], attrs.owner: x}
  s3: {ends: [B, C], attrs.owner: y}
  r1: {segments: [s1, s2]}
  r2: {segments: [s1, s3]}
failures:
  all-x: {physical: '**', match: {segments.attrs.owner: x}}
""",
    )
    model = read_model(path)
    route = model.failures.relation("physical")
    assert route.offsets.tolist() == [0, 1]
    assert model.physical.address(route.targets) == ["r1"]
    segments = model.physical.relation("segments")
    assert model.physical.address(segments.targets) == ["s1", "s2", "s1", "s3"]
    found = select(model, {"physical": "**", "match": {"segments.attrs.owner": "x"}})
    assert found.kind == "physical" and model.physical.address(found.rows) == ["r1"]
    missing = file(tmp_path, "physical: {r: {segments: [missing]}}", "missing.yaml")
    with pytest.raises(Refused) as error:
        read_model(missing)
    (refusal,) = error.value.refusals
    assert refusal.rule == "name-does-not-resolve" and refusal.elements == ("missing",)
    assert refusal.places[0].source == str(missing)


def test_whole_numeric_count_and_exact_expand_coordinates() -> None:
    model = build_model(
        {
            "physical": {
                "n": {"expand": {"vars": [{"i": [3, -2, "a", 10, 9223372036854775808]}]}},
                "x": {"count": 2.0},
            }
        }
    )
    assert addresses(model, "physical") == [
        "n[3]",
        "n[10]",
        "n[9223372036854775808]",
        "n[-2]",
        "n[a]",
        "x[1]",
        "x[2]",
    ]
    coordinates = model.physical.coordinates
    assert coordinates.coord_kind[:, 0].tolist() == [1, 1, CoordinateKind.EXACT, 1, CoordinateKind.NAME, 1, 1]
    assert coordinates.exact[(2, 0)] == 9223372036854775808
    assert coordinates.coord_rank[:, 0].tolist() == [0, 1, 2, 3, 4, 0, 1]
    with pytest.raises(Refused) as error:
        build_model({"physical": {"x": {"count": 2.5}}})
    (refusal,) = error.value.refusals
    assert refusal.rule == "missing-rule" and refusal.missing_rule is not None
    assert refusal.places == (Place("<records#1>", key_path=("physical", "x", "count")),)


def test_keyed_members_and_zip_sparse_slices() -> None:
    base: dict[str, object] = {
        "network": {"nodes": {"x": {}, "y": {}}},
        "demands": {
            "m": {
                "expand": {"vars": [{"s": ["north", "south"]}, {"t": ["b", "a"]}], "mode": "zip"},
                "source": "x",
                "destination": "y",
            },
            "m[north][*]": {"rate": 5},
        },
    }
    keyed = {"demands": {"m[*][a]": {"rate": 6}}}
    model = compose_records(base, keyed)
    assert addresses(model, "demands") == ["m[north][b]", "m[south][a]"]
    assert model.demands.column("rate").decode([0, 1]) == [5, 6]
    for address in ("m[north][a]", "m[north][*]"):
        other = {"demands": {address: {"rate": 45}}}
        with pytest.raises(Refused) as error:
            compose_records(base, keyed, other)
        (refusal,) = error.value.refusals
        if address == "m[north][a]":
            assert refusal.rule == "selection-finds-nothing"
            assert refusal.places[0].source == "<records#3>"
        else:
            assert refusal.rule == "stated-twice"
            assert [(place.source, place.key_path[-1]) for place in refusal.places] == [
                ("<records#1>", "rate"),
                ("<records#3>", "rate"),
            ]


def test_bundle_places_and_link_member_rows() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"s": {}, "t": {}},
                "links": {
                    "bundle": {"count": 12, "ends": ["s", "t"]},
                    "bundle[1..10]": {"capacity": 9},
                    "bundle[11]": {"capacity": 0},
                    "bundle[12]": {"capacity": 9},
                },
            }
        }
    )
    rows = list(range(12))
    assert model.links.address(rows) == [f"bundle[{i}]" for i in range(1, 13)]
    capacity = model.links.column("capacity")
    assert capacity.decode(rows) == [9] * 10 + [0, 9]
    assert [model.place(int(capacity.place[i])).key_path[-2] for i in rows] == (
        ["bundle[1..10]"] * 10 + ["bundle[11]", "bundle[12]"]
    )
    assert model.links.link_rows([("bundle[11]", "t", "s")]).tolist() == [10]


def test_blueprint_parameters_override_defaults_and_keep_nested_scope() -> None:
    declarations = {
        "blueprints": {
            "pod": {
                "params": {"leaf.count": 4},
                "nodes": {"leaf": {"count": "required"}, "spine": {"count": 2}},
            },
            "site": {"nodes": {"p": {"blueprint": "pod"}}},
        },
        "network": {
            "nodes": {
                "east": {"blueprint": "site", "nodes": {"p": {"params": {"leaf.count": 6}}}},
                "west": {"blueprint": "site"},
            }
        },
    }
    model = build_model(declarations)
    names = addresses(model, "nodes")
    assert [name for name in names if name.startswith("east/p/leaf")] == [
        f"east/p/leaf[{i}]" for i in range(1, 7)
    ]
    assert [name for name in names if name.startswith("west/p/leaf")] == [
        f"west/p/leaf[{i}]" for i in range(1, 5)
    ]
    with pytest.raises(Refused) as error:
        compose_records(
            declarations, {"network": {"nodes": {"bad": {"blueprint": "pod", "params": {"spine.count": 3}}}}}
        )
    (refusal,) = error.value.refusals
    assert refusal.rule == "unknown-key"
    assert refusal.places == (
        Place("<records#2>", key_path=("network", "nodes", "bad", "params", "spine.count")),
    )


def test_overlay_uses_its_own_expansion_bindings() -> None:
    model = compose_records(
        {
            "physical": {
                "A": {},
                "B": {},
                "feed": {"expand": {"vars": [{"j": ["a", "b"]}]}, "ends": ["A", "B"]},
                "long": {
                    "expand": {
                        "vars": [{"s": ["north", "north", "south"]}, {"h": ["a", "b", "b"]}],
                        "mode": "zip",
                    },
                    "ends": ["A", "B"],
                    "physical": {"rail": {}},
                },
            }
        },
        {"physical": {"long[north][*]": {"physical": {"rail": {"segments": ["/feed[$h]"]}}}}},
    )
    first, second, third = map(
        int, model.physical.rows(["long[north][a]/rail", "long[north][b]/rail", "long[south][b]/rail"])
    )
    relation = model.physical.relation("segments")
    assert model.physical.address(relation.targets_at(first)) == ["feed[a]"]
    assert model.physical.address(relation.targets_at(second)) == ["feed[b]"]
    assert relation.targets_at(third).size == 0


def test_declared_effective_location_and_disabled_refusals() -> None:
    topology: dict[str, object] = {
        "physical": {"A": {}},
        "network": {"nodes": {"S": {"location": "A", "nodes": {"x": {}}}, "a": {}, "b": {}, "y": {}}},
    }
    model = build_model(topology)
    assert model.nodes.column("location").decode([0, 1, 4]) == ["A", Absent(), Absent()]
    loc = model.nodes.effective("location")
    assert loc.value.decode([0, 1, 4]) == ["A", "A", Absent()]
    assert loc.source[[0, 1, 4]].tolist() == [0, 0, -1]
    with pytest.raises(Refused, match="undeclared field 'disabled'") as error:
        build_model({"network": {"nodes": {"a": {"disabled": True}}, "links": {"l": {"disabled": False}}}})
    assert [issue.rule for issue in error.value.refusals] == ["unknown-key", "unknown-key"]
    assert [issue.places[0].key_path for issue in error.value.refusals] == [
        ("network", "links", "l", "disabled"),
        ("network", "nodes", "a", "disabled"),
    ]


def test_domain_union_independent_places_and_round_trip(tmp_path: Path) -> None:
    a = file(
        tmp_path,
        "network: {nodes: {s-east: {attrs.role: spine}, l-west: {attrs.site: west}}}\n"
        "domains: {D: {nodes: {match: {attrs.role: spine}}}}\n",
        "a.yaml",
    )
    b = file(tmp_path, "domains: {D: {nodes: {match: {attrs.site: west}}}}\n", "b.yaml")
    model = compose_files([a, b])
    members = model.domains.relation("nodes")
    assert model.nodes.address(members.targets) == ["l-west", "s-east"]
    assert [model.place(i).source for i in members.pool[int(members.places[0])]] == [str(a), str(b)]
    reread = read_model(file(tmp_path, write_model(model), "written.yaml"))
    assert reread.nodes.address(reread.domains.relation("nodes").targets) == ["l-west", "s-east"]
    assert reread == model
    b = file(tmp_path, "domains: {D: {nodes: {match: {attrs.site: core}}}}\n", "b.yaml")
    with pytest.raises(Refused) as error:
        compose_files([a, b])
    (refusal,) = error.value.refusals
    assert refusal.rule == "selection-finds-nothing" and refusal.places[0].source == str(b)


@pytest.mark.parametrize("kind", ["physical", "domains", "failures", "components", "results"])
def test_count_and_expand_in_generic_sections(kind: str) -> None:
    needed = {"nodes": "n"} if kind == "failures" else {}
    doc: dict[str, object] = {
        "network": {"nodes": {"n": {}}},
        kind: {"z": {"count": 2, **needed}, "a": {"expand": {"vars": [{"i": [10, 2]}]}, **needed}},
    }
    model = build_model(doc)
    assert addresses(model, kind) == ["a[2]", "a[10]", "z[1]", "z[2]"]


def test_range_requires_every_coordinate_and_sparse_tuple_can_be_empty() -> None:
    model = build_model(
        {
            "physical": {
                "sparse": {"expand": {"vars": [{"x": ["north", "south"]}, {"y": ["a", "b"]}], "mode": "zip"}},
                "x": {"expand": {"vars": [{"i": [1, 2, 3, 10]}]}},
            }
        }
    )
    assert model.physical.address(model.physical.rows(["x[1..3]"])) == ["x[1]", "x[2]", "x[3]"]
    assert select(model, {"physical": "sparse[south][a]"}).rows.tolist() == []
    with pytest.raises(Refused) as error:
        select(model, {"physical": "x[2..4]"})
    assert error.value.refusals[0].rule == "name-does-not-resolve"


def test_counted_references_in_each_section_keep_their_member_index() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"A": {"count": 2}, "B": {"count": 2}},
                "links": {
                    "ab": {"expand": {"vars": [{"k": [1, 2]}]}, "ends": ["A[$k]", "B[$k]"], "capacity": 9}
                },
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "d": {
                    "expand": {"vars": [{"k": [1, 2]}]},
                    "source": "A[$k]",
                    "destination": "B[$k]",
                    "rate": 8,
                }
            },
            "failures": {"cut": {"expand": {"vars": [{"k": [1, 2]}]}, "links": "ab[$k]"}},
            "questions": {
                "q": {"expand": {"vars": [{"k": [1, 2]}]}, "type": "placement", "demands": "d[$k]"}
            },
        }
    )
    assert model.links.column("end_a").decode([0, 1]) == ["A[1]", "A[2]"]
    assert model.links.column("end_b").decode([0, 1]) == ["B[1]", "B[2]"]
    assert model.nodes.address(model.demands.relation("source").targets) == ["A[1]", "A[2]"]
    assert model.links.address(model.failures.relation("links").targets) == ["ab[1]", "ab[2]"]
    assert model.demands.address(model.questions.relation("demands").targets) == ["d[1]", "d[2]"]


def test_counted_and_keyed_link_ends_compare_at_their_written_keys() -> None:
    base = {"network": {"nodes": {"leaf": {"count": 2}, "spine": {}}}}
    counted = {
        "network": {
            "links": {
                "up": {"expand": {"vars": [{"i": [1, 2]}]}, "ends": ["leaf[$i]", "spine"], "capacity": 10}
            }
        }
    }
    links: dict[str, dict[str, object]] = {
        "up": {"expand": {"vars": [{"i": [1, 2]}]}, "capacity": 10},
        "up[1]": {"ends": ["spine", "leaf[1]"]},
        "up[2]": {"ends": ["spine", "leaf[2]"]},
    }
    keyed = {"network": {"links": links}}
    model = compose_records(base, counted)
    inventory = compose_records(base, keyed)
    assert [model.links.identity(row) for row in range(len(model.links))] == [
        inventory.links.identity(row) for row in range(len(inventory.links))
    ]
    assert model != inventory and inventory != model
    renamed = {
        "network": {
            "links": {
                "up": {"expand": {"vars": [{"k": [1, 2]}]}, "ends": ["spine", "leaf[$k]"], "capacity": 10}
            }
        }
    }
    assert compose_records(base, renamed) != model
    merged = compose_records(base, counted, keyed)
    assert merged != model
    assert compose_records(base, keyed, counted) == merged

    links["up[2]"]["ends"] = ["spine", "leaf[1]"]
    assert model != compose_records(base, keyed)
    with pytest.raises(Refused) as error:
        compose_records(base, counted, keyed)
    assert error.value.refusals[0].rule == "stated-twice"


def test_node_forwards_is_derived_and_selectable() -> None:
    topology: dict[str, object] = {"network": {"nodes": {"metro": {"nodes": {"pe1": {}, "pe2": {}}}}}}
    selectors = {flag: {"nodes": "**", "match": {"forwards": flag}} for flag in (False, True)}
    model = compose_records(
        topology, {"domains": {"holders": {"nodes": selectors[False]}, "routers": {"nodes": selectors[True]}}}
    )
    assert model.nodes.column("forwards").decode(range(len(model.nodes))) == [False, True, True]
    for flag, name, expected in (
        (False, "holders", ["metro"]),
        (True, "routers", ["metro/pe1", "metro/pe2"]),
    ):
        assert model.nodes.address(select(model, selectors[flag]).rows) == expected
        (row,) = model.domains.rows([name])
        assert model.nodes.address(model.domains.relation("nodes").targets_at(int(row))) == expected
    with pytest.raises(Refused) as error:
        compose_records(topology, {"network": {"nodes": {"metro": {"forwards": True}}}})
    assert error.value.refusals[0].rule == "rule-refused"


def test_demand_selector_filters_declared_leaves_and_references() -> None:
    model = build_model(
        {
            "physical": {"room": {"attrs.zone": "west"}},
            "network": {
                "nodes": {
                    "S": {
                        "location": "room",
                        "nodes": {"a": {"attrs.role": "source"}, "b": {"attrs.role": "standby"}},
                    },
                    "C": {},
                }
            },
            "demands": {
                "d": {
                    "source": {
                        "nodes": "S/**",
                        "match": [{"attrs.role": "source", "location.attrs.zone": "west"}],
                    },
                    "destination": "C",
                    "rate": 4,
                }
            },
        }
    )
    assert model.nodes.address(model.demands.relation("source").targets) == ["S/a"]
    assert model.nodes.address(model.demands.relation("destination").targets) == ["C"]
    source = model.demands.relation("source")
    (place,) = source.pool[int(source.places[0])]
    assert model.place(place) == Place("<records#1>", key_path=("demands", "d", "source"))


def test_demand_selector_that_finds_nothing_names_its_place() -> None:
    data: dict[str, object] = {"network": {"nodes": {"A": {"attrs.class": "gold"}, "B": {}}}}
    body = {"destination": "B", "rate": 2}
    good = compose_records(data, {"demands": {"d": {**body, "source": {"match": {"attrs.class": "gold"}}}}})
    assert good.nodes.address(good.demands.relation("source").targets) == ["A"]
    with pytest.raises(Refused) as error:
        compose_records(data, {"demands": {"d": {**body, "source": {"match": {"attrs.class": "silver"}}}}})
    assert error.value.refusals[0].rule == "selection-finds-nothing"
    assert error.value.refusals[0].places == (Place("<records#2>", key_path=("demands", "d", "source")),)


def test_bound_scalar_values_are_projected_with_the_written_place(tmp_path: Path) -> None:
    data = file(
        tmp_path,
        """physical:
  p:
    expand: {vars: [{n: [2, 1]}, {lane: [west, east]}]}
    length: $n
    attrs: {lane: $lane, nested: {n: $n}}
    physical:
      child: {attrs.origin: $lane}
""",
    )
    model = read_model(data)
    assert model.physical.address([0, 2, 4, 6]) == ["p[1][east]", "p[1][west]", "p[2][east]", "p[2][west]"]
    length = model.physical.column("length")
    assert length.decode([0, 2, 4, 6]) == [1, 1, 2, 2]
    where = Place(str(data), 4, 13, ("physical", "p", "length"))
    assert [model.place(int(length.place[row])) for row in (0, 2, 4, 6)] == [where] * 4
    assert model.physical.column("attrs").decode([0, 2]) == [
        {"lane": "east", "nested": {"n": 1}},
        {"lane": "west", "nested": {"n": 1}},
    ]
    assert model.physical.column("attrs.origin").decode([1, 3, 5, 7]) == ["east", "west", "east", "west"]
    selected = select(model, {"physical": "**", "match": {"attrs.nested.n": 2}})
    assert model.physical.address(selected.rows) == ["p[2][east]", "p[2][west]"]
    assert read_model(file(tmp_path, write_model(model), "roundtrip.yaml")) == model


def test_bound_scalar_types_and_implicit_count_refusal() -> None:
    with pytest.raises(Refused) as named:
        build_model({"physical": {"p": {"expand": {"vars": [{"n": ["wide"]}]}, "length": "$n"}}})
    assert named.value.refusals[0].rule == "type"
    assert named.value.refusals[0].places == (
        Place("<records#1>", key_path=("physical", "p", "expand", "vars", Index(0), "n", Index(0))),
    )
    with pytest.raises(Refused, match="expand.vars") as implicit:
        build_model({"physical": {"p": {"count": 2, "length": "$i"}}})
    assert implicit.value.refusals[0].rule == "unbound-variable"


def test_wire_fields_from_bound_values_are_gathered_by_member() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"A": {"count": 2}, "B": {}},
                "links": {
                    "l": {
                        "expand": {"vars": [{"n": [11, 3]}]},
                        "ends": ["A", "B"],
                        "capacity": "$n",
                        "attrs.channel": "$n",
                    }
                },
            }
        }
    )
    rows = range(len(model.links))
    assert model.links.address(rows) == ["l[3]", "l[3]", "l[11]", "l[11]"]
    assert model.links.column("capacity").decode(rows) == [3, 3, 11, 11]
    assert model.links.column("attrs.channel").decode(rows) == [3, 3, 11, 11]


def test_rung_one_has_all_ten_independent_unresolved_reference_places() -> None:
    path = Path(__file__).parent / "data" / "rung_one_as_declared.yaml"
    with pytest.raises(Refused) as error:
        read_model(path)
    assert [
        (failure.rule, failure.places[0].line, failure.places[0].column) for failure in error.value.refusals
    ] == [
        ("name-does-not-resolve", line, column)
        for line, column in [
            (4, 27),
            (4, 49),
            (4, 71),
            (4, 94),
            (4, 118),
            (16, 25),
            (17, 25),
            (17, 54),
            (18, 25),
            (21, 41),
        ]
    ]


def test_keyed_count_binding_reaches_the_written_inside() -> None:
    model = build_model(
        {
            "physical": {
                "A": {},
                "B": {},
                "out": {"count": 2, "ends": ["A", "B"]},
                "in": {"count": 2, "ends": ["A", "B"]},
                "in[$k]": {"physical": {"child": {"segments": ["/out[$k]"]}}},
            },
        }
    )
    segments = model.physical.relation("segments")
    rows = model.physical.rows(["in[1]/child", "in[2]/child"])
    assert [model.physical.address(segments.targets_at(int(row))) for row in rows] == [["out[1]"], ["out[2]"]]


def test_blueprints_apply_to_traffic_and_link_members() -> None:
    model = build_model(
        {
            "blueprints": {
                "access": {"capacity": 8, "ends": ["A", "B"]},
                "service": {"source": "A", "destination": "B", "rate": 2},
                "fit": {"type": "placement", "demands": "web"},
            },
            "network": {"nodes": {"A": {}, "B": {}}, "links": {"w": {"blueprint": "access"}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"web": {"blueprint": "service"}},
            "questions": {"q": {"blueprint": "fit"}},
        }
    )
    assert model.links.column("capacity").decode([0]) == [8]
    assert model.demands.column("rate").decode([0]) == [2]
    # A blueprint body's source/target/ends are normal references.
    assert model.nodes.address(model.demands.relation("source").targets) == ["A"]
    assert model.demands.address(model.questions.relation("demands").targets) == ["web"]


def test_generic_raw_records_preserve_payload_and_source_places() -> None:
    model = build_model(
        {
            "components": {"route": {}},
            "physical": {"a": {}, "b": {}, "named-for-later": {"ends": ["a", "b"]}},
            "network": {
                "nodes": {
                    "A": {"location": "a", "hardware": {"component": "route"}, "attrs.detect_ms": 4},
                    "B": {"location": "b"},
                },
                "links": {
                    "w": {
                        "ends": ["A", "B"],
                        "via": "named-for-later",
                        "hardware": {},
                        "attrs.detect_ms": 11,
                        "capacity": 10,
                    }
                },
            },
            "domains": {"a": {"transit": False}, "b": {"transit": False}},
        }
    )
    assert model.nodes.column("hardware").decode([0]) == [{"component": "route"}]
    assert model.nodes.column("attrs.detect_ms").decode([0]) == [4]
    assert model.links.column("via").decode([0]) == ["named-for-later"]
    assert model.links.column("hardware").decode([0]) == [{}]
    assert model.links.column("attrs.detect_ms").decode([0]) == [11]
    assert model.domains.column("transit").decode([0, 1]) == [False, False]


def test_rule_matches_the_component_selected_after_other_rules() -> None:
    model = build_model(
        {
            "components": {"O": {}, "P": {}},
            "network": {
                "nodes": {
                    "a": {"hardware": {"component": {"components": "*", "match": {"attrs.kind": "optic"}}}}
                }
            },
            "rules": [
                {
                    "nodes": "a",
                    "match": {"hardware.component.attrs.kind": "optic"},
                    "set": {"attrs.ok": True},
                },
                {"components": "O", "set": {"attrs.kind": "optic"}},
            ],
        }
    )
    assert model.nodes.column("hardware.component").decode([0]) == ["O"]
    assert model.nodes.column("attrs.ok").decode([0]) == [True]


def assert_ambiguous_component(error: Refused, path: tuple[str, ...], field: str) -> None:
    (issue,) = error.refusals
    assert issue.rule == "names-two"
    assert issue.message == (
        f"{field} names more than one component. Write a name or selection that finds one component."
    )
    assert issue.places == (Place("<records#1>", 0, 0, path),)
    assert issue.elements == ("O", "P")
    assert issue.missing_rule is None


@pytest.mark.parametrize(
    ("field", "condition"),
    [
        ("hardware.component.attrs.kind", "optic"),
        ("hardware.component.attrs.kind", {"exists": False}),
        ("hardware.component", {"exists": True}),
    ],
)
def test_rule_match_refuses_an_ambiguous_component(field: str, condition: object) -> None:
    node: dict[str, object] = {"hardware": {"component": {"components": "*"}}}
    if condition == {"exists": False}:
        # A match that mistakes the failed read for absence would write a conflicting value.
        node["attrs.ok"] = False
    document: dict[str, object] = {
        "components": {"O": {}, "P": {}},
        "network": {"nodes": {"a": node}},
        "rules": [{"nodes": "a", "match": {field: condition}, "set": {"attrs.ok": True}}],
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert_ambiguous_component(
        error.value, ("network", "nodes", "a", "hardware", "component"), "hardware.component"
    )


@pytest.mark.parametrize("read", ["selection", "agreement"])
def test_rule_set_refuses_an_ambiguous_component(read: str) -> None:
    rule = (
        {
            "domains": "net",
            "set": {"nodes": {"nodes": "a", "match": {"hardware.component.attrs.kind": "optic"}}},
        }
        if read == "selection"
        else {"nodes": "a", "set": {"hardware.component": "O"}}
    )
    document: dict[str, object] = {
        "components": {"O": {"attrs.kind": "optic"}, "P": {}},
        "network": {"nodes": {"a": {"hardware": {"component": {"components": "*"}}}}},
        "domains": {"net": {}},
        "rules": [rule],
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert_ambiguous_component(
        error.value, ("network", "nodes", "a", "hardware", "component"), "hardware.component"
    )
    model = build_model({**document, "components": {"O": {"attrs.kind": "optic"}}})
    assert model.nodes.column("hardware.component").decode([0]) == ["O"]
    if read == "selection":
        assert model.nodes.address(model.domains.relation("nodes").targets) == ["a"]


def test_rule_resolves_a_component_after_a_rule_chain_narrows_the_selection() -> None:
    model = build_model(
        {
            "components": {"O": {"attrs.kind": "optic"}, "P": {"attrs.kind": "spare"}},
            "network": {
                "nodes": {
                    "a": {
                        "hardware": {
                            "component": {"components": "*", "match": {"attrs.spare": {"exists": False}}}
                        }
                    }
                }
            },
            "rules": [
                {
                    "nodes": "a",
                    "match": {"hardware.component.attrs.kind": "optic"},
                    "set": {"attrs.ok": True},
                },
                {"components": "*", "match": {"attrs.kind": "spare"}, "set": {"attrs.spare": True}},
            ],
        }
    )
    assert model.components.column("attrs.spare").decode([0, 1]) == [Absent(), True]
    assert model.nodes.column("hardware.component").decode([0]) == ["O"]
    assert model.nodes.column("attrs.ok").decode([0]) == [True]


@pytest.mark.parametrize("kind", ["links", "physical"])
def test_rule_refuses_ambiguous_equipment_on_links_and_physical_elements(kind: str) -> None:
    component = {"component": {"components": "*"}}
    fields: dict[str, object]
    if kind == "links":
        fields = {
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {"line": {"ends": ["a", "b"], "capacity": 1, "hardware": {"a": component}}},
            }
        }
        path = ("network", "links", "line", "hardware", "a", "component")
        field = "hardware.a.component"
    else:
        fields = {"physical": {"line": {"hardware": component}}}
        path = ("physical", "line", "hardware", "component")
        field = "hardware.component"
    document = {
        **fields,
        "components": {"O": {"attrs.kind": "optic"}, "P": {}},
        "rules": [{kind: "line", "match": {f"{field}.attrs.kind": "optic"}, "set": {"attrs.ok": True}}],
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert_ambiguous_component(error.value, path, field)
    model = build_model({**document, "components": {"O": {"attrs.kind": "optic"}}})
    table = model.tables()[kind]
    assert table.column(field).decode([0]) == ["O"]
    assert table.column("attrs.ok").decode([0]) == [True]


@pytest.mark.parametrize("kind", ["nodes", "links"])
def test_rule_does_not_promote_a_preview_refusal_of_unread_equipment(kind: str) -> None:
    nodes: dict[str, object] = {"a": {}, "b": {}}
    links: dict[str, object] = {}
    component = {"component": {"components": "*"}}
    if kind == "nodes":
        nodes["a"] = {"hardware": component}
        target, field = "b", "hardware.component"
    else:
        links["line"] = {"ends": ["a", "b"], "capacity": 1, "hardware": {"a": component}}
        target, field = "line", "hardware.b.component"
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"O": {}, "P": {}},
                "network": {"nodes": nodes, "links": links},
                "rules": [
                    {kind: target, "match": {f"{field}.attrs.kind": "optic"}, "set": {"attrs.ok": True}}
                ],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert issue.message == "rule's selection finds nothing"
    assert issue.places == (Place("<records#1>", 0, 0, ("rules", Index(0), kind)),)
    assert issue.elements == ()
    assert issue.missing_rule is None


@pytest.mark.parametrize(
    ("family", "shape", "reader", "owner"),
    [
        ("a", {"count": 2}, "a[1]", "a"),
        ("a", {"count": 2}, "a[2]", "a[2]"),
        ("a", {"count": 2}, "a[1]", "a[2]"),
        ("x", {"expand": {"vars": [{"site": ["east", "west"]}]}}, "x[east]", "x[west]"),
    ],
)
def test_rule_reads_only_its_equipment_family_members(
    family: str, shape: dict[str, object], reader: str, owner: str
) -> None:
    hardware = {"hardware": {"component": {"components": "*"}}}
    nodes = {family: shape, owner: {**(shape if owner == family else {}), **hardware}}
    if owner not in {family, reader}:
        nodes[reader] = {"hardware": {"component": "O"}}
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"O": {"attrs.kind": "other"}, "P": {}},
                "network": {"nodes": nodes},
                "rules": [
                    {
                        "nodes": reader,
                        "match": {"hardware.component.attrs.kind": "optic"},
                        "set": {"attrs.ok": True},
                    }
                ],
            }
        )
    if owner in {family, reader}:
        assert_ambiguous_component(
            error.value, ("network", "nodes", owner, "hardware", "component"), "hardware.component"
        )
    else:
        (issue,) = error.value.refusals
        assert issue.rule == "selection-finds-nothing"
        assert issue.places == (Place("<records#1>", 0, 0, ("rules", Index(0), "nodes")),)


def test_rule_does_not_promote_failed_equipment_from_another_kind() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"O": {"attrs.kind": "other"}, "P": {}},
                "network": {"nodes": {"a": {"hardware": {"component": {"components": "*"}}}}},
                "physical": {"s": {"hardware": {"component": "O"}}},
                "rules": [
                    {
                        "physical": "*",
                        "match": {"hardware.component.attrs.kind": "optic"},
                        "set": {"attrs.ok": True},
                    }
                ],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert issue.places == (Place("<records#1>", 0, 0, ("rules", Index(0), "physical")),)


@pytest.mark.parametrize(
    ("reference", "components", "rule", "message"),
    [
        ("Nope", {"O": {}}, "name-does-not-resolve", "Write the address of a defined component."),
        ("O/inner", {"O": {"components": {"inner": {}}}}, "wrong-kind", "Define a top-level component"),
    ],
)
def test_rule_does_not_read_an_unknown_or_held_component_as_unwritten(
    reference: str, components: dict[str, object], rule: str, message: str
) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": components,
                "network": {"nodes": {"a": {"hardware": {"component": reference}, "attrs.ok": False}}},
                "rules": [
                    {
                        "nodes": "a",
                        "match": {"hardware.component.attrs.kind": {"exists": False}},
                        "set": {"attrs.ok": True},
                    }
                ],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert message in issue.message
    assert issue.places == (Place("<records#1>", 0, 0, ("network", "nodes", "a", "hardware", "component")),)
    assert issue.elements == (reference,)


def test_grouped_rule_column_refuses_an_ambiguous_component() -> None:
    document: dict[str, object] = {
        "components": {"O": {}, "P": {}},
        "network": {
            "nodes": {
                "a": {"hardware": {"component": {"components": "*"}}},
                "b": {"hardware": {"component": "O"}},
            }
        },
        "rules": [
            {
                "nodes": "*",
                "expand": {"vars": [{"c": {"nodes": "*", "group_by": "hardware.component"}}]},
                "match": {"hardware.component": "$c"},
                "set": {"attrs.tag": "$c"},
            }
        ],
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert_ambiguous_component(
        error.value, ("network", "nodes", "a", "hardware", "component"), "hardware.component"
    )
    model = build_model({**document, "components": {"O": {}}})
    assert model.nodes.column("attrs.tag").decode([0, 1]) == ["O", "O"]


@pytest.mark.parametrize("kind", ["domains", "demands", "links", "failures", "questions"])
@pytest.mark.parametrize("with_rules", [False, True])
def test_declaration_selection_refuses_an_ambiguous_component(kind: str, with_rules: bool) -> None:
    selection = {"nodes": "*", "match": {"hardware.component.attrs.kind": "optic"}}
    links: dict[str, object] = {"l": {"ends": ["a", "b"], "capacity": 1}}
    document: dict[str, object] = {
        "components": {"O": {"attrs.kind": "optic"}, "P": {}},
        "network": {
            "nodes": {"a": {"hardware": {"component": {"components": "*"}}}, "b": {}},
            "links": links,
        },
    }
    if kind == "links":
        links["l"] = {"ends": [selection, "b"], "capacity": 1}
    elif kind in {"domains", "failures"}:
        document[kind] = {"r": {"nodes": selection}}
    elif kind == "demands":
        document[kind] = {"r": {"source": selection, "destination": "b", "rate": 1}}
    else:
        document[kind] = {"r": {"type": "max_flow", "source": selection, "destination": "b"}}
    if with_rules:
        document["rules"] = [{"nodes": "b", "set": {"attrs.unrelated": True}}]
    with pytest.raises(Refused) as error:
        build_model(document)
    assert_ambiguous_component(
        error.value, ("network", "nodes", "a", "hardware", "component"), "hardware.component"
    )

    model = build_model({**document, "components": {"O": {"attrs.kind": "optic"}}})
    if kind == "links":
        assert model.links.column("end_a").decode([0]) == ["a"]
        assert model.links.column("end_b").decode([0]) == ["b"]
    else:
        relation = "nodes" if kind in {"domains", "failures"} else "source"
        assert model.nodes.address(model.tables()[kind].relation(relation).targets) == ["a"]


def test_declaration_selection_waits_for_a_rule_to_settle_equipment() -> None:
    model = build_model(
        {
            "components": {"O": {"attrs.kind": "optic"}, "P": {}},
            "network": {
                "nodes": {
                    "a": {
                        "hardware": {
                            "component": {
                                "components": "*",
                                "match": {"attrs.spare": {"exists": False}},
                            }
                        }
                    }
                }
            },
            "domains": {"d": {"nodes": {"nodes": "*", "match": {"hardware.component.attrs.kind": "optic"}}}},
            "rules": [{"components": "P", "set": {"attrs.spare": True}}],
        }
    )
    assert model.nodes.column("hardware.component").decode([0]) == ["O"]
    assert model.nodes.address(model.domains.relation("nodes").targets) == ["a"]


@pytest.mark.parametrize(
    ("via", "rule", "elements", "message", "reader"),
    [
        ({"physical": ["f1", "f2"]}, "names-two", ("f1", "f2"), "via must name one carrier", "absence"),
        ("nope", "name-does-not-resolve", ("nope",), "names no record", "absence"),
        ("duct", "names-two", ("duct/f1", "duct/f2"), "duct holds carriers", "absence"),
        ("A", "wrong-kind", ("A",), "has no ends", "absence"),
        ("A", "wrong-kind", ("A",), "has no ends", "absence-other-segments"),
        ("A", "wrong-kind", ("A",), "has no ends", "match"),
        ("A", "wrong-kind", ("A",), "has no ends", "domain"),
    ],
)
def test_reading_a_failed_carrier_reports_its_refusal(
    via: object, rule: str, elements: tuple[str, ...], message: str, reader: str
) -> None:
    physical: dict[str, object] = {"A": {}, "B": {}}
    if via == "duct":
        physical["duct"] = {"ends": ["A", "B"], "physical": {"f1": {}, "f2": {}}}
    else:
        physical.update(f1={"ends": ["A", "B"], "attrs.kind": "dark"}, f2={"ends": ["A", "B"]})
    document: dict[str, object] = {
        "physical": physical,
        "network": {
            "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
            "links": {"l": {"ends": ["a", "b"], "capacity": 1, "via": via, "attrs.ok": False}},
        },
    }
    condition = {"via.attrs.kind": {"exists": False} if reader.startswith("absence") else "dark"}
    if reader == "domain":
        document["domains"] = {"d": {"links": {"links": "l", "match": condition}}}
    else:
        rules: list[dict[str, object]] = [{"links": "l", "match": condition, "set": {"attrs.ok": True}}]
        if reader == "absence-other-segments":
            rules.insert(0, {"physical": "f1", "set": {"segments": ["f2"]}})
        document["rules"] = rules
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert message in issue.message
    assert issue.places == (Place("<records#1>", 0, 0, ("network", "links", "l", "via")),)
    assert issue.elements == elements
    assert issue.missing_rule is None


@pytest.mark.parametrize("kind", ["domains", "failures"])
@pytest.mark.parametrize("with_rules", [False, True])
def test_declaration_selection_refuses_an_ambiguous_carrier(kind: str, with_rules: bool) -> None:
    physical: dict[str, object] = {
        "A": {},
        "B": {},
        "f1": {"ends": ["A", "B"], "attrs.kind": "dark"},
        "f2": {"ends": ["A", "B"]},
    }
    link: dict[str, object] = {"ends": ["a", "b"], "capacity": 1, "via": {"physical": ["f1", "f2"]}}
    document: dict[str, object] = {
        "physical": physical,
        "network": {"nodes": {"a": {"location": "A"}, "b": {"location": "B"}}, "links": {"l": link}},
        kind: {"r": {"links": {"links": "*", "match": {"via.attrs.kind": "dark"}}}},
    }
    if with_rules:
        document["rules"] = [{"nodes": "b", "set": {"attrs.unrelated": True}}]
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "names-two"
    assert issue.message == "via must name one carrier. Name the specific carrier (f1, f2)"
    assert issue.places == (Place("<records#1>", 0, 0, ("network", "links", "l", "via")),)
    assert issue.elements == ("f1", "f2")
    assert issue.missing_rule is None

    link["via"] = "f1"
    model = build_model(document)
    assert model.links.address(model.tables()[kind].relation("links").targets) == ["l"]


def test_rule_does_not_promote_a_sibling_links_failed_carrier() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "A": {},
                    "B": {},
                    "f1": {"ends": ["A", "B"], "attrs.kind": "dark"},
                    "f2": {"ends": ["A", "B"]},
                },
                "network": {
                    "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                    "links": {
                        "l": {"ends": ["a", "b"], "capacity": 1, "count": 2},
                        "l[1]": {"via": "f1"},
                        "l[2]": {"via": {"physical": ["f1", "f2"]}},
                    },
                },
                "rules": [{"links": "l[1]", "match": {"via.attrs.kind": "optic"}, "set": {"attrs.ok": True}}],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert issue.message == "rule's selection finds nothing"
    assert issue.places == (Place("<records#1>", 0, 0, ("rules", Index(0), "links")),)
    assert issue.elements == ()
    assert issue.missing_rule is None


def test_rule_can_read_a_carrier_before_link_placement() -> None:
    model = build_model(
        {
            "physical": {"A": {}, "B": {}, "f1": {"ends": ["A", "B"], "attrs.kind": "dark"}},
            "network": {
                "nodes": {"a": {}, "b": {"location": "B"}},
                "links": {"l": {"ends": ["a", "b"], "capacity": 1, "via": "f1"}},
            },
            "rules": [
                {"links": "l", "match": {"via.attrs.kind": "dark"}, "set": {"attrs.site": "A"}},
                {
                    "nodes": "a",
                    "expand": {"vars": [{"site": {"links": "l", "group_by": "attrs.site"}}]},
                    "set": {"location": "$site"},
                },
            ],
        }
    )
    assert model.links.column("attrs.site").decode([0]) == ["A"]
    assert model.nodes.column("location").decode([0, 1]) == ["A", "B"]
    assert model.physical.address(model.links.relation("via").targets) == ["f1"]


@pytest.mark.parametrize("conditional_ends", [False, True])
def test_rule_can_read_a_named_leaf_carrier_before_its_ends_settle(conditional_ends: bool) -> None:
    first = {"physical": "A", "match": {"attrs.pick": "A"}} if conditional_ends else "A"
    model = build_model(
        {
            "physical": {
                "A": {},
                "B": {},
                "f1": {
                    "ends": [first, "B"],
                    "attrs.kind": "dark",
                },
            },
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                "links": {"l": {"ends": ["a", "b"], "capacity": 1, "via": "f1", "attrs.site": "A"}},
            },
            "rules": [
                {
                    "physical": "A",
                    "expand": {
                        "vars": [
                            {
                                "site": {
                                    "links": "l",
                                    "match": {"via.attrs.kind": "dark"},
                                    "group_by": "attrs.site",
                                }
                            }
                        ]
                    },
                    "set": {"attrs.pick": "$site"},
                },
            ],
        }
    )
    assert model.physical.column("end_a").decode(model.physical.rows(["f1"])) == ["A"]
    assert model.physical.address(model.links.relation("via").targets) == ["f1"]


def test_rule_can_read_a_named_carrier_before_writing_its_segments() -> None:
    model = build_model(
        {
            "physical": {"A": {}, "B": {}, "span": {"ends": ["A", "B"]}, "route": {"attrs.kind": "dark"}},
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                "links": {"l": {"ends": ["a", "b"], "capacity": 1, "via": "route", "attrs.part": "span"}},
            },
            "rules": [
                {
                    "physical": "route",
                    "expand": {
                        "vars": [
                            {
                                "part": {
                                    "links": "l",
                                    "match": {"via.attrs.kind": "dark"},
                                    "group_by": "attrs.part",
                                }
                            }
                        ]
                    },
                    "set": {"segments": ["$part"]},
                }
            ],
        }
    )
    route = model.physical.rows(["route"])
    assert model.physical.effective("ends").value.decode(route) == [("A", "B")]
    assert model.physical.address(model.physical.relation("segments").targets_at(int(route[0]))) == ["span"]
    assert model.physical.address(model.links.relation("via").targets) == ["route"]


@pytest.mark.parametrize("source", ["holder", "segments"])
def test_rule_can_read_a_named_carrier_before_derived_ends_publish(source: str) -> None:
    physical: dict[str, object] = {"A": {}, "B": {}}
    if source == "holder":
        physical["outer"] = {"ends": ["A", "B"], "physical": {"f": {"attrs.kind": "dark"}}}
        carrier = "outer/f"
    else:
        physical["span"] = {"ends": ["A", "B"]}
        physical["f"] = {"segments": ["span"], "attrs.kind": "dark"}
        carrier = "f"
    model = build_model(
        {
            "physical": physical,
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                "links": {"l": {"ends": ["a", "b"], "capacity": 1, "via": carrier}},
            },
            "rules": [{"links": "l", "match": {"via.attrs.kind": "dark"}, "set": {"attrs.ok": True}}],
        }
    )
    assert model.physical.effective("ends").value.decode(model.physical.rows([carrier])) == [("A", "B")]
    assert model.physical.address(model.links.relation("via").targets) == [carrier]
    assert model.links.column("attrs.ok").decode([0]) == [True]


def test_rule_waits_for_a_rule_chain_to_narrow_a_carrier_selection() -> None:
    model = build_model(
        {
            "physical": {
                "A": {},
                "B": {},
                "f1": {"ends": ["A", "B"], "attrs.kind": "dark"},
                "f2": {"ends": ["A", "B"]},
            },
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                "links": {
                    "l": {
                        "ends": ["a", "b"],
                        "capacity": 1,
                        "via": {"physical": ["f1", "f2"], "match": {"attrs.spare": {"exists": False}}},
                    }
                },
            },
            "rules": [
                {"links": "l", "match": {"via.attrs.kind": "dark"}, "set": {"attrs.ok": True}},
                {
                    "physical": "f2",
                    "expand": {"vars": [{"tag": {"physical": "A", "group_by": "attrs.tag"}}]},
                    "set": {"attrs.spare": "$tag"},
                },
                {"physical": "A", "set": {"attrs.tag": "spare"}},
            ],
        }
    )
    assert model.physical.address(model.links.relation("via").targets) == ["f1"]
    assert model.links.column("attrs.ok").decode([0]) == [True]


def test_conflicting_equipment_rule_says_how_to_agree() -> None:
    document: dict[str, object] = {
        "components": {"O": {}, "P": {}},
        "network": {"nodes": {"n": {"hardware": {"component": "O"}}}},
        "rules": [{"nodes": "n", "set": {"hardware.component": "P"}}],
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.message.endswith("Name the same component in both statements.")
    assert [site.key_path for site in issue.places] == [
        ("network", "nodes", "n", "hardware", "component"),
        ("rules", Index(0), "set", "hardware", "component"),
    ]


def test_link_rule_merges_hardware_with_bound_counts() -> None:
    model = build_model(
        {
            "components": {"O": {}, "P": {}},
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {
                    "l": {
                        "ends": ["a", "b"],
                        "capacity": 1,
                        "expand": {"vars": [{"n": [1, 2]}]},
                        "hardware": {"a": {"component": "O", "count": "$n"}},
                    }
                },
            },
            "rules": [{"links": "l", "set": {"hardware": {"b": {"component": ["P"]}}}}],
        }
    )
    assert model.links.column("hardware.a.count").decode([0, 1]) == [1, 2]
    assert model.links.column("hardware.b.component").decode([0, 1]) == ["P", "P"]


def test_blueprint_types_and_wildcard_end_agree_with_the_holder() -> None:
    model = build_model(
        {
            "blueprints": {
                "net": {
                    "attrs.kind": "site",
                    "nodes": {"n": {"count": 2}, "t": {}},
                    "links": {"w": {"ends": ["*", "t"], "capacity": 10}},
                },
                "parts": {"physical": {"rail": {}}, "params": {"rail.length": 8}},
                "domains-example": {"domains": {"member": {"attrs.role": "local"}}},
            },
            "network": {"nodes": {"p": {"blueprint": "net"}}},
            "physical": {"p": {"blueprint": "parts"}},
            "domains": {"p": {"blueprint": "domains-example"}},
        }
    )
    assert model.nodes.column("attrs.kind").decode([0]) == ["site"]
    assert model.links.column("end_a").decode([0, 1]) == ["p/n[1]", "p/n[2]"]
    assert model.links.column("end_b").decode([0, 1]) == ["p/t", "p/t"]
    assert addresses(model, "physical") == ["p", "p/rail"]
    assert model.physical.column("length").decode([1]) == [8]
    assert addresses(model, "domains") == ["p", "p/member"]
    assert model.domains.column("attrs.role").decode([1]) == ["local"]


def test_condition_operators_and_absent_tag_are_distinct() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "a": {"attrs": {"tags": ["red", "blue"], "score": 3}},
                    "b": {"attrs": {"tags": ["blue"], "score": 5}},
                    "c": {},
                }
            },
        }
    )

    def conditional(match: object) -> list[str]:
        return model.nodes.address(select(model, {"nodes": "**", "match": match}).rows)

    assert conditional(
        {
            "attrs.score": {
                ">=": 3,
            }
        }
    ) == ["a", "b"]
    assert conditional({"attrs.score": {"<": 5}, "attrs.tags": {"contains": "red"}}) == ["a"]
    assert conditional({"attrs.tags": {"not": {"contains": "red"}}}) == ["b"]
    assert conditional({"attrs.tags": {"exists": False}}) == ["c"]
    assert conditional([{"attrs.score": {">": 4}}, {"attrs.score": {"<=": 3}}]) == ["a", "b"]
    assert conditional({"attrs.tags": [["red", "blue"]]}) == ["a"]
    nested = {
        "nodes": {"nodes": "**", "match": {"attrs.tags": {"contains": "red"}}},
        "match": {"attrs.tags": {"contains": "blue"}},
    }
    assert model.nodes.address(select(model, nested).rows) == ["a"]
    with pytest.raises(Refused) as error:
        conditional({"attrs.score": {"contains": 3}})
    assert error.value.refusals[0].rule == "invalid-condition"


def test_bound_and_literal_statements_compare_on_their_member() -> None:
    family = {"physical": {"p": {"expand": {"vars": [{"n": [4, 5]}]}, "length": "$n"}}}
    model = compose_records(family, {"physical": {"p[5]": {"length": 5}}})
    assert addresses(model, "physical") == ["p[4]", "p[5]"]
    assert model.physical.column("length").decode([0, 1]) == [4, 5]
    own = compose_records(family, {"physical": {"p[5]": {"length": 6}}})
    assert own.physical.column("length").decode([0, 1]) == [4, 6]
    with pytest.raises(Refused) as error:
        compose_records(family, {"rules": [{"physical": "p[5]", "set": {"length": 6}}]})
    assert error.value.refusals[0].rule == "stated-twice"
    assert error.value.refusals[0].places == (
        Place("<records#1>", key_path=("physical", "p", "length")),
        Place("<records#2>", key_path=("rules", Index(0), "set", "length")),
    )


def test_expansion_agreement_compares_coordinate_order_and_members() -> None:
    first = {"physical": {"p": {"expand": {"vars": [{"s": ["west", "east"]}, {"t": [1, 2]}]}}}}
    equal = {"physical": {"p": {"expand": {"vars": [{"s": ["east", "west"]}, {"t": [1, 2]}]}}}}
    swapped = {"physical": {"p": {"expand": {"vars": [{"t": [1, 2]}, {"s": ["west", "east"]}]}}}}
    with pytest.raises(Refused) as different:
        compose_records(first, equal)
    (issue,) = different.value.refusals
    assert issue.rule == "missing-rule"
    assert [p.key_path for p in issue.places] == [("physical", "p", "expand")] * 2
    assert (
        addresses(build_model(first), "physical")
        == addresses(build_model(equal), "physical")
        == [
            "p[east][1]",
            "p[east][2]",
            "p[west][1]",
            "p[west][2]",
        ]
    )
    assert build_model(first) != build_model(swapped)
    with pytest.raises(Refused) as error:
        compose_records(first, swapped)
    assert error.value.refusals[0].rule == "stated-twice"
    assert [p.source for p in error.value.refusals[0].places] == ["<records#1>", "<records#2>"]


def test_empty_conditional_end_blocks_a_grouped_column(tmp_path: Path) -> None:
    path = file(
        tmp_path,
        """network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    L1: {ends: [a, b], attrs.duct: red, capacity: 10}
    L2: {ends: [a, {match: {attrs.role: spine}}], capacity: 10}
domains:
  duct: {expand: {vars: [{d: {links: '**', group_by: attrs.duct}}]}}
""",
    )
    with pytest.raises(Refused) as error:
        read_model(path)
    (failure,) = error.value.refusals
    assert failure.rule == "selection-finds-nothing"
    assert failure.places[0].key_path == ("network", "links", "L2", "ends", Index(1))
    tagged = path.read_text().replace("b: {}", "b: {attrs.role: spine}")
    model = read_model(file(tmp_path, tagged, "tagged.yaml"))
    assert addresses(model, "links") == ["L1", "L2"]
    assert addresses(model, "domains") == ["duct[red]"]


def test_question_selection_can_read_declared_demand_rosters() -> None:
    model = build_model(
        {
            "network": {"nodes": {"S": {"nodes": {"a": {}, "b": {}}}, "B": {}, "C": {}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "all": {"source": "S/**", "destination": "C", "rate": 4, "mode": "pairwise"},
                "mixed": {"source": ["B", "S/a"], "destination": "C", "rate": 4, "mode": "pairwise"},
            },
            "questions": {"q": {"type": "placement", "demands": {"match": {"source": "S"}}}},
        }
    )
    assert model.demands.address(model.questions.relation("demands").targets) == ["all"]


def test_missing_provider_for_keyed_member_is_judged_on_the_composed_files(tmp_path: Path) -> None:
    provider = file(tmp_path, "physical: {p: {count: 2}}\n", "family.yaml")
    keyed = file(tmp_path, "physical: {'p[2]': {length: 7}}\n", "keyed.yaml")
    with pytest.raises(Refused) as error:
        read_model(keyed)
    failure = error.value.refusals[0]
    assert failure.rule == "name-does-not-resolve" and failure.elements == ("p",)
    assert failure.places[0].key_path == ("physical", "p[2]")
    model = compose_files([keyed, provider])
    assert compose_files([provider, keyed]) == model
    assert addresses(model, "physical") == ["p[1]", "p[2]"]
    assert model.physical.column("length").decode([0, 1]) == [Absent(), 7]
    assert model.physical.effective("length").value.decode([0, 1]) == [Absent(), 7]


@pytest.mark.parametrize(
    ("assignment", "path"),
    [
        ("{domains: '*', set: {transit: false}}", ("transit",)),
        ("{links: '*', set: {attrs.owner: west}}", ("attrs", "owner")),
    ],
)
def test_rule_conflicts_name_the_assignment_in_both_file_orders(
    tmp_path: Path, assignment: str, path: tuple[str, ...]
) -> None:
    base = file(
        tmp_path,
        "network: {nodes: {A: {}, B: {}}, links: {w: {ends: [A, B], attrs.owner: east, capacity: 10}}}\n"
        "domains: {d: {nodes: A, transit: true}}\n",
        "base.yaml",
    )
    assert read_model(base).nodes.address([0, 1]) == ["A", "B"]
    rules = file(tmp_path, f"rules: [{assignment}]\n", "rules.yaml")
    for paths in ([base, rules], [rules, base]):
        with pytest.raises(Refused) as error:
            compose_files(paths)
        (failure,) = error.value.refusals
        assert failure.rule == "stated-twice"
        assert [place.source for place in failure.places] == list(map(str, paths))
        assert next(place for place in failure.places if place.source == str(rules)).key_path == (
            "rules",
            Index(0),
            "set",
            *path,
        )


def test_halves_of_a_counted_family_are_written_as_explicit_ranges() -> None:
    model = build_model(
        {
            "physical": {
                "x": {"count": 4},
                "x[1..2]": {"attrs.half": "left"},
                "x[3..4]": {"attrs.half": "right"},
            }
        }
    )
    assert addresses(model, "physical") == ["x[1]", "x[2]", "x[3]", "x[4]"]
    assert model.physical.column("attrs.half").decode(range(4)) == ["left", "left", "right", "right"]


@pytest.mark.parametrize(
    ("coordinates", "mode", "expected_rule"),
    [
        ({"i": ["a", "b"], "j": [1]}, "zip", "invalid-expand"),
        ({"i": ["a", "a"], "j": [1, 1]}, "zip", "duplicate-member"),
        ({"i": [2, "2"]}, "cartesian", "duplicate-member"),
        ({"i": ["02", 2]}, "cartesian", "duplicate-member"),
        ({"i": ["*"]}, "cartesian", "invalid-expand"),
        ({"i": [2.5]}, "cartesian", "invalid-expand"),
    ],
    ids=["zip-length", "zip-duplicate", "same-text", "same-order-key", "star-column", "fractional-column"],
)
def test_expansion_refuses_bad_axes_and_duplicate_members(
    coordinates: dict[str, object],
    mode: str,
    expected_rule: str,
) -> None:
    good = build_model(
        {"physical": {"p": {"expand": {"vars": [{"i": ["a", "b"]}, {"j": [1, 2]}], "mode": "zip"}}}}
    )
    assert addresses(good, "physical") == ["p[a][1]", "p[b][2]"]
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "p": {
                        "expand": {
                            "vars": [{name: column} for name, column in coordinates.items()],
                            "mode": mode,
                        }
                    }
                }
            }
        )
    (failure,) = error.value.refusals
    assert failure.rule == expected_rule and failure.places[0].key_path[:3] == ("physical", "p", "expand")
    if expected_rule == "duplicate-member":
        assert [p.key_path for p in failure.places] == [
            ("physical", "p", "expand", "vars", Index(0), "i", Index(0)),
            ("physical", "p", "expand", "vars", Index(0), "i", Index(1)),
        ]


def test_keyed_blueprint_is_chosen_for_the_matching_member() -> None:
    data: dict[str, object] = {
        "blueprints": {
            "one": {"physical": {"rail": {"count": 1}}},
            "two": {"physical": {"rail": {"count": 2}}},
        },
        "physical": {"path": {"count": 2}, "path[1]": {"blueprint": "one"}, "path[2]": {"blueprint": "two"}},
    }
    model = build_model(data)
    assert addresses(model, "physical") == [
        "path[1]",
        "path[1]/rail[1]",
        "path[2]",
        "path[2]/rail[1]",
        "path[2]/rail[2]",
    ]
    same = compose_records(data, {"physical": {"path[2]": {"blueprint": "two"}}})
    assert same == model
    assert addresses(same, "physical") == addresses(model, "physical")
    with pytest.raises(Refused) as error:
        compose_records(data, {"physical": {"path": {"blueprint": "one"}}})
    assert error.value.refusals[0].rule == "stated-twice"
    assert {place.key_path for place in error.value.refusals[0].places} == {
        ("physical", "path", "blueprint"),
        ("physical", "path[2]", "blueprint"),
    }


def test_address_conditions_on_links_are_at_or_inside_and_unordered() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"A": {"nodes": {"a": {}}}, "B": {"nodes": {"b": {}}}, "R": {}},
                "links": {
                    "outside": {"ends": ["A/a", "R"], "capacity": 10},
                    "inside": {"ends": ["B/b", "A/a"], "capacity": 10},
                },
            },
        }
    )
    pattern = {"links": "**", "match": {"ends": ["B", "A"]}}
    assert model.links.address(select(model, pattern).rows) == ["inside"]
    pattern = {"links": "**", "match": {"ends": ["A", "B"]}}
    assert model.links.address(select(model, pattern).rows) == ["inside"]
    with pytest.raises(Refused) as old:
        select(model, {"links": "**", "between": ["A", "B"]})
    assert old.value.refusals[0].rule == "unknown-key"


def test_selector_rejects_legacy_patterns_and_malformed_conditions() -> None:
    model = build_model({"physical": {"r": {"attrs.kind": "room", "length": 3}}})
    good = {"physical": "**", "match": {"attrs.kind": "room"}}
    assert model.physical.address(select(model, good).rows) == ["r"]
    for source, rule in [
        ({"physical": {"path": "^r$"}}, "unknown-key"),
        ({"physical": "**", "kind": "room"}, "unknown-key"),
        ({"physical": "**", "match": {"length": {"=<": 5}}}, "invalid-condition"),
    ]:
        with pytest.raises(Refused) as error:
            select(model, source)
        assert error.value.refusals[0].rule == rule


def test_count_zero_has_no_demand_end_but_is_a_declared_family() -> None:
    document = {"network": {"nodes": {"z": {"count": 0}, "g": {}}}}
    empty = build_model(document)
    assert empty.nodes.rows(["z"]).tolist() == []
    with pytest.raises(Refused) as scope:
        compose_records(document, {"demands": {"d": {"source": "z", "destination": "g", "rate": 0}}})
    assert scope.value.refusals[0].rule == "selection-finds-nothing"
    assert scope.value.refusals[0].places == (Place("<records#2>", key_path=("demands", "d", "source")),)


def test_parameters_cannot_cross_blueprint_instance_boundaries() -> None:
    definitions = {
        "blueprints": {
            "leaf": {"nodes": {"q": {"count": "required"}}, "params": {"q.count": 4}},
            "site": {"nodes": {"p": {"blueprint": "leaf"}}},
        }
    }
    model = compose_records(definitions, {"network": {"nodes": {"s": {"blueprint": "site"}}}})
    assert model.nodes.address(model.nodes.rows(["s/p/q"])) == [
        "s/p/q[1]",
        "s/p/q[2]",
        "s/p/q[3]",
        "s/p/q[4]",
    ]
    with pytest.raises(Refused) as cross:
        compose_records(definitions, {"blueprints": {"site": {"params": {"p.q.count": 2}}}})
    assert cross.value.refusals[0].rule == "parameter-boundary"
    assert cross.value.refusals[0].places[0].key_path == ("blueprints", "site", "params", "p.q.count")
    with pytest.raises(Refused) as absent:
        build_model({"network": {"nodes": {"s": {"params": {"q.count": 2}}}}})
    assert absent.value.refusals[0].rule == "unknown-key"


def test_count_decimal_and_invalid_stage_shapes_keep_their_own_checks() -> None:
    model = compose_records(
        {"network": {"nodes": {"a": {}, "b": {}, "numeric": {"count": 2.0}}}},
        {"demands": {"d": {"count": 2.0, "source": "a", "destination": "b", "rate": 0}}},
    )
    assert model.nodes.address(model.nodes.rows(["numeric"])) == ["numeric[1]", "numeric[2]"]
    assert model.demands.address(model.demands.rows(["d"])) == ["d[1]", "d[2]"]
    assert model.demands.column("rate").decode([0, 1]) == [0, 0]


def test_numeric_comparison_uses_quoted_yaml_operator(tmp_path: Path) -> None:
    before = (
        "network: {nodes: {a: {attrs.score: 4}, b: {attrs.score: 2}}}\n"
        "domains: {D: {nodes: {match: {attrs.score: "
    )
    after = "}}}}\n"
    path = file(tmp_path, before + "{'>': 3}" + after)
    model = read_model(path)
    assert model.nodes.address(model.domains.relation("nodes").targets) == ["a"]
    path.write_text(before + "{>: 3}" + after, encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    assert error.value.refusals[0].rule == "invalid-yaml"


@pytest.mark.parametrize(
    ("overlay", "error_rule"),
    [
        ({"p[1]": {"attrs.role": "edge"}}, "name-does-not-resolve"),
        ({"n[north][$k]": {"attrs.role": "edge"}}, "binding-not-allowed"),
        ({"n[north][a]": {"expand": {"vars": [{"q": [1]}]}}}, "invalid-expand"),
        ({"p[group 1 of size 2]": {"attrs.role": "edge"}}, "name-does-not-resolve"),
    ],
    ids=["uncounted-family", "fresh-variable-on-expanded-family", "expand-in-keyed-member", "counting-key"],
)
def test_member_overlays_use_existing_family_identity(
    overlay: dict[str, object],
    error_rule: str,
) -> None:
    base: dict[str, object] = {
        "p": {},
        "n": {"expand": {"vars": [{"s": ["north"]}, {"h": ["a", "b"]}]}},
    }
    clean = build_model({"physical": {**base, "n[north][*]": {"attrs.role": "edge"}}})
    assert clean.physical.column("attrs.role").decode(clean.physical.rows(["n"])) == ["edge", "edge"]
    with pytest.raises(Refused) as error:
        build_model({"physical": {**base, **overlay}})
    assert error.value.refusals[0].rule == error_rule
    assert next(iter(overlay)) in error.value.refusals[0].places[0].key_path


def test_keyed_rates_remain_data_under_their_exact_keys() -> None:
    model = build_model(
        {
            "network": {"nodes": {"x": {}, "y": {}}},
            "demands": {
                "d": {
                    "expand": {"vars": [{"s": ["a", "b"]}, {"t": ["b", "c"]}], "mode": "zip"},
                    "source": "x",
                    "destination": "y",
                },
                "d[a][b]": {"rate": 11},
                "d[b][c]": {"rate": 4},
            },
        }
    )
    assert addresses(model, "demands") == ["d[a][b]", "d[b][c]"]
    assert model.demands.column("rate").decode([0, 1]) == [11, 4]


@pytest.mark.parametrize("section", ["nodes", "links", "demands", "questions", "domains", "plan"])
def test_expansion_applies_to_each_remaining_declaration_table(section: str) -> None:
    family = {"a": {"expand": {"vars": [{"j": ["east", "west"]}]}}, "z": {"count": 2}}
    document: dict[str, object] = {"network": {"nodes": {"A": {}, "B": {}}}}
    if section == "nodes":
        document["network"] = {"nodes": family}
    elif section == "links":
        document["network"] = {
            "nodes": {"A": {}, "B": {}},
            "links": {
                name: {**record, "ends": ["A", "B"], "capacity": 10} for name, record in family.items()
            },
        }
    elif section == "demands":
        document[section] = {
            name: {**record, "source": "A", "destination": "B", "rate": 1} for name, record in family.items()
        }
    elif section == "questions":
        document["demands"] = {"d": {"source": "A", "destination": "B", "rate": 1}}
        document[section] = {
            name: {**record, "type": "placement", "demands": "d"} for name, record in family.items()
        }
    elif section == "domains":
        document["domains"] = family
    else:
        document["plan"] = {
            "candidates": {name: {**record, "physical": {"Z": {}}} for name, record in family.items()}
        }
    if section == "plan":
        with pytest.raises(Refused, match="undeclared section 'plan'") as error:
            build_model(document)
        assert error.value.refusals[0].places[0].key_path == ("plan",)
        return
    model = build_model(document)
    expected = ["a[east]", "a[west]", "z[1]", "z[2]"]
    assert addresses(model, section) == expected


def test_unused_blueprint_can_write_a_range_before_the_holder_is_known() -> None:
    declaration = {
        "blueprints": {
            "b": {
                "nodes": {"N": {"count": 3}, "Z": {}},
                "links": {"l": {"ends": ["N[1..3]", "Z"], "capacity": 10}},
            },
        }
    }
    assert addresses(build_model(declaration), "links") == []
    model = compose_records(declaration, {"network": {"nodes": {"h": {"blueprint": "b"}}}})
    assert model.links.column("end_a").decode([0, 1, 2]) == ["h/N[1]", "h/N[2]", "h/N[3]"]
    assert model.links.column("end_b").decode([0, 1, 2]) == ["h/Z"] * 3


def test_undeclared_record_field_is_refused_at_its_place() -> None:
    with pytest.raises(Refused) as error:
        build_model({"network": {"nodes": {"a": {"bogus": 2}}}})
    (refusal,) = error.value.refusals
    assert refusal.rule == "unknown-key"
    assert refusal.places == (Place("<records#1>", key_path=("network", "nodes", "a", "bogus")),)

    model = build_model({"network": {"nodes": {"a": {"attrs.bogus": 2}}}})
    column = model.nodes.column("attrs.bogus")
    assert column.decode([0]) == [2]
    assert model.place(int(column.place[0])).key_path == ("network", "nodes", "a", "attrs", "bogus")


def test_holding_map_and_referencing_list_are_distinct() -> None:
    model = build_model(
        {
            "domains": {
                "holder": {"domains": {"west": {}}},
                "names": {"domains": ["holder/west"]},
            }
        }
    )
    assert addresses(model, "domains") == ["holder", "holder/west", "names"]
    assert model.domains.column("holder").decode([0, 1, 2]) == [Absent(), "holder", Absent()]
    relation = model.domains.relation("domains")
    assert model.domains.address(relation.targets_at(2)) == ["holder/west"]


def test_segments_take_their_written_holder_or_absolute_root() -> None:
    source: dict[str, object] = {
        "physical": {
            "A": {},
            "B": {},
            "trunk": {"ends": ["A", "B"]},
            "route": {},
            "path": {
                "ends": ["A", "B"],
                "physical": {"route": {"segments": ["/trunk"]}, "rail": {"segments": ["route"]}},
            },
        }
    }
    model = build_model(source)
    rail, route = map(int, model.physical.rows(["path/rail", "path/route"]))
    segments = model.physical.relation("segments")
    assert model.physical.address(segments.targets_at(rail)) == ["path/route"]
    assert model.physical.address(segments.targets_at(route)) == ["trunk"]
    with pytest.raises(Refused) as error:
        build_model({"physical": {"route": {}, "path": {"physical": {"rail": {"segments": ["route"]}}}}})
    failure = error.value.refusals[0]
    assert failure.rule == "name-does-not-resolve"
    assert failure.elements == ("path/route",)
    assert failure.places[0].key_path[:-1] == ("physical", "path", "physical", "rail", "segments")


@pytest.mark.parametrize("field", ["capacity", "metric", "rate", "length"])
def test_negative_stated_numbers_are_refused_with_the_written_place(field: str) -> None:
    def data(value: int) -> dict[str, object]:
        link = {"ends": ["a", "b"], "capacity": value if field == "capacity" else 10}
        if field == "metric":
            link["metric"] = value
        return {
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"l": link}},
            "demands": {"d": {"source": "a", "destination": "b", "rate": value if field == "rate" else 1}},
            "physical": {"p": {"length": value}} if field == "length" else {},
        }

    model = build_model(data(0))
    table = (
        model.links
        if field in {"capacity", "metric"}
        else (model.demands if field == "rate" else model.physical)
    )
    assert table.column(field).decode([0]) == [0]
    with pytest.raises(Refused) as error:
        build_model(data(-1))
    failure = error.value.refusals[0]
    assert failure.rule == "range" and failure.places[0].key_path[-1] == field


def test_two_axis_indices_are_complete_and_recursive_star_is_only_a_step() -> None:
    base = {"physical": {"long": {"expand": {"vars": [{"side": ["north", "south"]}, {"n": [1, 2]}]}}}}
    model = build_model(base)
    assert model.physical.address(model.physical.rows(["long[north][*]"])) == [
        "long[north][1]",
        "long[north][2]",
    ]
    assert model.physical.address(model.physical.rows(["**"])) == addresses(model, "physical")
    for query, rule in [("long[north]", "index-arity"), ("long[north][**]", "type")]:
        with pytest.raises(Refused) as error:
            compose_records(base, {"failures": {"cut": {"physical": query}}})
        (failure,) = error.value.refusals
        assert failure.rule == rule
        assert failure.places == (Place("<records#2>", key_path=("failures", "cut", "physical")),)


def test_names_do_not_supply_tags_and_nested_matches_are_equivalent() -> None:
    model = build_model(
        {"network": {"nodes": {"east-red": {}, "west-blue": {"attrs": {"site.colour": "red"}}}}}
    )
    for match in ({"attrs.site.colour": "red"}, {"attrs": {"site.colour": "red"}}):
        assert model.nodes.address(select(model, {"nodes": "**", "match": match}).rows) == ["west-blue"]


def test_a_parameter_cannot_fill_a_field_already_stated_on_a_blueprint() -> None:
    def doc(leaf: dict[str, object]) -> dict[str, object]:
        return {
            "blueprints": {"B": {"physical": {"rail": leaf}, "params": {"rail.length": 2}}},
            "physical": {"p": {"blueprint": "B"}},
        }

    model = build_model(doc({}))
    assert model.physical.column("length").decode([1]) == [2]
    with pytest.raises(Refused) as error:
        build_model(doc({"length": 3}))
    (failure,) = error.value.refusals
    assert failure.rule == "stated-twice"
    assert [p.key_path for p in failure.places] == [
        ("blueprints", "B", "params", "rail.length"),
        ("blueprints", "B", "physical", "rail", "length"),
    ]


@pytest.mark.parametrize(
    ("kind", "key", "extra"),
    [
        ("nodes", "nodes", {}),
        ("nodes", "links", {"ends": ["a", "b"], "capacity": 10}),
        ("physical", "physical", {}),
        ("domains", "domains", {}),
        ("demands", "demands", {"source": "Site/a", "destination": "Site/b", "rate": 1}),
        ("failures", "failures", {"nodes": "Site/a"}),
        ("questions", "questions", {"type": "placement"}),
    ],
)
def test_held_record_maps_are_limited_to_their_own_keys(
    kind: str, key: str, extra: dict[str, object]
) -> None:
    network: dict[str, object] = {"nodes": {"Site": {"nodes": {"a": {}, "b": {}}}}}
    holder: dict[str, object] = {key: {"child": extra}}
    if key == "links":
        holder["nodes"] = {"a": {}, "b": {}}
    good: dict[str, object] = {"network": network}
    if kind == "nodes":
        good["network"] = {"nodes": {"Holder": holder}}
    else:
        good[kind] = {"Holder": holder}
    assert "Holder/child" in addresses(build_model(good), key)
    bad_key = "physical" if kind != "physical" else "nodes"
    holder[bad_key] = {"bad": {}}
    with pytest.raises(Refused) as error:
        build_model(good)
    (failure,) = error.value.refusals
    assert failure.rule == ("invalid-holder" if kind in {"domains", "failures"} else "unknown-key")
    assert failure.places[0].key_path[-2:] == ("Holder", bad_key)


def test_blueprint_member_expansion_is_one_value() -> None:
    default = {"expand": {"vars": [{"name": ["left", "right"]}]}}
    declaration = {"blueprints": {"B": {"physical": {"rail": default}}}}
    good = {"physical": {"p": {"blueprint": "B", "physical": {"rail": default}}}}
    assert addresses(compose_records(declaration, good), "physical") == ["p", "p/rail[left]", "p/rail[right]"]
    bad = {"physical": {"p": {"blueprint": "B", "physical": {"rail": {"expand": {"vars": [{"k": [1]}]}}}}}}
    with pytest.raises(Refused) as error:
        compose_records(declaration, bad)
    (failure,) = error.value.refusals
    assert failure.rule == "stated-twice"
    assert failure.places == (
        Place("<records#1>", key_path=("blueprints", "B", "physical", "rail", "expand")),
        Place("<records#2>", key_path=("physical", "p", "physical", "rail", "expand")),
    )


def test_generic_records_read_count_blueprint_overlay_and_free_tags() -> None:
    def group(extra: dict[str, object] | None = None) -> dict[str, object]:
        return {
            "z": {"count": 2, "blueprint": "B", **(extra or {})},
            "z[2]": {"attrs.mark": "member"},
        }

    model = build_model(
        {
            "blueprints": {"B": {"attrs.origin": "blueprint"}},
            "network": {
                "nodes": {"a": {}, "b": {}, **group()},
                "links": group({"ends": ["a", "b"], "capacity": 10}),
            },
            "physical": group(),
            "domains": group({"transit": False}),
            "failures": group({"nodes": "a"}),
            "demands": group({"source": "a", "destination": "b", "rate": 1}),
            "questions": group({"type": "placement"}),
            "components": group(),
            "results": group(),
        }
    )
    tables = model.tables()
    for name in ("maintenance", "campaigns", "health"):
        assert len(tables.pop(name)) == 0
    for table in tables.values():
        base = "z"
        rows = table.rows([base])
        assert table.address(rows) == [f"{base}[1]", f"{base}[2]"]
        assert table.column("attrs.origin").decode(rows) == ["blueprint", "blueprint"]
        assert table.column("attrs.mark").decode(rows) == [Absent(), "member"]


@pytest.mark.parametrize(
    ("other", "path"),
    [
        (
            {"network": {"nodes": {"A": {"location": {"physical": ["west", "east"]}}}}},
            ("network", "nodes", "A", "location"),
        ),
        (
            {"physical": {"road": {"ends": [{"physical": ["west", "east"]}, "west"]}}},
            ("physical", "road", "ends", Index(0)),
        ),
    ],
)
def test_location_and_each_physical_end_require_one_selected_element(
    other: dict[str, object], path: tuple[object, ...]
) -> None:
    base = {"physical": {"west": {"attrs.area": "office"}, "east": {}}}
    control = {
        "physical": {"road": {"ends": [{"match": {"attrs.area": "office"}}, "east"]}},
        "network": {"nodes": {"A": {"location": {"match": {"attrs.area": "office"}}}}},
    }
    model = compose_records(base, control)
    assert model.nodes.column("location").decode([0]) == ["west"]
    assert model.physical.column("end_a").decode(model.physical.rows(["road"])) == ["west"]
    with pytest.raises(Refused) as error:
        compose_records(base, other)
    (failure,) = error.value.refusals
    assert failure.rule == "names-two"
    assert failure.places[0].key_path == path


def test_variable_range_bounds_name_the_missing_rule(tmp_path: Path) -> None:
    model = "physical: {path: {count: 3}}\n"
    selected = "failures: {cut: {physical: 'path[1..2]', any: all}}\n"
    assert read_model(file(tmp_path, model + selected)).failures.address([0]) == ["cut"]
    path = file(tmp_path, model + selected.replace("1..2", "$a..$b"))
    with pytest.raises(Refused) as error:
        read_model(path)
    (failure,) = error.value.refusals
    assert failure.rule == "missing-rule"
    assert failure.missing_rule == "a range with variable bounds"
    assert failure.places == (Place(str(path), 2, 28, ("failures", "cut", "physical")),)

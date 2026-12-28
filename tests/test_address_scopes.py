"""Address scopes and matching conditions at the public boundaries."""

from pathlib import Path

import pytest
from _composition_inputs import compose_records

from netlab_model import Index, Refused, build_model, read_model, select


@pytest.mark.parametrize("size", [32, 64])
def test_literal_address_lookups_render_at_most_one_copy_per_row(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netlab_model import _addressing

    addresses = build_model({"network": {"nodes": {"device": {"count": size}}}}).nodes.addresses
    expected = [f"device[{row + 1}]" for row in range(size)]
    calls = 0
    render = _addressing.render

    def counted(pattern: _addressing.Pattern, row: int) -> str:
        nonlocal calls
        calls += 1
        return render(pattern, row)

    monkeypatch.setattr(_addressing, "render", counted)
    for row, address in enumerate(expected):
        assert address in addresses
        assert addresses.index(address) == row
    assert "/device[1]" not in addresses
    with pytest.raises(ValueError, match="^$"):
        addresses.index("device[01]")
    assert calls <= size


def test_link_address_lookup_keeps_the_first_wire_and_honors_index_bounds() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"device": {"count": 3}, "end": {}},
                "links": {"wire": {"ends": ["device", "end"], "capacity": 10}},
            }
        }
    )
    addresses = model.links.addresses
    assert tuple(addresses) == ("wire",) * 3
    assert "wire" in addresses
    assert addresses.index("wire") == 0
    assert addresses.index("wire", -2, -1) == 1
    assert addresses.index("wire", 2) == 2
    with pytest.raises(ValueError, match="^$"):
        addresses.index("wire", 1, 1)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"expand": {"vars": [{"k": [1, 2]}]}, "location": "room[$k]"}, ["room[1]", "room[2]"]),
        ({"expand": {"vars": [{"s": ["left", "right"]}]}, "location": "$s"}, ["left", "right"]),
        (
            {
                "expand": {"mode": "zip", "vars": [{"s": ["left", "left", "right"]}, {"n": [1, 2, 3]}]},
                "location": "$s",
            },
            ["left", "left", "right"],
        ),
    ],
)
def test_locations_read_count_and_expansion_bindings(body: dict[str, object], expected: list[str]) -> None:
    model = build_model(
        {"network": {"nodes": {"device": body}}, "physical": {"room": {"count": 2}, "left": {}, "right": {}}}
    )
    assert model.nodes.column("location").decode(range(len(model.nodes))) == expected


def test_recursive_branches_use_the_receiving_fields_population() -> None:
    base: dict[str, object] = {"network": {"nodes": {"s": {"nodes": {"dev": {}}}, "b": {}}}}
    model = compose_records(
        base,
        {
            "network": {"links": {"w": {"ends": ["**", "b"], "capacity": 10}}},
            "failures": {"pool": {"nodes": "**", "any": 1}},
            "demands": {"offer": {"source": "*/dev", "destination": "b", "rate": 1}},
        },
    )
    assert model.links.identity(0) == "w (b, s/dev)"
    assert model.nodes.address(model.demands.relation("source").targets) == ["s/dev"]
    assert model.nodes.address(model.failures.relation("nodes").targets) == ["b", "s/dev"]
    with pytest.raises(Refused) as error:
        select(model, {"nodes": "**", "match": {"address": "s"}})
    assert error.value.refusals[0].elements == ("address",)
    assert model.nodes.address(select(model, {"nodes": "s/**"}).rows) == ["s", "s/dev"]


@pytest.mark.parametrize("end", [[], [[]], {"nodes": []}])
def test_an_empty_link_end_list_is_refused(end: object) -> None:
    with pytest.raises(Refused) as error:
        build_model({"network": {"nodes": {"a": {}, "z": {}}, "links": {"w": {"ends": [end, "z"]}}}})
    (issue,) = error.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert issue.places[0].key_path == ("network", "links", "w", "ends", Index(0))


@pytest.mark.parametrize("empty", [[], {"nodes": []}])
def test_an_empty_link_end_item_in_a_nonempty_list(empty: object) -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "z": {}},
                "links": {"w": {"ends": [[empty, "a"], "z"], "capacity": 10}},
            }
        }
    )
    assert model.links.identity(0) == "w (a, z)"


@pytest.mark.parametrize("form", ["bound-name", "match", "literal"])
@pytest.mark.parametrize("hits", [(1, 2), (1,), ()], ids=["every-row", "one-row", "no-rows"])
@pytest.mark.parametrize("other_item", [True, False], ids=["with-literal", "alone"])
def test_link_end_list_checks_the_union_in_each_member(
    form: str, hits: tuple[int, ...], other_item: bool
) -> None:
    nodes: dict[str, object] = {"b": {}, "z": {}}
    link: dict[str, object] = {}
    members = ["w[1]", "w[2]"]
    picks = ["a", "c"]
    prefixes = ["", ""]
    end_path = ("network", "links", "w", "ends", Index(0))
    if form == "bound-name":
        link = {"expand": {"vars": [{"x": ["r", "s"]}]}}
        members = ["w[r]", "w[s]"]
        picks = ["r[p][y]", "s[p][y]"]
        for i, family in enumerate(("r", "s"), start=1):
            nodes[family] = {
                "expand": {
                    "mode": "zip",
                    "vars": [{"u": ["p", "q"]}, {"v": ["y", "x"] if i in hits else ["x", "y"]}],
                }
            }
        item: object = "$x[p][y]"
    elif form == "literal":
        members = ["h[1]/w", "h[2]/w"]
        prefixes = ["h[1]/", "h[2]/"]
        picks = ["p/a", "p/a"]
        end_path = ("network", "nodes", "h", "links", "w", "ends", Index(0))
        nodes = {"h": {"count": 2, "nodes": nodes, "links": {"w": link}}}
        for i in hits:
            nodes[f"h[{i}]"] = {"nodes": {"p": {"nodes": {"a": {}}}}}
        item = "*/a"
    else:
        link["expand"] = {"vars": [{"k": [1, 2]}]}
        for i, node in enumerate(picks, start=1):
            if i in hits:
                nodes[node] = {"attrs.i": i}
        item = {"nodes": "*", "match": {"attrs.i": "$k"}}

    link.update(ends=[[item, "b"] if other_item else [item], "z"], capacity=10)
    network: dict[str, object] = {"nodes": nodes}
    if form != "literal":
        network["links"] = {"w": link}
    if not other_item and len(hits) < len(members):
        with pytest.raises(Refused) as error:
            build_model({"network": network})
        (issue,) = error.value.refusals
        assert issue.rule == "selection-finds-nothing"
        assert issue.places[0].key_path == end_path
        if form != "literal":
            assert issue.elements == tuple(
                member for i, member in enumerate(members, start=1) if i not in hits
            )
        return

    model = build_model({"network": network})
    expected: list[str] = []
    for i, (member, prefix, pick) in enumerate(zip(members, prefixes, picks, strict=True), start=1):
        if other_item:
            expected.append(f"{member} ({prefix}b, {prefix}z)")
        if i in hits:
            expected.append(f"{member} ({prefix}{pick}, {prefix}z)")
    assert sorted(model.links.identity(row) for row in range(len(model.links))) == sorted(expected)


def test_a_missing_link_end_name_is_refused_beside_a_literal() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {"network": {"nodes": {"a": {}, "z": {}}, "links": {"w": {"ends": [["absent", "a"], "z"]}}}}
        )
    (issue,) = error.value.refusals
    assert issue.rule == "name-does-not-resolve"
    assert issue.places[0].key_path == ("network", "links", "w", "ends", Index(0), Index(0))


def test_condition_only_reads_candidates_and_keeps_free_tag_condition_grammar() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "a": {"attrs.tags": ["red"], "attrs.x": {"one": 1}},
                    "b": {"attrs.tags": "red"},
                }
            }
        }
    )
    selection = {"nodes": "a", "match": {"attrs.tags": {"contains": "red"}}}
    assert model.nodes.address(select(model, selection).rows) == ["a"]
    assert model.nodes.address(select(model, {"nodes": "a", "match": {"attrs.x.one": 1}}).rows) == ["a"]
    with pytest.raises(Refused) as error:
        select(model, {"nodes": "a", "match": {"attrs.x": {"one": 1}}})
    assert error.value.refusals[0].rule == "invalid-condition"
    assert "one" in error.value.refusals[0].message


def test_a_condition_reads_its_declaring_member_binding(tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(
        "network: {nodes: {a: {attrs.colour: red}}}\n"
        "domains: {filter: {expand: {vars: [{c: [red]}]}, nodes: {match: {attrs.colour: $c}}}}\n"
    )
    model = read_model(path)
    assert model.nodes.address(model.domains.relation("nodes").targets) == ["a"]
    model = build_model({"network": {"nodes": {"a": {"attrs.colour": "red"}}}})
    with pytest.raises(Refused) as query:
        select(model, {"nodes": "a", "match": {"attrs.colour": "$c"}})
    assert query.value.refusals[0].rule == "unbound-variable"


def test_a_comparison_checks_each_demand_members_bound_threshold() -> None:
    demand = {
        "expand": {"vars": [{"minimum": [1, 2]}]},
        "source": {"nodes": ["a", "b"], "match": {"attrs.tier": {">=": "$minimum"}}},
        "destination": "z",
        "rate": 1,
        "mode": "pairwise",
    }
    document = {
        "network": {"nodes": {"a": {"attrs.tier": 1}, "b": {"attrs.tier": 2}, "z": {}}},
        "demands": {"w": demand},
    }
    model = build_model(document)
    assert model.demands.address(range(2)) == ["w[1]", "w[2]"]
    sources = model.demands.relation("source")
    assert [
        model.nodes.address(sources.targets[sources.offsets[row] : sources.offsets[row + 1]])
        for row in range(2)
    ] == [["a", "b"], ["b"]]

    invalid = {**demand, "expand": {"vars": [{"minimum": ["low"]}]}}
    with pytest.raises(Refused) as error:
        build_model({**document, "demands": {"w": invalid}})
    assert [issue.rule for issue in error.value.refusals] == ["type"]


def test_physical_ends_match_resolved_places_and_segment_selection_names_missing_rule() -> None:
    base: dict[str, object] = {
        "physical": {
            "A": {"physical": {"a": {}}},
            "B": {},
            "road": {"ends": ["/B", "/A/a"]},
        }
    }
    model = build_model(base)
    assert model.physical.address(select(model, {"physical": "**", "match": {"ends": ["A", "B"]}}).rows) == [
        "road"
    ]
    with pytest.raises(Refused) as error:
        compose_records(base, {"physical": {"route": {"segments": [{"physical": "road"}]}}})
    (failure,) = error.value.refusals
    assert failure.rule == "missing-rule"
    assert failure.missing_rule is not None and "segments" in failure.missing_rule


@pytest.mark.parametrize("reference", ("/w", ["/w"], {"links": "/w"}, {"match": {"capacity": 5}}))
def test_holding_key_requires_its_own_records(reference: object) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"site": {"nodes": {"a": {}, "b": {}}, "links": reference}},
                    "links": {"w": {"ends": ["site/a", "site/b"], "capacity": 5}},
                }
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "missing-rule"
    assert [place.key_path for place in issue.places] == [("network", "nodes", "site", "links")]
    assert "Write each held record under its name, or use a domain" in issue.message


def test_expansion_cannot_rebind_an_enclosing_variable() -> None:
    data = {
        "network": {
            "nodes": {
                "holder": {
                    "expand": {"vars": [{"side": ["east", "west"]}]},
                    "nodes": {"member": {"expand": {"vars": [{"side": ["a", "b"]}]}}},
                }
            }
        }
    }
    with pytest.raises(Refused) as error:
        build_model(data)
    (failure,) = error.value.refusals
    assert failure.rule == "binding-conflict"
    assert failure.elements == ("$side",)
    assert failure.places[1].key_path[-4:] == ("expand", "vars", Index(0), "side")


def test_link_selections_can_name_a_wire_written_inside_a_node() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "site": {
                        "nodes": {"a": {}, "b": {}},
                        "links": {"w": {"ends": ["a", "b"], "capacity": 10}},
                    }
                }
            },
            "domains": {"d": {"links": "site/w"}},
            "failures": {"f": {"links": "site/w"}},
        }
    )
    assert model.links.identity(0) == "site/w (site/a, site/b)"
    assert model.domains.relation("links").targets.tolist() == [0]
    assert model.failures.relation("links").targets.tolist() == [0]

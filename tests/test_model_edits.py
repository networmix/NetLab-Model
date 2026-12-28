"""A model editor uses checked references and compares effective facts."""

import pytest

import netlab_model as n
from netlab_model._records import KeyPath

_REFERENCE_MODEL = """physical: {west: {}, east: {}}
network:
  nodes: {A: {location: west}, B: {location: east}, C: {}}
  links:
    L: {ends: [A, C], capacity: 15}
    ab: {ends: [A, B], capacity: 10}
    bc: {ends: [B, C], capacity: 10}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: A, destination: C, rate: 3}}
questions: {q: {type: placement, demands: d}}
"""


@pytest.mark.parametrize(
    ("clause", "path"),
    [
        ("{location: west}", ("location",)),
        ("{location: {not: east}}", ("location", "not")),
        ("[{location: [west, east]}]", (n.Index(0), "location", n.Index(1))),
    ],
)
@pytest.mark.parametrize("in_rule", [False, True])
def test_match_names_use_the_selected_sections_field(clause: str, path: KeyPath, in_rule: bool) -> None:
    source = (
        _REFERENCE_MODEL + f"rules: [{{nodes: '**', match: {clause}, set: {{attrs.marker: hit}}}}]\n"
        if in_rule
        else _REFERENCE_MODEL.replace("source: A", f"source: {{nodes: A, match: {clause}}}")
    )
    expected = (*(("rules", n.Index(0)) if in_rule else ("demands", "d", "source")), "match", *path)
    target = "east" if "east" in clause else "west"
    model = n.build_model(n.read_document(source, name="m"))
    assert n.ask(model, "q")
    assert expected in {ref.place.key_path for ref in n.references(model, "physical", target)}
    draft = n.references(source, "physical", target)
    assert not draft.unread
    assert expected in {ref.place.key_path for ref in draft.uses}


@pytest.mark.parametrize(
    ("written", "kind", "address", "path"),
    [
        ("L", "links", "L", ()),
        ("{links: L}", "links", "L", ("links",)),
        ("{links: L, from: A}", "nodes", "A", ("from",)),
        ("[{links: L, from: A, to: C}]", "nodes", "C", (n.Index(0), "to")),
        ("[{links: L, ends: [A, C]}]", "nodes", "A", (n.Index(0), "ends", n.Index(0))),
    ],
)
def test_exclusion_uses_every_written_form(written: str, kind: str, address: str, path: KeyPath) -> None:
    source = _REFERENCE_MODEL.replace("rate: 3", f"rate: 3, exclude: {written}")
    expected = ("demands", "d", "exclude", *path)
    model = n.build_model(n.read_document(source, name="m"))
    assert n.ask(model, "q")
    assert expected in {ref.place.key_path for ref in n.references(model, kind, address)}
    draft = n.references(source, kind, address)
    assert not draft.unread
    assert expected in {ref.place.key_path for ref in draft.uses}


def test_node_name_occurrences_have_different_meanings() -> None:
    def model(name: str, role: str) -> n.Model:
        return n.build_model(
            {
                "network": {
                    "nodes": {name: {"attrs": {"role": role, "kind": "A"}}, "B": {}},
                    "links": {"wire": {"ends": [name, "B"], "capacity": {name: 10, "B": 20}}},
                },
                "questions": {"placement": {"type": "placement"}},
            }
        )

    before, after = model("A", "A"), model("X", "A")
    found = n.references(before, "nodes", "A")
    assert any(item.form == "literal" and item.place.key_path[-1] == n.Index(0) for item in found)
    assert any(item.form == "key" and item.place.key_path[-2:] == ("capacity", "A") for item in found)
    assert all("attrs" not in item.place.key_path for item in found)
    actual = n.changes(before, after)
    assert any(item.kind == "nodes" and item.address == "A" and item.status == "removed" for item in actual)
    assert all(item.kind != "questions" for item in actual)
    assert n.changes(after, model("X", "X"))


def test_facts_compare_as_their_models_do() -> None:
    def model(**link: object) -> n.Model:
        return n.build_model(
            {
                "units": {"rate": "Mb/s"},
                "network": {
                    "nodes": {"A": {"count": 2, "attrs": {"spare": 1}}, "B": {}},
                    "links": {"wire": {"ends": ["A", "B"], "capacity": 10, **link}},
                },
                "domains": {"igp": {"nodes": "**"}},
            }
        )

    before = model(attrs={"share": 0.5, "on": True})
    for after, fields in (
        (model(attrs={"share": 0.5, "on": True}, capacity=10.0), set[str]()),
        (model(attrs={"share": 0.5, "on": 1}), {"attrs"}),
        (model(attrs={"share": 0.5, "on": True}, capacity=20), {"capacity"}),
    ):
        found = n.changes(before, after)
        assert {one.field for one in found if one.kind == "links"} == fields
        assert found == n.changes(n.model_facts(before), n.model_facts(after))
        assert found == n.changes(before, n.model_facts(after))
    facts = n.model_facts(before)
    assert facts["units"][""] == {"rate": "Mb/s"}
    # Two wires of one record differ by their ends.
    assert set(facts["links"]) == {"wire (A[1], B)", "wire (A[2], B)"}
    assert facts["links"]["wire (A[1], B)"]["end_a"] == "A[1]"
    assert facts["domains"]["igp"]["nodes"] == ("A[1]", "A[2]", "B")


def test_mesh_demand_has_an_address_in_the_source() -> None:
    model = n.build_model(
        {
            "network": {"nodes": {"A": {}, "B": {}}, "links": {"l": {"ends": ["A", "B"], "capacity": 10}}},
            "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
            "domains": {
                "AS": {
                    "nodes": "**",
                    "meshes": {"d": {"demands": "d", "routing": "distributed_te", "count": 1}},
                }
            },
        }
    )
    refs = n.references(model, "demands", "d")
    assert any(ref.place.key_path[-3:] == ("meshes", "d", "demands") for ref in refs)
    assert not any(ref.place.key_path[-2:] == ("meshes", "d") for ref in refs)


def test_gate_names_the_group_without_referring_to_its_question_type():
    from test_gate_values import gated

    model = n.build_model(gated())
    refs = n.references(model, "questions", "safe")
    assert [(ref.form, ref.place.key_path) for ref in refs if ref.field == "gate"] == [
        ("literal", ("maintenance", "push", "gate", n.Index(0)))
    ]
    assert not any(ref.field == "gate" for ref in n.references(model, "questions", "safe/fit"))


def test_a_selector_can_reach_generated_members():
    model = n.build_model(
        {
            "network": {"nodes": {"A": {"count": 2}}},
            "domains": {"net": {"nodes": "**"}},
        }
    )
    address = model.nodes.addresses[-1]
    result = n.references(model, "nodes", address)
    assert any(ref.form == "selector" and ref.place.key_path == ("domains", "net", "nodes") for ref in result)
    assert any(ref.form == "generated" and ref.field == "address" for ref in result)


def test_a_blueprint_child_has_a_generated_address_in_its_instance():
    model = n.build_model(
        n.read_document(
            """blueprints:
  Cell:
    nodes: {leaf: {}}
network:
  nodes: {box: {blueprint: Cell}}
""",
            name="instance.yml",
        )
    )
    (definition,) = [ref for ref in n.references(model, "nodes", "box/leaf") if ref.field == "address"]
    assert definition.form == "generated"
    assert definition.place.key_path == ("blueprints", "Cell", "nodes", "leaf")


def test_draft_finds_lists_map_keys_and_family_addresses_without_a_valid_model():
    report = n.references(
        """network:
  nodes:
    leaf: {count: 32, attrs: {role: leaf}}
    hub: {}
    leaf[1]: {attrs: {role: leaf}}
  links:
    wire: {ends: [leaf, hub], capacity: {leaf: 20, hub: 40}}
failures:
  cut: {nodes: ['leaf[1]', hub], links: [wire]}
maintenance:
  job: {select: {nodes: [hub, leaf]}}
demands:
  d: {source: leaf, destination: missing, rate: 10}
questions:
  q: {type: placement, max_loss: [{demands: d, limit: 0}]}
""",
        "nodes",
        "leaf",
        name="draft.yml",
    )
    locations = {(ref.form, ref.place.key_path, ref.span) for ref in report.uses}
    assert locations == {
        ("key", ("network", "nodes", "leaf"), (0, 4)),
        ("key", ("network", "nodes", "leaf[1]"), (0, 4)),
        ("literal", ("network", "links", "wire", "ends", n.Index(0)), (0, 4)),
        ("key", ("network", "links", "wire", "capacity", "leaf"), (0, 4)),
        ("literal", ("failures", "cut", "nodes", n.Index(0)), (0, 4)),
        ("literal", ("maintenance", "job", "select", "nodes", n.Index(1)), (0, 4)),
        ("literal", ("demands", "d", "source"), (0, 4)),
    }
    assert not report.unread
    assert all(ref.place.source == "draft.yml" for ref in report.uses)


def test_draft_reads_blueprints_study_axes_and_recipe_without_loading_files():
    document = n.read_document(
        """blueprints:
  Cell:
    nodes: {leaf: {}, top: {}}
    links: {route: {ends: [leaf, top]}}
network:
  nodes: {box: {blueprint: Cell, params: {leaf.count: 2}}}
vars: {endpoint: box/leaf}
study:
  placement: q
  vars: {endpoint: [box/leaf, box/top]}
recipe:
  - add:
      demands: {traffic: {source: $endpoint, destination: box/top, rate: 5}}
      questions: {q: {type: placement}}
  - add: {file: hidden.yaml}
""",
        name="study.yml",
    )
    leaf = n.references(document, "nodes", "Cell/leaf")
    actual = {(ref.place.key_path, ref.span, ref.certain) for ref in leaf.uses}
    assert (("blueprints", "Cell", "links", "route", "ends", n.Index(0)), (0, 4), True) in actual
    assert (("network", "nodes", "box", "params", "leaf.count"), (0, 4), True) in actual
    assert (("vars", "endpoint"), (4, 8), False) in actual
    assert (("study", "vars", "endpoint", n.Index(0)), (4, 8), False) in actual
    assert [issue.rule for issue in leaf.unread] == ["external-input"]
    reports = n.references(document, "questions", "q")
    assert any(ref.place.key_path == ("study", "placement") for ref in reports.uses)


def test_draft_reports_unreadable_yaml():
    result = n.references("network: {nodes: {leaf: {}}}\nrecipe: [\n", "nodes", "leaf")
    assert [ref.place.key_path for ref in result.uses] == [("network", "nodes", "leaf")]
    assert result.unread[0].rule == "invalid-yaml"


def test_draft_reads_only_typed_rule_assignments():
    report = n.references(
        """physical: {nyc: {}}
network: {nodes: {nyc: {}}}
rules:
  - nodes: nyc
    set: {location: nyc, attrs: {role: nyc}}
""",
        "physical",
        "nyc",
    )
    assert [(ref.form, ref.place.key_path, ref.span) for ref in report.uses] == [
        ("key", ("physical", "nyc"), (0, 3)),
        ("literal", ("rules", n.Index(0), "set", "location"), (0, 3)),
    ]


def test_link_family_has_one_written_address_even_with_many_wires():
    model = n.build_model(
        {
            "network": {
                "nodes": {"a": {"count": 2}, "b": {"count": 2}},
                "links": {"fabric": {"ends": ["a", "b"], "capacity": 10}},
            },
            "failures": {"cut": {"links": ["fabric"], "any": 1}},
        }
    )
    refs = n.references(model, "links", "fabric")
    assert any(ref.form == "key" and ref.field == "address" for ref in refs)
    assert any(ref.place.key_path == ("failures", "cut", "links", n.Index(0)) for ref in refs)


def test_reference_uses_the_link_holders_scope_for_direction_keys():
    text = """network:
  nodes:
    A: {}
    H:
      nodes: {A: {}, B: {}}
      links: {w: {ends: [A, B], capacity: {A: 7, B: 11}}}
"""
    for source in (text, n.build_model(n.read_document(text, name="scoped.yml"))):
        root = n.references(source, "nodes", "A")
        nested = n.references(source, "nodes", "H/A")
        root_uses = root.uses if isinstance(root, n.ReferenceReport) else root
        nested_uses = nested.uses if isinstance(nested, n.ReferenceReport) else nested
        assert not any(ref.field == "capacity" for ref in root_uses)
        path = ("network", "nodes", "H", "links", "w", "capacity", "A")
        assert [(ref.form, ref.place.key_path) for ref in nested_uses if ref.field == "capacity"] == [
            ("key", path),
        ]


def test_question_names_and_nested_list_items_have_their_own_places():
    text = """units: {time: s, resolution: 1}
network:
  nodes: {A: {}, B: {}}
  links: {wire: {ends: [A, B], capacity: 10}}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  gold: {source: A, destination: B, rate: 2}
failures:
  cut: {links: wire}
questions:
  scale: {type: max_scale, resolution: 0.1, demands: gold}
  plant:
    questions:
      placed:
        type: placement
        demands: gold
        scale: /scale
        failures: [cut]
        max_loss: [{demands: gold, limit: 0}]
  timed:
    type: loss_over_time
    demands: gold
    horizon: 4
    outages: [{failures: cut, start: 1, end: 3}]
"""
    prefix = ("questions", "plant", "questions", "placed")
    for source in (text, n.build_model(n.read_document(text, name="questions.yml"))):
        for kind, address, field, paths in (
            ("questions", "scale", "scale", {(*prefix, "scale")}),
            ("failures", "cut", "failures", {(*prefix, "failures", n.Index(0))}),
            ("failures", "cut", "outages", {("questions", "timed", "outages", n.Index(0), "failures")}),
            ("demands", "gold", "max_loss", {(*prefix, "max_loss", n.Index(0), "demands")}),
        ):
            result = n.references(source, kind, address)
            uses = result.uses if isinstance(result, n.ReferenceReport) else result
            actual = {ref.place.key_path for ref in uses if ref.field == field and ref.form == "literal"}
            assert actual == paths
            assert all(ref.place.line > 0 and ref.place.column > 0 for ref in uses if ref.field == field)

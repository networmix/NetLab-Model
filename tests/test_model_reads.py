"""Read-only operations other tools read a model through: its document, values, sources, places and orders."""

import warnings
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _composition_inputs import compose_records

import netlab_model as n

_MODEL = """\
vars: {cap: 10, sites: [east, west]}
network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    ab: {ends: [a, b], capacity: $cap}
    bc: {ends: [b, c], capacity: 10}
    ac: {ends: [a, c], capacity: 6}
failures:
  any-link: {links: '**', any: 1}
  works:
    modes:
      - {weight: 3, failures: [{links: ab}]}
      - {weight: 0.25, failures: [any-link]}
      - {weight: 1, failures: [{links: [ab, bc], any: all, effect: drop}]}
      - {weight: 1, failures: []}
      - {weight: 2, failures: [{links: ac, probability: 0.125}]}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
"""


def _keys(value: object) -> object:
    """The keys of every map in written order, to compare order as well as content."""
    if isinstance(value, dict):
        return [(key, _keys(item)) for key, item in cast(dict[str, object], value).items()]
    if isinstance(value, list):
        return [_keys(item) for item in cast(list[object], value)]
    assert value is None or type(value) in (str, int, float, bool), value
    return value


def test_model_document_is_the_written_model_as_fresh_plain_data(tmp_path: Path) -> None:
    library = {"vars": {"spare": 3}}
    model = n.build_model(yaml.safe_load(_MODEL), [library])
    document: Any = n.model_document(model)
    written = yaml.safe_load(n.write_model(model))
    assert document == written and _keys(document) == _keys(written)
    # The library's named value is composed into the one document.
    assert document["vars"] == {"cap": 10, "sites": ["east", "west"], "spare": 3}
    assert document["network"]["links"]["ab"]["capacity"] == "$cap"
    document["network"]["nodes"]["z"] = {}
    again: Any = n.model_document(model)
    assert "z" not in again["network"]["nodes"]
    assert n.build_model(n.model_document(model)) == model


def test_composition_refuses_unwritable_declarations_at_both_places() -> None:
    inventory: dict[str, Any] = {"network": {"nodes": {"a": {}, "b": {}}}}
    with pytest.raises(n.Refused) as refused:
        compose_records(
            inventory, {"blueprints": {"Area": {"nodes": "a"}}}, {"blueprints": {"Area": {"nodes": "b"}}}
        )
    (issue,) = refused.value.refusals
    assert issue.rule == "missing-rule"
    assert issue.places == tuple(
        n.Place(f"<records#{i}>", key_path=("blueprints", "Area", "nodes")) for i in (2, 3)
    )


def test_vars_are_the_written_named_values_read_only() -> None:
    model = n.build_model(yaml.safe_load(_MODEL), [{"vars": {"spare": 3}}])
    assert dict(model.vars) == {"cap": 10, "sites": ("east", "west"), "spare": 3}
    changed = model.with_vars({"cap": 20})
    assert (changed.vars["cap"], model.vars["cap"]) == (20, 10)
    with pytest.raises(TypeError):
        model.vars["cap"] = 1  # pyright: ignore[reportIndexIssue]
    assert dict(n.build_model({"network": {"nodes": {"a": {}}}}).vars) == {}


def test_sources_name_the_bytes_parsed_and_the_values_supplied(tmp_path: Path) -> None:
    path = tmp_path / "triangle.yaml"
    path.write_bytes(_MODEL.encode("utf-8"))
    library = tmp_path / "library.yaml"
    library.write_bytes(b"vars: {spare: 3}\n")
    model = n.read_model(path, [library])
    first, second = model.sources
    assert (first.name, first.data, first.library, first.part, first.overrides) == (
        str(path),
        _MODEL.encode("utf-8"),
        False,
        (),
        (),
    )
    assert (second.name, second.data, second.library) == (str(library), b"vars: {spare: 3}\n", True)
    # The bytes stay those parsed even after the file changes.
    path.write_bytes(b"{}\n")
    assert "sha256:" + sha256(model.sources[0].data or b"").hexdigest() == (
        "sha256:" + sha256(_MODEL.encode("utf-8")).hexdigest()
    )
    changed = model.with_vars({"cap": 20})
    assert changed.sources[0].data == _MODEL.encode("utf-8")
    assert changed.sources[0].overrides == ((("vars", "cap"), 20),)
    # A producer's mapping has no bytes.
    (produced,) = n.build_model({"network": {"nodes": {"a": {}}}}).sources
    assert (produced.name, produced.data) == ("<records#1>", None)


def test_results_name_their_source(tmp_path: Path) -> None:
    path = tmp_path / "results.yaml"
    path.write_bytes(b"{}\n")
    (source,) = n.read_results(path).sources
    assert (source.name, source.data, source.library, source.overrides) == (str(path), b"{}\n", False, ())


def test_places_give_every_written_position_by_place_id(tmp_path: Path) -> None:
    path = tmp_path / "triangle.yaml"
    path.write_text(_MODEL, encoding="utf-8")
    model = n.read_model(path)
    places = model.places
    assert all(places[code] == model.place(code) for code in range(len(places)))
    # Line 7 is `    ac: {ends: [a, c], capacity: 6}`: the value 6 starts at column 34.
    assert n.Place(str(path), 7, 34, ("network", "links", "ac", "capacity")) in places


def test_failure_policy_gives_each_mode_its_exact_weight_and_resolved_sets() -> None:
    model = n.build_model(yaml.safe_load(_MODEL))
    ab, bc, ac = (int(model.links.rows((name,))[0]) for name in ("ab", "bc", "ac"))
    modes = n.failure_policy(model, "works")
    assert [mode.weight for mode in modes] == [3, Fraction(1, 4), 1, 1, 2]
    assert [len(mode.failures) for mode in modes] == [1, 1, 1, 0, 1]
    first, named, both = (mode.failures[0] for mode in modes[:3])
    assert (first.members.kind, first.members.rows.tolist(), first.pick, first.amount) == (
        "links",
        [ab],
        None,
        None,
    )
    # The named set `any-link` picks one of the three links.
    assert (sorted(named.members.rows.tolist()), named.pick, named.amount) == (sorted([ab, bc, ac]), "any", 1)
    assert (sorted(both.members.rows.tolist()), both.pick, both.amount, both.effect) == (
        sorted([ab, bc]),
        "any",
        "all",
        "drop",
    )
    # 0.125 is read as the exact decimal 1/8.
    (flaky,) = modes[4].failures
    assert (flaky.members.rows.tolist(), flaky.pick, flaky.amount) == ([ac], "probability", Fraction(1, 8))
    # Exact numbers, not the floats YAML reads: 0.125 and 0.25 compare equal to their fractions either way.
    assert type(flaky.amount) is Fraction and [type(mode.weight) for mode in modes] == [
        int,
        Fraction,
        int,
        int,
        int,
    ]
    assert {mode.effect for mode in modes} == {"down"}


def test_failure_policy_gives_arrays_the_model_does_not_share() -> None:
    doc = yaml.safe_load(_MODEL)
    doc["demands"] = {"d": {"source": "a", "destination": "c", "rate": 1}}
    doc["questions"] = {"fit": {"type": "placement", "demands": "d", "failures": ["works"]}}
    model = n.build_model(doc)
    # Healthy; ab and bc dropped; ab, ac or bc down, the inline sets on ab and ac meeting any-link: 5 cases.
    assert len(n.ask(model, "fit").studies[0].cases.cause_rows) == 5
    rows = n.failure_policy(model, "works")[2].failures[0].members.rows
    assert not rows.flags.writeable and rows.tolist() == sorted(model.links.rows(("ab", "bc")).tolist())
    # Each read gives its own array: reshaping one in place cannot reach the model's pool or a later read.
    again = n.failure_policy(model, "works")[2].failures[0].members.rows
    assert not np.shares_memory(again, rows)
    assert len(n.ask(model, "fit").studies[0].cases.cause_rows) == 5


def test_failure_policy_refuses_a_name_that_is_no_policy() -> None:
    model = n.build_model(yaml.safe_load(_MODEL))
    with pytest.raises(n.Refused) as refused:
        n.failure_policy(model, "any-link")
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "wrong-kind",
        "failure_policy: 'any-link' names no failure policy",
        ("any-link",),
    )
    assert [place.key_path for place in issue.places] == [("failures", "any-link")]
    with pytest.raises(n.Refused) as unknown:
        n.failure_policy(model, "absent")
    assert [issue.rule for issue in unknown.value.refusals] == ["name-does-not-resolve"]


def test_address_order_puts_numeric_indices_first_and_by_value() -> None:
    names = ["x[b]", "x[10]", "w", "x[2]", "x[2]/y", "x"]
    assert sorted(names, key=n.address_order) == ["w", "x", "x[2]", "x[2]/y", "x[10]", "x[b]"]


def test_task_order_orders_by_plan_kind_and_target() -> None:
    tasks: list[Any] = [
        ("plan[10]", "drain", "a"),
        ("plan[2]", "drain", "b"),
        ("plan[2]", "drain", "a"),
        ("plan[2]", "drain", {"link": "ab", "from": "b"}),
    ]
    # The wire's address `ab` sorts before the node `b`; plan index 2 before 10.
    assert sorted(tasks, key=n.task_order) == [tasks[2], tasks[3], tasks[1], tasks[0]]


def test_routing_mask_marks_the_routing_domains() -> None:
    model = n.build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "domains": {
                "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}},
                "site": {"nodes": "a"},
            },
        }
    )
    mask = n.routing_mask(model.domains)
    assert mask.dtype == np.bool_
    assert dict(zip(model.domains.addresses, mask.tolist(), strict=True)) == {"net": True, "site": False}


def _measured_network(amount: int) -> n.Model:
    return n.build_model(
        {
            "physical": {
                "A": {},
                "B": {},
                "road": {"ends": ["A", "B"], "length": amount, "attrs.kind": "segment"},
            },
            "network": {
                "nodes": {"x": {"location": "A"}, "y": {"location": "B"}},
                "links": {"w": {"ends": ["x", "y"], "capacity": amount, "via": "road"}},
            },
            "failures": {"cut": {"physical": "road", "weight_by": "length", "any": 1}},
        }
    )


@pytest.mark.parametrize("stored", [False, True])
def test_array_metadata_belongs_to_the_reader(tmp_path: Path, stored: bool) -> None:
    model = _measured_network(10)
    path = tmp_path / "shared.nlm"
    if stored:
        n.save_model(model, path)
        model = n.load_model(path)
    text = n.write_model(model)
    digest = n.view_digest(model)
    for table, field, name in ((model.links, "capacity", "w"), (model.physical, "length", "road")):
        column = table.effective(field).value
        assert isinstance(column, n.NumericColumn)
        values = column.ints
        assert values is not column.ints
        assert not values.flags.writeable
        with pytest.raises(ValueError):
            values.setflags(write=True)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            setattr(values, "dtype", np.float64)
            setattr(values, "shape", (1, values.size))
        assert column.ints.dtype == np.dtype(np.int64)
        assert column.ints.shape == (len(table),)
        assert table.effective(field).value.decode(table.rows(name)) == [10]
    assert n.view_digest(model) == digest
    assert n.write_model(model) == text
    n.save_model(model, path)
    restored = n.load_model(path)
    assert restored.links.effective("capacity").value.decode([0]) == [10]
    assert restored.physical.effective("length").value.decode(restored.physical.rows("road")) == [10]


def test_coordinates_relations_and_column_arrays_give_independent_views() -> None:
    model = _measured_network(10)
    relation = model.links.relation("via")
    effect = model.nodes.effective("location")
    via = model.links.column("via")
    selected = n.select(model, {"nodes": "*"})

    def arrays() -> list[np.ndarray[Any, Any]]:
        assert isinstance(via, n.ValueColumn) and via.entries is not None
        assert isinstance(effect.value, n.ReferenceColumn)
        coords = model.physical.coordinates
        return [
            relation.offsets,
            relation.targets,
            relation.targets_at(0),
            relation.state,
            relation.places,
            effect.source,
            effect.source_kind,
            effect.places.targets,
            effect.value.targets,
            effect.value.place,
            via.codes,
            via.state,
            via.entries[0],
            coords.coord,
            coords.coord_kind,
            coords.coord_rank,
            coords.family,
            selected.rows,
            model.nodes.rows("x"),
        ]

    first = arrays()
    expected = [(a.shape, a.dtype, a.tolist()) for a in first]
    for a, b in zip(first, arrays(), strict=True):
        assert a is not b and not a.flags.writeable and not b.flags.writeable
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            setattr(a, "shape", (*a.shape, 1))
    assert [(a.shape, a.dtype, a.tolist()) for a in arrays()] == expected


@pytest.mark.parametrize("stored", [False, True])
def test_tables_cannot_be_substituted_on_a_model(tmp_path: Path, stored: bool) -> None:
    model = _measured_network(10)
    other = _measured_network(17)
    if stored:
        path = tmp_path / "network.nlm"
        n.save_model(model, path)
        model = n.load_model(path)
    for kind, table in other.tables().items():
        with pytest.raises((TypeError, ValueError)):
            replace(model, **{kind: table})
        with pytest.raises(AttributeError):
            setattr(model, kind, table)
    model.tables()["physical"] = other.physical
    assert model.physical.effective("length").value.decode(model.physical.rows("road")) == [10]


def test_colliding_segment_spellings_refuse_both_declarations(tmp_path: Path) -> None:
    document: dict[str, Any] = {
        "physical": {
            "t": {"ends": ["h/P", "h/Q"]},
            "h": {
                "physical": {
                    "P": {},
                    "Q": {},
                    "s": {"ends": ["P", "Q"], "segments": ["/t"]},
                    "r": {"count": 1, "ends": ["P", "Q"]},
                    "r[01]": {"segments": ["s"]},
                    "r[1]": {"segments": ["/h/s"]},
                }
            },
        }
    }
    path = tmp_path / "collision.yml"
    path.write_text(yaml.safe_dump(document, sort_keys=False))
    for file in (False, True):
        with pytest.raises(n.Refused) as refused:
            if file:
                n.read_model(path)
            else:
                n.build_model(document)
        (issue,) = refused.value.refusals
        message = "writing different forms at one key path (segments)"
        assert (issue.rule, issue.message, issue.missing_rule) == ("missing-rule", message, message)
        assert issue.places == tuple(
            n.Place(
                str(path) if file else "<records#1>",
                line if file else 0,
                9 if file else 0,
                ("physical", "h", "physical", key, "segments"),
            )
            for key, line in [("r[01]", 23), ("r[1]", 26)]
        )
    document["physical"]["h"]["physical"]["r[1]"]["segments"] = ["s"]
    model = n.build_model(document)
    assert n.build_model(n.model_document(model)) == model
    assert n.write_model(model)

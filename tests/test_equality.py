"""Compare equality with field agreement across the public input routes."""

from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, replace
from pathlib import Path
from sys import intern
from typing import cast
from unittest.mock import patch

import pytest
import yaml
from _composition_inputs import compose_files, compose_records
from test_statement import model_shape

from netlab_model import Model, Refused, build_model, read_model, write_model
from netlab_model._canonical import declarations, pack_value
from netlab_model._columns import place_relation
from netlab_model._model import declaration_snapshot
from netlab_model._records import Entry, Place

Document = dict[str, object]


@dataclass(frozen=True)
class Pair:
    rule: str
    path: tuple[str, ...]
    left: object
    right: object
    equal: bool
    unwritable: bool = False
    union_written: tuple[list[str], list[str]] | None = None


BASE: Document = {
    "network": {
        "nodes": {"a": {"attrs.zone": "A"}, "b": {}},
        "links": {"w": {"ends": ["a", "b"], "capacity": 10}},
    },
    "physical": {"pa": {}, "pb": {}, "p": {}},
    "demands": {"d": {"destination": "b", "rate": 1, "mode": "pairwise"}},
    "domains": {"a": {}, "b": {}, "c": {}},
}
PAIRS = (
    Pair("scalar", ("physical", "p", "length"), 1, 1.0, True),
    Pair("scalar", ("physical", "p", "length"), 1, 2, False),
    Pair("reference", ("network", "nodes", "a", "location"), "pa", "/pa", True),
    Pair("reference", ("network", "nodes", "a", "location"), "pa", "pb", False),
    Pair("kept-reference", ("network", "links", "w", "via"), "pa", "/pa", True),
    Pair("kept-reference", ("network", "links", "w", "via"), "pa", "pb", False),
    Pair("selection", ("demands", "d", "source"), "a", "/a", True),
    Pair("selection", ("demands", "d", "source"), "*", ["a", "b"], False),
    Pair("selection", ("demands", "d", "source"), ["a", "b"], ["b", "a"], False),
    Pair("selection", ("demands", "d", "source"), "a", {"nodes": "a", "group_by": "attrs.zone"}, False),
    Pair(
        "union",
        ("domains", "c", "nodes"),
        ["b", "a"],
        ["/a", "/b"],
        True,
        union_written=(["b", "a"], ["/a", "/b"]),
    ),
    Pair("union", ("domains", "c", "nodes"), "a", ["a", "b"], False, union_written=(["a", "b"], ["a", "b"])),
    Pair(
        "expand",
        ("physical", "p", "expand"),
        {"vars": [{"x": ["a"]}, {"y": ["b"]}], "mode": "zip"},
        {"vars": [{"x": ["a"]}, {"y": ["b"]}], "mode": "cartesian"},
        False,
        unwritable=True,
    ),
    Pair(
        "expand",
        ("physical", "p", "expand"),
        {"vars": [{"x": ["a"]}, {"y": ["b"]}]},
        {"vars": [{"y": ["b"]}, {"x": ["a"]}]},
        False,
    ),
)


def _declaration(path: tuple[str, ...], value: object) -> Document:
    result: Document = {path[-1]: value}
    for key in reversed(path[:-1]):
        result = {key: result}
    return result


def _make(route: str, directory: Path, name: str, docs: Sequence[Document]) -> Model:
    if route == "records":
        return compose_records(*docs)
    paths: list[Path] = []
    for i, doc in enumerate(docs):
        path = directory / f"{name}-{i}.yaml"
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
        paths.append(path)
    return compose_files(paths)


def _round_trip(model: Model, path: Path, *, repeated_field: tuple[str, str] | None = None) -> Document:
    written = write_model(model)
    path.write_text(written, encoding="utf-8")
    reread = read_model(path)
    assert reread == model
    expected = model
    if repeated_field is not None:
        kind, name = repeated_field
        table = model.tables()[kind]
        field = table.effective(name)
        serialized = reread.tables()[kind].effective(name)
        for row, known in enumerate(field.value.state == 1):
            assert len(field.places.targets_at(row)) == 2 * int(known)
            assert len(serialized.places.targets_at(row)) == int(known)
        collapsed = replace(field, places=place_relation(field.value.place))
        expected = copy(model)
        object.__setattr__(expected, kind, table._with_fields(effective={name: collapsed}))  # pyright: ignore[reportPrivateUsage]
    assert model_shape(reread, "none") == model_shape(expected, "none")
    return cast(Document, yaml.safe_load(written))


def _field(document: Document, path: tuple[str, ...]) -> object:
    result = document[path[0]]
    for key in path[1:]:
        result = cast(Document, result)[key]
    return result


def test_only_exact_file_sources_bypass_static_forms(tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("first.yaml", "second.yaml", "copy.yaml", "changed.yaml")]
    for path, text in zip(
        paths,
        (
            "network: {nodes: {a: {}}}\n",
            "network: {nodes: {b: {}}}\n",
            "network: {nodes: {a: {}}}\n",
            "# comment\nnetwork: {nodes: {a: {}}}\n",
        ),
        strict=True,
    ):
        path.write_text(text, encoding="utf-8")
    first, second, copy, changed = paths
    with patch("netlab_model._model.declaration_snapshot", wraps=declaration_snapshot) as compile_forms:
        assert compose_files([first, second]) == compose_files([first, second])
        assert compose_files([first, second]) == compose_files([copy, second])
        assert compile_forms.call_count == 0
        assert compose_files([first, second]) == compose_files([second, first])
        assert compile_forms.call_count == 2
        assert compose_files([first, second]) == compose_files([changed, second])
        assert compile_forms.call_count == 4
        assert read_model(first) == build_model({"network": {"nodes": {"a": {}}}})
        assert compile_forms.call_count == 6


def test_equality_keys_ignore_string_interning_and_sharing() -> None:
    literal = "route-alpha"
    interned = intern((" " + literal)[1:])
    fresh, another = (" " + literal)[1:], (" " + literal)[1:]
    assert fresh is not another and fresh is not interned
    operands = [(literal, literal), (interned, interned), (fresh, another)]
    place = Place("<test>")

    snapshots = [
        declarations(
            (
                Entry(
                    {
                        "domains": Entry(
                            {
                                "d": Entry(
                                    {
                                        "nodes": Entry(
                                            tuple(Entry(atom, place) for atom in ("/route-z", *pair)),
                                            place,
                                            agreement="union",
                                        )
                                    },
                                    place,
                                )
                            },
                            place,
                        )
                    },
                    place,
                ),
            ),
            {},
        )[0]
        for pair in operands
    ]
    facts = [pack_value(("scope", pair)) for pair in operands]
    assert len(set(snapshots)) == len(set(facts)) == 1


@pytest.mark.parametrize("route", ("files", "records"))
@pytest.mark.parametrize("case", PAIRS, ids=[f"{row.rule}-{i}" for i, row in enumerate(PAIRS)])
def test_field_agreement_and_model_equality_have_the_same_key(route: str, case: Pair, tmp_path: Path) -> None:
    base: Document = BASE if case.rule == "selection" else {**BASE, "demands": {}}
    if case.path == ("network", "links", "w", "via"):
        base = {
            **base,
            "physical": {
                "P": {},
                "Q": {},
                "p": {},
                "pa": {"ends": ["P", "Q"]},
                "pb": {"ends": ["P", "Q"]},
            },
            "network": {
                "nodes": {"a": {"location": "P"}, "b": {"location": "Q"}},
                "links": {"w": {"ends": ["a", "b"], "capacity": 10}},
            },
        }
    left = _declaration(case.path, case.left)
    right = _declaration(case.path, case.right)
    a = _make(route, tmp_path, "left", (base, left))
    b = _make(route, tmp_path, "right", (base, right))
    assert (a == b) == case.equal
    _round_trip(a, tmp_path / "single-left.yaml")
    _round_trip(b, tmp_path / "single-right.yaml")
    extra: Document = {"physical": {"p": {"attrs": {"adjacent": True}}}}
    if case.unwritable:
        for i, pair in enumerate(((left, right), (right, left))):
            with pytest.raises(Refused) as error:
                _make(route, tmp_path, f"combined-{i}", (base, *pair, extra))
            _assert_collision(error.value, case.path)
        return
    if case.equal or case.rule == "union":
        combined = _make(route, tmp_path, "combined", (base, left, right, extra))
        reversed_ = _make(route, tmp_path, "swapped", (base, right, left, extra))
        assert combined == reversed_
        expected_in_order = case.union_written if case.union_written is not None else (case.left, case.right)
        for i, (model, expected) in enumerate(zip((combined, reversed_), expected_in_order, strict=True)):
            repeated = {
                "reference": ("nodes", "location"),
                "scalar": ("physical", "length"),
            }.get(case.rule)
            written = _round_trip(model, tmp_path / f"composed-{i}.yaml", repeated_field=repeated)
            actual = _field(written, case.path)
            assert actual == expected and type(actual) is type(expected)
        left_extra = _make(route, tmp_path, "left-extra", (base, left, extra))
        right_extra = _make(route, tmp_path, "right-extra", (base, right, extra))
        assert (combined == left_extra == right_extra) == case.equal
    else:
        for i, order in enumerate(((left, right), (right, left))):
            with pytest.raises(Refused) as error:
                _make(route, tmp_path, f"conflict-{i}", (base, *order, extra))
            (refusal,) = error.value.refusals
            assert refusal.rule == "stated-twice"
            assert len(refusal.places) == 2


def _assert_collision(error: Refused, path: tuple[str, ...]) -> None:
    (refusal,) = error.refusals
    assert refusal.rule == "missing-rule"
    assert refusal.message == f"writing different forms at one key path ({path[-1]})"
    assert tuple(place.key_path for place in refusal.places) == (path, path)


def test_equal_link_rosters_can_change_differently_after_adding_a_document() -> None:
    nodes: Document = {"network": {"nodes": {"s": {"nodes": {"a": {}}}, "z": {}}}}
    wildcard: Document = {"network": {"links": {"w": {"ends": ["s/*", "z"], "capacity": 10}}}}
    literal: Document = {"network": {"links": {"w": {"ends": ["s/a", "z"], "capacity": 10}}}}
    later: Document = {"network": {"nodes": {"s": {"nodes": {"b": {}}}}}}
    a, b = compose_records(nodes, wildcard), compose_records(nodes, literal)
    assert a != b
    assert compose_records(nodes, wildcard, later) != compose_records(nodes, literal, later)


def test_shared_and_bound_locations_compare_as_the_same_reference() -> None:
    provider: Document = {
        "network": {"nodes": {"x": {"count": 2, "expand": {"vars": [{"room": ["P"]}]}}}},
        "physical": {"P": {}},
    }
    literal = _declaration(("network", "nodes", "x", "location"), "P")
    bound = _declaration(("network", "nodes", "x", "location"), "$room")
    a = compose_records(provider, literal)
    b = compose_records(provider, bound)
    assert a != b
    for model in (a, b):
        assert model.nodes.effective("location").value.decode(range(2)) == ["P", "P"]
    for first, second in ((literal, bound), (bound, literal)):
        with pytest.raises(Refused) as error:
            compose_records(provider, first, second)
        _assert_collision(error.value, ("network", "nodes", "x", "location"))


def test_writer_keeps_group_by_only_at_its_written_end() -> None:
    model = compose_records(
        BASE, _declaration(("demands", "d", "source"), {"nodes": "a", "group_by": "attrs.zone"})
    )
    text = write_model(model)
    assert "group_by: attrs.zone" in text
    assert "source_group_by:" not in text
    assert "destination_group_by:" not in text


def test_recorded_quantum_compares_by_its_exact_binary_value() -> None:
    def model(quantum: int | float) -> Model:
        return build_model({"results": {"installed": {"offers": {"q": quantum, "rows": []}}}})

    # Binary64 cannot hold 10**23 exactly. Its nearest value is a different whole number.
    assert model(1e23) == model(99_999_999_999_999_991_611_392)
    assert model(1e23) != model(10**23)


@pytest.mark.parametrize(("field", "bound"), [("hardware", False), ("metric", False), ("hardware", True)])
def test_link_end_field_keys_compare_as_addresses(field: str, bound: bool) -> None:
    def model(prefix: str) -> Model:
        nodes: Document = {"a": {}, "b": {"count": 2} if bound else {}}
        link: Document = {"ends": ["a", "b[$k]" if bound else "b"], "capacity": 10}
        if bound:
            link["expand"] = {"vars": [{"k": [1, 2]}]}
        if field == "metric":
            link[field] = {f"{prefix}a": 10, f"{prefix}b": 30}
        else:
            end = "b[$k]" if bound else "a"
            link[field] = {f"{prefix}{end}": {"component": "O", "count": 2}}
        return build_model({"components": {"O": {}}, "network": {"nodes": nodes, "links": {"l": link}}})

    rooted = model("/")
    assert rooted == model("")
    written = cast(Document, yaml.safe_load(write_model(rooted)))
    keys = cast(Document, _field(written, ("network", "links", "l", field))).keys()
    assert keys == ({"/a", "/b"} if field == "metric" else {"/b[$k]" if bound else "/a"})


@pytest.mark.parametrize("expand", [False, True], ids=["named", "expansion"])
def test_recorded_carrier_keys_read_through_variables_compare_as_addresses(expand: bool) -> None:
    def model(key: str) -> Model:
        gate: Document = {"case": {"circuits": [{"link": "p", "carriers": {key: 0}}]}}
        document: Document = {"results": {"gate": gate}}
        if expand:
            gate["expand"] = {"vars": [{"who": ["p"]}]}
        else:
            document["vars"] = {"who": "p"}
        return build_model(document)

    assert model("/$who") == model("$who")

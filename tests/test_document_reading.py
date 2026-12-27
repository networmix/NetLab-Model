"""A tool's own YAML file is read under the language's reading rules, with the place of every value."""

from __future__ import annotations

import os
import pickle
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from test_statement import model_shape

from netlab_model import (
    Document,
    Index,
    Model,
    Place,
    Refusal,
    Refused,
    build_model,
    failure_pool,
    load_model,
    read_document,
    read_model,
    save_model,
    write_model,
)
from netlab_model._records import ordered_refusals, plain_value, read_entry

_DATA = Path(__file__).parent / "data"


def _read(path: Path) -> Document:
    """Read a file's bytes as a tool captures them, under the file's own name."""
    return read_document(path.read_bytes(), name=str(path))


# Two refusals a model file meets, written in a recipe beside its steps.
_RECIPE = """\
model:                 # a starting model, written inline
  network:
    links:
      ab: {source: a, target: b, capacity: 11, capacity: 0}
  demands:
    d: {source: a, target: b, rate: 1:30}
recipe:
  - geography: {file: metro.yaml}
"""

# The same file with each value written once.
_READABLE = _RECIPE.replace("capacity: 11, capacity: 0", "capacity: 0").replace("1:30", "90")

_NESTED = """\
runs:
  - name: base
    start:
      model:
        network:
          nodes: {a: {}, b: {}}
          links:
            ab: {ends: [a, c], capacity: 10}
"""


def _write(directory: Path, name: str, text: str | bytes) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def _refused(call: Any) -> tuple[Refusal, ...]:
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.refusals


def _at(refusal: Refusal) -> list[tuple[str, int, int]]:
    return [(place.source, place.line, place.column) for place in refusal.places]


def _capacity(model: Model, link: str) -> object:
    return model.links.column("capacity").value_at(int(model.links.rows((link,))[0]))


def test_a_recipe_written_twice_or_in_yaml_1_1_is_refused_at_its_lines(tmp_path: Path) -> None:
    path = _write(tmp_path, "recipes/metro.recipe.yaml", _RECIPE)
    source = str(path)
    first, second = _refused(lambda: _read(path))
    # Line 4: `capacity` starts at column 34; its value `11` at 44, the second value `0` at 58.
    assert (first.rule, first.message) == ("duplicate-key", "duplicate YAML key 'capacity'")
    assert _at(first) == [(source, 4, 44), (source, 4, 58)]
    # Line 6: `rate: ` starts at column 31, so `1:30` (90 in YAML 1.1) starts at 37.
    assert second.rule == "type"
    assert second.missing_rule == "a plain scalar read differently by YAML 1.1 and 1.2"
    assert second.message.startswith("a plain scalar read differently by YAML 1.1 and 1.2: '1:30'.")
    assert _at(second) == [(source, 6, 37)]


def test_a_read_recipe_gives_its_data_its_places_and_its_model(tmp_path: Path) -> None:
    path = _write(tmp_path, "recipes/metro.recipe.yaml", _READABLE)
    source = str(path)
    document = _read(path)
    model = {
        "network": {"links": {"ab": {"source": "a", "target": "b", "capacity": 0}}},
        "demands": {"d": {"source": "a", "target": "b", "rate": 90}},
    }
    assert document.data() == {"model": model, "recipe": [{"geography": {"file": "metro.yaml"}}]}
    # Line 8: `- ` at column 3, `geography` at 5, `file` at 17, its value at 23.
    file = ("recipe", Index(0), "geography", "file")
    assert document.place(*file) == Place(source, 8, 23, file)
    assert document.place() == Place(source, 1, 1, ())
    part = document.part("model")
    assert part.data() == model
    assert part.place() == Place(source, 2, 3, ())
    # Line 4: `capacity` starts at column 34, its value at 44.
    assert part.place("network", "links", "ab", "capacity") == Place(
        source, 4, 44, ("network", "links", "ab", "capacity")
    )

    located = _refused(lambda: build_model(part))
    # Line 4: `source` at column 12, its value at 20; `target` at 23, its value at 31.
    # Line 6: the demand's `target` value at 28.
    assert [(issue.rule, _at(issue)) for issue in located] == [
        ("unknown-key", [(source, 4, 20)]),
        ("unknown-key", [(source, 4, 31)]),
        ("unknown-key", [(source, 6, 28)]),
    ]
    # The mapping the part holds is refused for the same faults, placed only by key path.
    unplaced = _refused(lambda: build_model(cast(dict[str, object], part.data())))
    assert {(issue.message, issue.places[0].key_path) for issue in located} == {
        (issue.message, issue.places[0].key_path) for issue in unplaced
    }
    assert {place.source for issue in unplaced for place in issue.places} == {"<records#1>"}


def test_data_is_new_plain_data_on_each_call(tmp_path: Path) -> None:
    document = _read(_write(tmp_path, "recipe.yaml", _READABLE))
    data = cast(dict[str, list[object]], document.data())
    assert type(data) is dict and type(data["recipe"]) is list
    data["recipe"].append("changed")
    assert cast(dict[str, Any], document.data())["recipe"] == [{"geography": {"file": "metro.yaml"}}]


def test_a_nested_inline_model_keeps_its_places(tmp_path: Path) -> None:
    path = _write(tmp_path, "nested.recipe.yaml", _NESTED)
    part = _read(path).part("runs", Index(0), "start", "model")
    assert part.place() == Place(str(path), 5, 9, ())
    (issue,) = _refused(lambda: build_model(part))
    # Line 8: `ends` at column 18, `[` at 24, `a` at 25, `c` at 28.
    assert issue.rule == "name-does-not-resolve"
    assert _at(issue) == [(str(path), 8, 28)]
    assert issue.places[0].key_path == ("network", "links", "ab", "ends", Index(1))

    text = _NESTED.replace("[a, c]", "[a, b]")
    fixed = _read(_write(tmp_path, "fixed.recipe.yaml", text))
    alone = _write(tmp_path, "alone.yaml", "\n".join(line[8:] for line in text.splitlines()[4:]))
    model = build_model(fixed.part("runs", Index(0), "start", "model"))
    assert model == read_model(alone)
    # Line 8: `capacity` starts at column 32, its value at 42.
    assert model.place(int(model.links.column("capacity").place[0])) == Place(
        str(tmp_path / "fixed.recipe.yaml"), 8, 42, ("network", "links", "ab", "capacity")
    )


@pytest.mark.parametrize(
    ("text", "rule", "message", "line", "column"),
    [
        # `a: "` is four characters, so the byte that is not UTF-8 is at column 5.
        (b'a: "\xff"\n', "invalid-utf8", "cannot decode document as UTF-8: invalid start byte", 1, 5),
        # The open flow sequence meets `b:` on line 2; libyaml stops at its colon.
        ("a: [1, 2\nb: 3\n", "invalid-yaml", "did not find expected ',' or ']'", 2, 2),
        ("a: 1\n---\nb: 2\n", "invalid-yaml", "expected a single YAML document", 2, 1),
        ("", "type", "document must be a map", 1, 1),
        ("- a\n", "type", "document must be a map", 1, 1),
        ("7\n", "type", "document must be a map", 1, 1),
        ("a: null\n", "null", "null states nothing: leave the key out", 1, 4),
        ("a: &x 1\nb: *x\n", "invalid-yaml", "YAML anchor &x is not part of the language", 1, 4),
    ],
    ids=["utf-8", "syntax", "two-documents", "empty", "list", "scalar", "null", "anchor"],
)
def test_a_reading_error_is_a_located_refusal(
    tmp_path: Path, text: str | bytes, rule: str, message: str, line: int, column: int
) -> None:
    path = _write(tmp_path, "input.yaml", text)
    issue = _refused(lambda: _read(path))[0]
    assert issue.rule == rule
    assert issue.message.startswith(message)
    assert _at(issue)[0] == (str(path), line, column)


def test_a_key_path_that_names_nothing_is_a_key_error(tmp_path: Path) -> None:
    document = _read(_write(tmp_path, "recipe.yaml", _READABLE))
    assert document.place("recipe", Index(0)).line == 8
    for key_path in (
        ("recipe", 0),
        ("recipe", Index(-1)),
        ("recipe", Index(1)),
        ("recipe", "geography"),
        ("model", Index(0)),
        ("models",),
        ("model", "network", "links", "ab", "capacity", "more"),
    ):
        with pytest.raises(KeyError):
            document.place(*key_path)
        with pytest.raises(KeyError):
            document.part(*key_path)


def test_a_numeric_key_is_read_placed_and_parted(tmp_path: Path) -> None:
    text = """\
1: first
2.5: second
name: third
models:
  2: {network: {nodes: {a: {}}}}
list: [x, y]
"""
    path = _write(tmp_path, "keys.yaml", text)
    document = _read(path)
    data = document.data()
    assert isinstance(data, Mapping)
    assert (data[1], data[2.5], data["name"]) == ("first", "second", "third")
    assert document.place(1) == Place(str(path), 1, 4, (1,))
    assert document.place(2.5) == Place(str(path), 2, 6, (2.5,))
    assert document.place("models", 2) == Place(str(path), 5, 6, ("models", 2))
    part = document.part("models", 2)
    assert part.data() == {"network": {"nodes": {"a": {}}}}
    # `  2: {network: {nodes: {` is 27 characters, so node `a`'s value is at column 28.
    assert part.place("network", "nodes", "a") == Place(str(path), 5, 28, ("network", "nodes", "a"))
    assert build_model(part).nodes.address([0]) == ["a"]
    # A key is named as it was read: text `1` is not the number 1, and a number is not a list position.
    for key_path in (("1",), ("models", "2"), ("list", 0)):
        with pytest.raises(KeyError):
            document.place(*key_path)
    assert document.place("list", Index(1)).column == 11


def test_a_part_model_reads_its_part_again(tmp_path: Path) -> None:
    text = """\
vars: {target: a}
model:
  vars:
    cap: 10
    pair: [a, b]
    target: b
  network:
    nodes: {a: {}, b: {}}
    links:
      ab: {ends: $pair, capacity: $cap}
"""
    path = _write(tmp_path, "recipe.yaml", text)
    alone = _write(tmp_path, "alone.yaml", "\n".join(line[2:] for line in text.splitlines()[2:]))
    document = _read(path)
    before = document.data()
    model = build_model(document.part("model"))
    file_model = read_model(alone)
    # A list read through `vars` makes the writer read the sources again.
    assert write_model(model) == write_model(file_model)
    # Building leaves the document as it was read.
    assert document.data() == before
    assert write_model(build_model(document.part("model"))) == write_model(model)
    # A failure pool reads the part's `target`, not the file's.
    assert model.nodes.address(failure_pool(model, {"nodes": "$target"}).rows) == ["b"]
    changed = model.with_vars({"cap": 20})
    assert _capacity(changed, "ab") == 20 == _capacity(file_model.with_vars({"cap": 20}), "ab")
    assert changed.place(int(changed.links.column("capacity").place[0])).source == str(path)
    stored = tmp_path / "model.zip"
    save_model(model, stored)
    loaded = load_model(stored)
    assert _capacity(loaded.with_vars({"cap": 30}), "ab") == 30
    assert loaded.nodes.address(failure_pool(loaded, {"nodes": "$target"}).rows) == ["b"]


def test_parts_of_one_file_are_equal_by_their_text(tmp_path: Path) -> None:
    text = """\
a:
  network: {nodes: {x: {}, y: {}}, links: {xy: {ends: [x, y], capacity: 1}}}
b:
  network: {nodes: {x: {}, y: {}}, links: {xy: {ends: [x, y], capacity: 2}}}
"""
    path = _write(tmp_path, "parts.yaml", text)
    first, again = _read(path), _read(path)
    assert build_model(first.part("a")) != build_model(first.part("b"))
    assert build_model(first.part("a")) == build_model(again.part("a"))


def test_a_document_is_accepted_only_as_the_model_document(tmp_path: Path) -> None:
    text = "model:\n  network: {nodes: {a: {}, b: {}}, links: {ab: {ends: [a, b], capacity: $n}}}\n"
    part = _read(_write(tmp_path, "recipe.yaml", text)).part("model")
    with pytest.raises(TypeError, match="libraries"):
        build_model({"network": {}}, [part])  # pyright: ignore[reportArgumentType]
    assert _capacity(build_model(part, [{"vars": {"n": 1}}]), "ab") == 1


def test_a_document_pickles(tmp_path: Path) -> None:
    part = _read(_write(tmp_path, "nested.recipe.yaml", _NESTED)).part("runs", Index(0), "start")
    copy = cast(Document, pickle.loads(pickle.dumps(part)))
    assert copy.data() == part.data()
    assert copy.place("model", "network", "links", "ab") == part.place("model", "network", "links", "ab")
    assert _refused(lambda: build_model(copy.part("model"))) == _refused(
        lambda: build_model(part.part("model"))
    )


def _corpus() -> list[tuple[str, list[tuple[str, str]]]]:
    groups: list[tuple[str, list[tuple[str, str]]]] = [
        (
            "statement",
            [(path.name, path.read_text()) for path in sorted((_DATA / "statement").glob("*.yaml"))],
        )
    ]
    for path in sorted(_DATA.glob("cases-*.yaml")):
        cases = cast(list[dict[str, Any]], yaml.safe_load(path.read_text())["cases"])
        texts = [
            (f"{case['id']}#{i}", cast(str, text))
            for case in cases
            for i, text in enumerate(case.get("docs") or ())
        ]
        groups.append((path.stem, texts))
    return groups


@pytest.mark.parametrize(("group", "texts"), _corpus(), ids=[group for group, _ in _corpus()])
def test_the_reader_reads_the_model_corpus_as_the_private_reader_does(
    tmp_path: Path, group: str, texts: list[tuple[str, str]]
) -> None:
    assert texts, group
    for index, (name, text) in enumerate(texts):
        path = _write(tmp_path, f"doc{index}.yaml", text)
        issues: list[Refusal] = []
        data: object = None
        try:
            entry, _ = read_entry(path, issues)
        except Refused as error:
            issues.extend(error.refusals)
        else:
            data = plain_value(entry)
            if not isinstance(entry.value, dict):
                issues.append(Refusal("type", "document must be a map", (entry.place,)))
        if issues:
            assert _refused(lambda: _read(path)) == ordered_refusals(issues, (str(path),)), name
        else:
            assert _read(path).data() == data, name


@pytest.mark.parametrize("name", sorted(path.name for path in (_DATA / "statement").glob("*.yaml")))
def test_a_read_document_builds_the_model_read_model_builds(name: str) -> None:
    path = _DATA / "statement" / name
    try:
        expected = read_model(path)
    except Refused as error:
        assert _refused(lambda: build_model(_read(path))) == error.refusals
        return
    model = build_model(_read(path))
    assert model == expected
    assert model_shape(model, "full") == model_shape(expected, "full")


def test_captured_text_and_bytes_are_read_as_one_document_under_their_name() -> None:
    text = "network:\n  nodes: {a: {}, b: {}}\n  links:\n    ab: {ends: [a, b], capacity: 3}\n"
    from_text = read_document(text, name="captured.yaml")
    from_bytes = read_document(text.encode("utf-8"), name="captured.yaml")
    assert from_text.data() == from_bytes.data()
    # `capacity: 3` is on line 4; the value starts at column 34.
    assert from_text.place("network", "links", "ab", "capacity") == Place(
        "captured.yaml", 4, 34, ("network", "links", "ab", "capacity")
    )
    (source,) = build_model(from_text).sources
    assert (source.name, source.data, source.library, source.part) == (
        "captured.yaml",
        text.encode("utf-8"),
        False,
        (),
    )
    (part,) = build_model(
        read_document("model:\n  " + text.replace("\n", "\n  "), name="r.yaml").part("model")
    ).sources
    assert part.part == ("model",) and part.data is not None and part.data.startswith(b"model:\n")


def test_captured_text_that_utf_8_cannot_hold_is_refused_where_it_stands() -> None:
    # A file name decoded with surrogate escapes carries U+DCFF where the byte 0xff stood. Line 3 is
    # `    a: {attrs: {label: "iface-` before it: 30 characters, so it stands at column 31.
    text = 'network:\n  nodes:\n    a: {attrs: {label: "' + os.fsdecode(b"iface-\xff") + '"}}\n'
    for source, message in (
        (text.encode("utf-8", "surrogateescape"), "cannot decode document as UTF-8: invalid start byte"),
        (text, "cannot encode document as UTF-8: surrogates not allowed"),
    ):
        with pytest.raises(Refused) as refused:
            read_document(source, name="import.yaml")
        (issue,) = refused.value.refusals
        assert (issue.rule, issue.message, issue.places) == (
            "invalid-utf8",
            message,
            (Place("import.yaml", 3, 31),),
        )


@pytest.mark.parametrize(("prefix", "line"), [("", 1), ("a: 1\n", 2)])
def test_a_leading_byte_order_mark_is_no_column_of_a_refused_text(prefix: str, line: int) -> None:
    # `a: "iface-` is 10 characters before U+DCFF on its line: column 11, with or without the mark ahead.
    text = "\ufeff" + prefix + 'a: "' + os.fsdecode(b"iface-\xff") + '"\n'
    for source in (text.encode("utf-8", "surrogateescape"), text):
        with pytest.raises(Refused) as refused:
            read_document(source, name="import.yaml")
        (issue,) = refused.value.refusals
        assert issue.places == (Place("import.yaml", line, 11),)


@pytest.mark.parametrize(
    ("source", "name", "message"),
    [
        ("a: 1\n", "", "read_document: name the source with nonempty text"),
        ("a: 1\n", Path("a.yaml"), "read_document: name the source with nonempty text"),
        (bytearray(b"a: 1\n"), "a.yaml", "read_document: give the source as bytes or text"),
        (Path("a.yaml"), "a.yaml", "read_document: give the source as bytes or text"),
    ],
    ids=["empty-name", "path-name", "bytearray", "path"],
)
def test_read_document_refuses_an_unnamed_or_uncaptured_source(
    source: object, name: object, message: str
) -> None:
    with pytest.raises(Refused) as error:
        read_document(source, name=name)  # pyright: ignore[reportArgumentType]
    assert [(issue.rule, issue.message) for issue in error.value.refusals] == [("type", message)]


def test_a_captured_error_is_located_in_its_name() -> None:
    with pytest.raises(Refused) as error:
        read_document(b'a: "\xff"\n', name="stdin")
    (issue,) = error.value.refusals
    assert (issue.rule, _at(issue)) == ("invalid-utf8", [("stdin", 1, 5)])


def test_unknown_link_field_names_the_closest_field_and_place() -> None:
    document = read_document(
        "network:\n  nodes: {a: {}, b: {}}\n  links:\n    wire: {ends: [a, b], capcity: 10}\n",
        name="model.yaml",
    )
    with pytest.raises(Refused) as exc:
        build_model(document)
    (issue,) = exc.value.refusals
    assert "undeclared field 'capcity'" in issue.message
    assert "Did you mean 'capacity'?" in issue.message
    assert issue.args == {"name": "capcity", "suggestion": "capacity"}
    assert issue.places[0].source == "model.yaml"
    assert issue.places[0].key_path == ("network", "links", "wire", "capcity")

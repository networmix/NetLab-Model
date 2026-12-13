"""Build and round-trip composed declarations through the public API."""

from __future__ import annotations

import json
import os
from functools import partial
from pathlib import Path

import pytest
import yaml

from netlab_model import (
    Absent,
    Place,
    Refused,
    build_model,
    read_document,
    read_model,
    read_results,
    write_model,
)


class ModelPath:
    def __init__(self, path: Path) -> None:
        self.path = path

    def __fspath__(self) -> str:
        return str(self.path)


@pytest.mark.parametrize("argument", [str, ModelPath])
def test_read_model_accepts_file_path_spellings(
    argument: type[str] | type[ModelPath], tmp_path: Path
) -> None:
    source = tmp_path / "model.yaml"
    source.write_text("network: {nodes: {A: {attrs.site: west}}}\n", encoding="utf-8")
    model = read_model(argument(source))
    assert model == read_model(source)
    site = model.nodes.column("attrs.site")
    assert site.decode([0]) == ["west"]
    mark = model.place(int(site.place[0]))
    assert mark.source == str(source)
    assert mark.key_path == ("network", "nodes", "A", "attrs", "site")


def test_document_reads_require_libyaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "empty.yaml"
    source.write_text("{}\n", encoding="utf-8")
    library = tmp_path / "library.yaml"
    library.write_text("{}\n", encoding="utf-8")
    model = read_model(source, libraries=[library])
    assert len(model.nodes) == 0
    assert len(read_results(source).results) == 0
    assert read_document(source.read_bytes(), name=str(source)).data() == {}
    assert write_model(model) == "{}\n"

    monkeypatch.setattr(yaml, "__with_libyaml__", False)

    def captured(path: Path) -> object:
        return read_document(b"{}\n", name=str(path))

    for read in (partial(read_model, libraries=[library]), read_results, captured):
        for path in (source, tmp_path / "missing.yaml"):
            with pytest.raises(Refused) as error:
                read(path)
            (issue,) = error.value.refusals
            assert issue.rule == "read-error"
            assert issue.message == "reading YAML requires a PyYAML build with libyaml"
            assert issue.places == (Place(str(path), 1, 1),)
    with pytest.raises(Refused, match="writing YAML requires a PyYAML build with libyaml"):
        write_model(model)


@pytest.mark.parametrize("signature", ["", "\ufeff"])
def test_yaml_reader_error_has_a_character_column(tmp_path: Path, signature: str) -> None:
    source = tmp_path / "model.yaml"
    source.write_text(signature + '---\n{value: "🌐\x01"}', encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(source)
    (issue,) = error.value.refusals
    assert issue.rule == "invalid-yaml"
    assert "control characters are not allowed" in issue.message
    assert issue.places == (Place(str(source), 2, 11),)


@pytest.mark.parametrize("compact", [False, True])
def test_model_and_results_read_normal_and_compact_json(tmp_path: Path, compact: bool) -> None:
    path = tmp_path / "input.json"
    separators = (",", ":") if compact else None
    records = {"network": {"nodes": {"n": {"attrs": {"label": "café"}}}}}
    path.write_text(json.dumps(records, separators=separators), encoding="utf-8")
    assert read_model(path).nodes.column("attrs.label").decode([0]) == ["café"]
    path.write_text(json.dumps({"results": {"r": {}}}, separators=separators), encoding="utf-8")
    assert tuple(read_results(path).results.addresses) == ("r",)


@pytest.mark.parametrize("signature", ["", "\ufeff"])
def test_json_surrogate_pair_names_literal_spelling(tmp_path: Path, signature: str) -> None:
    path = tmp_path / "model.json"
    records = {"network": {"nodes": {"n": {"attrs": {"label": "🌐"}}}}}
    literal = json.dumps(records, ensure_ascii=False)
    path.write_text(signature + literal, encoding="utf-8")
    assert read_model(path).nodes.column("attrs.label").decode([0]) == ["🌐"]
    escaped = json.dumps(records)
    path.write_text(signature + escaped, encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "invalid-yaml"
    assert issue.message == (
        "YAML does not accept surrogate escapes. Write supplementary characters literally "
        "(JSON writers: `ensure_ascii=False`)"
    )
    assert issue.places == (Place(str(path), 1, escaped.index(r"\ud83c") + 3),)


def test_producer_refuses_filesystem_surrogate_at_input() -> None:
    path = ("network", "nodes", "n", "attrs", "label")
    valid = build_model({"network": {"nodes": {"n": {"attrs": {"label": "iface-🌐"}}}}})
    assert valid.nodes.column("attrs.label").decode([0]) == ["iface-🌐"]
    with pytest.raises(Refused) as error:
        build_model({"network": {"nodes": {"n": {"attrs": {"label": os.fsdecode(b"iface-\xff")}}}}})
    (issue,) = error.value.refusals
    assert issue.rule == "type"
    assert issue.message == "text must contain Unicode scalar values, not surrogate code points"
    assert issue.places == (Place("<records#1>", key_path=path),)


@pytest.mark.parametrize(
    ("text", "places"),
    [
        ("network: {nodes:{n: {}}}", (1, 16)),
        ("network:\n  nodes:\n    n:\n      attrs.x: |\n        \tab\n", (5, 9)),
        ("%YAML 1.0\n---\n{}", (1, 1)),
        ("%YAML 1.3\n---\n{}", (1, 1)),
        ("%YAML 2.0\n---\n{}", (1, 1)),
        ("vars: {k:}", (1, 9)),
    ],
)
def test_native_yaml_grammar_refuses_at_the_token(tmp_path: Path, text: str, places: tuple[int, int]) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "invalid-yaml"
    assert issue.places == (Place(str(path), *places),)


def test_native_yaml_grammar_accepted_forms(tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    for text in (
        "network: {nodes: {n: {}}}",
        "---\n\ufeffnetwork: {nodes: {n: {}}}",
        "%YAML 1.2\n---\nnetwork: {nodes: {n: {}}}",
    ):
        path.write_text(text, encoding="utf-8")
        assert tuple(read_model(path).nodes.addresses) == ("n",)
    path.write_text("network:\t{}\n", encoding="utf-8")
    assert not len(read_model(path).nodes)
    path.write_text("network:\n  nodes:\n    n:\n      attrs.x: |2-\n        \tab\n", encoding="utf-8")
    assert read_model(path).nodes.column("attrs.x").decode([0]) == ["\tab"]


@pytest.mark.parametrize("signature", ["", "\ufeff"])
@pytest.mark.parametrize(("ending", "line", "column"), [("", 1, 4), ("\n", 2, 1)])
def test_implicit_document_null_points_to_physical_eof(
    tmp_path: Path, ending: str, line: int, column: int, signature: str
) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(signature + "---" + ending, encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "null"
    assert issue.places == (Place(str(path), line, column),)


@pytest.mark.parametrize("signature", ["", "\ufeff"])
def test_omitted_value_after_signature_keeps_its_place(tmp_path: Path, signature: str) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(signature + "vars: {k: # c\n }", encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "null"
    assert issue.places == (Place(str(path), 1, 10, ("vars", "k")),)


@pytest.mark.parametrize("compact", [False, True])
def test_json_implicit_key_limit_uses_encoded_spelling(tmp_path: Path, compact: bool) -> None:
    path = tmp_path / "input.json"
    separators = (",", ":") if compact else None
    for mode in ("model", "results"):
        for count, ensure_ascii in ((170, True), (171, True), (171, False)):
            key = "漢" * count
            doc: dict[str, object] = (
                {"network": {"nodes": {key: {}}}} if mode == "model" else {"results": {key: {}}}
            )
            path.write_text(
                json.dumps(doc, separators=separators, ensure_ascii=ensure_ascii), encoding="utf-8"
            )
            if count == 170 or not ensure_ascii:
                table = read_model(path).nodes if mode == "model" else read_results(path).results
                assert tuple(table.addresses) == (key,)
            else:
                with pytest.raises(Refused) as error:
                    if mode == "model":
                        read_model(path)
                    else:
                        read_results(path)
                issue = error.value.refusals[0]
                assert issue.rule == "invalid-yaml"
                (place,) = issue.places
                assert place.source == str(path) and place.line == 1 and place.column > 1


def test_embedded_bom_counts_as_a_character_in_a_diagnostic(tmp_path: Path) -> None:
    path = tmp_path / "model.yaml"
    path.write_text('vars: {"a\ufeffb": null}\n', encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "null"
    assert issue.places == (Place(str(path), 1, 15, ("vars", "a\ufeffb")),)


@pytest.mark.parametrize("comment_length", [3, 24_000])
def test_character_reader_failure_discards_only_its_document_issues(
    tmp_path: Path, comment_length: int
) -> None:
    path = tmp_path / "model.yaml"
    library = tmp_path / "library.yaml"
    library.write_text("vars: {other: null}\n", encoding="utf-8")
    prefix = "vars: {k: null}\n# " + "x" * comment_length + "\n# Bad"
    path.write_text(prefix + "\x01\n", encoding="utf-8")
    with pytest.raises(Refused) as error:
        read_model(path, libraries=[library])
    failed, other = error.value.refusals
    assert failed.rule == "invalid-yaml"
    assert failed.places == (Place(str(path), 3, 6),)
    assert "control characters are not allowed" in failed.message
    assert other.rule == "null"
    assert other.places == (Place(str(library), 1, 15, ("vars", "other")),)
    with pytest.raises(Refused) as reversed_files:
        read_model(library, libraries=[path])
    assert reversed_files.value.refusals == (other, failed)
    path.write_text(prefix + "\n", encoding="utf-8")
    with pytest.raises(Refused) as valid_stream:
        read_model(path)
    assert [(issue.rule, issue.places) for issue in valid_stream.value.refusals] == [
        ("null", (Place(str(path), 1, 11, ("vars", "k")),))
    ]


def test_column_checks_the_path_against_the_field_type() -> None:
    model = build_model(
        {
            "components": {"Box": {}},
            "network": {"nodes": {"n": {"hardware": {"component": "Box", "count": 2}}}},
        }
    )
    with pytest.raises(Refused) as error:
        model.nodes.column("hardware.no_such_key")
    assert [issue.rule for issue in error.value.refusals] == ["invalid-condition"]
    assert model.nodes.column("attrs.missing").decode([0]) == [Absent()]


@pytest.mark.parametrize("triple", [("w[", "a", "b"), ("w", "a[", "b"), ("w", "a", "b[")])
def test_link_rows_checks_each_address(triple: tuple[str, str, str]) -> None:
    model = build_model(
        {"network": {"nodes": {"a": {}, "b": {}}, "links": {"w": {"ends": ["a", "b"], "capacity": 10}}}}
    )
    assert model.links.link_rows([("w", "b", "a")]).tolist() == [0]
    with pytest.raises(Refused) as error:
        model.links.link_rows([triple])
    assert [issue.rule for issue in error.value.refusals] == ["type"]

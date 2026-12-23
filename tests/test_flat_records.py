"""Cross-check compact producer and file inputs at the public model boundary."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from _stored_values import StoredValues

import netlab_model as n
from netlab_model import _flat  # pyright: ignore[reportPrivateUsage]
from netlab_model._columns import PackedPaths, ReferenceColumn
from netlab_model._records import _Writer  # pyright: ignore[reportPrivateUsage]


def _network(count: int) -> dict[str, Any]:
    sections: dict[str, Any] = {f"x{i}": {} for i in range(count + 1)}
    segments = [f"line-{i}" for i in range(count)]
    for i, name in enumerate(segments):
        sections[name] = {
            "ends": [f"x{i}", f"x{i + 1}"],
            "length": 1.32 if i % 2 else 1,
            "attrs": {"kind": "line", **({"tags": ["east", "west"]} if i % 3 else {})},
        }
    sections["route"] = {
        "ends": ["x0", f"x{count}"],
        "segments": segments,
        "physical": {
            f"port-{i}": {"ends": ["/x0", f"/x{count}"], "attrs": {"kind": "port"}} for i in range(40)
        },
    }
    return {
        "units": {"length": "km"},
        "physical": sections,
        "network": {"nodes": {"a": {"location": "x0"}, "b": {"location": f"x{count}"}}},
        "rules": [{"nodes": "a", "set": {"attrs.ready": True}}],
    }


def _located(path: Path, data: dict[str, Any]) -> n.Model:
    written = json.dumps(data).encode() + b"\n"
    assert len(written) > 65536
    path.write_bytes(written)
    with patch("netlab_model._flat.json_entry", return_value=None):
        return n.build_model(n.read_document(written, name=str(path)))


def test_packed_file_keeps_every_place_and_stored_field(tmp_path: Path) -> None:
    data = _network(600)
    path = tmp_path / "input.json"
    reference = _located(path, data)
    model = n.read_model(path)
    assert isinstance(model._places.paths, PackedPaths)  # pyright: ignore[reportPrivateUsage]
    assert model.places == reference.places
    assert model.sources == reference.sources
    assert n.model_document(model) == data
    assert n.write_model(model) == yaml.dump(data, Dumper=_Writer, sort_keys=False, allow_unicode=True)
    physical = model.physical
    selected = physical.rows(["route", "route/port-4"])
    assert physical.effective("length").value.decode(selected) == [696, 696]
    assert physical.effective("ends").value.decode(selected) == [("x0", "x600")] * 2
    slot = tmp_path / "saved.netlab"
    n.save_model(model, slot)
    restored = n.load_model(slot)
    assert restored.places == reference.places
    expected = StoredValues().fields(reference)
    assert StoredValues().fields(model) == expected
    assert StoredValues().fields(restored) == expected


def test_captured_bytes_read_like_the_file(tmp_path: Path) -> None:
    data = _network(600)
    path = tmp_path / "input.json"
    reference = _located(path, data)
    document = n.read_document(path.read_bytes(), name=str(path))
    model = n.build_model(document)
    assert isinstance(model._places.paths, PackedPaths)  # pyright: ignore[reportPrivateUsage]
    assert (model.places, model.sources) == (reference.places, reference.sources)
    assert n.write_model(model) == n.write_model(reference)

    # Reading inside the document gives each value its own place.
    text = path.read_text()
    place = document.place("physical", "line-7", "length")
    assert text[place.column - 1 :].startswith("1.32")
    assert (place.line, place.key_path) == (1, ("physical", "line-7", "length"))
    assert document.part("physical", "line-7").data() == data["physical"]["line-7"]
    assert document.data() == data
    assert n.build_model(document).places == reference.places


def test_captured_bytes_build_with_a_library() -> None:
    data = _network(600)
    data["physical"]["line-7"]["ends"] = "$pair"
    text = json.dumps(data)
    library = {"vars": {"pair": ["x7", "x8"]}}
    document = n.read_document(text, name="input.json")
    model = n.build_model(document, libraries=[library])
    table = model.physical
    assert table.column("end_b").decode(table.rows(["line-7"])) == ["x8"]
    assert n.view_digest(model) == n.view_digest(n.build_model(data, libraries=[library]))
    assert n.build_model(document, libraries=[library]).places == model.places


def test_column_values_own_their_inputs_and_first_projection() -> None:
    data = _network(40)
    expected = deepcopy(data)
    model = n.build_model(data)
    data["physical"]["line-1"]["attrs"]["tags"][0] = "changed"
    data["physical"]["line-2"]["ends"].reverse()
    data["physical"]["route"]["segments"].clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(n.model_document, [model, model])
    assert first == second == expected
    first.clear()
    assert n.model_document(model) == second == expected
    table = model.physical
    column = table.column("end_a")
    assert isinstance(column, ReferenceColumn)
    with pytest.raises(ValueError):
        column.targets.flags.writeable = True
    assert column.decode(table.rows(["line-2"])) == ["x2"]
    assert table.effective("length").value.decode(table.rows(["route"])) == [Fraction(232, 5)]
    assert model == n.build_model(expected)
    expected["physical"]["line-1"]["attrs"]["tags"].reverse()
    assert model != n.build_model(expected)


@pytest.mark.parametrize("fault", ["place", "port", "length", "segment", "repeat"])
def test_packed_file_refusals_match_the_marked_document(tmp_path: Path, fault: str) -> None:
    data = _network(600)
    physical = data["physical"]
    if fault == "place":
        physical["line-309"]["ends"][0] = "missing"
        physical["line-422"]["ends"][1] = "other"
    elif fault == "port":
        physical["route"]["physical"]["port-23"]["ends"][0] = "/absent"
    elif fault == "length":
        physical["line-208"]["length"] = -1
    elif fault == "segment":
        physical["route"]["segments"][127] = "x3"
    else:
        physical["route"]["segments"][127] = "line-126"
    path = tmp_path / "invalid.json"
    with pytest.raises(n.Refused) as reference:
        _located(path, data)
    with pytest.raises(n.Refused) as candidate:
        n.read_model(path)
    assert candidate.value.refusals == reference.value.refusals
    assert str(candidate.value) == str(reference.value)


def test_writer_uses_the_same_scalar_styles_and_key_boundaries() -> None:
    records = _network(40)
    physical = records["physical"]
    for i, text in enumerate(["yes", "true", "hello world", "n/a", "3e2", "abc:", " x", "雪", "a" * 129]):
        physical[f"field-{i}"] = {"attrs": {"raw": text}}
    for width in (127, 128, 129):
        physical["K" * width] = {"length": 1e-8}
    physical["wide"] = {"length": 2**80}
    model = n.build_model(records)
    assert n.write_model(model) == yaml.dump(records, Dumper=_Writer, sort_keys=False, allow_unicode=True)


@pytest.mark.parametrize(
    "tail",
    [
        '"x": 1, "x": 2',
        '"x": 1e3',
        '"x": 1.0e3',
        '"' + "k" * 1023 + '": 2',
        '"deep": ' + "[" * 110 + "0" + "]" * 110 + ', "next": null',
    ],
)
def test_large_json_keeps_yaml_lexical_refusals(tmp_path: Path, tail: str) -> None:
    text = '{"network": {"nodes": {"a": {"attrs": {"pad": "' + "a" * 66000 + '", ' + tail + "}}}}}"
    path = tmp_path / "marked.json"
    path.write_text(text)
    with pytest.raises(n.Refused) as reference:
        n.read_document(text, name=str(path))
    with pytest.raises(n.Refused) as candidate:
        n.read_model(path)
    assert candidate.value.refusals == reference.value.refusals


def test_large_json_reports_the_value_after_crlf(tmp_path: Path) -> None:
    path = tmp_path / "multiline.json"
    path.write_bytes(
        b'{"network": {"nodes": {"a": {"attrs": {"pad": "' + b"x" * 66000 + b'",\r\n"missing": null}}}}}'
    )
    with pytest.raises(n.Refused) as refused:
        n.read_model(path)
    (issue,) = refused.value.refusals
    assert issue.rule == "null"
    assert issue.message == "null states nothing: leave the key out"
    (place,) = issue.places
    assert (place.line, place.column, place.key_path) == (
        2,
        12,
        ("network", "nodes", "a", "attrs", "missing"),
    )


@pytest.mark.parametrize("via", ["route/port-4", "route/port-4/**", "route/**/port-4", "**/port-4"])
def test_a_carrier_match_can_read_any_port_in_a_run(via: str) -> None:
    data = _network(40)
    data["network"]["links"] = {"w": {"ends": ["a", "b"], "capacity": 1, "via": via}}
    data["rules"] = [{"links": "w", "match": {"via.ends": ["x0", "x40"]}, "set": {"attrs.seen": True}}]
    model = n.build_model(data)
    assert model.links.column("attrs.seen").decode([0]) == [True]
    assert model.physical.address(model.links.relation("via").targets_at(0)) == ["route/port-4"]


def test_a_refused_port_keeps_each_declarations_own_mark(tmp_path: Path) -> None:
    data = _network(600)
    for port in data["physical"]["route"]["physical"].values():
        port["ends"] = ["/missing", "/x600"]
    path = tmp_path / "shared.json"
    with pytest.raises(n.Refused) as reference:
        _located(path, data)
    with pytest.raises(n.Refused) as candidate:
        n.read_model(path)
    assert len(reference.value.refusals) == 40
    assert candidate.value.refusals == reference.value.refusals


def test_spaces_between_a_json_key_and_its_colon_preserve_positions(tmp_path: Path) -> None:
    data = _network(600)
    text = json.dumps(data).replace('"line-99":', '"line-99"   :')
    path = tmp_path / "spaces.json"
    path.write_text(text)
    reference = n.build_model(n.read_document(text, name=str(path)))
    assert n.read_model(path).places == reference.places


def test_a_failed_first_read_does_not_publish_a_partial_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    from netlab_model import _model  # pyright: ignore[reportPrivateUsage]

    data = _network(40)
    model = n.build_model(data)

    def interrupted(*args: object) -> None:
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(_model, "declaration_snapshot", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            n.model_document(model)
    assert n.model_document(model) == data
    assert model == n.build_model(data)


def test_compact_writer_round_trips_on_the_document_fast_path() -> None:
    model = n.build_model(_network(1000))
    written = n.write_model(model, compact=True)
    parsed = n.read_document(written.encode(), name="model.json")
    assert parsed._packed  # pyright: ignore[reportPrivateUsage]
    assert n.build_model(parsed) == model
    assert n.build_model(n.read_document(n.write_model(model), name="model.yaml")) == model
    assert n.write_model(n.build_model(parsed), compact=True) == written


def test_compact_writer_preserves_numeric_keys_and_wide_values(tmp_path: Path) -> None:
    model = n.build_model({"vars": {"a": {1: 10**4500, "1": "text", 2.5: 1e-10}}})
    text = n.write_model(model, compact=True)
    path = tmp_path / "model.json"
    path.write_text(text)
    assert n.build_model(n.read_document(text, name=str(path))) == model
    assert n.read_model(path) == model
    assert n.model_document(n.read_model(path)) == n.model_document(model)


def test_compact_writer_keeps_exponential_floats_in_the_plain_document() -> None:
    model = n.build_model({"vars": {"small": 1e-10, "literal": "1e-10"}})
    text = n.write_model(model, compact=True)
    assert n.read_document(text, name="compact model").data() == n.model_document(model)
    assert text == '{"vars":{"small":1.0e-10,"literal":"1e-10"}}'


@pytest.mark.parametrize("packed", [False, True])
def test_compact_writer_preserves_unicode_in_keys_and_values(packed: bool) -> None:
    supplementary = [0x10000, 0x10348, 0x1F642, 0x20000, 0xE0100]
    supplementary.extend((plane << 16) | low for plane in range(1, 17) for low in (0xFFFE, 0xFFFF))
    points = [point for point in range(0x10000) if not 0xD800 <= point <= 0xDFFF] + supplementary
    for offset in range(0, len(points), 1024):
        labels = {f"k{point:x}-{chr(point)}-z": f"a{chr(point)}b" for point in points[offset : offset + 1024]}
        model = n.build_model({"vars": {"labels": labels, "padding": "x" * (65536 if packed else 0)}})
        written = n.write_model(model, compact=True).encode()
        assert (len(written) >= 65536) == packed
        document = n.read_document(written, name="compact model")
        assert document._packed == packed  # pyright: ignore[reportPrivateUsage]
        assert document.data() == n.model_document(model)
        assert n.build_model(document) == model


@pytest.mark.parametrize("as_key", [False, True])
def test_surrogates_are_outside_the_model_text_domain(as_key: bool) -> None:
    surrogates = "".join(chr(point) for point in range(0xD800, 0xE000))
    vars = {surrogates: "text"} if as_key else {"text": surrogates}
    with pytest.raises(n.Refused, match="surrogate code points"):
        n.build_model({"vars": vars})


def _mapped(count: int, located: int) -> dict[str, Any]:
    """A road whose first junctions have coordinates, in the order that forms runs."""
    data = _network(count)
    physical = data["physical"]
    numbers = [47.12345, 1, 1.0, 0.0, -0.0, 7, 2**70, -122.5]
    for i in range(located):
        physical[f"x{i}"] = {"attrs": {"lat": numbers[i % 8], "lon": numbers[i // 8 % 8], "name": "1"}}
    for i in range(count):
        physical[f"line-{i}"]["attrs"]["tier"] = numbers[i % 8]
    return data


def test_places_with_numbers_and_their_lines_stay_in_runs() -> None:
    data = _mapped(200, 80)
    entry = _flat.model_entry(data, n.Place("input"), [])
    assert isinstance(entry.value, dict)
    records = entry.value["physical"].value
    assert isinstance(records, dict)
    # Places with coordinates, empty places, and lines with and without tags.
    runs = {name: len(row.names) for name, row in records.items() if isinstance(row, _flat.FlatRows)}
    assert runs == {"x0": 80, "x80": 121, "line-0": 200}


def test_numbers_in_runs_read_like_single_records(tmp_path: Path) -> None:
    data = _mapped(600, 128)
    path = tmp_path / "input.json"
    located = _located(path, data)
    model = n.read_model(path)
    with patch.object(_flat, "_MIN_ROWS", 10**9):
        single = n.build_model(data)
    built = n.build_model(data)
    assert model.places == located.places
    assert built.places == single.places
    for candidate, reference in ((model, located), (built, single)):
        assert StoredValues().fields(candidate) == StoredValues().fields(reference)
        # Equality ignores 1 against 1.0, so compare the spelling as well.
        assert json.dumps(n.model_document(candidate)) == json.dumps(data)
        assert n.view_digest(candidate) == n.view_digest(reference)
        assert n.write_model(candidate) == n.write_model(reference)
    names = [f"line-{i}" for i in range(8)]
    tiers = [m.physical.column("attrs.tier").decode(m.physical.rows(names)) for m in (built, single)]
    assert repr(tiers[0]) == repr(tiers[1])


@pytest.mark.parametrize("value", [float("nan"), float("inf"), None, True, {"deep": 1}, "$east"])
def test_other_attribute_values_keep_the_single_record_reading(value: object) -> None:
    data = _mapped(60, 40)
    data["physical"]["x7"]["attrs"]["lat"] = value

    def outcome() -> object:
        try:
            return n.model_document(n.build_model(data))
        except n.Refused as error:
            return error.refusals

    found = outcome()
    with patch.object(_flat, "_MIN_ROWS", 10**9):
        assert outcome() == found


def test_a_rule_reads_the_numbers_of_a_run() -> None:
    data = _mapped(60, 60)
    data["rules"] = [
        {"nodes": {"nodes": "**", "match": {"location.attrs.lat": 47.12345}}, "set": {"attrs.north": True}}
    ]
    model = n.build_model(data)
    assert model.nodes.address(n.select(model, {"nodes": "**", "match": {"attrs.north": True}}).rows) == ["a"]

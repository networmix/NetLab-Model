"""Check authored serialization, whole expansions and exact integer diagnostics."""

from fractions import Fraction
from pathlib import Path

import pytest
import yaml
from _composition_inputs import compose_records
from test_statement import model_shape

from netlab_model import (
    Place,
    Refused,
    build_model,
    display_number,
    fraction_text,
    read_fraction,
    read_model,
    write_model,
)


def test_fraction_text_round_trips_without_an_integer_digit_limit() -> None:
    long = 10**6000
    cases = (
        ("2", Fraction(2)),
        ("+1_000.05e-2", Fraction(20001, 2000)),
        ("-1/3", Fraction(-1, 3)),
        ("1" + "0" * 6000, Fraction(long)),
        ("0." + "0" * 5999 + "1", Fraction(1, long)),
        ("-1/1" + "0" * 5999 + "1", Fraction(-1, long + 1)),
    )
    for text, value in cases:
        assert read_fraction(text) == value
        assert read_fraction(fraction_text(value)) == value
        assert read_fraction(fraction_text(value, ratio=True)) == value
    assert fraction_text(Fraction(2), ratio=True) == "2/1"
    assert fraction_text(Fraction(3, 10)) == "3/10"
    assert display_number(Fraction(1, 8)) == "0.125"
    assert display_number(Fraction(long, 3 * long + 1)) == "about 0.333333333333"
    assert display_number(Fraction(1, long)) == "1e-6000"
    with pytest.raises(ValueError):
        read_fraction("1/" + "0" * 6000 + "_2_")
    with pytest.raises(ZeroDivisionError):
        read_fraction("1/" + "0" * 6000)


def test_writer_keeps_a_single_files_statements_in_order(tmp_path: Path) -> None:
    document = {
        "results": {"r": {"forwarding": [{"next_hops": [{"link": "z"}, {"link": "a"}, {"link": "z"}]}]}},
        "network": {
            "nodes": {"z": {"location": "/site[01]", "count": 1.0}, "a": {}},
            "links": {"w": {"ends": ["z", "a"], "capacity": 10}},
        },
        "physical": {"site": {"count": 1}},
        "domains": {"zz": {"nodes": "a"}, "aa": {}},
    }
    path = tmp_path / "authored.yaml"
    text = yaml.safe_dump(document, sort_keys=False)
    path.write_text(text)
    model = read_model(path)
    assert write_model(model) == text
    assert model_shape(model, "none") == model_shape(build_model(document), "none")


def test_native_writer_keeps_printable_unicode_and_round_trips_escapes(tmp_path: Path) -> None:
    values = ["Москва", "漢字", "café", "🌐", r"\U0001F310"]
    model = build_model({"network": {"nodes": {"n": {"attrs.text": values}}}})
    written = write_model(model)
    assert all(value in written for value in values[:3])
    assert "🌐" not in written and '"\\U0001F310"' in written
    path = tmp_path / "unicode.yaml"
    path.write_text(written, encoding="utf-8")
    reread = read_model(path)
    assert reread == model
    assert reread.nodes.column("attrs.text").decode([0]) == [tuple(values)]


def test_native_writer_long_key_and_quoted_wrap_bytes(tmp_path: Path) -> None:
    key = "a" * 125
    value = "x" * 72 + "\t " + "y" * 10
    model = build_model({"network": {"nodes": {"n": {"attrs": {key: "word", "note": value}}}}})
    written = write_model(model)
    assert written == (
        f"network:\n  nodes:\n    n:\n      attrs:\n        {key}: word\n"
        f'        note: "{"x" * 72}\\t\n          {"y" * 10}"\n'
    )
    path = tmp_path / "wrapped.yaml"
    path.write_text(written, encoding="utf-8")
    reread = read_model(path)
    assert reread == model
    assert reread.nodes.column("attrs.note").decode([0]) == [value]


def test_native_writer_keeps_number_spellings_as_text(tmp_path: Path) -> None:
    values = ["1e3", ".5E2", "+01", "+0o11", "", "n1e3"]
    model = build_model({"network": {"nodes": {"n": {"attrs": {"strings": values}}}}})
    written = write_model(model)
    assert written.splitlines()[-6:] == [
        "        - '1e3'",
        "        - '.5E2'",
        "        - '+01'",
        "        - '+0o11'",
        "        - ''",
        "        - n1e3",
    ]
    path = tmp_path / "strings.yaml"
    path.write_text(written)
    assert read_model(path).nodes.column("attrs.strings").decode([0]) == [tuple(values)]


def test_parameter_keeps_expansion_axes_on_round_trip(tmp_path: Path) -> None:
    expand = {"mode": "zip", "vars": [{"zone": ["west", "east"]}, {"aisle": ["high", "low"]}]}
    records: dict[str, object] = {
        "blueprints": {
            "B": {"nodes": {"rack": {}}, "params": {"rack.expand": expand}},
        },
        "network": {
            "nodes": {"core": {}, "site": {"blueprint": "B"}},
            "links": {"wire": {"ends": ["core", "site/rack[west][high]"], "capacity": 10}},
        },
    }
    model = build_model(records)
    path = tmp_path / "round-trip.yaml"
    path.write_text(write_model(model))
    reread = read_model(path)
    assert model == reread
    assert model_shape(model, "none") == model_shape(reread, "none")
    for source in (model, reread):
        assert source.links.identity(0) == "wire (core, site/rack[west][high])"
        assert list(source.nodes.addresses) == [
            "core",
            "site",
            "site/rack[east][low]",
            "site/rack[west][high]",
        ]


def test_unused_blueprint_expansion_is_checked_before_freezing() -> None:
    def blueprint(*sites: str) -> dict[str, object]:
        return {"blueprints": {"B": {"physical": {"p": {"expand": {"vars": [{"site": list(sites)}]}}}}}}

    for first, second in ((blueprint("east"), blueprint("west")), (blueprint("west"), blueprint("east"))):
        with pytest.raises(Refused) as error:
            compose_records(first, second)
        (refusal,) = error.value.refusals
        assert refusal.rule == "stated-twice"
        assert refusal.places == tuple(
            Place(source, key_path=("blueprints", "B", "physical", "p", "expand"))
            for source in ("<records#1>", "<records#2>")
        )

    first, second = blueprint("east", "west"), blueprint("west", "east")
    for a, b in ((first, second), (second, first)):
        with pytest.raises(Refused) as error:
            compose_records(a, b)
        (refusal,) = error.value.refusals
        assert refusal.rule == "missing-rule"
        assert refusal.places == tuple(
            Place(source, key_path=("blueprints", "B", "physical", "p", "expand"))
            for source in ("<records#1>", "<records#2>")
        )


@pytest.mark.parametrize("via", ("field", "parameter"))
def test_unused_blueprint_rejects_unequal_zip(via: str) -> None:
    expand = {"vars": [{"zone": ["east", "west"]}, {"aisle": ["high"]}], "mode": "zip"}
    body = {"expand": expand} if via == "field" else {"params": {"expand": expand}}
    with pytest.raises(Refused) as error:
        build_model({"blueprints": {"B": body}})
    (refusal,) = error.value.refusals
    assert refusal.rule == "invalid-expand"
    assert refusal.message == "zip columns must have equal lengths"


def test_wide_text_map_key_and_integer_value_round_trip(tmp_path: Path) -> None:
    key = 10**4500
    text = "1" + "0" * 4500
    model = build_model({"components": {"C": {"attrs.reach": {text: key}}}})
    path = tmp_path / "wide.yaml"
    path.write_text(write_model(model))
    written = path.read_text()
    assert f"? '{text}'" in written and f": {text}" in written
    reread = read_model(path)
    assert reread == model
    assert reread.components.column("attrs.reach").decode([0]) == [{text: key}]


@pytest.mark.parametrize("mode", ("zip", "cartesian"))
def test_duplicate_wide_coordinate_names_the_values(mode: str) -> None:
    key = 10**4500
    text = "1" + "0" * 4500
    with pytest.raises(Refused) as error:
        build_model({"physical": {"p": {"expand": {"mode": mode, "vars": [{"site": [key, key]}]}}}})
    (refusal,) = error.value.refusals
    assert refusal.rule == "duplicate-member"
    assert str(refusal.places[0]).endswith("/[0]")
    assert str(refusal.places[1]).endswith("/[1]")
    if mode == "zip":
        assert f"({text},)" in refusal.message
    else:
        assert refusal.elements == (text, text)


def test_wide_integer_in_invalid_key_and_type_messages() -> None:
    key = 10**4500
    text = "1" + "0" * 4500
    with pytest.raises(Refused) as invalid_key:
        build_model({key: 3})
    (key_refusal,) = invalid_key.value.refusals
    assert key_refusal.rule == "invalid-name"
    assert key_refusal.message.endswith(f"{text}. Quote the key")
    assert str(key_refusal.places[0]) == f"<records#1>/{text}"
    with pytest.raises(Refused) as invalid_type:
        build_model({"questions": {"q": {"type": {"number": key}}}})
    assert invalid_type.value.refusals[0].message.endswith(f"{{'number': {text}}}")


def test_missing_index_refusal_names_first_gap_without_inner_place() -> None:
    model = build_model({"physical": {"p": {"expand": {"vars": [{"site": [1, 2, 4, 5]}]}}}})
    with pytest.raises(Refused) as error:
        model.physical.rows(["p[1..5]"])
    (refusal,) = error.value.refusals
    assert refusal.elements == ("3",)
    assert refusal.message == "address: 'p[1..5]' names no record (coordinate 3 does not resolve)"
    assert refusal.places == (Place("<argument>"),)


def test_count_parameter_refusal_has_one_field_label() -> None:
    with pytest.raises(Refused) as error:
        build_model({"blueprints": {"B": {"params": {"count": 1.5}}}})
    assert error.value.refusals[0].message == "parameter count: a count that is not whole (1.5)"

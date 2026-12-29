"""An end of a wire has one name as a key, whichever way a record, a rule, a condition or a read spells it."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest

from netlab_model import (
    Absent,
    Index,
    Model,
    Refused,
    build_model,
    installed_equipment,
    load_model,
    save_model,
    view_digest,
)

_SPELLINGS = {"top": ("A/r", "/A/r"), "nested": ("r", "/S/r", "S/r")}


def _document(place: str = "top") -> dict[str, Any]:
    wire = {"ends": ["A/r", "B/r"] if place == "top" else ["r", "t"], "capacity": 4}
    nodes: dict[str, Any] = {"A": {"nodes": {"r": {}}}, "B": {"nodes": {"r": {}}}}
    network: dict[str, Any] = {"nodes": nodes}
    if place == "top":
        network["links"] = {"w": wire}
    else:
        # The root has nodes of the same names, and the wire ends at none of them.
        nodes |= {"S": {"nodes": {"r": {}, "t": {}}, "links": {"w": wire}}, "r": {}, "t": {}}
    return {
        "components": {"O": {"attrs": {"reach": 10}}, "P": {}},
        "physical": {"X": {}, "Y": {}, "f": {"ends": ["X", "Y"], "length": 1}},
        "network": network,
    }


def _wire(document: dict[str, Any]) -> dict[str, Any]:
    network = document["network"]
    return network["links"]["w"] if "links" in network else network["nodes"]["S"]["links"]["w"]


def _built(place: str, writer: str, end: str, field: str = "hardware", value: object = None) -> Model:
    return build_model(_stating(place, writer, end, field, value))


def _stating(
    place: str, writer: str, end: str, field: str = "hardware", value: object = None
) -> dict[str, Any]:
    document = _document(place)
    body = {end: {"component": "O"} if value is None else value}
    if writer == "record":
        _wire(document)[field] = body
        return document
    path = {f"{field}.{end}.component": "O"} if writer == "path" else {field: body}
    document["rules"] = [{"links": "w" if place == "top" else "S/w", "set": path}]
    return document


def _refusal(document: Mapping[str, object]) -> Any:
    with pytest.raises(Refused) as refused:
        build_model(document)
    (issue,) = refused.value.refusals
    return issue


# In the record of a wire of S, `S/r` is the node `S/S/r`, so only rules, conditions and reads can write it.
_WRITTEN = [
    (place, writer, end)
    for place, ends in _SPELLINGS.items()
    for writer in ("record", "map", "path")
    for end in ends
    if not (writer == "record" and end == "S/r")
]


@pytest.mark.parametrize(("place", "writer", "end"), _WRITTEN)
def test_a_condition_and_a_read_find_an_end_in_every_spelling(place: str, writer: str, end: str) -> None:
    stated = _stating(place, writer, end)
    model = build_model(stated)
    plain = build_model(_stating(place, "record", _SPELLINGS[place][0]))
    assert model.links.column("hardware").value_at(0) == plain.links.column("hardware").value_at(0)
    assert view_digest(model) == view_digest(plain)
    assert [(item.component, item.node) for item in installed_equipment(model)] == [
        (item.component, item.node) for item in installed_equipment(plain)
    ]
    link = "w" if place == "top" else "S/w"
    for spelling in _SPELLINGS[place]:
        name = f"hardware.{spelling}.component"
        assert model.links.column(name).decode([0]) == ["O"]
        assert model.links.effective(name).value.decode([0]) == ["O"]
        assert model.links.value(name, 0) == "O"
        for condition in ({name: "O"}, {f"{name}.attrs.reach": 10}):
            # The rule that reads stands before the rule that writes.
            seeker = {"links": link, "match": condition, "set": {"attrs.found": True}}
            asked = build_model({**stated, "rules": [seeker, *stated.get("rules", ())]})
            assert asked.links.column("attrs.found").decode([0]) == [True]


@pytest.mark.parametrize("second", ["map", "path"])
@pytest.mark.parametrize(("place", "writer", "end"), _WRITTEN)
def test_two_statements_of_one_end_agree_or_name_both_places(
    place: str, writer: str, end: str, second: str
) -> None:
    for other in _SPELLINGS[place]:
        document = _stating(place, writer, end)
        rules = document.setdefault("rules", [])
        path: dict[str, object] = (
            {f"hardware.{other}.component": "O"}
            if second == "path"
            else {"hardware": {other: {"component": "O"}}}
        )
        rules.append({"links": "w" if place == "top" else "S/w", "set": path})
        assert build_model(document).links.column("hardware").value_at(0) == {
            _SPELLINGS[place][0]: {"component": "O"}
        }
        rules[-1] = cast(dict[str, Any], _replaced(rules[-1], "O", "P"))
        issue = _refusal(document)
        assert issue.rule == "stated-twice"
        assert "conflicting statements for hardware" in issue.message
        assert len(issue.places) == 2


def _replaced(value: object, old: str, new: str) -> object:
    if isinstance(value, dict):
        return {key: _replaced(item, old, new) for key, item in cast(dict[str, object], value).items()}
    return new if value == old else value


@pytest.mark.parametrize("field", ["hardware", "capacity", "metric", "delay"])
@pytest.mark.parametrize("writer", ["record", "map"])
@pytest.mark.parametrize("place", ["top", "nested"])
def test_two_spellings_in_one_map_are_one_key(place: str, writer: str, field: str) -> None:
    first, second = _SPELLINGS[place][:2]
    far, value, other = (
        ("B/r" if place == "top" else "t"),
        *(({"component": "O"}, {"component": "P"}) if field == "hardware" else (2, 3)),
    )
    document = _stating(place, writer, first, field, value)
    if field == "capacity" and writer == "map":
        del _wire(document)["capacity"]
    body = _wire(document)[field] if writer == "record" else document["rules"][0]["set"][field]
    body |= {second: deepcopy(value), far: deepcopy(value)}
    links = build_model(document).links
    if field == "hardware":
        assert links.column(field).value_at(0) == {first: value, far: value}
    else:
        ends = (first, far) if place == "top" else ("S/r", "S/t")
        assert links.effective(field).value.value_at(0) == dict.fromkeys(ends, value)
    body[second] = other
    issue = _refusal(document)
    leaf = ("component",) if field == "hardware" else ()
    assert issue.rule == "stated-twice"
    assert {site.key_path[len(site.key_path) - 1 - len(leaf)] for site in issue.places} == {first, second}


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
@pytest.mark.parametrize("place", ["top", "nested"])
def test_a_value_by_direction_restated_in_another_spelling_agrees(place: str, field: str) -> None:
    ends = (
        (("A/r", "B/r"), ("/A/r", "/B/r"))
        if place == "top"
        else (("r", "t"), ("/S/r", "/S/t"), ("S/r", "S/t"))
    )
    link = "w" if place == "top" else "S/w"
    document = _document(place)
    if field == "capacity":
        del _wire(document)["capacity"]
    rooted = ("A/r", "B/r") if place == "top" else ("S/r", "S/t")
    digests: set[str] = set()
    for near, far in ends:
        document["rules"] = [{"links": link, "set": {field: {a: 2, b: 3}}} for a, b in (ends[0], (near, far))]
        model = build_model(document)
        digests.add(view_digest(model))
        # The table keeps the first statement as it was written.
        assert model.links.column(field).value_at(0) == dict(zip(ends[0], (2, 3), strict=True))
        assert model.links.effective(field).value.value_at(0) == dict(zip(rooted, (2, 3), strict=True))
        for spelled, _ in ends:
            name = f"{field}.{spelled}"
            assert (
                model.links.column(name).decode([0]) == model.links.effective(name).value.decode([0]) == [2]
            )
            assert model.links.value(name, 0) == 2
    assert len(digests) == 1


def test_a_key_is_read_from_the_node_that_holds_each_wire() -> None:
    document: dict[str, Any] = {
        "components": {"O": {}, "P": {}},
        "network": {
            "nodes": {
                "S": {
                    "count": 2,
                    "nodes": {"r": {}, "t": {}, "S": {"nodes": {"r": {}}}},
                    "links": {
                        "w": {"ends": ["r", "t"], "capacity": 1},
                        "deep": {"ends": ["S/r", "t"], "capacity": 1},
                        "bundle": {"ends": ["r", "t"], "links": {"m": {"ends": ["r", "t"], "capacity": 1}}},
                    },
                }
            }
        },
        "rules": [
            {"links": "S[1]/w", "set": {"hardware./S[1]/r.component": "O"}},
            {"links": "S[2]/w", "set": {"hardware.r.component": "P"}},
            {"links": "S/deep", "set": {"hardware.S/r.component": "O"}},
            {"links": "S/bundle/m", "set": {"hardware./S/r.component": "O"}},
        ],
    }
    model = build_model(document)
    links = model.links
    held = {
        links.addresses[row]: value
        for row, value in enumerate(links.column("hardware").decode(range(len(links))))
    }
    near = {"r": {"component": "O"}}
    assert held == {
        "S[1]/w": near,
        "S[2]/w": {"r": {"component": "P"}},
        **{f"S[{i}]/deep": {"S/r": {"component": "O"}} for i in (1, 2)},
        **{f"S[{i}]/bundle": Absent() for i in (1, 2)},
        **{f"S[{i}]/bundle/m": near for i in (1, 2)},
    }

    def found(name: str) -> set[str]:
        column = links.column(name)
        rows = [row for row, value in enumerate(column.decode(range(len(links)))) if value != Absent()]
        effective = links.effective(name)
        assert effective.value.decode(rows) == column.decode(rows)
        for row in rows:
            (place,) = effective.places.pool[int(effective.places.places[row])]
            assert model.place(place).key_path[0] == "rules"
            assert links.value(name, row) == column.value_at(row)
        return {links.addresses[row] for row in rows}

    assert found("hardware./S[1]/r.component") == {"S[1]/w", "S[1]/bundle/m"}
    assert found("hardware./S/r.component") == {"S[1]/w", "S[2]/w", "S[1]/bundle/m", "S[2]/bundle/m"}
    assert found("hardware.r.component") == found("hardware./S/r.component")
    # From the record of `deep` this is `S/S/r`, and for `w` it is an address from the root.
    assert found("hardware.S/r.component") == found("hardware.r.component") | {"S[1]/deep", "S[2]/deep"}
    assert found("hardware./r.component") == found("hardware.Q.component") == set()


def test_a_record_may_state_one_member_of_its_family() -> None:
    wire: dict[str, Any] = {"ends": ["r", "t"], "capacity": 1, "hardware": {"/S[1]/r": {"component": "O"}}}
    document: dict[str, Any] = {
        "components": {"O": {}},
        "network": {"nodes": {"S": {"count": 2, "nodes": {"r": {}, "t": {}}, "links": {"w": wire}}}},
    }
    (item,) = installed_equipment(model := build_model(document))
    assert model.nodes.addresses[item.node] == "S[1]/r"
    wire["hardware"] = {"/S[3]/r": {"component": "O"}}
    issue = _refusal_of_equipment(document)
    assert issue.rule == "not-its-end" and issue.elements == ("/S[3]/r",)


def _refusal_of_equipment(document: Mapping[str, object]) -> Any:
    with pytest.raises(Refused) as refused:
        installed_equipment(build_model(document))
    return refused.value.refusals[0]


def test_a_saved_model_keeps_the_spelling(tmp_path: Path) -> None:
    model = _built("nested", "path", "/S/r")
    save_model(model, tmp_path / "model.stored")
    loaded = load_model(tmp_path / "model.stored")
    for name in ("hardware.r.component", "hardware./S/r.component", "hardware.S/r.component"):
        assert loaded.links.column(name).decode([0]) == ["O"]


def test_a_carrier_is_read_in_either_spelling() -> None:
    for written in ("f", "/f"):
        document = _document()
        document["network"]["nodes"]["A"]["location"] = "X"
        document["network"]["nodes"]["B"]["location"] = "Y"
        document["rules"] = [{"links": "w", "set": {f"via.{written}": 2}}]
        links = build_model(document).links
        assert links.column("via.f").decode([0]) == links.column("via./f").decode([0]) == [2]
        assert links.value("via./f", 0) == 2


def test_an_address_outside_the_wire_is_refused_as_it_is_written() -> None:
    issue = _refusal(_stating("nested", "map", "/A/r"))
    assert (issue.rule, issue.elements) == ("not-its-end", ("/A/r",))
    assert issue.places[0].key_path == ("rules", Index(0), "set", "hardware", "/A/r")


def _two_pods() -> dict[str, Any]:
    wire: dict[str, Any] = {"ends": ["r", "t"], "capacity": 1}
    pods: dict[str, Any] = {
        name: {"nodes": {"r": {}, "t": {}}, "links": {"w": deepcopy(wire)}} for name in ("A", "S")
    }
    return {"components": {"O": {}}, "network": {"nodes": pods}}


def test_one_rule_names_the_ends_of_wires_in_several_nodes() -> None:
    document = _two_pods()
    hardware = {"S/r": {"component": "O"}, "/A/r": {"component": "O"}}
    metric = {"S/r": 1, "/S/t": 2, "/A/r": 3, "A/t": 4}
    document["rules"] = [{"links": "**/w", "set": {"hardware": hardware, "metric": metric}}]
    model = build_model(document)
    assert [model.nodes.addresses[item.node] for item in installed_equipment(model)] == ["A/r", "S/r"]
    assert model.links.effective("metric").value.decode([0, 1]) == [
        {"A/r": 3, "A/t": 4},
        {"S/r": 1, "S/t": 2},
    ]
    assert model.links.column("metric.r").decode([0, 1]) == [3, 1]
    for field, key in (("hardware", "/S/x"), ("metric", "/S/x")):
        broken = deepcopy(document)
        broken["rules"][0]["set"][field][key] = hardware["S/r"] if field == "hardware" else 5
        issue = _refusal(broken)
        assert issue.rule == "not-its-end" and key in issue.elements
        assert issue.places[0].key_path[-1] == key


def test_each_key_that_expand_writes_has_to_be_an_end() -> None:
    document = _two_pods()
    rule = {"links": "S/w", "set": {"hardware": {"$k/r": {"component": "O"}}}}
    document["rules"] = [{**rule, "expand": {"vars": [{"k": ["S", "Z"]}]}}]
    issue = _refusal(document)
    assert (issue.rule, issue.elements) == ("not-its-end", ("Z/r",))


@pytest.mark.parametrize("values", [(1, 1), (1, 2)])
def test_a_family_and_its_member_are_two_keys(values: tuple[int, int]) -> None:
    metric = dict(zip(("leaf", "leaf[1]"), values, strict=True)) | {"spine": 1}
    link = {"ends": ["leaf", "spine"], "capacity": 1, "metric": metric}
    issue = _refusal({"network": {"nodes": {"leaf": {"count": 1}, "spine": {}}, "links": {"up": link}}})
    assert issue.rule == "stated-twice" and len(issue.places) == 1


def test_a_path_that_expand_writes_can_name_the_ends_of_wires_in_several_nodes() -> None:
    document = _two_pods()
    rule = {"links": "**/w", "set": {"hardware./$k/r.component": "O"}}
    document["rules"] = [{**rule, "expand": {"vars": [{"k": ["S", "A"]}]}}]
    model = build_model(document)
    assert [model.nodes.addresses[item.node] for item in installed_equipment(model)] == ["A/r", "S/r"]


def test_an_end_from_the_record_comes_before_one_from_the_root() -> None:
    pod: dict[str, Any] = {
        "nodes": {"r": {}, "S": {"nodes": {"r": {}}}},
        "links": {"w": {"ends": ["S/r", "r"], "capacity": 1}},
    }
    document: dict[str, Any] = {"components": {"O": {}}, "network": {"nodes": {"S": pod}}}
    for key, end in (("S/r", "S/S/r"), ("/S/r", "S/r"), ("r", "S/r")):
        document["rules"] = [{"links": "S/w", "set": {f"hardware.{key}.component": "O"}}]
        model = build_model(document)
        assert [model.nodes.addresses[item.node] for item in installed_equipment(model)] == [end]
        assert model.links.column(f"hardware.{key}.component").decode([0]) == ["O"]


@pytest.mark.parametrize("kind", ["domains", "failures"])
@pytest.mark.parametrize("read", _SPELLINGS["top"])
@pytest.mark.parametrize("writer", ["record", "map", "path"])
@pytest.mark.parametrize("end", _SPELLINGS["top"])
def test_a_selection_finds_an_end_in_every_spelling(kind: str, read: str, writer: str, end: str) -> None:
    selection = {"links": "**", "match": {f"hardware.{read}.component": "O"}}
    document = _stating("top", writer, end) | {kind: {"it": {"links": selection}}}
    assert build_model(document).links.addresses[:] == ("w",)
    document[kind]["it"]["links"]["match"] = {f"hardware.{read}.component": "P"}
    assert _refusal(document).rule == "selection-finds-nothing"


@pytest.mark.parametrize("read", _SPELLINGS["top"])
@pytest.mark.parametrize("end", _SPELLINGS["top"])
def test_a_missing_component_is_refused_before_a_condition_reads_it(read: str, end: str) -> None:
    document = _stating("top", "record", end, value={"component": "Missing"})
    document["rules"] = [
        {"links": "w", "match": {f"hardware.{read}.component": "O"}, "set": {"attrs.found": True}}
    ]
    assert _refusal(document).rule == "name-does-not-resolve"


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
@pytest.mark.parametrize("holder", ["record", "rule"])
@pytest.mark.parametrize(
    "keys", [("/S/r", "r"), ("r", "/S/r"), ("S/r", "/S/r"), ("/S/r", "S/r"), ("r", "S/r")]
)
@pytest.mark.parametrize("values", [(99, 2), (2, 99)])
def test_a_map_that_contradicts_itself_does_not_agree_with_another(
    field: str, holder: str, keys: tuple[str, str], values: tuple[int, int]
) -> None:
    document = _document("nested")
    if field == "capacity":
        del _wire(document)["capacity"]
    held = {"r": 2, "t": 3}
    if holder == "record":
        _wire(document)[field] = held
    else:
        document["rules"] = [{"links": "S/w", "set": {field: held}}]
    rules = document.setdefault("rules", [])
    contradicting = dict(zip(keys, values, strict=True)) | {"t": 3}
    rules.append({"links": "S/w", "set": {field: contradicting}})
    issue = _refusal(document)
    assert (issue.rule, issue.elements) == ("stated-twice", ("S/r",))
    assert field in issue.message
    assert {site.key_path[-1] for site in issue.places} == set(keys)
    assert all(site.key_path[:2] == ("rules", Index(len(rules) - 1)) for site in issue.places)


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
def test_the_name_of_a_family_from_the_root_is_the_same_end_in_each_member(field: str) -> None:
    wire: dict[str, Any] = {"ends": ["r", "t"], "capacity": 1}
    pod: dict[str, Any] = {"count": 2, "nodes": {"r": {}, "t": {}}, "links": {"w": wire}}
    document: dict[str, Any] = {"network": {"nodes": {"S": pod}}}
    for keys in (("r", "/S/r"), ("/S/r", "r")):
        wire[field] = dict.fromkeys(keys, 2) | {"t": 3}
        effective = build_model(document).links.effective(field).value
        assert effective.decode([0, 1]) == [{f"S[{i}]/r": 2, f"S[{i}]/t": 3} for i in (1, 2)]
        wire[field] = dict(zip(keys, (2, 99), strict=True)) | {"t": 3}
        with pytest.raises(Refused) as refused:
            build_model(document)
        for issue in refused.value.refusals:
            assert issue.rule == "stated-twice"
            assert {site.key_path[-1] for site in issue.places} == set(keys)


@pytest.mark.parametrize("field", ["capacity", "metric", "delay"])
def test_a_rule_does_not_agree_with_a_record_that_contradicts_itself(field: str) -> None:
    document = _document("nested")
    document["rules"] = [{"links": "S/w", "set": {field: {"/S/r": 2, "t": 3}}}]
    _wire(document).pop("capacity" if field == "capacity" else "", None)
    issues: set[tuple[object, ...]] = set()
    for keys in (("r", "/S/r"), ("/S/r", "r")):
        for values in ((2, 99), (99, 2)):
            _wire(document)[field] = dict(zip(keys, values, strict=True)) | {"t": 3}
            issue = _refusal(document)
            issues.add((issue.rule, *issue.places))
    ((rule, *places),) = issues
    assert rule == "stated-twice" and len(places) == 2


def _named(model: Model, link: str, keys: tuple[str, ...]) -> list[dict[str, list[str]]]:
    links = model.links
    return [
        {key: model.nodes.address(links.end_rows(row, key)) for key in keys}
        for row in links.rows(link).tolist()
    ]


def test_a_written_address_is_asked_for_the_end_that_it_names() -> None:
    leaves: dict[str, Any] = {"L": {}, "S": {}}
    held = {"ends": ["L", "S"], "links": {"f": {"ends": ["/X/L", "S"], "capacity": 1}}}
    wires: dict[str, Any] = {"bundle": held, "f": {"ends": ["L", "X/L"], "capacity": 1}}
    site = {"nodes": leaves | {"X": {"nodes": leaves}}, "links": wires}
    model = build_model({"network": {"nodes": {"X": site, "L": {}}}})
    # The record starts at its holder, so `X/L` is the node inside the holder and not the holder's own `L`.
    assert _named(model, "X/f", ("L", "/X/L", "X/L", "/X/X/L", "**")) == [
        {
            "L": ["X/L"],
            "/X/L": ["X/L"],
            "X/L": ["X/X/L"],
            "/X/X/L": ["X/X/L"],
            "**": ["X/L", "X/X/L"],
        }
    ]
    assert _named(model, "X/f", ("/L", "S", "X/X/L", "nope")) == [
        {"/L": [], "S": [], "X/X/L": [], "nope": []}
    ]
    # A link inside a link is read from the node that holds both.
    assert _named(model, "X/bundle/f", ("L", "/X/L", "X/L", "S")) == [
        {"L": ["X/L"], "/X/L": ["X/L"], "X/L": [], "S": ["X/S"]}
    ]


def test_each_link_of_a_record_has_its_own_end_for_a_written_address(tmp_path: Path) -> None:
    wire = {
        "expand": {"vars": [{"k": [1, 2]}]},
        "ends": ["a[$k]", "b[$k]"],
        "capacity": 1,
        "hardware": {"a[$k]": {"component": "O"}},
    }
    network = {"nodes": {"a": {"count": 2}, "b": {"count": 2}}, "links": {"w": wire}}
    built = build_model({"components": {"O": {}}, "network": network})
    save_model(built, tmp_path / "model.stored")
    for model in (built, load_model(tmp_path / "model.stored")):
        assert _named(model, "w[2]", ("a[$k]", "a", "a[2]", "a[1]", "b")) == [
            {"a[$k]": ["a[2]"], "a": ["a[2]"], "a[2]": ["a[2]"], "a[1]": [], "b": ["b[2]"]}
        ]


def test_an_end_is_asked_with_an_address_and_a_row() -> None:
    assert _named(build_model(_document("nested")), "S/w", ("S/r", "*")) == [{"S/r": [], "*": ["S/r", "S/t"]}]
    links = build_model(_document()).links
    for key, rule in (("a b", "type"), ("", "type"), ("A/r[$k]", "unbound-variable")):
        with pytest.raises(Refused) as refused:
            links.end_rows(0, key)
        assert [issue.rule for issue in refused.value.refusals] == [rule]
    with pytest.raises(ValueError, match="end_rows: position 0 holds row 1; the table has 1 rows"):
        links.end_rows(1, "A/r")


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("field", ["hardware", "capacity", "metric", "delay"])
@pytest.mark.parametrize("rooted", [False, True])
def test_a_variable_is_known_in_a_key_of_hardware_however_it_is_written(
    held: bool, field: str, rooted: bool, tmp_path: Path
) -> None:
    root = "/X/" if held else "/"
    keys = [f"{root}{end}" if rooted else end for end in ("a[$k]", "b[$k]")]
    optics = {keys[0]: {"component": "O"}}
    wire: dict[str, Any] = {"expand": {"vars": [{"k": [1, 2]}]}, "ends": ["a[$k]", "b[$k]"], "capacity": 1}
    wire[field] = optics if field == "hardware" else dict(zip(keys, (2, 3), strict=True))
    site = {"nodes": {"a": {"count": 2}, "b": {"count": 2}}, "links": {"w": wire}}
    network = {"nodes": {"X": site}} if held else site
    built = build_model({"components": {"O": {}}, "network": network})
    save_model(built, tmp_path / "model.stored")
    prefix = root[1:]
    for model in (built, load_model(tmp_path / "model.stored")):
        for member in (1, 2):
            for key in ("a[$k]", f"{root}a[$k]"):
                if field == "hardware":
                    assert _named(model, f"{prefix}w[{member}]", (key,)) == [{key: [f"{prefix}a[{member}]"]}]
                    continue
                with pytest.raises(Refused, match="Fill in the variables"):
                    _named(model, f"{prefix}w[{member}]", (key,))


@pytest.mark.parametrize("field", ["hardware", "capacity", "metric", "delay"])
def test_a_key_of_a_record_names_an_end_only_on_the_links_where_the_model_uses_it(field: str) -> None:
    wire: dict[str, Any] = {"expand": {"vars": [{"k": [1, 2]}]}, "ends": ["L[1]", "X/L[$k]"], "capacity": 1}
    amounts = {"L[1]": 2, "X/L[1]": 3, "X/L[2]": 4}
    wire[field] = {"X/L[1]": {"component": "O"}} if field == "hardware" else amounts
    nodes: dict[str, Any] = {"L": {"count": 2}, "X": {"nodes": {"L": {"count": 2}}}}
    site = {"nodes": nodes, "links": {"w": wire}}
    model = build_model({"components": {"O": {}}, "network": {"nodes": {"X": site}}})
    # The second link ends at `X/L[1]` as seen from the root, which is another node than the key names.
    assert _named(model, "X/w[1]", ("X/L[1]",)) == [{"X/L[1]": ["X/X/L[1]"]}]
    assert _named(model, "X/w[2]", ("X/L[1]", "/X/L[1]")) == [{"X/L[1]": [], "/X/L[1]": ["X/L[1]"]}]

"""Independent schema properties exercised through written model declarations."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from _composition_inputs import compose_records

from netlab_model import (
    Answer,
    Cases,
    Index,
    Refused,
    Stated,
    Table,
    Units,
    ask,
    build_model,
    read_model,
    write_model,
)

_DATA = Path(__file__).parent / "data"
_SCHEMA = cast(dict[str, Any], yaml.safe_load((_DATA / "FIELDS.yaml").read_text()))
_RUNTIME = Path(__file__).parents[1] / "src" / "netlab_model" / "FIELDS.json"
Cells = dict[str, Any]
Address = tuple[str | int, ...]
SchemaSignatures = frozenset[tuple[str | None, str | None]]
NamePosition = tuple[tuple[str, ...], object, bool]


def _expand(p: Cells) -> Cells:
    return {**_expand(_SCHEMA["types"][p["use"]]), **p} if "use" in p else p


@dataclass(frozen=True)
class Position:
    section: str
    path: Address
    cells: Cells

    @property
    def id(self) -> str:
        return self.section + "/" + "/".join(map(str, self.path))


def _fields() -> Iterator[Position]:
    def visit(section: str, path: Address, raw: Cells) -> Iterator[Position]:
        p = _expand(raw)
        yield Position(section, path, p)
        if p.get("con") == "Record":
            for name, child in cast(dict[str, Cells], p.get("fields", {})).items():
                yield from visit(section, (*path, name), child)
        elif p.get("con") == "Seq":
            yield from visit(section, (*path, 0), p["item"])
        elif p.get("con") == "OneOf":
            for alt in cast(list[Cells], p["alternatives"]):
                if alt["shape"] != "map_by_end":
                    yield from visit(section, path, alt["type"])

    for row in cast(dict[str, Cells], _SCHEMA["kinds"]).values():
        fields = cast(dict[str, Cells], {**row.get("fields", {}), **row.get("refers", {})})
        for key, raw in fields.items():
            yield from visit(row["section"], (key,), raw)


def test_reference_reader_visits_every_name_position():
    from netlab_model._name_operands import name_operands, name_positions, name_targets
    from netlab_model._records import Entry, Place
    from netlab_model._schema import field

    def declared(
        raw: Cells, key: bool = False, seen: frozenset[tuple[str | None, str | None]] = frozenset()
    ) -> Iterator[tuple[tuple[str, ...], str | None, bool]]:
        spec = _expand(raw)
        if target := spec.get("target"):
            names = (target,) if isinstance(target, str) else cast(Sequence[str], target)
            yield tuple(name.split(".")[-1] for name in names), spec.get("scope"), key
            return
        signature = (spec.get("use"), spec.get("kind"))
        if signature != (None, None):
            if signature in seen:
                return
            seen = seen | {signature}
        match spec.get("con"):
            case "Seq":
                yield from declared(spec["item"], seen=seen)
            case "Map":
                yield from declared(spec["key"], key=True, seen=seen)
                yield from declared(spec["value"], seen=seen)
            case "Record":
                record = _SCHEMA["kinds"].get(spec["kind"], spec) if "kind" in spec else spec
                for child in record.get("fields", {}).values():
                    yield from declared(child, seen=seen)
            case "OneOf":
                for choice in spec["alternatives"]:
                    yield from declared(choice["type"], key=key, seen=seen)
            case _:
                return

    place = Place("witness.yaml", 1, 1)
    for row in _SCHEMA["kinds"].values():
        kind = row["section"].rsplit(".", 1)[-1]
        for name, raw in (row.get("fields", {}) | row.get("refers", {})).items():
            actual: Counter[tuple[tuple[str, ...], str | None, bool]] = Counter()
            for position, key in name_positions(field(kind, name)):
                entry = Entry("witness", place)
                enclosing: Mapping[str, object] = position
                if key:
                    entry = Entry({"witness": Entry(1, place)}, place)
                    enclosing = {"con": "Map", "key": position, "value": {}}
                (use,) = name_operands(entry, enclosing)
                assert use.entry.value == "witness" and use.entry.place == place
                scope = use.position.get("scope")
                assert scope is None or isinstance(scope, str)
                actual[name_targets(use.position), scope, use.key] += 1
            assert actual == Counter(declared(raw)), (kind, name)


def test_reference_reader_visits_authored_forms_at_their_full_path():
    from netlab_model import Place
    from netlab_model._name_operands import name_operands, name_targets
    from netlab_model._records import KeyPath, producer_entry
    from netlab_model._schema import field

    def forms(
        raw: Cells, seen: frozenset[tuple[str | None, str | None]] = frozenset()
    ) -> Iterator[tuple[object, KeyPath, tuple[str, ...], bool]]:
        spec = _expand(raw)
        constructor = spec.get("con")
        if target := spec.get("target"):
            targets = (target,) if isinstance(target, str) else cast(Sequence[str], target)
            targets = tuple(name.rsplit(".", 1)[-1] for name in targets)
            yield "witness", (), targets, False
            if constructor in {"Ref", "Sel"}:
                yield ["witness"], (), targets, False
                for kind in targets:
                    section = "nodes" if kind == "any" else kind
                    yield {section: "witness"}, (), targets, False
                if targets == ("links",):
                    direction = {"link": "witness", "from": "a", "to": "b"}
                    yield direction, ("from",), ("nodes",), False
                    yield direction, ("to",), ("nodes",), False
            return
        signature = (spec.get("use"), spec.get("kind"))
        if signature != (None, None):
            if signature in seen:
                return
            seen = seen | {signature}
        if constructor == "Seq":
            for value, path, targets, key in forms(spec["item"], seen):
                yield [value], (Index(0), *path), targets, key
                if spec.get("singleton") and not isinstance(value, list):
                    yield value, path, targets, key
        elif constructor == "Map":
            item_key = _expand(spec["key"])
            if target := item_key.get("target"):
                assert isinstance(target, str)
                yield {"witness": {}}, ("witness",), (target.rsplit(".", 1)[-1],), True
            for value, path, targets, key in forms(spec["value"], seen):
                yield {"witness": value}, ("witness", *path), targets, key
        elif constructor == "Record":
            record = _SCHEMA["kinds"].get(spec.get("kind"), spec)
            for name, child in record.get("fields", {}).items():
                for value, path, targets, key in forms(child, seen):
                    yield {name: value}, (name, *path), targets, key
        elif constructor == "OneOf":
            for option in spec["alternatives"]:
                for value, path, targets, key in forms(option["type"], seen):
                    shape = option["shape"]
                    if shape == "string" and not isinstance(value, str):
                        continue
                    if shape == "map_selector":
                        if not isinstance(value, dict):
                            continue
                        value = {**cast(dict[str, object], value), "match": {"attrs.mark": {"exists": True}}}
                    if shape == "map_table":
                        assert isinstance(value, dict)
                        value = {"table": "witness", **cast(dict[str, object], value)}
                    yield value, path, targets, key

    for row in _SCHEMA["kinds"].values():
        kind = row["section"].rsplit(".", 1)[-1]
        for name, raw in (row.get("fields", {}) | row.get("refers", {})).items():
            spec = field(kind, name)
            for value, path, targets, key in forms(raw):
                entry = producer_entry(value, Place("witness"), [])
                actual = {
                    (use.entry.place.key_path, name_targets(use.position), use.key)
                    for use in name_operands(entry, spec)
                }
                assert (path, targets, key) in actual, (kind, name, value, path, targets, key, actual)


def test_reference_reader_uses_the_selected_section_for_written_match_forms():
    from netlab_model import Index, Place
    from netlab_model._grammar import KINDS
    from netlab_model._name_operands import name_operands, name_targets, selection_name_operands
    from netlab_model._records import producer_entry

    for row in _SCHEMA["kinds"].values():
        kind = row["section"].rsplit(".", 1)[-1]
        if kind not in KINDS:
            continue
        fields = row.get("fields", {}) | row.get("refers", {}) | row.get("derived", {})
        for field_name, raw in fields.items():
            spec = _expand(raw)
            if (
                spec.get("con") not in {"Ref", "Sel"}
                or not isinstance(target := spec.get("target"), str)
                or spec.get("distinct")
                or field_name in {"address", "holder"}
            ):
                continue
            expected_kind = target.rsplit(".", 1)[-1]
            conditions = (
                ({field_name: "a"}, (field_name,)),
                ({field_name: {"not": "a"}}, (field_name, "not")),
                ([{field_name: ["a", "b"]}], (Index(0), field_name, Index(1))),
            )
            for match, path in conditions:
                body = {kind: "**", "match": match}
                selector = producer_entry(body, Place("witness"), [])
                rule = producer_entry({**body, "set": {"attrs.mark": True}}, Place("witness"), [])
                for operands in (
                    name_operands(selector, {"con": "Sel", "target": kind}),
                    selection_name_operands(rule, ("any",)),
                ):
                    actual = {(use.entry.place.key_path, name_targets(use.position)) for use in operands}
                    assert (("match", *path), (expected_kind,)) in actual, (kind, field_name, match, actual)


def _insert(record: dict[str, Any], path: Address, value: object) -> None:
    for step in reversed(path[1:]):
        value = {step: value} if isinstance(step, str) else [value]
    root = path[0]
    assert isinstance(root, str)
    record[root] = value


def _base(section: str) -> tuple[dict[str, Any], dict[str, Any]]:
    nodes: dict[str, Any] = {"a": {}, "b": {}}
    doc: dict[str, Any] = {"network": {"nodes": nodes}, "physical": {"p": {}}}
    record: dict[str, Any]
    if section == "network.nodes":
        record = {}
        nodes["w"] = record
    elif section == "network.links":
        record = {"ends": ["a", "b"], "capacity": 10}
        doc["network"]["links"] = {"w": record}
    elif section == "demands":
        record = {"source": "a", "destination": "b", "rate": 1}
        doc[section] = {"w": record}
    elif section == "questions":
        record = {"type": "placement"}
        doc[section] = {"w": record}
    else:
        record = {}
        doc.setdefault(section, {})["w"] = record
    return doc, record


def _typed_equal(actual: object, expected: object, at: tuple[str, ...] = ()) -> None:
    assert type(actual) is type(expected), (".".join(at), actual, expected)
    if isinstance(actual, dict):
        left = cast(Cells, actual)
        right = cast(Cells, expected)
        assert left.keys() == right.keys(), (".".join(at), left.keys() ^ right.keys())
        for key in left:
            _typed_equal(left[key], right[key], (*at, key))
    elif isinstance(actual, list):
        left_list = cast(list[object], actual)
        right_list = cast(list[object], expected)
        assert len(left_list) == len(right_list), ".".join(at)
        for i, (a, b) in enumerate(zip(left_list, right_list, strict=True)):
            _typed_equal(a, b, (*at, str(i)))
    else:
        assert actual == expected, (".".join(at), actual, expected)


def test_shipped_schema_matches_the_statement_table() -> None:
    _typed_equal(json.loads(_RUNTIME.read_bytes()), _SCHEMA)


# The kinds whose records are facts or questions a model holds.
# Rules, blueprints, vars and the plan are writing, not facts.
_STATED_KINDS = (
    "node",
    "link",
    "physical",
    "domain",
    "demand",
    "failure",
    "question",
    "component",
    "result",
    "units",
)
_UNWRITTEN_KEYS = ("default", "absent", "unwritten")


def _unwritten_positions() -> Iterator[tuple[str, Cells]]:
    def visit(at: str, position: Cells) -> Iterator[tuple[str, Cells]]:
        if position.get("read_as") == "refused":
            return
        yield at, position
        if position.get("con") == "Record":
            for name, child in cast(dict[str, Cells], position.get("fields", {})).items():
                yield from visit(f"{at}.{name}", child)

    for kind in _STATED_KINDS:
        row = cast(Cells, _SCHEMA["kinds"][kind])
        for name, position in cast(
            dict[str, Cells], {**row.get("fields", {}), **row.get("refers", {})}
        ).items():
            yield from visit(f"{kind}/{name}", position)
        for name, position in cast(dict[str, Cells], row.get("derived", {})).items():
            if "use" in position or "con" in position:
                yield f"{kind}/{name}", position


def test_every_field_says_what_its_unwritten_value_is() -> None:
    for at, position in _unwritten_positions():
        stated = [key for key in _UNWRITTEN_KEYS if key in position]
        assert len(stated) == 1, (at, stated)
        assert "unknown" not in position, at
        if "absent" in position:
            meaning = position["absent"]
            assert isinstance(meaning, str) and meaning.strip(), at
        state = position.get("unwritten")
        if isinstance(state, dict):
            rule = cast(Cells, state)
            assert set(rule) == {"derived", "else"}, at
            assert isinstance(rule["derived"], str) and rule["derived"].strip(), at
            assert rule["else"] in {"refused", "absent"}, at
        elif "unwritten" in position:
            assert state in {"refused"}, at


def test_public_types_describe_the_model_and_request() -> None:
    model = build_model(
        {
            "units": {"rate": "Mb/s"},
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {"w": {"ends": ["a", "b"], "capacity": 1}},
            },
            "questions": {"q": {"type": "max_flow", "source": "a", "destination": "b"}},
        }
    )
    assert isinstance(model.units, Units)
    assert isinstance(model.units.rate, Stated) and model.units.rate.value == "Mb/s"
    assert isinstance(ask(model, "q").studies[0].cases, Cases)
    assert not hasattr(Answer, "partial")
    for method in ("with_fields", "include_agreement", "statement_places", "pattern_rows"):
        assert not hasattr(Table, method)
    assert model.nodes.address(model.nodes.rows(["a"])) == ["a"]


_ROOT_REFERENCES = [
    p
    for p in _fields()
    if p.cells.get("con") == "Ref"
    and p.cells.get("scope") == "root"
    and (
        p.cells.get("read_as") == "kept"
        or (p.cells.get("read_as") == "resolved" and p.cells.get("population") == "component")
    )
    and p.section in {"network.nodes", "network.links", "routing.peers", "physical", "questions"}
]


@pytest.mark.parametrize("position", _ROOT_REFERENCES, ids=lambda p: p.id)
@pytest.mark.parametrize(("short", "full"), [("p", "/p"), ("x[2]", "/x[02]")])
def test_kept_root_position_agrees_on_parsed_steps(
    position: Position, short: str, full: str, tmp_path: Path
) -> None:
    left, a = _base(position.section)
    right, b = _base(position.section)
    if position.cells.get("population") == "component":
        for doc in (left, right):
            doc["components"] = {"p": {}, "x": {"count": 2}}
    if (position.section, position.path) == ("network.links", ("via",)):
        for doc in (left, right):
            doc["physical"] = {
                "P": {},
                "Q": {},
                "p": {"ends": ["P", "Q"]},
                "x": {"count": 2, "ends": ["P", "Q"]},
            }
            doc["network"]["nodes"] = {"a": {"location": "P"}, "b": {"location": "Q"}}
    if (position.section, position.path[0]) == ("questions", "campaigns"):
        campaign = {
            "select": {"nodes": "a"},
            "set": {"attrs.version": 2},
            "start": 0,
            "stages": [{"any": "100%", "via": ["work"]}],
        }
        for doc, record in ((left, a), (right, b)):
            doc["maintenance"] = {"work": {"duration": 1, "phases": [{"effect": "down"}]}}
            doc["campaigns"] = {"p": campaign, "x": {"count": 2, **campaign}}
            doc["domains"] = {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}}
            doc["demands"] = {"d": {"source": "a", "destination": "b", "rate": 1}}
            record.update(type="loss_over_time", demands="d", horizon=10)
    _insert(a, position.path, short)
    _insert(b, position.path, full)
    if position.section == "questions" and position.path[0] == "exclude":
        for record in (a, b):
            record.update(type="max_flow", source="a", destination="b")
            item = record["exclude"][0]
            if isinstance(item, dict):
                capture = cast(dict[str, Any], item)
                capture["links"] = "w"
                if "ends" in capture:
                    cast(list[str], capture["ends"]).append("b")
                if "to" in capture:
                    capture["from"] = "a"
    expected = build_model(left)
    assert expected == build_model(right)
    for first, second in ((left, right), (right, left)):
        model = compose_records(first, second)
        assert model == expected
        written = tmp_path / "written.yaml"
        written.write_text(write_model(model))
        assert read_model(written) == expected


def _scalar_position(p: Position) -> Position:
    if p.cells.get("con") == "OneOf":
        for arm in p.cells["alternatives"]:
            if arm["shape"] == "number":
                return replace(p, cells={**p.cells, **_expand(arm["type"])})
    return p


_SCALARS = [
    p
    for p in map(_scalar_position, _fields())
    if p.cells.get("con") == "Scalar"
    and p.cells.get("type") in {"flag", "number", "integer", "enum"}
    and (p.cells.get("column", {}).get("form") in {"column", "effective"} or p.cells.get("read_as") == "own")
    and len(p.path) == 1
    and p.section in {"network.nodes", "network.links", "physical", "domains", "demands", "questions"}
]


@pytest.mark.parametrize("position", _SCALARS, ids=lambda p: p.id)
@pytest.mark.parametrize("provider", ("written", "blueprint", "parameter"))
def test_receiving_position_governs_direct_and_supplied_values(position: Position, provider: str) -> None:
    doc, record = _base(position.section)
    (key,) = position.path
    assert isinstance(key, str)
    if position.section == "physical" and key == "delay":
        doc["physical"]["peer"] = {}
        record["ends"] = ["p", "peer"]
    scalar = position.cells["type"]
    if scalar == "enum":
        value = position.cells["allowed"][0]
    elif scalar == "flag":
        value = True
    else:
        value = max(1, position.cells.get("range", {}).get("min", 1))
    record.pop(key, None)
    if provider == "written":
        record[key] = value
        path = (*position.section.split("."), "w", key)
    else:
        record["blueprint"] = "B"
        if provider == "parameter":
            doc["blueprints"] = {"B": {"params": {key: value}}}
            path = ("blueprints", "B", "params", key)
        else:
            doc["blueprints"] = {"B": {key: value}}
            path = ("blueprints", "B", key)

    if position.cells.get("read_as") == "own":
        with pytest.raises(Refused) as error:
            build_model(doc)
        (refusal,) = error.value.refusals
        assert refusal.rule == position.cells["refusal"]
        assert [site.key_path for site in refusal.places] == [path]
        return
    model = build_model(doc)
    table = model.tables()[position.section.split(".")[-1]]
    column = table.column(position.cells["column"].get("name", key))
    assert column.decode(table.rows(["w"])) == [value]


_HOLDER_FIELDS = {
    ("network.links", ("ends", 0)),
    ("physical", ("ends", 0)),
    ("physical", ("segments", 0)),
    ("domains", ("domains",)),
    ("domains", ("routing", "prefer", 0)),
}
_HOLDER_POSITIONS = [p for p in _fields() if (p.section, p.path) in _HOLDER_FIELDS and p.cells.get("scope")]


@pytest.mark.parametrize("position", _HOLDER_POSITIONS, ids=lambda p: p.id)
def test_holder_scope_uses_the_local_names_with_a_root_decoy(position: Position) -> None:
    assert position.cells["scope"] == "holder"
    kind = position.section.split(".")[-1]
    field = position.path[0]
    if kind == "links":
        model = build_model(
            {
                "network": {
                    "nodes": {
                        "x": {},
                        "y": {},
                        "h": {
                            "count": 2,
                            "nodes": {"x": {}, "y": {}},
                            "links": {"w": {"ends": ["x", "y"], "capacity": 10}},
                        },
                    }
                }
            }
        )
        table = model.links
        rows = table.rows(["h/w"])
        assert table.column("end_a").decode(rows) == ["h[1]/x", "h[2]/x"]
        return
    if field == "ends":
        writer: dict[str, object] = {"ends": ["x", "y"]}
    else:
        writer = {}
        _insert(writer, position.path, "x")
    if kind == "physical" and field == "segments":
        model = build_model(
            {
                "physical": {
                    "P": {},
                    "Q": {},
                    "x": {"ends": ["P", "Q"]},
                    "h": {
                        "count": 2,
                        "ends": ["P", "Q"],
                        "physical": {"x": {"segments": ["/x"]}, "w": writer},
                    },
                }
            }
        )
    else:
        target: dict[str, object] = {"routing": {}} if kind == "domains" and field == "routing" else {}
        model = build_model(
            {kind: {"x": target, "y": {}, "h": {"count": 2, kind: {"x": target, "y": {}, "w": writer}}}}
        )
    table = model.tables()[kind]
    rows = table.rows(["h/w"])
    expected = ["h[1]/x", "h[2]/x"]
    if field == "ends":
        assert table.column("end_a").decode(rows) == expected
    elif field == "routing":
        assert table.column("routing.prefer").decode(rows) == [(name,) for name in expected]
    else:
        targets = [table.address(table.relation(str(field)).targets_at(int(row))) for row in rows]
        assert targets == [[name] for name in expected]


def _derived_positions() -> Iterator[Position]:
    for row in cast(dict[str, Cells], _SCHEMA["kinds"]).values():
        if row["section"] not in {"network.nodes", "network.links", "questions", "demands", "failures"}:
            continue
        columns = {**_SCHEMA["columns"]["common"], **row.get("derived", {})}
        for name, meta in cast(dict[str, Cells], columns).items():
            if name not in _SCHEMA["generic"]["fields"] and meta["form"] in {"column", "frozen", "effective"}:
                cells = _expand(row.get("fields", {}).get(name, {}))
                yield Position(row["section"], (name,), cells)
    for name in _SCHEMA["columns"]["link_members"]:
        yield Position("link_members", (name,), {})


@pytest.mark.parametrize("position", list(_derived_positions()), ids=lambda p: p.id)
def test_a_derived_column_name_cannot_be_written(position: Position) -> None:
    kind = position.section.split(".")[-1]
    doc, record = _base(position.section if kind != "link_members" else "network.links")
    if kind == "failures":
        record["nodes"] = "a"
    name = str(position.path[0])
    clean = build_model(doc).tables()[kind]
    assert clean.address(clean.rows(["w"])) == ["w"]
    record[name] = "spoof"
    with pytest.raises(Refused) as error:
        build_model(doc)
    (refusal,) = error.value.refusals
    expected = "rule-refused" if position.cells.get("read_as") == "refused" else "unknown-key"
    assert refusal.rule == expected
    assert [place.key_path for place in refusal.places] == [
        (*("network.links" if kind == "link_members" else position.section).split("."), "w", name)
    ]


@pytest.mark.parametrize("form", ("plain", "list", "wrapper"))
def test_shared_free_link_index_relates_the_ends(form: str) -> None:
    def end(family: str) -> object:
        address = f"{family}[$k]"
        if form == "list":
            return [address]
        if form == "wrapper":
            return {"nodes": address}
        return address

    wire: dict[str, object] = {"ends": [end("a"), end("b")], "capacity": 10}
    document = {"network": {"nodes": {"a": {"count": 2}, "b": {"count": 2}}, "links": {"l": wire}}}
    uncounted = build_model(document)
    assert [uncounted.links.identity(row) for row in range(len(uncounted.links))] == [
        "l (a[1], b[1])",
        "l (a[2], b[2])",
    ]
    wire["count"] = 2
    model = build_model(document)
    assert [model.links.identity(row) for row in range(len(model.links))] == [
        f"l[{member}] (a[{node}], b[{node}])" for member in (1, 2) for node in (1, 2)
    ]


def test_public_fields_report_written_rules_by_path() -> None:
    from netlab_model import fields

    catalog = {field.path: field for field in fields()}
    assert len(catalog) == len(fields())
    assert catalog["link.capacity"].unit == "rate"
    assert catalog["link.capacity"].default is None
    assert catalog["link.capacity"].derived == "a holder's: the sum of what it holds"
    assert catalog["link.metric"].default == 1
    assert catalog["link.metric"].derived is None
    assert catalog["question.horizon"].unit == "time"
    assert catalog["question.horizon"].question_types == ("loss_over_time",)
    assert catalog["question.type"].allowed == ("placement", "max_flow", "max_scale", "loss_over_time")
    assert {"node.forwards", "link.forwards", "rule.selector", "rule.count"}.isdisjoint(catalog)
    assert catalog["rule.nodes"].types == ("selection",)
    assert catalog["link.links"].types == ("map",)
    assert catalog["link.capacity.*"].unit == "rate"
    assert catalog["link.delay.*"].unit == "time"
    assert catalog["question.max_delay.[].limit"].unit == "time"
    assert catalog["question.max_delay.[].demands"].unit is None
    assert catalog["physical.delay_per_length"].unit == "time/length"
    assert catalog["demand.scale.values.[]"].unit == "ratio"
    assert catalog["demand.scale.start"].unit == "time"
    assert fields("question.max_loss_ratio.[].limit") == (catalog["question.max_loss_ratio.[].limit"],)
    assert fields("unknown") == ()

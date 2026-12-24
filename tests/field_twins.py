"""Generate public field properties from the independent schema fixture."""

from __future__ import annotations

import copy
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from netlab_model import (
    Absent,
    Index,
    Model,
    Refused,
    build_model,
    read_model,
    write_model,
)
from netlab_model._records import KeyPath

_SCHEMA = cast(dict[str, Any], yaml.safe_load((Path(__file__).parent / "data/FIELDS.yaml").read_text()))
_DATA = cast(dict[str, Any], _SCHEMA["kinds"])
Ref = dict[str, Any]


@dataclass(frozen=True)
class Slot:
    form: Literal["field", "item", "key", "value"]
    name: str
    parent: Ref


@dataclass(frozen=True)
class Position:
    kind: str
    path: tuple[Slot, ...]
    row: Ref
    source: str
    alternatives: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        path = "/".join(slot.name for slot in self.path)
        branch = "#" + "+".join(self.alternatives) if self.alternatives else ""
        return f"{self.kind}/{path}{branch}"


SECTION_WORDS = {"failures", "maintenance", "health"}


class FixtureHole(AssertionError):
    """A generated route could not provide a comparable public observation."""


def expand(row: Ref) -> Ref:
    return {**expand(_SCHEMA["types"][row["use"]]), **row} if "use" in row else row


def positions() -> Iterator[Position]:
    def descend(p: Position, stack: frozenset[str]) -> Iterator[Position]:
        yield p
        row, parent = p.row, p.source
        if use := row.get("use"):
            key = f"type:{use}"
            if key in stack:
                return
            stack |= {key}
        ctor = row.get("con")
        if ctor == "Record":
            fields = cast(dict[str, Ref], row.get("fields", {}))
            if target := row.get("kind"):
                if target != "selected" and target not in stack:
                    fields = {**_DATA[target].get("fields", {}), **fields}
                    stack |= {target}
            for key, value in fields.items():
                child = Position(
                    p.kind, (*p.path, Slot("field", key, row)), expand(value), parent, p.alternatives
                )
                yield from descend(child, stack)
        elif ctor == "Seq":
            yield from descend(
                Position(
                    p.kind, (*p.path, Slot("item", "[0]", row)), expand(row["item"]), parent, p.alternatives
                ),
                stack,
            )
        elif ctor == "Map":
            for role in ("key", "value"):
                child = Position(
                    p.kind,
                    (*p.path, Slot(role, "<" + role + ">", row)),
                    expand(row[role]),
                    parent,
                    p.alternatives,
                )
                yield from descend(child, stack)
        elif ctor == "OneOf":
            for branch in cast(list[Ref], row["alternatives"]):
                yield from descend(
                    Position(
                        p.kind, p.path, expand(branch["type"]), parent, (*p.alternatives, branch["shape"])
                    ),
                    stack,
                )
        elif ctor in {"Ref", "Sel"}:
            for key, value in cast(dict[str, Ref], row.get("options", {})).items():
                yield from descend(
                    Position(
                        p.kind, (*p.path, Slot("field", key, row)), expand(value), parent, p.alternatives
                    ),
                    stack,
                )
        elif ctor == "Free":
            yield Position(
                p.kind,
                (*p.path, Slot("field", "tag", row)),
                {"con": "Scalar", "type": "digest_value"},
                parent,
            )

    generic = cast(dict[str, Ref], _SCHEMA["generic"]["fields"])
    applies = _SCHEMA["generic"]["applies"]
    for kind, record in _DATA.items():
        if kind == "plan" and "candidate" not in _DATA:
            for name, row in generic.items():
                yield from descend(
                    Position("candidate", (Slot("field", name, {}),), expand(row), "member rule"), frozenset()
                )
        fields = {
            **cast(dict[str, Ref], record.get("fields", {})),
            **cast(dict[str, Ref], record.get("refers", {})),
        }
        if kind in applies or record.get("holds_like") == "instance":
            fields = {**generic, **fields}
        for name, raw in fields.items():
            yield from descend(Position(kind, (Slot("field", name, {}),), expand(raw), kind), frozenset())
        for name, target in cast(dict[str, str], record.get("holds", {})).items():
            row = {
                "con": "Map",
                "key": {"use": "Name"},
                "value": {"con": "Record", "kind": target},
            }
            yield from descend(
                Position(kind, (Slot("field", name, {}),), row, "holding"), frozenset({kind, target})
            )
    concrete = {raw.get("use") for record in _DATA.values() for raw in record.get("fields", {}).values()}
    for name, raw in cast(dict[str, Ref], _SCHEMA["types"]).items():
        if name not in concrete:
            # A named template is covered here as a fragment as well as at each occurrence.
            yield from descend(
                Position("type", (Slot("field", name, {}),), expand(raw), "named type"), frozenset()
            )


def _base() -> Ref:
    names: Ref = {"a": {}, "b": {}, "p": {}, "z": {}, "x": {"count": 3}, "q": {}}
    demands = {k: {**v, "source": "a", "destination": "b", "rate": 1} for k, v in names.items()}
    return {
        "network": {
            "nodes": {
                **copy.deepcopy(names),
                "a": {"attrs.group": "g", "time_to_failure": {"mean": 2}, "time_to_repair": {"mean": 2}},
                "b": {"attrs.group": "g"},
            },
            "links": {
                "p": {"ends": ["a", "b"], "capacity": 10},
                "z": {"ends": ["a", "b"], "capacity": 10},
                "x": {"count": 3, "ends": ["a", "b"], "capacity": 10},
            },
        },
        "physical": copy.deepcopy(names),
        "domains": {k: {**v, "transit": False} for k, v in names.items()},
        "demands": demands,
        "questions": {k: {"type": "placement", "demands": "a"} for k in names},
        "failures": {k: {**v, "nodes": "a"} for k, v in names.items()},
        "components": copy.deepcopy(names),
        "results": {k: {} for k in names},
        "blueprints": {"B": {}},
    }


def _record(kind: str, key: str = "") -> Ref:
    if kind == "link":
        return {name: value for name, value in {"ends": ["a", "b"], "capacity": 10}.items() if name != key}
    if kind == "demand":
        if key == "group_mode":
            return {
                "source": {"nodes": "a", "group_by": "attrs.group"},
                "destination": {"nodes": "b", "group_by": "attrs.group"},
                "rate": 1,
            }
        return {k: v for k, v in {"source": "a", "destination": "b", "rate": 1}.items() if k != key}
    if kind == "question":
        if key == "type":
            return {}
        role = next(role for role in _DATA[kind]["roles"] if role["role"] == "answering")
        question_type = next(
            (name for name, keys in role["fields_by_type"].items() if key in keys), "placement"
        )
        context: Ref = {"type": question_type}
        if question_type == "max_flow":
            context.update(source="a", destination="b")
        if key == "group_mode":
            context.update(
                source={"nodes": "a", "group_by": "attrs.group"},
                destination={"nodes": "b", "group_by": "attrs.group"},
            )
        if question_type in {"max_scale", "loss_over_time"}:
            context["demands"] = "a"
        if question_type == "loss_over_time":
            context["horizon"] = 10
        if key == "random_failures":
            context.update(iterations=1, seed=0)
        if key in {"iterations", "seed"}:
            context.update(failures="p", iterations=1, seed=0)
        return {name: value for name, value in context.items() if name != key}
    if kind == "failure" and key not in {"nodes", "links", "physical", "domains", "modes", "from"}:
        return {"nodes": "a"}
    if kind == "domain" and key == "max_unavailable":
        return {"nodes": "a", "links": "p", "domains": ["a"]}
    if kind == "peer" and key != "domains":
        return {"domains": ["a", "b"]}
    if kind == "physical" and key == "delay":
        return {"ends": ["a", "b"]}
    if kind == "physical" and key == "segments":
        return {}
    return {}


def sample(row: Ref, depth: int = 0, *, alternate: bool = False) -> Any:
    row = expand(row)
    if depth == 6:
        return {}
    con = row.get("con")
    if con in {"Ref", "Sel"}:
        if row.get("target") == "blueprints":
            return "B"
        return "z" if alternate else "p"
    if con == "Scalar":
        typ = row.get("type")
        if typ == "flag":
            return alternate
        if typ == "enum":
            values = cast(list[Any], row.get("allowed", ["p"]))
            return values[-1 if alternate else 0]
        if typ in {"number", "integer"}:
            bounds = row.get("range", {})
            lower = bounds.get("min", 1) + int(bounds.get("min_exclusive", False))
            upper = bounds.get("max", lower + 1)
            return upper if alternate else lower
        if typ == "sha256":
            return "sha256:" + "0" * 64
        return "z" if alternate else "p"
    if con == "Seq":
        n = cast(int, row.get("length", 1))
        return [sample(row["item"], depth + 1, alternate=bool(i % 2)) for i in range(n)]
    if con == "Map":
        key = sample(row["key"], depth + 1)
        if not isinstance(key, (str, int, float)):
            key = "p"
        return {key: sample(row["value"], depth + 1, alternate=alternate)}
    if con == "Record":
        children = cast(dict[str, Ref], row.get("fields", {}))
        if kind := row.get("kind"):
            return _record(kind)
        return {k: sample(v, depth + 1, alternate=alternate) for k, v in children.items()}
    if con == "OneOf":
        return sample(row["alternatives"][0]["type"], depth + 1, alternate=alternate)
    return {"leaf": 2 if alternate else 1}


def _key(slot: Slot) -> Any:
    row = slot.parent["key"]
    if row.get("target") == "network.nodes" and row.get("scope") == "holder":
        return "a"
    return sample(row)


def wrap(slots: tuple[Slot, ...], value: Any, companion: Any = None) -> Any:
    for slot in reversed(slots):
        if slot.form == "field":
            value = {slot.name: value}
            if slot.name == "domain" and slot.parent.get("use") == "TableModel":
                value["table"] = "p"
            if slot.parent.get("con") == "Record":
                peer = slot.parent.get("requires_sibling", {}).get(slot.name)
                value.update(
                    (name, sample(spec))
                    for name, spec in slot.parent.get("fields", {}).items()
                    if name != slot.name and (name == peer or expand(spec).get("required"))
                )
                if slot.parent.get("use") == "MaxUnavailable":
                    value.setdefault("nodes", 1)
                if slot.parent.get("use") in {"TimeToFailure", "TimeToRepair"}:
                    distribution = {"sigma": "lognormal", "shape": "weibull"}.get(slot.name)
                    if distribution is not None:
                        value["distribution"] = distribution
                    if slot.name not in {"mean", "rate"}:
                        value["mean"] = sample({"use": "PositiveTime"})
        elif slot.form == "item":
            tail = [sample(slot.parent["item"], alternate=True)] * (slot.parent.get("length", 1) - 1)
            if slot.parent.get("column", {}).get("name") == "modes":
                tail.append({"weight": 1, "failures": []})
            value = [value, *tail]
        elif slot.form == "key":
            value = {value: sample(slot.parent["value"]) if companion is None else companion}
        else:
            value = {_key(slot): value}
    return value


def _collection(doc: Ref, kind: str) -> tuple[Ref, tuple[str, ...]]:
    if kind == "candidate":
        return doc.setdefault("plan", {}).setdefault("candidates", {}), ("plan", "candidates")
    path = tuple(cast(str, _DATA[kind]["section"]).split("."))
    target = doc
    for step in path:
        target = target.setdefault(step, {})
    return target, path


def _counted_address(position: Position, address: str) -> Ref:
    value: object = address
    if "map_selector" in position.alternatives:
        target = position.row["target"]
        section = cast(str, target[0] if isinstance(target, list) else target)
        value = {section.split(".")[-1]: address}
    record = cast(Ref, wrap(position.path, value))
    if position.kind == "failure" and position.path[0].name == "from":
        record["links"] = address
    if position.path[0].name == "forwarding" and position.path[-1].name in {"igp_domain", "bgp_edge"}:
        carried = position.path[-1].name
        sibling = "bgp_edge" if carried == "igp_domain" else "igp_domain"
        record["forwarding"]["routing"] = "wcmp_controller"
        record["forwarding"][sibling] = {"nodes": "z"}
    return record


def document(
    p: Position,
    value: Any,
    *,
    provider: str = "written",
    holder: bool = False,
    companion: Any = None,
    stored: str = "gate",
) -> tuple[Ref, tuple[object, ...], str]:
    doc = _base()
    kind = p.kind
    first = p.path[0].name
    if provider in {"counted", "keyed"}:
        if kind == "failure" and first == "from":
            wires = doc["network"]["links"]
            wires["x"] = {"count": 3, "capacity": 10}
            for i in range(1, 4):
                wires[f"x[{i}]"] = {"ends": [f"x[{i}]", "b"]}
        if kind == "question" and first == "scale":
            doc["questions"]["x"] = {"count": 3, "type": "max_scale", "demands": "a"}
    if (
        provider in {"counted", "keyed"}
        and p.row.get("target") == "physical"
        and p.row.get("population") == "with_ends"
    ):
        doc["physical"]["x"] = {"count": 3, "ends": ["a", "b"]}
        if kind == "link":
            doc["network"]["nodes"]["a"]["location"] = "a"
            doc["network"]["nodes"]["b"]["location"] = "b"
    if kind == "link" and first == "via" and p.path[-1].form == "value":
        for name in ("p", "z"):
            doc["physical"][name]["ends"] = ["a", "b"]
        doc["network"]["nodes"]["a"]["location"] = "a"
        doc["network"]["nodes"]["b"]["location"] = "b"
    fields = cast(Ref, wrap(p.path, value, companion))
    if kind == "link" and first == "via" and p.path[-1].form == "value":
        # A map may read an explicit zero only beside a positive circuit count.
        fields["via"]["z"] = 1
    directional_value = (
        kind == "link" and first in {"capacity", "metric", "delay"} and p.path[-1].form == "value"
    )
    if directional_value:
        fields[first]["b"] = 4
    record = _record(kind, first)
    if kind == "question" and first == "scale":
        for name in ("p", "z"):
            doc["questions"][name] = {"type": "max_scale", "demands": "a"}
    if kind == "question" and first == "forwarding" and p.path[-1].name == "from":
        record["demands"] = "a"
    if (
        kind == "question"
        and first in {"max_loss", "max_loss_ratio", "max_excused", "max_delay"}
        and p.path[1:]
    ):
        record["demands"] = "**"
    if kind == "question" and first == "delay_percentile":
        record["max_delay"] = 0
    if kind == "question" and first == "finish_by":
        doc["maintenance"] = {
            "work": {"select": {"nodes": "a"}, "duration": 1, "phases": [{"effect": "down"}]}
        }
        record["maintenance"] = ["work"]
    if kind == "question" and first == "campaigns":
        # Each campaign installs a value by a plan that selects nothing itself.
        doc["maintenance"] = {"work": {"duration": 1, "phases": [{"effect": "down"}]}}
        campaign = {"select": {"nodes": "a"}, "set": {"attrs.version": 2}, "start": 0}
        doc["campaigns"] = {
            name: {**extra, **campaign, "stages": [{"any": "100%", "via": ["work"]}]}
            for name, extra in {"p": {}, "z": {}, "x": {"count": 3}}.items()
        }
        doc["domains"] = {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}}
        record.update(type="loss_over_time", horizon=10)
    if p.path[-1].name == "as_path_prepend":
        record["forwarding"] = {"routing": "bgp"}
    if kind in {"units", "plan", "rule"}:
        section = _DATA[kind]["section"]
        doc[section] = [fields] if kind == "rule" else fields
        return doc, (section, first), stored
    collection, root = _collection(doc, kind)
    actual_path: tuple[object, ...] = (*root, stored)
    address = stored
    if holder and kind in {
        "node",
        "link",
        "physical",
        "domain",
        "demand",
        "failure",
        "question",
        "component",
    }:
        holder_kind = "node" if kind == "link" else kind
        hosts, host_path = _collection(doc, holder_kind)
        child = root[-1]
        local = copy.deepcopy(collection)
        host_fields = {"nodes": copy.deepcopy(doc["network"]["nodes"])} if kind == "link" else {}
        if kind == "link":
            local = {}
        hosts["garden"] = {**host_fields, child: local}
        collection = local
        actual_path = (*host_path, "garden", child, stored)
        address = "garden/" + stored
    if provider == "parameter":
        doc["blueprints"]["Gate"] = {"params": fields}
        record["blueprint"] = "Gate"
        actual_path = ("blueprints", "Gate", "params")
    elif provider == "blueprint":
        doc["blueprints"]["Gate"] = fields
        record["blueprint"] = "Gate"
        actual_path = ("blueprints", "Gate")
    elif provider == "column":
        record["expand"] = {"vars": [{"axis": [value]}]}
        record.update(cast(Ref, wrap(p.path, "$axis")))
        if kind == "link" and first == "via" and p.path[-1].form == "value":
            record["via"]["z"] = 1
        if directional_value:
            record[first]["b"] = 4
        actual_path += ("expand", "vars", Index(0), "axis", Index(0))
        address += f"[{value}]"
    elif provider in {"counted", "keyed"}:
        record["count"] = 2
        if provider == "counted":
            collection[f"{stored}[$k]"] = _counted_address(p, "x[$k]")
        else:
            for i in (1, 2):
                collection[f"{stored}[{i}]"] = _counted_address(p, f"x[{i}]")
    else:
        record.update(fields)
    collection[stored] = record
    if provider not in {"counted", "keyed", "column"}:
        for slot in p.path:
            if slot.form == "item":
                actual_path += (Index(0),)
            elif slot.form == "value":
                actual_path += (_key(slot),)
            elif slot.form == "key":
                actual_path += (value,)
            else:
                actual_path += (slot.name,)
    return doc, actual_path, address


def _write(path: Path, name: str, doc: Ref) -> Path:
    out = path / f"{name}.yaml"
    out.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return out


def _build(doc: Ref) -> Model | tuple[tuple[str, tuple[KeyPath, ...]], ...]:
    try:
        return build_model(doc)
    except Refused as error:
        return tuple((issue.rule, tuple(p.key_path for p in issue.places)) for issue in error.refusals)


def _leaf(p: Position, model: Model, address: str) -> tuple[bool, Any]:
    if p.kind == "units":
        attribute = getattr(model.units, p.path[0].name, None)
        return (
            (True, attribute.value)
            if attribute is not None and hasattr(attribute, "value")
            else (False, None)
        )
    if p.kind in {"blueprint", "rule", "type", "plan"}:
        return False, None
    table_kind = "plan" if p.kind == "candidate" else _DATA[p.kind]["section"].split(".")[-1]
    table = model.tables()[table_kind]
    if p.kind == "candidate":
        address = "candidates/" + address
    rows = table.rows([address])
    if not len(rows):
        return False, None
    fields = [slot.name for slot in p.path if slot.form == "field"]
    head = fields[0]
    if head == "ends" and p.kind in {"link", "physical"}:
        name = "end_a"
        column = table.get_column(name)
        return (True, column.decode(rows)) if column is not None else (False, None)
    if relation := table.get_relation(head):
        other = model.tables()[relation.target_kind]
        return True, [other.address(relation.targets_at(int(row))) for row in rows]
    for size in range(len(fields), 0, -1):
        try:
            column = table.column(".".join(fields[:size]))
        except Refused:
            continue
        values = column.decode(rows)
        if not all(isinstance(value, Absent) for value in values):
            return True, values
    return False, None


def check_foreign(p: Position, value: object, directory: Path) -> None:
    try:
        doc, _, _ = document(p, value)
    except (TypeError, KeyError) as error:
        raise FixtureHole(f"producer cannot represent the generated key: {error}") from error
    for op in (lambda: build_model(doc), lambda: read_model(_write(directory, "foreign", doc))):
        try:
            op()
        except Refused:
            continue
        except Exception as error:
            raise AssertionError(f"{type(error).__name__}: {error}") from error


def check_supplier(p: Position, value: Any, provider: str) -> None:
    if provider == "keyed":
        counted, _, _ = document(p, "x[$k]", provider="counted")
        keyed, _, _ = document(p, "x[$k]", provider=provider)
        left, right = _build(counted), _build(keyed)
        if not isinstance(left, Model) and not isinstance(right, Model):
            raise FixtureHole(f"both counted and keyed fixtures refused: {left}, {right}")
        assert isinstance(left, Model) and isinstance(right, Model), (
            f"one form refused: {left if not isinstance(left, Model) else right}"
        )
        assert left != right
        found, cells = _leaf(p, left, "gate")
        if p.row.get("read_as") == "kept":
            assert found and "$k" not in repr(cells), f"unresolved supplier in cells: {cells}"
        assert found and (found, cells) == _leaf(p, right, "gate")
        # A member may restate the same bound address, not only define it in another model.
        explicit, _ = _collection(counted, p.kind)
        explicit["gate[1]"] = _counted_address(p, "x[1]")
        with_overlay = _build(counted)
        assert isinstance(with_overlay, Model), f"equivalent keyed statement refused: {with_overlay}"
        return
    direct, direct_at, first = document(p, value)
    supplied, supplied_at, second = document(p, value, provider=provider)
    left, right = _build(direct), _build(supplied)
    if provider == "column" and value in SECTION_WORDS:
        # An expansion value also names the member, and no name is a section's.
        assert isinstance(left, Model), left
        assert right == (("invalid-expand", (supplied_at,)),), right
        return
    if not isinstance(left, Model):
        leaf_refused = any(direct_at in places for _, places in left)
        shape_refused = bool({"map_spec", "map_by_end"}.intersection(p.alternatives)) and any(
            rule == "type" and any(direct_at[: len(place)] == place for place in places)
            for rule, places in left
        )
        if not (leaf_refused or shape_refused):
            raise FixtureHole(f"direct control refused away from the receiving position: {left}")
        assert not isinstance(right, Model), (
            f"written refused {left}; {provider} read {_leaf(p, right, second)}"
        )
        assert [rule for rule, _ in left] == [rule for rule, _ in right], (left, right)
        assert any(supplied_at in places for _, places in right), right
        return
    assert isinstance(right, Model), f"written read; {provider} refused {right}"
    found, expected = _leaf(p, left, first)
    observed, actual = _leaf(p, right, second)
    if found:
        assert observed and actual == expected, (expected, actual)


def check_writer(directory: Path, multiple: int) -> None:
    path = _write(
        directory, "nodes", {"network": {"nodes": {f"n{i}": {"attrs": {"v": i}} for i in range(multiple)}}}
    )
    model = read_model(path)
    rereads: list[str] = []

    def trace(frame: Any, event: str, arg: object) -> Any:
        if event == "call" and frame.f_code.co_filename.endswith(("/_records.py", "/_grammar.py")):
            if frame.f_code.co_name in {"parse_document", "read_entry", "normalize_document"}:
                rereads.append(frame.f_code.co_name)
        return trace

    previous = sys.getprofile()
    sys.setprofile(trace)
    try:
        written = write_model(model)
    finally:
        sys.setprofile(previous)
    assert not rereads, f"writer revisited source declarations for {multiple} rows: {rereads}"
    result = directory / "written.yaml"
    result.write_text(written, encoding="utf-8")
    assert read_model(result) == model

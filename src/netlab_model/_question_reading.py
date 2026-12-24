"""Validate question options and resolve the model references they read."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cache
from typing import Literal, TypeAlias, cast, get_args

import numpy as np
from numpy.typing import NDArray

from ._columns import NumericColumn, PlaceIndex, ReferenceColumn, State, ValueColumn
from ._demand_draws import has_drawn_scale
from ._grammar import unbound_unit_refusal
from ._integer_text import model_number, number_repr
from ._layout import Layout, RowsFill
from ._projections import placed_entry
from ._records import (
    Entry,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    has_map_restatements,
    plain_value,
    producer_entry,
    refuse,
    resolved_map_conflict,
)
from ._resolution import join_address
from ._routing import routing_mask
from ._schema import child_field, field_steps, mapping, named_type, names, role_fields
from ._selection import leaf_rows, select_demands, select_entry
from ._tables import Table

_ROLE = role_fields("questions", "answering")
_FIELDS = mapping(_ROLE["fields_by_type"])
_OPTIONS = frozenset(key for fields in _FIELDS.values() for key in names(fields))
_WHOLE_DOMAIN = child_field(named_type("TableModel"), "domain").get("override") == "whole"


@dataclass(frozen=True, slots=True)
class TableIngress:
    nodes: tuple[int, ...]
    domain: int
    place: Place


@cache
def takes_question_option(question_type: str, path: str) -> bool:
    position = field_steps(path)
    if question_type not in _FIELDS or position[0] not in _OPTIONS:
        return True
    return position[0] in names(_FIELDS[question_type])


def question_option_refusals(body: Mapping[str, Entry], question_type: str) -> list[Refusal]:
    refusals: list[Refusal] = []
    for key, statement in body.items():
        if not takes_question_option(question_type, key):
            refusals.append(
                Refusal(
                    "rule-refused",
                    f"{question_type} does not take {key}; remove it or use a question type that takes it",
                    (statement.place,),
                )
            )
    return refusals


_RESOLUTIONS = tuple(Fraction(2) ** exponent for exponent in range(-32, 33))


def unit_refusals(units: Mapping[str, Entry]) -> list[Refusal]:
    refusals: list[Refusal] = []
    for key, entry in units.items():
        value = entry.value
        if issue := unbound_unit_refusal(value, entry.place):
            refusals.append(issue)
        elif (
            key == "resolution"
            and value != "auto"
            and (not isinstance(value, (int, float)) or isinstance(value, bool) or value not in _RESOLUTIONS)
        ):
            refusals.append(
                Refusal(
                    "range",
                    "write resolution: auto or a power of two from 2^-32 to 2^32",
                    (entry.place,),
                )
            )
        elif key == "precision" and (
            not isinstance(value, (int, float, Fraction))
            or isinstance(value, bool)
            or not 0 < model_number(value) <= 0.5
        ):
            refusals.append(
                Refusal("range", "write precision greater than zero and at most 0.5", (entry.place,))
            )
    return refusals


def _nested_place(body: Mapping[str, Entry], original: Place, path: tuple[str | int, ...]) -> Place:
    from ._records import Index

    entry: Entry | None = None
    if path and isinstance(path[0], str):
        entry = body.get(path[0])
    for step in path[1:]:
        if isinstance(step, str) and entry is not None and isinstance(entry.value, dict):
            entry = entry.value.get(step)
        elif isinstance(step, int) and entry is not None and isinstance(entry.value, tuple):
            entry = entry.value[step] if step < len(entry.value) else None
        else:
            entry = None
    if entry is not None:
        return entry.place
    return Place(
        original.source,
        original.line,
        original.column,
        (*original.key_path, *(Index(step) if isinstance(step, int) else step for step in path[1:])),
    )


def _table_ingress(
    tables: Mapping[str, Table],
    forwarding_entry: Entry | None,
    forwarding: Mapping[str, RecordValue],
    place: Place,
    issues: list[Refusal],
) -> tuple[TableIngress, ...]:
    selected = cast(Mapping[str, RecordValue], forwarding.get("domain", {}))
    if not selected:
        return ()
    domains = tables["domains"]
    routing = routing_mask(domains)
    ingress: list[TableIngress] = []
    domain = (
        forwarding_entry.value.get("domain")
        if forwarding_entry is not None and isinstance(forwarding_entry.value, dict)
        else None
    )
    entries = domain.value if domain is not None and isinstance(domain.value, dict) else {}
    restated = _WHOLE_DOMAIN and has_map_restatements(entries.values())
    map_keys: list[tuple[Entry, RecordValue, Iterable[tuple[int, int]]]] = []
    for spelling, target in selected.items():
        written = entries.get(spelling)
        site = (
            written.place
            if written is not None
            else Place(place.source, place.line, place.column, (*place.key_path, "domain", spelling))
        )
        try:
            nodes = leaf_rows(tables["nodes"], select_entry(tables, "nodes", Entry(spelling, site)))
        except Refused:
            nodes = ()
        try:
            rows = select_entry(tables, "domains", producer_entry(target, site, issues))
        except Refused:
            rows = ()
        if not nodes:
            issues.append(
                Refusal("name-does-not-resolve", "Write an ingress address naming a device", (site,))
            )
        if len(rows) != 1 or not routing[rows[0]]:
            issues.append(Refusal("wrong-kind", "Write the address of one routing domain", (site,)))
        elif nodes:
            target_row = int(rows[0])
            ingress.append(TableIngress(nodes, target_row, site))
            if restated and written is not None:
                map_keys.append((written, target, tuple((node, target_row) for node in nodes)))
    if (
        conflict := resolved_map_conflict(
            map_keys, "forwarding.domain", "the domain each ingress leaf enters"
        )
    ) is not None:
        issues.append(conflict)
        return ()
    return tuple(ingress)


def _one(table: Table, name: str) -> int | None:
    try:
        rows = table.rows((name,))
    except Refused:
        return None
    return int(rows[0]) if len(rows) == 1 else None


def resolve_question(questions: Table, row: int, name: str) -> int | None:
    holder = cast(ReferenceColumn, questions.column("holder")).targets[row]
    if holder >= 0 and not name.startswith("/"):
        name = join_address(questions.address((int(holder),))[0], name)
    return _one(questions, name)


def _draw_refusals(questions: Table, demands: Table, places: PlaceIndex) -> list[Refusal]:
    def stated(name: str) -> NDArray[np.bool_]:
        column = questions.get_column(name)
        return np.zeros(len(questions), dtype=np.bool_) if column is None else column.state == State.STATED

    iterations = stated("iterations")
    seed = stated("seed")
    failures = questions.column("failures").state == State.STATED
    processes = stated("random_failures")
    missing_failures = (iterations | seed) & ~failures & ~processes & ~stated("campaigns")
    selected = questions.relation("demands")
    for row in map(int, missing_failures.nonzero()[0]):
        # Drawn demand alone also gives a study something to draw.
        missing_failures[row] = not has_drawn_scale(demands, selected.targets_at(row))
    missing_seed = (iterations | processes) & ~seed
    missing_iterations = (seed | processes) & ~iterations
    at = cast(NumericColumn, questions.column("place")).ints
    return [
        Refusal(
            "presence",
            "write "
            + ", ".join(
                name
                for name, missing in (
                    ("failures", missing_failures),
                    ("seed", missing_seed),
                    ("iterations", missing_iterations),
                )
                if missing[row]
            )
            + " for the drawn study",
            (places.place(int(at[row])),),
        )
        for row in (missing_failures | missing_seed | missing_iterations).nonzero()[0]
    ]


def written_field(questions: Table, row: int, name: str) -> RecordValue | None:
    column = questions.get_column(name)
    return (
        cast(RecordValue, column.value_at(row))
        if column is not None and column.state[row] == State.STATED
        else None
    )


def written_entry(questions: Table, row: int, name: str) -> Entry | None:
    column = questions.get_column(name)
    if isinstance(column, ValueColumn) and (stored := column.entries) is not None:
        code = int(stored[0][row])
        if code >= 0:
            return stored[1][code]
    return None


def question_reference(questions: Table, row: int, field: str) -> str | None:
    value = written_field(questions, row, field)
    if field == "forwarding":
        return cast(str | None, value.get("from")) if isinstance(value, Mapping) else None
    return value if isinstance(value, str) else None


def reference_place(questions: Table, row: int, field: str, place: Place) -> Place:
    if (entry := written_entry(questions, row, field)) is not None:
        if field == "forwarding" and isinstance(entry.value, dict) and "from" in entry.value:
            return entry.value["from"].place
        return entry.place
    return _nested_place({}, place, (field, "from")) if field == "forwarding" else place


LimitName: TypeAlias = Literal["max_loss", "max_loss_ratio", "max_excused", "max_utilization", "max_delay"]
QUESTION_LIMITS: tuple[LimitName, ...] = get_args(LimitName)
"""The fields of a question that state a limit, in the order in which an answer lists the broken ones."""
DEMAND_BOUNDS: tuple[LimitName, ...] = tuple(name for name in QUESTION_LIMITS if name != "max_utilization")
LOSS_BOUNDS: tuple[LimitName, ...] = tuple(name for name in DEMAND_BOUNDS if name != "max_delay")


@dataclass(frozen=True, slots=True)
class QuestionLimit:
    """One limit that a question states.

    `bound` is its field. `key` is its place in the written list, and `demands` the selection written there.
    Both are `None` for a single number. `rows` has the demand rows of the question that the limit covers,
    or `None` for `max_utilization`, which is a limit on links.
    """

    bound: str
    key: int | None
    limit: int | Fraction
    demands: RecordValue | None
    rows: tuple[int, ...] | None


@dataclass(frozen=True, slots=True)
class WrittenBound:
    """A limit and the demand rows of the question it covers. `key` is its place in the written list."""

    key: int | None
    limit: int | Fraction
    rows: tuple[int, ...]


def written_bounds(
    tables: Mapping[str, Table], row: int, field: str, refusals: list[Refusal] | None = None
) -> tuple[WrittenBound, ...] | None:
    """Read a bound on the question's demands: one number for all of them, or a limit per selection."""
    questions = tables["questions"]
    value = written_field(questions, row, field)
    if value is None:
        return None
    selected = tuple(map(int, questions.relation("demands").targets_at(row)))
    if not isinstance(value, tuple):
        return (WrittenBound(None, model_number(cast(Number, value)), selected),)
    entry = placed_entry(cast(ValueColumn, questions.column(field)), row)
    assert entry is not None
    question = questions.addresses[row]
    bounds: list[WrittenBound] = []
    found: list[Refusal] = []
    for key, item in enumerate(cast(tuple[Entry, ...], entry.value)):
        body = cast(dict[str, Entry], item.value)
        selector = body["demands"]
        try:
            covered = set(map(int, select_demands(tables, selector))).intersection(selected)
        except Refused as error:
            found.extend(
                replace(issue, places=(selector.place,), elements=(question, *issue.elements))
                for issue in error.refusals
            )
            continue
        if not covered:
            found.append(
                Refusal(
                    "selection-finds-nothing",
                    f"{field} selection {number_repr(plain_value(selector))} finds no demand of "
                    f"question {question!r}",
                    (selector.place,),
                    (question,),
                )
            )
        limit = model_number(cast(Number, body["limit"].value))
        bounds.append(WrittenBound(key, limit, tuple(demand for demand in selected if demand in covered)))
    if found:
        if refusals is None:
            raise Refused(found)
        refusals.extend(found)
    return tuple(bounds)


def question_group(questions: Table, name: str) -> int | None:
    """The row of the question group with this address."""
    address = name.removeprefix("/")
    if address not in questions.addresses:
        return None
    row = questions.addresses.index(address)
    return row if questions.column("is_group").value_at(row) else None


def _declared_gates(maintenance: Table) -> dict[str, str]:
    """Keep the written gate name for diagnostics, even for plans no question runs."""
    names: dict[str, str] = {}
    if (gate := maintenance.get_column("gate")) is not None:
        for row in map(int, (gate.state == State.STATED).nonzero()[0]):
            for name in cast(tuple[str, ...], gate.value_at(row)):
                names.setdefault(name.removeprefix("/"), name)
    return names


def question_refusals(
    tables: Mapping[str, Table],
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    places: PlaceIndex,
    ingress: dict[int, tuple[TableIngress, ...]],
) -> list[Refusal]:
    questions, demands = tables["questions"], tables["demands"]
    types = cast(ValueColumn, questions.column("type"))
    selected = questions.relation("demands")
    layout = layouts["questions"]
    refusals = _draw_refusals(questions, demands, places)
    gates = _declared_gates(tables["maintenance"])
    if gates and (times := questions.get_column("at")) is not None:
        for row in map(int, (times.state == State.STATED).nonzero()[0]):
            question = questions.addresses[row]
            group = question.rpartition("/")[0]
            while group and group not in gates:
                group = group.rpartition("/")[0]
            if group:
                name = gates[group]
                refusals.append(
                    Refusal(
                        "invalid-question",
                        f"Gate {name!r}: {question!r} gets its time from the run. Remove at",
                        (places.place(int(times.place[row])),),
                        (name, question),
                    )
                )

    relevant = (
        (questions.column("scale").state == State.STATED)
        | (questions.column("forwarding").state == State.STATED)
        | (questions.column("delay_percentile").state == State.STATED)
    )
    for name in DEMAND_BOUNDS:
        if (column := questions.get_column(name)) is not None:
            relevant |= column.state == State.STATED
    for row in map(int, ((types.state == State.STATED) & relevant).nonzero()[0]):
        fields = fills["questions"].groups[int(layout.addresses.codes[row])].body
        forwarding = written_field(questions, row, "forwarding")
        question = questions.addresses[row]
        if isinstance(forwarding, Mapping) and "table" in forwarding:
            column = cast(ValueColumn, questions.column("forwarding"))
            at = places.place(int(column.place[row]))
            stored = column.entries
            statement = fields.get("forwarding")
            if stored is not None and (code := int(stored[0][row])) >= 0:
                statement = stored[1][code]
            supplied = _table_ingress(
                tables, statement, cast(Mapping[str, RecordValue], forwarding), at, refusals
            )
            if supplied:
                ingress[row] = supplied
        delay = written_field(questions, row, "max_delay")
        if delay is None and (percentile := written_entry(questions, row, "delay_percentile")) is not None:
            refusals.append(
                Refusal(
                    "presence",
                    f"Question {question!r} writes delay_percentile. Write max_delay",
                    (percentile.place,),
                    (question,),
                )
            )
        for field in DEMAND_BOUNDS:
            bounds = written_bounds(tables, row, field, refusals)
            if bounds != () or not gates:
                continue
            group = question.rpartition("/")[0]
            while group and group not in gates:
                group = group.rpartition("/")[0]
            if group:
                name = gates[group]
                refusals.append(
                    Refusal(
                        "invalid-question",
                        f"Gate {name!r}: {question!r} has an empty {field} list. Write at least one limit",
                        (places.place(int(questions.column(field).place[row])),),
                        (name, question),
                    )
                )
        for field in ("scale", "forwarding"):
            if (name := question_reference(questions, row, field)) is None:
                continue
            at = places.place(int(questions.column(field).place[row]))
            site = reference_place(questions, row, field, at)
            reader = "forwarding.from" if field == "forwarding" else "scale"
            required = "placement" if field == "forwarding" else "max_scale"
            referred = resolve_question(questions, row, name)
            problem = None
            received = None if referred is None else written_field(questions, referred, "type")
            if referred is None:
                problem = f"name one {required} question, got {name!r}"
            elif received != required:
                target = questions.addresses[referred]
                found = "a question group" if received is None else f"a {received} question"
                problem = f"must name a {required} question; {target!r} is {found}"
            elif field == "forwarding":
                if referred == row:
                    problem = f"{name!r} closes a forwarding dependency cycle"
                elif question_reference(questions, referred, "forwarding") is not None:
                    problem = f"{name!r} already reads forwarding.from"
                elif written_field(questions, referred, "failures") is not None:
                    problem = f"{name!r} names failures; use a placement without failures"
                elif written_field(questions, referred, "maintenance") is not None:
                    problem = f"{name!r} names maintenance; the target's plan states supply the drains"
                elif tuple(selected.targets_at(row)) != tuple(selected.targets_at(referred)):
                    problem = f"{name!r} selects different demands; select the same demands"
                else:
                    left = written_field(questions, row, "scale")
                    right = written_field(questions, referred, "scale")
                    if (
                        not isinstance(left, str)
                        and not isinstance(right, str)
                        and ((left if left is not None else 1) != (right if right is not None else 1))
                    ):
                        problem = f"{name!r} uses a different scale; use the same effective scale"
            if problem is not None:
                refusals.extend(
                    refuse(
                        "invalid-question",
                        f"{reader} on {question!r}: {problem}",
                        site,
                        elements=(question, name),
                    ).refusals
                )
    return refusals

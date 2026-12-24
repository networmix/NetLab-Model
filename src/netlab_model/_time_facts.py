"""Read written time facts, and the times to failure and repair that failures are drawn from."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Literal, Protocol, cast

from ._columns import NumericColumn, State, ValueColumn
from ._integer_text import model_number
from ._question_reading import written_field
from ._random import Distribution, Exact, Law, distribution_parameter
from ._records import Entry, Index, KeyPath, Number, Place, RecordValue, Refused, refuse
from ._tables import LinkTable, Table

ElementKind = Literal["nodes", "links", "physical"]


class Places(Protocol):
    """A model, or the index of a model being built: either finds the place of a code."""

    def place(self, code: int, /) -> Place: ...


@dataclass(frozen=True, slots=True)
class Duration(Law):
    """A law for the time to failure or repair."""


def stated_entry(table: Table, row: int, field: str) -> Entry | None:
    column = table.get_column(field)
    if isinstance(column, ValueColumn) and column.entries is not None:
        codes, entries = column.entries
        if (code := int(codes[row])) >= 0:
            return entries[code]
    return None


def fact_place(model: Places, table: Table, row: int, field: str = "", path: KeyPath = ()) -> Place:
    entry = stated_entry(table, row, field)
    if entry is not None:
        for step in path:
            if isinstance(step, Index) and isinstance(entry.value, tuple):
                entry = entry.value[step.position]
            elif isinstance(step, str) and isinstance(entry.value, dict) and step in entry.value:
                entry = entry.value[step]
            else:
                break
        else:
            return entry.place
    column = table.get_column(field) if field and written_field(table, row, field) is not None else None
    site = cast(NumericColumn, table.column("place")).ints[row] if column is None else column.place[row]
    base = model.place(int(site))
    suffix = (field,) if field and column is None else ()
    return replace(base, key_path=(*base.key_path, *suffix, *path))


def element_name(table: Table, row: int) -> str:
    return table.identity(row) if isinstance(table, LinkTable) else table.addresses[row]


def required_fact(model: Places, table: Table, row: int, field: str) -> RecordValue:
    if (value := written_field(table, row, field)) is not None:
        return value
    name = element_name(table, row)
    raise refuse(
        "missing-fact", f"Write {field} on {name!r}", fact_place(model, table, row, field), elements=(name,)
    )


def written_duration(
    model: Places, table: Table, row: int, field: str
) -> tuple[Exact | None, Distribution, Exact | None]:
    """Read a stated time to failure or repair: mean, distribution and parameter. A rate has no mean yet."""
    value = cast(Mapping[str, RecordValue], written_field(table, row, field))
    family = cast(Distribution, value.get("distribution", "exponential"))
    name = element_name(table, row)

    def refusal(rule: str, message: str, *path: str) -> Refused:
        return refuse(
            rule,
            f"{field} on {name!r}: {message}",
            fact_place(model, table, row, field, path),
            elements=(name,),
        )

    parameter = distribution_parameter(value, family, refusal)
    if "rate" not in value:
        if "mean" not in value:
            raise refusal("presence", "write mean, or rate on a physical element")
        return model_number(cast(Number, value["mean"])), family, parameter
    if "mean" in value:
        raise refusal("rule-refused", "write either mean or rate, not both", "rate")
    if family != "exponential":
        raise refusal(
            "rule-refused", f"a rate is constant in time, which {family} is not. Write mean", "distribution"
        )
    if table.kind != "physical":
        raise refusal(
            "rule-refused",
            "a rate counts failures along a length, which only a physical element has. "
            "Write it there, or write mean",
            "rate",
        )
    return None, family, None


def durations(model: Places, table: Table, rows: Iterable[int], field: str) -> dict[int, Duration | None]:
    """The time to failure or repair of each element, `None` where it never fails.

    A rate of `events` per `length` and `duration` gives an element of its own length the mean
    duration * length / (events * own length).
    """
    rows = tuple(rows)
    missing = [row for row in rows if written_field(table, row, field) is None]
    if missing:
        raise _missing(model, table, missing, field, f"write {field}")
    result: dict[int, Duration | None] = {}
    rated: list[int] = []
    for row in rows:
        mean, family, parameter = written_duration(model, table, row, field)
        result[row] = None if mean is None else Duration(mean, family, parameter)
        if mean is None:
            rated.append(row)
    if not rated:
        return result
    lengths = cast(NumericColumn, table.effective("length").value)
    if missing := [row for row in rated if lengths.state[row] != State.STATED]:
        raise _missing(model, table, missing, field, f"{field} is a rate along the length. Write the length")
    _check_overlap(model, table, rated, field)
    for row in rated:
        rate = cast(
            Mapping[str, Number], cast(Mapping[str, object], written_field(table, row, field))["rate"]
        )
        events, per, during = (Fraction(model_number(rate[key])) for key in ("events", "length", "duration"))
        failures = events * Fraction(model_number(lengths.value_at(row))) / per
        if failures:
            result[row] = Duration(model_number(during / failures), "exponential", None)
    return result


def _missing(model: Places, table: Table, rows: list[int], field: str, advice: str) -> Refused:
    names = tuple(element_name(table, row) for row in rows)
    return refuse(
        "missing-fact",
        f"{', '.join(names)}: {advice}",
        *(fact_place(model, table, row, field) for row in rows),
        elements=names,
    )


def _check_overlap(model: Places, table: Table, rows: list[int], field: str) -> None:
    """Refuse a rate that counts one stretch twice: in a chain and its segment, or in two chains."""
    segments = table.relation("segments")
    counted: dict[int, int] = {}
    for row in rows:
        pending, seen = [row], set[int]()
        while pending:
            piece = pending.pop()
            if piece in seen:
                continue
            seen.add(piece)
            pending.extend(map(int, segments.targets_at(piece)))
            if (other := counted.setdefault(piece, row)) != row:
                pair = sorted((other, row))
                names = tuple(table.addresses[item] for item in pair)
                raise refuse(
                    "rule-refused",
                    f"{field}: {names[0]} and {names[1]} both have a rate over {table.addresses[piece]}, "
                    "so its failures would count twice. Select either the chain or its segments",
                    *(fact_place(model, table, item, field) for item in pair),
                    elements=names,
                )


def check_drawn_together(model: Places, table: Table, sets: Sequence[tuple[Iterable[int], Place]]) -> None:
    """Refuse sets with `steady_state` that a mode draws together and that count one failure twice."""
    drawn: dict[int, Place] = {}
    for rows, place in sets:
        for row in rows:
            if (other := drawn.setdefault(row, place)) is not place:
                name = element_name(table, row)
                raise refuse(
                    "rule-refused",
                    f"two sets of one mode draw {name} with steady_state, so its failures would count twice. "
                    "Select it in one of them",
                    other,
                    place,
                    elements=(name,),
                )
    rated = [
        row
        for row in drawn
        if isinstance(uptime := written_field(table, row, "time_to_failure"), Mapping) and "rate" in uptime
    ]
    if rated:
        _check_overlap(model, table, rated, "time_to_failure")


def steady_state(model: Places, table: Table, rows: Iterable[int]) -> tuple[Exact, ...]:
    """The share of time each element spends in repair, R / (M + R), for its own mean times."""
    rows = tuple(rows)
    uptimes = durations(model, table, rows, "time_to_failure")
    repairs = durations(model, table, rows, "time_to_repair")

    def share(uptime: Duration | None, repair: Duration | None) -> Exact:
        assert repair is not None  # Only a rate can be zero, and a repair has none.
        return (
            0 if uptime is None else model_number(Fraction(repair.mean) / Fraction(uptime.mean + repair.mean))
        )

    return tuple(share(uptimes[row], repairs[row]) for row in rows)


def link_capacity(links: LinkTable, row: int) -> RecordValue:
    """The capacity of a link: one exact number, or one for each sending end where they differ."""
    value = cast(RecordValue, links.effective("capacity").value.value_at(row))
    if not isinstance(value, Mapping):
        return model_number(cast(Number, value))
    exact = {end: model_number(cast(Number, amount)) for end, amount in value.items()}
    return next(iter(exact.values())) if len(set(exact.values())) == 1 else exact

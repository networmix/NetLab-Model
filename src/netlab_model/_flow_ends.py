"""Resolve the selected and grouped ends of maximum-flow questions."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from ._columns import Ints, NumericColumn, PlaceIndex, State, ValueColumn
from ._records import Place, RecordValue, Refusal, Refused, refuse
from ._replay import EndGroups, branch_ends, end_groups
from ._tables import Table
from ._traffic import node_labels

_ENDS = ("source", "destination")


@dataclass(frozen=True, slots=True)
class FlowEnds:
    rows: tuple[Ints, Ints]
    grouped: tuple[EndGroups, EndGroups] | None
    mode: Literal["combine", "pairwise"]
    group_mode: RecordValue | None

    def branches(self, addresses: Sequence[str]) -> Iterator[tuple[list[int], list[int]]]:
        assert self.grouped is not None
        left, right = self.grouped
        for _, source, target in branch_ends(left, right, self.group_mode, addresses):
            yield source, target


def _written(column: ValueColumn | None, row: int) -> RecordValue | None:
    return column.value_at(row) if column is not None and column.state[row] == State.STATED else None


def read_flow_ends(tables: Mapping[str, Table], row: int, place: Callable[[int], Place]) -> FlowEnds:
    questions = tables["questions"]
    mode = cast(
        Literal["combine", "pairwise"],
        _written(cast(ValueColumn, questions.column("mode")), row) or "combine",
    )
    group_column = cast(ValueColumn | None, questions.get_column("group_mode"))
    group_mode = _written(group_column, row)
    options = tuple(cast(ValueColumn | None, questions.get_column(f"{end}_group_by")) for end in _ENDS)
    paths = tuple(_written(option, row) for option in options)
    count = sum(path is not None for path in paths)
    grouped = count > 0
    cross_labels = count == 2
    record = cast(NumericColumn, questions.column("place"))
    field_place = place(int(record.ints[row]))
    if cross_labels and group_mode is None:
        raise refuse(
            "presence",
            "write group_mode: per_group or group_pairwise when both ends are grouped",
            field_place,
        )
    if not cross_labels and group_mode is not None:
        assert group_column is not None
        raise refuse(
            "presence",
            "group_mode applies only with two grouped ends; remove it",
            place(int(group_column.place[row])),
        )
    if _written(cast(ValueColumn, questions.column("mode")), row) is None and any(
        len(questions.relation(end).targets_at(row)) > 1 for end in _ENDS
    ):
        raise refuse("presence", "write mode: pairwise or mode: combine for several leaves", field_place)
    spellings: dict[str, tuple[object, int, Place]] = {}
    readers: dict[str, Callable[[int], RecordValue | None]] = {}
    ends: list[Ints] = []
    groups: list[EndGroups] = []
    for end, option, path in zip(_ENDS, options, paths, strict=True):
        rows = questions.relation(end).targets_at(row)
        labels = None
        if path is not None:
            assert option is not None
            labels = node_labels(
                tables,
                path,
                place(int(option.place[row])),
                rows,
                readers,
                spellings if cross_labels else {},
                end_kind="question",
            )
        if grouped:
            groups.append(end_groups(rows, labels))
        ends.append(rows)
    result = FlowEnds((ends[0], ends[1]), (groups[0], groups[1]) if grouped else None, mode, group_mode)
    if grouped and next(result.branches(tables["nodes"].addresses), None) is None:
        raise refuse(
            "selection-finds-nothing",
            f"group_mode {group_mode!r} pairs no source and destination groups",
            field_place,
        )
    return result


def grouped_flow_refusals(tables: Mapping[str, Table], places: PlaceIndex) -> list[Refusal]:
    questions = tables["questions"]
    types = cast(ValueColumn, questions.column("type"))
    refusals: list[Refusal] = []
    for row in range(len(questions)):
        if types.state[row] != State.STATED or types.value_at(row) != "max_flow":
            continue
        try:
            ends = read_flow_ends(tables, row, places.place)
        except Refused as error:
            refusals.extend(error.refusals)
            continue
        if ends.mode != "combine":
            continue
        branches = (ends.rows,) if ends.grouped is None else ends.branches(tables["nodes"].addresses)
        if any(not set(source).isdisjoint(target) for source, target in branches):
            place = cast(NumericColumn, questions.column("place")).ints[row]
            refusals.append(
                Refusal(
                    "missing-rule",
                    "write disjoint ends or use mode: pairwise",
                    (places.place(int(place)),),
                    missing_rule="overlapping max_flow ends",
                )
            )
    return refusals

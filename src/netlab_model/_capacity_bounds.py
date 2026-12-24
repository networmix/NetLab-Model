"""What a selection takes in the states of a run whose links have other capacities."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from ._columns import Ints, Relation
from ._failures import drawn_rows
from ._field_rules import condition_path
from ._records import Entry, match_leaves
from ._selection import _all_targets, filter_rows  # pyright: ignore[reportPrivateUsage]
from ._tables import Table

Mask = np.ndarray[tuple[int], np.dtype[np.bool_]]


@dataclass(frozen=True, slots=True)
class CapacityBounds:
    """A selection of a failure set under every capacity that links can have.

    `tables` hold the first capacities, each of `steps` some rows with others. Links in `open` can have any.
    """

    tables: Mapping[str, Table]
    steps: Sequence[tuple[Collection[int], Mapping[str, Table]]]
    open: Collection[int]

    def select(self, kind: str, body: Mapping[str, Entry]) -> tuple[Mask, Mask]:
        """What the selection takes in every state, and in some."""
        return self._selected(Entry(dict(body), body[kind].place), kind)

    def _selected(self, entry: Entry, kind: str) -> tuple[Mask, Mask]:
        """What a selection takes in every state, and in some."""
        if isinstance(entry.value, tuple) and entry.value:
            return _either([self._selected(item, kind) for item in entry.value])
        if not isinstance(entry.value, dict) or "match" not in entry.value and kind not in entry.value:
            mask = np.zeros(len(self.tables[kind]), dtype=np.bool_)
            mask[drawn_rows(kind, {kind: entry}, self.tables)] = True
            return mask, mask
        inside = entry.value.get(kind, Entry("**", entry.place))
        sure, possible = self._selected(inside, kind)
        if (condition := entry.value.get("match")) is not None:
            always, ever = self._meets(condition, kind, possible)
            sure, possible = sure & always, possible & ever
        return sure, possible

    def _meets(self, condition: Entry, kind: str, among: Mask) -> tuple[Mask, Mask]:
        """Which of some elements meet a condition in every state, and in some. No other element is read."""
        if isinstance(condition.value, tuple):
            return _either([self._meets(branch, kind, among) for branch in condition.value])
        table = self.tables[kind]
        rest: dict[str, Entry] = {}
        sure = possible = among
        for path, rule in match_leaves(condition, kind=kind):
            read = condition_path(kind, path)
            if (read.kind, read.field) != ("links", "capacity"):
                rest[path] = rule
                continue
            kinds = [kind, *(receiver.target for _, receiver in read.relations)]
            relations: list[Relation] = []
            links = among
            for holder, (head, receiver) in zip(kinds, read.relations, strict=False):
                relation = self.tables[holder].get_relation(head)
                assert relation is not None
                relations.append(relation)
                links = _related(relation, links, len(self.tables[receiver.target]))
            masks = self._matches(rule, links)
            for relation in reversed(relations):
                masks = [_all_targets(relation, mask, rule) for mask in masks]
            sure, possible = sure & masks[0], possible & masks[1]
        if rest:
            rows: Ints = among.nonzero()[0]
            met = np.zeros(len(table), dtype=np.bool_)
            met[filter_rows(self.tables, table, rows, {"match": replace(condition, value=rest)})] = True
            sure, possible = sure & met, possible & met
        return sure, possible

    def _matches(self, rule: Entry, among: Mask) -> list[Mask]:
        """Whether the capacity of each of some links meets a condition in every state, and in some."""
        reached: Ints = among.nonzero()[0]

        def meets(tables: Mapping[str, Table]) -> Mask:
            links = tables["links"]
            mask = np.zeros(len(links), dtype=np.bool_)
            mask[filter_rows(tables, links, reached, {"match": Entry({"capacity": rule}, rule.place)})] = True
            return mask

        sure = meets(self.tables)
        possible = sure.copy()
        for rows, tables in self.steps:
            at, found = sorted(rows), meets(tables)
            sure[at] &= found[at]
            possible[at] |= found[at]
        at = sorted(self.open)
        sure[at], possible[at] = False, among[at]
        return [sure, possible]


def _related(relation: Relation, holders: Mask, size: int) -> Mask:
    """The elements that some of the holders name."""
    sizes = relation.offsets[1:] - relation.offsets[:-1]
    named = relation.targets[np.repeat(holders, sizes)]  # pyright: ignore[reportUnknownMemberType]
    result = np.zeros(size, dtype=np.bool_)
    result[named[named >= 0]] = True
    return result


def _either(parts: Sequence[tuple[Mask, Mask]]) -> tuple[Mask, Mask]:
    sure, possible = parts[0]
    for always, ever in parts[1:]:
        sure, possible = sure | always, possible | ever
    return sure, possible

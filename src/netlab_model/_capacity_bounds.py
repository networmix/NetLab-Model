"""What a selection takes in the states of a run whose links have other capacities."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from ._columns import Ints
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
            always, ever = self._meets(condition, kind)
            sure, possible = sure & always, possible & ever
        return sure, possible

    def _meets(self, condition: Entry, kind: str) -> tuple[Mask, Mask]:
        """Which elements meet a condition in every state, and in some."""
        if isinstance(condition.value, tuple):
            return _either([self._meets(branch, kind) for branch in condition.value])
        table = self.tables[kind]
        rest: dict[str, Entry] = {}
        sure = possible = np.ones(len(table), dtype=np.bool_)
        for path, rule in match_leaves(condition, kind=kind):
            read = condition_path(kind, path)
            if (read.kind, read.field) != ("links", "capacity"):
                rest[path] = rule
                continue
            kinds = [kind, *(receiver.target for _, receiver in read.relations)]
            masks = self._matches(rule)
            for holder, (head, _) in reversed(list(zip(kinds, read.relations, strict=False))):
                relation = self.tables[holder].get_relation(head)
                assert relation is not None
                masks = [_all_targets(relation, mask, rule) for mask in masks]
            sure, possible = sure & masks[0], possible & masks[1]
        if rest:
            rows: Ints = np.arange(len(table), dtype=np.int64)
            met = np.zeros(len(table), dtype=np.bool_)
            met[filter_rows(self.tables, table, rows, {"match": replace(condition, value=rest)})] = True
            sure, possible = sure & met, possible & met
        return sure, possible

    def _matches(self, rule: Entry) -> list[Mask]:
        """Whether the capacity of each link meets a condition in every state, and in some."""

        def meets(tables: Mapping[str, Table]) -> Mask:
            links = tables["links"]
            mask = np.zeros(len(links), dtype=np.bool_)
            rows: Ints = np.arange(len(links), dtype=np.int64)
            mask[filter_rows(tables, links, rows, {"match": Entry({"capacity": rule}, rule.place)})] = True
            return mask

        sure = meets(self.tables)
        possible = sure.copy()
        for rows, tables in self.steps:
            at, found = sorted(rows), meets(tables)
            sure[at] &= found[at]
            possible[at] |= found[at]
        at = sorted(self.open)
        sure[at], possible[at] = False, True
        return [sure, possible]


def _either(parts: Sequence[tuple[Mask, Mask]]) -> tuple[Mask, Mask]:
    sure, possible = parts[0]
    for always, ever in parts[1:]:
        sure, possible = sure | always, possible | ever
    return sure, possible

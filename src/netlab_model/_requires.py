"""Read which physical elements a node requires, and find the nodes that lose too many of them."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from ._availability import at_least
from ._columns import State, ValueColumn
from ._projections import placed_value
from ._records import Entry, Refusal, Refused, refuse
from ._selection import select_entry

if TYPE_CHECKING:
    from ._model import Model


@dataclass(frozen=True, slots=True)
class _Need:
    """The nodes fall when more than `spare` of the elements are down."""

    elements: tuple[int, ...]
    spare: int
    nodes: tuple[int, ...]


class Requirements:
    """The needs of all nodes. Every bound of a node must hold, and a node gives nothing back."""

    def __init__(self, model: Model) -> None:
        self._needs = _read(model)
        self._at: defaultdict[int, list[int]] = defaultdict(list)
        for i, need in enumerate(self._needs):
            for element in need.elements:
                self._at[element].append(i)

    def __contains__(self, element: int) -> bool:
        return element in self._at

    def fallen(self, down: Iterable[int]) -> set[int]:
        """The nodes that lack elements while these physical elements are down."""
        if not self._at:
            return set()
        lost = Counter(need for element in down for need in self._at.get(element, ()))
        return {
            node
            for need, count in lost.items()
            if count > self._needs[need].spare
            for node in self._needs[need].nodes
        }


def _read(model: Model) -> tuple[_Need, ...]:
    column = model.nodes.get_column("requires")
    if column is None:
        return ()
    column = cast(ValueColumn, column)
    assert column.entries is not None
    codes, entries = column.entries
    # The nodes of one record or rule share its statement, so its selections are read once.
    alike: dict[tuple[int, int], list[int]] = {}
    for row in map(int, (column.state == State.STATED).nonzero()[0]):
        alike.setdefault((int(codes[row]), int(column.codes[row])), []).append(row)
    needs: list[_Need] = []
    issues: list[Refusal] = []
    for (code, _), rows in alike.items():
        # The value has the bindings of these members, and the entry the places of its parts.
        entry = placed_value(entries[code], column.value_at(rows[0]))
        bounds = cast(dict[str, Entry], entry.value)["min_up"]
        for item in cast(tuple[Entry, ...], bounds.value):
            try:
                needs.append(_need(model, item, tuple(rows)))
            except Refused as error:
                issues.extend(error.refusals)
    if issues:
        raise Refused(issues)
    return tuple(needs)


def _need(model: Model, item: Entry, nodes: tuple[int, ...]) -> _Need:
    body = cast(dict[str, Entry], item.value)
    selector = Entry({key: value for key, value in body.items() if key != "limit"}, item.place)
    elements = tuple(sorted({int(row) for row in select_entry(model.tables(), "physical", selector)}))
    limit = body["limit"]
    need = at_least(cast(int | str, limit.value), len(elements))
    if need > len(elements) or not elements:
        name = model.nodes.addresses[nodes[0]]
        raise refuse(
            "range" if elements else "selection-finds-nothing",
            f"Node {name!r} requires {limit.value} elements up of the {len(elements)} it selects",
            limit.place,
            elements=(name,),
        )
    return _Need(elements, len(elements) - need, nodes)


def requires_refusals(model: Model) -> list[Refusal]:
    try:
        _read(model)
    except Refused as error:
        return list(error.refusals)
    return []

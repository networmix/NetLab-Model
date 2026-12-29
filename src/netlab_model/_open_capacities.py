"""The capacity that a case leaves in each link direction, and the direction that it fills most."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Sequence
from fractions import Fraction
from functools import cached_property
from typing import TYPE_CHECKING, cast

import numpy as np
from numpy.typing import NDArray

from ._columns import row_positions
from ._consequences import CaseRows
from ._grammar import address_order
from ._integer_text import model_number, number_text
from ._link_directions import Amount
from ._maintenance import ActionTargets
from ._records import refuse

if TYPE_CHECKING:
    from ._model import Model
    from ._placement import Fullest, RequestNetwork

UnitCounts = NDArray[np.int64] | NDArray[np.object_]


def whole_amount(value: Amount) -> Amount:
    """Write a whole number as an int."""
    return value.numerator if isinstance(value, Fraction) and value.denominator == 1 else value


def case_capacities(
    model: Model,
    network: RequestNetwork,
    circuits: Sequence[tuple[int, int, int]],
    capacities: Iterable[tuple[int, Amount]] = (),
) -> dict[int, tuple[Amount, Amount]]:
    """Effective capacities of the forwarding wires with fewer live circuits or another capacity.

    Each is a pair, from the `a` end of the wire and from its `b` end.

    `network` is that of a request, or `resolved_network(model)`. `capacities` are those of a time run's
    state, which its request does not know. A question asked on a base has them in its `network` already.
    """
    links = model.links
    remaining: dict[int, tuple[Amount, Amount]] = {row: (amount, amount) for row, amount in capacities}
    losses: dict[int, int] = {}
    for row, _, down in circuits:
        losses[row] = losses.get(row, 0) + down
    for row, down in losses.items():
        index = bisect_left(network.link_rows, row)
        if index == len(network.link_rows) or network.link_rows[index] != row:
            continue
        total = sum(item.count for item in links.circuit_carriers(row))
        a, b = remaining.get(row) or (
            model_number(network.capacity.from_a.value_at(index)),
            model_number(network.capacity.from_b.value_at(index)),
        )
        share = Fraction(total - down, total)
        remaining[row] = share * a, share * b
    return remaining


_NOTHING_DRAINED = ActionTargets()


class _CaseCapacities:
    """The whole units of q that each direction can carry in a case. Link i has the places 2i and 2i + 1."""

    def __init__(self, model: Model, network: RequestNetwork, q: Fraction) -> None:
        self.model, self.network, self.q = model, network, q
        self.places: dict[tuple[int, int], int] = {}
        self.of_link: dict[int, tuple[int, int]] = {}
        self.of_node: defaultdict[int, list[int]] = defaultdict(list)
        self.installed: list[Amount] = []
        columns = network.capacity.from_a, network.capacity.from_b
        for i, (link, a, b) in enumerate(zip(network.link_rows, network.a, network.b, strict=True)):
            both = self.of_link[int(link)] = 2 * i, 2 * i + 1
            for place, node, column in zip(both, (int(a), int(b)), columns, strict=True):
                self.places[int(link), node] = place
                self.of_node[node].extend(both)
                self.installed.append(model_number(column.value_at(i)))
        self.units = self._array([amount // q for amount in self.installed])

    @staticmethod
    def _array(units: list[int]) -> UnitCounts:
        return np.array(units, dtype=np.int64 if max(units, default=0) < 2**63 else object)

    def left(
        self,
        case: CaseRows,
        drained: ActionTargets = _NOTHING_DRAINED,
        capacities: Iterable[tuple[int, Amount]] = (),
    ) -> UnitCounts:
        """The units that a case and a hard drain leave. An open direction needs at least one."""
        changed = {
            place: amount
            for link, pair in case_capacities(self.model, self.network, case.circuits, capacities).items()
            for place, amount in zip(self.of_link[link], pair, strict=True)
        }
        units = self.units.copy()
        if changed:
            values = [amount // self.q for amount in changed.values()]
            units = units if max(values) < 2**63 else units.astype(object)
            units[list(changed)] = values
        closed = [
            *(
                place
                for node in (*case.nodes, *case.drop_nodes, *drained.nodes)
                for place in self.of_node[node]
            ),
            *(
                place
                for link in (*case.links, *case.drop_links, *drained.links)
                for place in self.of_link.get(link, ())
            ),
            *(
                self.places[edge]
                for edge in (*case.edges, *case.drop_edges, *drained.edges)
                if edge in self.places
            ),
        ]
        empty = units == 0
        units[closed] = 0
        empty[closed] = False
        for place in map(int, empty.nonzero()[0]):
            if amount := changed.get(place, self.installed[place]):
                link = int(self.network.link_rows[place // 2])
                sender = int((self.network.a, self.network.b)[place % 2][place // 2])
                raise refuse(
                    "range",
                    f"link {self.model.links.identity(link)} has a capacity of {number_text(amount)} from "
                    f"{self.model.nodes.addresses[sender]!r}, less than one unit of {number_text(self.q)}",
                    self.model.link_capacity_place(link, sender),
                    elements=(self.model.links.addresses[link],),
                )
        return units


class OpenCapacities:
    """The capacities that the cases of one network and quantum leave, as `open_capacities` gives them."""

    def __init__(self, model: Model, network: RequestNetwork, q: Amount) -> None:
        if q <= 0:
            raise ValueError(f"q: a quantum must be positive, not {q}")
        self._links = network.link_rows
        self._model, self._q = model, Fraction(q)
        self._capacities = _CaseCapacities(model, network, self._q)

    def left(
        self,
        case: CaseRows,
        *,
        drained: ActionTargets | None = None,
        capacities: Iterable[tuple[int, Amount]] = (),
    ) -> tuple[tuple[Amount, Amount], ...]:
        """Return the pair of capacities that one case leaves to each forwarding link."""
        amounts = tuple(capacities)
        rows = row_positions([row for row, _ in amounts], len(self._model.links), "capacities")
        if unknown := sorted(set(rows) - set(map(int, self._links))) if rows else ():
            raise ValueError(f"capacities: rows {unknown} are not forwarding links")
        if len(set(rows)) != len(rows):
            raise ValueError("capacities: give each link one capacity")
        for _, amount in amounts:
            if type(amount) not in (int, Fraction) or amount < 0:
                raise ValueError(f"capacities: {amount!r} is no exact capacity of zero or more")
        units: list[int] = self._capacities.left(case, drained or _NOTHING_DRAINED, amounts).tolist()
        rates = {count: whole_amount(count * self._q) for count in set(units)}
        sides = [rates[count] for count in units]
        return tuple(zip(sides[::2], sides[1::2], strict=True))


def open_capacities(
    model: Model,
    network: RequestNetwork,
    case: CaseRows,
    q: Amount,
    *,
    drained: ActionTargets | None = None,
    capacities: Iterable[tuple[int, Amount]] = (),
) -> tuple[tuple[Amount, Amount], ...]:
    """Return the capacity that each forwarding link leaves to traffic in a case, as a placement counts it.

    There is a pair for each of `network.link_rows`, from the `a` end of the link and from its `b` end.
    `max_utilization` divides the load of a direction by this capacity. It has whole units of the quantum `q`,
    rounded down. It is zero where the case takes down, or lets drop its traffic, the direction, its link or
    one of its ends, and where a hard drain, `drained`, does.

    `network` and `capacities` are those of `case_capacities`. An open direction with less than one unit is
    refused. To read several cases, make one `OpenCapacities` and ask it for each.
    """
    return OpenCapacities(model, network, q).left(case, drained=drained, capacities=capacities)


class FullestReader:
    """Compare the loads of a case with its capacities, and find again the direction that it fills most.

    Among equal shares the first direction in address order stands for the case.
    """

    def __init__(self, model: Model, network: RequestNetwork, q: Fraction) -> None:
        self.model = model
        self.capacities = _CaseCapacities(model, network, q)
        self.places = self.capacities.places

    @cached_property
    def rank(self) -> NDArray[np.int64]:
        links, nodes = self.model.links.addresses, self.model.nodes.addresses
        orders = [(address_order(links[link]), address_order(nodes[node])) for link, node in self.places]
        ranks = {order: i for i, order in enumerate(sorted(set(orders)))}
        return np.array([ranks[order] for order in orders], dtype=np.int64)

    def left(self, case: CaseRows, drained: ActionTargets) -> UnitCounts:
        """The units of capacity that a case and a hard drain leave, in the order of `places`."""
        return self.capacities.left(case, drained)

    def check_loads(self, loads: UnitCounts, units: UnitCounts, at: str) -> None:
        """Refuse a load above the capacity that its case leaves. Both are in the order of `places`."""
        over: list[int] = (loads > units).nonzero()[0].tolist()
        if over:
            place = over[0]
            link, node = list(self.places)[place]
            load, link_text = cast(Amount, loads[place]), self.model.links.identity(link)
            raise ValueError(
                f"{at} has a load of {number_text(load)} on link {link_text} "
                f"from {self.model.nodes.addresses[node]!r}, above its capacity of {units[place]}, "
                f"in units of {number_text(self.capacities.q)}"
            )

    def check(
        self,
        stated: Fullest | None,
        loads: UnitCounts | None,
        units: UnitCounts,
        at: str,
        *,
        whole: bool = True,
    ) -> None:
        """Refuse a fullest direction that the capacities of its case, or its loads if known, contradict.

        `whole` is false if `loads` can leave out directions that carry traffic.
        """
        if stated is None:
            if units.any():
                raise ValueError(f"{at} has capacity but no fullest direction")
            return
        place = self.places.get(stated.edge)
        if place is None:
            raise ValueError(f"{at} names a fullest direction that the network does not have")
        if stated.capacity <= 0 or stated.capacity != units[place]:
            raise ValueError(
                f"{at} gives {stated.capacity} units of capacity to its fullest direction, "
                f"which has {units[place]}"
            )
        if not 0 <= stated.load <= stated.capacity:
            raise ValueError(
                f"{at} gives its fullest direction a load of {stated.load} units, "
                f"which has {stated.capacity} units of capacity"
            )
        if not 0 <= stated.ties < len(units.nonzero()[0]):
            raise ValueError(f"{at} has fewer other directions than share its fullest direction's share")
        if loads is None:
            return
        if not whole:
            if (loads * stated.capacity > stated.load * units.astype(object)).any():
                raise ValueError(f"{at} has a fuller direction than its fullest direction")
        elif not self._is_fullest(place, stated, loads, units):
            raise ValueError(f"{at} has another load or another fullest direction than it states")

    def _is_fullest(self, place: int, stated: Fullest, loads: UnitCounts, units: UnitCounts) -> bool:
        if loads[place] != stated.load:
            return False
        able = units.nonzero()[0]
        shares = loads[able].astype(np.float64) / units[able]
        near: list[int] = able[shares >= shares.max() * (1 - 1e-9)].tolist()
        keys = {i: (Fraction(int(loads[i]), int(units[i])), -int(self.rank[i])) for i in near}
        first = max(keys.values())
        ties = sum(share == first[0] for share, _ in keys.values()) - 1
        # Wires that one link makes from a node to several others share an address and a sender.
        return keys.get(place) == first and stated.ties == ties

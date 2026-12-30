"""Warnings about routing facts that no routing of the model reads."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from ._columns import State
from ._question_reading import written_field
from ._records import Place
from ._routing import routing_mask
from ._time_facts import OPEN_R_TIMERS, fact_place

if TYPE_CHECKING:
    from ._model import Model
    from ._tables import Table


@dataclass(frozen=True, slots=True)
class UnreadField:
    """A routing fact that is written where no routing of the model reads it."""

    code: ClassVar[str] = "unread-field"
    place: Place
    record: str
    """The first of the nodes or domains that write the fact in vain."""
    field: str
    others: int
    """How many more nodes or domains do."""
    needs: tuple[str, ...]
    """The routings that read the field."""

    @property
    def message(self) -> str:
        needs = " or ".join(self.needs)
        if self.field == "asn":
            more = f" and {self.others} more node{'s' * (self.others > 1)}" if self.others else ""
            return (
                f"No routing reads asn of {self.record!r}{more}. "
                "Only a domain with routing: bgp that holds the node does"
            )
        more = f" and {self.others} more domain{'s' * (self.others > 1)}" if self.others else ""
        return f"No routing reads {self.field} of {self.record!r}{more}. Only {needs} on the same domain does"

    def __str__(self) -> str:
        return f"{self.place}: {self.message}"


_OPEN_R = ("routing: open_r", "igp: open_r")
_DOMAIN_READERS: Mapping[str, tuple[str, ...]] = {
    "spf_delay": ("routing: shortest_paths", "routing: open_r", "igp"),
    "decision_delay": ("routing: bgp",),
    "controller_period": ("a centralized_te mesh",),
    "controller_delay": ("a centralized_te mesh",),
    **dict.fromkeys(OPEN_R_TIMERS, _OPEN_R),
}


def _domain_readers(model: Model, row: int) -> frozenset[str]:
    """What of a domain reads timers, in the words of _DOMAIN_READERS."""
    found: set[str] = set()
    forwarding = written_field(model.domains, row, "forwarding")
    if isinstance(forwarding, Mapping):
        found.add(f"routing: {forwarding.get('routing')}")
        if (igp := forwarding.get("igp")) is not None:
            found |= {"igp", f"igp: {igp}"}
    meshes = written_field(model.domains, row, "meshes")
    if isinstance(meshes, Mapping) and any(
        isinstance(mesh, Mapping) and mesh.get("routing") == "centralized_te" for mesh in meshes.values()
    ):
        found.add("a centralized_te mesh")
    return frozenset(found)


def unread_warnings(model: Model) -> Iterator[UnreadField]:
    """The AS numbers and the timers that the routing of the model leaves unread, one warning for a field."""
    nodes, domains = model.nodes, model.domains
    readers = {row: _domain_readers(model, row) for row in map(int, routing_mask(domains).nonzero()[0])}
    stated = _stated_rows(nodes, "asn")
    if stated:
        routers = domains.relation("routers")
        for row, found in readers.items():
            if "routing: bgp" in found:
                stated.difference_update(map(int, routers.targets_at(row)))
        yield from _unread(model, nodes, "asn", stated, ("routing: bgp",))
    for field_name, needs in _DOMAIN_READERS.items():
        rows = {
            row
            for row in _stated_rows(domains, field_name)
            if readers.get(row, frozenset()).isdisjoint(needs)
        }
        yield from _unread(model, domains, field_name, rows, needs)


def _stated_rows(table: Table, name: str) -> set[int]:
    column = table.get_column(name)
    return set() if column is None else set(map(int, (column.state == State.STATED).nonzero()[0]))


def _unread(
    model: Model, table: Table, name: str, rows: set[int], needs: tuple[str, ...]
) -> Iterator[UnreadField]:
    if rows:
        first = min(rows)
        yield UnreadField(
            fact_place(model, table, first, name), table.addresses[first], name, len(rows) - 1, needs
        )

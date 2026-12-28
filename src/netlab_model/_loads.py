"""Select link directions and hold their loads over a time run."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

from ._columns import FlagColumn, ReferenceColumn
from ._grammar import address_order
from ._records import RecordValue, Refusal, Refused, owned_value, refuse
from ._result_outputs import whole_count
from ._routing import routing_mask

if TYPE_CHECKING:
    from ._model import Model
    from ._placement import RequestNetwork, ScopeKey

Exact = int | Fraction


class LoadDirection(NamedTuple):
    """One sending side of a wire, by the addresses of its link, sender and receiver."""

    link: str
    from_: str
    to: str


class LoadInterval(NamedTuple):
    """A direction's traffic and capacity from ``start`` until just before ``end``."""

    start: Exact
    end: Exact
    value: Exact
    capacity: Exact


class LossInterval(NamedTuple):
    """Loss rate from ``start`` until just before ``end``."""

    start: Exact
    end: Exact
    value: Exact


@dataclass(frozen=True, slots=True)
class LoadLoss:
    """Loss of one cause and priority at exactly one output, input or router."""

    cause: str
    priority: int
    intervals: tuple[LossInterval, ...]
    out: int | None = None
    in_: int | None = None
    at: str | None = None


@dataclass(frozen=True, slots=True)
class LoadRoster:
    """A scope's selected directions in address order."""

    scope: ScopeKey
    directions: tuple[LoadDirection, ...]

    def record(self) -> dict[str, object]:
        """Write the roster as an answers document does."""
        kind, address = self.scope
        return {
            "scope": {"kind": kind, "address": address},
            "directions": [{"link": key.link, "from": key.from_, "to": key.to} for key in self.directions],
        }


@dataclass(frozen=True, slots=True)
class LoadSeries:
    """One run's intervals for each direction of the study's roster, in roster order."""

    scope: ScopeKey
    directions: tuple[tuple[LoadInterval, ...], ...]
    loop_intervals: tuple[tuple[Exact, Exact], ...] = ()
    loss: tuple[LoadLoss, ...] | None = None


@dataclass(frozen=True, slots=True)
class LoadSizeLimit:
    """The limit that a question's load series exceeded, and the run in which it did.

    `context` is that run's context, or its model and question alone when the roster exceeded the limit.
    """

    name: str
    value: int
    unit: str
    context: Mapping[str, RecordValue]
    reason: Literal["size_limit"] = field(init=False, default="size_limit")
    advice: str = field(init=False, default="List fewer links in loads")

    def __post_init__(self) -> None:
        for label, text in (("name", self.name), ("unit", self.unit)):
            if type(cast(object, text)) is not str or not text.strip():
                raise ValueError(f"load size limit {label}: expected nonempty text, got {text!r}")
        object.__setattr__(self, "value", whole_count(self.value, "load size limit value"))
        if not isinstance(cast(object, self.context), Mapping):
            raise ValueError(f"load size limit context: expected a mapping, got {self.context!r}")
        object.__setattr__(self, "context", owned_value(self.context))


def _written_links(loads: object) -> tuple[str, ...]:
    if not isinstance(loads, tuple) or not all(
        isinstance(name, str) for name in cast(tuple[object, ...], loads)
    ):
        raise refuse("type", f"loads: write True, False or a tuple of link addresses, not {loads!r}")
    links = cast(tuple[str, ...], loads)
    if not links:
        raise refuse("range", "loads: list at least one link address, or write False")
    repeated = tuple(name for name, count in Counter(links).items() if count > 1)
    if repeated:
        raise refuse("stated-twice", f"loads: list {', '.join(map(repr, repeated))} once", elements=repeated)
    return links


def _routing_domain(model: Model, network: RequestNetwork) -> str:
    """The address of the one routing domain, which must hold every router."""
    names = tuple(model.domains.address(routing_mask(model.domains).nonzero()[0]))
    if len(names) != 1:
        found = ", ".join(names) or "none"
        raise refuse("no-forwarding", f"loads need exactly one routing domain, found {found}", elements=names)
    (domain,) = network.routing_domains
    outside = tuple(model.nodes.address(sorted(set(map(int, network.leaves)) - set(domain.nodes))))
    if outside:
        raise refuse(
            "no-forwarding",
            f"loads need every router in routing domain {names[0]!r}; it leaves out {', '.join(outside)}",
            elements=outside,
        )
    return names[0]


def _wire_sides(model: Model) -> dict[str, list[LoadDirection]]:
    """Both directions of each wire of the model, by the address of its link."""
    nodes = model.nodes.addresses
    rows = cast(FlagColumn, model.links.column("forwards")).values.nonzero()[0]
    ends = (cast(ReferenceColumn, model.links.column(end)).targets for end in ("end_a", "end_b"))
    # Several wires can share one link address, so an address selects both sides of each.
    sides: dict[str, list[LoadDirection]] = {}
    for row, a, b in zip(rows, *(end[rows] for end in ends), strict=True):
        link, first, second = model.links.addresses[int(row)], nodes[int(a)], nodes[int(b)]
        sides.setdefault(link, []).extend(
            (LoadDirection(link, first, second), LoadDirection(link, second, first))
        )
    return sides


def every_direction(model: Model) -> frozenset[LoadDirection]:
    """The directions of all wires, which a selection of all links has."""
    return frozenset(side for sides in _wire_sides(model).values() for side in sides)


def bind_loads(model: Model, network: RequestNetwork, loads: object) -> tuple[LoadRoster, ...] | None:
    if loads is False:
        return None
    listed = None if loads is True else _written_links(loads)
    domain = _routing_domain(model, network)
    # Read the wires and their ends from the model, since a request's network can be replaced.
    sides = _wire_sides(model)
    links = tuple(sides) if listed is None else listed
    if unknown := [link for link in links if link not in sides]:
        raise Refused(
            [
                Refusal(
                    "name-does-not-resolve",
                    f"loads: no wire has the link address {link!r}. Write the exact address, "
                    "with the index of a counted member",
                    elements=(link,),
                )
                for link in unknown
            ]
        )
    directions = sorted(
        (side for link in links for side in sides[link]), key=lambda side: tuple(map(address_order, side))
    )
    ambiguous = tuple(dict.fromkeys(left.link for left, right in pairwise(directions) if left == right))
    if ambiguous:
        raise refuse(
            "names-two",
            f"loads: {', '.join(map(repr, ambiguous))} names several wires between the same ends",
            elements=ambiguous,
        )
    return (LoadRoster(("domain", domain), tuple(directions)),)


def check_roster(network: RequestNetwork, scopes: tuple[LoadRoster, ...] | None) -> None:
    """Check a study's roster by binding its links to the request's network again."""
    if scopes is None:
        return
    if not all(
        isinstance(cast(object, roster), LoadRoster)
        and all(isinstance(cast(object, key), LoadDirection) for key in roster.directions)
        for roster in scopes
    ):
        raise ValueError("write each scope as the LoadRoster that bind_loads returns")
    links = tuple(dict.fromkeys(key.link for roster in scopes for key in roster.directions))
    # A roster without directions is right only for a network without wires.
    if network.bind_loads(links or True) != scopes:
        raise ValueError("the roster differs from the one bind_loads returns for its links")


def _check_exact(amounts: tuple[object, ...], what: str) -> None:
    for value in amounts:
        if type(value) is not int and type(value) is not Fraction:
            raise ValueError(f"{what}: expected integers or Fraction values, got {value!r}")


def check_series_types(loads: tuple[LoadSeries, ...] | None) -> None:
    """Check that a run's series holds typed rows of exact numbers.

    A document writes fractions as text, so its own checks cannot tell a text amount from an exact one.
    """
    for series in loads or ():
        if not isinstance(cast(object, series), LoadSeries) or not all(
            type(part) is tuple for part in (loads, series.scope, series.directions, series.loop_intervals)
        ):
            raise ValueError("write each scope's loads as a LoadSeries of tuples")
        for i, intervals in enumerate(series.directions):
            if type(intervals) is not tuple:
                raise ValueError(f"direction {i}: write its intervals as a tuple")
            for row in intervals:
                if not isinstance(cast(object, row), LoadInterval):
                    raise ValueError(f"direction {i}: write each interval as a LoadInterval, not {row!r}")
                _check_exact(row, f"direction {i}")
        for period in series.loop_intervals:
            if type(period) is not tuple:
                raise ValueError(f"loop intervals: write each as a (start, end) tuple, not {period!r}")
            _check_exact(period, "loop intervals")
        if series.loss is None:
            continue
        if type(series.loss) is not tuple:
            raise ValueError("loss: write the rows as a tuple")
        for i, loss in enumerate(series.loss):
            if not isinstance(cast(object, loss), LoadLoss) or type(loss.intervals) is not tuple:
                raise ValueError(f"loss/{i}: write a LoadLoss with a tuple of intervals")
            for interval in loss.intervals:
                if not isinstance(cast(object, interval), LossInterval):
                    raise ValueError(f"loss/{i}: write each interval as a LossInterval")
                _check_exact(interval, f"loss/{i}")

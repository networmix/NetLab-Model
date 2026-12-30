"""Find links without a physical route between the ends of cut carriers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Set
from dataclasses import dataclass
from functools import cache
from itertools import repeat
from typing import TYPE_CHECKING, ClassVar, cast

from ._columns import PhysicalEndsColumn, ReferenceColumn
from ._physical import inside
from ._records import Place

if TYPE_CHECKING:
    from ._failures import FailureSet
    from ._model import Model


@dataclass(frozen=True, slots=True)
class UnroutedLinkWarning:
    """A link between the ends of a cut carrier, without a physical route."""

    code: ClassVar[str] = "unrouted-inter-site-link"
    place: Place
    record: str
    count: int = 1
    examples: tuple[str, ...] = ()

    @property
    def message(self) -> str:
        if self.count > 1:
            names = ", ".join(map(repr, self.examples))
            return (
                f"{self.count} links between the ends of cut carriers have no physical "
                f"route, including {names}. For each link that uses a carrier, write it in via"
            )
        return (
            f"Link {self.record!r} has no physical route for a carrier cut to disable. "
            "If it uses a carrier, write it in via"
        )

    def __str__(self) -> str:
        return f"{self.place}: {self.message}"


def _carrier_cuts(model: Model, ends: PhysicalEndsColumn) -> set[int]:
    """Carriers that a declared failure set or a policy mode with a weight can cut, by name or in a domain."""
    failures = model.failures
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    contained = model.domains.relation("contains_physical")
    carriers = (ends.first >= 0) & (ends.second >= 0)
    result: set[int] = set()

    def cut(failure: FailureSet) -> None:
        if failure.kind not in ("physical", "domains") or failure.amount == 0:
            return
        # An element with the weight 0 is never picked, and one with the chance 0 never fails.
        likely = failure.weights or failure.chances or repeat(1)
        for row, weight in zip(map(int, failure.pool), likely, strict=False):
            if weight:
                rows = [row] if failure.kind == "physical" else contained.targets_at(row).tolist()
                result.update(carrier for carrier in rows if carriers[carrier])

    for row in range(len(failures)):
        role = failures.value("failure_kind", row)
        if role == "set":
            cut(records.sets[row])
        elif role == "policy":
            for mode in records.policies[row].modes:
                if mode.weight > 0:
                    for item in mode.failures:
                        cut(records.sets[item] if isinstance(item, int) else item)
    return result


def unrouted_link_warnings(model: Model) -> Iterator[UnroutedLinkWarning]:
    """Find unbound links that join the opposite ends of cut carriers."""
    from ._failure_effects import FailureEffects

    if not len(model.physical) or not len(model.failures):
        return
    physical = model.physical
    ends = cast("PhysicalEndsColumn", physical.effective("ends").value)
    cuts = _carrier_cuts(model, ends)
    if not cuts:
        return
    parents = cast("ReferenceColumn", physical.column("holder")).targets
    affected = FailureEffects(model).shared(("physical", row) for row in cuts).physical
    opposite: dict[int, set[int]] = defaultdict(set)
    for row in affected:
        a, b = int(ends.first[row]), int(ends.second[row])
        if a >= 0 and b >= 0:
            opposite[a].add(b)
            opposite[b].add(a)

    @cache
    def holders(place: int) -> frozenset[int]:
        found: set[int] = set()
        while place >= 0:
            found.add(place)
            place = int(parents[place])
        return frozenset(found)

    within: dict[int, set[int]] = defaultdict(set)
    for end in opposite:
        for place in holders(end):
            within[place].add(end)

    @cache
    def nearby_ends(place: int) -> Set[int]:
        return (holders(place) & opposite.keys()) | within.get(place, set())

    @cache
    def across(left: int, right: int) -> bool:
        # As in Model's via check, either place may contain the other.
        return any(
            inside(parents, right, end) or inside(parents, end, right)
            for start in nearby_ends(left)
            for end in opposite[start]
        )

    links = model.links
    forwards = links.column("forwards")
    runs = links.relation("runs_over")
    locations = cast("ReferenceColumn", model.nodes.effective("location").value).targets
    first = cast("ReferenceColumn", links.column("end_a")).targets
    second = cast("ReferenceColumn", links.column("end_b")).targets
    addresses = links.column("address")
    count = 0
    examples: list[int] = []
    for row in range(len(links)):
        if not forwards.value_at(row) or len(runs.targets_at(row)):
            continue
        left, right = int(locations[int(first[row])]), int(locations[int(second[row])])
        if left >= 0 and right >= 0 and left != right and across(min(left, right), max(left, right)):
            count += 1
            if count <= 3:
                examples.append(row)
    if examples:
        first_row = examples[0]
        yield UnroutedLinkWarning(
            model.place(int(addresses.place[first_row])),
            links.addresses[first_row],
            count,
            tuple(links.addresses[row] for row in examples),
        )

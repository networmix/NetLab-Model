"""Count the elements in and out of service, and read the limits on how many may be out together."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from math import ceil, floor
from typing import TYPE_CHECKING, Literal, cast

from ._columns import FlagColumn, NumericColumn, ReferenceColumn, State
from ._grammar import share
from ._question_reading import written_field
from ._records import RecordValue, Refusal, Refused, refuse
from ._selection import leaf_rows
from ._time_facts import fact_place

if TYPE_CHECKING:
    from ._consequences import Consequences, Effect, Picked

Source = Literal["failures", "maintenance", "health"]
LimitKind = Literal["nodes", "links", "domains"]
# A leaf node, a forwarding link or a physical element: what fails or drains on its own.
Leaf = tuple[str, int]
Leaves = tuple[Leaf, ...]

SOURCES: tuple[Source, ...] = ("failures", "maintenance", "health")
_LIMIT_KINDS: tuple[LimitKind, ...] = ("nodes", "links", "domains")


@dataclass(frozen=True, slots=True)
class AvailabilityLimit:
    """How many `kind` elements of a domain may be out of service together."""

    domain: str
    kind: LimitKind
    max_unavailable: int
    counts: frozenset[Source] = dataclass_field(default=frozenset(SOURCES), compare=False, repr=False)
    members: tuple[Leaves, ...] = dataclass_field(default=(), compare=False, repr=False)


def at_least(amount: int | str, size: int) -> int:
    """The members a written minimum asks for. A share rounds up."""
    return ceil(share(amount) * size) if isinstance(amount, str) else int(amount)


def at_most(amount: int | str, size: int) -> int:
    """The members a written maximum allows. A share rounds down."""
    return floor(share(amount) * size) if isinstance(amount, str) else int(amount)


class Elements:
    """What an element holds, down to the leaves that fail or drain on their own."""

    def __init__(self, consequences: Consequences) -> None:
        self.model = consequences.model
        self._consequences = consequences
        self._leaf = cast(FlagColumn, self.model.nodes.column("is_leaf")).values
        self._node_end = cast(NumericColumn, self.model.nodes.column("subtree_end")).ints

    def inside(self, kind: str, row: int, wanted: str) -> set[int]:
        """The `wanted` rows inside an element. A node has inside it the links at it and at what it holds."""
        if kind == "domains":
            return set(map(int, self.model.domains.relation(f"contains_{wanted}").targets_at(row)))
        if kind == "links":
            return self._held_links([row]) - {row} if wanted == "links" else set()
        held = range(row, int(self._node_end[row]))
        if wanted == "nodes":
            return set(held[1:])
        if wanted != "links":
            return set()
        attached = {link for node in held for link in self._consequences.node_links.get(node, ())}
        return self._held_links(attached)

    def _held_links(self, rows: Iterable[int]) -> set[int]:
        found, pending = set[int](), list(rows)
        while pending:
            if (row := pending.pop()) not in found:
                found.add(row)
                pending.extend(self._consequences.held_links.get(row, ()))
        return found

    def lowest(self, kind: str, rows: Iterable[int]) -> tuple[int, ...]:
        """Drop each holder that stands beside something it holds, so that nothing counts twice."""
        chosen = set(rows)
        if kind == "nodes":
            order = sorted(chosen)
            return tuple(
                row
                for row, after in zip(order, (*order[1:], len(self._leaf)))
                if after >= self._node_end[row]
            )
        if kind == "links":
            holders = cast(NumericColumn, self.model.links.column("held_by")).ints
            above = set[int]()
            for row in chosen:
                while (row := int(holders[row])) >= 0 and row not in above:
                    above.add(row)
            return tuple(sorted(chosen - above))
        if kind == "domains":
            return tuple(sorted(row for row in chosen if not chosen & self.inside(kind, row, kind)))
        return tuple(sorted(chosen))

    def leaves(self, kind: str, row: int) -> Leaves:
        """The leaves whose state decides the element's own: it is up while any of them is."""
        if kind == "nodes":
            return tuple(("nodes", leaf) for leaf in leaf_rows(self.model.nodes, (row,)))
        if kind == "links":
            return tuple(
                ("links", link) for link in sorted(self._consequences.forwarding_links((row,))) or (row,)
            )
        if kind == "physical":
            return (("physical", row),)
        nodes = [node for node in sorted(self.inside(kind, row, "nodes")) if self._leaf[node]]
        # A link at one of the domain's nodes goes out of service with it, so only the others decide.
        attached = {link for node in nodes for link in self._consequences.node_links.get(node, ())}
        links = self._consequences.forwarding_links(self.inside(kind, row, "links")) - attached
        if nodes or links:
            return (*(("nodes", node) for node in nodes), *(("links", link) for link in sorted(links)))
        return tuple(("physical", item) for item in sorted(self.inside(kind, row, "physical")))

    def members(self, kind: str, row: int) -> tuple[Leaves, ...]:
        """The elements a bound speaks of when it selects none: the element itself, or a domain's leaves."""
        if kind != "domains":
            return (self.leaves(kind, row),)
        return tuple(
            (leaf,)
            for part in ("nodes", "links", "physical")
            for leaf in self._leaf_kind(part, self.inside(kind, row, part))
        )

    def _leaf_kind(self, kind: str, rows: set[int]) -> list[Leaf]:
        if kind == "nodes":
            return [(kind, row) for row in sorted(rows) if self._leaf[row]]
        if kind == "links":
            return [(kind, row) for row in sorted(self._consequences.forwarding_links(rows))]
        return [(kind, row) for row in sorted(rows)]

    def limited(self, domain: int, kind: LimitKind) -> tuple[Leaves, ...]:
        """The members a domain's limit counts: leaf nodes, forwarding links, or its direct domains."""
        if kind != "domains":
            return tuple((leaf,) for leaf in self._leaf_kind(kind, self.inside("domains", domain, kind)))
        domains = self.model.domains
        holders = cast(ReferenceColumn, domains.column("holder")).targets
        held = set(map(int, (holders == domain).nonzero()[0]))
        direct = held.union(map(int, domains.relation("domains").targets_at(domain)))
        return tuple(self.leaves("domains", row) for row in sorted(direct))


def out_of_service(*effects: Effect | None) -> set[Leaf]:
    """The leaves that the effects touch. A link counts when either direction does."""
    found: set[Leaf] = set()
    for effect in effects:
        if effect is not None:
            found.update(("nodes", row) for row in effect.nodes)
            found.update(("links", row) for row in effect.links)
            found.update(("links", row) for row, _ in effect.edges)
            found.update(("physical", row) for row in effect.physical)
    return found


class Census:
    """How many members of each pool are out. A member is out when all its leaves are."""

    def __init__(self, pools: Iterable[Sequence[Leaves]]) -> None:
        self._members: list[tuple[int, int]] = []
        self._at: dict[Leaf, list[int]] = defaultdict(list)
        for pool, members in enumerate(pools):
            for leaves in members:
                for leaf in leaves:
                    self._at[leaf].append(len(self._members))
                self._members.append((pool, len(leaves)))

    def out(self, leaves: Iterable[Leaf]) -> Counter[int]:
        hits = Counter(member for leaf in leaves for member in self._at.get(leaf, ()))
        return Counter(
            self._members[member][0] for member, n in hits.items() if n == self._members[member][1]
        )

    def touched(self, leaves: Iterable[Leaf]) -> set[int]:
        """The pools with a member that has any of the leaves."""
        return {self._members[member][0] for leaf in leaves for member in self._at.get(leaf, ())}


class Occupancy:
    """The same count, changed by one task at a time. Each task brings and takes away its leaves."""

    def __init__(self, limits: Sequence[AvailabilityLimit]) -> None:
        self._caps = [limit.max_unavailable for limit in limits]
        self._census = Census(limit.members for limit in limits)
        self._held: Counter[Leaf] = Counter()
        self._hits: Counter[int] = Counter()
        self._out: Counter[int] = Counter()

    def _change(self, leaves: Iterable[Leaf], step: int) -> bool:
        census, fits = self._census, True
        for leaf in leaves:
            before = self._held[leaf]
            self._held[leaf] = before + step
            if (before > 0) == (before + step > 0):
                continue
            for member in census._at.get(leaf, ()):  # pyright: ignore[reportPrivateUsage]
                pool, size = census._members[member]  # pyright: ignore[reportPrivateUsage]
                was = self._hits[member] == size
                self._hits[member] += step
                if was != (self._hits[member] == size):
                    self._out[pool] += step
                    fits &= self._out[pool] <= self._caps[pool]
        return fits

    def add(self, leaves: Iterable[Leaf]) -> bool:
        """Occupy the leaves and say whether every limit still holds. Otherwise leave the count as it was."""
        leaves = tuple(leaves)
        if self._change(leaves, 1):
            return True
        self.remove(leaves)
        return False

    def remove(self, leaves: Iterable[Leaf]) -> None:
        self._change(leaves, -1)


class Taken:
    """The leaves that tasks take out of service, alone and together.

    Tasks on physical elements can take more together than each alone, such as a link with one circuit on
    each of two cables. All other consequences of a set of tasks are those of its tasks.
    """

    def __init__(self, consequences: Consequences, causes: Sequence[Picked]) -> None:
        self._consequences = consequences
        self._causes = causes
        effects = [consequences.effects((cause,))[0] for cause in causes]
        self.alone = [tuple(out_of_service(effect)) for effect in effects]
        self.physical = frozenset(i for i, effect in enumerate(effects) if effect.physical)

    def together(self, tasks: Iterable[int]) -> Leaves:
        """All that these tasks on physical elements take together."""
        return tuple(out_of_service(self._consequences.effects(self._causes[i] for i in tasks)[0]))

    def everything(self) -> set[Leaf]:
        found = {leaf for leaves in self.alone for leaf in leaves}
        return found.union(self.together(sorted(self.physical))) if self.physical else found

    def free(self, census: Census, binding: set[int], enough: int) -> int:
        """Count tasks, up to `enough`, of which every set leaves the binding limits alone."""
        found, physical = 0, list[int]()
        for i, leaves in enumerate(self.alone):
            if found == enough:
                break
            if binding & census.touched(leaves):
                continue
            if i in self.physical and binding:
                if binding & census.touched(self.together((*physical, i))):
                    continue
                physical.append(i)
            found += 1
        return found


def allowed_sets(taken: Taken, occupancy: Occupancy) -> Iterator[tuple[int, ...]]:
    """Yield each set of tasks that keeps every limit. A set that breaks one stays broken as tasks join it."""
    yield ()
    tasks = taken.alone
    stack: list[int] = []
    held: list[Leaves] = []
    physical: list[int] = []
    i = 0
    while i < len(tasks) or stack:
        if i == len(tasks):
            i = stack.pop()
            occupancy.remove(held.pop())
            if i in taken.physical:
                physical.pop()
        else:
            joint = i in taken.physical and physical
            leaves = taken.together((*physical, i)) if joint else tasks[i]
            if occupancy.add(leaves):
                stack.append(i)
                held.append(leaves)
                if i in taken.physical:
                    physical.append(i)
                yield tuple(stack)
        i += 1


def read_limits(elements: Elements) -> tuple[AvailabilityLimit, ...]:
    """The limits of every domain, in domain order and then nodes, links, domains."""
    model = elements.model
    domains = model.domains
    column = domains.get_column("max_unavailable")
    if column is None:
        return ()
    limits: list[AvailabilityLimit] = []
    issues: list[Refusal] = []
    for row in map(int, (column.state == State.STATED).nonzero()[0]):
        value = cast(Mapping[str, RecordValue], written_field(domains, row, "max_unavailable"))
        name = domains.addresses[row]
        counts = frozenset(cast(tuple[Source, ...], value.get("counts", SOURCES)))
        kinds: list[LimitKind] = [kind for kind in _LIMIT_KINDS if kind in value]
        try:
            if not kinds:
                raise refuse(
                    "presence",
                    f"Domain {name!r}: max_unavailable must limit nodes, links or domains",
                    fact_place(model, domains, row, "max_unavailable"),
                    elements=(name,),
                )
            for kind in kinds:
                if not (members := elements.limited(row, kind)):
                    raise refuse(
                        "selection-finds-nothing",
                        f"Domain {name!r} limits {kind} but contains none",
                        fact_place(model, domains, row, "max_unavailable", (kind,)),
                        elements=(name,),
                    )
                count = at_most(cast(int | str, value[kind]), len(members))
                limits.append(AvailabilityLimit(name, kind, count, counts, members))
        except Refused as error:
            issues.extend(error.refusals)
    if issues:
        raise Refused(issues)
    return tuple(limits)

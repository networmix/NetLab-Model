"""Order declaration computations by their possible reads and writes."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain
from typing import Generic, TypeVar

from ._field_rules import equipment_fields
from ._patterns import (
    MemberIndices,
    Pattern,
    canonical_term,
    fixed_shape,
    overlaps,
    pattern_key,
    terms,
    variable,
)
from ._records import CountingForm, Entry, Refusal, Refused, StepIndex
from ._schema import field_steps

PopulationAlias = Callable[[str, Pattern], Pattern | None]
FieldPath = tuple[str | int | float, ...]
_Provider = TypeVar("_Provider")
_Bucket = dict[tuple[bool, ...] | None, list[tuple[Pattern, _Provider]]]


_Coordinate = int | str | tuple[int, int]
_Key = tuple[_Coordinate, ...]


def _step_key(index: StepIndex | MemberIndices) -> _Key | None:
    # Nonliteral coordinates stay eligible for every key of the same step name.
    if index is None or isinstance(index, MemberIndices):
        return None
    key: list[_Coordinate] = []
    for term in terms(index):
        if isinstance(term, CountingForm) or term == "*" or variable(term):
            return None
        value = canonical_term(term)
        assert not isinstance(value, CountingForm)
        key.append(value[0] if isinstance(value, tuple) and value[0] == value[1] else value)
    return tuple(key) if key else None


@dataclass(slots=True)
class _Interval(Generic[_Provider]):
    low: int
    high: int
    maximum: int
    branch: _Coordinates[_Provider]
    left: _Interval[_Provider] | None
    right: _Interval[_Provider] | None

    @classmethod
    def build(
        cls, entries: list[tuple[tuple[int, int], _Coordinates[_Provider]]], start: int, stop: int
    ) -> _Interval[_Provider] | None:
        if start == stop:
            return None
        mid = (start + stop) // 2
        (low, high), branch = entries[mid]
        left, right = cls.build(entries, start, mid), cls.build(entries, mid + 1, stop)
        maximum = max(high, high if left is None else left.maximum, high if right is None else right.maximum)
        return cls(low, high, maximum, branch, left, right)

    def matching(self, low: int, high: int) -> Iterator[_Coordinates[_Provider]]:
        if low > self.maximum:
            return
        if self.left is not None:
            yield from self.left.matching(low, high)
        if self.low <= high:
            if low <= self.high:
                yield self.branch
            if self.right is not None:
                yield from self.right.matching(low, high)


@dataclass(slots=True)
class _Coordinates(Generic[_Provider]):
    points: dict[int | str, _Coordinates[_Provider]] = field(
        default_factory=lambda: dict[int | str, _Coordinates[_Provider]]()
    )
    ranges: dict[tuple[int, int], _Coordinates[_Provider]] = field(
        default_factory=lambda: dict[tuple[int, int], _Coordinates[_Provider]]()
    )
    prefix: _Prefix[_Provider] | None = None
    _numbers: list[int] | None = None
    _intervals: _Interval[_Provider] | None = None

    def add_coordinate(self, coordinate: _Coordinate) -> _Coordinates[_Provider]:
        if isinstance(coordinate, tuple):
            if coordinate not in self.ranges:
                self.ranges[coordinate] = _Coordinates()
                self._intervals = None
            return self.ranges[coordinate]
        if coordinate not in self.points:
            self.points[coordinate] = _Coordinates()
            if isinstance(coordinate, int):
                self._numbers = None
        return self.points[coordinate]

    def matching_coordinate(self, coordinate: _Coordinate) -> Iterator[_Coordinates[_Provider]]:
        if isinstance(coordinate, tuple):
            low, high = coordinate
            if self._numbers is None:
                self._numbers = sorted(point for point in self.points if isinstance(point, int))
            for i in range(bisect_left(self._numbers, low), bisect_right(self._numbers, high)):
                yield self.points[self._numbers[i]]
        else:
            if (branch := self.points.get(coordinate)) is not None:
                yield branch
            if isinstance(coordinate, str):
                return
            low = high = coordinate
        if self.ranges:
            if self._intervals is None:
                entries = sorted(self.ranges.items(), key=lambda entry: entry[0])
                self._intervals = _Interval[_Provider].build(entries, 0, len(entries))
                assert self._intervals is not None
            yield from self._intervals.matching(low, high)

    def add(self, key: _Key | None) -> _Prefix[_Provider]:
        axis = self
        for coordinate in key or ():
            axis = axis.add_coordinate(coordinate)
        if axis.prefix is None:
            axis.prefix = _Prefix()
        return axis.prefix

    def matching(self, key: _Key | None) -> Iterator[_Prefix[_Provider]]:
        if key is None:
            pending: list[_Coordinates[_Provider]] = [self]
            while pending:
                axis = pending.pop()
                if axis.prefix is not None:
                    yield axis.prefix
                pending.extend(axis.points.values())
                pending.extend(axis.ranges.values())
        else:
            if self.prefix is not None:
                yield self.prefix
            axes = [self]
            for coordinate in key:
                axes = [branch for axis in axes for branch in axis.matching_coordinate(coordinate)]
            for axis in axes:
                if axis.prefix is not None:
                    yield axis.prefix


@dataclass(slots=True)
class _Prefix(Generic[_Provider]):
    children: dict[str, _Coordinates[_Provider]] = field(default_factory=dict[str, _Coordinates[_Provider]])
    exact: _Bucket[_Provider] = field(default_factory=_Bucket[_Provider])
    wildcard: _Bucket[_Provider] = field(default_factory=_Bucket[_Provider])


class PrefixBuckets(Generic[_Provider]):
    """Find possible overlaps before the first wildcard step in each population."""

    def __init__(self) -> None:
        self._root = _Prefix[_Provider]()

    def add(
        self, population: Pattern, shape: tuple[bool, ...] | None, reference: tuple[Pattern, _Provider]
    ) -> None:
        prefix = self._root
        for name, index in population:
            if name in {"*", "**"} or variable(name):
                prefix.wildcard.setdefault(shape, []).append(reference)
                return
            if name not in prefix.children:
                prefix.children[name] = _Coordinates()
            prefix = prefix.children[name].add(_step_key(index))
        prefix.exact.setdefault(shape, []).append(reference)

    def candidates(self, query: Pattern) -> Iterator[_Bucket[_Provider]]:
        prefixes = [self._root]
        for name, index in query:
            if name in {"*", "**"} or variable(name):
                # A wildcard can consume the remainder. The full comparison checks how much it consumes.
                while prefixes:
                    prefix = prefixes.pop()
                    if prefix.exact:
                        yield prefix.exact
                    if prefix.wildcard:
                        yield prefix.wildcard
                    for keys in prefix.children.values():
                        prefixes.extend(keys.matching(None))
                return
            key = _step_key(index)
            following: list[_Prefix[_Provider]] = []
            for prefix in prefixes:
                if prefix.wildcard:
                    yield prefix.wildcard
                if (keys := prefix.children.get(name)) is not None:
                    following.extend(keys.matching(key))
            prefixes = following
        for prefix in prefixes:
            if prefix.exact:
                yield prefix.exact
            if prefix.wildcard:
                yield prefix.wildcard


@dataclass(frozen=True, slots=True)
class Access:
    kind: str
    field: str
    population: Pattern
    map_keys: FieldPath = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "population", pattern_key(self.population))

    @property
    def path(self) -> FieldPath:
        return (*field_steps(self.field), *self.map_keys)


def _reads_resolved_reference(access: Access) -> bool:
    root = field_steps(access.field)[0].removeprefix("relation:")
    return root in equipment_fields(access.kind) or (access.kind == "links" and root == "via")


@dataclass(slots=True)
class Reads:
    """What one reader reads: accesses of its own, and expansions it shares with other readers."""

    statement: Entry
    own: set[Access] = field(default_factory=set[Access])
    shared: set[int] = field(default_factory=set[int])


@dataclass(slots=True)
class Computation:
    operation: str
    kind: str
    statement: Entry
    selector: str
    reads: Reads = field(init=False)
    writes: set[Access] = field(default_factory=set[Access])
    after: set[int] = field(default_factory=set[int])

    def __post_init__(self) -> None:
        self.reads = Reads(self.statement)


class Expansions:
    """Each expanded access, held once: the accesses it adds itself and the expansions it reads in turn."""

    def __init__(self) -> None:
        self.index: dict[Access, int] = {}
        self.own: list[tuple[Access, ...]] = []
        self.shared: list[tuple[int, ...]] = []

    def flat(self, reads: Reads) -> set[Access]:
        """Return every access a reader reaches, directly or through the expansions it shares."""
        found = set(reads.own)
        seen = set(reads.shared)
        pending = list(seen)
        while pending:
            index = pending.pop()
            found.update(self.own[index])
            for inner in self.shared[index]:
                if inner not in seen:
                    seen.add(inner)
                    pending.append(inner)
        return found


def strong_components(
    edges: Sequence[Iterable[int]], predecessors: Sequence[Iterable[int]]
) -> Iterator[set[int]]:
    """Yield strongly connected components, each after the components its `predecessors` lead to."""
    finished: list[int] = []
    seen: set[int] = set()
    for root in range(len(edges)):
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(edges[root]))]
        while stack:
            vertex, children = stack[-1]
            child = next(children, None)
            if child is None:
                finished.append(vertex)
                stack.pop()
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(edges[child])))
    seen.clear()
    for root in reversed(finished):
        if root in seen:
            continue
        pending = [root]
        component = {root}
        seen.add(root)
        while pending:
            for vertex in predecessors[pending.pop()]:
                if vertex not in seen:
                    component.add(vertex)
                    seen.add(vertex)
                    pending.append(vertex)
        yield component


class _Writers:
    """Find the steps whose writes an access may read.

    The writes of a field are indexed when an access to that field is first looked up.
    """

    def __init__(self, steps: Sequence[Computation], alias: PopulationAlias | None = None) -> None:
        self._alias = alias
        self._ranges: dict[tuple[str, FieldPath], PrefixBuckets[int]] = defaultdict(PrefixBuckets)
        self._descendants: dict[tuple[str, FieldPath], set[FieldPath]] = defaultdict(set)
        self._exact: dict[tuple[str, FieldPath, Pattern], list[tuple[Pattern, int]]] = defaultdict(list)
        self._claims: dict[tuple[str, FieldPath], list[tuple[Access, FieldPath, int]]] = defaultdict(list)
        for writer, step in enumerate(steps):
            for claim in step.writes:
                parts = claim.path
                self._claims[claim.kind, parts[:1]].append((claim, parts, writer))

    def _index(self, claims: Iterable[tuple[Access, FieldPath, int]]) -> None:
        for claim, parts, writer in claims:
            record = (claim.population, writer)
            shape = fixed_shape(claim.population)
            self._ranges[claim.kind, parts].add(claim.population, shape, record)
            if shape is not None:
                self._exact[claim.kind, parts, claim.population].append(record)
            for end in range(1, len(parts)):
                self._descendants[claim.kind, parts[:end]].add(parts)

    def of(self, need: Access) -> Iterator[int]:
        """Yield each writer of what the access reads; a writer can come more than once."""
        # A writer may represent other populations. Query those names in
        # addition to the original pattern, which can still match other rows.
        yield from self._matching(need.kind, need.path, need.population)
        if self._alias is not None and (alias := self._alias(need.kind, need.population)) is not None:
            yield from self._matching(need.kind, need.path, alias)

    def _matching(self, kind: str, parts: FieldPath, query: Pattern) -> Iterator[int]:
        self._index(self._claims.pop((kind, parts[:1]), ()))
        shape = fixed_shape(query)
        paths = self._descendants.get((kind, parts), set()) | {
            parts[:end] for end in range(1, len(parts) + 1)
        }
        for path in paths:
            by_name = self._ranges.get((kind, path))
            if by_name is None:
                continue
            if shape is not None:
                for _, writer in self._exact.get((kind, path, query), ()):
                    yield writer
            for bucket in by_name.candidates(query):
                for indexed, candidates in bucket.items():
                    if (
                        shape is not None
                        and indexed is not None
                        and (shape == indexed or len(shape) != len(indexed))
                    ):
                        continue
                    for population, writer in candidates:
                        if overlaps(query, population):
                            yield writer


class Order:
    """Steps in levels: a step comes after every step whose writes it may read.

    `levels` gives the levels already known of steps that read nothing here.
    """

    def __init__(
        self,
        steps: Iterable[Computation],
        expansions: Expansions,
        literals: frozenset[int] = frozenset(),
        alias: PopulationAlias | None = None,
        levels: Mapping[int, int] | None = None,
    ) -> None:
        self.steps = tuple(steps)
        self._expansions = expansions
        count = len(self.steps)
        first = count + len(expansions.own)
        # One vertex per step, then one per expansion, then one per access that several of them read
        # directly. `before` lists what each vertex comes after: a step or an expansion comes after the
        # expansions it reads and the writers of the accesses it adds itself; an access with several
        # readers keeps its writers once, on a vertex of its own that its readers come after.
        readers = Counter(chain.from_iterable(step.reads.own for step in self.steps))
        readers.update(chain.from_iterable(expansions.own))
        several = (need for need, uses in readers.items() if uses > 1)
        shared = {need: first + vertex for vertex, need in enumerate(several)}
        del readers
        writers = _Writers(self.steps, alias)

        def prior(own: Iterable[Access], expanded: Iterable[int]) -> list[int]:
            found = [count + index for index in expanded]
            for need in own:
                vertex = shared.get(need)
                if vertex is None:
                    found.extend(writers.of(need))
                else:
                    found.append(vertex)
            return found

        before = [[*step.after, *prior(step.reads.own, step.reads.shared)] for step in self.steps]
        before.extend(map(prior, expansions.own, expansions.shared))
        before.extend(list(dict.fromkeys(writers.of(need))) for need in shared)
        after: list[list[int]] = [[] for _ in before]
        for vertex, earlier in enumerate(before):
            for source in earlier:
                after[source].append(vertex)
        # A step's depth is its level. The depth of an expansion or a shared access is the lowest level
        # of a step that reads it.
        depth = [0] * len(before)
        for index, level in (levels or {}).items():
            depth[index] = level
        # Propagate dependence on a rule, computed family or conditional
        # selection along the very edges used for cycle detection and order.
        dynamic = [i not in literals for i in range(count)] + [False] * (len(before) - count)
        none: frozenset[str] = frozenset()
        link_fields = [none] * len(before)
        reference_reads = [False] * len(before)
        known: dict[frozenset[str], frozenset[str]] = {}
        cyclic: list[list[int]] = []
        for component in strong_components(after, before):
            lowest = 0
            dependent = False
            names: set[str] = set()
            reads_reference = False
            for vertex in component:
                lowest = max(lowest, depth[vertex])
                dependent |= dynamic[vertex]
                if vertex < first:
                    own = self.steps[vertex].reads.own if vertex < count else expansions.own[vertex - count]
                    names.update(access.field for access in own if access.kind == "links")
                    reads_reference = reads_reference or any(map(_reads_resolved_reference, own))
                for earlier in before[vertex]:
                    if earlier in component:
                        continue
                    dependent |= dynamic[earlier]
                    if earlier < count:
                        lowest = max(lowest, depth[earlier] + 1)
                    else:
                        lowest = max(lowest, depth[earlier])
                        names.update(link_fields[earlier])
                        reads_reference |= reference_reads[earlier]
            members = sorted(vertex for vertex in component if vertex < count)
            if members and (len(component) > 1 or members[0] in before[members[0]]):
                # A cycle through a step is refused, so nothing reads the depth or fields set below.
                cyclic.append(members)
            fields = known.setdefault(frozenset(names), frozenset(names)) if names else none
            for vertex in component:
                dynamic[vertex] = dependent
                depth[vertex] = lowest
                link_fields[vertex] = fields
                reference_reads[vertex] = reads_reference
        self._depth = depth[:count]
        self._link_fields = link_fields[:count]
        self._reference_reads = reference_reads[:count]
        self._cycles = [self._cycle(members, writers) for members in sorted(cyclic)]
        # Diagnostic step numbers and origins used above refer to the full
        # declaration order. Only dependent steps need an execution slot.
        self.fixed = {
            i: depth[i]
            for i in sorted(literals)
            if not dynamic[i] and not reference_reads[i] and not self._cycles
        }
        if self.fixed:
            keep = [i for i in range(count) if i not in self.fixed]
            self.steps = tuple(self.steps[i] for i in keep)
            self._depth = [depth[i] for i in keep]
            self._link_fields = [link_fields[i] for i in keep]
            self._reference_reads = [reference_reads[i] for i in keep]

    def _cycle(self, members: list[int], writers: _Writers) -> Refusal:
        inside = set(members)
        descriptions: list[str] = []
        places = dict.fromkeys(self.steps[index].statement.place for index in members)
        for reader in members:
            step = self.steps[reader]
            fields: dict[int, set[str]] = {writer: set() for writer in step.after if writer in inside}
            for need in self._expansions.flat(step.reads):
                for writer in writers.of(need):
                    if writer in inside:
                        fields.setdefault(writer, set()).add(f"{need.kind}.{need.field}")
            for writer in sorted(fields):
                names = ", ".join(sorted(fields[writer])) or self.steps[writer].operation
                descriptions.append(f"{step.selector} reads {names} from {self.steps[writer].selector}")
        return Refusal("cycle", "dependency cycle: " + "; ".join(descriptions), tuple(places))

    def levels(self) -> tuple[tuple[int, ...], ...]:
        """Return the steps of each level in index order, or refuse the dependency cycles."""
        if self._cycles:
            raise Refused(self._cycles)
        levels: list[list[int]] = [[] for _ in range(max(self._depth, default=-1) + 1)]
        for index, depth in enumerate(self._depth):
            levels[depth].append(index)
        return tuple(map(tuple, levels))

    def reads(self, index: int) -> set[Access]:
        """Return every access the step reads."""
        return self._expansions.flat(self.steps[index].reads)

    def link_fields(self, index: int) -> frozenset[str]:
        """Return the names of the link fields the step reads."""
        return self._link_fields[index]

    def reads_reference(self, index: int) -> bool:
        """Check for equipment or carrier reads without flattening the shared graph."""
        return self._reference_reads[index]

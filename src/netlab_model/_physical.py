"""Effective physical endpoints, chain lengths and course checks."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import cast

import numpy as np

from ._columns import (
    Effective,
    ExactValues,
    Ints,
    NumberPath,
    NumericColumn,
    PhysicalEndsColumn,
    PlaceIndex,
    ReferenceColumn,
    Relation,
    State,
    absent_numbers,
    constant,
    immutable,
    pooled_places,
    source_kinds,
)
from ._integer_text import exact_decimal_text, model_number
from ._layout import Layout, RowsFill, nearest_sources, stated_sources
from ._records import Entry, Number, Place, Refusal, Refused, SegmentNames, refuse
from ._tables import Table

Exact = int | Fraction
Pair = tuple[int, int]
Bundle = tuple[int, ...]


def exact_column(values: Mapping[int, Number], marks: Ints, missing: State) -> NumericColumn:
    size = len(marks)
    empty = absent_numbers(size)
    if not values:
        return replace(empty, state=constant(missing, size, np.uint8), place=marks)
    states = np.full(size, missing, dtype=np.uint8)
    integers = empty.ints.copy()
    floats = empty.floats
    paths = empty.path.copy()
    codes = np.full(size, -1, dtype=np.int32)
    pool: dict[Exact, int] = {}
    for row, value in values.items():
        states[row] = State.STATED
        if isinstance(value, float):
            if not floats.flags.writeable:
                floats = floats.copy()
            floats[row] = value
            paths[row] = NumberPath.BINARY64
        elif -(2**63) <= value < 2**63 and (isinstance(value, int) or value.denominator == 1):
            integers[row] = int(value)
            paths[row] = NumberPath.INT64
        else:
            codes[row] = pool.setdefault(value, len(pool))
            paths[row] = NumberPath.EXACT
    return replace(
        empty,
        state=immutable(states, np.uint8),
        place=marks,
        path=immutable(paths, np.uint8),
        ints=immutable(integers, np.int64),
        floats=immutable(floats, np.float64),
        exact=ExactValues(immutable(codes, np.int32), tuple(pool)) if pool else empty.exact,
    )


def bundles(values: list[Bundle]) -> Relation:
    pool: dict[Bundle, int] = {}
    shared: dict[int, int] = {}
    codes: list[int] = []
    for value in values:
        if not value:
            codes.append(-1)
            continue
        identity = id(value)
        if (code := shared.get(identity)) is None:
            code = pool.setdefault(value, len(pool))
            shared[identity] = code
        codes.append(code)
    return pooled_places(tuple(pool), immutable(codes, np.int64), compact=True)


def inside(parents: Ints, row: int, root: int) -> bool:
    while row >= 0 and row != root:
        row = int(parents[row])
    return row >= 0


def encloses(parents: Ints, outer: Pair, inner: Pair) -> bool:
    a, b = outer
    x, y = inner

    def matches(root: int, end: int) -> bool:
        return root < 0 or end < 0 or inside(parents, end, root)

    return (matches(a, x) and matches(b, y)) or (matches(a, y) and matches(b, x))


class PhysicalKinds:
    """Classify each physical row from its declarations and resolved references."""

    def __init__(self, physical: Table, nodes: Table) -> None:
        self.table = physical
        self.references = tuple(
            cast(ReferenceColumn, column)
            for column in (physical.column("end_a"), physical.column("end_b"), nodes.column("location"))
        )
        resolved = physical.get_effective("ends")
        if resolved is None:
            self.carrier = np.zeros(len(physical), dtype=np.bool_)
        else:
            ends = cast(PhysicalEndsColumn, resolved.value)
            self.carrier = (ends.first >= 0) & (ends.second >= 0)

    def check_places(self, fill: RowsFill, refusals: list[Refusal]) -> None:
        for column, label in zip(self.references, ("end", "end", "location"), strict=True):
            rows = column.targets >= 0
            invalid = self.carrier[column.targets[rows]]
            for mark, target in dict.fromkeys(
                zip(column.place[rows][invalid], column.targets[rows][invalid])
            ):
                name = self.table.addresses[int(target)]
                message = (
                    "location must name a physical place"
                    if label == "location"
                    else f"a physical end names a line {name!r}"
                )
                refusals.append(Refusal("wrong-kind", message, (fill.places.place(int(mark)),), (name,)))


def check_measured_delays(
    physical: Table, kinds: PhysicalKinds, places: PlaceIndex, refusals: list[Refusal]
) -> None:
    """A measurement covers at least the measurements it replaces."""
    delay = cast(NumericColumn, physical.column("delay"))
    segments = physical.relation("segments")
    for row in map(int, (delay.state == State.STATED).nonzero()[0]):
        name = physical.addresses[row]
        site = places.place(int(delay.place[row]))
        if not kinds.carrier[row]:
            refusals.append(
                Refusal("wrong-kind", f"{name}: delay needs a physical element with ends", (site,), (name,))
            )
            continue
        inside: Exact = 0
        pending = list(map(int, segments.targets_at(row)))
        while pending:
            piece = pending.pop()
            if delay.state[piece] == State.STATED:
                inside += model_number(delay.value_at(piece))
            else:
                pending.extend(map(int, segments.targets_at(piece)))
        stated = model_number(delay.value_at(row))
        if stated < inside:
            refusals.append(
                Refusal(
                    "rule-refused",
                    f"{name}: stated delay {exact_decimal_text(stated)} is less than "
                    f"{exact_decimal_text(inside)} measured inside it",
                    (site,),
                    (name,),
                )
            )


@dataclass(frozen=True, slots=True)
class _DelayPiece:
    rows: tuple[int, ...]
    length: Exact | None
    coefficient: Exact | None
    measured: Exact | None = None


class PhysicalDelays:
    """Resolve exact delay over physical rows, preserving measured pieces and open lengths."""

    def __init__(self, physical: Table, place: Callable[[int], Place]) -> None:
        self.table, self.place = physical, place
        self.parents = cast(ReferenceColumn, physical.column("holder")).targets
        self.segments = physical.relation("segments")
        self.length = cast(NumericColumn, physical.column("length"))
        self.effective_length = cast(NumericColumn, physical.effective("length").value)
        self.measured = cast(NumericColumn, physical.column("delay"))
        self.rate = cast(NumericColumn, physical.column("delay_per_length"))
        self.rate_sources = nearest_sources(self.parents, stated_sources(self.rate.place))
        self.delays: dict[int, Exact | Refusal] = {}

    def at(self, row: int) -> Exact | Refusal:
        if row not in self.delays:
            try:
                self.delays[row] = self._sum(row)
            except Refused as error:
                (self.delays[row],) = error.refusals
        return self.delays[row]

    def _refuse(self, rule: str, rows: tuple[int, ...], detail: str) -> Refused:
        names = tuple(self.table.address(rows))
        marks = self.table.column("place").place
        return refuse(
            rule,
            f"{', '.join(names)}: {detail}",
            *(self.place(int(marks[row])) for row in rows),
            elements=names,
        )

    def _take(self, row: int, column: NumericColumn) -> Exact | None:
        return model_number(column.value_at(row)) if row >= 0 and column.state[row] == State.STATED else None

    def _sum(self, row: int) -> Exact:
        total: Exact = 0
        for piece in self._unfold(row):
            if piece.measured is not None:
                total += piece.measured
            elif piece.length is None:
                raise self._refuse(
                    "missing-fact",
                    piece.rows,
                    "write its length or delay, or the length of a chain that contains it",
                )
            elif piece.coefficient is None:
                raise self._refuse("missing-fact", piece.rows, "write its delay_per_length or delay")
            else:
                total += piece.length * piece.coefficient
        return total

    def _unfold(self, root: int) -> list[_DelayPiece]:
        pieces: list[_DelayPiece] = []
        pending: list[tuple[int, int | None, Exact | None]] = [(root, None, None)]
        while pending:
            row, start, inherited_rate = pending.pop()
            length = self._take(row, self.length)
            chain = self.segments.state[row] == State.STATED
            if start is not None:
                if chain:
                    assert length is not None
                    pieces[start:] = self._close(row, pieces[start:], length, inherited_rate)
                else:
                    own = self._take(row, self.rate)
                    assert own is not None
                    for i in range(start, len(pieces)):
                        piece = pieces[i]
                        if piece.measured is None:
                            pieces[i] = replace(piece, coefficient=own)
                        elif piece.coefficient != own:
                            name = self.table.addresses[row]
                            raise self._refuse(
                                "missing-rule",
                                piece.rows,
                                f"measured for another medium; state the delay of {name}",
                            )
                continue
            rate = self._take(int(self.rate_sources[row]), self.rate)
            if (measured := self._take(row, self.measured)) is not None:
                pieces.append(_DelayPiece((row,), self._take(row, self.effective_length), rate, measured))
            elif chain:
                if length is not None:
                    pending.append((row, len(pieces), inherited_rate))
                pending.extend(
                    (int(child), None, inherited_rate) for child in reversed(self.segments.targets_at(row))
                )
            elif length is not None:
                pieces.append(_DelayPiece((row,), length, rate))
            elif (parent := int(self.parents[row])) >= 0:
                if (own := self._take(row, self.rate)) is not None:
                    pending.append((row, len(pieces), inherited_rate))
                    if inherited_rate is None:
                        inherited_rate = own
                pending.append((parent, None, inherited_rate))
            else:
                pieces.append(_DelayPiece((row,), None, rate))
        return pieces

    def _close(
        self, row: int, pieces: list[_DelayPiece], length: Exact, inherited_rate: Exact | None
    ) -> list[_DelayPiece]:
        gaps = [p for p in pieces if p.length is None and p.measured is None]
        if not gaps:
            return pieces
        name = self.table.addresses[row]
        known: list[_DelayPiece] = []
        left = length
        for piece in pieces:
            if piece.length is not None:
                known.append(piece)
                left -= piece.length
            elif piece.measured is not None:
                raise self._refuse(
                    "missing-fact",
                    piece.rows,
                    f"write its length to find the remainder of {name}",
                )
        # A held element's stated medium applies to the whole inherited remainder.
        if inherited_rate is not None:
            gaps = [replace(piece, coefficient=inherited_rate) for piece in gaps]
        coefficient = gaps[0].coefficient
        for piece in gaps:
            if piece.coefficient is None:
                raise self._refuse("missing-fact", piece.rows, "write its delay_per_length or delay")
        gap_rows = tuple(r for p in gaps for r in p.rows)
        if any(p.coefficient != coefficient for p in gaps):
            raise self._refuse(
                "missing-fact",
                gap_rows,
                f"the remainder of {name} has different media. Write the length or delay of a gap",
            )
        if left < 0:
            raise self._refuse("rule-refused", (row,), "its length is less than the lengths inside it")
        return [*known, _DelayPiece(gap_rows, left, coefficient)]


class _NamedPlaces:
    def __init__(self, parents: Ints) -> None:
        self.parents = parents
        self.boundary: Ints | None = None

    def fits(self, roots: tuple[int, ...], reached: frozenset[int], place_counts: Ints | None = None) -> bool:
        if not roots:
            return True
        boundary = self.boundary
        if boundary is None:
            # Physical rows are in address order, so each subtree is contiguous.
            boundary = np.arange(1, len(self.parents) + 1, dtype=np.int64)
            for row in range(len(self.parents) - 1, -1, -1):
                parent = int(self.parents[row])
                if parent >= 0 and boundary[parent] < boundary[row]:
                    boundary[parent] = boundary[row]
            self.boundary = boundary
        outer, inner = sorted(roots) if len(roots) == 2 else (roots[0], -1)

        def vacancies(root: int) -> int:
            stop = int(boundary[root])
            size = stop - root if place_counts is None else int(place_counts[stop] - place_counts[root])
            if size > len(reached) + 1:
                return 2
            return size - sum(root <= row < stop for row in reached)

        outer_free = vacancies(outer)
        if inner < 0:
            return outer_free >= 1
        if inner < boundary[outer] and outer_free < 2:
            return False
        return outer_free >= 1 and vacancies(inner) >= 1


def _chain(
    segments: Ints,
    ends: list[Pair | None],
    lengths: list[Number | None],
    parents: Ints,
    outer: Pair | None,
    surveyed: Mapping[int, tuple[Pair, frozenset[int]]] | None = None,
    bounded: set[int] | None = None,
    named_places: _NamedPlaces | None = None,
    open_options: set[tuple[int, ...]] | None = None,
) -> tuple[tuple[Pair, ...], Exact | None, frozenset[int]]:
    """Keep only the two free ends of each still possible orientation."""
    walks: tuple[Pair, ...] = ((-1, -1),)
    seen_parts: set[int] = set()
    seen_ends: dict[int, int] = {}
    surveyed = {} if surveyed is None else surveyed
    single = surveyed.get(int(segments[0])) if len(segments) == 1 else None
    shared = None if single is None else single[1]
    first_bound = False
    last_bound = False
    total: Exact = 0
    decimals: dict[float, int] = {}
    known = True

    for i, part in enumerate(cast(list[int], segments.tolist())):
        if part in seen_parts:
            return (), None, frozenset()
        seen_parts.add(part)
        length = lengths[part]
        if length is None:
            known = False
        elif known:
            if isinstance(length, float):
                decimals[length] = decimals.get(length, 0) + 1
            else:
                total += model_number(length)
        bound = bounded is not None and part in bounded
        if i == 0:
            first_bound = bound
        if (course := surveyed.get(part)) is not None:
            (a, b), reached = course
        else:
            a, b = ends[part] or (-1, -1)
            reached = () if bound else (a, b)
        if a >= 0 and a == b:
            return (), None, frozenset()
        required_joint = -1
        for end in reached if shared is None else ():
            if end < 0:
                continue
            if (previous := seen_ends.get(end)) is None:
                seen_ends[end] = i
                continue
            # Two occurrences must be the same joint between consecutive pieces.
            # Three occurrences branch. Two pieces with both ends in common form a ring.
            if previous != i - 1 or required_joint >= 0:
                return (), None, frozenset()
            required_joint = end
            seen_ends[end] = -1
        if required_joint >= 0 and len(walks) == 1:
            # One orientation remains and the next piece shares a known joint.
            start, last = walks[0]
            if last != required_joint or last not in (a, b):
                return (), None, frozenset()
            walks = ((start, b if last == a else a),)
        else:
            orientations = ((a, b), (b, a))
            walks = tuple(
                dict.fromkeys(
                    (start if i else joint, other)
                    for start, last in walks
                    for joint, other in orientations
                    if (joint == last == required_joint)
                    or (
                        required_joint < 0
                        and (
                            joint < 0
                            or last < 0
                            or joint == last
                            or bound
                            and inside(parents, last, joint)
                            or last_bound
                            and inside(parents, joint, last)
                        )
                    )
                )
            )
        if not walks:
            return (), None, frozenset()
        last_bound = bound
    places = shared if shared is not None else frozenset(seen_ends)
    if outer is not None:
        left, right = outer
        kept: dict[Pair, None] = {}

        def fits(root: int, end: int, bound: bool) -> bool:
            return end < 0 or inside(parents, end, root) or bound and inside(parents, root, end)

        for a, b in walks:
            for x, y in ((left, right), (right, left)):
                if not fits(x, a, first_bound) or not fits(y, b, last_bound):
                    continue
                roots = tuple(root for root, end in ((x, a), (y, b)) if end < 0)
                if roots:
                    if named_places is None:
                        named_places = _NamedPlaces(parents)
                    if not named_places.fits(roots, places):
                        continue
                kept[a, b] = None
                if open_options is not None:
                    open_options.add(roots)
        walks = tuple(kept)
    if first_bound or last_bound:
        # A compatible bound allows the endpoint but does not survey it.
        walks = tuple(dict.fromkeys((-1 if first_bound else a, -1 if last_bound else b) for a, b in walks))
    if known:
        for amount, copies in decimals.items():
            total += model_number(amount) * copies
    return walks, total if known else None, places


class Geometry:
    """Read each row's effective endpoints and length once."""

    def __init__(self, physical: Table, fill: RowsFill, layout: Layout) -> None:
        self.table = physical
        self.fill = fill
        self.layout = layout
        self.parents = cast(ReferenceColumn, physical.column("holder")).targets
        self.named_places = _NamedPlaces(self.parents)
        self.open_checks: dict[int, tuple[set[tuple[int, ...]], frozenset[int]]] = {}
        self.segments = physical.relation("segments")
        self.segment_marks = self.segments.places
        self.raw_length = cast(NumericColumn, physical.column("length"))
        self.length_statements = physical._statement_places("length", self.raw_length.place)  # pyright: ignore[reportPrivateUsage]
        a, b = (cast(ReferenceColumn, physical.column(name)).targets for name in ("end_a", "end_b"))
        self.written = [
            (left, right) if left >= 0 and right >= 0 else None
            for left, right in zip(a.tolist(), b.tolist(), strict=True)
        ]
        n = len(physical)
        self.ends: list[Pair | None] = [None] * n
        self.lengths: list[Number | None] = [None] * n
        self.sum: list[Exact | None] = [None] * n
        self.free: list[Pair | None] = [None] * n
        self.surveyed: dict[int, tuple[Pair, frozenset[int]]] = {}
        self.bounded: set[int] = set()
        self.partial_courses: set[int] = set()
        self.partial_uses: dict[int, tuple[int, ...]] = {}
        self.end_marks: list[Bundle] = [()] * n
        self.length_marks: list[Bundle] = [()] * n
        self.end_source = np.full(n, -1, dtype=np.int64)
        self.length_source = np.full(n, -1, dtype=np.int64)
        self.states = np.zeros((3, n), dtype=np.uint8)
        self.refusals: list[Refusal] = []
        rings = cast(list[int], ((a >= 0) & (a == b)).nonzero()[0].tolist())
        self.rings: set[int] = set(rings)
        self.invalid_chains = self.rings.copy()
        for row in rings:
            entry = self.entry(row, "ends")
            assert entry is not None
            name = self.table.addresses[row]
            self.refusals.append(
                Refusal("broken-chain", f"{name}: both ends name one place", (entry.place,), (name,))
            )

    def entry(self, row: int, field: str) -> Entry | None:
        return self.fill.statement(int(self.layout.addresses.codes[row]), field)

    def record_place(self, row: int) -> Place:
        return self.fill.places.place(int(self.table.column("place").place[row]))

    def segment_place(self, row: int) -> Place:
        return self.fill.places.place(self.segments.pool[int(self.segment_marks[row])][0])

    def deps(self, phase: int, row: int) -> list[tuple[int, int]]:
        if phase == 0 and self.written[row] is not None:
            return []
        if self.segment_marks[row] >= 0:
            if phase != 2:
                return [(2, row)]
            return [
                (need, part)
                for part in self.segments.targets_at(row).tolist()
                for need in (0, 1)
                if self.states[need, part] != 2
            ]
        parent = int(self.parents[row])
        if parent >= 0 and (phase == 0 or self.raw_length.state[row] != State.STATED):
            return [(phase, parent)]
        return []

    def compute(self, phase: int, row: int) -> None:
        parent = int(self.parents[row])
        has_chain = self.segment_marks[row] >= 0
        if phase == 0:
            if row in self.rings:
                return
            if self.written[row] is not None:
                self.ends[row] = self.written[row]
                self.end_source[row] = row
                self.end_marks[row] = (self.fill.end_place(int(self.layout.addresses.codes[row])),)
            elif has_chain:
                self.ends[row] = self.free[row]
            elif parent >= 0 and self.ends[parent] is not None:
                self.ends[row] = self.ends[parent]
                self.end_source[row] = parent
                self.end_marks[row] = self.end_marks[parent]
        elif phase == 1:
            self.read_length(row, parent, bool(has_chain))
        else:
            self.read_chain(row)

    def read_length(self, row: int, parent: int, has_chain: bool) -> None:
        stated = self.raw_length.state[row] == State.STATED
        if stated:
            written = self.raw_length.value_at(row)
            self.lengths[row] = written
            self.length_source[row] = row
            self.length_marks[row] = tuple(map(int, self.length_statements.targets_at(row)))
            if has_chain and row not in self.invalid_chains:
                parts = self.segments.targets_at(row)
                known_sum = sum(
                    model_number(length)
                    for part in map(int, parts)
                    if (length := self.lengths[part]) is not None
                )
                detail = None
                if self.sum[row] is not None:
                    detail = "Leave out the chain's length, which is the sum of its measured segments"
                elif known_sum > model_number(written):
                    detail = "State a length at least as large as the measured segments"
                if detail is not None:
                    name = self.table.addresses[row]
                    self.refusals.append(
                        Refusal(
                            "rule-refused",
                            f"{name}: {detail}",
                            (self.fill.places.place(int(self.raw_length.place[row])),),
                            (name,),
                        )
                    )
                self.length_marks[row] = tuple(
                    dict.fromkeys((*self.length_marks[row], *self.segment_length_marks(row)))
                )
        elif has_chain:
            self.lengths[row] = self.sum[row]
            self.length_marks[row] = self.segment_length_marks(row)
        elif parent >= 0 and self.lengths[parent] is not None:
            self.lengths[row] = self.lengths[parent]
            self.length_source[row] = parent
            self.length_marks[row] = self.length_marks[parent]

    def segment_length_marks(self, row: int) -> Bundle:
        parts = self.segments.targets_at(row)
        if len(parts) == 1:
            return self.length_marks[int(parts[0])]
        return tuple(
            dict.fromkeys(
                code for part in cast(list[int], parts.tolist()) for code in self.length_marks[part]
            )
        )

    def repeats_course_element(self, parts: Ints) -> bool:
        if len(parts) < 2 or not (self.segment_marks[parts] >= 0).any():
            return False
        pending = cast(list[int], parts.tolist())
        seen: set[int] = set()
        while pending:
            part = pending.pop()
            if part in seen:
                return True
            seen.add(part)
            if self.segment_marks[part] >= 0:
                pending.extend(cast(list[int], self.segments.targets_at(part).tolist()))
        return False

    def read_chain(self, row: int) -> None:
        parts = self.segments.targets_at(row)
        if not len(parts):
            return
        members = cast(list[int], parts.tolist())
        for part in members:
            if part in self.invalid_chains:
                self.invalid_chains.add(row)
                return
        own = None if row in self.rings else self.written[row]
        open_options: set[tuple[int, ...]] | None = None if own is None else set()
        walks, total, places = _chain(
            parts,
            self.ends,
            self.lengths,
            self.parents,
            own,
            self.surveyed,
            self.bounded,
            self.named_places,
            open_options,
        )
        if not walks or self.repeats_course_element(parts):
            self.refusals.append(self.broken_chain(row))
            self.invalid_chains.add(row)
            return
        if partial := tuple(part for part in members if part in self.partial_courses):
            ends = self.ends[partial[0]] if len(members) == 1 else None
            if self.written[row] is None and ends is not None and min(ends) >= 0:
                self.partial_courses.add(row)
            else:
                self.partial_uses[row] = partial
        if open_options and () not in open_options:
            self.open_checks[row] = open_options, places
        a, b = walks[0]
        a = a if all(a in pair for pair in walks) else -1
        b = b if all(b in pair for pair in walks) else -1
        self.free[row], self.sum[row] = ((a, b) if a >= 0 or b >= 0 else None), total
        if all(
            min(self.ends[part] or (-1, -1)) >= 0 and (self.segment_marks[part] < 0 or part in self.surveyed)
            for part in members
        ):
            assert a >= 0 and b >= 0
            self.surveyed[row] = (a, b), places
        else:
            if not places.issubset((a, b)):
                self.partial_courses.add(row)
            if own is not None:
                self.bounded.add(row)
        if own is None:
            if len(parts) == 1:
                self.end_marks[row] = self.end_marks[int(parts[0])]
            else:
                self.end_marks[row] = tuple(
                    dict.fromkeys(code for part in members for code in self.end_marks[part])
                )

    def _length_dependencies(self, phase: int, row: int) -> list[tuple[int, int]]:
        if self.raw_length.state[row] == State.STATED:
            return []
        if self.segment_marks[row] >= 0:
            return [(phase, part) for part in self.segments.targets_at(row).tolist()]
        parent = int(self.parents[row])
        return [(phase, parent)] if parent >= 0 else []

    def _read_length_before_ends(self, _phase: int, row: int) -> None:
        course = self.raw_length.state[row] != State.STATED and self.segment_marks[row] >= 0
        if course:
            targets = cast(list[int], self.segments.targets_at(row).tolist())
            parts = [self.lengths[part] for part in targets]
            if parts and all(part is not None for part in parts):
                self.sum[row] = sum(model_number(part) for part in parts if part is not None)
        self.read_length(row, int(self.parents[row]), bool(course))

    def evaluate(self, *, lengths_only: bool = False) -> None:
        # Independent roots have no inherited inputs or segment suppliers.
        # Their columns can seed the walk, including exact numbers outside int64.
        for code, block in self.fill.flat.items():
            if block.absolute is not None:
                continue
            first = self.fill.groups[code].start
            rows = self.layout.rank[first : first + len(block.names)]
            self.states[1, rows] = 2
            if block.lengths:
                self.length_source[rows] = rows
                for row, value, site in zip(
                    rows.tolist(), block.lengths, self.raw_length.place[rows].tolist(), strict=True
                ):
                    self.lengths[row] = value
                    self.length_marks[row] = (site,)
            if not block.first:
                self.states[0, rows] = 2
            elif self.fill.end_codes:
                for offset, row in enumerate(rows.tolist()):
                    if (
                        (mark := self.fill.end_codes.get(code + offset)) is not None
                        and self.written[row] is not None
                        and row not in self.rings
                    ):
                        self.states[0, row] = 2
                        self.end_source[row] = row
                        self.end_marks[row] = (mark,)
                        self.ends[row] = self.written[row]

        # An end predicate can read arithmetic lengths before the chains can be surveyed.
        phases = (1,) if lengths_only else (0, 1)
        dependencies = self._length_dependencies if lengths_only else self.deps
        compute = self._read_length_before_ends if lengths_only else self.compute
        for row in range(len(self.table)):
            for phase in phases:
                if self.states[phase, row]:
                    continue
                pending = [(phase, row, False)]
                active: list[tuple[int, int]] = []
                while pending:
                    phase, member, ready = pending.pop()
                    if ready:
                        compute(phase, member)
                        self.states[phase, member] = 2
                        active.pop()
                    elif self.states[phase, member] == 1:
                        start = active.index((phase, member))
                        cycle = tuple(dict.fromkeys(i for _, i in active[start:]))
                        self.invalid_chains.update(cycle)
                        names = tuple(self.table.address(cycle))
                        marks = tuple(
                            self.segment_place(i) if self.segment_marks[i] >= 0 else self.record_place(i)
                            for i in cycle
                        )
                        self.refusals.append(
                            Refusal("cycle", f"physical dependency cycle: {', '.join(names)}", marks, names)
                        )
                        return
                    elif not self.states[phase, member]:
                        self.states[phase, member] = 1
                        active.append((phase, member))
                        pending.append((phase, member, True))
                        pending.extend((need, target, False) for need, target in dependencies(phase, member))

    def broken_chain(self, row: int) -> Refusal:
        name = self.table.addresses[row]
        return Refusal(
            "broken-chain",
            f"{name}: segments do not chain between its ends",
            (self.segment_place(row),),
            (name,),
        )

    def check(
        self, kinds: PhysicalKinds, refusals: list[Refusal], segment_assignments: Iterable[Entry]
    ) -> None:
        assignments_by_place: dict[Place, Entry] | None = None
        courses = self.segment_marks >= 0
        for row in courses.nonzero()[0].tolist():
            for i, part in enumerate(cast(list[int], self.segments.targets_at(row).tolist())):
                if not kinds.carrier[part]:
                    whole = self.segment_place(row)
                    entry = self.entry(row, "segments")
                    if entry is None or entry.place != whole:
                        if assignments_by_place is None:
                            assignments_by_place = {item.place: item for item in segment_assignments}
                        entry = assignments_by_place[whole]
                    if isinstance(entry, SegmentNames):
                        place = entry.item_place(i)
                    else:
                        assert isinstance(entry.value, tuple)
                        place = entry.value[i].place
                    name = self.table.addresses[part]
                    refusals.append(
                        Refusal(
                            "wrong-kind",
                            f"a segment names a place {name!r}",
                            (place,),
                            (name,),
                        )
                    )
        if refusals:
            return
        refusals.extend(self.refusals)
        broken: set[int] = set()
        if self.open_checks:
            # A node's location can settle an element's kind after the chain is read.
            prefix = np.empty(len(self.parents) + 1, dtype=np.int64)
            prefix[0] = 0
            (~kinds.carrier).cumsum(dtype=np.int64, out=prefix[1:])
            for row, (options, reached) in self.open_checks.items():
                if not any(self.named_places.fits(roots, reached, prefix) for roots in options):
                    broken.add(row)
                    refusals.append(self.broken_chain(row))
        if self.partial_uses:
            pending = [
                part
                for row, parts in self.partial_uses.items()
                if row not in broken
                for part in parts
                if part not in broken
            ]
            seen: set[int] = set()
            while pending:
                part = pending.pop()
                if part in seen or part in self.surveyed:
                    continue
                seen.add(part)
                if courses[part]:
                    pending.extend(cast(list[int], self.segments.targets_at(part).tolist()))
                elif min(self.ends[part] or (-1, -1)) < 0:
                    refusals.append(
                        Refusal(
                            "presence",
                            "give the segment its ends or take it out of the course",
                            (self.record_place(part),),
                            (self.table.addresses[part],),
                        )
                    )
        children: dict[int, list[int]] = {}
        for row, parent in enumerate(cast(list[int], self.parents.tolist())):
            if parent >= 0:
                children.setdefault(parent, []).append(row)
                pair = self.ends[row]
                if pair is None:
                    continue
                outer = self.ends[parent]
                valid = (
                    encloses(self.parents, outer, pair)
                    if outer is not None
                    else kinds.carrier[parent]
                    or all(end < 0 or inside(self.parents, end, parent) for end in pair)
                )
                if not valid:
                    name = self.table.addresses[row]
                    place = self.entry(row, "ends")
                    mark = place.place if place is not None else self.record_place(row)
                    refusals.append(
                        Refusal(
                            "end-outside-holder", f"{name}: ends lie outside its holder", (mark,), (name,)
                        )
                    )
        for row in courses.nonzero()[0].tolist():
            own = int(self.parents[row])
            for target in cast(list[int], self.segments.targets_at(row).tolist()):
                parent = int(self.parents[target])
                if own >= 0 and own == parent:
                    for child in children.get(target, ()):
                        if kinds.carrier[child]:
                            names = (self.table.addresses[child], self.table.addresses[int(row)])
                            refusals.append(
                                Refusal(
                                    "stated-twice",
                                    f"{names[0]} is held and {names[1]} names its holder",
                                    (self.record_place(child), self.segment_place(row)),
                                    names,
                                )
                            )

    def length_effect(self) -> Effective:
        length_places = immutable([value[0] if value else -1 for value in self.length_marks], np.int64)
        length = exact_column(
            {row: value for row, value in enumerate(self.lengths) if value is not None},
            length_places,
            State.ABSENT,
        )
        return Effective(
            length,
            immutable(self.length_source, np.int64),
            bundles(self.length_marks),
            source_kinds("physical", self.length_source >= 0),
        )

    def publish(self) -> Table:
        end_places = immutable([value[0] if value else -1 for value in self.end_marks], np.int64)
        first = immutable([pair[0] if pair is not None else -1 for pair in self.ends], np.int64)
        second = immutable([pair[1] if pair is not None else -1 for pair in self.ends], np.int64)
        end_values = PhysicalEndsColumn(
            immutable((first >= 0) | (second >= 0), np.uint8), end_places, first, second, self.table.addresses
        )
        return self.table._with_fields(  # pyright: ignore[reportPrivateUsage]
            effective={
                "ends": Effective(
                    end_values,
                    immutable(self.end_source, np.int64),
                    bundles(self.end_marks),
                    source_kinds("physical", self.end_source >= 0),
                ),
                "length": self.length_effect(),
            },
        )

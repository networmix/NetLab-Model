"""Declared population patterns and the bindings they capture."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from math import gcd

from ._members import MemberPartition, MemberSpace, coordinate_key
from ._records import CountingForm, IndexTerm, StepIndex


@dataclass(frozen=True, slots=True)
class MemberIndices:
    coordinates: frozenset[tuple[int | str, ...]]


AddressPattern = tuple[tuple[str, StepIndex], ...]
Pattern = tuple[tuple[str, StepIndex | MemberIndices], ...]
Bindings = Mapping[str, int | str]


def member_step(member: MemberPartition) -> tuple[str, StepIndex | MemberIndices]:
    name, hint = member.step()
    space = member.batch.space
    if space is None or not any(term == "*" for term in terms(hint)):
        return name, hint
    return name, member_indices(space)


def member_indices(space: MemberSpace) -> MemberIndices:
    return MemberIndices(
        frozenset(
            tuple(
                axis.values[int(index)] if axis.index is None else axis.index.keys[int(index)][1]
                for axis, index in zip(space.axes, codes, strict=True)
            )
            for codes in zip(*(axis.codes for axis in space.axes), strict=True)
        )
    )


def display_pattern(pattern: Pattern) -> AddressPattern:
    return tuple((name, None if isinstance(index, MemberIndices) else index) for name, index in pattern)


def terms(index: StepIndex) -> tuple[IndexTerm, ...]:
    return (index,) if isinstance(index, int) else index or ()


def variable(value: object) -> bool:
    return isinstance(value, str) and value.startswith("$")


def canonical_term(term: IndexTerm) -> IndexTerm:
    if isinstance(term, (tuple, CountingForm)) or term == "*" or variable(term):
        return term
    return coordinate_key(term)[1]


def pattern_key(path: Pattern) -> Pattern:
    return tuple(
        (
            name,
            index
            if isinstance(index, MemberIndices)
            else tuple(map(canonical_term, terms(index)))
            if index is not None
            else None,
        )
        for name, index in path
    )


def fixed_shape(pattern: Pattern) -> tuple[bool, ...] | None:
    if all(
        name not in {"*", "**"}
        and not variable(name)
        and not isinstance(index, MemberIndices)
        and all(
            not isinstance(term, (tuple, CountingForm)) and term != "*" and not variable(term)
            for term in terms(index)
        )
        for name, index in pattern
    ):
        return tuple(index is not None for _, index in pattern)
    return None


def _progression(term: IndexTerm) -> tuple[int, int | None, int] | None:
    if isinstance(term, CountingForm):
        ordinal = term.ordinal
        if not isinstance(ordinal, int):
            return (1, term.count_limit, 1) if term.count_limit != 0 else None
        limit = term.count_limit
        if ordinal < 1:
            return None
        if term.cyclic:
            if ordinal > term.size or limit is not None and ordinal > limit:
                return None
            return ordinal, limit, term.size
        start = (ordinal - 1) * term.size + 1
        end = start + term.size - 1
        if limit is not None and start > limit:
            return None
        return start, end if limit is None else min(end, limit), 1
    if isinstance(term, tuple):
        return term[0], term[1], 1
    return (term, term, 1) if isinstance(term, int) else None


def _intersect(a: IndexTerm, b: IndexTerm) -> bool:
    if a == "*" or b == "*" or variable(a) or variable(b):
        return True
    a, b = canonical_term(a), canonical_term(b)
    if not isinstance(a, CountingForm) and not isinstance(b, CountingForm):
        if isinstance(a, tuple):
            if isinstance(b, tuple):
                return a[0] <= b[1] and b[0] <= a[1]
            return isinstance(b, int) and a[0] <= b <= a[1]
        if isinstance(b, tuple):
            return isinstance(a, int) and b[0] <= a <= b[1]
        return a == b
    if isinstance(a, str) or isinstance(b, str):
        return a == b
    return numeric_intersection(a, b) is not None


def numeric_intersection(a: IndexTerm, b: IndexTerm) -> tuple[int, int | None, int] | None:
    left, right = _progression(a), _progression(b)
    if left is None or right is None:
        return None
    start_a, end_a, step_a = left
    start_b, end_b, step_b = right
    divisor = gcd(step_a, step_b)
    difference = start_b - start_a
    if difference % divisor:
        return None
    period = step_a * (step_b // divisor)
    offset = (difference // divisor * pow(step_a // divisor, -1, step_b // divisor)) % (step_b // divisor)
    first = start_a + step_a * offset
    lower = max(start_a, start_b)
    first += ((lower - first + period - 1) // period) * period
    limits = [end for end in (end_a, end_b) if end is not None]
    last = min(limits) if limits else None
    return (first, last, period) if last is None or first <= last else None


def _member_intersect(a: MemberIndices, b: StepIndex | MemberIndices) -> bool:
    if isinstance(b, MemberIndices):
        return not a.coordinates.isdisjoint(b.coordinates)
    if b is None:
        return bool(a.coordinates)
    tested = terms(b)
    if all(
        not isinstance(value, (tuple, CountingForm)) and value != "*" and not variable(value)
        for value in tested
    ):
        return tuple(map(canonical_term, tested)) in a.coordinates
    return any(
        len(row) == len(tested) and all(_intersect(x, y) for x, y in zip(row, tested, strict=True))
        for row in a.coordinates
    )


def overlaps(left: Pattern, right: Pattern) -> bool:
    pending = [(0, 0)]
    checked: set[tuple[int, int]] = set()
    while pending:
        a, b = pending.pop()
        if (a, b) in checked:
            continue
        checked.add((a, b))
        if a == len(left) and b == len(right):
            return True
        has_a, has_b = a < len(left), b < len(right)
        star_a = has_a and left[a][0] == "**"
        star_b = has_b and right[b][0] == "**"
        if star_a:
            pending.append((a + 1, b))
            if has_b:
                pending.append((a, b + 1))
        if star_b:
            pending.append((a, b + 1))
            if has_a:
                pending.append((a + 1, b))
        if not (has_a and has_b) or star_a or star_b:
            continue
        name_a, index_a = left[a]
        name_b, index_b = right[b]
        if name_a != name_b and "*" not in {name_a, name_b} and not (variable(name_a) or variable(name_b)):
            continue
        if isinstance(index_a, MemberIndices):
            if not _member_intersect(index_a, index_b):
                continue
        elif isinstance(index_b, MemberIndices):
            if not _member_intersect(index_b, index_a):
                continue
        elif index_a is not None and index_b is not None:
            ta, tb = terms(index_a), terms(index_b)
            if len(ta) != len(tb) or not all(_intersect(x, y) for x, y in zip(ta, tb, strict=True)):
                continue
        pending.append((a + 1, b + 1))
    return False


def unbind_index(term: IndexTerm, variables: set[str] | None = None) -> IndexTerm:
    candidate = term.ordinal if isinstance(term, CountingForm) else term
    if (
        isinstance(candidate, str)
        and variable(candidate)
        and (variables is None or candidate[1:] in variables)
    ):
        return replace(term, ordinal=None) if isinstance(term, CountingForm) else "*"
    return term


def unbound_pattern(pattern: AddressPattern) -> AddressPattern:
    return tuple(
        (
            "*" if variable(name) else name,
            tuple(unbind_index(term) for term in terms(index)) if index is not None else None,
        )
        for name, index in pattern
    )


def captures(
    pattern: AddressPattern, address: AddressPattern, bindings: Bindings
) -> Iterator[dict[str, int | str]]:
    def walk(a: int, b: int, known: dict[str, int | str]) -> Iterator[dict[str, int | str]]:
        if a == len(pattern):
            if b == len(address):
                yield known
            return
        name, index = pattern[a]
        if name == "**":
            for end in range(b, len(address) + 1):
                yield from walk(a + 1, end, known)
        elif b < len(address):
            label, actual = address[b]
            if name not in {"*", label} and not variable(name):
                return
            expected, values = terms(index), terms(actual)
            if expected and len(expected) != len(values):
                return
            pairs: list[tuple[IndexTerm, IndexTerm]] = [(name, label)] if variable(name) else []
            if expected:
                pairs.extend(zip(expected, values, strict=True))
            updated = known.copy()
            for want, value in pairs:
                assert isinstance(value, (str, int))
                if isinstance(want, CountingForm) and variable(want.ordinal):
                    if not isinstance(value, int):
                        return
                    ordinal = want.ordinal
                    assert isinstance(ordinal, str)
                    captured = want.number_at(value)
                    if updated.setdefault(ordinal[1:], captured) != captured:
                        return
                elif variable(want):
                    assert isinstance(want, str)
                    prior = updated.setdefault(want[1:], value)
                    if coordinate_key(prior) != coordinate_key(value):
                        return
                elif not _intersect(want, value):
                    return
            yield from walk(a + 1, b + 1, updated)

    yield from walk(0, 0, dict(bindings))

"""Compare resolved addresses and rebind them between table layouts."""

from __future__ import annotations

from collections.abc import Sequence
from math import prod

import numpy as np

from ._addressing import Addresses, LinkAddresses, Pattern
from ._columns import Ints, ReferenceColumn
from ._members import Axis, CoordinateKey, coordinate_key


def _equal_axis(a: Axis | None, b: Axis | None, left: Ints, right: Ints) -> bool:
    if (a is None or isinstance(a.values, range)) and (b is None or isinstance(b.values, range)):
        a_codes = left if a is None else a.codes[left]
        b_codes = right if b is None else b.codes[right]
        return bool((a_codes == b_codes).all())
    if a is None or isinstance(a.values, range):
        assert b is not None
        a_codes = left + 1 if a is None else a.codes[left] + 1
        numbers = np.asarray(
            [
                value if tag == 0 and isinstance(value, int) and value < 2**63 else -1
                for tag, value in map(coordinate_key, b.values)
            ],
            dtype=np.int64,
        )
        return bool((a_codes == numbers[b.codes[right]]).all())
    if b is None or isinstance(b.values, range):
        return _equal_axis(b, a, right, left)
    ranks = {coordinate_key(value): i for i, value in enumerate(a.values)}
    a_ranks = np.asarray([ranks[coordinate_key(value)] for value in a.values], dtype=np.int64)
    b_ranks = np.asarray([ranks.get(coordinate_key(value), -1) for value in b.values], dtype=np.int64)
    return bool((a_ranks[a.codes[left]] == b_ranks[b.codes[right]]).all())


def _equal_pattern(a: Pattern, b: Pattern, left: Ints, right: Ints) -> bool:
    if len(a) != len(b):
        return False
    for i, ((name, width, counted, space), (peer, other_width, other_counted, other_space)) in enumerate(
        zip(a, b, strict=True)
    ):
        if name != peer or counted != other_counted:
            return False
        if counted:
            a_rows = (left // prod(step[1] for step in a[i + 1 :])) % width
            b_rows = (right // prod(step[1] for step in b[i + 1 :])) % other_width
            a_axes = (None,) if space is None else space.axes
            b_axes = (None,) if other_space is None else other_space.axes
            if len(a_axes) != len(b_axes) or not all(
                _equal_axis(x, y, a_rows, b_rows) for x, y in zip(a_axes, b_axes, strict=True)
            ):
                return False
    return True


def same_address_rows(a: Sequence[str], b: Sequence[str], left: Ints, right: Ints) -> bool:
    if a is b:
        return bool((left == right).all())
    if isinstance(a, LinkAddresses) and isinstance(b, LinkAddresses):
        return same_address_rows(a.members, b.members, a.codes[left], b.codes[right])
    if not isinstance(a, Addresses) or not isinstance(b, Addresses):
        return all(a[int(i)] == b[int(j)] for i, j in zip(left, right, strict=True))
    if not len(left):
        return True
    a_codes, b_codes = a.codes[left], b.codes[right]
    if (
        (
            a.patterns is b.patterns
            or (len(left) >= len(a.patterns) and len(left) >= len(b.patterns) and a.patterns == b.patterns)
        )
        and (a_codes == b_codes).all()
        and (a.local[left] == b.local[right]).all()
    ):
        return True
    if (a_codes == a_codes[0]).all() and (b_codes == b_codes[0]).all():
        return _equal_pattern(
            a.patterns[int(a_codes[0])], b.patterns[int(b_codes[0])], a.local[left], b.local[right]
        )
    order = np.lexsort((b_codes, a_codes))  # pyright: ignore[reportUnknownMemberType]
    ax, bx = a_codes[order], b_codes[order]
    starts = np.flatnonzero((ax[1:] != ax[:-1]) | (bx[1:] != bx[:-1])) + 1  # pyright: ignore[reportUnknownMemberType]
    for group in np.split(order, starts):  # pyright: ignore[reportUnknownMemberType]
        if not len(group):
            continue
        first = group[0]
        if not _equal_pattern(
            a.patterns[a_codes[first]],
            b.patterns[b_codes[first]],
            a.local[left[group]],
            b.local[right[group]],
        ):
            return False
    return True


def matching_rows(query: Ints, index: Ints, *, ordered: bool = False) -> Ints:
    """Find fixed-width numeric row keys, retaining requested order and repetitions."""
    if not len(index):
        return np.full(len(query), -1, dtype=np.int64)
    dtype = np.dtype([(f"key{i}", np.int64) for i in range(index.shape[1])])
    keys = np.ascontiguousarray(index).view(dtype).ravel()
    wanted = np.ascontiguousarray(query).view(dtype).ravel()
    order = None if ordered else keys.argsort(kind="stable")
    if order is not None:
        keys = keys[order]
    offsets = keys.searchsorted(wanted)  # pyright: ignore[reportUnknownMemberType]
    candidates = np.minimum(offsets, len(keys) - 1)
    found = (offsets < len(keys)) & (keys[candidates] == wanted)
    rows = np.full(len(query), -1, dtype=np.int64)
    rows[found] = candidates[found] if order is None else order[candidates[found]]
    return rows


def _arity(pattern: Pattern) -> tuple[tuple[str, int], ...]:
    return tuple(
        (name, 0 if not counted else 1 if space is None else len(space.axes))
        for name, _, counted, space in pattern
    )


def matching_addresses(wanted: Addresses, present: Addresses) -> Ints:
    """Align populations using their step names and typed coordinates."""
    shapes: dict[tuple[tuple[str, int], ...], int] = {}
    symbols: dict[CoordinateKey, int] = {}
    arities = [list(map(_arity, pool.patterns)) for pool in (wanted, present)]
    columns = 1 + max((sum(arity for _, arity in shape) for source in arities for shape in source), default=0)

    def coordinate(key: CoordinateKey) -> int:
        tag, value = key
        if tag == 0 and isinstance(value, int) and value < 2**63:
            return value
        return symbols.setdefault(key, -1 - len(symbols))

    def keys(pool: Addresses, kinds: list[tuple[tuple[str, int], ...]]) -> Ints:
        data = np.zeros((len(pool), columns), dtype=np.int64)
        if not len(pool):
            return data
        order = pool.codes.argsort(kind="stable")
        codes = pool.codes[order]
        cuts = (codes[1:] != codes[:-1]).nonzero()[0] + 1
        for rows in np.split(order, cuts):  # pyright: ignore[reportUnknownMemberType]
            pattern_id = int(pool.codes[rows[0]])
            shape = kinds[pattern_id]
            data[rows, 0] = shapes.setdefault(shape, len(shapes))
            part = 1 + sum(arity for _, arity in shape)
            local = pool.local[rows]
            for _, width, counted, space in reversed(pool.patterns[pattern_id]):
                if not counted:
                    continue
                local, index = divmod(local, width)  # pyright: ignore[reportUnknownVariableType]
                if space is None:
                    part -= 1
                    data[rows, part] = index + 1
                else:
                    for axis in reversed(space.axes):
                        part -= 1
                        if isinstance(axis.values, range):
                            data[rows, part] = axis.values.start + axis.values.step * axis.codes[index]
                        else:
                            encoded = np.asarray(
                                [coordinate(coordinate_key(value)) for value in axis.values], dtype=np.int64
                            )
                            data[rows, part] = encoded[axis.codes[index]]
        return data

    return matching_rows(keys(wanted, arities[0]), keys(present, arities[1]))


class RebuildMaps:
    """Shared maps from old row positions to the layouts of the current view."""

    def __init__(self) -> None:
        self._addresses: dict[tuple[Addresses, Addresses], Ints | None] = {}
        self._wires: dict[
            tuple[
                LinkAddresses,
                tuple[ReferenceColumn, ReferenceColumn],
                LinkAddresses,
                tuple[ReferenceColumn, ReferenceColumn],
            ],
            Ints | None,
        ] = {}

    def addresses(self, old: Addresses, new: Addresses) -> Ints | None:
        if old is new:
            return None
        key = old, new
        if key not in self._addresses:
            same = False
            if len(old) == len(new):
                rows = np.arange(len(old), dtype=np.int64)
                same = same_address_rows(old, new, rows, rows)
            self._addresses[key] = None if same else matching_addresses(old, new)
        return self._addresses[key]

    def wires(
        self,
        old: LinkAddresses,
        old_ends: tuple[ReferenceColumn, ReferenceColumn],
        new: LinkAddresses,
        new_ends: tuple[ReferenceColumn, ReferenceColumn],
    ) -> Ints | None:
        key = old, old_ends, new, new_ends
        if key not in self._wires:
            self._wires[key] = self._match_wires(old, old_ends, new, new_ends)
        return self._wires[key]

    def _match_wires(
        self,
        old: LinkAddresses,
        old_ends: tuple[ReferenceColumn, ReferenceColumn],
        new: LinkAddresses,
        new_ends: tuple[ReferenceColumn, ReferenceColumn],
    ) -> Ints | None:
        assert isinstance(old.members, Addresses) and isinstance(new.members, Addresses)
        member = self.addresses(old.members, new.members)
        ends: list[Ints | None] = []
        for source, target in zip(old_ends, new_ends, strict=True):
            a, b = source.target_addresses, target.target_addresses
            assert isinstance(a, Addresses) and isinstance(b, Addresses)
            ends.append(self.addresses(a, b))
        if member is None and all(rows is None for rows in ends) and len(old) == len(new):
            if (old.codes == new.codes).all() and all(
                (a.targets == b.targets).all() for a, b in zip(old_ends, new_ends, strict=True)
            ):
                return None
        members = old.codes if member is None else member[old.codes]
        left, right = (
            part.targets if rows is None else rows[part.targets]
            for part, rows in zip(old_ends, ends, strict=True)
        )
        wanted = np.column_stack((members, np.minimum(left, right), np.maximum(left, right)))  # pyright: ignore[reportUnknownMemberType]
        indexed = np.column_stack((new.codes, new_ends[0].targets, new_ends[1].targets))  # pyright: ignore[reportUnknownMemberType]
        return matching_rows(wanted, indexed, ordered=True)

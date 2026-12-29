"""Index and render frozen row and family addresses."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from types import MappingProxyType
from typing import cast, overload

import numpy as np
from numpy.typing import NDArray

from ._address_resolution import (
    AddressShape,
    ContextRows,
    VariantLookup,
    address_at,
    literal_family,
    merge_context_rows,
    walk_address,
)
from ._arrays import array_views
from ._columns import Family, Ints, immutable
from ._integer_text import decimal_text
from ._members import Axis, MemberSpace
from ._records import Entry, StepIndex
from ._size import admit

Step = tuple[str, int, bool, MemberSpace | None]


Pattern = tuple[Step, ...]


def render(pattern: Pattern, index: int) -> str:
    if len(pattern) == 1 and not pattern[0][2]:
        return pattern[0][0]
    parts: list[str] = []
    for name, width, counted, space in reversed(pattern):
        if counted:
            index, coordinate = divmod(index, width)

            if space is None:
                suffix = f"[{coordinate + 1}]"
            else:
                values = (axis.value(coordinate) for axis in space.axes)
                suffix = "".join(
                    f"[{decimal_text(value) if isinstance(value, int) else value}]" for value in values
                )
            parts.append(name + suffix)
        else:
            parts.append(name)
    return "/".join(reversed(parts))


class _StringSequence(Sequence[str]):
    @cached_property
    def _first_rows(self) -> dict[str, int]:
        render_row = self._renderer()
        rows: dict[str, int] = {}
        for row in range(len(self)):
            rows.setdefault(render_row(row), row)
        return rows

    def __contains__(self, value: object) -> bool:
        if type(value) is str:
            return value in self._first_rows
        return super().__contains__(value)

    def index(self, value: str, start: int = 0, stop: int | None = None) -> int:
        if type(value) is str and type(start) is int and start == 0 and stop is None:
            row = self._first_rows.get(value)
            if row is None:
                raise ValueError
            return row
        if stop is None:
            return super().index(value, start)
        return super().index(value, start, stop)

    @overload
    def __getitem__(self, index: int) -> str: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[str]: ...

    def __getitem__(self, index: int | slice) -> str | Sequence[str]:
        size = len(self)
        if isinstance(index, slice):
            return self._render_rows(range(*index.indices(size)))
        if not -size <= index < size:
            raise IndexError(index)
        return self._renderer()(index)

    def _render_rows(self, rows: Iterable[int]) -> tuple[str, ...]:
        return tuple(map(self._renderer(), rows))

    def _renderer(self) -> Callable[[int], str]:
        raise NotImplementedError


@array_views("codes", "local")
@dataclass(frozen=True, slots=True, eq=False)
class Addresses(_StringSequence):
    patterns: tuple[Pattern, ...]
    codes: NDArray[np.int32]
    local: Ints
    _forest: _Forest | None = field(default=None, init=False, repr=False)

    def __len__(self) -> int:
        return len(self.codes)

    def _renderer(self) -> Callable[[int], str]:
        patterns, codes, local = self.patterns, self.codes, self.local

        def address(row: int) -> str:
            return render(patterns[int(codes[row])], int(local[row]))

        return address

    def match(
        self, parts: tuple[tuple[str, StepIndex], ...], query: Entry, *, label: str = "address"
    ) -> Ints:
        return immutable(self._index().rows(parts, query, label=label), np.int64)

    def literal_rows(self, parts: tuple[tuple[str, StepIndex], ...]) -> Ints | None:
        forest = self._index()
        found = literal_family(forest.roots, None, 1, parts)
        if found is None:
            return None
        group, rows = found
        return immutable(forest.order[forest.starts.item(group.start) + rows.ravel()], np.int64)

    def bound_match(
        self,
        query: Entry,
        bindings: Mapping[str, Axis],
        contexts: int,
        *,
        prefixes: Sequence[tuple[tuple[str, StepIndex], ...]] | None = None,
    ) -> Ints:
        assert query.address is not None
        forest = self._index()
        blocks: list[ContextRows] = []
        for row in range(contexts):
            written = address_at(query, bindings, row)
            assert written.address is not None
            absolute, parts = written.address
            if prefixes is not None and not absolute:
                parts = (*prefixes[row], *parts)
            matched = forest.rows(parts, written)
            if len(matched):
                admit(contexts * len(matched), "reference", query.place)
                blocks.append(ContextRows(matched[None, :], np.asarray([row], dtype=np.int64)))
        return immutable(merge_context_rows(blocks, contexts, query, "reference"), np.int64)

    def _index(self) -> _Forest:
        forest = self._forest
        if forest is None:
            forest = _Forest.from_addresses(self)
            object.__setattr__(self, "_forest", forest)
        return forest


@dataclass(frozen=True, slots=True, eq=False)
class _Branch:
    pattern: Pattern
    width: int
    counted: bool
    space: MemberSpace | None
    start: int = -1
    incomplete: bool = False
    children: Mapping[str, _Branch] = field(default_factory=lambda: dict[str, _Branch]())
    variants: Sequence[_Branch] = field(default_factory=lambda: list[_Branch]())
    variant_lookup: VariantLookup | None = field(default=None, init=False)


@array_views("order", "starts")
@dataclass(frozen=True, slots=True, eq=False)
class _Forest:
    roots: Mapping[str, _Branch]
    order: Ints
    starts: Ints

    @classmethod
    def from_addresses(cls, addresses: Addresses) -> _Forest:
        roots: dict[str, _Branch] = {}
        known: dict[tuple[int, str, int, bool, int], _Branch] = {}
        for code, pattern in enumerate(addresses.patterns):
            parent = None
            children = roots
            for level, (name, width, counted, space) in enumerate(pattern, start=1):
                identity = (id(parent), name, width, counted, id(space))
                current = known.get(identity)
                if current is None:
                    current = _Branch(pattern[:level], width, counted, space)
                    known[identity] = current
                    if family := children.get(name):
                        cast(list[_Branch], family.variants).append(current)
                    else:
                        children[name] = current
                parent, children = current, cast(dict[str, _Branch], current.children)
            if parent is not None:
                object.__setattr__(parent, "start", code)
        for branch in known.values():
            object.__setattr__(branch, "children", MappingProxyType(branch.children))
            object.__setattr__(branch, "variants", tuple(branch.variants))
        order = np.lexsort((addresses.local, addresses.codes))  # pyright: ignore[reportUnknownMemberType]
        sizes = np.bincount(addresses.codes, minlength=len(addresses.patterns))
        return cls(
            MappingProxyType(roots), immutable(order, np.int64), immutable(sizes.cumsum() - sizes, np.int64)
        )

    def _walk_rows(self, parts: tuple[tuple[str, StepIndex], ...], query: Entry, label: str) -> Ints:
        def show(group: AddressShape | None, row: int) -> str:
            return "" if group is None else render(cast(_Branch, group).pattern, row)

        matches = walk_address(self.roots, None, np.zeros((1, 1), dtype=np.int64), parts, query, label, show)
        if not matches:
            return np.empty(0, dtype=np.int64)
        rows = np.concatenate(  # pyright: ignore[reportUnknownMemberType]
            [self.order[self.starts.item(group.start) + block.rows.ravel()] for group, block in matches]
        )
        return np.unique(rows)  # pyright: ignore[reportUnknownMemberType]

    def rows(self, parts: tuple[tuple[str, StepIndex], ...], query: Entry, *, label: str = "address") -> Ints:
        if all(index is None for _, index in parts):
            children = self.roots
            size = 1
            group = None
            for name, _ in parts:
                group = children.get(name)
                if group is None or group.variants or group.space is not None or not group.width:
                    group = None
                    break
                size *= group.width
                children = group.children
            if group is not None and group.start >= 0:
                start = int(self.starts[group.start])
                return self.order[start : start + size]
        return self._walk_rows(parts, query, label)


@array_views("codes")
@dataclass(frozen=True, slots=True, eq=False)
class LinkAddresses(_StringSequence):
    members: Sequence[str]
    codes: Ints

    def __len__(self) -> int:
        return len(self.codes)

    def _renderer(self) -> Callable[[int], str]:
        members, codes = self.members, self.codes

        def address(row: int) -> str:
            return members[int(codes[row])]

        return address


@dataclass(frozen=True, slots=True, eq=False)
class Families(Sequence[Family]):
    patterns: tuple[Pattern, ...]
    ends: tuple[int, ...]

    def __len__(self) -> int:
        return self.ends[-1] if self.ends else 0

    @overload
    def __getitem__(self, index: int) -> Family: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[Family]: ...

    def __getitem__(self, index: int | slice) -> Family | Sequence[Family]:
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        if index < 0:
            index += len(self)
        group = bisect_right(self.ends, index)
        pattern = self.patterns[group]
        head, (name, _, counted, space) = pattern[:-1], pattern[-1]
        start = self.ends[group - 1] if group else 0
        parent = render(head, index - start)
        return Family(
            f"{parent}/{name}" if head else name,
            int(counted) if space is None else len(space.axes),
            () if space is None else space.names,
        )

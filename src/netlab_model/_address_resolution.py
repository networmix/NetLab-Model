"""Walk literal and wildcard address steps over population shapes."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

import numpy as np

from ._columns import Ints
from ._grammar import substitute_address
from ._members import (
    Axis,
    CoordinateLookup,
    MemberSpace,
    count_axis,
    index_rows,
    scalar_ranks,
)
from ._records import Entry, Refused, StepIndex, refuse
from ._size import admit


class IncompleteFamily(Exception):
    """A previous refusal prevented the population from being made."""


@dataclass(frozen=True, slots=True)
class ContextRows:
    rows: Ints
    contexts: Ints | None = None


def merge_context_rows(blocks: Sequence[ContextRows], contexts: int, entry: Entry, label: str) -> Ints:
    if not blocks:
        return np.empty((contexts, 0), dtype=np.int64)
    if all(block.contexts is None for block in blocks):
        if len(blocks) == 1:
            return blocks[0].rows
        return np.concatenate([block.rows for block in blocks], axis=1)  # pyright: ignore[reportUnknownMemberType]
    widths = np.zeros(contexts, dtype=np.int64)
    for block in blocks:
        scope = slice(None) if block.contexts is None else block.contexts
        widths[scope] += block.rows.shape[1]
    admit(contexts * int(widths.max(initial=0)), label, entry.place)
    output = np.full((contexts, int(widths.max(initial=0))), -1, dtype=np.int64)
    widths.fill(0)
    for block in blocks:
        rows, indexes = block.rows, block.contexts
        if indexes is None:
            indexes = np.arange(contexts, dtype=np.int64)
        width = rows.shape[1]
        slots = widths[indexes].reshape(-1, 1) + np.arange(width, dtype=np.int64)
        output[indexes[:, None], slots] = rows
        widths[indexes] += width
    return output


class AddressShape(Protocol):
    @property
    def start(self) -> int: ...
    @property
    def width(self) -> int: ...
    @property
    def counted(self) -> bool: ...
    @property
    def space(self) -> MemberSpace | None: ...
    @property
    def incomplete(self) -> bool: ...
    @property
    def children(self) -> Mapping[str, AddressShape]: ...
    @property
    def variants(self) -> Sequence[AddressShape]: ...

    @property
    def variant_lookup(self) -> VariantLookup | None: ...


@dataclass(frozen=True, slots=True)
class VariantLookup:
    groups: tuple[AddressShape, ...]
    ends: tuple[int, ...]
    coordinates: CoordinateLookup

    @classmethod
    def make(cls, family: AddressShape) -> VariantLookup | None:
        groups = (family, *family.variants)
        spaces: list[MemberSpace] = []
        ends: list[int] = []
        end = 0
        for group in groups:
            if group.space is None:
                return None
            spaces.append(group.space)
            end += group.width
            ends.append(end)
        return cls(groups, tuple(ends), CoordinateLookup.make(spaces))

    def rows(self, ranks: tuple[int, ...]) -> list[tuple[AddressShape, int]]:
        result: list[tuple[AddressShape, int]] = []
        for row in self.coordinates.rows(ranks):
            group = bisect_right(self.ends, int(row))
            start = self.ends[group - 1] if group else 0
            result.append((self.groups[group], int(row) - start))
        return result


def address_at(entry: Entry, bindings: Mapping[str, Axis], local: int) -> Entry:
    values: dict[str, Entry] = {}
    for name, axis in bindings.items():
        code = int(axis.codes[local])
        place = axis.places[code] if axis.places else entry.place
        values[name] = Entry(axis.values[code], place)
    return substitute_address(entry, values)


def literal_family(
    roots: Mapping[str, AddressShape],
    owner: AddressShape | None,
    contexts: int,
    steps: tuple[tuple[str, StepIndex], ...],
) -> tuple[AddressShape, Ints] | None:
    group = owner
    offset = 0
    stride = 1
    width = 1
    for level, (name, index) in enumerate(steps, start=1):
        child = (roots if group is None else group.children).get(name)
        if child is None or child.incomplete or child.variants or child.space is not None or not child.width:
            return None
        if index is None:
            if level < len(steps) and child.width != 1:
                return None
            width = child.width
            offset *= child.width
            stride *= child.width
        elif child.counted and isinstance(index, int) and 1 <= index <= child.width:
            offset = offset * child.width + index - 1
            stride *= child.width
        else:
            return None
        group = child
    if group is None or group.start < 0:
        return None
    selected = np.arange(offset, offset + width, dtype=np.int64)[None, :]
    if contexts > 1:
        selected = selected + (np.arange(contexts, dtype=np.int64) * stride)[:, None]
    return group, selected


def walk_address(
    roots: Mapping[str, AddressShape],
    owner: AddressShape | None,
    initial: Ints,
    steps: tuple[tuple[str, StepIndex], ...],
    entry: Entry,
    label: str,
    show: Callable[[AddressShape | None, int], str],
    *,
    empty_family: bool = False,
) -> list[tuple[AddressShape, ContextRows]]:
    if not empty_family and initial.size == 1 and initial.item() == 0:
        if literal := literal_family(roots, owner, 1, steps):
            group, rows = literal
            return [(group, ContextRows(rows))]

    def descend(
        child: AddressShape, block: ContextRows, index: StepIndex, level: int
    ) -> list[tuple[AddressShape, ContextRows]]:
        if empty_family and level == len(steps) and index is None and child.counted and child.width == 0:
            return [(child, block)]
        if index is None:
            indices = np.arange(child.width)
        elif child.counted:
            if child.space is None and isinstance(index, int) and 1 <= index <= child.width:
                return walk(child, replace(block, rows=block.rows * child.width + index - 1), level)
            space = child.space or MemberSpace((), (count_axis(child.width),))
            try:
                indices = index_rows(space, index, entry)
            except Refused as error:
                raise address_error(error) from error
        else:
            assert isinstance(entry.value, str)
            step = entry.value.removeprefix("/")
            raise refuse(
                "name-does-not-resolve", f"{label}: {step!r} names no record", entry.place, elements=(step,)
            )
        if not indices.size:
            return []
        starts = block.rows * child.width
        rows = starts[:, :, None] + indices
        return walk(child, replace(block, rows=rows.reshape(len(starts), -1)), level)

    def address_error(error: Refused) -> Refused:
        assert isinstance(entry.value, str)
        step = entry.value.removeprefix("/")
        issue = error.refusals[0]
        return refuse(
            issue.rule,
            f"{label}: {step!r} names no record ({issue.message})",
            *issue.places,
            elements=issue.elements or (step,),
            missing_rule=issue.missing_rule,
        )

    def walk(
        group: AddressShape | None,
        block: ContextRows,
        level: int,
        roots_at_level: Mapping[str, AddressShape] | None = None,
    ) -> list[tuple[AddressShape, ContextRows]]:
        picked = block.rows
        if level == len(steps):
            return [(group, block)] if group is not None and group.start >= 0 and (picked >= 0).any() else []
        name, index = steps[level]
        # Only the root call needs the full declaration index. Passing it
        # on the stack keeps the recursive visitors from retaining the model.
        children = roots_at_level if group is None else group.children
        assert children is not None
        if name in {"*", "**"}:

            def branch(
                candidate: AddressShape | None, keep_depth: bool
            ) -> list[tuple[AddressShape, ContextRows]]:
                try:
                    if candidate is None or keep_depth:
                        return walk(candidate, block, level + 1, roots_at_level)
                    return descend(candidate, block, None, level if name == "**" else level + 1)
                except Refused as error:
                    if all(issue.rule == "name-does-not-resolve" for issue in error.refusals):
                        return []
                    raise

            result = branch(group, True) if name == "**" else []
            for family in children.values():
                for child in (family, *family.variants):
                    result.extend(branch(child, False))
            return result
        family = children.get(name)
        if family is not None and family.incomplete:
            raise IncompleteFamily
        if family is None:
            active = picked[picked >= 0]
            if not len(active):
                return []
            path = "/".join(part for part in (show(group, int(active[0])), name) if part)
            raise refuse(
                "name-does-not-resolve", f"{label}: {path!r} names no record", entry.place, elements=(path,)
            )
        if family.space is not None and family.variants:
            try:
                ranks = scalar_ranks(family.space, index, entry)
            except Refused as error:
                raise address_error(error) from error
            if ranks is not None:
                lookup = family.variant_lookup
                if lookup is None:
                    lookup = VariantLookup.make(family)
                    object.__setattr__(family, "variant_lookup", lookup)
                if lookup is not None:
                    return [
                        match
                        for child, local in lookup.rows(ranks)
                        for match in walk(child, replace(block, rows=picked * child.width + local), level + 1)
                    ]
        return [
            item for child in (family, *family.variants) for item in descend(child, block, index, level + 1)
        ]

    return walk(owner, ContextRows(initial), 0, roots)

"""Resolve address steps and bindings over provisional populations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import cast

import numpy as np

from ._address_resolution import ContextRows, address_at, walk_address
from ._address_resolution import IncompleteFamily as IncompleteFamily
from ._addressing import render
from ._columns import Ints
from ._integer_text import number_repr
from ._layout import Population, pattern_of, row_bindings
from ._members import Axis, Batch, MemberPartition
from ._records import (
    Entry,
    Place,
    Refusal,
    Refused,
    binding_uses,
    fields,
    plain_value,
    refuse,
    require_binding_role,
)
from ._records import referenced_variables as referenced_variables
from ._size import admit


def join_address(holder: str, member: str) -> str:
    return f"{holder}/{member}" if holder else member


def required(body: Mapping[str, Entry], key: str, label: str, place: Place) -> Entry:
    if key not in body:
        raise refuse("presence", f"{label} must state {key}", place)
    return body[key]


def _width(body: Mapping[str, Entry], address: str, instance: tuple[str, Place] | None) -> tuple[int, bool]:
    count = body.get("count")
    if count is None:
        return 1, False
    if count.value == "required":
        assert instance is not None
        raise refuse(
            "presence",
            f"blueprint instance {instance[0]!r} leaves required count on {address!r} unfilled",
            instance[1],
            elements=(instance[0],),
        )
    return cast(int, count.value), True


def held(body: Mapping[str, Entry], key: str) -> dict[str, Entry]:
    entry = body.get(key)
    return {} if entry is None else fields(entry, key)


def population_address(population: Population | None, local: int = 0) -> str:
    return render(pattern_of(population), local)


def address_bindings(
    writer: Population | None,
    entry: Entry,
    *,
    local_rows: Ints | None = None,
) -> dict[str, Axis]:
    uses = tuple((name, role) for name, role, _ in binding_uses(entry) if role in {"address", "index"})
    scoped = row_bindings(writer, {name for name, _ in uses}, local_rows)
    for name, role in dict.fromkeys(uses):
        binding = scoped.get(name)
        if binding is not None:
            require_binding_role(binding.source, role, entry.place, name)
        else:
            guidance = (
                ". Define it in `vars` or bind it in an `expand.vars` column"
                if writer is not None and writer.counted
                else ""
            )
            raise refuse(
                "unbound-variable", f"unbound variable ${name} in {entry.value!r}{guidance}", entry.place
            )
    return {name: binding.axis for name, binding in scoped.items()}


def _counted_root_indices(
    roots: Mapping[str, Population], entry: Entry, bindings: Mapping[str, Axis]
) -> tuple[Population, ContextRows] | None:
    assert entry.address is not None
    steps = entry.address[1]
    if len(steps) != 1:
        return None
    name, index = steps[0]
    if not isinstance(index, tuple) or len(index) != 1:
        return None
    (token,) = index
    if not isinstance(token, str) or not token.startswith("$"):
        return None
    family = roots.get(name)
    if (
        family is None
        or family.incomplete
        or family.start < 0
        or not family.counted
        or family.space is not None
        or family.variants
    ):
        return None
    axis = bindings[token[1:]]
    values = axis.values
    if (
        not isinstance(values, range)
        or values.start != 1
        or values.step != 1
        or values.stop > family.width + 1
        or not axis.codes.size
    ):
        return None
    # Each supplied ordinal is code + 1, and the literal family maps
    # ordinal i to local row i - 1.
    return family, ContextRows(axis.codes[:, None])


def resolve(
    roots: Mapping[str, Population],
    entry: Entry,
    label: str,
    origin: Population | None = None,
    *,
    writer: Population | None = None,
    empty_family: bool = False,
    allow_empty: bool = False,
    local_rows: Ints | None = None,
) -> list[tuple[Population, ContextRows]]:
    assert entry.address is not None
    absolute, _ = entry.address
    owner = None if absolute else origin
    variables = referenced_variables(entry)
    local = local_rows
    bindings: dict[str, Axis] = {}
    if variables:
        if writer is None:
            raise refuse("unbound-variable", f"{label}: an unbound variable in {entry.value!r}", entry.place)
        if local is None:
            local = np.arange(writer.size, dtype=np.int64)
        bindings = address_bindings(writer, entry, local_rows=local)
        if owner is None and (counted := _counted_root_indices(roots, entry, bindings)) is not None:
            return [counted]
    if owner is None:
        initial = np.zeros((len(local) if variables and local is not None else 1, 1), dtype=np.int64)
    elif local is None:
        initial = np.arange(owner.size, dtype=np.int64)[:, None]
    else:
        ancestor = writer
        holder_rows = local
        while ancestor is not owner:
            assert ancestor is not None and ancestor.parent is not None
            holder_rows = holder_rows // ancestor.width
            ancestor = ancestor.parent
        initial = holder_rows[:, None]

    def literal(written: Entry, start: Ints) -> list[tuple[Population, ContextRows]]:
        assert written.address is not None
        return cast(
            list[tuple[Population, ContextRows]],
            walk_address(
                roots,
                owner,
                start,
                written.address[1],
                written,
                label,
                lambda shape, row: population_address(cast(Population | None, shape), row),
                empty_family=empty_family,
            ),
        )

    if bindings:
        assert writer is not None and local is not None
        result: list[tuple[Population, ContextRows]] = []
        faults: dict[tuple[str, tuple[Place, ...]], Refusal] = {}
        for row in range(len(local)):
            try:
                matches = literal(address_at(entry, bindings, row), initial[row : row + 1])
                if matches:
                    admit(len(local) * sum(block.rows.size for _, block in matches), label, entry.place)
                    context = np.asarray([row], dtype=np.int64)
                    result.extend((group, replace(block, contexts=context)) for group, block in matches)
            except Refused as error:
                for issue in error.refusals:
                    if issue.rule == "name-does-not-resolve":
                        issue = replace(issue, elements=(population_address(writer, int(local[row])),))
                    faults.setdefault((issue.rule, issue.places), issue)
        if faults:
            raise Refused(tuple(faults.values()))
    else:
        result = literal(entry, initial)
    if result or allow_empty:
        return result
    stated = plain_value(entry)
    raise refuse(
        "selection-finds-nothing",
        f"{label}: {number_repr(stated)} finds nothing",
        entry.place,
        elements=(stated if isinstance(stated, str) else number_repr(stated),),
    )


def batch_width(batch: Batch, instance: tuple[str, Place] | None) -> tuple[int, bool]:
    if isinstance(batch.body, MemberPartition):
        return batch.width, batch.counted
    body = fields(batch.body, batch.name)
    count = body.get("count")
    if count is not None and count.value == "required":
        return _width(body, batch.name, instance)
    if batch.space is not None:
        return batch.width, batch.counted
    return _width(body, batch.name, instance)

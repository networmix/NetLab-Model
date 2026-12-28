"""Resolve selectors and values that carry column or index bindings."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from dataclasses import replace
from itertools import product
from math import prod
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._columns import Effective, Ints, ReferenceColumn, State, immutable
from ._field_rules import address_position, condition_path, receiver
from ._grammar import (
    RULE_KINDS,
    address_parts,
    agree_match_operands,
    check_match_operands,
    expansion_coordinate,
    full_link_reference,
    selection_operand,
    substitute_address,
)
from ._integer_text import number_repr
from ._layout import Population, RowBinding, row_bindings
from ._members import CoordinateKey, check_expansion, coordinate_key
from ._patterns import AddressPattern, captures, unbound_pattern, variable
from ._records import (
    Entry,
    Place,
    Refusal,
    Refused,
    binding_uses,
    compose,
    condition_variables,
    fields,
    match_leaves,
    model_value_key,
    plain_value,
    referenced_variables,
    refuse,
    require_binding_role,
)
from ._resolution import population_address
from ._schema import Cells, selection_options
from ._selection import check_condition_references, end_targets, select_entry
from ._size import admit
from ._tables import Table

Bound = dict[str, Entry]


def first_empty_demand_selection(
    has_members: NDArray[np.bool_], stated: NDArray[np.bool_] | bool = True
) -> int | None:
    empty = stated & ~has_members
    return int(empty.argmax()) if empty.any() else None


def check_question_demand_selection(
    rows: Ints, statement: Entry, address_at: Callable[[int], str], *, label: str | None = None
) -> None:
    missing = first_empty_demand_selection((rows >= 0).any(axis=-1).reshape(-1))
    if missing is not None:
        address = address_at(missing)
        subject = label if label is not None else f"question {address!r} demands"
        raise refuse(
            "selection-finds-nothing", f"{subject} finds nothing", statement.place, elements=(address,)
        )


def selector_kind(body: Mapping[str, Entry]) -> str:
    return next(key for key in body if key in RULE_KINDS)


def selector(entry: Entry, kind: str) -> Entry:
    return replace(
        entry,
        value={
            key: value
            for key, value in fields(entry, "selector").items()
            if key == kind or key in selection_options()
        },
    )


def addresses(entry: Entry, kind: str) -> Iterator[tuple[Entry, AddressPattern]]:
    if isinstance(entry.value, tuple):
        for item in entry.value:
            yield from addresses(item, kind)
    elif isinstance(entry.value, dict):
        scope = selection_operand(entry, kind)
        if scope is None:
            yield entry, (("**", None),)
        else:
            yield from addresses(scope, kind)
    elif isinstance(entry.value, str):
        yield entry, (entry.address or address_parts(entry, "selection"))[1]


def substitute(entry: Entry, bindings: Mapping[str, Entry], *, supplier: bool = False) -> Entry:
    if not bindings:
        return entry
    raw = entry.value
    if isinstance(raw, tuple):
        return replace(entry, value=tuple(substitute(x, bindings, supplier=supplier) for x in raw))
    if isinstance(raw, dict):
        values: dict[str, Entry] = {}
        for key, child in raw.items():
            value = substitute(child, bindings, supplier=supplier)
            if child.key_address is not None:
                operand = Entry(key, child.place, child.key_address)
                bound = substitute_address(operand, bindings)
                key = cast(str, bound.value)
                value = replace(value, key_address=bound.address)
            values[key] = compose(values[key], value, (key,)) if key in values else value
        return replace(entry, value=values)
    if isinstance(raw, str):
        if entry.address is not None:
            if referenced_variables(entry) & bindings.keys():
                return substitute_address(entry, bindings)
            return entry
        if raw.startswith("$") and raw[1:] in bindings:
            supplied = bindings[raw[1:]]
            return replace(
                entry, value=supplied.value, address=None, place=supplied.place if supplier else entry.place
            )
    return entry


def _bind_selection_literals(entry: Entry, bindings: Mapping[str, Entry], wire_addresses: bool) -> Entry:
    if entry.agreement == "match" or (wire_addresses and full_link_reference(entry)):
        return substitute(entry, bindings)
    if isinstance(entry.value, tuple):
        return replace(
            entry,
            value=tuple(_bind_selection_literals(item, bindings, wire_addresses) for item in entry.value),
        )
    if isinstance(entry.value, dict):
        return replace(
            entry,
            value={
                key: _bind_selection_literals(item, bindings, wire_addresses)
                for key, item in entry.value.items()
            },
        )
    return entry


def _check_binding_uses(
    uses: Sequence[tuple[str, str, Place]], suppliers: Mapping[str, str], captures_: Set[str] = frozenset()
) -> None:
    faults: list[Refusal] = []
    for name, role, place in uses:
        try:
            if (source := suppliers.get(name)) is not None:
                require_binding_role(source, role, place, name)
            elif name not in captures_:
                raise refuse(
                    "unbound-variable",
                    f"unbound variable ${name}. Define it in `vars` or bind it in an `expand.vars` column",
                    place,
                )
        except Refused as error:
            faults.extend(error.refusals)
    if faults:
        if all(fault.rule == "binding-conflict" for fault in faults):
            places = tuple(dict.fromkeys(place for fault in faults for place in fault.places))
            raise refuse("binding-conflict", faults[0].message, *places)
        raise Refused(tuple(dict.fromkeys(faults)))


def _operands(entry: Entry) -> Iterator[Entry]:
    yield entry
    raw = entry.value
    for item in raw.values() if isinstance(raw, dict) else raw if isinstance(raw, tuple) else ():
        yield from _operands(item)


def _axis_operand(binding: RowBinding, code: int) -> Entry:
    axis = binding.axis
    return Entry(axis.values[code], axis.places[code] if axis.places else binding.place)


def _check_conditions(
    entry: Entry, kind: str, values: Mapping[str, Entry], tables: Mapping[str, Table]
) -> None:
    for operand in _operands(entry):
        if operand.agreement == "match":
            condition = substitute(operand, values)
            check_match_operands(condition, kind)
            check_condition_references(tables, kind, agree_match_operands(condition, kind))


def _condition_holders(parent: Population | None, local: int) -> tuple[tuple[str, str], ...]:
    holders: list[tuple[str, str]] = []
    while parent is not None:
        holders.append((parent.owner_kind, population_address(parent, local)))
        local //= parent.width
        parent = parent.parent
    return tuple(holders)


def check_bound_operands(
    entry: Entry,
    kind: str,
    writer: Population | None,
    *,
    local_rows: Ints | None = None,
    tables: Mapping[str, Table] | None = None,
    holder: Population | None = None,
) -> dict[str, RowBinding]:
    """Check the operands that a rule substitutes for its members before walking the scopes they select."""
    uses = tuple(use for use in binding_uses(entry) if use[1] != "whole_scalar")
    if not uses and tables is None:
        return {}
    bindings = row_bindings(writer, {name for name, _, _ in uses}, local_rows) if writer is not None else {}
    _check_binding_uses(uses, {name: binding.source for name, binding in bindings.items()})

    faults: list[Refusal] = []
    for operand in _operands(entry):
        if operand.address is None:
            continue
        for name in referenced_variables(operand) & bindings.keys():
            binding = bindings[name]
            axis = binding.axis
            # A count axis supplies only ordinals. One representative proves
            # the address type; coordinate existence is checked by the walk.
            codes = axis.codes[:1] if isinstance(axis.values, range) else np.unique(axis.codes)  # pyright: ignore[reportUnknownMemberType]
            for code in codes:
                try:
                    substitute_address(operand, {name: _axis_operand(binding, int(code))})
                except Refused as error:
                    faults.extend(error.refusals)
    if faults:
        raise Refused(tuple(dict.fromkeys(faults)))
    parent = writer.parent if writer is not None else holder
    for operand in _operands(entry):
        if operand.agreement != "match":
            continue
        wanted = condition_variables(operand)
        if not wanted:
            if tables is not None:
                if parent is None:
                    holders = (0,)
                elif local_rows is not None and writer is not None:
                    holders = tuple(dict.fromkeys(int(row) // writer.width for row in local_rows))
                else:
                    holders = range(parent.size)
                for local in holders:
                    check_condition_references(tables, kind, operand, _condition_holders(parent, local))
            continue
        assert writer is not None
        rows = range(writer.size) if local_rows is None else map(int, local_rows)
        for row, local in enumerate(rows):
            values = {
                name: _axis_operand(bindings[name], int(bindings[name].axis.codes[row])) for name in wanted
            }
            condition = substitute(operand, values)
            check_match_operands(condition, kind)
            condition = agree_match_operands(condition, kind)
            if tables is not None:
                check_condition_references(
                    tables, kind, condition, _condition_holders(parent, local // writer.width)
                )
    return bindings


def bound_condition_rows(
    entry: Entry,
    writer: Population,
    select: Callable[[Entry, int], Ints],
    bindings: Mapping[str, RowBinding],
    *,
    local_rows: Ints | None = None,
    wire_addresses: bool = False,
) -> Ints | None:
    """Run a selection whose conditions or exact wire addresses need literal values."""
    wanted = condition_variables(entry)
    if wire_addresses and bindings:
        # The exact wire lookup needs all three concrete addresses. Ordinary
        # address selectors already resolve against their writer's rows.
        wanted.update(
            name
            for operand in _operands(entry)
            if full_link_reference(operand)
            for name in referenced_variables(operand)
        )
    if not wanted:
        return None
    rows: list[Ints] = []
    locals_ = range(writer.size) if local_rows is None else local_rows.tolist()
    for row, local in enumerate(locals_):
        values = {name: _axis_operand(bindings[name], int(bindings[name].axis.codes[row])) for name in wanted}
        rows.append(select(_bind_selection_literals(entry, values, wire_addresses), local).ravel())
        admit(len(locals_) * len(rows[-1]), f"{writer.owner_kind} {writer.name!r} selection", entry.place)
    result = np.full((len(rows), max(map(len, rows), default=0)), -1, dtype=np.int64)
    for local, row in enumerate(rows):
        result[local, : len(row)] = row
    return result


def _parsed(entry: Entry) -> Entry:
    if entry.address is not None or not isinstance(entry.value, str):
        return entry
    return replace(entry, address=address_parts(entry, "selection"))


def _candidates(table: Table, entry: Entry) -> Ints:
    query = _parsed(entry)
    assert query.address is not None
    if not referenced_variables(query):
        try:
            return table.rows([cast(str, query.value)])
        except Refused as error:
            raise Refused(tuple(replace(item, places=(entry.place,)) for item in error.refusals)) from error
    absolute, steps = query.address
    wildcard = replace(query, address=(absolute, unbound_pattern(steps)))
    return immutable(tuple(table._pattern_rows(wildcard)), np.int64)  # pyright: ignore[reportPrivateUsage]


def _address_captures(operand: Entry, address: str, known: Bound) -> Iterator[Bound]:
    if isinstance(operand.value, tuple):
        for item in operand.value:
            yield from _address_captures(item, address, known)
        return
    query = _parsed(operand)
    if query.address is None:
        return
    pattern = (*query.address[1], ("**", None))
    actual = address_parts(Entry(address, operand.place), "reference target")[1]
    for values in captures(
        pattern, actual, {name: cast(int | str, item.value) for name, item in known.items()}
    ):
        yield {
            **known,
            **{name: Entry(value, operand.place) for name, value in values.items() if name not in known},
        }


def _binding_key(bound: Bound) -> tuple[tuple[str, object], ...]:
    return tuple((name, model_value_key(plain_value(value))) for name, value in sorted(bound.items()))


def _advance_bindings(
    choices: list[Bound], variables: set[str], capture: Callable[[Bound], Iterator[Bound]]
) -> list[Bound]:
    distinct: dict[tuple[tuple[str, object], ...], Bound] = {}
    for known in choices:
        for candidate in (known,) if variables <= known.keys() else capture(known):
            distinct.setdefault(_binding_key(candidate), candidate)
    return list(distinct.values())


def _conditions(
    tables: Mapping[str, Table], table: Table, row: int, match: Entry, binding: Bound
) -> Iterator[tuple[Entry, Bound]]:
    if isinstance(match.value, tuple):
        for branch in match.value:
            yield from _conditions(tables, table, row, branch, binding)
        return
    choices: list[Bound] = [binding]
    for name, operand in match_leaves(match, kind=table.kind):
        if not (variables := referenced_variables(operand)) or variables <= binding.keys():
            continue
        resolved = condition_path(table.kind, name)
        position = resolved.position
        rows = [row]
        owner = table
        for field_name, destination in resolved.relations:
            if relation := owner.get_relation(field_name):
                rows = [int(target) for selected in rows for target in relation.targets_at(selected)]
            else:
                relation_column = owner.effective(field_name).value
                rows = (
                    [
                        int(relation_column.targets[selected])
                        for selected in rows
                        if relation_column.targets[selected] >= 0
                    ]
                    if isinstance(relation_column, ReferenceColumn)
                    else []
                )
            owner = tables[destination.target]
        if position.get("length") == 2 and address_position(position) and isinstance(operand.value, tuple):
            x, y = operand.value
            kind, first, second = end_targets(owner)
            addresses = tables[kind].addresses

            def capture_end(end: Entry, target: int, known: Bound) -> Iterator[Bound]:
                if referenced_variables(end) <= known.keys():
                    yield known
                elif target >= 0:
                    yield from _address_captures(end, addresses[target], known)

            for selected in rows:
                if all(variables <= known.keys() for known in choices):
                    break  # The final predicate checks the whole relation with these bindings.
                a, b = int(first[selected]), int(second[selected])

                def capture(known: Bound) -> Iterator[Bound]:
                    for start, end in ((a, b), (b, a)):
                        for values in capture_end(x, start, known):
                            yield from capture_end(y, end, values)

                choices = _advance_bindings(choices, variables, capture)
            continue
        if receiver(owner.kind, resolved.field) is None:
            continue
        if relation := owner.get_relation(resolved.field):
            targets = tables[relation.target_kind].address(
                [int(target) for selected in rows for target in relation.targets_at(selected)]
            )
        else:
            column = owner.effective(resolved.field).value
            targets = (
                [column.value_at(selected) for selected in rows if column.targets[selected] >= 0]
                if isinstance(column, ReferenceColumn)
                else []
            )
        for address in targets:
            if all(variables <= known.keys() for known in choices):
                break
            choices = _advance_bindings(
                choices, variables, lambda known: _address_captures(operand, address, known)
            )
    for known in choices:
        yield substitute(match, known), known


def matches(
    tables: Mapping[str, Table],
    kind: str,
    selection: Entry,
    initial: Bound,
) -> Iterator[tuple[Ints, Bound]]:
    table = tables[kind]
    uses = tuple(use for use in binding_uses(selection) if use[1] != "whole_scalar")
    captures_ = {name for name, role, _ in uses if role == "index"}
    _check_binding_uses(uses, dict.fromkeys(initial, "column"), captures_)
    _check_conditions(selection, kind, initial, tables)
    statement = substitute(selection, initial)
    if not referenced_variables(statement):
        result = select_entry(tables, kind, statement)
        if result.ndim == 1 and len(result) == 1 and result[0] >= 0:
            yield result, initial
        elif result.size:
            yield immutable(np.unique(result[result >= 0]), np.int64), initial  # pyright: ignore[reportUnknownMemberType]
        return

    def capture_rows(clause: Entry, bound: Bound) -> Iterator[tuple[int, Bound]]:
        if isinstance(clause.value, str):
            parsed = _parsed(clause)
            assert parsed.address is not None
            for item in _candidates(table, parsed):
                row = int(item)
                actual = address_parts(Entry(table.addresses[row], clause.place), "member")[1]
                values = {key: cast(int | str, entry.value) for key, entry in bound.items()}
                for found in captures(parsed.address[1], actual, values):
                    yield (
                        row,
                        {
                            **bound,
                            **{
                                key: Entry(value, clause.place)
                                for key, value in found.items()
                                if key not in bound
                            },
                        },
                    )
        elif isinstance(clause.value, tuple):
            for branch in clause.value:
                yield from capture_rows(branch, bound)
        else:
            body = fields(clause, "rule selection")
            target = body.get(kind, Entry("**", clause.place))
            for row, picked in capture_rows(target, bound):
                test = body.get("match")
                tests = [(None, picked)] if test is None else _conditions(tables, table, row, test, picked)
                for condition, bindings in tests:
                    options = {key: entry for key, entry in body.items() if key not in {kind, "match"}}
                    if condition is not None:
                        options["match"] = condition
                    resolved = replace(clause, value=options)
                    if select_entry(
                        tables,
                        kind,
                        resolved,
                        lookup=lambda _: immutable([row], np.int64),
                    ).size:
                        yield row, bindings

    seen: set[tuple[int, tuple[tuple[str, object], ...]]] = set()
    for row, binding in capture_rows(statement, initial):
        key = row, _binding_key(binding)
        if key not in seen:
            seen.add(key)
            yield immutable([row], np.int64), binding


def grouped_variables(entry: Entry) -> Iterator[tuple[str, Entry]]:
    if entry.address is not None:
        for name in referenced_variables(entry):
            yield name, entry
    elif isinstance(entry.value, str) and variable(entry.value):
        yield entry.value[1:], entry
    elif isinstance(entry.value, dict):
        for child in entry.value.values():
            yield from grouped_variables(child)
    elif isinstance(entry.value, tuple):
        for child in entry.value:
            yield from grouped_variables(child)


def grouped_values(
    tables: Mapping[str, Table],
    column: Entry,
    holder: str,
    cache: dict[tuple[Table, str], Effective],
) -> Entry:
    spec = fields(column, "grouped column")
    kind = selector_kind(spec)
    options: Cells = {**selection_options(), "group_by": {}}
    table = tables[kind]
    rows = select_entry(tables, kind, column, holder=holder, options=options)
    if not len(rows):
        raise refuse("selection-finds-nothing", "grouped column finds nothing", column.place)
    group_by = spec["group_by"]
    if not isinstance(group_by.value, str):
        raise refuse("type", "group_by must name a field", group_by.place)
    name = group_by.value
    if not condition_path(kind, name).alternatives:
        raise refuse(
            "invalid-condition", f"group_by has no typed field {name!r}", group_by.place, elements=(name,)
        )
    if kind == "links" and name == "via.length":
        # A scalar via contributes its carrier's measurement. Circuit maps have no scalar carrier.
        via = table.relation("via")
        selected = np.zeros(len(table), dtype=np.bool_)
        selected[rows] = True
        reached = selected.repeat(np.diff(via.offsets))  # pyright: ignore[reportUnknownMemberType]
        table, name = tables["physical"], "length"
        rows = np.unique(via.targets[reached])  # pyright: ignore[reportUnknownMemberType]
    key = table, name
    if key not in cache:
        try:
            cache[key] = table.effective(name)
        except Refused as error:
            raise Refused(
                tuple(
                    issue if issue.places else replace(issue, places=(group_by.place,))
                    for issue in error.refusals
                )
            ) from error
    effective = cache[key]
    values: dict[CoordinateKey, int | str] = {}
    for raw in effective.value.decode(rows[effective.value.state[rows] == State.STATED]):
        value = expansion_coordinate(raw)
        if value is None:
            display = number_repr(raw)
            if isinstance(raw, Mapping):
                items = cast(Mapping[str, object], raw)
                display = (
                    "{"
                    + ", ".join(
                        f"{key if key.isidentifier() else repr(key)}: {number_repr(item)}"
                        for key, item in items.items()
                    )
                    + "}"
                )
            raise refuse("invalid-expand", f"grouped field has invalid coordinate {display}", column.place)
        coord = coordinate_key(value)
        if coord in values and model_value_key(values[coord]) != model_value_key(value):
            raise refuse(
                "duplicate-member",
                f"{values[coord]!r} and {value!r} name one coordinate",
                column.place,
                elements=(str(coord[1]),),
            )
        values[coord] = value
    return replace(column, value=tuple(Entry(value, column.place) for _, value in sorted(values.items())))


def expanded(entry: Entry, grouped: Mapping[str, Entry]) -> Entry:
    body = fields(entry, "expand")
    columns = body["vars"]
    values = fields(columns, "expansion columns")
    return replace(entry, value={**body, "vars": replace(columns, value={**values, **grouped})}, others=())


def expansion_rows(entry: Entry | None) -> Iterator[Bound]:
    if entry is None:
        yield {}
        return
    body = fields(entry, "expand")
    check_expansion(entry, count=None)
    named = fields(body["vars"], "expansion columns")
    values = [cast(tuple[Entry, ...], column.value) for column in named.values()]
    mode = body.get("mode")
    zipped = mode is not None and mode.value == "zip"
    admit(len(values[0]) if zipped else prod(map(len, values)), "rule expansion", entry.place)
    for items in zip(*values, strict=True) if zipped else product(*values):
        yield dict(zip(named, items, strict=True))

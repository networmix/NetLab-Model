"""Resolve the language's selections against frozen declared tables."""

from __future__ import annotations

import operator
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._columns import (
    Column,
    ExactValues,
    FlagColumn,
    Ints,
    NumericColumn,
    PhysicalEndsColumn,
    ReferenceColumn,
    Relation,
    State,
    ValueColumn,
    immutable,
    references,
)
from ._field_rules import (
    Receiver,
    address_position,
    condition_path,
    end_position,
    equipment_reference,
    free_condition_leaf,
)
from ._grammar import (
    DIRECTIONAL_FIELDS,
    KINDS,
    address_parts,
    address_text,
    agree_match_operands,
    check_match_operands,
    condition_variable,
    full_link_reference,
    selection_from_refusal,
    selection_operand,
)
from ._integer_text import model_number, number_repr
from ._layout import union_blocks
from ._name_operands import condition_name_operands, name_targets
from ._records import (
    AddressParts,
    Entry,
    Place,
    Refused,
    fields,
    match_leaves,
    model_value_key,
    plain_value,
    referenced_variables,
    refuse,
)
from ._schema import Cells, address_start, field, selection_options
from ._size import admit
from ._tables import LinkTable, Rows, Table

Mask = NDArray[np.bool_]
OperandLookup = Callable[[str, Entry], Ints]
_COMPARISONS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
_CONDITION_OPERATORS = _COMPARISONS.keys() | {"not", "exists", "contains"}


def recursive_address(address: AddressParts) -> bool:
    return any(name == "**" for name, _ in address[1])


def value_test(condition: Entry, *, list_literal: bool = False) -> Callable[[object], bool]:
    value = condition.value
    if isinstance(value, tuple) and not list_literal:
        choices = tuple(value_test(item, list_literal=True) for item in value)
        return lambda item: any(test(item) for test in choices)
    if not isinstance(value, dict):
        expected_value = plain_value(condition)
        expected = model_value_key(expected_value)
        if type(expected_value) in (int, float, Fraction):
            exact = model_number(cast(int | float | Fraction, expected_value))
            return lambda item: (
                type(item) in (int, float, Fraction)
                and (model_number(cast(int | float | Fraction, item)) == exact)
            )
        return lambda item: model_value_key(item) == expected  # pyright: ignore[reportArgumentType]
    if len(value) != 1:
        raise refuse(
            "invalid-condition",
            f"invalid match condition {number_repr(plain_value(condition))}",
            condition.place,
        )
    op, argument = next(iter(value.items()))
    if op == "not":
        child = value_test(argument)
        return lambda item: not child(item)
    if op == "exists" and isinstance(argument.value, bool):
        return lambda _: bool(argument.value)
    if op in _COMPARISONS and type(argument.value) in (int, float, Fraction):
        number = cast(int | float | Fraction, argument.value)
        comparison = _COMPARISONS[op]
        threshold = model_number(number)
        return lambda item: (
            type(item) in (int, float, Fraction)
            and comparison(model_number(cast(int | float | Fraction, item)), threshold)
        )
    if op == "contains":
        expected = model_value_key(plain_value(argument))

        def contains(item: object) -> bool:
            if not isinstance(item, (tuple, list, Mapping)):
                raise refuse(
                    "invalid-condition", "contains requires a field with several values", condition.place
                )
            return any(model_value_key(part) == expected for part in cast(tuple[object, ...], item))  # pyright: ignore[reportArgumentType]

        return contains
    raise refuse(
        "invalid-condition", f"invalid match condition {number_repr(plain_value(condition))}", condition.place
    )


def _missing_matches(condition: Entry) -> bool:
    body = condition.value
    if isinstance(body, tuple):
        return any(_missing_matches(item) for item in body)
    return isinstance(body, dict) and body.keys() == {"exists"} and body["exists"].value is False


def _needs_value(condition: Entry) -> bool:
    raw = condition.value
    if isinstance(raw, dict):
        if raw.keys() == {"exists"}:
            return False
        if raw.keys() == {"not"}:
            return _needs_value(raw["not"])
    if isinstance(raw, tuple):
        return any(map(_needs_value, raw))
    return True


def _value_mask(
    column: Column,
    condition: Entry,
    candidates: Mask,
    path: tuple[str, ...] = (),
) -> Mask:
    compare = value_test(condition)
    missing = _missing_matches(condition)

    def matches_value(value: object) -> bool:
        for name in path:
            if not isinstance(value, Mapping) or name not in value:
                return missing
            value = cast(Mapping[object, object], value)[name]
        return compare(value)

    present = (column.state == State.STATED) & candidates
    answer = np.full(len(present), missing, dtype=np.bool_)
    if isinstance(column, ValueColumn):
        codes = column.codes[present]
        distinct, indices = np.unique(codes, return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
        matches = np.asarray([matches_value(column.pool[int(code)]) for code in distinct], dtype=np.bool_)
        answer[present] = matches[indices]
    elif isinstance(column, FlagColumn):
        checks = np.asarray([compare(False), compare(True)], dtype=np.bool_)
        answer[present] = checks[column.values[present].astype(np.intp)]
    elif isinstance(column, NumericColumn):
        rows = np.flatnonzero(present)  # pyright: ignore[reportUnknownMemberType]
        # Compare exact stores and each numeric storage path independently.
        for number_path, values in ((1, column.ints), (2, column.floats)):
            local = rows[column.path[rows] == number_path]
            distinct, indices = np.unique(values[local], return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
            matches = np.asarray([compare(value.item()) for value in distinct], dtype=np.bool_)
            answer[local] = matches[indices]
        local = rows[column.path[rows] == 3]
        if len(local) and isinstance(column.exact, ExactValues):
            codes = column.exact.codes[local]
            distinct, indices = np.unique(codes, return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
            values = np.asarray([compare(column.exact.pool[int(code)]) for code in distinct], dtype=np.bool_)
            answer[local] = values[indices]
        else:
            for row in local:
                answer[row] = matches_value(column.value_at(int(row)))
    return answer


def _all_targets(relation: Relation, matches: Mask, condition: Entry) -> Mask:
    failed = np.empty(len(relation.targets) + 1, dtype=np.int64)
    failed[0] = 0
    (~matches[relation.targets]).cumsum(out=failed[1:])
    answer = failed[relation.offsets[1:]] == failed[relation.offsets[:-1]]
    answer[relation.state != State.STATED] = _missing_matches(condition)
    return answer


def named_by(relation: Relation, holders: Mask) -> Ints:
    """What some holders name in a relation."""
    sizes = relation.offsets[1:] - relation.offsets[:-1]
    return relation.targets[holders.repeat(sizes)]  # pyright: ignore[reportUnknownMemberType]


def related_rows(
    tables: Mapping[str, Table], kind: str, rows: Ints, relations: Sequence[tuple[str, Receiver]]
) -> set[int] | None:
    """The elements that some rows come to through relations, or `None` if this is not known."""
    for head, receiver in relations:
        if equipment_reference(field(kind, head)):
            return None
        table = tables[kind]
        effective = table.get_effective(head)
        column = table.get_column(head) if effective is None else effective.value
        if isinstance(column, ReferenceColumn):
            targets = column.targets[rows]
        elif (relation := table.get_relation(head)) is not None:
            holders = np.zeros(len(table), dtype=np.bool_)
            holders[rows] = True
            targets = named_by(relation, holders)
        else:
            return None
        kind, rows = receiver.target, np.unique(targets[targets >= 0])  # pyright: ignore[reportUnknownMemberType]
    return set(map(int, rows))


def _inside(table: Table, roots: Ints) -> Mask:
    result = np.zeros(len(table), dtype=np.bool_)
    result[roots] = True
    if not len(roots):
        return result
    holder = cast(ReferenceColumn, table.column("holder")).targets
    children = (holder >= 0) & ~result
    while children.any():
        rows = children.nonzero()[0]
        added = rows[result[holder[rows]]]
        if not len(added):
            break
        result[added] = True
        children[added] = False
    return result


def _lookup(
    table: Table,
    text: str,
    place: Place,
    holder: str = "",
    *,
    parsed: Entry | None = None,
) -> Ints:
    relative = False
    try:
        query = parsed if parsed is not None and parsed.address is not None else Entry(text, place)
        absolute, steps = query.address or address_parts(query, table.kind)
        relative = bool(holder) and not absolute
        if relative:
            _, prefix = address_parts(Entry(holder, place), "holder")
            steps = (*prefix, *steps)
            spelling = address_text((False, steps))
        else:
            spelling = text
        rows = table._pattern_rows(Entry(spelling, place, (True, steps)))  # pyright: ignore[reportPrivateUsage]
        return cast(Ints, rows) if isinstance(rows, np.ndarray) else np.fromiter(rows, np.int64)
    except Refused as error:
        if relative and len(error.refusals) == 1 and error.refusals[0].rule == "name-does-not-resolve":
            issue = error.refusals[0]
            raise refuse(
                issue.rule,
                f"{text!r} names no record under {holder!r}: a relative name reads from its holder; "
                f"write {'/' + text!r} for a record at the root",
                *issue.places or (place,),
                elements=issue.elements,
                missing_rule=issue.missing_rule,
            ) from error
        if not error.refusals[0].places or error.refusals[0].places[0].source == "<argument>":
            refusal = error.refusals[0]
            raise refuse(
                refusal.rule,
                refusal.message,
                place,
                elements=refusal.elements,
                missing_rule=refusal.missing_rule,
            ) from error
        raise


def link_pairs(
    tables: Mapping[str, Table], selectors: Mapping[int, tuple[Entry, Entry, Entry]]
) -> dict[int, Ints | Refused]:
    """Join literal wire selectors to candidates from one level's address index.

    A node operand names its whole subtree. Use the actual parents of the two
    endpoints so that a small selection never needs a mask over the entire network.
    Errors belong to individual operands, including when a link has no candidates.
    """
    links = tables["links"]
    target, a, b = end_targets(links)
    nodes = tables[target]
    parents = cast(ReferenceColumn, nodes.column("holder")).targets
    roots: dict[str, set[int]] = {}
    wires: dict[str, Ints] = {}
    chosen: dict[tuple[str, str, str], Ints] = {}
    result: dict[int, Ints | Refused] = {}

    def contains(allowed: set[int], row: int) -> bool:
        while row >= 0:
            if row in allowed:
                return True
            row = int(parents[row])
        return False

    for index, (link, first, second) in selectors.items():
        name, left, right = cast(str, link.value), cast(str, first.value), cast(str, second.value)
        key = name, left, right
        try:
            if key not in chosen:
                for text, operand in ((left, first), (right, second)):
                    if text not in roots:
                        roots[text] = set(map(int, _lookup(nodes, text, operand.place, parsed=operand)))
                if name not in wires:
                    wires[name] = _lookup(links, name, link.place, parsed=link)
                x, y = roots[left], roots[right]
                rows: list[int] = []
                for row in wires[name].tolist():
                    i, j = a.item(row), b.item(row)
                    if (contains(x, i) and contains(y, j)) or (contains(x, j) and contains(y, i)):
                        rows.append(row)
                chosen[key] = immutable(rows, np.int64)
            result[index] = chosen[key]
        except Refused as error:
            result[index] = error
    return result


def _reference_test(table: Table, condition: Entry, holder: str, lookup: OperandLookup | None = None) -> Mask:
    value = condition.value
    if isinstance(value, str):
        if lookup is None:
            return _inside(table, _lookup(table, value, condition.place, holder, parsed=condition))
        rows = lookup(table.kind, condition)
        return _inside(table, rows[rows >= 0])
    if isinstance(value, tuple):
        matches = np.zeros(len(table), dtype=np.bool_)
        for part in value:
            matches |= _reference_test(table, part, holder, lookup)
        return matches
    if isinstance(value, dict):
        if value.keys() == {"not"}:
            return ~_reference_test(table, value["not"], holder, lookup)
        if value.keys() == {"exists"} and isinstance(value["exists"].value, bool):
            return np.full(len(table), value["exists"].value, dtype=np.bool_)
    raise refuse("invalid-condition", "a reference condition names an address", condition.place)


def _operand_holder(kind: str, target: str, position: Cells, holder: str) -> str:
    if not holder:
        return ""
    return address_start(address_position(position).get("scope"), target, ((kind, holder),)) or ""


def check_condition_references(
    tables: Mapping[str, Table], kind: str, condition: Entry, holders: Sequence[tuple[str, str]] = ()
) -> None:
    for use in condition_name_operands(condition, kind):
        targets = name_targets(use.position)
        if len(targets) != 1 or (table := tables.get(targets[0])) is None:
            continue
        operand = use.entry
        if not referenced_variables(operand):
            holder = address_start(use.position.get("scope"), table.kind, holders) or ""
            _lookup(table, cast(str, operand.value), operand.place, holder, parsed=operand)


def end_targets(table: Table) -> tuple[str, Ints, Ints]:
    if table.kind == "physical":
        effective = table.get_effective("ends")
        if effective is not None and isinstance(ends := effective.value, PhysicalEndsColumn):
            return table.kind, ends.first, ends.second
    a = cast(ReferenceColumn, table.column("end_a"))
    b = cast(ReferenceColumn, table.column("end_b"))
    return a.target_kind, a.targets, b.targets


def _match_slot(targets: Ints, matches: Mask, condition: Entry, candidates: Mask) -> Mask:
    present = candidates & (targets >= 0)
    result = np.full(len(targets), _missing_matches(condition), dtype=np.bool_)
    result[present] = matches[targets[present]]
    return result


def _equipment_column(
    tables: Mapping[str, Table], table: Table, path: str, position: Cells, candidates: Mask
) -> ReferenceColumn:
    column = table.column(path)
    assert isinstance(column, ValueColumn)
    target = tables[cast(str, position["target"])]
    present = candidates & (column.codes >= 0)
    used = np.zeros(len(column.pool), dtype=np.bool_)
    used[column.codes[present]] = True
    targets = np.full(len(used), -1, dtype=np.int64)
    targets[used] = target.rows(cast(str, column.pool[int(code)]) for code in used.nonzero()[0])
    rows = np.full(len(table), -1, dtype=np.int64)
    rows[present] = targets[column.codes[present]]
    return references(rows, column.place, target.kind, target.addresses)


def _match_field(
    tables: Mapping[str, Table],
    table: Table,
    key: str,
    rule: Entry,
    holder: str,
    candidates: Mask,
) -> Mask:
    if isinstance(table, LinkTable) and "." in key:
        spelled = table._spelled(key, candidates.nonzero()[0])  # pyright: ignore[reportPrivateUsage]
        if spelled.keys() != {key}:
            out = np.zeros(len(table), dtype=np.bool_)
            for path, rows in spelled.items():
                part = np.zeros(len(table), dtype=np.bool_)
                part[rows] = True
                out |= part & _match_spelled(tables, table, path, rule, holder, part)
            return out
    return _match_spelled(tables, table, key, rule, holder, candidates)


def _match_spelled(
    tables: Mapping[str, Table],
    table: Table,
    key: str,
    rule: Entry,
    holder: str,
    candidates: Mask,
) -> Mask:
    """Match a field whose name is written as the table holds it."""
    resolved = condition_path(table.kind, key)
    operand: Cells = resolved.position if not resolved.relations else {}
    if end_position(operand):
        if not isinstance(rule.value, tuple) or len(rule.value) != 2:
            raise refuse("invalid-condition", "ends requires two conditions", rule.place)
        kind, a, b = end_targets(table)
        target = tables[kind]
        scope = _operand_holder(table.kind, target.kind, operand, holder)
        left, right = (_reference_test(target, item, scope) for item in rule.value)
        if table.kind == "physical":
            first, second = rule.value
            return candidates & (
                (_match_slot(a, left, first, candidates) & _match_slot(b, right, second, candidates))
                | (_match_slot(b, left, first, candidates) & _match_slot(a, right, second, candidates))
            )
        present = candidates & (a >= 0) & (b >= 0)
        out = np.zeros(len(table), dtype=np.bool_)
        out[present] = (left[a[present]] & right[b[present]]) | (right[a[present]] & left[b[present]])
        return out
    first, *tail = resolved.steps
    dot = bool(tail)
    rest = ".".join(tail)
    if isinstance(table, LinkTable) and first in DIRECTIONAL_FIELDS:
        if dot:
            raise refuse(
                "type",
                f"{key!r} is not a matchable field. Compare a field with one value",
                rule.place,
                elements=(key,),
            )
        effective_value = table.get_effective(first)
        value = table.column(first) if effective_value is None else effective_value.value
        if _needs_value(rule) and isinstance(value, ValueColumn):
            selected = (candidates & (value.state == State.STATED)).nonzero()[0]
            directional = {
                int(code)
                for code in np.unique(value.codes[selected])  # pyright: ignore[reportUnknownMemberType]
                if isinstance(value.pool[int(code)], Mapping)
            }
            if directional:
                wires = tuple(
                    table.identity(int(row)) for row in selected if int(value.codes[row]) in directional
                )
                raise refuse(
                    "type",
                    f"{first!r} on {', '.join(map(repr, wires))} differs by direction. "
                    "Compare a field with one value",
                    rule.place,
                    elements=wires,
                )
    if dot and not resolved.relations and resolved.position.get("con") == "Free":
        return _value_mask(table.column(key), rule, candidates)
    if not resolved.alternatives and not resolved.relations and table.get_relation(first) is None:
        raise refuse("invalid-condition", f"{table.kind} has no field {key!r}", rule.place, elements=(key,))
    column = table.get_column(key)
    if resolved.kind == "physical" and not dot and key == "length":
        length = table.effective("length").value
        comparing = _needs_value(rule)
        if comparing:
            covered = candidates & (length.state != State.STATED)
            if covered.any():
                missing = tuple(table.address(covered.nonzero()[0]))
                raise refuse(
                    "missing-fact",
                    f"Write length on {', '.join(missing)} before comparing it",
                    rule.place,
                    elements=missing,
                )
    leading = resolved.relations[0][0] if resolved.relations else key
    position = field(table.kind, leading)
    if equipment_reference(position):
        dot = leading != key
        rest = key[len(leading) + 1 :]
        operand = position
        column = _equipment_column(tables, table, leading, position, candidates)
    elif dot and not resolved.relations and resolved.alternatives:
        projected = column if column is not None else table.column(key)
        return _value_mask(projected, rule, candidates)
    if column is None:
        column = table.get_column(first)
    if not equipment_reference(position) and (effective := table.get_effective(key if not dot else first)):
        column = effective.value
    if isinstance(column, ReferenceColumn):
        target = tables[column.target_kind]
        present = (column.targets >= 0) & candidates
        child_candidates = np.zeros(len(target), dtype=np.bool_)
        child_candidates[column.targets[present]] = True
        matches = (
            _match_field(tables, target, rest, rule, "", child_candidates)
            if dot
            else _reference_test(target, rule, _operand_holder(table.kind, target.kind, operand, holder))
        )
        out = np.full(len(table), _missing_matches(rule), dtype=np.bool_)
        out[present] = matches[column.targets[present]]
        return out
    if (
        column is not None
        and not dot
        and (
            operand.get("distinct")
            or (key == "via" and isinstance(rule.value, dict) and rule.value.keys() == {"exists"})
        )
    ):
        return _value_mask(column, rule, candidates)
    relation = table.get_relation(first)
    if relation is not None:
        target = tables[relation.target_kind]
        selected = candidates.repeat(np.diff(relation.offsets))  # pyright: ignore[reportUnknownMemberType]
        child_candidates = np.zeros(len(target), dtype=np.bool_)
        child_candidates[relation.targets[selected]] = True
        matches = (
            _match_field(tables, target, rest, rule, "", child_candidates)
            if dot
            else _reference_test(target, rule, _operand_holder(table.kind, target.kind, operand, holder))
        )
        return _all_targets(relation, matches, rule)
    if column is not None and not dot:
        return _value_mask(column, rule, candidates)
    if isinstance(column, ValueColumn):
        return _value_mask(column, rule, candidates, tuple(tail))
    raise refuse("invalid-condition", f"{table.kind} has no field {key!r}", rule.place, elements=(key,))


def _match(
    tables: Mapping[str, Table],
    table: Table,
    match: Entry,
    holder: str,
    candidates: Mask,
) -> Mask:
    if isinstance(match.value, tuple):
        mask = np.zeros(len(table), dtype=np.bool_)
        for branch in match.value:
            mask |= _match(tables, table, branch, holder, candidates)
        return mask
    mask = np.ones(len(table), dtype=np.bool_)

    def apply(prefix: str, rules: Mapping[str, Entry]) -> None:
        for key, rule in rules.items():
            path = f"{prefix}.{key}" if prefix else key
            if (
                isinstance(rule.value, dict)
                and rule.value
                and not rule.value.keys() & _CONDITION_OPERATORS
                and not free_condition_leaf(table.kind, path)
                and not isinstance(table.get_column(path), (FlagColumn, NumericColumn))
            ):
                apply(path, rule.value)
            else:
                mask[:] &= _match_field(tables, table, path, rule, holder, candidates)

    apply("", fields(match, "match"))
    return mask


def select_entry(
    tables: Mapping[str, Table],
    kind: str,
    entry: Entry,
    holder: str = "",
    *,
    lookup: Callable[[Entry], Ints] | None = None,
    contexts: int = 1,
    options: Cells | None = None,
    operand_lookup: OperandLookup | None = None,
) -> Ints:
    options = selection_options() if options is None else options

    def address(clause: Entry) -> Ints:
        if lookup is not None:
            return lookup(clause)
        return _lookup(tables[kind], cast(str, clause.value), clause.place, holder, parsed=clause)

    def selection(child: Entry) -> Ints:
        return select_entry(
            tables,
            kind,
            child,
            holder,
            lookup=lookup,
            contexts=contexts,
            options=options,
            operand_lookup=operand_lookup,
        )

    clause = entry
    if isinstance(clause.value, str):
        return address(clause)
    if isinstance(clause.value, tuple):
        return union_blocks([selection(item) for item in clause.value], contexts, clause)
    body = fields(clause, "selection")
    if kind == "links" and full_link_reference(clause):
        links = cast(LinkTable, tables[kind])
        names: list[str] = []
        for key in ("link", "from", "to"):
            item = body[key]
            if not isinstance(item.value, str):
                raise refuse("type", f"{key} must name one address", item.place)
            names.append(
                f"{holder}/{item.value}" if holder and not item.value.startswith("/") else item.value
            )
        try:
            return links.link_rows(((names[0], names[1], names[2]),))
        except Refused as error:
            raise Refused(
                tuple(replace(issue, places=(clause.place,)) for issue in error.refusals)
            ) from error
    if "from" in body:
        raise selection_from_refusal(body, takes_links=kind == "links")
    if body.keys() - ({kind} | options.keys()):
        raise refuse("unknown-key", f"invalid selection for {kind}", clause.place)
    if "group_by" in body and not isinstance(body["group_by"].value, str):
        raise refuse("type", "group_by must name a field", body["group_by"].place)
    target = selection_operand(clause, kind)
    rows = address(Entry("**", clause.place)) if target is None else selection(target)
    if "match" not in body:
        return rows
    return filter_rows(
        tables,
        tables[kind],
        rows,
        body,
        holder,
        operand_lookup=operand_lookup,
        contexts=contexts,
    )


def _scoped_reference(table: Table, rows: Ints, rule: Entry, lookup: OperandLookup) -> Mask:
    raw = rule.value
    if isinstance(raw, tuple):
        answer = np.zeros(rows.shape, dtype=np.bool_)
        for choice in raw:
            answer |= _scoped_reference(table, rows, choice, lookup)
        return answer
    if isinstance(raw, dict):
        if raw.keys() == {"exists"} and isinstance(raw["exists"].value, bool):
            return (rows >= 0) == raw["exists"].value
        if raw.keys() == {"not"}:
            return (rows >= 0) & ~_scoped_reference(table, rows, raw["not"], lookup)
    if not isinstance(raw, str):
        raise refuse("invalid-condition", "a reference condition names an address", rule.place)
    targets = lookup(table.kind, rule)
    if targets.ndim == 1:
        return _inside(table, targets[targets >= 0])[np.maximum(rows, 0)] & (rows >= 0)
    ancestors = rows.copy()
    parents = cast(ReferenceColumn, table.column("holder")).targets
    result = np.zeros(rows.shape, dtype=np.bool_)
    while (active := ancestors >= 0).any():
        result |= (ancestors[:, :, None] == targets[:, None, :]).any(axis=-1) & active
        ancestors[active] = parents[ancestors[active]]
    return result


def _scoped_match(
    tables: Mapping[str, Table],
    table: Table,
    rows: Ints,
    condition: Entry,
    holder: str,
    candidates: Mask,
    lookup: OperandLookup,
) -> Mask:
    if isinstance(condition.value, tuple):
        result = np.zeros(rows.shape, dtype=np.bool_)
        for branch in condition.value:
            result |= _scoped_match(tables, table, rows, branch, holder, candidates, lookup)
        return result
    active = rows >= 0
    result = active.copy()
    indexes = np.maximum(rows, 0)
    for path, rule in match_leaves(condition, kind=table.kind):
        resolved = condition_path(table.kind, path)
        position: Cells = resolved.position if not resolved.relations else {}
        if end_position(position):
            if not isinstance(rule.value, tuple) or len(rule.value) != 2:
                raise refuse("invalid-condition", "ends requires two conditions", rule.place)
            left, right = rule.value
            kind, a, b = end_targets(table)
            target = tables[kind]
            first, last = a[indexes], b[indexes]
            first[~active] = -1
            last[~active] = -1
            result &= (
                _scoped_reference(target, first, left, lookup)
                & _scoped_reference(target, last, right, lookup)
            ) | (
                _scoped_reference(target, first, right, lookup)
                & _scoped_reference(target, last, left, lookup)
            )
            continue
        if position.get("con") == "Ref":
            column = table.effective(path).value
            if isinstance(column, ReferenceColumn):
                target = tables[column.target_kind]
                referenced = column.targets[indexes]
                referenced[~active] = -1
                result &= _scoped_reference(target, referenced, rule, lookup)
                continue
        relation = table.get_relation(path)
        if (
            relation is not None
            and position.get("con") in {"Ref", "Sel", "Seq"}
            and not position.get("distinct")
        ):
            sizes = relation.offsets[indexes + 1] - relation.offsets[indexes]
            if not len(relation.targets):
                result &= _missing_matches(rule)
                continue
            admit(indexes.size * int(sizes.max(initial=0)), "selection relations", rule.place)
            slots = np.arange(int(sizes.max(initial=0)), dtype=np.int64)
            at = relation.offsets[indexes][..., None] + slots
            inside = (slots < sizes[..., None]) & active[..., None]
            referenced = np.full(at.shape, -1, dtype=np.int64)
            referenced[inside] = relation.targets[at[inside]]
            flat = referenced.reshape(rows.shape[0], -1)
            matched = _scoped_reference(tables[relation.target_kind], flat, rule, lookup)
            all_targets = (matched.reshape(referenced.shape) | ~inside).all(axis=-1)
            stated = relation.state[indexes] == State.STATED
            result &= (stated & all_targets) | (~stated & _missing_matches(rule))
            continue
        written = Entry({path: rule}, condition.place)
        result &= _match(tables, table, written, holder, candidates)[indexes]
    return result


def filter_rows(
    tables: Mapping[str, Table],
    table: Table,
    rows: Ints,
    body: Mapping[str, Entry],
    holder: str = "",
    *,
    operand_lookup: OperandLookup | None = None,
    contexts: int = 1,
) -> Ints:
    """Apply conditions to a declared roster, preserving member contexts."""
    condition = body.get("match")
    if condition is None:
        return rows
    check_match_operands(condition, table.kind)
    condition = agree_match_operands(condition, table.kind)
    if (
        isinstance(condition.value, dict)
        and len(condition.value) == 1
        and rows.ndim == 1
        and operand_lookup is None
        and len(rows) < len(table)
    ):
        ((path, rule),) = condition.value.items()
        column = table.get_column(path)
        if isinstance(column, NumericColumn):
            position = condition_path(table.kind, path)
            if (
                len(position.steps) != 1
                or position.relations
                or not position.alternatives
                or table.get_relation(path) is not None
                or (table.kind, path) == ("physical", "length")
            ):
                column = None
            elif (effective := table.get_effective(path)) is not None:
                column = effective.value if isinstance(effective.value, NumericColumn) else None
        if isinstance(column, NumericColumn) or (
            isinstance(column, ValueColumn) and free_condition_leaf(table.kind, path)
        ):
            if variable := condition_variable(condition):
                raise refuse("unbound-variable", f"unbound variable in {variable.value!r}", variable.place)
            if len(rows) == 1 and (row := int(rows[0])) >= 0:
                compare = value_test(rule)
                keep = (
                    compare(column.value_at(row))
                    if column.state[row] == State.STATED
                    else _missing_matches(rule)
                )
                return rows if keep else rows[:0]
            chosen = rows[rows >= 0]
            hits = _value_mask(column.take(chosen), rule, np.ones(len(chosen), dtype=np.bool_))
            return immutable(chosen[hits], np.int64)
    match = np.ones(len(table), dtype=np.bool_)
    scoped = None
    if variable := condition_variable(condition):
        raise refuse("unbound-variable", f"unbound variable in {variable.value!r}", variable.place)
    candidates = np.zeros(len(table), dtype=np.bool_)
    candidates[rows[rows >= 0]] = True
    if operand_lookup is not None and rows.size:
        admit(contexts * rows.shape[-1], "selection", condition.place)
        rows = np.broadcast_to(rows, (contexts, rows.shape[-1]))  # pyright: ignore[reportUnknownMemberType]
        scoped = _scoped_match(tables, table, rows, condition, holder, candidates, operand_lookup)
    else:
        match &= _match(tables, table, condition, holder, candidates)
    if not rows.size:
        return rows
    present = rows >= 0
    present[present] = match[rows[present]]
    if scoped is not None:
        present &= scoped
    if rows.ndim == 1:
        return immutable(rows[present], np.int64)
    retained = rows.copy()
    retained[~present] = -1
    return immutable(retained, np.int64)


def leaf_rows(table: Table, roots: Sequence[int] | Ints) -> tuple[int, ...]:
    """Expand selected node rows to distinct leaves in address order."""
    leaves = cast(FlagColumn, table.column("is_leaf")).values
    boundary = cast(NumericColumn, table.column("subtree_end")).ints
    selected: list[int] = []
    stop = 0
    for row in sorted(set(map(int, roots))):
        if row >= stop:
            stop = int(boundary[row])
            selected.extend(leaf for leaf in range(row, stop) if leaves[leaf])
    return tuple(selected)


def select_demands(tables: Mapping[str, Table], selector: Entry) -> Ints:
    """Select demand leaves. A set stands for its leaves, and a match reads the facts of each leaf."""
    demands = tables["demands"]
    sets = cast(FlagColumn, demands.column("is_set")).values
    holders = cast(ReferenceColumn, demands.column("holder")).targets
    children: dict[int, list[int]] = defaultdict(list)
    for row, parent in enumerate(map(int, holders)):
        if parent >= 0:
            children[parent].append(row)

    def lookup(operand: Entry) -> Ints:
        expanded = set(map(int, select_entry(tables, "demands", operand)))
        work = list(expanded)
        while work:
            for child in children.get(work.pop(), ()):
                if child not in expanded:
                    expanded.add(child)
                    work.append(child)
        return immutable([row for row in sorted(expanded) if not sets[row]], np.int64)

    return select_entry(tables, "demands", selector, lookup=lookup)


def select_typed(tables: Mapping[str, Table], entry: Entry) -> Rows:
    body = entry.value
    if not isinstance(body, dict):
        raise refuse("selection-kind", "a selection must write one kind", entry.place)
    kinds = body.keys() & set(KINDS)
    if len(kinds) != 1:
        raise refuse("selection-kind", "a selection must write one kind", entry.place)
    kind = next(iter(kinds))
    if kind not in tables:
        raise refuse("selection-kind", f"no selection kind {kind!r}", entry.place)
    rows = select_entry(tables, kind, entry)
    return Rows(kind, immutable(np.unique(rows), np.int64))  # pyright: ignore[reportUnknownMemberType]

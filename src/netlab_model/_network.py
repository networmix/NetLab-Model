"""Build the node forest and link pairs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from heapq import nsmallest
from itertools import product
from types import MappingProxyType
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._address_resolution import literal_family, merge_context_rows
from ._addressing import LinkAddresses
from ._agreement import agree_resolved, equal_rows, packed_rows
from ._blueprints import instance_body
from ._columns import (
    Effective,
    Ints,
    NumericColumn,
    PlaceIndex,
    ValueColumn,
    constant,
    flags,
    gather_rows,
    immutable,
    integers,
    place_relation,
    references,
    source_kinds,
)
from ._grammar import (
    address_order,
    address_parts,
    address_text,
    conditional_selection,
    direction_key_variables,
    is_reference,
    selection_operand,
    shared_end_variables,
)
from ._layout import (
    Layout,
    Population,
    RowBinding,
    RowsFill,
    concat,
    empty_selection_members,
    extra_fields,
    gather,
    nearest_sources,
    rank_rows,
    row_bindings,
    stated_sources,
)
from ._members import batches, coordinate_key
from ._patterns import captures, terms, unbind_index
from ._records import (
    Entry,
    Place,
    Refusal,
    RefusalOwner,
    Refused,
    condition_variables,
    fields,
    plain_value,
    refuse,
)
from ._resolution import (
    IncompleteFamily,
    address_bindings,
    batch_width,
    join_address,
    population_address,
    referenced_variables,
    required,
    resolve,
)
from ._schema import field
from ._selection import filter_rows
from ._size import admit, row_limit
from ._statements import addresses, bound_condition_rows, check_bound_operands, substitute
from ._tables import LinkTable, Table, WireBindings, holding_nodes
from ._warnings import UnpairedEnd, UnpairedLinkEnds


def _member_end_rows(rows: Ints, writer: Population) -> Ints:
    if len(rows) == writer.size:
        return rows
    if len(rows) == 1:
        return np.broadcast_to(rows, (writer.size, rows.shape[1]))  # pyright: ignore[reportUnknownMemberType]
    return rows.repeat(writer.size // len(rows), axis=0)


def _scope_width(writer: Population, holder: Population | None) -> int:
    return writer.size if holder is None else writer.size // holder.size


def _link_children(body: Mapping[str, Entry]) -> dict[str, Entry]:
    entry = body.get("links")
    return fields(entry, "links") if entry is not None and not is_reference(entry, "links") else {}


def _end_writer(group: Population) -> Population:
    while "ends" not in group.body and group.parent is not None and group.parent.owner_kind == "link_members":
        group = group.parent
    return group


def _empty_link_end(label: str, end: Entry, writer: Population | None, rows: Ints) -> Refused:
    return refuse(
        "selection-finds-nothing",
        f"{label}: selection finds nothing",
        end.place,
        elements=empty_selection_members(writer, rows) if writer is not None else (),
    )


def _free_end_variables(ends: Entry, group: Population) -> set[str]:
    a, b = cast(tuple[Entry, Entry], ends.value)
    shared = shared_end_variables(a, b)
    return shared - row_bindings(group, shared).keys() if shared else shared


def _remove_free_variables(entry: Entry, shared: set[str]) -> Entry:
    if isinstance(entry.value, dict):
        return replace(
            entry, value={key: _remove_free_variables(value, shared) for key, value in entry.value.items()}
        )
    if isinstance(entry.value, tuple):
        return replace(entry, value=tuple(_remove_free_variables(value, shared) for value in entry.value))
    if entry.address:
        absolute, steps = entry.address
        return replace(
            entry,
            address=(
                absolute,
                tuple(
                    (
                        name,
                        tuple(unbind_index(term, shared) for term in terms(index))
                        if index is not None
                        else None,
                    )
                    for name, index in steps
                ),
            ),
        )
    return entry


def _pairing_items(entry: Entry) -> Iterator[Entry]:
    """Keep each address item together with the filters on its scope."""
    if isinstance(entry.value, tuple):
        for item in entry.value:
            yield from _pairing_items(item)
    elif isinstance(entry.value, dict) and (scope := selection_operand(entry, "nodes")) is not None:
        for item in _pairing_items(scope):
            yield replace(entry, value={**entry.value, "nodes": item})
    else:
        yield entry


_EndGroups = dict[tuple[tuple[int, int | str], ...], list[int]]


def _captures_by_row(
    items: Iterable[tuple[Entry, list[int]]],
    layout: Layout,
    holder: Population | None,
    local: int,
    shared: set[str],
) -> _EndGroups:
    origin = population_address(holder, local)
    depth = len(origin.split("/")) if origin else 0
    names = sorted(shared)
    found: _EndGroups = {}
    for selector, rows in items:
        patterns = tuple(addresses(selector, "nodes"))
        for row in rows:
            actual = address_parts(Entry(layout.addresses[row], selector.place), "end")[1]
            for source, pattern in patterns:
                absolute = source.address is not None and source.address[0]
                for bindings in captures(pattern, actual if absolute else actual[depth:], {}):
                    if shared <= bindings.keys():
                        key = tuple(coordinate_key(bindings[name]) for name in names)
                        found.setdefault(key, []).append(row)
    return found


@dataclass(slots=True)
class _EndCoverage:
    unmatched: int = 0
    total: int = 0
    examples: list[str] = dataclass_field(default_factory=list[str])


@dataclass(slots=True)
class _LinkCoverage:
    record: str
    place: Place
    variables: set[str] = dataclass_field(default_factory=set[str])
    instances: int = 0
    ends: tuple[_EndCoverage, _EndCoverage] = dataclass_field(
        default_factory=lambda: (_EndCoverage(), _EndCoverage())
    )


def _unpaired(side: _EndGroups, opposite: _EndGroups) -> tuple[set[int], int]:
    selected: set[int] = set()
    paired: set[int] = set()
    for key, rows in side.items():
        selected.update(rows)
        other = opposite.get(key)
        if other:
            first = other[0]
            if any(row != first for row in other):
                paired.update(rows)
            else:
                paired.update(row for row in rows if row != first)
    return selected - paired, len(selected)


@dataclass(slots=True)
class _Wires:
    member: Ints
    a: Ints
    b: Ints
    a_place: Ints
    b_place: Ints


@dataclass(slots=True)
class _WireRecipe:
    population: Population
    left: Ints
    right: Ints
    place: Place
    repeat: int
    left_place: int | Ints
    right_place: int | Ints
    owner: RefusalOwner


def _context_places(cohort: list[_WireRecipe], field: str) -> Ints:
    marks = [cast(int | Ints, getattr(recipe, field)) for recipe in cohort]
    if all(isinstance(mark, int) for mark in marks):
        counts = np.asarray([len(recipe.left) for recipe in cohort], dtype=np.int64)
        return np.asarray(marks, dtype=np.int64).repeat(counts)
    return concat(
        [
            constant(mark, len(recipe.left), np.int64) if isinstance(mark, int) else mark
            for recipe, mark in zip(cohort, marks, strict=True)
        ]
    )


def _wire_places(
    cohort: list[_WireRecipe],
    left: Ints,
    right: Ints,
    owners: Ints,
    admitted: NDArray[np.bool_],
    order: Ints,
    unique: NDArray[np.bool_],
    pairs: Ints,
    places: PlaceIndex,
) -> tuple[Ints, Ints]:
    if not len(pairs):
        return owners, owners
    forward = bool((left.max(axis=1) < right.min(axis=1)).all())
    reverse = bool((right.max(axis=1) < left.min(axis=1)).all())
    recipe = cohort[0]
    if (
        len(cohort) == 1
        and (forward or reverse)
        and isinstance(recipe.left_place, int)
        and isinstance(recipe.right_place, int)
    ):
        a, b = (recipe.right_place, recipe.left_place) if reverse else (recipe.left_place, recipe.right_place)
        return constant(a, len(pairs), np.int64), constant(b, len(pairs), np.int64)
    lhs, rhs = (_context_places(cohort, field) for field in ("left_place", "right_place"))
    by_context = owners[pairs]
    if forward or reverse:
        return (rhs[by_context], lhs[by_context]) if reverse else (lhs[by_context], rhs[by_context])
    starts = unique.nonzero()[0]
    orientation = (left[:, :, None] > right[:, None, :]).ravel()[admitted][order]
    flipped = orientation[starts][pairs]
    a = np.where(flipped, rhs[by_context], lhs[by_context])  # pyright: ignore[reportUnknownMemberType]
    b = np.where(flipped, lhs[by_context], rhs[by_context])  # pyright: ignore[reportUnknownMemberType]
    forward_seen = np.logical_or.reduceat(orientation, starts)  # pyright: ignore[reportUnknownMemberType]
    all_reverse = np.logical_and.reduceat(orientation, starts)  # pyright: ignore[reportUnknownMemberType]
    ambiguous = (forward_seen != all_reverse)[pairs]
    if ambiguous.any():
        needed = np.zeros(len(left), dtype=np.bool_)
        needed[by_context[ambiguous]] = True
        whole = np.full(len(left), -1, dtype=np.int64)
        offset = 0
        for r in cohort:
            end = offset + len(r.left)
            if needed[offset:end].any():
                whole[offset:end] = places.add(r.place)
            offset = end
        a[ambiguous] = b[ambiguous] = whole[by_context[ambiguous]]
    return a, b


def _disjoint_places(
    cohort: list[_WireRecipe], pairs: Ints, stride: int, first: str, second: str
) -> tuple[Ints, Ints]:
    a, b = (cast(int | Ints, getattr(cohort[0], field)) for field in (first, second))
    if len(cohort) == 1 and isinstance(a, int) and isinstance(b, int):
        return constant(a, len(pairs), np.int64), constant(b, len(pairs), np.int64)
    contexts = pairs // stride
    return _context_places(cohort, first)[contexts], _context_places(cohort, second)[contexts]


def _pair_records(
    cohorts: Iterable[list[_WireRecipe]],
    refusals: list[Refusal],
    places: PlaceIndex,
) -> list[_Wires]:
    wires: list[_Wires] = []
    for cohort in cohorts:
        repeat = cohort[0].repeat
        left = concat([r.left for r in cohort])
        right = concat([r.right for r in cohort])
        contexts, lsize, rsize = len(left), left.shape[1], right.shape[1]
        disjoint = 0
        general: tuple[Ints, NDArray[np.bool_], Ints, NDArray[np.bool_]] | None = None
        if lsize and rsize and (left >= 0).all() and (right >= 0).all():
            if (left.max(axis=1) < right.min(axis=1)).all():
                disjoint = 1
            elif (right.max(axis=1) < left.min(axis=1)).all():
                disjoint = -1
        if disjoint:
            low, high = (left, right) if disjoint == 1 else (right, left)
            a = low.repeat(high.shape[1], axis=1).ravel()
            b = np.broadcast_to(high[:, None, :], (contexts, low.shape[1], high.shape[1])).ravel()  # pyright: ignore[reportUnknownMemberType]
            pair_counts = np.full(contexts, lsize * rsize, dtype=np.int64)
        else:
            first = np.minimum(left[:, :, None], right[:, None, :]).ravel()
            second = np.maximum(left[:, :, None], right[:, None, :]).ravel()
            distinct = (first != second) & (first >= 0)
            a, b = first[distinct], second[distinct]
            holder = np.arange(contexts).repeat(lsize * rsize)[distinct]
            order = np.lexsort((b, a, holder))  # pyright: ignore[reportUnknownMemberType]
            a, b, holder = a[order], b[order], holder[order]
            unique = np.ones(len(holder), dtype=np.bool_)
            unique[1:] = (a[1:] != a[:-1]) | (b[1:] != b[:-1]) | (holder[1:] != holder[:-1])
            pair_counts = np.bincount(holder[unique], minlength=contexts)
            general = holder[unique], distinct, order, unique
        missing = (pair_counts == 0).nonzero()[0]
        if len(missing):
            lengths = np.asarray([len(r.left) for r in cohort], dtype=np.int64)
            ends = lengths.cumsum()
            owners = cast(Ints, ends.searchsorted(missing, side="right"))  # pyright: ignore[reportUnknownMemberType]
            for owner, context in zip(cast(list[int], owners.tolist()), missing.tolist(), strict=True):
                recipe = cohort[owner]
                start = 0 if owner == 0 else int(ends[owner - 1])
                member = population_address(recipe.population, (context - start) * repeat)
                refusals.append(
                    Refusal(
                        "link-has-no-pair",
                        f"link {member!r}: ends do not join two different nodes",
                        (recipe.place,),
                        (member,),
                        owner=recipe.owner,
                    )
                )
        members = concat(
            [np.arange(r.population.start, r.population.start + r.population.size) for r in cohort]
        )
        offsets = pair_counts.cumsum() - pair_counts
        member_counts = pair_counts.repeat(repeat)
        slots = np.arange(len(members)).repeat(member_counts)
        within = np.arange(len(slots)) - (member_counts.cumsum() - member_counts).repeat(member_counts)
        pairs = offsets[slots // repeat] + within
        if general is None:
            first, second = ("left_place", "right_place") if disjoint == 1 else ("right_place", "left_place")
            a_marks, b_marks = _disjoint_places(cohort, pairs, lsize * rsize, first, second)
        else:
            a_marks, b_marks = _wire_places(cohort, left, right, *general, pairs, places)
            mask = general[3]
            a, b = a[mask], b[mask]
        wires.append(_Wires(members[slots], a[pairs], b[pairs], a_marks, b_marks))
    return wires


class Network:
    def __init__(
        self,
        blueprints: Mapping[str, Entry],
        places: PlaceIndex,
        refusals: list[Refusal],
        declared_owners: Mapping[int, tuple[str, ...]] | None = None,
        *,
        rule_end_variables: set[str] | None = None,
        pending_link_holders: frozenset[tuple[str, ...]] = frozenset(),
    ) -> None:
        self.nodes = RowsFill(places, "nodes")
        self.link_members = RowsFill(places, "link_members")
        self._blueprints = blueprints
        self._held_links: list[tuple[Population, dict[str, Entry], tuple[str, Place] | None]] = []
        self._refusals = refusals
        self._wires: list[_Wires] = []
        self._link_coverage: dict[Place, _LinkCoverage] = {}
        self._rule_end_variables = rule_end_variables or set()
        self._direction_captures: dict[tuple[int, int, int], list[dict[str, int | str]]] = {}
        self._holding_groups: set[int] = set()
        self._end_tables: Mapping[str, Table] | None = None
        self._end_layout: Layout | None = None
        self._declared_owners = declared_owners or {}
        self._pending_link_holders = pending_link_holders

    def warnings(self) -> tuple[UnpairedLinkEnds, ...]:
        return tuple(
            UnpairedLinkEnds(
                coverage.place,
                coverage.record,
                tuple(sorted(coverage.variables)),
                coverage.instances,
                tuple(
                    UnpairedEnd(index, end.unmatched, end.total, tuple(end.examples))
                    for index, end in enumerate(coverage.ends, 1)
                    if end.unmatched
                ),
            )
            for coverage in self._link_coverage.values()
        )

    def _record_unpaired(
        self, entry: Entry, group: Population, shared: set[str], keys: list[_EndGroups], layout: Layout
    ) -> None:
        left, right = keys
        place = entry.place
        coverage = self._link_coverage.get(place)
        ends = (_unpaired(left, right), _unpaired(right, left))
        if not any(unpaired for unpaired, _ in ends):
            return
        if coverage is None:
            record = str(place.key_path[-2]) if len(place.key_path) >= 2 else group.name
            first, _ = cast(tuple[Entry, Entry], entry.value)
            coverage = self._link_coverage[place] = _LinkCoverage(record, first.place)
        coverage.variables.update(shared)
        coverage.instances += 1
        for end, (unpaired, total) in zip(coverage.ends, ends, strict=True):
            if unpaired:
                end.unmatched += len(unpaired)
                end.total += total
                end.examples.extend(
                    layout.addresses[row] for row in nsmallest(4 - len(end.examples), unpaired)
                )

    @property
    def has_link_holders(self) -> bool:
        return bool(self._holding_groups)

    def add_nodes(
        self,
        records: Mapping[str, Entry],
        parent: Population | None = None,
        instance: tuple[str, Place] | None = None,
    ) -> None:
        for batch in batches(records, self._refusals, "nodes"):
            name, entry = batch.name, batch.body
            address = join_address(population_address(parent), name)
            try:
                body = fields(entry, address)
                width, counted = batch_width(batch, instance)
                group = self.nodes.add(
                    name, parent, width, counted, entry, body, space=batch.space, origin=batch.family
                )
                if not group.size:
                    continue
                body, takes_blueprint = instance_body(entry, "nodes", address, self._blueprints)
                group.body = body
                child_instance = (population_address(group), entry.place) if takes_blueprint else instance
                child_links = body.get("links")
                if child_links is not None and not is_reference(child_links, "links"):
                    self._held_links.append((group, fields(child_links, "links"), child_instance))
                children = body.get("nodes")
                if children is not None and not is_reference(children, "nodes"):
                    self.add_nodes(fields(children, "nodes"), group, child_instance)
            except Refused as error:
                children = self.nodes.roots if parent is None else parent.children
                if name not in children:
                    self.nodes.add(name, parent, 0, True, entry, {})
                children[name].incomplete = True
                self._refusals.extend(error.refusals)

    def _leaves_below(self, group: Population, local: int) -> Iterator[str]:
        for family in group.children.values():
            for child in (family, *family.variants):
                yield from self._leaves_in_population(child, local)

    def _leaves_in_population(self, child: Population, local: int) -> Iterator[str]:
        for index in range(local * child.width, (local + 1) * child.width):
            if any(descendant.size for descendant in child.children.values()):
                yield from self._leaves_below(child, index)
            else:
                yield population_address(child, index)

    def ends(
        self,
        entry: Entry,
        label: str,
        holder: Population | None = None,
        *,
        writer: Population | None = None,
        bindings: Mapping[str, RowBinding] | None = None,
        leaves: bool = True,
    ) -> Ints:
        if isinstance(entry.value, tuple):
            if not entry.value:
                contexts = writer.size if writer is not None else 1 if holder is None else holder.size
                return np.empty((contexts, 0), dtype=np.int64)
            items = [
                self.ends(
                    item,
                    label,
                    holder,
                    writer=writer,
                    bindings=bindings,
                    leaves=leaves,
                )
                for item in entry.value
            ]
            contexts = len(items[0]) if writer is None else writer.size
            admit(contexts * sum(item.shape[1] for item in items), label, entry.place)
            if writer is not None and any(len(item) != len(items[0]) for item in items):
                items = [_member_end_rows(item, writer) for item in items]
            return np.concatenate(items, axis=1)  # pyright: ignore[reportUnknownMemberType]
        if isinstance(entry.value, dict):
            scope = selection_operand(entry, "nodes") or Entry("**", entry.place, (False, (("**", None),)))
            rows = self.ends(scope, label, holder, writer=writer, bindings=bindings, leaves=leaves)
            if self._end_tables is None or not rows.size:
                return rows
            assert self._end_layout is not None
            tables = self._end_tables
            ranks = rank_rows(self._end_layout.rank, rows)
            selected = None
            if writer is not None and bindings and "match" in entry.value:
                replicate = writer.size // len(ranks)

                def select(statement: Entry, local: int) -> Ints:
                    return filter_rows(
                        tables,
                        tables["nodes"],
                        ranks[local // replicate],
                        fields(statement, label),
                        population_address(holder, local // _scope_width(writer, holder)),
                    )

                selected = bound_condition_rows(entry, writer, select, bindings)
            if selected is None:
                selected = filter_rows(
                    tables,
                    tables["nodes"],
                    ranks,
                    entry.value,
                    population_address(holder),
                    contexts=len(rows),
                )
            return packed_rows(rank_rows(self._end_layout.order, selected))
        assert entry.address is not None
        absolute, steps = entry.address
        owner = None if absolute else holder
        count = 1 if owner is None else owner.size
        if literal := literal_family(self.nodes.roots, owner, count, steps):
            group, local = literal
            return self._bound_ends(entry, label, holder, cast(Population, group), local, writer, leaves)
        chunks = resolve(self.nodes.roots, entry, label, holder, writer=writer, allow_empty=True)
        recursive = any(step == "**" for step, _ in entry.address[1])
        rows = [
            replace(
                block,
                rows=self._bound_ends(
                    entry, label, holder, group, block.rows, writer, leaves, block.contexts
                ),
            )
            for group, block in chunks
            if not recursive or not any(child.size for child in group.children.values())
        ]
        contexts = writer.size if writer is not None else 1 if holder is None else holder.size
        return merge_context_rows(rows, contexts, entry, label)

    def _bound_ends(
        self,
        entry: Entry,
        label: str,
        holder: Population | None,
        group: Population,
        local: Ints,
        writer: Population | None,
        leaves: bool,
        contexts: Ints | None = None,
    ) -> Ints:
        if any(child.incomplete for child in group.children.values()):
            raise IncompleteFamily
        if holder is not None:
            ancestor: Population | None = group.parent
            owners = local // group.width
            while ancestor is not None and ancestor is not holder:
                owners = owners // ancestor.width
                ancestor = ancestor.parent
            if ancestor is holder:
                width = 1 if writer is None else _scope_width(writer, holder)
                if contexts is not None:
                    holder_ids = contexts // width
                else:
                    holder_ids = np.arange(holder.size)
                    if writer is not None and len(local) == writer.size:
                        holder_ids = holder_ids.repeat(width)
                invalid = (local >= 0) & (owners != holder_ids[:, None])
                if invalid.any():
                    rows, columns = invalid.nonzero()
                    r, c = rows[0], columns[0]
                    outside = population_address(group, int(local[int(r) % len(local), c]))
                    parent = population_address(holder, int(holder_ids[r]))
                else:
                    outside = parent = ""
            else:
                outside = population_address(group, int(local[0, 0]))
                parent = population_address(holder)
            if outside:
                raise refuse(
                    "end-outside-holder",
                    f"{label}: node {outside!r} lies outside {parent!r}",
                    entry.place,
                    elements=(outside, parent),
                )
        if leaves and any(child.size for child in group.children.values()):
            member = population_address(group, int(local[0, 0]))
            named_leaves = tuple(sorted(self._leaves_below(group, int(local[0, 0])), key=address_order))
            raise refuse(
                "names-holder",
                f"{label}: {member!r} is a holder with leaves {', '.join(named_leaves)}",
                entry.place,
                elements=named_leaves,
            )
        return local + (local >= 0) * group.start

    def _link_ends(
        self,
        entry: Entry,
        label: str,
        holder: Population | None,
        ranks: Ints,
        writer: Population | None = None,
        *,
        leaves: bool = True,
    ) -> tuple[Ints, Ints, bool | NDArray[np.bool_]]:
        selectors = cast(tuple[Entry, Entry], entry.value)
        resolved: list[Ints] = []
        issues: list[Refusal] = []
        contexts = writer.size if writer is not None else 1 if holder is None else holder.size
        bindings = (
            check_bound_operands(entry, "nodes", writer, tables=self._end_tables, holder=holder)
            if writer is not None or self._end_tables is not None and conditional_selection(entry)
            else None
        )
        for selector in selectors:
            try:
                rows = self.ends(
                    selector,
                    label,
                    holder,
                    writer=writer,
                    bindings=bindings,
                    leaves=leaves,
                )
                if not (rows >= 0).any(axis=1).all():
                    raise _empty_link_end(label, selector, writer, rows)
                values = ranks[rows]
                values[rows < 0] = -1
                values.sort(axis=1)
                if values.shape[1] > 1:
                    duplicates = values[:, 1:] == values[:, :-1]
                    values[:, 1:][duplicates] = -1
                    values = packed_rows(values)
                admit(contexts * values.shape[1], label, selector.place)
                if writer is not None and len(values) != contexts and len(values) != 1:
                    values = values.repeat(contexts // len(values), axis=0)
                expanded = np.broadcast_to(values, (contexts, values.shape[1]))  # pyright: ignore[reportUnknownMemberType]
                resolved.append(expanded)
            except Refused as error:
                issues.extend(error.refusals)
            except IncompleteFamily:
                continue
        if issues:
            if len(issues) > 1 and all(issue.rule == "binding-conflict" for issue in issues):
                raise refuse(
                    "binding-conflict",
                    issues[0].message,
                    *(place for issue in issues for place in issue.places),
                )
            raise Refused(issues)
        if len(resolved) != 2:
            raise IncompleteFamily
        left, right = resolved
        if left.shape[1] > right.shape[1]:
            return right, left, True
        if left.shape[1] == right.shape[1]:
            unequal = left != right
            at = unequal.argmax(axis=1)[:, None]
            swap = np.take_along_axis(left, at, axis=1) > np.take_along_axis(right, at, axis=1)
            if swap.any():
                first = left.copy()
                rows = swap[:, 0]
                first[rows] = right[rows]
                right = right.copy()
                right[rows] = left[rows]
                return first, right, rows
        return left, right, False

    def add_links(
        self,
        root: Mapping[str, Entry],
        node_layout: Layout,
        *,
        tables: Mapping[str, Table] | None = None,
    ) -> None:
        self._end_tables = tables
        self._end_layout = node_layout
        cohorts: dict[tuple[int, int, int], list[_WireRecipe]] = {}
        total = 0
        pairs: Counter[str] = Counter()
        sites: dict[str, Place] = {}

        def add_pairs(rows: int, address: str, ends: Entry) -> None:
            nonlocal total
            total += rows
            pairs[address] += rows
            sites[address] = ends.place
            if total > row_limit.get():
                name = max(pairs, key=pairs.__getitem__)
                admit(total, f"links (largest family {name!r})", sites[name], elements=(name,), pairs=True)

        scopes: list[
            tuple[Population | None, Population | None, Mapping[str, Entry], tuple[str, Place] | None]
        ] = [
            (None, None, root, None),
            *((node, node, records, instance) for node, records, instance in self._held_links),
        ]
        for holder, parent, records, instance in scopes:
            owner = population_address(parent)
            for batch in batches(records, self._refusals, "links"):
                name, entry = batch.name, batch.body
                address = join_address(owner, name)
                body = fields(entry, address)
                link_owner = RefusalOwner(
                    "links",
                    self._declared_owners.get(id(entry)) or self._declared_owners.get(id(batch.family)),
                )
                try:
                    width, counted = batch_width(batch, instance)
                    group = self.link_members.add(
                        name, parent, width, counted, entry, body, space=batch.space, origin=batch.family
                    )
                    if not group.size:
                        continue
                    body, takes_blueprint = instance_body(entry, "links", address, self._blueprints)
                    group.body = body
                    end_writer = _end_writer(group)
                    ends = required(end_writer.body, "ends", f"link {address!r}", entry.place)
                    children = _link_children(body)
                    # Hiding a pending child does not turn its holder into a forwarding wire.
                    holds_links = bool(children) or link_owner.declaration in self._pending_link_holders
                    if holds_links:
                        self._holding_groups.add(id(group))
                    via = body.get("via")
                    if via is not None:
                        check_bound_operands(via, "physical", group, tables=tables)
                    if children:
                        child_instance = (
                            (population_address(group), entry.place) if takes_blueprint else instance
                        )
                        scopes.append((holder, group, children, child_instance))
                    label = f"link {address!r} end"
                    shared = any(
                        _free_end_variables(statement, end_writer) for statement in (ends, *ends.others)
                    )
                    if shared:
                        wire = agree_resolved(
                            ends,
                            lambda statement: self._special_wires(
                                group,
                                statement,
                                label,
                                holder,
                                node_layout,
                                _free_end_variables(statement, end_writer),
                                end_writer=end_writer,
                                leaves=not holds_links,
                                add_pairs=lambda rows: add_pairs(rows, address, statement),
                            ),
                            lambda a, b: (
                                all(equal_rows(x, y) for x, y in zip(a[1], b[1], strict=True))
                                and equal_rows(a[0].member, b[0].member)
                                and equal_rows(a[0].a, b[0].a)
                                and equal_rows(a[0].b, b[0].b)
                            ),
                            label,
                            elements=(address,),
                        )[0]
                        self._wires.append(wire)
                        continue
                    bound = any(referenced_variables(source) for source in (ends, *ends.others))
                    if tables is not None and not bound:
                        bound = any(condition_variables(source) for source in (ends, *ends.others))
                    writer = end_writer if bound else None
                    if ends.others:
                        left, right, flipped = agree_resolved(
                            ends,
                            lambda statement: self._link_ends(
                                statement, label, holder, node_layout.rank, writer, leaves=not holds_links
                            ),
                            lambda a, b: equal_rows(a[0], b[0]) and equal_rows(a[1], b[1]),
                            f"link {address!r} ends",
                            elements=(address,),
                        )
                    else:
                        left, right, flipped = self._link_ends(
                            ends, label, holder, node_layout.rank, writer, leaves=not holds_links
                        )
                    add_pairs(group.size * left.shape[1] * right.shape[1], address, ends)
                    replicate = group.size // len(left)
                    key = (left.shape[1], right.shape[1], replicate)
                    operands = cast(tuple[Entry, Entry], ends.value)
                    index = self.link_members.places
                    first, second = (index.add(operand.place) for operand in operands)
                    cohorts.setdefault(key, []).append(
                        _WireRecipe(
                            group,
                            left,
                            right,
                            ends.place,
                            replicate,
                            (second if flipped else first)
                            if isinstance(flipped, bool)
                            else np.where(flipped, second, first),  # pyright: ignore[reportUnknownMemberType]
                            (first if flipped else second)
                            if isinstance(flipped, bool)
                            else np.where(flipped, first, second),  # pyright: ignore[reportUnknownMemberType]
                            link_owner,
                        )
                    )
                except Refused as error:
                    self._refusals.extend(replace(issue, owner=link_owner) for issue in error.refusals)
                except IncompleteFamily:
                    continue
        self._wires.extend(_pair_records(cohorts.values(), self._refusals, self.link_members.places))
        self._end_tables = None
        self._end_layout = None

    def _special_wires(
        self,
        group: Population,
        entry: Entry,
        label: str,
        holder: Population | None,
        layout: Layout,
        shared: set[str],
        *,
        end_writer: Population,
        leaves: bool,
        add_pairs: Callable[[int], None],
    ) -> tuple[_Wires, tuple[Ints, Ints]]:
        operands = cast(tuple[Entry, Entry], entry.value)
        items_by_end = tuple(tuple(_pairing_items(end)) for end in operands) if shared else ((), ())
        for items in items_by_end:
            for item in items:
                if shared.intersection(referenced_variables(item)):
                    continue
                address = selection_operand(item, "nodes") or item
                member = population_address(group)
                variables = ", ".join(f"${name}" for name in sorted(shared))
                spelling = plain_value(address)
                raise refuse(
                    "missing-rule",
                    f"link {member!r}: its ends share {variables}, but {spelling!r} "
                    f"does not write it: write {variables} in every operand of both ends, "
                    f"or give {spelling!r} its own link record",
                    address.place,
                    elements=(member,),
                    missing_rule="an end operand without the variable its ends share",
                )
        selectors = tuple(_remove_free_variables(end, shared) for end in operands) if shared else operands
        writer = (
            end_writer
            if any(referenced_variables(end) or condition_variables(end) for end in selectors)
            else None
        )
        bindings = (
            check_bound_operands(
                replace(entry, value=selectors), "nodes", writer, tables=self._end_tables, holder=holder
            )
            if writer is not None or self._end_tables is not None and conditional_selection(entry)
            else None
        )
        resolved: list[Ints] = []
        item_rosters: list[tuple[tuple[Entry, Ints], ...]] = []
        issues: list[Refusal] = []
        for end, items in zip(selectors, items_by_end, strict=True):
            try:
                rows = self.ends(end, label, holder, writer=writer, bindings=bindings, leaves=leaves)
                if not (rows >= 0).any(axis=1).all():
                    raise _empty_link_end(label, end, writer, rows)
                end_rows = packed_rows(rank_rows(layout.rank, rows))
                resolved.append(end_rows)
                if shared:
                    if len(items) == 1:
                        item_rosters.append(((items[0], end_rows),))
                    else:
                        rosters: list[tuple[Entry, Ints]] = []
                        for item in items:
                            selector = _remove_free_variables(item, shared)
                            picks = self.ends(
                                selector, label, holder, writer=writer, bindings=bindings, leaves=leaves
                            )
                            rosters.append((item, packed_rows(rank_rows(layout.rank, picks))))
                        item_rosters.append(tuple(rosters))
            except Refused as error:
                issues.extend(error.refusals)
        if issues:
            raise Refused(issues)
        marks = [self.link_members.places.add(operand.place) for operand in operands]
        members: list[int] = []
        first: list[int] = []
        second: list[int] = []
        first_marks: list[int] = []
        second_marks: list[int] = []
        known = row_bindings(end_writer, referenced_variables(entry) - shared) if item_rosters else {}

        def member_rows(rows: Ints, local: int) -> list[int]:
            context = local // (group.size // len(rows))
            return sorted({int(row) for row in rows[context] if row >= 0})

        keep_captures = bool(shared & (direction_key_variables(group.body) | self._rule_end_variables))
        capture_names = sorted(shared)

        for local in range(group.size):
            if item_rosters:
                binding_row = local // (group.size // end_writer.size)
                values = {
                    name: Entry(binding.axis.value(binding_row), binding.place)
                    for name, binding in known.items()
                }
                keys = [
                    _captures_by_row(
                        ((substitute(item, values), member_rows(rows, local)) for item, rows in side),
                        layout,
                        holder,
                        local // _scope_width(group, holder),
                        shared,
                    )
                    for side in item_rosters
                ]
                unique: dict[tuple[int, int], bool] = {}
                common = sorted(keys[0].keys() & keys[1].keys())
                add_pairs(sum(len(keys[0][key]) * len(keys[1][key]) for key in common))
                overlap = False
                for key in common:
                    for u, v in product(sorted(set(keys[0][key])), sorted(set(keys[1][key]))):
                        if u == v:
                            overlap = True
                            continue
                        a, b = min(u, v), max(u, v)
                        unique[a, b] = u > v
                        if keep_captures:
                            identity = (group.start + local, a, b)
                            vals = dict(zip(capture_names, (value for _, value in key), strict=True))
                            self._direction_captures.setdefault(identity, []).append(vals)
                if group is end_writer and (
                    overlap or len(common) != len(keys[0]) or len(common) != len(keys[1])
                ):
                    self._record_unpaired(entry, group, shared, keys, layout)
            else:
                left, right = (member_rows(rows, local) for rows in resolved)
                unique = {(min(a, b), max(a, b)): a > b for a in left for b in right if a != b}
            if not unique:
                member = population_address(group, local)
                raise refuse(
                    "link-has-no-pair", f"link {member!r} makes no pair", entry.place, elements=(member,)
                )
            for (a, b), flip in sorted(unique.items()):
                members.append(group.start + local)
                first.append(a)
                second.append(b)
                first_marks.append(marks[flip])
                second_marks.append(marks[not flip])
        wiring = _Wires(
            *(immutable(array, np.int64) for array in (members, first, second, first_marks, second_marks))
        )
        populations = [rows.copy() for rows in resolved]
        for rows in populations:
            rows.sort(axis=1)
        populations.sort(key=lambda rows: (rows.shape, rows.tobytes()))
        return wiring, (populations[0], populations[1])

    def freeze_nodes(self, layout: Layout) -> Table:
        order, n = layout.order, len(layout.order)
        sizes = self.nodes.sizes()
        places = self.nodes.record_places(sizes, order)
        leaf = self.nodes.blocks([group.is_leaf for group in self.nodes.groups], sizes, order, np.bool_)
        leaves = flags(leaf, places, derived=True)
        boundary = np.arange(1, n + 1)
        # On each level propagate the greatest descendant endpoint one level up.
        # A leaf's boundary is its own row plus one.
        children = (layout.holders >= 0).nonzero()[0]
        ancestor = layout.holders[children]
        while len(ancestor):
            np.maximum.at(boundary, ancestor, boundary[children])  # pyright: ignore[reportUnknownMemberType]
            next_ancestor = layout.holders[ancestor]
            active = next_ancestor >= 0
            children, ancestor = ancestor[active], next_ancestor[active]
        table = self.nodes.freeze(
            layout,
            {
                "is_leaf": leaves,
                "forwards": leaves,
                "subtree_end": integers(immutable(boundary, np.int64), places),
                "hardware": self.nodes.value("hardware", sizes, order, keep_entries=True),
                **extra_fields(
                    self.nodes, sizes, order, ("location", "hardware"), keep_entries=("requires",)
                ),
            },
        )
        return table

    def freeze_links(
        self,
        node_layout: Layout,
    ) -> tuple[LinkTable, Table, Layout]:
        layout = self.link_members.layout()
        sizes, order = self.link_members.sizes(), layout.order
        member_places = self.link_members.record_places(sizes, order)
        holding_rows = concat([group.holders() for group in self.link_members.groups])
        link_holders = constant(-1, len(order), np.int64)
        if self.has_link_holders:
            held_by_link = self.link_members.blocks(
                [
                    group.parent is not None and group.parent.owner_kind == self.link_members.kind
                    for group in self.link_members.groups
                ],
                sizes,
                order,
                np.bool_,
            )
            holding = holding_rows[order]
            link_holders = gather(layout.rank, np.where(held_by_link, holding, -1))  # pyright: ignore[reportUnknownMemberType]
            node_holders = gather(node_layout.rank, np.where(held_by_link, -1, holding))  # pyright: ignore[reportUnknownMemberType]
        else:
            node_holders = gather(node_layout.rank, holding_rows[order])
        members = self.link_members.freeze(
            layout,
            {
                "record_place": integers(member_places, member_places),
                "node_holder": references(
                    node_holders,
                    member_places,
                    "nodes",
                    node_layout.addresses,
                ),
                "link_holder": references(link_holders, member_places, "link_members", layout.addresses),
            },
        )
        del holding_rows

        # Pair blocks already put endpoints in address order within each member.
        # A stable gather by the member's address rank preserves that order.
        index = concat([wire.member for wire in self._wires])
        member_rank = layout.rank[index]
        del index
        wire_order = member_rank.argsort(kind="stable")
        member_rows = immutable(member_rank[wire_order], np.int64)
        a = immutable(concat([wire.a for wire in self._wires])[wire_order], np.int64)
        b = immutable(concat([wire.b for wire in self._wires])[wire_order], np.int64)
        a_place = immutable(concat([wire.a_place for wire in self._wires])[wire_order], np.int64)
        b_place = immutable(concat([wire.b_place for wire in self._wires])[wire_order], np.int64)
        self._wires.clear()
        del member_rank
        places = gather_rows(member_places, member_rows)

        def link_value(name: str) -> NumericColumn | ValueColumn:
            if any(
                isinstance(group.body[name].value, dict)
                for group in self.link_members.groups
                if name in group.body
            ):
                return self.link_members.value(name, sizes, order, keep_entries=True).take(member_rows)
            return self.link_members.numeric(name, sizes, order).take(member_rows)

        capacity, metric, delay = (link_value(name) for name in ("capacity", "metric", "delay"))
        default_metric = cast(int, field("links", "metric")["default"])
        effective_metric = (
            self.link_members.numeric("metric", sizes, order, default=default_metric).take(member_rows)
            if isinstance(metric, NumericColumn)
            else metric
        )
        metric_sources = stated_sources(metric.place)
        holder = constant(-1, len(wire_order), np.int64)
        forwards = constant(True, len(wire_order), np.bool_)
        if self.has_link_holders:
            holder, forwards = self._assign_holding(
                node_layout,
                layout,
                LinkAddresses(layout.addresses, member_rows),
                link_holders,
                member_rows,
                a,
                b,
            )
            metric_sources = nearest_sources(holder, metric_sources)
            rows = np.arange(len(wire_order), dtype=np.int64)
            inherits_metric = metric_sources >= 0
            rows[inherits_metric] = metric_sources[inherits_metric]
            effective_metric = effective_metric.take(rows)
        links = self.link_members.freeze(
            layout,
            {
                "member": references(member_rows, places, "link_members", layout.addresses),
                "held_by": integers(holder, places),
                "forwards": flags(forwards, places, derived=True),
                "capacity": capacity,
                "metric": metric,
                "delay": delay,
                "end_a": references(a, a_place, "nodes", node_layout.addresses),
                "end_b": references(b, b_place, "nodes", node_layout.addresses),
                **{
                    name: self.link_members.value(
                        name, sizes, order, keep_entries=name in {"via", "hardware"}
                    ).take(member_rows)
                    for name in ("hardware", "via")
                },
                **{
                    name: cast(ValueColumn, column).take(member_rows)
                    for name, column in extra_fields(
                        self.link_members,
                        sizes,
                        order,
                        ("ends", "capacity", "metric", "delay", "hardware", "via"),
                    ).items()
                },
            },
            effective={
                "metric": Effective(
                    effective_metric,
                    metric_sources,
                    place_relation(effective_metric.place),
                    source_kinds("links", metric_sources >= 0),
                ),
            },
            wires=(members, member_rows, places, holder),
        )
        assert isinstance(links, LinkTable)
        links = self._spell_ends(links, members)
        hardware = cast(ValueColumn, links.column("hardware"))
        bound: dict[int, Mapping[str, str]] = {}
        if hardware.entries is not None:
            entries, pool = hardware.entries
            keys = tuple(
                tuple(
                    (name, item)
                    for name, item in fields(record, "hardware").items()
                    if item.key_address is not None
                )
                for record in pool
            )
            if any(keys):
                cache: dict[tuple[int, int], dict[str, str]] = {}
                for row in map(int, (entries >= 0).nonzero()[0]):
                    entry = int(entries[row])
                    if not keys[entry]:
                        continue
                    member_row = int(member_rows[row])
                    scope = entry, member_row
                    if scope not in cache:
                        group = self.link_members.groups[int(layout.addresses.codes[member_row])]
                        local = int(layout.addresses.local[member_row])
                        rendered: dict[str, str] = {}
                        for name, child in keys[entry]:
                            assert child.key_address is not None
                            operand = Entry(name, child.place, child.key_address)
                            try:
                                axes = address_bindings(group, operand)
                            except Refused as error:
                                self._refusals.extend(error.refusals)
                                continue
                            rendered[name] = address_text(
                                child.key_address, {key: axis.value(local) for key, axis in axes.items()}
                            )
                        cache[scope] = rendered
                    bound[row] = MappingProxyType(cache[scope])
        if bound:
            links = replace(links, _bound_hardware_keys=MappingProxyType(bound))
        if self._rule_end_variables or any(isinstance(c, ValueColumn) for c in (capacity, metric, delay)):
            direction_bindings = self._wire_bindings(layout, member_rows, a, b)
            if direction_bindings:
                links = replace(links, _direction_bindings=MappingProxyType(direction_bindings))
        self._direction_captures.clear()
        return links, members, layout

    def _spell_ends(self, links: LinkTable, members: Table) -> LinkTable:
        """Tell the table where its ends are read from, and hold the declared hardware in that spelling."""
        links = replace(links, _holding_nodes=holding_nodes(links, members))
        try:
            hardware = links._spelled_maps("hardware", cast(ValueColumn, links.column("hardware")))  # pyright: ignore[reportPrivateUsage]
        except Refused as error:
            self._refusals.extend(error.refusals)
            return links
        return cast(LinkTable, links._with_fields(columns={"hardware": hardware}))  # pyright: ignore[reportPrivateUsage]

    def _wire_bindings(self, layout: Layout, member_rows: Ints, a: Ints, b: Ints) -> dict[int, WireBindings]:
        """Retain the coordinates a directional map key can read at each wire."""
        wanted = tuple(
            direction_key_variables(group.body) | self._rule_end_variables
            for group in self.link_members.groups
        )
        if not any(wanted):
            return {}
        result: dict[int, WireBindings] = {}
        known_by_member: dict[int, dict[str, tuple[int | str, str]]] = {}
        for row, member_row in enumerate(map(int, member_rows)):
            group_id = int(layout.addresses.codes[member_row])
            if not (names := wanted[group_id]):
                continue
            if member_row not in known_by_member:
                group = self.link_members.groups[group_id]
                local = int(layout.addresses.local[member_row])
                known = row_bindings(group, names, np.asarray([local], dtype=np.int64))
                known_by_member[member_row] = {
                    name: (binding.axis.value(0), binding.source) for name, binding in known.items()
                }
            fixed = known_by_member[member_row]
            captured = self._direction_captures.get((int(layout.order[member_row]), int(a[row]), int(b[row])))
            if captured:
                result[row] = tuple(
                    MappingProxyType(
                        {**{name: (value, "selection_variable") for name, value in item.items()}, **fixed}
                    )
                    for item in captured
                )
            elif fixed:
                result[row] = (MappingProxyType(fixed),)
        return result

    def _assign_holding(
        self,
        nodes: Layout,
        members: Layout,
        addresses: LinkAddresses,
        link_holders: Ints,
        member_rows: Ints,
        a: Ints,
        b: Ints,
    ) -> tuple[Ints, NDArray[np.bool_]]:
        """Assign each held wire by the ends of links of its own holder member."""
        owns_children = self.link_members.blocks(
            [id(group) in self._holding_groups for group in self.link_members.groups],
            self.link_members.sizes(),
            members.order,
            np.bool_,
        )[member_rows]
        parents = link_holders[member_rows]
        roster = {
            (int(member_rows[row]), int(a[row]), int(b[row])): int(row) for row in owns_children.nonzero()[0]
        }

        def ancestors(row: int) -> Iterator[int]:
            while row >= 0:
                yield row
                row = int(nodes.holders[row])

        def identity(row: int) -> str:
            return f"{addresses[row]} ({nodes.addresses[a[row]]}, {nodes.addresses[b[row]]})"

        held_by = np.full(len(member_rows), -1, dtype=np.int64)
        outside: dict[tuple[int, tuple[Place, ...]], list[str]] = {}
        for row in (parents >= 0).nonzero()[0].tolist():
            parent = int(parents[row])
            candidates = {
                roster[key]
                for left in ancestors(int(a[row]))
                for right in ancestors(int(b[row]))
                if (key := (parent, min(left, right), max(left, right))) in roster
            }
            if len(candidates) == 1:
                held_by[row] = candidates.pop()
                continue
            member = member_rows[row]
            record = self.link_members.groups[members.addresses.codes.item(member)]
            ends = _end_writer(record).body["ends"]
            if candidates:
                names = tuple(identity(candidate) for candidate in sorted(candidates))
                self._refusals.append(
                    Refusal(
                        "held-by-two",
                        f"link {identity(row)!r} lies inside {', '.join(names)}",
                        (ends.place,),
                        (identity(row), *names),
                    )
                )
            else:
                places = (ends.place,) if "ends" in record.body else (ends.place, record.entry.place)
                outside.setdefault((parent, places), []).append(identity(row))
        for (parent, places), names in outside.items():
            owner = members.addresses[parent]
            self._refusals.append(
                Refusal(
                    "end-outside-holder",
                    f"no link of {owner!r} contains {', '.join(names)}",
                    places,
                    (*names, owner),
                )
            )
        return immutable(held_by, np.int64), immutable(~owns_children, np.bool_)

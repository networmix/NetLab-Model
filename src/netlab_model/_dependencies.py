"""Read and write descriptors of authored declaration computations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import product
from math import prod
from typing import Generic, TypeVar, cast

from ._end_keys import address_step, last_name, may_be_one_end, without_step
from ._field_rules import (
    Receiver,
    address_position,
    condition_path,
    equipment_fields,
    population_role,
    position_receiver,
    receiver,
    require_receiver,
)
from ._flat import FlatRows
from ._grammar import (
    address_parts,
    address_text,
    assignment_leaves,
    conditional_selection,
    equipment_leaves,
    is_reference,
    member_key,
    selection_operand,
    selection_with_options,
)
from ._members import MemberPartition, PendingFamily, ScopedOverlay
from ._order import Access, Computation, Expansions, FieldPath, Order, PopulationAlias, PrefixBuckets, Reads
from ._patterns import (
    MemberIndices,
    Pattern,
    display_pattern,
    fixed_shape,
    member_step,
    overlaps,
    pattern_key,
    variable,
)
from ._records import (
    CountingForm,
    Entry,
    Place,
    Refused,
    SegmentNames,
    StepIndex,
    binding_uses,
    fields,
    match_leaves,
    plain_value,
    referenced_variables,
    refuse,
)
from ._schema import (
    COMPUTATIONS,
    COMPUTED_ROW,
    HOLDS,
    Cells,
    address_start,
    expand,
    field,
    field_steps,
    kind_name,
    mapping,
    relation_fields,
)
from ._size import admit
from ._statements import addresses, grouped_variables, selector, selector_kind, substitute

_ALL: Pattern = (("**", None),)
_MEMBERS = "members"
_Need = tuple[str, str, Pattern]
_ANYTHING = ("", "")


def _relation_field(name: str) -> str:
    return f"relation:{name}"


def _declares_relation(kind: str, name: str) -> bool:
    spec = field(kind, name)
    position = address_position(spec)
    return (
        spec.get("compare") != "ends"
        and position.get("takes") != "token"
        and position.get("read_as") == "resolved"
    )


@dataclass(frozen=True, slots=True)
class Declaration:
    kind: str
    path: tuple[str, ...]
    population: Pattern
    holder: Pattern
    record: Entry
    holder_kind: str = ""
    partitions: tuple[int, ...] = ()
    holder_chain: tuple[tuple[str, Pattern], ...] = ()

    @property
    def holder_partitions(self) -> tuple[int, ...]:
        return self.partitions[:-1] if isinstance(self.record, MemberPartition) else self.partitions

    @property
    def label(self) -> str:
        return (
            address_text((False, display_pattern(self.population)))
            if self.partitions
            else "/".join(self.path)
        )

    def start(self, target: str, scope: str = "holder") -> Pattern:
        return address_start(scope, target, self.holder_chain) or ()

    def populations(self) -> Iterator[Pattern]:
        """The populations that this declaration supplies.

        A run of held records is one declaration, but each of its names is an address of its own.
        """
        if isinstance(self.record, FlatRows) and self.holder:
            for name in self.record.names:
                yield (*self.holder, (name, None))
        else:
            yield self.population

    def pending_inside(self) -> Iterator[tuple[str, Pattern]]:
        if isinstance(self.record, PendingFamily):
            for kind, names in self.record.inside:
                yield kind, (*self.population, *((name, None) for name in names))


def declaration_sections(document: Entry) -> Iterator[tuple[str, tuple[str, ...], Entry]]:
    sections = fields(document, "document")
    if (section := sections.get("network")) is not None:
        for kind, collection in fields(section, "network").items():
            yield kind, ("network", kind), collection
    for kind in (
        "physical",
        "domains",
        "demands",
        "failures",
        "maintenance",
        "campaigns",
        "health",
        "questions",
        "components",
        "results",
    ):
        if kind in sections:
            yield kind, (kind,), sections[kind]


def declarations(document: Entry, physical: Mapping[str, Entry] | None = None) -> Iterator[Declaration]:
    def visit(
        kind: str,
        parent: tuple[str, ...],
        context: Pattern,
        collection: Entry,
        holder_kind: str = "",
        partitions: tuple[int, ...] = (),
        holder_chain: tuple[tuple[str, Pattern], ...] = (),
    ) -> Iterator[Declaration]:
        records = (
            physical
            if kind == "physical" and not context and physical is not None
            else fields(collection, kind)
        )
        for name, authored in records.items():
            path = (*parent, name)
            if isinstance(authored, MemberPartition):
                steps: Pattern = (member_step(authored),)
                instances = (*partitions, authored.partition)
            else:
                steps = (member_key(name, authored),)
                instances = authored.partitions if isinstance(authored, ScopedOverlay) else partitions
            address = context + steps
            yield Declaration(kind, path, address, context, authored, holder_kind, instances, holder_chain)
            for holding in sorted(HOLDS.get(kind, ())):
                child = fields(authored, kind).get(holding)
                if child is not None and not is_reference(child, holding):
                    yield from visit(
                        holding,
                        (*path, holding),
                        address,
                        child,
                        kind,
                        instances,
                        ((kind, address), *holder_chain),
                    )

    for kind, path, collection in declaration_sections(document):
        yield from visit(kind, path, (), collection)


def columns(expansion: Entry) -> dict[str, Entry]:
    return fields(fields(expansion, "expand")["vars"], "expansion columns")


def grouped(expansion: Entry | None) -> dict[str, Entry]:
    if expansion is None:
        return {}
    return {key: value for key, value in columns(expansion).items() if isinstance(value.value, dict)}


def _literal_suppliers(value: Entry, expansion: Entry | None) -> Iterator[Entry]:
    names = referenced_variables(value)
    if expansion is None or not names:
        yield value
        return
    supplied = [
        (name, items)
        for name, column in columns(expansion).items()
        if name in names and isinstance(items := column.value, tuple)
    ]
    if len(supplied) != len(names):
        yield value
        return
    mode = fields(expansion, "expand").get("mode")
    sequences = [items for _, items in supplied]
    zipped = mode is not None and mode.value == "zip"
    admit(len(sequences[0]) if zipped else prod(map(len, sequences)), "rule expansion", expansion.place)
    rows = zip(*sequences) if zipped else product(*sequences)
    for items in rows:
        try:
            yield substitute(value, dict(zip((name for name, _ in supplied), items, strict=True)))
        except Refused:
            # Execution diagnoses a binding that cannot supply this address.
            yield value


def _may_defer_equipment(entry: Entry) -> bool:
    if entry.others:
        return True
    if entry.agreement == "reference":
        return conditional_selection(entry)
    if isinstance(entry.value, dict):
        return any(_may_defer_equipment(child) for child in entry.value.values())
    return False


def _assignment_references(kind: str, path: str, value: Entry) -> Iterator[tuple[Entry, Receiver]]:
    """Find the addresses in an assigned value by the type of its field."""
    if field_steps(path)[0] in equipment_fields(kind):
        for _, operand, position in equipment_leaves(field(kind, path), value):
            destination = position_receiver(position)
            assert destination is not None
            yield operand, destination
        return
    if destination := receiver(kind, path):
        yield value, destination
    elif field(kind, path).get("con") in {"OneOf", "Record", "Seq"}:
        if isinstance(value.value, tuple):
            for item in value.value:
                yield from _assignment_references(kind, path, item)
        elif isinstance(value.value, dict):
            for key, item in value.value.items():
                yield from _assignment_references(kind, f"{path}.{key}", item)


def _map_write_paths(value: Entry, position: Cells, keys: FieldPath = ()) -> Iterator[FieldPath]:
    if position.get("con") == "Map" and isinstance(value.value, dict) and value.value:
        child_position = expand(mapping(position["value"]))
        for key, child in value.value.items():
            yield from _map_write_paths(child, child_position, (*keys, key))
    else:
        yield keys


def _patterns(entry: Entry, kind: str, holder: Pattern) -> Iterator[Pattern]:
    for expression, pattern in addresses(entry, kind):
        absolute = (expression.address is not None and expression.address[0]) or (
            isinstance(expression.value, str) and expression.value.startswith("/")
        )
        yield pattern if absolute else holder + pattern


def _syntax(entry: Entry, kind: str) -> Iterator[tuple[Entry, Entry | None]]:
    if isinstance(entry.value, tuple):
        for branch in entry.value:
            yield from _syntax(branch, kind)
    elif isinstance(entry.value, dict):
        yield entry, entry.value.get("match")
        if child := selection_operand(entry, kind):
            yield from _syntax(child, kind)


@dataclass(frozen=True, slots=True)
class Rule:
    entry: Entry
    kind: str
    selection: Entry
    assignments: tuple[tuple[str, Entry], ...]
    expansion: Entry | None
    pair: tuple[Entry, Entry, Entry] | None


def _literal_pair(body: Mapping[str, Entry]) -> tuple[Entry, Entry, Entry] | None:
    if "links" not in body or "expand" in body or (match := body.get("match")) is None:
        return None
    if not isinstance(match.value, dict) or match.value.keys() != {"ends"}:
        return None
    pair = match.value["ends"].value
    if not isinstance(pair, tuple) or len(pair) != 2:
        return None
    operands = body["links"], pair[0], pair[1]
    if any(item.address is None or fixed_shape(item.address[1]) is None for item in operands):
        return None
    if any(binding_uses(body["set"])) or conditional_selection(body["set"]):
        return None
    return operands


def _prepare_rule(entry: Entry) -> Rule:
    body = fields(entry, "rule")
    kind = selector_kind(body)
    return Rule(
        entry,
        kind,
        selector(entry, kind),
        tuple(assignment_leaves(body["set"], kind)),
        body.get("expand"),
        _literal_pair(body),
    )


@dataclass(frozen=True, slots=True)
class Action:
    declaration: Declaration | None = None
    rule: Rule | None = None
    column: str = ""
    relation: str = ""


def _recipe(name: str, statement: Entry) -> Mapping[str, object]:
    if name not in COMPUTATIONS:
        missing = f"the dependency recipe {name!r}"
        raise refuse(
            "missing-rule", f"the field schema must give {missing}", statement.place, missing_rule=missing
        )
    return mapping(COMPUTATIONS[name])


def _registry(name: str, statement: Entry, *, at_row: bool = True) -> tuple[Mapping[str, object], ...]:
    reads = tuple(cast(list[Mapping[str, object]], _recipe(name, statement)["reads"]))
    if at_row and name not in {"members", "inside", "assignments"}:
        return (*reads, *cast(list[Mapping[str, object]], COMPUTED_ROW["reads"]))
    return reads


def _output(name: str, statement: Entry) -> str:
    return cast(str, mapping(_recipe(name, statement)["computes"])["value"])


def _applies(read: Mapping[str, object], kind: str) -> bool:
    return read["kind"] in {"any", "same", "selected", "target", "column", kind_name(kind)}


def _has_independent_capacity(record: Declaration) -> bool:
    body = fields(record.record, record.kind)
    return "capacity" in body


_Provider = TypeVar("_Provider")


def _fixed_names(pattern: Pattern) -> tuple[str, ...] | None:
    names = tuple(name for name, _ in pattern)
    return names if all(name not in {"*", "**"} and not variable(name) for name in names) else None


class _PopulationIndex(Generic[_Provider]):
    """Find the statements that can concern a population without reading those of other names.

    Most fields are never searched, so statements are indexed at the first search.
    """

    def __init__(self) -> None:
        self._added: list[tuple[Pattern, _Provider]] = []
        self._buckets = PrefixBuckets[_Provider]()
        self._exact: dict[Pattern, list[tuple[Pattern, _Provider]]] = defaultdict(list)

    def add(self, population: Pattern, provider: _Provider) -> None:
        self._added.append((population, provider))

    def candidates(self, query: Pattern) -> Iterator[tuple[Pattern, _Provider]]:
        for reference in self._added:
            population = reference[0]
            shape = fixed_shape(population)
            self._buckets.add(population, shape, reference)
            if shape is not None:
                self._exact[pattern_key(population)].append(reference)
        self._added.clear()
        shape = fixed_shape(query)
        if shape is not None:
            yield from self._exact.get(pattern_key(query), ())
        for bucket in self._buckets.candidates(query):
            for indexed, references in bucket.items():
                # Fixed patterns of the same shape can meet only at the
                # canonical key considered above. Missing indices and broad
                # patterns still need the language's overlap test.
                if shape is not None and indexed == shape:
                    continue
                yield from references


class FixedRelations:
    """The level of each declaration whose relations depend on nothing computed.

    Physical roots that all have the same dependencies are kept as one group.
    """

    def __init__(self) -> None:
        self.levels: dict[int, int] = {}
        self.kinds: dict[int, set[str]] = defaultdict(set)
        self.roots: set[str] = set()
        self.representative: Pattern = ()
        self.first: Entry | None = None
        self.members: list[Entry] = []
        self.simple_courses = True

    def add(self, kind: str, statement: Entry, level: int) -> None:
        if statement is self.first:
            self.levels.update((id(member), level) for member in self.members)
        else:
            self.levels[id(statement)] = level
        self.kinds[level].add(kind)

    def take_roots(self, document: Entry, physical_writes: bool) -> Mapping[str, Entry]:
        """Group the physical roots that have the same dependencies, and return the other records.

        Such a root has one pair of ends, both literal, and no holders or other references, and the records
        that it ends at state at most attributes. If no rule can write physical fields, all of them have the
        same possible suppliers. The first one stands for the group in the walk over the schema and determines
        its level. The ends and places of each root are kept.
        """
        physical = fields(document, "document").get("physical")
        if physical is None:
            return {}
        records = fields(physical, "physical")

        def changes_members(entry: Entry) -> bool:
            body = fields(entry, "physical")
            if isinstance(entry, PendingFamily) or ("expand" in body and grouped(body["expand"])):
                return True
            nested = body.get("physical")
            return (
                nested is not None
                and not is_reference(nested, "physical")
                and any(changes_members(child) for child in fields(nested, "physical").values())
            )

        if physical_writes or any(map(changes_members, records.values())):
            self.simple_courses = False
            return records

        def is_place(record: Entry) -> bool:
            return type(record) is Entry and (
                not record.value
                or (isinstance(record.value, dict) and not record.others and record.value.keys() <= {"attrs"})
            )

        places = {name for name, record in records.items() if "[" not in name and is_place(record)}
        for record in records.values():
            if isinstance(record, FlatRows) and set(record.keys) <= {"attrs"}:
                places.update(record.names)
        shapes: dict[tuple[str, ...], str | None] = {}

        def pair_field(keys: tuple[str, ...]) -> str | None:
            pairs: list[str] = []
            for name in keys:
                if (
                    name in HOLDS["physical"]
                    or population_role("physical", (name,)) is not None
                    or name in equipment_fields("physical")
                ):
                    return None
                if (dest := receiver("physical", name)) is not None:
                    if (
                        dest.agreement != "ends"
                        or dest.target != "physical"
                        or not _declares_relation("physical", name)
                    ):
                        return None
                    pairs.append(name)
            return pairs[0] if len(pairs) == 1 else None

        remaining: dict[str, Entry] = {}
        for name, record in records.items():
            if name in places:
                continue
            body = fields(record, "physical")
            if type(record) in (Entry, FlatRows) and "[" not in name:
                keys = record.keys if isinstance(record, FlatRows) else tuple(body)
                if keys not in shapes:
                    shapes[keys] = pair_field(keys)
                key = shapes[keys]
                if key is not None:
                    ends = body[key]
                    if (
                        not ends.others
                        and isinstance(ends.value, tuple)
                        and all(
                            isinstance(part.value, str) and part.value.removeprefix("/") in places
                            for part in ends.value
                        )
                    ):
                        if isinstance(record, FlatRows):
                            self.roots.update(record.names)
                        else:
                            self.roots.add(name)
                        self.members.append(ends)
                        if self.first is not None:
                            continue
                        self.first = ends
                        self.representative = ((name, None),)
            remaining[name] = record
        return remaining

    def alias(self, kind: str, query: Pattern) -> Pattern | None:
        """Return the root that stands for the group if a query reaches a root of it by name.

        A pattern without a literal name reaches either all roots or none, so the root that stands for them
        already answers it. The overlap test is that of ungrouped declarations, in which a recursive wildcard
        can also match no step.
        """
        if kind == "physical" and self.roots and query != self.representative:
            for name, _ in query:
                if name in self.roots and overlaps(query, ((name, None),)):
                    if not overlaps(query, self.representative):
                        return self.representative
                    break
        return None

    def check_course(self, record: Declaration, parts: Entry, roots: Mapping[str, Entry]) -> None:
        """Note whether courses are simple: written lists of independent roots.

        Only then can the geometry between the levels be skipped.
        """
        if not self.simple_courses:
            return
        if record.holder or parts.others or not isinstance(parts.value, tuple):
            self.simple_courses = False
            return
        for item in parts.value:
            if not isinstance(item.value, str):
                self.simple_courses = False
                break
            name = item.value.removeprefix("/")
            if name in self.roots:
                continue
            target = roots.get(name)
            if (
                target is None
                or not isinstance(target.value, dict)
                or "ends" not in target.value
                or "segments" in target.value
            ):
                self.simple_courses = False
                break


class Dependencies:
    def __init__(self, document: Entry) -> None:
        self.document = document
        self.steps: list[Computation] = []
        self.expansions = Expansions()
        self.actions: list[Action] = []
        rules = fields(document, "document").get("rules")
        self.rules = () if rules is None else tuple(map(_prepare_rule, cast(tuple[Entry, ...], rules.value)))
        self.fixed = FixedRelations()
        physical = self.fixed.take_roots(document, any(rule.kind == "physical" for rule in self.rules))
        self.declared = tuple(declarations(document, physical))
        self.references: dict[tuple[str, str], _PopulationIndex[tuple[Entry, Pattern]]] = defaultdict(
            _PopulationIndex
        )
        self.conditional_references: set[tuple[str, str]] = set()
        self.computed: dict[tuple[str, str], list[str]] = {}
        self.effective: dict[tuple[str, str], str] = {}
        self.held_records: dict[
            tuple[str, tuple[str, ...]], dict[tuple[bool, ...] | None, list[Declaration]]
        ] = defaultdict(lambda: defaultdict(list))
        self.exact_holders: dict[tuple[str, Pattern], list[Declaration]] = defaultdict(list)
        self.link_records: _PopulationIndex[Declaration] = _PopulationIndex()
        self.declarations_by_path = {record.path: record for record in self.declared}
        for record in self.declared:
            if record.kind == "links":
                self.link_records.add(record.population, record)
            if record.holder_kind == record.kind:
                key = record.kind, tuple(name for name, _ in record.holder)
                shape = fixed_shape(record.holder)
                self.held_records[key][shape].append(record)
                if shape is not None:
                    self.exact_holders[record.kind, pattern_key(record.holder)].append(record)
        for name, recipe in COMPUTATIONS.items():
            output = mapping(mapping(recipe)["computes"])
            key = cast(str, output["kind"]), cast(str, output["value"])
            if output.get("form") == "effective":
                self.effective[key] = name
            elif name not in {"wires", "members"}:
                self.computed.setdefault(key, []).append(name)
        self._count_limits: dict[tuple[str, tuple[str, ...]], list[tuple[Pattern, int]]] | None = None
        # Set while `_literal_levels` works: a need that cannot reach one of these fields is not followed.
        self._written: frozenset[tuple[str, str]] | None = None
        self._reaches: dict[tuple[str, str], bool] = {}
        self._index()

    @staticmethod
    def _writer_scope(origin: Pattern, context: Pattern) -> Pattern:
        # Keep indexed coordinates when an unindexed family provides the other side.
        if (
            len(origin) == len(context)
            and context
            and all(a == b for (a, _), (b, _) in zip(origin, context, strict=True))
        ):
            return tuple(
                (
                    name,
                    right
                    if left is None or (right is not None and fixed_shape(((name, right),)) is not None)
                    else left,
                )
                for (name, left), (_, right) in zip(origin, context, strict=True)
            )
        return origin if fixed_shape(origin) is not None else context

    def _count_bound(self, kind: str, population: Pattern) -> Pattern:
        if not any(
            isinstance(index, tuple) and any(isinstance(term, CountingForm) for term in index)
            for _, index in population
        ):
            return population
        if self._count_limits is None:
            limits: dict[tuple[str, tuple[str, ...]], list[tuple[Pattern, int]]] = defaultdict(list)
            for declaration in self.declared:
                record = declaration.record
                if isinstance(record, MemberPartition) and record.batch.counted:
                    space = record.batch.space
                    count = record.batch.width if space is None else len(space.axes[-1].values)
                else:
                    count_entry = fields(record, declaration.kind).get("count")
                    if count_entry is None or not isinstance(count_entry.value, int):
                        continue
                    count = count_entry.value
                path_names = tuple(name for name, _ in declaration.population)
                limits[declaration.kind, path_names].append((declaration.holder, count))
            self._count_limits = limits
        result: list[tuple[str, StepIndex | MemberIndices]] = []
        names: list[str] = []
        for depth, (name, index) in enumerate(population):
            names.append(name)
            if isinstance(index, tuple) and any(isinstance(term, CountingForm) for term in index):
                # The last step has the target kind. A preceding family can be
                # a holder of another kind, so keep its largest possible count.
                kinds = (kind,) if depth == len(population) - 1 else tuple(HOLDS)
                matches = [
                    count
                    for owner in kinds
                    for holder, count in self._count_limits.get((owner, tuple(names)), ())
                    if overlaps(holder, population[:depth])
                ]
                if matches:
                    limit = max(matches)
                    index = tuple(
                        replace(term, count_limit=limit) if isinstance(term, CountingForm) else term
                        for term in index
                    )
            result.append((name, index))
        return tuple(result)

    def _patterns(self, entry: Entry, kind: str, holder: Pattern) -> Iterator[Pattern]:
        if (
            isinstance(entry, SegmentNames)
            and kind == "physical"
            and self.fixed.roots.issuperset(entry.names)
        ):
            yield self.fixed.representative
            return
        grouped_root = False
        names = (
            (((name, None),) for name in entry.names)
            if isinstance(entry, SegmentNames)
            else _patterns(entry, kind, holder)
        )
        for population in names:
            if kind == "physical" and len(population) == 1 and population[0][0] in self.fixed.roots:
                if not grouped_root:
                    yield self.fixed.representative
                    grouped_root = True
            else:
                yield self._count_bound(kind, population)

    def _index(self) -> None:
        for record in self.declared:
            body = fields(record.record, record.kind)
            for name, value in body.items():
                destination = receiver(record.kind, name)
                if destination is None or not is_reference(value, name):
                    continue
                holder = record.start(destination.target, destination.scope)
                for statement in (value, *value.others):
                    if conditional_selection(statement):
                        self.conditional_references.add((record.kind, name))
                    for population in record.populations():
                        self.references[record.kind, name].add(population, (statement, holder))
        for rule in self.rules:
            for name, value in rule.assignments:
                if field_steps(name)[0] in equipment_fields(rule.kind):
                    continue
                if receiver(rule.kind, name) is None:
                    continue
                if conditional_selection(value):
                    self.conditional_references.add((rule.kind, name))
                for pattern in self._patterns(rule.selection, rule.kind, ()):
                    for supplied in _literal_suppliers(value, rule.expansion):
                        self.references[rule.kind, name].add(pattern, (supplied, ()))

    @cached_property
    def equipment_references(self) -> dict[tuple[str, str], _PopulationIndex[tuple[Entry, Pattern]]]:
        """Index component operands when a computation follows an equipment field."""
        result: dict[tuple[str, str], _PopulationIndex[tuple[Entry, Pattern]]] = defaultdict(_PopulationIndex)
        for record in self.declared:
            body = fields(record.record, record.kind)
            for name in equipment_fields(record.kind):
                value = body.get(name)
                if value is None:
                    continue
                for steps, leaf, _ in equipment_leaves(field(record.kind, name), value):
                    path = ".".join((name, *steps))
                    for operand in (leaf, *leaf.others):
                        result[record.kind, path].add(record.population, (operand, ()))
        for rule in self.rules:
            for name, value in rule.assignments:
                if field_steps(name)[0] in equipment_fields(rule.kind):
                    for supplied in _literal_suppliers(value, rule.expansion):
                        for steps, operand, _ in equipment_leaves(field(rule.kind, name), supplied):
                            path = ".".join((name, *steps))
                            for pattern in self._patterns(rule.selection, rule.kind, ()):
                                result[rule.kind, path].add(pattern, (operand, ()))
        return result

    def _add(self, step: Computation, action: Action) -> int:
        index = len(self.steps)
        self.steps.append(step)
        self.actions.append(action)
        return index

    def _reference_origins(
        self, kind: str, path: str, pattern: Pattern
    ) -> Iterator[tuple[Pattern, Entry, Pattern]]:
        indexes: Iterable[_PopulationIndex[tuple[Entry, Pattern]]] = ()
        if (declared := self.references.get((kind, path))) is not None:
            indexes = (declared,)
        elif field_steps(path)[0] in equipment_fields(kind):
            indexes = self._equipment_indexes(kind, path)
        for index in indexes:
            alias = self.fixed.alias(kind, pattern)
            for query in (pattern, alias) if alias is not None else (pattern,):
                for origin, (value, holder) in index.candidates(query):
                    if overlaps(query, origin):
                        yield origin, value, holder

    def _equipment_indexes(self, kind: str, path: str) -> Iterator[_PopulationIndex[tuple[Entry, Pattern]]]:
        """The component operands of a path, whichever way each statement spells the end in it."""
        if (found := address_step(kind, path)) is None:
            if (index := self.equipment_references.get((kind, path))) is not None:
                yield index
            return
        key = field_steps(path)[found[0]]
        for spelling, other in self._spelled_ends.get(
            (kind, without_step(path, found[0]), last_name(key)), ()
        ):
            if may_be_one_end(key, spelling):
                yield self.equipment_references[kind, other]

    @cached_property
    def _spelled_ends(self) -> dict[tuple[str, str, str], list[tuple[str, str]]]:
        """The paths of component operands that hold the address of an end, by the last name in it."""
        result: dict[tuple[str, str, str], list[tuple[str, str]]] = defaultdict(list)
        for kind, path in self.equipment_references:
            if (found := address_step(kind, path)) is not None:
                key = field_steps(path)[found[0]]
                result[kind, without_step(path, found[0]), last_name(key)].append((key, path))
        return result

    def _references(self, kind: str, path: str, pattern: Pattern) -> Iterator[tuple[Entry, Pattern]]:
        return ((value, holder) for _, value, holder in self._reference_origins(kind, path, pattern))

    def has_segment_supplier(self, address: str) -> bool:
        if ("physical", "segments") not in self.references:
            return False
        _, pattern = address_parts(Entry(address, self.document.place), "physical address")
        return next(self._references("physical", "segments", pattern), None) is not None

    def _held_candidates(self, kind: str, population: Pattern) -> Iterator[Declaration]:
        names = tuple(part for part, _ in population)
        shape = fixed_shape(population)
        if shape is not None:
            yield from self.exact_holders.get((kind, pattern_key(population)), ())
        if any(name in {"*", "**"} or variable(name) for name in names):
            buckets = (
                by_shape for (held_kind, _), by_shape in self.held_records.items() if held_kind == kind
            )
        else:
            buckets = iter((self.held_records.get((kind, names), {}),))
        for bucket in buckets:
            for indexed, candidates in bucket.items():
                if shape is not None and indexed == shape:
                    continue
                yield from candidates

    def _link_records_at(self, population: Pattern) -> Iterator[Declaration]:
        return (
            record
            for pattern, record in self.link_records.candidates(population)
            if overlaps(pattern, population)
        )

    def _read(self, reads: Reads, kind: str, path: str, population: Pattern) -> None:
        self._follow(reads, iter(((kind, path, population),)))

    def _follow(self, reads: Reads, needs: Iterator[_Need]) -> None:
        """Give a reader the expansion of each access it needs, expanding an access where it is first met.

        Readers wait on a stack kept here while an access they need is expanded, so a chain of reads does
        not deepen the interpreter's stack. An expansion finishes before its reader goes on.
        """
        index = self.expansions.index
        own, shared = self.expansions.own, self.expansions.shared
        stack: list[tuple[Reads, Iterator[_Need], int]] = [(reads, needs, -1)]
        while stack:
            reader, pending, slot = stack[-1]
            for kind, path, population in pending:
                if self._written is not None and not self._reaches_written(kind, path, reader.statement):
                    continue
                access = Access(kind, path, population)
                found = index.get(access)
                if found is None:
                    # The index is taken first, so an access that reaches itself reads its own expansion.
                    found = index[access] = len(own)
                    own.append(())
                    shared.append(())
                    reader.shared.add(found)
                    expansion = Reads(reader.statement, {access})
                    stack.append((expansion, self._expand(expansion, kind, path, population), found))
                    break
                reader.shared.add(found)
            else:
                stack.pop()
                if slot >= 0:
                    own[slot] = tuple(reader.own)
                    shared[slot] = tuple(reader.shared)

    def _reaches_written(self, kind: str, path: str, statement: Entry) -> bool:
        """Whether a computation that reads this field, in any population, can depend on a written field."""
        assert self._written is not None
        known = self._reaches.get((kind, path))
        if known is None:
            seen = {(kind, path)}
            pending = [(kind, path)]
            known = False
            while pending and not known:
                need = pending.pop()
                known = need == _ANYTHING or (need[0], field_steps(need[1])[0]) in self._written
                if not known:
                    following = set(self._possible_reads(*need, statement)) - seen
                    seen |= following
                    pending.extend(following)
            self._reaches[kind, path] = known
        return known

    def _possible_reads(self, kind: str, path: str, statement: Entry) -> Iterator[tuple[str, str]]:
        """The fields that expanding an access can add, by the recipes alone.

        This follows `_expand` without its populations and conditions, so it can name more fields but never
        fewer. A path through a relation, an equipment field, a carrier, a conditional selection and a read
        of an unknown form can lead to any field.
        """
        resolved = condition_path(kind, path)
        root = field_steps(path)[0]
        if resolved.relations or root in equipment_fields(kind) or (kind, root) == ("links", "via"):
            yield _ANYTHING
            return
        actual = resolved.steps[0]
        recipes = [*self.computed.get(("any", actual), ()), *self.computed.get((kind_name(kind), actual), ())]
        effective = self.effective.get((kind_name(kind), actual), self.effective.get(("any", actual)))
        if field(kind, actual).get("held") or effective is not None:
            recipes.append(effective or "held_field")
        if kind_name(kind) == "link" and actual == _output("wires", statement):
            recipes += ["held_by", "wires"]
        for recipe in recipes:
            for row in _registry(recipe, statement):
                scope, name = row["over"], cast(str, row["field"])
                if scope in {"itself", "holders", "held"}:
                    targets = [kind]
                elif scope in {"ends", "carriers"}:
                    source = "ends" if scope == "ends" else "via"
                    targets = [] if (found := receiver(kind, source)) is None else [found.target]
                    if name == "selection" and (kind, source) in self.conditional_references:
                        yield _ANYTHING
                elif scope == "target":
                    if equipment_fields(kind) and _applies(row, "components"):
                        yield _ANYTHING
                    sources = [source for holder, source in self.references if holder == kind]
                    targets = [found.target for source in sources if (found := receiver(kind, source))]
                    if name == "selection" and any(
                        (kind, source) in self.conditional_references for source in sources
                    ):
                        yield _ANYTHING
                elif scope in {"selected", "selected_held", "containing", "column"}:
                    # A record's own reads leave the rows that it selects to the step that selects them.
                    continue
                else:
                    yield _ANYTHING
                    continue
                for target in targets:
                    if not _applies(row, target):
                        continue
                    if name == "same":
                        yield target, actual
                    elif name == "selection" and scope in {"ends", "carriers", "target"}:
                        yield from self._possible_selection_reads(target, statement)
                    else:
                        yield from self._possible_field_reads(target, name)

    def _possible_selection_reads(self, kind: str, statement: Entry) -> Iterator[tuple[str, str]]:
        """The fields that `_select` can add for a selection of this kind that states no condition."""
        for row in _registry("selection", statement, at_row=False):
            if not _applies(row, kind):
                continue
            if "when" not in row and row["field"] != "match":
                yield from self._possible_field_reads(kind, cast(str, row["field"]))
            elif row["field"] != "match" and row["when"] not in {"failure_draws", "match_on_selection"}:
                yield _ANYTHING

    def _possible_field_reads(self, kind: str, name: str) -> Iterator[tuple[str, str]]:
        """The fields that one read of a recipe can add on the rows that it reaches."""
        if name == "relation":
            yield from ((kind, _relation_field(relation)) for relation in relation_fields(kind))
        elif name == "holds" and not field(kind, name):
            yield from ((child, _MEMBERS) for child in HOLDS.get(kind, ()))
        elif name in {"selection", "group_by", "rest"}:
            yield _ANYTHING
        else:
            yield kind, name
            if _declares_relation(kind, name):
                yield kind, _relation_field(name)

    def _expand(self, reads: Reads, kind: str, path: str, population: Pattern) -> Iterator[_Need]:
        resolved = condition_path(kind, path)
        root = field_steps(path)[0]
        if root in equipment_fields(kind):
            reads.own.add(Access(kind, _relation_field(root), population))
        actual, *tail = resolved.steps
        if resolved.relations and root in equipment_fields(kind):
            actual = resolved.relations[0][0]
            tail = list(field_steps(path)[len(field_steps(actual)) :])
        dot, rest = bool(resolved.relations), ".".join(tail)
        position = field(kind, actual)
        if kind == "links" and path == "via":
            # A carrier with carriers inside does not name one carrier.
            # A named leaf's ends and the link's placement can settle later.
            for need in _registry("runs_over", reads.statement):
                if need["over"] == "carriers":
                    yield from self._read_carriers(reads, kind, population, need, holders_only=True)
            for value, holder in self._references(kind, "via", population):
                if conditional_selection(value):
                    yield from self._select(reads, "physical", value, holder)
        owners = [population]
        effective = self.effective.get((kind_name(kind), actual), self.effective.get(("any", actual)))
        if position.get("held") or effective is not None:
            spec = effective or "held_field"
            recipe = _registry(spec, reads.statement)
            for row in recipe:
                scope = row["over"]
                if scope == "holders" and _applies(row, kind):
                    owners.extend(population[:length] for length in range(1, len(population)))
                    for owner in owners[1:]:
                        if row["field"] == "same":
                            reads.own.add(Access(kind, actual, owner))
                        else:
                            yield from self._read_registry_field(reads, kind, row, owner)
                elif scope == "ends":
                    yield from self._read_ends(reads, kind, population, row)
                elif scope == "carriers":
                    yield from self._read_carriers(reads, kind, population, row)
                elif scope == "target":
                    for provider in recipe:
                        if provider["over"] != "itself" or not _applies(provider, kind):
                            continue
                        source_field = cast(str, provider["field"])
                        if (target := receiver(kind, source_field)) is not None and _applies(
                            row, target.target
                        ):
                            for value, owner in self._references(kind, source_field, population):
                                yield from self._selection_read(reads, row, target.target, value, owner)
                elif scope == "itself" and _applies(row, kind) and row["field"] != "same":
                    if row.get("when") == "capacity_unwritten":
                        records = tuple(self._link_records_at(population))
                        if records and all(_has_independent_capacity(record) for record in records):
                            continue
                    yield from self._read_registry_field(reads, kind, row, population)
        if not dot:
            for owner in ("any", kind_name(kind)):
                for name in self.computed.get((owner, actual), ()):
                    yield from self._local_reads(reads, name, kind, population)
            if kind_name(kind) == "link" and actual == _output("wires", reads.statement):
                parent = population[:-1]
                parent_names = tuple(name for name, _ in parent)
                if (kind, parent_names) in self.held_records:
                    yield from self._local_reads(reads, "held_by", kind, population)
                    yield from self._local_reads(reads, "wires", kind, population)
        destination = resolved.relations[0][1] if resolved.relations else receiver(kind, actual)
        if destination is None:
            return
        for candidate in owners:
            if dot:
                for row in _registry("path", reads.statement):
                    if row["over"] == "itself" and _applies(row, kind):
                        if row["field"] == "relation":
                            reads.own.add(Access(kind, _relation_field(actual), candidate))
                        else:
                            reference = actual if row["field"] == "reference" else cast(str, row["field"])
                            yield kind, reference, candidate
                    elif row["over"] == "target" and _applies(row, destination.target):
                        for value, holder in self._references(kind, actual, candidate):
                            yield from self._selection_read(
                                reads, row, destination.target, value, holder, rest=rest
                            )

    def _read_ends(
        self,
        reads: Reads,
        kind: str,
        population: Pattern,
        row: Mapping[str, object],
    ) -> Iterator[_Need]:
        destination = receiver(kind, "ends")
        if destination is not None and _applies(row, destination.target):
            for ends, holder in self._references(kind, "ends", population):
                yield from self._selection_read(reads, row, destination.target, ends, holder)
            if kind == "links" and row["field"] == "location":
                # A child without its own ends reads its ancestor record's operands.
                for record in self._link_records_at(population):
                    if "ends" in fields(record.record, kind):
                        continue
                    path = record.path[:-2]
                    while (parent := self.declarations_by_path.get(path)) is not None and parent.kind == kind:
                        if ends := fields(parent.record, kind).get("ends"):
                            holder = parent.start(destination.target, destination.scope)
                            for operand in (ends, *ends.others):
                                yield from self._selection_read(
                                    reads, row, destination.target, operand, holder
                                )
                            break
                        path = path[:-2]

    def _read_carriers(
        self,
        reads: Reads,
        kind: str,
        population: Pattern,
        need: Mapping[str, object],
        *,
        holders_only: bool = False,
    ) -> Iterator[_Need]:
        destination = receiver(kind, "via")
        if destination is None or not _applies(need, destination.target):
            return
        target_field = cast(str, need["field"])
        for value, holder in self._references(kind, "via", population):
            for carrier in self._patterns(value, destination.target, holder):
                if holders_only and not any(
                    overlaps(carrier, child.holder)
                    for child in self._held_candidates(destination.target, carrier)
                ):
                    continue
                yield from self._read_registry_field(reads, destination.target, need, carrier)
                if field(destination.target, target_field):
                    yield from self._read_registry_field(
                        reads, destination.target, need, (*carrier, ("**", None))
                    )

    def _local_reads(
        self,
        reads: Reads,
        name: str,
        kind: str,
        population: Pattern,
    ) -> Iterator[_Need]:
        for need in _registry(name, reads.statement):
            scope = need["over"]
            if scope == "ends":
                yield from self._read_ends(reads, kind, population, need)
                continue
            target = cast(str, need["field"])
            if scope == "carriers":
                yield from self._read_carriers(reads, kind, population, need)
                continue
            if scope == "target":
                indexes = (
                    (self.references, self.equipment_references)
                    if equipment_fields(kind) and _applies(need, "components")
                    else (self.references,)
                )
                for index in indexes:
                    for reference_kind, field_name in index:
                        if reference_kind == kind and (reference := receiver(kind, field_name)) is not None:
                            if _applies(need, reference.target):
                                for value, holder in self._references(kind, field_name, population):
                                    yield from self._selection_read(
                                        reads, need, reference.target, value, holder
                                    )
                continue
            if not _applies(need, kind):
                continue
            if scope == "itself":
                if target == "relation":
                    for name in relation_fields(kind):
                        reads.own.add(Access(kind, _relation_field(name), population))
                elif field(kind, target) or target != "holds":
                    yield from self._read_registry_field(reads, kind, need, population)
                else:
                    for child in HOLDS.get(kind, ()):
                        yield child, _MEMBERS, (*population, ("*", None))
            elif scope == "holders":
                if need.get("when") == "ends_unwritten":
                    if all(
                        not overlaps(record.population, population) or target in fields(record.record, kind)
                        for record in self._held_candidates(kind, population[:-1])
                    ):
                        continue
                for depth in range(1, len(population)):
                    yield from self._read_registry_field(reads, kind, need, population[:depth])
            elif scope == "held" and kind in HOLDS.get(kind, ()):
                if target == _MEMBERS:
                    yield kind, target, (*population, ("*", None))
                else:
                    for record in self._held_candidates(kind, population):
                        if overlaps(record.holder, population) and (
                            need.get("when") != "capacity_unwritten" or not _has_independent_capacity(record)
                        ):
                            yield from self._read_registry_field(reads, kind, need, record.population)

    def _read_registry_field(
        self,
        reads: Reads,
        kind: str,
        need: Mapping[str, object],
        population: Pattern,
    ) -> Iterator[_Need]:
        path = cast(str, need["field"])
        if _declares_relation(kind, path):
            reads.own.add(Access(kind, _relation_field(path), population))
        if need.get("form") != "effective" and (
            (kind_name(kind), path) in self.effective or ("any", path) in self.effective
        ):
            reads.own.add(Access(kind, path, population))
        else:
            yield kind, path, population

    def _selection_read(
        self,
        reads: Reads,
        need: Mapping[str, object],
        kind: str,
        value: Entry,
        holder: Pattern,
        *,
        rest: str = "",
    ) -> Iterator[_Need]:
        name = need["field"]
        if name == "selection":
            yield from self._select(reads, kind, value, holder)
        elif name == "group_by":
            for item, _ in _syntax(value, kind):
                reader = fields(item, "selection").get("group_by")
                if reader is not None and isinstance(reader.value, str):
                    for pattern in self._patterns(item, kind, holder):
                        yield from self._read_registry_field(
                            reads, kind, {"field": reader.value, "form": "effective"}, pattern
                        )
        elif name == "relation":
            for pattern in self._patterns(value, kind, holder):
                for actual in relation_fields(kind):
                    reads.own.add(Access(kind, _relation_field(actual), pattern))
        else:
            path = rest if name == "rest" else cast(str, name)
            relation = _declares_relation(kind, path)
            if self._written is not None and not (relation or self._reaches_written(kind, path, value)):
                return
            for pattern in self._patterns(value, kind, holder):
                if relation:
                    reads.own.add(Access(kind, _relation_field(path), pattern))
                yield kind, path, pattern
                if kind == "links" and name == "wires" and pattern[-1:] != _ALL:
                    # A pending child is absent from the preview. A selection that
                    # names its holder waits for it, so it reads the holder's held links.
                    fixed_names = _fixed_names(pattern) is not None
                    for child in self._held_candidates(kind, pattern):
                        if overlaps(child.holder, pattern):
                            owner = self._writer_scope(child.holder, pattern) if fixed_names else child.holder
                            reads.own.add(Access(kind, path, (*owner, child.population[-1])))

    def _select(
        self,
        reads: Reads,
        kind: str,
        selection: Entry,
        holder: Pattern,
        *,
        draws: str = "",
    ) -> Iterator[_Need]:
        wrappers = tuple(_syntax(selection, kind))
        # A selection expression draws a population. Its consumer supplies any receiving row.
        for row in _registry("selection", selection, at_row=False):
            if not _applies(row, kind):
                continue
            if row.get("when") == "failure_draws":
                if draws == "failure_domains":
                    for pattern in self._patterns(selection, kind, holder):
                        if any(name == "**" for name, _ in pattern):
                            yield kind, cast(str, row["field"]), pattern
            elif row["field"] == "match":
                for item, condition in wrappers:
                    if condition is None:
                        continue
                    scope = tuple(self._patterns(item, kind, holder))
                    for path, operand in match_leaves(condition, kind=kind):
                        for pattern in scope:
                            yield kind, path, pattern
                        resolved = condition_path(kind, path)
                        destination = receiver(resolved.kind, resolved.field)
                        if destination is not None and not destination.kept:
                            for target in _operand_patterns(operand, destination.target, holder):
                                yield (
                                    destination.target,
                                    _MEMBERS,
                                    self._count_bound(destination.target, target),
                                )
            elif row.get("when") == "match_on_selection" and row["field"] == "relation":
                for item, condition in wrappers:
                    if condition is None:
                        continue
                    for path, _ in match_leaves(condition, kind=kind):
                        if len(field_steps(path)) == 1 and _declares_relation(kind, path):
                            for pattern in self._patterns(item, kind, holder):
                                reads.own.add(Access(kind, _relation_field(path), pattern))
            elif "when" not in row:
                yield from self._selection_read(reads, row, kind, selection, holder)

    def _columns(
        self,
        values: Mapping[str, Entry],
        action: Action,
        owner: Entry,
        recipe: str,
        holder: Pattern = (),
    ) -> set[int]:
        reads: set[int] = set()
        for name, column in values.items():
            kind = selector_kind(fields(column, "column"))
            step = Computation("column", kind, column, f"grouped column {name}: {plain_value(column)!r}")
            record = action.declaration
            if record is not None and record.holder and not record.start(kind):
                if next(grouped_variables(column), None) is not None:
                    self._read(step.reads, record.holder_kind, _MEMBERS, record.holder)
            for need in _registry(recipe, owner):
                if need["over"] == "column" and _applies(need, kind):
                    self._follow(step.reads, self._selection_read(step.reads, need, kind, column, holder))
                elif need["over"] == "holders" and holder and _applies(need, kind):
                    self._read(step.reads, kind, cast(str, need["field"]), holder)
            reads.add(self._add(step, Action(action.declaration, action.rule, name)))
        return reads

    def _read_relation(self, reads: Reads, record: Declaration, name: str) -> None:
        """Add what the relation in this field of a declaration reads."""
        kind = record.kind
        body = fields(record.record, kind)
        value, destination = body[name], require_receiver(kind, name)
        scope = record.start(destination.target, destination.scope)
        for statement in (value, *value.others):
            selection = selection_with_options(statement, body, destination.target, field(kind, name))
            for need in _registry("relation", value):
                if need.get("when") == "leaves" and destination.population != "leaves":
                    continue
                if need["over"] == "itself" and _applies(need, kind):
                    if need["field"] == "selection":
                        self._follow(
                            reads,
                            self._select(
                                reads, destination.target, selection, scope, draws=destination.population
                            ),
                        )
                    else:
                        path = name if need["field"] == "same" else cast(str, need["field"])
                        self._read(reads, kind, path, record.population)
                elif need["over"] == "selected" and _applies(need, destination.target):
                    self._follow(
                        reads, self._selection_read(reads, need, destination.target, selection, scope)
                    )

    def _literal_levels(
        self, literals: Mapping[int, tuple[Declaration, str]], alias: PopulationAlias | None
    ) -> dict[int, int]:
        """Return the level of each literal relation that depends on nothing computed.

        Such relations depend only on each other, so few of their reads matter: those that can reach a field
        that some step writes. The other steps take part as one, which holds all that they write. A relation
        that can follow one of them, or that reads equipment or a carrier, is left to the complete order.
        """
        if not literals:
            return {}
        others = Computation("", "", self.document, "")
        for index, step in enumerate(self.steps):
            if index not in literals:
                others.writes |= step.writes
        steps = [others]
        for index in literals:
            step = self.steps[index]
            steps.append(replace(step, writes=step.writes))
        self._written = frozenset(
            (access.kind, field_steps(access.field)[0]) for step in steps for access in step.writes
        )
        self._reaches.clear()
        complete, self.expansions = self.expansions, Expansions()
        try:
            for step, (record, name) in zip(steps[1:], literals.values(), strict=True):
                self._read_relation(step.reads, record, name)
            levels = Order(steps, self.expansions, frozenset(range(1, len(steps))), alias).fixed
        finally:
            self.expansions, self._written = complete, None
        indexes = tuple(literals)
        return {indexes[position - 1]: level for position, level in levels.items()}

    def order(self, pending_ends: set[tuple[tuple[str, ...], Place]] | None = None) -> Order:
        computed_families = {
            record.path
            for record in self.declared
            if grouped(fields(record.record, record.kind).get("expand"))
        }
        computed_nodes: set[Pattern] = set()
        computed_kinds: set[str] = set()
        computed_children: dict[tuple[str, ...], list[Declaration]] = defaultdict(list)
        for declaration in self.declared:
            for kind, population in declaration.pending_inside():
                computed_kinds.add(kind)
                if kind == "nodes":
                    computed_nodes.add(population)
            owner = next(
                (
                    declaration.path[:n]
                    for n in range(len(declaration.path), 0, -2)
                    if declaration.path[:n] in computed_families
                ),
                None,
            )
            if owner is not None:
                computed_kinds.add(declaration.kind)
                if declaration.kind == "nodes":
                    computed_nodes.add(declaration.population)
                if owner != declaration.path:
                    computed_children[owner].append(declaration)
        literals: dict[int, tuple[Declaration, str]] = {}
        physical = fields(self.document, "document").get("physical")
        roots = fields(physical, "physical") if physical else {}
        for record in self.declared:
            kind, entry = record.kind, record.record
            body = fields(entry, kind)
            if kind == "physical" and (parts := body.get("segments")) is not None:
                self.fixed.check_course(record, parts, roots)
            pending = grouped(body.get("expand"))
            if pending:
                after: set[int] = set()
                for name, column in pending.items():
                    target = selector_kind(fields(column, "grouped column"))
                    after |= self._columns(
                        {name: column},
                        Action(declaration=record),
                        entry,
                        "members",
                        record.start(target),
                    )
                step = Computation("family", kind, entry, record.label, after=after)
                self._follow(step.reads, self._local_reads(step.reads, "members", kind, record.population))
                output = _output("members", entry)
                step.writes.add(Access(kind, output, record.population))
                # A declaration creates its inside along with the members.
                for child in computed_children.get(record.path, ()):
                    step.writes.add(Access(child.kind, output, child.population))
                for child_kind, population in record.pending_inside():
                    step.writes.add(Access(child_kind, output, population))
                self._add(step, Action(declaration=record))
            for name, value in body.items():
                if name in equipment_fields(kind) and (
                    "components" in computed_kinds or _may_defer_equipment(value)
                ):
                    for steps, leaf, position in equipment_leaves(field(kind, name), value):
                        destination = position_receiver(position)
                        assert destination is not None
                        statements = (leaf, *leaf.others)
                        if destination.target not in computed_kinds and not any(
                            conditional_selection(statement) for statement in statements
                        ):
                            continue
                        path = ".".join((name, *steps))
                        step = Computation("relation", kind, leaf, f"{record.label} {path}")
                        for statement in statements:
                            self._follow(
                                step.reads, self._select(step.reads, destination.target, statement, ())
                            )
                        self._follow(
                            step.reads, self._local_reads(step.reads, "members", kind, record.population)
                        )
                        step.writes.add(Access(kind, _relation_field(name), record.population))
                        self._add(step, Action(declaration=record, relation=path))
                destination = receiver(kind, name)
                if destination is None or not is_reference(value, name) or not _declares_relation(kind, name):
                    continue
                step = Computation("relation", kind, value, f"{record.label} {name}")
                for population in record.populations():
                    step.writes.add(Access(kind, _relation_field(name), population))
                index = self._add(step, Action(declaration=record, relation=name))
                if any(
                    conditional_selection(
                        selection_with_options(statement, body, destination.target, field(kind, name))
                    )
                    for statement in (value, *value.others)
                ):
                    self._read_relation(step.reads, record, name)
                else:
                    literals[index] = record, name
            if kind_name(kind) != "link":
                continue
            recipe = _registry("wires", entry)
            end_fields = [
                (value, destination)
                for read in recipe
                if read["over"] == "itself"
                if (value := body.get(cast(str, read["field"]))) is not None
                if (destination := receiver(kind, cast(str, read["field"]))) is not None
                and destination.agreement == "ends"
            ]
            operands = tuple(
                (end, destination)
                for ends, destination in end_fields
                for written in (ends, *ends.others)
                for end in cast(tuple[Entry, ...], written.value)
            )
            for operand, destination in operands:
                already_pending = pending_ends is not None and (record.path, operand.place) in pending_ends
                if not computed_nodes and not already_pending and not conditional_selection(operand):
                    # Such an end depends on nothing computed, but the schema must still say how it is read.
                    _recipe("selection", operand)
                    continue
                step = Computation("end", kind, operand, f"{record.label} end: {plain_value(operand)!r}")
                if record.holder_kind == kind:
                    self._read(step.reads, kind, _output("wires", operand), record.holder)
                for need in recipe:
                    if need["over"] == "ends" and _applies(need, destination.target):
                        if need.get("when") == "leaves" and destination.population != "leaves":
                            continue
                        holder = record.start(destination.target, destination.scope)
                        self._follow(
                            step.reads,
                            self._selection_read(step.reads, need, destination.target, operand, holder),
                        )
                    elif need["over"] == "itself" and _applies(need, kind):
                        step.reads.own.add(Access(kind, cast(str, need["field"]), record.population))
                        if need["field"] == "inside":
                            self._follow(
                                step.reads, self._local_reads(step.reads, "inside", kind, record.population)
                            )
                if (
                    not already_pending
                    and not conditional_selection(operand)
                    and not any(
                        read.kind == "nodes"
                        and read.field == _MEMBERS
                        and any(overlaps(read.population, population) for population in computed_nodes)
                        for read in self.expansions.flat(step.reads)
                    )
                ):
                    continue
                step.writes.add(Access(kind, _output("wires", entry), record.population))
                self._add(step, Action(declaration=record))
        self.defer_geometry = self.fixed.simple_courses and not any(
            access.kind == "physical" and access.field in {"ends", "length"}
            for i, step in enumerate(self.steps)
            if i not in literals
            for access in self.expansions.flat(step.reads)
        )
        for rule in self.rules:
            kind = rule.kind
            selection = rule.selection
            needs = _registry("assignments", rule.entry)
            columns = self._columns(grouped(rule.expansion), Action(rule=rule), rule.entry, "assignments")
            after: set[int] = (
                columns
                if any(
                    row["field"] == "expand" and row["over"] == "itself" and _applies(row, "rule")
                    for row in needs
                )
                else set()
            )
            step = Computation("rule", kind, rule.entry, repr(plain_value(selection)), after=after)
            for need in needs:
                if need["over"] == "selected" and _applies(need, kind):
                    self._follow(step.reads, self._selection_read(step.reads, need, kind, selection, ()))
            targets = tuple(self._patterns(selection, kind, ()))
            for path, value in rule.assignments:
                root = field_steps(path)[0]
                if root in equipment_fields(kind):
                    # Agreement reads the addressed equipment leaves as well as the relation's readiness.
                    leaves = tuple(
                        ".".join((path, *steps)) for steps, _, _ in equipment_leaves(field(kind, path), value)
                    )
                    for population in targets:
                        step.reads.own.add(Access(kind, _relation_field(root), population))
                        step.reads.own.update(
                            Access(kind, _relation_field(leaf), population) for leaf in leaves
                        )
                for keys in _map_write_paths(value, field(kind, path)):
                    for population in targets:
                        step.writes.add(Access(kind, path, population, keys))
                for operand, destination in _assignment_references(kind, path, value):
                    for supplied in _literal_suppliers(operand, rule.expansion):
                        for need in needs:
                            if need["over"] == "target" and _applies(need, destination.target):
                                self._follow(
                                    step.reads,
                                    self._selection_read(step.reads, need, destination.target, supplied, ()),
                                )
                        if conditional_selection(supplied):
                            self._follow(
                                step.reads, self._select(step.reads, destination.target, supplied, ())
                            )
            self._add(step, Action(rule=rule))
        alias = self.fixed.alias if self.fixed.roots else None
        fixed = self._literal_levels(literals, alias)
        for index, (record, name) in literals.items():
            if index not in fixed:
                self._read_relation(self.steps[index].reads, record, name)
        order = Order(self.steps, self.expansions, frozenset(fixed), alias, fixed)
        for index, level in order.fixed.items():
            step = self.steps[index]
            self.fixed.add(step.kind, step.statement, level)
        if order.fixed:
            self.actions = [action for i, action in enumerate(self.actions) if i not in order.fixed]
            self.steps = list(order.steps)
        return order


def _operand_patterns(entry: Entry, kind: str, holder: Pattern) -> Iterator[Pattern]:
    if isinstance(entry.value, dict):
        if child := entry.value.get("not"):
            yield from _operand_patterns(child, kind, holder)
    elif isinstance(entry.value, tuple):
        for child in entry.value:
            yield from _operand_patterns(child, kind, holder)
    elif isinstance(entry.value, str):
        yield from _patterns(entry, kind, holder)

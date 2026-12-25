"""Check blueprint definitions and compose their inside with parameters."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from dataclasses import field as data_field
from typing import cast

from ._field_rules import population_role, receiver
from ._grammar import (
    HOLDS,
    KINDS,
    address_text,
    blueprint_field_path,
    is_reference,
    member_key,
    normalize_blueprint,
    scoped_map_key,
    substituted_field,
    value_position,
)
from ._integer_text import number_repr
from ._members import check_expansion, counting_coordinates
from ._patterns import fixed_shape, numeric_intersection, overlaps, pattern_key, terms, variable
from ._records import (
    CountingForm,
    CrossedParameterOverlay,
    Entry,
    IndexTerm,
    ParameterCrossing,
    Place,
    Refusal,
    Refused,
    StepIndex,
    compose,
    fields,
    refuse,
    text_key,
)
from ._schema import (
    BLUEPRINT_INSTANCE_FIELDS,
    CONTAINERS,
    TOP_LEVEL,
    Cells,
    address_start,
    child_field,
    expand,
    field_steps,
    kind_cells,
    mapping,
    section_path,
    selection_options,
)
from ._schema import field as field_spec
from ._statements import addresses

MemberStep = tuple[str, StepIndex]
MemberPath = tuple[tuple[str, MemberStep], ...]


def blueprint_reference(record: Mapping[str, Entry]) -> Entry | None:
    return record.get("blueprint")


@dataclass(slots=True)
class FamilyDeclarations:
    bare: list[tuple[str, Entry]] = data_field(default_factory=lambda: list[tuple[str, Entry]]())
    exact: dict[object, list[tuple[str, Entry]]] = data_field(
        default_factory=lambda: dict[object, list[tuple[str, Entry]]]()
    )
    patterns: list[tuple[MemberStep, str, Entry]] = data_field(
        default_factory=lambda: list[tuple[MemberStep, str, Entry]]()
    )

    def add(self, step: MemberStep, key: str, record: Entry) -> None:
        if step[1] is None:
            self.bare.append((key, record))
        elif fixed_shape((step,)) is not None:
            self.exact.setdefault(pattern_key((step,))[0][1], []).append((key, record))
        else:
            self.patterns.append((step, key, record))

    def reaching(self, step: MemberStep, *, own_field: bool = False) -> Iterator[tuple[str, Entry]]:
        if not own_field or step[1] is None:
            yield from self.bare
        if step[1] is None:
            if not own_field:
                for records in self.exact.values():
                    yield from records
        elif fixed_shape((step,)) is not None:
            yield from self.exact.get(pattern_key((step,))[0][1], ())
        elif not own_field:
            for records in self.exact.values():
                declared = member_key(records[0][0], records[0][1])
                if overlaps((step,), (declared,)):
                    yield from records
        for declared, key, record in self.patterns:
            if (not own_field or step[1] is not None) and overlaps((step,), (declared,)):
                yield key, record


def member_declarations(collection: Entry) -> dict[str, FamilyDeclarations]:
    result: dict[str, FamilyDeclarations] = {}
    if isinstance(collection.value, dict):
        for key, record in collection.value.items():
            step = member_key(key, record)
            family = result.get(step[0])
            if family is None:
                family = result[step[0]] = FamilyDeclarations()
            family.add(step, key, record)
    return result


MemberIndexes = dict[int, tuple[Entry, dict[str, FamilyDeclarations]]]
_MEMBER_INDEXES: ContextVar[MemberIndexes | None] = ContextVar("_MEMBER_INDEXES", default=None)
TypedDefinitions = dict[tuple[int, str], tuple[Entry, Entry, tuple[Refusal, ...]]]
_TYPED_DEFINITIONS: ContextVar[TypedDefinitions | None] = ContextVar("_TYPED_DEFINITIONS", default=None)


@contextmanager
def member_index_scope() -> Generator[None]:
    member_token = _MEMBER_INDEXES.set({})
    definition_token = _TYPED_DEFINITIONS.set({})
    try:
        yield
    finally:
        _TYPED_DEFINITIONS.reset(definition_token)
        _MEMBER_INDEXES.reset(member_token)


def collection_members(
    collection: Entry, indexes: MemberIndexes | None = None
) -> dict[str, FamilyDeclarations]:
    indexes = _MEMBER_INDEXES.get() if indexes is None else indexes
    if indexes is None:
        return member_declarations(collection)
    identity = id(collection)
    if cached := indexes.get(identity):
        return cached[1]
    result = member_declarations(collection)
    indexes[identity] = collection, result
    return result


def declared_blueprints(records: Iterable[Entry]) -> Iterator[str]:
    for record in records:
        if isinstance(record.value, dict):
            reference = blueprint_reference(record.value)
            if reference is not None and isinstance(reference.value, str):
                yield reference.value


def member_blueprints(
    path: MemberPath,
    roots: Mapping[str, list[Entry]],
    definitions: Mapping[str, Entry],
    indexes: dict[int, tuple[Entry, dict[str, FamilyDeclarations]]],
) -> set[str]:
    """Find the blueprints along a path of declarations without expanding any member."""
    collections: Iterable[Entry] = roots.get(path[0][0], ())
    targets: set[str] = set()
    for depth, (_, step) in enumerate(path):
        records: list[Entry] = []
        for collection in collections:
            if family := collection_members(collection, indexes).get(step[0]):
                records.extend(record for _, record in family.reaching(step))
        targets = set(declared_blueprints(records))
        if depth + 1 == len(path):
            break
        holding = path[depth + 1][0]
        inherited = (definitions[name] for name in targets if name in definitions)
        collections = [
            child
            for record in (*records, *inherited)
            if isinstance(record.value, dict)
            if (child := record.value.get(holding)) is not None and not is_reference(child, holding)
        ]
    return targets


@dataclass(slots=True)
class BlueprintIndex:
    kinds: dict[str, set[str]] = data_field(default_factory=lambda: defaultdict(set))
    definitions: dict[str, Entry] = data_field(default_factory=lambda: dict[str, Entry]())
    roots: dict[str, list[Entry]] = data_field(default_factory=lambda: defaultdict(list))


def blueprint_index(documents: Sequence[Entry]) -> BlueprintIndex:
    result = BlueprintIndex()

    def collection(body: Entry, kind: str, local: frozenset[str], *, active: bool, root: bool) -> None:
        if not isinstance(body.value, dict):
            return
        if active and root:
            result.roots[kind].append(body)
        for name, record in body.value.items():
            if not isinstance(record.value, dict):
                continue
            items = record.value
            if kind == "blueprints":
                if active:
                    prior = result.definitions.get(name)
                    result.definitions[name] = (
                        record if prior is None else compose(prior, record, refusals=[])
                    )
            else:
                for target in declared_blueprints((record,)):
                    if target not in local:
                        result.kinds[target].add(kind)
            for holding in HOLDS.get(kind, ()):
                child = items.get(holding)
                if child is not None and not is_reference(child, holding):
                    collection(child, holding, local, active=active, root=False)

    def document(entry: Entry, *, active: bool) -> None:
        sections = fields(entry, "document")
        shelf = sections.get("blueprints")
        local: frozenset[str] = frozenset()
        if not active and shelf is not None and isinstance(shelf.value, dict):
            local = frozenset(shelf.value)
        for section, body in sections.items():
            if section in CONTAINERS:
                if isinstance(body.value, dict):
                    for kind, entries in body.value.items():
                        if section_path(kind) == (section, kind):
                            collection(entries, kind, local, active=active, root=True)
            elif section in TOP_LEVEL and section not in {"rules", "units", "vars"}:
                collection(body, section, local, active=active, root=True)

    for entry in documents:
        document(entry, active=True)
    return result


def _blueprint_references(body: Mapping[str, Entry]) -> Iterator[tuple[str, Place]]:
    reference = blueprint_reference(body)
    # Field validation reports non-string values alongside the other refusals.
    if reference is not None and isinstance(reference.value, str):
        yield reference.value, reference.place
    for kind in HOLDS["blueprints"]:
        element = body.get(kind)
        if element is not None and not is_reference(element, kind):
            for entry in fields(element, kind).values():
                if isinstance(entry.value, dict):
                    yield from _blueprint_references(entry.value)


def typed_definition(entry: Entry, kind: str, reference: Entry | None = None) -> Entry:
    problems: list[Refusal] = []
    if reference is not None:
        for key, value in fields(entry, kind).items():
            if key in HOLDS["blueprints"] and not (
                key in HOLDS.get(kind, ()) or field_spec(kind, key) or is_reference(value, key)
            ):
                raise refuse("invalid-holder", f"{reference.value!r} cannot hold {key}", reference.place)
    cache = _TYPED_DEFINITIONS.get()
    lookup = id(entry), kind
    cached = None if cache is None else cache.get(lookup)
    if cached is None:
        result = normalize_blueprint(entry, kind, problems)
        cached = (entry, result, tuple(problems))
        if cache is not None:
            cache[lookup] = cached
    _, result, errors = cached
    if errors:
        raise Refused(errors)
    return result


def _counting_step(
    declaration: Entry,
    kind: str,
    index: StepIndex,
    operand: Entry,
    blueprints: Mapping[str, Entry],
    *,
    definition: bool = False,
) -> StepIndex:
    if not any(isinstance(term, CountingForm) for term in terms(index)):
        return index
    shape = family_shape(
        declaration, kind, "member family", blueprints, allow_unfilled=True, definition=definition
    )
    count = shape.get("count")
    if count is None:
        # A bare family can get its width from the instance's child record.
        if definition and "expand" in shape:
            counting_coordinates(index, None, True, operand)
        return index
    if not isinstance(count.value, int):
        return index
    checked = counting_coordinates(index, count.value, "expand" in shape, operand, count.suppliers)
    assert checked is not None
    form, _ = checked
    return (replace(form, count_limit=count.value),)


def _check_definition_shape(
    definition: Entry,
    kind: str,
    blueprints: Mapping[str, Entry],
    parameters: Sequence[ParameterTarget],
    *,
    check_counting: bool,
) -> None:
    changing = tuple(
        target.holders
        for target in parameters
        if population_role(target.kind, target.field) in {"count", "expand"}
    )

    def crosses_width(path: tuple[tuple[str, str], ...], child_kind: str, name: str, operand: Entry) -> bool:
        for holders in changing:
            if len(holders) != len(path) + 1 or holders[-1][0] != child_kind:
                continue
            if (
                all(
                    resolved == actual
                    and overlaps((member_key(written, operand),), (member_key(selected, operand),))
                    for (resolved, written), (actual, selected) in zip(holders[:-1], path, strict=True)
                )
                and member_key(holders[-1][1], operand)[0] == name
            ):
                return True
        return False

    def visit(
        record: Entry,
        kind: str,
        path: tuple[tuple[str, str], ...],
        ancestry: tuple[tuple[str, Mapping[str, Entry]], ...],
    ) -> None:
        body = fields(record, kind)
        if expansion := body.get("expand"):
            if expansion.agreement == "expansion":
                check_expansion(expansion, count=body.get("count"))
        for key, value in body.items():
            if value.agreement == "holding":
                children = fields(value, key)
                for written, child in children.items():
                    name, index = member_key(written, child)
                    if (
                        check_counting
                        and index is not None
                        and name in children
                        and not crosses_width(path, key, name, child)
                    ):
                        _counting_step(children[name], key, index, child, blueprints, definition=True)
                    visit(child, key, (*path, (key, written)), ((kind, body), *ancestry))
                continue
            destination = receiver(kind, key)
            if not check_counting or destination is None or not is_reference(value, key):
                continue
            for operand, pattern in addresses(value, destination.target):
                if not any(isinstance(term, CountingForm) for _, index in pattern for term in terms(index)):
                    continue
                origin = address_start(
                    destination.scope,
                    destination.target,
                    ancestry,
                    absolute=isinstance(operand.value, str) and operand.value.startswith("/"),
                )
                for depth, (name, index) in enumerate(pattern):
                    holding = None if origin is None else origin.get(destination.target)
                    child = None if holding is None else fields(holding, destination.target).get(name)
                    if child is None:
                        break
                    origin = fields(child, destination.target)
                    if not crosses_width(
                        path[:-1] if depth == 0 else path, destination.target, name, operand
                    ):
                        _counting_step(child, destination.target, index, operand, blueprints, definition=True)

    visit(definition, kind, (), ())


def check_blueprints(blueprints: Mapping[str, Entry], collections: Iterable[Entry]) -> list[Refusal]:
    visited: set[str] = set()
    active: dict[str, int] = {}
    chain: list[str] = []
    edges: list[Place] = []
    refusals: list[Refusal] = []

    def require_definition(target: str, place: Place) -> bool:
        if target in blueprints:
            return True
        refusals.append(
            Refusal("name-does-not-resolve", f"unknown blueprint {target!r}", (place,), (target,))
        )
        return False

    def visit(name: str) -> None:
        active[name] = len(chain)
        chain.append(name)
        for target, place in _blueprint_references(fields(blueprints[name], "blueprint definition")):
            if not require_definition(target, place):
                continue
            if target in active:
                start = active[target]
                cycle = (*chain[start:], target)
                refusals.append(
                    Refusal(
                        "cycle",
                        f"blueprint cycle {' -> '.join(cycle)}",
                        (*edges[start:], place),
                        cycle,
                    )
                )
            elif target not in visited:
                edges.append(place)
                visit(target)
                edges.pop()
        chain.pop()
        del active[name]
        visited.add(name)

    for name in blueprints:
        if name not in visited:
            visit(name)
    for collection in collections:
        for entry in fields(collection, "declarations").values():
            for target, place in _blueprint_references(fields(entry, "declaration")):
                require_definition(target, place)
    return refusals


def _parameters(entry: Entry) -> dict[str, Entry]:
    body = fields(entry, "blueprint or instance")
    params = body.get("params")
    return (
        {}
        if params is None
        else {text_key(name, value.place): value for name, value in fields(params, "params").items()}
    )


@dataclass(frozen=True, slots=True)
class ParameterTarget:
    kind: str
    field: tuple[str, ...]
    holders: tuple[tuple[str, str], ...] = ()
    # Written member keys along each complete path through the blueprint.
    declarations: tuple[tuple[str, ...], ...] = data_field(default=((),), compare=False, kw_only=True)
    indices: tuple[StepIndex, ...] = data_field(default=(), compare=False, kw_only=True)


def parameter_target(
    entry: Entry,
    name: str,
    parameter: Entry,
    kind: str,
    blueprints: Mapping[str, Entry] | None = None,
    *,
    check_width: bool = True,
) -> ParameterTarget:
    missing = "a parameter path with two targets"
    crossed = False

    def candidates(record: Entry, receiving: str, steps: tuple[str, ...]) -> Iterator[ParameterTarget]:
        nonlocal crossed
        key = ".".join(steps)
        first = steps[0]
        if first not in {"blueprint", "params"} and (
            field_spec(receiving, key)
            or field_spec(receiving, first).get("con") == "Free"
            or receiving == "blueprints"
            and first in BLUEPRINT_INSTANCE_FIELDS
            and (len(steps) == 1 or any(field_spec(owner, key) for owner in KINDS))
        ):
            yield ParameterTarget(receiving, steps)
        if len(steps) == 1:
            return
        body = fields(record, "blueprint")
        if receiving != "blueprints" and blueprint_reference(body) is not None:
            crossed = True
            return
        for holding in HOLDS["blueprints"]:
            collection = body.get(holding)
            if collection is None or is_reference(collection, holding):
                continue
            step = member_key(first, parameter)
            family = collection_members(collection).get(step[0])
            if family is None:
                continue
            written = address_text((False, (step,)))
            if check_width and len(family.bare) == 1 and step[1] is not None:
                ((_, declaration),) = family.bare
                step = step[0], _counting_step(declaration, holding, step[1], parameter, blueprints or {})
            reached = tuple(family.reaching(step))
            boundary = any(declared_blueprints(child for _, child in reached))
            found: dict[ParameterTarget, ParameterTarget] = {}
            for source, child in reached:
                for nested in candidates(child, holding, steps[1:]):
                    if boundary and nested.holders:
                        crossed = True
                        continue
                    resolved = replace(
                        nested,
                        holders=((holding, written), *nested.holders),
                        indices=(step[1], *nested.indices),
                        declarations=tuple((source, *path) for path in nested.declarations),
                    )
                    if previous := found.get(resolved):
                        resolved = replace(
                            resolved,
                            declarations=tuple(
                                dict.fromkeys((*previous.declarations, *resolved.declarations))
                            ),
                        )
                    found[resolved] = resolved
            if boundary and not found:
                crossed = True
            yield from found.values()

    steps = field_steps(name)
    found = list(candidates(entry, kind, steps)) if all(steps) else []
    if len(found) > 1:
        raise refuse(
            "names-two", f"{name!r} names two parameter targets", parameter.place, missing_rule=missing
        )
    if found:
        return found[0]
    if crossed:
        raise refuse("parameter-boundary", f"{name!r} crosses a blueprint instance", parameter.place)
    raise refuse("unknown-key", f"{name!r} names no field in the blueprint", parameter.place)


def affects_population(
    record: Entry,
    kind: str,
    path: tuple[str, ...],
    supplier: Entry,
    definitions: Mapping[str, Entry],
) -> bool:
    """Whether a disagreement under this path is about which members the declaration makes."""
    if not path:
        return False
    key, *tail = path
    role = population_role(kind, (key,))
    if not tail:
        return role in {"count", "expand", "blueprint"}
    body = fields(record, kind)
    if role == "params":
        reference = blueprint_reference(body)
        if reference is None or not isinstance(reference.value, str):
            return False
        definition = definitions.get(reference.value)
        if definition is None:
            return False
        try:
            target = parameter_target(definition, tail[0], supplier, kind)
        except Refused:
            return False
        return len(tail) == 1 and population_role(target.kind, target.field) in {
            "count",
            "expand",
            "blueprint",
        }
    if key not in HOLDS.get(kind, ()) or len(tail) < 2:
        return False
    collection = body.get(key)
    if collection is None or is_reference(collection, key):
        return False
    name, *remaining = tail
    step = member_key(name, supplier)
    family = collection_members(collection).get(step[0])
    return family is not None and any(
        affects_population(child, key, tuple(remaining), supplier, definitions)
        for _, child in family.reaching(step, own_field=True)
    )


def _parameter_targets(
    definition: Entry,
    parameters: Mapping[str, Entry],
    kind: str,
    declared: Mapping[ParameterTarget, tuple[str, Entry]] | None = None,
    *,
    blueprints: Mapping[str, Entry] | None = None,
) -> dict[ParameterTarget, tuple[str, Entry]]:
    result: dict[ParameterTarget, tuple[str, Entry]] = {}

    def visit(name: str, value: Entry) -> None:
        target = parameter_target(definition, name, value, kind, blueprints)
        if declared is not None and target not in declared:
            siblings = [
                item for item in declared if item.kind == target.kind and item.holders == target.holders
            ]
            parents = [item for item in siblings if target.field[: len(item.field)] == item.field]
            if parents:
                parent = max(parents, key=lambda item: len(item.field))
                for part in (value, *value.others):
                    nested = replace(part, others=(), agreement=None)
                    for key in reversed(target.field[len(parent.field) :]):
                        nested = Entry({key: nested}, part.place)
                    add(parent, declared[parent][0], replace(nested, agreement="parameter"))
                return
            if any(item.field[: len(target.field)] == target.field for item in siblings) and isinstance(
                value.value, dict
            ):
                for part in (value, *value.others):
                    for key, child in fields(part, "parameter").items():
                        visit(f"{name}.{key}", replace(child, agreement="parameter"))
                return
            reference = definition.place.key_path[-1]
            raise refuse("unknown-key", f"parameter {name!r} is not declared by {reference!r}", value.place)
        add(target, name if declared is None else declared[target][0], value)

    def add(target: ParameterTarget, name: str, value: Entry) -> None:
        if previous := result.get(target):
            value = compose(previous[1], value, (name,))
        result[target] = name, value

    for name, value in parameters.items():
        visit(name, value)
    return result


def parameter_inputs(
    definition: Entry, parameters: Mapping[str, Entry], kind: str
) -> dict[ParameterTarget, tuple[str, Entry]]:
    return _parameter_targets(
        definition, parameters, kind, _parameter_targets(definition, _parameters(definition), kind)
    )


def _common_indices(wanted: StepIndex, declared: StepIndex) -> StepIndex:
    """The indices that a parameter's step and a declaration share. The two must be known to overlap."""
    if wanted is None:
        return declared
    if declared is None:
        return wanted
    common: list[IndexTerm] = []
    for left, right in zip(terms(wanted), terms(declared), strict=True):
        if left == "*" or variable(left):
            common.append(right)
        elif right == "*" or variable(right):
            common.append(left)
        elif isinstance(left, tuple) and isinstance(right, tuple):
            low, high = max(left[0], right[0]), min(left[1], right[1])
            common.append(low if low == high else (low, high))
        else:
            common.append(right if isinstance(left, tuple) else left)
    return tuple(common)


def _parameter_overlap(wanted: StepIndex, declared: StepIndex) -> Iterator[StepIndex]:
    left, right = terms(wanted), terms(declared)
    if len(left) == len(right) == 1 and any(isinstance(term, CountingForm) for term in (*left, *right)):
        a, b = left[0], right[0]
        if a == "*" or variable(a) or b == "*" or variable(b):
            yield _common_indices(wanted, declared)
            return
        overlap = numeric_intersection(a, b)
        if overlap is None:
            return
        first, last, stride = overlap
        if last is None:
            yield (CountingForm(first, stride, True),)
        elif stride == 1:
            yield first if first == last else ((first, last),)
        else:
            yield from range(first, last + 1, stride)
        return
    yield _common_indices(wanted, declared)


def _set_parameter(entry: Entry, target: ParameterTarget, parameter: Entry) -> Entry:
    if not target.holders:
        return _set_field(entry, target.field, parameter, target.kind)
    (holding, name), *remaining = target.holders
    body = dict(fields(entry, "blueprint"))
    collection = body.get(holding, Entry({}, parameter.place, agreement="holding"))
    children = dict(fields(collection, holding))
    base, _ = member_key(name, parameter)
    step = base, target.indices[0]
    remainder = replace(target, holders=tuple(remaining), indices=target.indices[1:])
    if remaining:
        # The rest of the path is inside one declaration of the holder, so each update is limited to the
        # members that this declaration makes.
        destinations: dict[str, list[tuple[str, ...]]] = defaultdict(list)
        for source, *path in target.declarations:
            declared = member_key(source, parameter)
            for index in _parameter_overlap(step[1], declared[1]):
                shared = step[0], index
                written = (
                    source
                    if pattern_key((shared,)) == pattern_key((declared,))
                    else address_text((False, (shared,)))
                )
                destinations[written].append(tuple(path))
        crossing = ParameterCrossing(
            parameter.place, tuple(member_key(written, parameter)[1] for written in destinations), step[1]
        )
        for written, paths in destinations.items():
            child = children.get(written)
            if child is None:
                child = CrossedParameterOverlay({}, parameter.place, crossings=(crossing,))
            elif isinstance(child, CrossedParameterOverlay):
                child = replace(child, crossings=(*child.crossings, crossing))
            elif step[1] is not None:
                child = CrossedParameterOverlay.mandatory(child, (crossing,))
            resolved = replace(remainder, declarations=tuple(dict.fromkeys(paths)))
            children[written] = _set_parameter(child, resolved, parameter)
    elif step[1] is None:
        child = children.get(name, Entry({}, parameter.place))
        children[name] = _set_parameter(child, remainder, parameter)
    else:

        def bounds(index: StepIndex) -> tuple[int, int] | None:
            if isinstance(index, int):
                return index, index
            if isinstance(index, tuple) and len(index) == 1:
                item = index[0]
                if isinstance(item, int):
                    return item, item
                if isinstance(item, tuple):
                    return item
            return None

        wanted = bounds(step[1])
        assigned = False
        for written in dict.fromkeys((*(path[0] for path in target.declarations), name)):
            child = children.get(written)
            if child is None:
                continue
            other = member_key(written, child)
            if other[0] != step[0] or other[1] is None:
                continue
            actual = bounds(other[1])
            same = pattern_key((step,)) == pattern_key((other,))
            if (
                same
                or wanted is not None
                and actual is not None
                and wanted[0] <= actual[0] <= actual[1] <= wanted[1]
            ):
                if isinstance(child, CrossedParameterOverlay) and child.optional:
                    child = replace(child, place=parameter.place, optional=False)
                children[written] = _set_parameter(child, remainder, parameter)
                assigned |= same
        if not assigned:
            children[name] = _set_parameter(Entry({}, parameter.place), remainder, parameter)
    body[holding] = replace(collection, value=children)
    return replace(entry, value=body)


def _set_field(entry: Entry, path: tuple[str, ...], parameter: Entry, kind: str, prefix: str = "") -> Entry:
    body = dict(fields(entry, "blueprint field"))
    key = path[0]
    name = f"{prefix}.{key}" if prefix else key
    if len(path) > 1:
        child = body.get(key, Entry({}, parameter.place))
        body[key] = _set_field(child, path[1:], parameter, kind, name)
        return replace(entry, value=body)
    position = field_spec(kind, name)
    root = field_spec(kind, field_steps(name)[0])
    if not position and root.get("con") == "Free":
        position = root
    value = parameter_value(kind, name, parameter)
    if population_role(kind, field_steps(name)) == "count":
        value = replace(value, suppliers=tuple(dict.fromkeys((parameter.place, *value.suppliers))))
    body[key] = _fill_parameter(body.get(key), value, name, position)
    if position.get("compare") == "expansion" and value.agreement != "required":
        check_expansion(value, count=body.get("count"))
    return replace(entry, value=body)


def parameter_value(kind: str, name: str, parameter: Entry) -> Entry:
    if parameter.agreement == "required":
        return parameter

    def typed(item: Entry) -> Entry:
        if name in HOLDS.get(kind, ()) and not is_reference(item, name):
            raise refuse("type", f"parameter {name} cannot declare held records", item.place)
        return substituted_field(kind, name, replace(item, agreement=None, others=()), "parameter")

    value, *rest = map(typed, (parameter, *parameter.others))
    for item in rest:
        value = compose(value, item, (name,))
    return value


def _override_default(target: ParameterTarget, default: Entry, override: Entry) -> Entry:
    if not isinstance(default.value, dict) or not isinstance(override.value, dict):
        return override
    name = ".".join(target.field)
    position = field_spec(target.kind, name)
    if not position and field_spec(target.kind, target.field[0]).get("con") == "Free":
        position = field_spec(target.kind, target.field[0])
    chosen = value_position(position, default)
    if (
        chosen.get("con") not in {"Free", "Record", "Map"}
        or chosen.get("override") == "whole"
        or position.get("compare") == "expansion"
    ):
        return override

    def overlay(base: Entry, supplied: Entry, spec: Cells, *, remove: bool = False) -> Entry:
        constructor = spec.get("con")
        if (
            not isinstance(base.value, dict)
            or not isinstance(supplied.value, dict)
            or constructor not in {"Free", "Record", "Map"}
        ):
            return supplied
        children = dict(base.value)
        written: dict[str, Entry] = {}
        key_position: Cells = expand(mapping(spec["key"])) if constructor == "Map" else {}
        for spelling, child in supplied.value.items():
            key = scoped_map_key(spelling, key_position, child.place)
            previous = (children if remove else base.value).get(key)
            child_spec = spec if constructor == "Free" else child_field(spec, key)
            if (
                previous is not None
                and isinstance(previous.value, dict)
                and isinstance(child.value, dict)
                and child_spec.get("con") in {"Free", "Record", "Map"}
                and child_spec.get("override") != "whole"
            ):
                child = overlay(previous, child, child_spec, remove=remove)
            elif remove:
                children.pop(key, None)
                continue
            if remove:
                children[key] = child
            else:
                children.pop(key, None)
                written[spelling] = child
        return replace(supplied, value={**children, **written})

    inherited = parameter_value(target.kind, name, default)
    parts = tuple(replace(part, others=()) for part in (override, *override.others))
    if chosen.get("con") == "Free":
        parts = tuple(parameter_value(target.kind, name, part) for part in parts)
    for part in parts:
        inherited = overlay(inherited, part, chosen, remove=True)
    first, *remaining = (overlay(inherited, part, chosen) for part in parts)
    return replace(first, agreement="parameter", others=tuple(remaining))


def _fill_parameter(prior: Entry | None, value: Entry, name: str, position: Cells) -> Entry:
    if prior is None or prior.agreement == "required":
        return value
    alternative = value_position(position, value)
    constructor = alternative.get("con")
    merge = constructor in {"Record", "Map", "Free"} and position.get("compare") != "expansion"
    if position.get("con") == "OneOf" and alternative != value_position(position, prior):
        raise refuse("stated-twice", f"conflicting forms for {name!r}", prior.place, value.place)
    if merge and isinstance(value.value, dict) and isinstance(prior.value, dict):
        children = dict(prior.value)
        for key, child in value.value.items():
            children[key] = _fill_parameter(
                children.get(key),
                child,
                f"{name}.{key}",
                alternative if constructor == "Free" else child_field(alternative, key),
            )
        return replace(prior, value=children)
    raise refuse("stated-twice", f"a parameter cannot fill a stated field {name!r}", prior.place, value.place)


def _takes_key(kind: str, key: str, value: Entry) -> bool:
    if key in HOLDS.get(kind, ()):
        return True
    position = field_spec(kind, key)
    if not position:
        return False
    if key in HOLDS["blueprints"] and isinstance(value.value, dict):
        return value.value.keys() <= {key, *selection_options(), "active_only"}
    return True


def _known_definition(
    definition: Entry, kind: str, blueprints: Mapping[str, Entry], *, used: bool = True
) -> None:
    normalized = typed_definition(definition, kind)
    targets: list[ParameterTarget] = []
    issues: list[Refusal] = []
    for name, value in _parameters(normalized).items():
        try:
            target = parameter_target(normalized, name, value, kind, blueprints, check_width=used)
            _set_parameter(normalized, target, value)
            targets.append(target)
        except Refused as error:
            issues.extend(error.refusals)
    if issues:
        raise Refused(tuple(dict.fromkeys(issues)))
    _check_definition_shape(normalized, kind, blueprints, targets, check_counting=used)


def _model_receivers() -> tuple[str, ...]:
    return tuple(kind for kind in KINDS if kind_cells(kind) and field_spec(kind, "blueprint"))


def _unused_receivers(definition: Entry) -> tuple[str, ...]:
    body = fields(definition, "blueprint")
    kinds: list[str] = []
    for kind in _model_receivers():
        if not all(_takes_key(kind, key, value) for key, value in body.items()):
            continue
        try:
            typed = typed_definition(definition, kind)
        except Refused:
            # A wrong value does not mean that no kind takes the blueprint.
            if all(field_spec(kind, name) or len(field_steps(name)) > 1 for name in _parameters(definition)):
                kinds.append(kind)
            continue
        try:
            for name, value in _parameters(typed).items():
                parameter_target(typed, name, value, kind, check_width=False)
        except Refused as error:
            if any(issue.rule != "unknown-key" for issue in error.refusals):
                kinds.append(kind)
        else:
            kinds.append(kind)
    return tuple(kinds)


def canonical_definition(definition: Entry, receivers: set[str]) -> Entry:
    variants: list[Entry] = []
    for kind in sorted(receivers) if receivers else _unused_receivers(definition):
        try:
            variants.append(typed_definition(definition, kind))
        except Refused:
            continue
    if not variants or (receivers and len(variants) != len(receivers)):
        return definition
    body = dict(fields(definition, "blueprint"))
    for key, item in body.items():
        choices = [fields(variant, "blueprint").get(key) for variant in variants]
        first = choices[0]
        if first is not None and all(first == option for option in choices):
            body[key] = first
        elif key in HOLDS["blueprints"] and all(
            option is not None and is_reference(option, key) for option in choices
        ):
            body[key] = replace(item, agreement="blueprint-reference")
    return replace(definition, value=body)


def _unused_definition(definition: Entry, blueprints: Mapping[str, Entry]) -> None:
    candidates = _unused_receivers(definition)
    if candidates:
        failures: dict[Refusal, list[str]] = {}
        for kind in candidates:
            try:
                _known_definition(definition, kind, blueprints, used=False)
            except Refused as error:
                for issue in dict.fromkeys(error.refusals):
                    failures.setdefault(issue, []).append(kind)
            else:
                return
        raise Refused(
            tuple(
                issue
                if len(owners) == len(candidates)
                else replace(issue, message=f"{', '.join(owners)}: {issue.message}")
                for issue, owners in failures.items()
            )
        )

    body = fields(definition, "blueprint")
    parts = [(key, replace(definition, value={key: value})) for key, value in body.items() if key != "params"]
    params = body.get("params")
    if params is not None:
        parts.extend(
            (name, replace(definition, value={"params": replace(params, value={name: value})}))
            for name, value in _parameters(definition).items()
        )
    if len(parts) == 1:
        key = parts[0][0]
        site = _parameters(definition).get(key) or body[key]
        raise refuse("unknown-key", f"{key!r} names no field in the blueprint", site.place)
    for _, part in parts:
        _unused_definition(part, blueprints)


def check_blueprint_parameters(
    declarations: Entry, blueprints: Mapping[str, Entry], refusals: list[Refusal]
) -> None:
    if not blueprints:
        return
    takes = blueprint_index((declarations,)).kinds
    from ._canonical import definition_faults

    for blueprint_name, blueprint in blueprints.items():
        conflicts = definition_faults(blueprint)
        if conflicts:
            refusals.extend(conflicts)
            continue
        instances = tuple(sorted(takes.get(blueprint_name, ())))
        if not instances:
            try:
                _unused_definition(blueprint, blueprints)
            except Refused as error:
                refusals.extend(error.refusals)
            continue
        for receiving in instances:
            # For a kind that is used, the instance itself also checks the type and reports it at its own
            # reference if it holds what it cannot.
            if not all(
                _takes_key(receiving, key, value) for key, value in fields(blueprint, receiving).items()
            ):
                continue
            try:
                _known_definition(blueprint, receiving, blueprints)
            except Refused as error:
                refusals.extend(issue for issue in error.refusals if issue not in refusals)


def require_completed(
    body: Mapping[str, Entry],
    address: str,
    place: Place,
    kind: str = "",
    inherited_gaps: frozenset[int] = frozenset(),
    containing_instance: Place | None = None,
) -> None:
    def check(key: str, value: Entry) -> None:
        if value.agreement == "required":
            raise refuse(
                "presence",
                f"blueprint instance {address!r} leaves required {key} unfilled",
                value.place,
                containing_instance
                if containing_instance is not None and id(value) in inherited_gaps
                else place,
                elements=(address,),
            )
        if isinstance(value.value, dict):
            for name, child in cast(Mapping[object, Entry], value.value).items():
                spelling = name if isinstance(name, str) else number_repr(name)
                check(f"{key}.{spelling}", child)

    for key, value in body.items():
        if key not in HOLDS.get(kind, ()) or is_reference(value, key):
            check(key, value)


def family_shape(
    entry: Entry,
    kind: str,
    address: str,
    blueprints: Mapping[str, Entry],
    *,
    allow_unfilled: bool = False,
    definition: bool = False,
) -> dict[str, Entry]:
    body = fields(entry, kind)
    shape = {name: body[name] for name in ("count", "expand") if name in body}
    reference = blueprint_reference(body)
    if reference is None or not isinstance(reference.value, str) or reference.value not in blueprints:
        return shape
    template_entry = typed_definition(blueprints[reference.value], kind, reference)
    template = fields(template_entry, "blueprint")
    inherited = {name: template[name] for name in ("count", "expand") if name in template}
    for name, default in _parameters(template_entry).items():
        if population_role(kind, field_steps(name)) not in {"count", "expand"}:
            continue
        if definition:
            inherited[name] = replace(default, value="required")
            continue
        supplied = _parameters(entry).get(name, default)
        target = parameter_target(template_entry, name, supplied, kind)
        inherited[name] = fields(
            _set_parameter(replace(template_entry, value=inherited), target, supplied),
            kind,
        )[name]
    if not inherited:
        return shape
    agreed = fields(
        compose(
            replace(template_entry, value=inherited),
            replace(entry, value=shape),
            (address,),
            fill_required=blueprint_field_path,
        ),
        address,
    )
    if not allow_unfilled:
        require_completed(agreed, address, entry.place)
    return agreed


def instance_body(
    entry: Entry,
    kind: str,
    address: str,
    blueprints: Mapping[str, Entry],
    *,
    family_blueprint: str | None = None,
    member: bool = False,
    check_completed: bool = True,
    containing_instance: Place | None = None,
) -> tuple[dict[str, Entry], bool]:
    body = fields(entry, address)

    def gaps(value: Entry) -> Iterator[int]:
        if value.agreement == "required":
            yield id(value)
        if isinstance(value.value, dict):
            for child in value.value.values():
                yield from gaps(child)

    def completed(record: Mapping[str, Entry]) -> None:
        origins = frozenset(gaps(entry)) if containing_instance is not None else frozenset[int]()
        require_completed(record, address, entry.place, kind, origins, containing_instance)

    reference = blueprint_reference(body)
    if reference is None:
        if parameter := body.get("params"):
            raise refuse("unknown-key", "params requires a blueprint", parameter.place)
        if check_completed:
            completed(body)
        return body, False
    assert isinstance(reference.value, str)
    definition = blueprints.get(reference.value)
    if definition is None:
        raise refuse("name-does-not-resolve", f"unknown blueprint {reference.value!r}", reference.place)
    definition = typed_definition(definition, kind, reference)
    defaults = _parameter_targets(definition, _parameters(definition), kind, blueprints=blueprints)
    overrides = _parameter_targets(definition, _parameters(entry), kind, defaults, blueprints=blueprints)
    declared = dict(fields(definition, "blueprint body"))
    declared.pop("params", None)
    if member:
        owns_shape = any(
            not target.holders and population_role(target.kind, target.field) in {"count", "expand"}
            for target in defaults
        )
        if family_blueprint is None and (declared.keys() & {"count", "expand"} or owns_shape):
            raise refuse(
                "rule-refused",
                f"blueprint {reference.value!r} supplies a shape to member {address!r}",
                reference.place,
            )
        declared.pop("count", None)
        declared.pop("expand", None)
    merged = replace(definition, value=declared)
    for target, (name, default) in sorted(
        defaults.items(),
        key=lambda item: (
            len(item[0].holders),
            population_role(item[0].kind, item[0].field) not in {"count", "expand"},
        ),
    ):
        role = population_role(target.kind, target.field)
        if member and family_blueprint is not None and not target.holders and role in {"count", "expand"}:
            continue
        override = overrides.get(target)
        supplied = default if override is None else _override_default(target, default, override[1])
        if any(index is not None for index in target.indices):
            target = parameter_target(merged, name, supplied, kind, blueprints)
        merged = _set_parameter(merged, target, supplied)
    own = {key: value for key, value in body.items() if key != "params"}
    combined = fields(
        compose(
            merged,
            replace(entry, value=own),
            (address,),
            fill_required=blueprint_field_path,
        ),
        address,
    )
    if check_completed:
        completed(combined)
    return combined, True

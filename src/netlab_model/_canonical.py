"""Compile the static forms of declarations and the YAML they can write."""

from __future__ import annotations

import marshal
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

from ._blueprints import (
    FamilyDeclarations,
    MemberPath,
    blueprint_index,
    canonical_definition,
    member_blueprints,
    parameter_inputs,
    parameter_target,
    typed_definition,
)
from ._field_rules import population_role
from ._flat import FlatRows
from ._grammar import (
    KINDS,
    RULE_KINDS,
    address_key,
    address_parts,
    address_text,
    bare_selection,
    common_position,
    declaration_key,
    expanded_fields,
    is_reference,
    match_position,
    member_key,
    parameter_statement,
    selection_members,
    supplied_value,
    value_position,
    written_variable_names,
)
from ._integer_text import exact_number, model_number
from ._records import (
    Entry,
    Index,
    KeyPath,
    Place,
    RecordValue,
    Refusal,
    Refused,
    SegmentNames,
    authored_entry,
    binding_uses,
    compose,
    fields,
    match_leaves,
    plain_value,
    text_key,
)
from ._schema import (
    CONTAINERS,
    HOLDS,
    Cells,
    address_start,
    child_field,
    expand,
    field_steps,
    kind_cells,
    mapping,
    selection_options,
)
from ._schema import field as field_spec
from ._statements import addresses

Form = tuple[object, ...]
Key = str | int | float | bool
_EMPTY: Cells = {}


def pack_value(value: object) -> bytes:
    """Serialize a static form so that equal forms give equal bytes.

    Version 2 of the format does not mark interned strings or repeated objects, which depend on the process.
    """
    return marshal.dumps(cast(Any, value), 2)


def _number(value: object, *, recorded: bool = False) -> Form:
    if type(value) is float and value.is_integer():
        value = exact_number(value) if recorded else model_number(value)
    return ("scalar", type(value).__name__, value)


def _map(items: Iterable[tuple[Form, Form]]) -> Form:
    return "map", tuple(sorted(items, key=lambda pair: pack_value(pair[0])))


def _address(value: str, place: Place, root: bool) -> str:
    try:
        absolute, steps = address_parts(Entry(value, place), "declaration")
    except Refused:
        # Not every position that is kept holds an address by this grammar.
        return value
    return address_text((absolute and not root, steps))


@dataclass(frozen=True, slots=True)
class Context:
    kind: str
    root: bool = False
    blueprint: bool = False
    parameter: bool = False

    holders: tuple[str, ...] | None = ()

    def starts_at_root(self, scope: object = None, target: str = "") -> bool:
        deferred = self.blueprint or self.parameter or self.holders is None and scope != "root"
        return (
            address_start(
                scope,
                target,
                ((kind, True) for kind in self.holders or ()),
                deferred=True if deferred else None,
            )
            is None
        )


def _targets(position: Cells) -> tuple[str, ...]:
    target = position.get("target")
    if isinstance(target, str):
        return (target.split(".")[-1],)
    if isinstance(target, list):
        return tuple(str(name).split(".")[-1] for name in cast(list[object], target))
    return ()


def _written_key(key: str, child: Entry) -> str:
    if child.key_address is not None and child.place.key_path:
        written = child.place.key_path[-1]
        if isinstance(written, str) and "$" in written:
            return written
    return key


def _raw(entry: Entry, originals: Mapping[int, Entry]) -> RecordValue:
    original = authored_entry(entry, originals)
    if isinstance(original, SegmentNames):
        return list(original.names)
    if isinstance(original.value, dict):
        value = {_written_key(key, child): _raw(child, originals) for key, child in original.value.items()}
        if original.agreement == "expansion" and isinstance(columns := value.get("vars"), Mapping):
            value["vars"] = [{name: column} for name, column in columns.items()]
        return value
    if isinstance(original.value, tuple):
        return [_raw(item, originals) for item in original.value]
    return original.value


def _forms(
    entry: Entry,
    position: Cells,
    context: Context,
    originals: Mapping[int, Entry],
    *,
    selection: tuple[str, ...] | None = None,
    root: bool = False,
    expansion: bool = False,
    ordered_map: bool = False,
    unordered_end: bool = False,
    literal: bool = False,
    unwrap: bool = True,
) -> Form:
    if isinstance(entry, SegmentNames):
        return "list", tuple(map(_number, entry.names))
    value = entry.value
    written = authored_entry(entry, originals).value
    if (
        isinstance(written, str)
        and written != value
        and written.startswith("$")
        and not isinstance(value, str)
    ):
        return _number(written)
    if not isinstance(value, (str, tuple, dict)):
        return _number(value, recorded=context.kind == "results")
    literal = literal or position.get("con") == "Authored"
    if not literal:
        position = value_position(position, entry)
        constructor = position.get("con")
        if constructor in {"Ref", "Sel"}:
            selection = _targets(position)
            unwrap = unwrap and position.get("read_as") != "kept"
            scope = position.get("scope")
            root = context.starts_at_root(scope, selection[0]) if len(selection) == 1 else scope == "root"
        elif (
            selection is None
            and entry.agreement
            in {"reference", "selection", "union", "blueprint-reference", "written-reference"}
            and constructor != "Seq"
        ):
            selection = ()
            root = context.root and context.starts_at_root()
    else:
        constructor = None
    if constructor == "Seq" and position.get("singleton") and not isinstance(value, tuple):
        # A bare singleton and the same item in a list have one comparison form.
        return "list", (
            _forms(
                entry,
                expand(mapping(position["item"])),
                context,
                originals,
                selection=selection,
                root=root,
                literal=literal,
                unwrap=unwrap,
            ),
        )
    if isinstance(value, str):
        text = written if isinstance(written, str) else value
        if not literal and (selection is not None or entry.address is not None):
            return _number(_address(text, entry.place, root))
        return _number(text)
    if isinstance(value, tuple):
        position_of_item: Cells = expand(mapping(position["item"])) if constructor == "Seq" else _EMPTY
        wire = unordered_end or (position.get("compare") == "ends")
        ignored = position.get("order") == "ignored"
        result_kind = "list"
        if not literal and (wire or ignored):
            result_kind = "unordered"
        form_items = cast(tuple[Cells, ...], position.get("form_items", ()))
        elements = [
            _forms(
                item,
                form_items[index] if form_items else position_of_item,
                context,
                originals,
                selection=selection,
                root=root,
                unordered_end=wire,
                literal=literal,
                unwrap=unwrap,
            )
            for index, item in enumerate(value)
        ]
        if result_kind == "unordered":
            elements.sort(key=pack_value)
        return result_kind, tuple(elements)
    if unwrap and selection and (wrapped := bare_selection(entry, selection)) is not None:
        return _forms(
            wrapped,
            {},
            context,
            originals,
            selection=selection,
            root=root,
            unordered_end=unordered_end,
        )
    members = dict(selection_members(entry, selection)) if selection is not None else {}
    items: list[tuple[Form, Form]] = []
    key_spec = expand(mapping(position.get("key", {})))
    for key, child in cast(Mapping[Key, Entry], value).items():
        child_position: Cells = child_field(position, key) if isinstance(key, str) and not literal else _EMPTY
        spelling = _written_key(key, child) if isinstance(key, str) else key
        key_form = _key_form(spelling, child.place, key_spec, context)
        if isinstance(key, str) and key in members:
            child_form = _forms(
                child,
                {},
                context,
                originals,
                selection=(key,),
                root=root or context.starts_at_root(target=key),
                unwrap=unwrap,
            )
        elif selection is not None and key == "match":
            target = selection[0] if len(selection) == 1 else ""
            child_form = _condition(child, target, context, originals, root)
        else:
            child_form = _forms(
                child,
                child_position,
                context,
                originals,
                ordered_map=expansion and key == "vars",
                literal=literal,
            )
        items.append((key_form, child_form))
    return ("ordered-map", tuple(items)) if ordered_map else _map(items)


def _condition(
    entry: Entry, target: str, context: Context, originals: Mapping[int, Entry], root: bool
) -> Form:
    if isinstance(entry.value, dict):
        items = [
            (
                _number(path),
                _forms(value, match_position(target, path) if target else {}, context, originals, root=root),
            )
            for path, value in match_leaves(entry, kind=target)
        ]
        return "match", tuple(sorted(items, key=pack_value))
    if isinstance(entry.value, tuple):
        return "list", tuple(_condition(item, target, context, originals, root) for item in entry.value)
    return _number(entry.value)


def _key_form(key: Key, place: Place, position: Cells, context: Context) -> Form:
    if isinstance(key, str) and position.get("con") in {"Ref", "Sel"}:
        try:
            return _number(
                address_key(
                    key,
                    position,
                    place,
                    root=context.starts_at_root(
                        position.get("scope"), str(position.get("target", "")).split(".")[-1]
                    ),
                )
            )
        except Refused:
            return _number(key)
    return _number(key)


@dataclass(frozen=True, slots=True)
class ParameterForm:
    kind: str
    position: Cells
    expansion: bool = False
    literal: bool = False
    merge: bool = False
    unites: bool = False
    key: Form | None = None


def definition_faults(definition: Entry) -> tuple[Refusal, ...]:
    """Check that a blueprint's repeated statements agree if their types need no instance."""
    issues: list[Refusal] = []

    def contributes(entry: Entry) -> tuple[Entry, ...]:
        return (entry, *entry.others)

    def collect(
        entries: Iterable[tuple[str, Entry]], key_form: Callable[[str, Entry], str]
    ) -> dict[str, list[Entry]]:
        grouped: dict[str, list[Entry]] = {}
        for key, item in entries:
            name = key_form(key, item)
            grouped.setdefault(name, []).extend(contributes(item))
        return grouped

    def records(items: Sequence[Entry], kinds: tuple[str, ...], path: tuple[str, ...]) -> None:
        if not all(isinstance(item.value, dict) for item in items):
            return
        contributions = collect(
            (pair for item in items for pair in expanded_fields(item, "blueprint")), lambda key, _: key
        )
        for key, group in contributions.items():
            owners = tuple(
                kind
                for kind in kinds
                if key in HOLDS.get(kind, ())
                or field_spec(kind, key)
                and (
                    key not in HOLDS["blueprints"]
                    or all(
                        not isinstance(item.value, dict) or item.value.keys() <= {key, *selection_options()}
                        for item in group
                    )
                )
            )
            if not owners:
                continue
            if all(population_role(kind, (key,)) == "params" for kind in owners):
                parameters = collect(
                    (pair for value in group for pair in fields(value, key).items()),
                    lambda name, item: text_key(name, item.place),
                )
                for name, values in parameters.items():
                    for value in values:
                        parameter_statement(name, value)
                    if path or len(values) < 2:
                        continue
                    context = Context("blueprints", parameter=True)
                    forms = [
                        _parameter_form(value, name, context, ((definition, "blueprints"),))
                        for value in values
                    ]
                    first = forms[0]
                    if first.position and all(
                        not form.literal and form.position == first.position for form in forms
                    ):
                        field_values(values, [(first.kind, first.position)], (*path, key, name))
                continue
            if all(key in HOLDS.get(kind, ()) for kind in owners) and all(
                isinstance(item.value, dict) and not is_reference(item, key) for item in group
            ):

                def member_form(name: str, item: Entry) -> str:
                    name = text_key(name, item.place)
                    declaration_key(name, item, key)
                    return address_text((False, (member_key(name, item),)))

                children = collect(
                    (pair for item in group for pair in fields(item, key).items()), member_form
                )
                for name, members in children.items():
                    records(members, (key,), (*path, key, name))
                continue
            positions = [(kind, field_spec(kind, key)) for kind in owners]
            if not all(position for _, position in positions):
                continue
            field_values(group, positions, (*path, key))

    def field_values(group: list[Entry], positions: list[tuple[str, Cells]], path: tuple[str, ...]) -> None:
        common = [common_position(positions, item) for item in group]
        if any(choice is None for choice in common):
            return
        cells = [choice[1] for choice in common if choice is not None]
        constructors = {cell.get("con") for cell in cells}
        if len(constructors) != 1:
            return
        (constructor,) = constructors
        if constructor in {"Free", "Map", "Record"} and all(isinstance(item.value, dict) for item in group):
            maps = collect(
                (
                    pair
                    for value in group
                    for pair in (
                        fields(value, path[-1]).items()
                        if constructor == "Map"
                        else expanded_fields(value, path[-1])
                    )
                ),
                lambda key, _: key,
            )
            for key, children in maps.items():
                child_positions = (
                    positions
                    if constructor == "Free"
                    else [(kind, child_field(position, key)) for kind, position in positions]
                )
                if all(cell for _, cell in child_positions):
                    field_values(children, child_positions, (*path, key))
            return
        if constructor in {"Ref", "Sel"}:
            targets = _targets(cells[0])
            if len(targets) == 1 and all(_targets(cell) == targets for cell in cells):
                for entry in group:
                    for _ in addresses(entry, targets[0]):
                        pass
            return
        if constructor == "Seq":
            for entry, cell in zip(group, cells, strict=True):
                if isinstance(entry.value, tuple):
                    position = expand(mapping(cell["item"]))
                    for item in entry.value:
                        field_values([item], [(positions[0][0], position)], path)
            return
        if constructor not in {"Scalar", "Opaque", "Free"} or len(group) < 2:
            return
        if constructor != "Opaque" and any(
            tuple(binding_uses(item)) or item.value == "required" for item in group
        ):
            return
        neutral = Context("blueprints", blueprint=True)
        first = _forms(group[0], cells[0], neutral, {})
        if any(
            _forms(item, cell, neutral, {}) != first for item, cell in zip(group[1:], cells[1:], strict=True)
        ):
            issues.append(
                Refusal(
                    "stated-twice",
                    f"conflicting statements for {'.'.join(path)}",
                    tuple(dict.fromkeys(item.place for item in group)),
                )
            )

    try:
        records(
            (definition,),
            tuple(kind for kind in KINDS if kind_cells(kind) and field_spec(kind, "blueprint")),
            (),
        )
    except Refused as error:
        issues.extend(error.refusals)
    return tuple(issues)


def _parameter_form(
    entry: Entry, key: str, context: Context, definitions: Iterable[tuple[Entry, str]]
) -> ParameterForm:
    forms: list[ParameterForm] = []
    keys: set[Form] = set()
    for definition, kind in definitions:
        try:
            shape = typed_definition(definition, kind) if kind != "blueprints" else definition
            target = parameter_target(shape, key, entry, kind)
        except Refused:
            forms.append(ParameterForm(kind, {}, literal=True))
            continue
        name = ".".join(target.field)
        keys.add(
            (
                "parameter-path",
                tuple(
                    (kind, address_text((False, (member_key(written, entry),))))
                    for kind, written in target.holders
                ),
                target.field,
            )
        )
        position = field_spec(target.kind, name)
        root_position = field_spec(target.kind, target.field[0])
        if root_position.get("con") == "Free" and len(target.field) > 1:
            position = root_position
        positions = [(target.kind, position)]
        if target.kind == "blueprints" and not position:
            positions = [
                (owner, candidate) for owner in KINDS if (candidate := field_spec(owner, name))
            ] or positions
        for receiving, candidate in positions:
            alternative = value_position(candidate, entry)
            forms.append(
                ParameterForm(
                    receiving,
                    candidate,
                    candidate.get("compare") == "expansion",
                    not candidate,
                    alternative.get("con") in {"Record", "Map", "Free"}
                    and candidate.get("compare") != "expansion",
                    candidate.get("combine") in {"union", "deferred_union"},
                )
            )
    if not forms:
        return ParameterForm(context.kind, {}, literal=True)

    (resolved_key,) = keys if len(keys) == 1 else (None,)
    common = common_position([(form.kind, form.position) for form in forms], entry)
    if common is not None:
        kind, position = common
        return ParameterForm(
            kind,
            position,
            all(form.expansion for form in forms),
            any(form.literal for form in forms),
            all(form.merge for form in forms),
            all(form.unites for form in forms),
            resolved_key,
        )
    return ParameterForm(
        context.kind,
        {},
        any(form.expansion for form in forms),
        literal=True,
        merge=all(form.merge for form in forms),
        key=resolved_key,
    )


@dataclass(slots=True)
class Statement:
    value: RecordValue
    place: Place


@dataclass(slots=True)
class Leaf:
    unites: bool
    forms: dict[Form, Statement] = field(default_factory=lambda: dict[Form, Statement]())
    contributions: list[RecordValue] = field(default_factory=lambda: list[RecordValue]())

    def add(
        self,
        entry: Entry,
        position: Cells,
        context: Context,
        originals: Mapping[int, Entry],
        *,
        literal: bool = False,
        expansion: bool = False,
    ) -> None:
        form = _forms(
            entry,
            position,
            context,
            originals,
            expansion=expansion,
            literal=literal,
        )
        value = _raw(entry, originals)
        self.contributions.append(value)
        if not self.unites:
            self.forms.setdefault(form, Statement(value, entry.place))
            return
        if form[0] == "list":
            atoms = cast(tuple[Form, ...], form[1])
            raw = value
            if position.get("singleton") and not isinstance(raw, list):
                raw = [raw]
            elif isinstance(raw, Mapping) and len(raw) == 1:
                raw = next(iter(raw.values()))
            assert isinstance(raw, list)
            for atom, spelling in zip(atoms, raw, strict=True):
                self.forms.setdefault(atom, Statement(spelling, entry.place))
        else:
            self.forms.setdefault(form, Statement(value, entry.place))


@dataclass(slots=True)
class Branch:
    children: dict[Form, tuple[Key, Branch | Leaf | FlatRows]] = field(
        default_factory=lambda: dict[Form, tuple[Key, Branch | Leaf | FlatRows]]()
    )

    def branch(self, key: Key, canonical: Form) -> Branch:
        item = self.children.get(canonical)
        if item is None:
            child = Branch()
            self.children[canonical] = (key, child)
            return child
        assert isinstance(item[1], Branch)
        return item[1]

    def leaf(self, key: Key, canonical: Form, unites: bool) -> Leaf:
        item = self.children.get(canonical)
        if item is None:
            child = Leaf(unites)
            self.children[canonical] = (key, child)
            return child
        assert isinstance(item[1], Leaf)
        return item[1]


def may_share_path(documents: Sequence[Entry]) -> bool:
    """Whether two keys can write the same path, so that the writer must check that they agree.

    Plain names that occur once cannot. Member indices, address keys, blueprint parameters and fields composed
    of several statements can, and only their canonical forms tell.
    """

    def special(entry: Entry) -> bool:
        if entry.others or entry.key_address is not None:
            return True
        if isinstance(entry.value, dict):
            for key, value in entry.value.items():
                if not isinstance(cast(object, key), str) or key == "params" or "/" in key or "$" in key:
                    return True
                if "[" in key:
                    # Only a spelling that changes on canonicalization can
                    # collide with another distinct key of this mapping.
                    try:
                        if key != address_text((False, (member_key(key, value),))):
                            return True
                    except Refused:
                        return True
                if special(value):
                    return True
        return False

    seen: set[tuple[str, str]] = set()
    for document in documents:
        sections = fields(document, "document")
        if special(document):
            return True
        if "blueprints" in sections:
            index = blueprint_index(documents)
            for name, definition in fields(sections["blueprints"], "blueprints").items():
                if special(canonical_definition(definition, index.kinds.get(name, set()))):
                    return True
        if len(documents) > 1:
            for name, section in sections.items():
                if name == "rules":
                    continue
                groups = fields(section, name) if name in CONTAINERS else {name: section}
                for kind, collection in groups.items():
                    for key in fields(collection, kind):
                        if (kind, key) in seen:
                            return True
                        seen.add((kind, key))
    return False


def _flat_form(body: Mapping[str, Any]) -> Form:
    """The form in which a plain record, with one statement for each field, is compared."""
    items: list[tuple[Form, Form]] = []
    for key, raw in body.items():
        if isinstance(raw, dict):
            form = _flat_form(cast(dict[str, Any], raw))
        else:
            atom = (
                ("list", tuple(map(_number, cast(list[str], raw)))) if isinstance(raw, list) else _number(raw)
            )
            form = "statements", (atom,)
        items.append((_number(key), form))
    return _map(items)


@dataclass(frozen=True, slots=True)
class FlatComparison:
    """The comparison form of a model with runs of plain physical records.

    It is completed only when models are compared or stored.
    """

    other: bytes
    runs: tuple[tuple[str, ...], ...]

    def complete(self, authored: bytes) -> bytes:
        tag, pairs = marshal.loads(self.other)
        records = marshal.loads(authored)["physical"]
        keys: list[tuple[Form, Form]] = []
        for key, form in pairs:
            if key == _number("physical"):
                nested = list(form[1])
                nested.extend((_number(name), _flat_form(records[name])) for run in self.runs for name in run)
                form = _map(nested)
            keys.append((key, form))
        return pack_value((tag, tuple(keys)))


def declarations(
    documents: Sequence[Entry],
    originals: Mapping[int, Entry],
) -> tuple[bytes | FlatComparison, bytes, list[Refusal]]:
    runs: list[tuple[str, ...]] = []
    blueprints = blueprint_index(documents)
    indexes: dict[int, tuple[Entry, dict[str, FamilyDeclarations]]] = {}
    tree = Branch()
    rules: list[RecordValue] = []
    rule_forms: Counter[Form] = Counter()
    stated_rules = False

    def collection(branch: Branch, entry: Entry, kind: str, root: bool, owner: MemberPath) -> None:
        for name, record in fields(entry, kind).items():
            step = member_key(name, record)
            key = _number(address_text((False, (step,)))) if step[1] is not None else _number(name)
            if isinstance(record, FlatRows):
                branch.children[key] = (name, record)
                continue
            member = branch.branch(name, key)
            using = blueprints.kinds.get(name, set()) if kind == "blueprints" else None
            if using is not None:
                record = canonical_definition(record, using)
            record_body(
                member,
                record,
                Context(
                    kind,
                    root,
                    kind == "blueprints" or any(owner_kind == "blueprints" for owner_kind, _ in owner),
                    holders=tuple(k for k, _ in reversed(owner)),
                ),
                using,
                owner=(*owner, (kind, step)),
                name=name,
            )

    def record_body(
        branch: Branch,
        entry: Entry,
        context: Context,
        using: set[str] | None = None,
        position: Cells | None = None,
        *,
        owner: MemberPath = (),
        name: str = "",
        literal: bool = False,
    ) -> None:
        kind = context.kind
        enclosing = position if position is not None else _EMPTY
        key_position = expand(mapping(enclosing.get("key", {})))
        address_key_position = key_position.get("con") in {"Ref", "Sel"}
        for key, item in fields(entry, kind).items():
            role = population_role(kind, (key,)) if position is None else None
            if position is None and key in HOLDS.get(kind, ()) and not is_reference(item, key):
                collection(branch.branch(key, _number(key)), item, key, False, owner)
                continue
            spec: Cells = field_spec(kind, key) if position is None else child_field(position, key)
            incompatible = False
            if using is not None:
                possible = [(k, field_spec(k, key)) for k in using]
                if not possible and not spec:
                    possible = [(k, candidate) for k in KINDS if (candidate := field_spec(k, key))]
                if possible:
                    common = common_position(possible, item)
                    incompatible = common is None
                    spec = _EMPTY if common is None else common[1]
            alternate = value_position(spec, item)
            spelling = _written_key(key, item)
            static_key = (
                _key_form(spelling, item.place, key_position, context)
                if address_key_position
                else _number(spelling)
            )
            if address_key_position and item.place.key_path:
                authored = item.place.key_path[-1]
                if (
                    isinstance(authored, str)
                    and _key_form(authored, item.place, key_position, context) == static_key
                ):
                    spelling = authored
            if role == "params" and isinstance(item.value, dict):
                params = branch.branch(key, static_key)
                if using is not None:
                    definition = blueprints.definitions[name]
                    definitions = [(definition, receiving) for receiving in (using or {"blueprints"})]
                else:
                    definitions = [
                        (blueprints.definitions[target], kind)
                        for target in member_blueprints(
                            owner, blueprints.roots, blueprints.definitions, indexes
                        )
                        if target in blueprints.definitions
                    ]
                inputs = fields(item, "params").items()
                if using is None and len(definitions) == 1:
                    definition, receiving = definitions[0]
                    try:
                        inputs = parameter_inputs(
                            typed_definition(definition, receiving), fields(item, "params"), receiving
                        ).values()
                    except Refused:
                        # A member that nothing uses can keep a parameter that no field receives.
                        pass
                for path, value in inputs:
                    for contribution in (value, *value.others):
                        form = _parameter_form(contribution, path, context, definitions)
                        receiving = Context(form.kind, parameter=True)
                        parameter_key = form.key or _number(path)
                        if form.merge and isinstance(contribution.value, dict):
                            if form.position.get("con") == "Free":
                                contribution = supplied_value(form.kind, path, contribution, form.position)
                            record_body(
                                params.branch(path, parameter_key),
                                contribution,
                                receiving,
                                position=value_position(form.position, contribution),
                                literal=form.literal,
                            )
                        else:
                            params.leaf(path, parameter_key, form.unites).add(
                                contribution,
                                form.position,
                                receiving,
                                originals,
                                literal=form.literal,
                                expansion=form.expansion,
                            )
                continue
            if (
                isinstance(item.value, dict)
                and (alternate.get("con") in {"Record", "Map", "Free"} or not spec)
                and item.agreement is None
                and not incompatible
                and role != "expand"
            ):
                record_body(
                    branch.branch(spelling, static_key), item, context, position=alternate, literal=literal
                )
                continue
            unites = (
                bool(using)
                and all(field_spec(k, key).get("combine") in {"union", "deferred_union"} for k in using)
                if using is not None
                else item.agreement == "union"
            )
            leaf = branch.leaf(spelling, static_key, unites)
            for contribution in (item, *item.others):
                leaf.add(
                    contribution,
                    spec,
                    context,
                    originals,
                    literal=literal or incompatible,
                    expansion=role == "expand",
                )

    def document_field(branch: Branch, name: str, entry: Entry) -> None:
        if name in CONTAINERS:
            container = branch.branch(name, _number(name))
            for kind, entries in fields(entry, name).items():
                collection(container.branch(kind, _number(kind)), entries, kind, True, ())
        elif name == "units":
            record_body(branch.branch(name, _number(name)), entry, Context(name))
        elif name == "vars":
            values = branch.branch(name, _number(name))
            for key, definition in fields(entry, name).items():
                values.leaf(key, _number(key), False).add(
                    definition, {}, Context(name), originals, literal=True
                )
        else:
            collection(branch.branch(name, _number(name)), entry, name, True, ())

    for document in documents:
        for name, entry in fields(document, "document").items():
            if name == "rules":
                stated_rules = True
                assert isinstance(entry.value, tuple)
                for rule in entry.value:
                    rules.append(_raw(rule, originals))
                    body = fields(rule, "rule")
                    kind = next(key for key in body if key in RULE_KINDS)
                    context = Context(kind, True)
                    setting_context = Context(kind, holders=None)
                    parts: list[tuple[Form, Form]] = []
                    for key, value in body.items():
                        if key == "set":
                            form = _map(
                                (
                                    _number(key),
                                    _forms(item, field_spec(kind, key), setting_context, originals),
                                )
                                for key, item in fields(value, "set").items()
                            )
                        elif key == kind:
                            form = _forms(value, {}, context, originals, selection=(kind,), root=True)
                        elif key == "match":
                            form = _condition(value, kind, context, originals, True)
                        else:
                            form = _forms(value, {}, context, originals, expansion=key == "expand")
                        parts.append((_number(key), form))
                    rule_forms[_map(parts)] += 1
            else:
                document_field(tree, name, entry)

    refusals: list[Refusal] = []

    def finish(branch: Branch) -> tuple[list[tuple[Form, Form]], dict[str, RecordValue]]:
        keys: list[tuple[Form, Form]] = []
        output: dict[Key, RecordValue] = {}
        for key_form, (key, child) in branch.children.items():
            if isinstance(child, FlatRows):
                if child.absolute is None:
                    runs.append(child.names)
                    output.update(child.records())
                else:
                    for member, body in child.records():
                        output[member] = body
                        keys.append((_number(member), _flat_form(body)))
                continue
            if isinstance(child, Branch):
                nested, value = finish(child)
                form = _map(nested)
            else:
                variants = (
                    tuple(child.forms)
                    if len(child.forms) == 1
                    else tuple(sorted(child.forms, key=pack_value))
                )
                form = ("union" if child.unites else "statements", variants)
                if child.unites and len(child.contributions) > 1:
                    value = [statement.value for statement in child.forms.values()]
                else:
                    value = (
                        next(iter(child.forms.values())).value if not child.unites else child.contributions[0]
                    )
                    if not child.unites and len(child.forms) > 1:
                        places = tuple(statement.place for statement in child.forms.values())
                        missing = f"writing different forms at one key path ({key})"
                        refusals.append(Refusal("missing-rule", missing, places, missing_rule=missing))
            keys.append((key_form, form))
            output[key] = value
        return keys, cast(dict[str, RecordValue], output)

    keys, output = finish(tree)
    if stated_rules:
        keys.append(
            (
                _number("rules"),
                ("rules", tuple(sorted(rule_forms.items(), key=lambda pair: pack_value(pair[0])))),
            )
        )
        output["rules"] = rules
    comparison = pack_value(_map(keys))
    return (
        (FlatComparison(comparison, tuple(runs)) if runs else comparison),
        marshal.dumps(cast(Any, output)),
        refusals,
    )


def named_declarations(documents: Sequence[Entry], comparison: bytes) -> tuple[bytes, bytes, list[Refusal]]:
    """Combine the documents as written, for a model whose values are read by name.

    The canonical form would put the values in place of the names.
    """
    sections: dict[str, Entry] = {}
    refusals: list[Refusal] = []
    for document in documents:
        for name, entry in fields(document, "document").items():
            prior = sections.get(name)
            if prior is None:
                sections[name] = entry
            elif isinstance(prior.value, dict) and isinstance(entry.value, dict):
                sections[name] = compose(prior, entry, (name,), refusals=refusals)
            elif name == "rules" and isinstance(prior.value, tuple) and isinstance(entry.value, tuple):
                sections[name] = replace(prior, value=(*prior.value, *entry.value))
            else:
                missing = f"writing separate declarations for {name} with a named value"
                refusals.append(
                    Refusal("missing-rule", missing, (prior.place, entry.place), missing_rule=missing)
                )

    definitions = fields(sections["vars"], "vars")
    uses: set[bytes] = set()

    def record(text: str, entry: Entry, path: KeyPath, role: str) -> None:
        if "$" not in text:
            return
        if any(name in definitions for name in written_variable_names(replace(entry, value=text))):
            address = tuple((index.position,) if isinstance(index, Index) else index for index in path)
            uses.add(pack_value((address, role, text)))

    def visit(entry: Entry, path: KeyPath) -> None:
        if isinstance(entry.value, dict):
            for key, child in cast(Mapping[str | int | float, Entry], entry.value).items():
                child_path = (*path, *(field_steps(key) if isinstance(key, str) else (key,)))
                if isinstance(key, str):
                    record(key, child, child_path, "key")
                visit(child, child_path)
        elif isinstance(entry.value, tuple):
            for rank, child in enumerate(entry.value):
                visit(child, (*path, Index(rank)))
        elif isinstance(entry.value, str):
            record(entry.value, entry, path, "value")

    for name, entry in sections.items():
        if name != "vars":
            visit(entry, (name,))
    outline = pack_value((comparison, tuple(sorted(uses))))
    output = {name: plain_value(entry) for name, entry in sections.items()}
    return outline, marshal.dumps(cast(Any, output)), refusals


def authored_records(snapshot: bytes) -> RecordValue:
    return cast(RecordValue, marshal.loads(snapshot))

"""Record shape and the literal address subset."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import replace
from difflib import get_close_matches
from fractions import Fraction
from typing import cast

from ._field_rules import (
    ConditionPath,
    address_position,
    condition_path,
    end_position,
    equipment_reference,
    receiver,
)
from ._integer_text import decimal_integer, index_order, model_number, number_repr
from ._records import (
    CONDITION_OPERATORS,
    AddressParts,
    CountingForm,
    Entry,
    FilePlaces,
    Index,
    IndexTerm,
    KeyPath,
    KeyPlaces,
    Place,
    RecordValue,
    Refusal,
    Refused,
    StepIndex,
    binding_uses,
    compose,
    equivalent,
    fields,
    match_leaves,
    match_paths,
    plain_value,
    producer_entry,
    referenced_variables,
    refuse,
    remember_authored,
    repath,
    require_binding_role,
    text_key,
    text_map,
    text_tree,
)
from ._schema import (
    CONTAINERS,
    HOLDS,
    LIBRARY,
    LIBRARY_SECTIONS,
    SETTABLE_REFUSAL,
    TOP_LEVEL,
    UNDECLARED_KEY_REFUSAL,
    Cells,
    address_start,
    child_field,
    common_cells,
    derived,
    expand,
    field_steps,
    generic_fields,
    kind_cells,
    mapping,
    names,
    numeric_key,
    record_role,
    relation_fields,
    role_states,
    selection_options,
    view_sections,
)
from ._schema import field as field_spec

_SECTIONS = (TOP_LEVEL | frozenset(HOLDS)) - {"units", "vars"}
_FORBIDDEN_NAME = re.compile(r"[/\.\[\]\$\*~,\s]")
_DIGITS = re.compile(r"[0-9]+")
_NUMERIC_ADDRESS_ALIAS = re.compile(r"(?:\[|\.\.)0[0-9]")
_INDEXED_STEP = re.compile(r"([^\[\]]+)((?:\[[^\[\]]+\])+)")
_NUMERIC_RANGE = re.compile(r"[0-9]+\.\.[0-9]+")
_SHARE = re.compile(r"[0-9]+(?:\.[0-9]+)?%")
_COUNTING_FORM = re.compile(r"(?:group (\S+) of size|position (\S+) in cycles of) ([0-9]+)")
KINDS = (
    "nodes",
    "links",
    "link_members",
    "physical",
    "domains",
    "demands",
    "failures",
    "maintenance",
    "questions",
    "components",
    "results",
    "health",
    "campaigns",
)
_MODEL_FIELDS = frozenset(KINDS)
_SELECTION_KEYS = selection_options().keys()
_RULE_FIELDS = mapping(kind_cells("rule")["fields"])
_RULE_SELECTOR = mapping(_RULE_FIELDS["selector"])
RULE_KINDS = frozenset(names(_RULE_SELECTOR["keys"]))


def share(text: str) -> Fraction:
    """The fraction that a written percentage stands for."""
    return Fraction(text.removesuffix("%")) / 100


def valid_name(name: str) -> bool:
    return bool(name) and not _FORBIDDEN_NAME.search(name) and name not in _SECTIONS and name != "match"


def expansion_coordinate(value: object) -> int | str | None:
    if type(value) is int:
        return value
    if type(value) is float and value.is_integer():
        return cast(int, model_number(value))
    if isinstance(value, str) and valid_name(value):
        return value
    return None


def _variable_name(text: str) -> bool:
    return text.startswith("$") and valid_name(text[1:])


def unbound_unit_refusal(value: object, place: Place) -> Refusal | None:
    if isinstance(value, str) and _variable_name(value):
        return Refusal("unbound-variable", f"unbound variable {value}. Define it in `vars`", (place,))
    return None


def _pattern_variables(address: AddressParts) -> Iterator[tuple[str, str]]:
    for step, index in address[1]:
        if _variable_name(step):
            yield step[1:], "step"
        for term in index if isinstance(index, tuple) else ():
            token = term.ordinal if isinstance(term, CountingForm) else term
            if isinstance(token, str) and _variable_name(token):
                yield token[1:], "counting" if isinstance(term, CountingForm) else "index"


NamedRead = tuple[Place, str, str, bool]


def _read_path(path: KeyPath) -> KeyPath:
    return tuple(
        part for key in path for part in (field_steps(key) if isinstance(key, str) and "." in key else (key,))
    )


def _record_path(path: KeyPath) -> KeyPath:
    if len(path) < 2:
        return ()
    section, name = path[:2]
    if section == "rules" and isinstance(name, Index):
        return path[:2]
    if not isinstance(section, str):
        return ()
    kind, length = (name, 3) if section in CONTAINERS else (section, 2)
    if not isinstance(kind, str) or not isinstance(path[length - 1] if len(path) >= length else None, str):
        return ()
    while len(path) >= length + 2:
        holding, member = path[length : length + 2]
        if (
            not isinstance(holding, str)
            or holding not in HOLDS.get(kind, ())
            or not isinstance(member, str)
            or member in _SELECTION_KEYS
        ):
            break
        kind, length = holding, length + 2
    return path[:length]


def replacement_refusal(issue: Refusal, names: Iterable[str]) -> Refusal:
    variables = tuple(sorted(set(names)))
    prefix = ", ".join(f"${name}" for name in variables)
    return replace(
        issue, message=f"with_vars value for {prefix}: {issue.message}", places=(), with_vars=variables
    )


def unreplaced_file_places(places: FilePlaces, reads: Iterable[NamedRead]) -> FilePlaces:
    replaced = tuple((site.source, site.key_path) for site, _, _, overridden in reads if overridden)
    if not replaced:
        return places

    def authored(place: Place) -> bool:
        path = _read_path(place.key_path)
        return not any(place.source == source and path[: len(read)] == read for source, read in replaced)

    return FilePlaces(place for place in places if authored(place))


def report_named_read(issue: Refusal, reads: Iterable[NamedRead], *, record: Place | None = None) -> Refusal:
    if isinstance(issue.places, FilePlaces):
        return replace(issue, places=unreplaced_file_places(issue.places, reads))
    if issue.with_vars:
        return issue
    # The value of a key is not at fault, so only a variable that brings the key counts.
    keys = isinstance(issue.places, KeyPlaces)
    places = [
        (place.source, _read_path(place.key_path[:-1] if keys else place.key_path))
        for place in issue.places
        if place.key_path or (record is not None and record.source == place.source)
    ]
    spans_fields = issue.rule in {"link-has-no-pair", "end-outside-carrier", "selection-finds-nothing"}

    def owner(source: str, path: KeyPath) -> KeyPath | None:
        if record is not None and source == record.source and path[: len(record.key_path)] == record.key_path:
            return record.key_path
        return _record_path(path) or None

    # An empty selection reported at a list item already has an operand scope.
    record_scopes = {
        (source, owner(source, path))
        for source, path in places
        if spans_fields
        and not (issue.rule == "selection-finds-nothing" and path and isinstance(path[-1], Index))
    }
    matches: list[NamedRead] = []
    for read in reads:
        site = read[0]
        path = site.key_path
        record_path = owner(site.source, path) if record_scopes else None
        if (record_path is not None and (site.source, record_path) in record_scopes) or any(
            site.source == source
            and (other[: len(path)] == path or (not keys and path[: len(other)] == other))
            for source, other in places
        ):
            matches.append(read)
    if not matches:
        return issue
    replaced = {name for _, name, _, overridden in matches if overridden}
    if issue.rule not in {"binding-conflict", "unbound-variable"}:
        detail = ", ".join(
            f"${name} ({value} from vars)"
            for name, value in sorted({(name, value) for _, name, value, _ in matches})
        )
        issue = replace(issue, message=f"{issue.message}. Read {detail}")
    return replacement_refusal(issue, replaced) if replaced else issue


class NamedValues:
    def __init__(self, libraries: frozenset[str], overrides: frozenset[str]) -> None:
        self.definitions: dict[str, Entry] = {}
        self.reads: set[tuple[Place, str]] = set()
        self.patterns: dict[Place, set[str]] = {}
        self.libraries = libraries
        self.overrides = overrides
        self.compound = False

    def definition(self, name: str, place: Place) -> Entry | None:
        definition = self.definitions.get(name)
        if definition is not None and (
            place.source not in self.libraries or definition.place.source == place.source
        ):
            return definition
        return None

    def read(self, name: str, place: Place) -> None:
        self.reads.add((replace(place, key_path=_read_path(place.key_path)), name))

    def _raw_value(self, entry: Entry | None) -> Entry | None:
        if entry is not None and isinstance(entry.value, str) and _variable_name(entry.value):
            return self.definition(entry.value[1:], entry.place)
        return entry

    def _local_columns(self, body: Mapping[str, Entry]) -> frozenset[str]:
        expansion = self._raw_value(body.get("expand"))
        columns = self._raw_value(
            expansion.value.get("vars")
            if expansion is not None and isinstance(expansion.value, dict)
            else body.get("expand.vars")
        )
        if columns is None or not isinstance(columns.value, tuple):
            return frozenset()
        return frozenset(
            key for column in columns.value if isinstance(column.value, dict) for key in column.value
        )

    def supply(self, entry: Entry, local: frozenset[str] = frozenset()) -> Entry:
        raw = entry.value
        library = entry.place.source in self.libraries
        if isinstance(raw, dict):
            if library:
                local = local | self._local_columns(raw)
            changes: dict[str, Entry] = {}
            for key, value in raw.items():
                bound = local
                if library and isinstance(cast(object, key), str) and "[" in key and "$" in key:
                    bound = local | frozenset(written_variable_names(Entry(key, value.place)))
                if (supplied := self.supply(value, bound)) is not value:
                    changes[key] = supplied
            return replace(entry, value={**raw, **changes}) if changes else entry
        if isinstance(raw, tuple):
            parts = tuple(self.supply(value, local) for value in raw)
            return (
                entry if all(a is b for a, b in zip(raw, parts, strict=True)) else replace(entry, value=parts)
            )
        if isinstance(raw, str) and _variable_name(raw):
            name = raw[1:]
            if (definition := self.definition(name, entry.place)) is not None:
                self.read(name, entry.place)
                if isinstance(definition.value, (dict, tuple)):
                    self.compound = True
                else:
                    remember_authored(entry)
                return _at_use(definition, entry.place)
            if library and name in self.definitions and name not in local:
                raise refuse(
                    "unbound-variable",
                    f"unbound variable {raw}. Define it in this library's `vars`",
                    entry.place,
                )
        return entry

    def diagnostics(self) -> tuple[NamedRead, ...]:
        values = {name: number_repr(plain_value(self.definitions[name])) for _, name in self.reads}
        return tuple(
            (place, name, values[name], name in self.overrides)
            for place, name in sorted(self.reads, key=lambda read: (str(read[0]), read[1]))
        )


def _at_use(entry: Entry, place: Place) -> Entry:
    value = entry.value
    if isinstance(value, dict):
        value = {
            key: _at_use(child, replace(place, key_path=(*place.key_path, key)))
            for key, child in value.items()
        }
    elif isinstance(value, tuple):
        value = tuple(
            _at_use(child, replace(place, key_path=(*place.key_path, Index(index))))
            for index, child in enumerate(value)
        )
    return replace(entry, value=value, place=place)


NAMED_VALUES: ContextVar[NamedValues | None] = ContextVar("named_values", default=None)
_RULE_SELECTION: ContextVar[bool] = ContextVar("rule_selection", default=False)


def _check_named_binding(name: str, provider: str, place: Place) -> None:
    scope = NAMED_VALUES.get()
    if scope is not None and (definition := scope.definition(name, place)) is not None:
        raise refuse(
            "binding-conflict", f"${name} is bound by both {provider} and vars", place, definition.place
        )


def named_value_read(entry: Entry) -> str | None:
    value = entry.value
    if isinstance(value, dict):
        for key, child in value.items():
            if found := named_value_read(replace(child, value=key)) or named_value_read(child):
                return found
    elif isinstance(value, tuple):
        for child in value:
            if found := named_value_read(child):
                return found
    elif isinstance(value, str):
        if name := next(written_variable_names(entry), None):
            return f"${name}"
    return None


def written_variable_names(entry: Entry) -> Iterator[str]:
    value = entry.value
    if isinstance(value, str) and "$" in value:
        if _variable_name(value):
            yield value[1:]
        else:
            try:
                address = address_parts(entry, "variable use")
            except Refused:
                return
            yield from (name for name, _ in _pattern_variables(address))


def named_values(
    documents: Iterable[Entry],
    refusals: list[Refusal],
    *,
    libraries: frozenset[str],
    overrides: frozenset[str],
) -> NamedValues:
    scope = NamedValues(libraries, overrides)
    for document in documents:
        if not isinstance(document.value, dict) or (section := document.value.get("vars")) is None:
            continue
        try:
            definitions = text_map(section, "vars")
        except Refused as error:
            refusals.extend(error.refusals)
            continue
        for name, entry in definitions.items():
            if not valid_name(name):
                refusals.append(Refusal("invalid-name", f"invalid vars name {name!r}", (entry.place,)))
                continue
            if token := named_value_read(entry):
                issue = Refusal("invalid-var", f"vars.{name} cannot read {token}", (entry.place,))
                refusals.append(replacement_refusal(issue, (name,)) if name in overrides else issue)
            if (prior := scope.definitions.get(name)) is not None:
                refusals.append(
                    Refusal(
                        "stated-twice", f"vars.{name} is defined in several files", (prior.place, entry.place)
                    )
                )
            else:
                scope.definitions[name] = entry
    return scope


def _read_named_pattern(
    entry: Entry, address: AddressParts, label: str, *, key: bool = False
) -> tuple[Entry, AddressParts]:
    scope = NAMED_VALUES.get()
    if scope is None or not isinstance(entry.value, str) or "$" not in entry.value:
        return entry, address
    bindings: dict[str, Entry] = {}
    for name, role in _pattern_variables(address):
        supplied = scope.definition(name, entry.place)
        if supplied is None:
            continue
        if _RULE_SELECTION.get():
            _check_named_binding(name, "a rule selection", entry.place)
        if role == "counting":
            _check_named_binding(name, "a counting form", entry.place)
        scope.read(name, entry.place)
        if expansion_coordinate(supplied.value) is None:
            expected = "a whole number or a name" if role == "index" else "a name"
            raise refuse("type", f"{label}: ${name} must supply {expected} in this pattern", entry.place)
        bindings[name] = replace(supplied, place=entry.place)
    if not bindings:
        return entry, address
    scope.patterns.setdefault(entry.place, set()).update(bindings)
    if not key:
        remember_authored(entry)
    bound = substitute_address(replace(entry, address=address), bindings)
    assert bound.address is not None
    return bound, bound.address


def _named_end_reads(entry: Entry, patterns: Mapping[Place, set[str]]) -> Iterator[tuple[str, Place]]:
    if entry.address is not None or entry.key_address is not None:
        for name in sorted(patterns.get(entry.place, ())):
            yield name, entry.place
    raw = entry.value
    for child in raw.values() if isinstance(raw, dict) else raw if isinstance(raw, tuple) else ():
        yield from _named_end_reads(child, patterns)


def shared_end_variables(first: Entry, second: Entry) -> set[str]:
    """The variables shared by the two operands of an end relation."""
    left, right = referenced_variables(first), referenced_variables(second)
    if (scope := NAMED_VALUES.get()) is not None and scope.patterns:
        named_left, named_right = (dict(_named_end_reads(entry, scope.patterns)) for entry in (first, second))
        for name in sorted((left | named_left.keys()) & (right | named_right.keys())):
            place = named_left.get(name) or named_right.get(name)
            if place is not None:
                _check_named_binding(name, "the end relation", place)
    return left & right


_PARSED_STEPS: dict[str, tuple[str, StepIndex]] = {}


def _step(step: str, entry: Entry, label: str) -> tuple[str, StepIndex]:
    known = _PARSED_STEPS.get(step)
    if known is not None:
        return known
    parsed = _read_step(step, entry, label)
    if len(_PARSED_STEPS) < 1024:
        _PARSED_STEPS[step] = parsed
    return parsed


def member_key(name: str, record: Entry) -> tuple[str, StepIndex]:
    """Parse a validated record key for the layout and declaration indexes."""
    if "[" not in name:
        return name, None
    return _step(name, record, "member key")


def _read_step(step: str, entry: Entry, label: str) -> tuple[str, StepIndex]:
    if valid_name(step) or step in {"*", "**"} or _variable_name(step):
        return step, None
    matched = _INDEXED_STEP.fullmatch(step)
    if matched:
        name = matched[1]
        indices = matched[2][1:-1].split("][")
        if (valid_name(name) or _variable_name(name)) and not all(index == "*" for index in indices):
            terms: list[IndexTerm] = []
            for index in indices:
                if _DIGITS.fullmatch(index):
                    terms.append(decimal_integer(index))
                elif _NUMERIC_RANGE.fullmatch(index):
                    start, end = map(decimal_integer, index.split(".."))
                    if start > end:
                        missing = "a reversed index range"
                        raise refuse(
                            "missing-rule",
                            f"{label}: reversed index range {index}",
                            entry.place,
                            missing_rule=missing,
                        )
                    terms.append((start, end))
                elif matched_form := _COUNTING_FORM.fullmatch(index):
                    ordinal = matched_form[1] or matched_form[2]
                    size = decimal_integer(matched_form[3])
                    if not size:
                        raise refuse("invalid-index", f"{label}: {index!r} has size zero", entry.place)
                    term: int | str
                    if _DIGITS.fullmatch(ordinal):
                        term = decimal_integer(ordinal)
                    elif _variable_name(ordinal):
                        term = ordinal
                    else:
                        raise refuse("type", f"{label}: invalid counting form {index!r}", entry.place)
                    terms.append(CountingForm(term, size, matched_form[2] is not None))
                elif "$" in index and ".." in index:
                    lower, _, upper = index.partition("..")
                    if all(_DIGITS.fullmatch(bound) or _variable_name(bound) for bound in (lower, upper)):
                        missing = "a range with variable bounds"
                        raise refuse(
                            "missing-rule",
                            f"{label}: {missing} ({index!r})",
                            entry.place,
                            missing_rule=missing,
                        )
                    break
                elif index == "*" or valid_name(index) or _variable_name(index):
                    terms.append(index)
                else:
                    break
            else:
                return name, terms[0] if len(terms) == 1 and isinstance(terms[0], int) else tuple(terms)
    if "$" in step:
        raise refuse("placeholder", f"{label}: a variable cannot build a name", entry.place)
    raise refuse("type", f"{label}: invalid address step {step!r}", entry.place)


def full_link_reference(entry: Entry) -> bool:
    return isinstance(entry.value, dict) and entry.value.keys() == {"link", "from", "to"}


def selection_from_refusal(body: Mapping[str, Entry], *, takes_links: bool) -> Refused:
    if not takes_links:
        message = "Unknown selection key 'from'"
    elif set(body) == {"link", "from", "to", "match"}:
        message = "Put match beside links. Write {links: {link: ab, from: a, to: b}, match: {capacity: 10}}"
    elif "link" in body:
        message = "Write {link: ab, from: a, to: b} to name one wire by its two ends"
    else:
        message = "Write {links: ab} to select the link record, or {link: ab, from: a, to: b} for one wire"
    return refuse("unknown-key", message, body["from"].place)


def is_reference(entry: Entry, kind: str) -> bool:
    if entry.agreement == "holding":
        return False
    if entry.agreement in {"reference", "selection", "union", "written-reference", "blueprint-reference"}:
        return True
    return (
        not isinstance(entry.value, dict)
        or kind in entry.value
        or "match" in entry.value
        or kind == "links"
        and full_link_reference(entry)
    )


def normalize_blueprint(entry: Entry, kind: str, refusals: list[Refusal]) -> Entry:
    token = _WRITING_HOLDERS.set(None)
    try:
        label = f"blueprints {entry.place.key_path[-1]!r}"
        body = fields(entry, label)
        first = replace(
            entry, value={key: replace(value, agreement=None, others=()) for key, value in body.items()}
        )
        result = _record(first, kind, label, in_blueprint=True, refusals=refusals)
        for key, value in body.items():
            for extra in value.others:
                statement = replace(entry, value={key: replace(extra, agreement=None, others=())})
                normalized = _record(statement, kind, label, in_blueprint=True, refusals=refusals)
                result = compose(result, normalized, refusals=refusals)
        return result
    finally:
        _WRITING_HOLDERS.reset(token)


def conditional_selection(entry: Entry) -> bool:
    if isinstance(entry.value, tuple):
        return any(map(conditional_selection, entry.value))
    if isinstance(entry.value, dict):
        return "match" in entry.value or any(conditional_selection(item) for item in entry.value.values())
    return False


def selection_with_options(entry: Entry, body: Mapping[str, Entry], target: str, position: Cells) -> Entry:
    if not position.get("record_options"):
        return entry
    options = {name: body[name] for name in selection_options() if name in body}
    return Entry({target: entry, **options}, entry.place) if options else entry


def selection_members(entry: Entry, targets: tuple[str, ...] = ()) -> tuple[tuple[str, Entry], ...]:
    """Resolve the section keys at one selection node."""
    if not isinstance(entry.value, dict):
        return ()
    members = tuple((key, value) for key, value in entry.value.items() if key in _MODEL_FIELDS)
    if targets and "any" not in targets and any(key not in targets for key, _ in members):
        raise refuse("unknown-key", f"invalid selection section for {' or '.join(targets)}", entry.place)
    return members


def selection_operand(entry: Entry, target: str) -> Entry | None:
    for _, operand in selection_members(entry, (target,)):
        return operand
    return None


def bare_selection(entry: Entry, targets: tuple[str, ...]) -> Entry | None:
    if len(targets) != 1 or not isinstance(entry.value, dict) or len(entry.value) != 1:
        return None
    operand = selection_operand(entry, targets[0])
    if operand is not None and (
        isinstance(operand.value, str)
        or isinstance(operand.value, tuple)
        and operand.value
        and all(isinstance(item.value, str) for item in operand.value)
    ):
        return operand
    return None


def projected_entry(entry: Entry, position: Cells) -> Entry:
    selected = value_position(position, entry)
    if (
        selected.get("con") in {"Ref", "Sel"}
        and selected.get("read_as") == "resolved"
        and mapping(selected.get("column", {})).get("form") == "relation"
        and isinstance(target := selected.get("target"), str)
    ):
        if operand := bare_selection(entry, (target.split(".")[-1],)):
            return operand
    return entry


def projected_value(entry: Entry, position: Cells) -> RecordValue:
    return plain_value(projected_entry(entry, position))


def declaration_key(name: str, entry: Entry, label: str, *, definition: bool = False) -> StepIndex:
    if valid_name(name):
        return None
    if name.startswith(("*", "$")) or "/" in name or definition:
        raise refuse("invalid-name", f"invalid {label} name {name!r}", entry.place)
    try:
        _, index = _step(name, entry, label)
    except Refused as error:
        if error.refusals[0].rule in {"missing-rule", "invalid-index"}:
            raise
        raise refuse("invalid-name", f"invalid {label} name {name!r}", entry.place) from error
    if index is None:
        raise refuse("invalid-name", f"invalid {label} name {name!r}", entry.place)
    return index


def _named(
    entry: Entry,
    kind: str,
    *,
    in_blueprint: bool = False,
    refusals: list[Refusal],
    holders: tuple[str, ...] | None = (),
) -> Entry:
    singular = {"nodes": "node", "links": "link", "demands": "demand", "questions": "question"}
    label = singular.get(kind, kind)
    records: dict[str, Entry] = {}
    for name, body in fields(entry, f"{label} declarations").items():
        try:
            name = text_key(name, body.place)
            if kind == "ask" and name == "questions":
                records[name] = body
                continue
            index = (
                None
                if valid_name(name)
                else declaration_key(name, body, label, definition=kind == "blueprints")
            )
            if isinstance(index, tuple) and NAMED_VALUES.get() is not None:
                for variable, _ in _pattern_variables((False, ((name, index),))):
                    _check_named_binding(variable, "a member key", body.place)
            if isinstance(body.value, dict) and not body.value:
                records[name] = body
                continue
            token = _WRITING_HOLDERS.set(None if in_blueprint or kind == "blueprints" else holders)
            try:
                records[name] = _record(
                    body,
                    kind,
                    f"{label} {name!r}",
                    in_blueprint=in_blueprint or kind == "blueprints",
                    refusals=refusals,
                    overlay=index is not None,
                )
            finally:
                _WRITING_HOLDERS.reset(token)
        except Refused as error:
            refusals.extend(error.refusals)
    return replace(entry, value=records)


def expanded_fields(entry: Entry, label: str) -> Iterator[tuple[str, Entry]]:
    for key, value in text_map(entry, label).items():
        parts = field_steps(key)
        if not parts or not all(parts):
            raise refuse("unknown-key", f"invalid field path {key!r}", value.place)
        base = value.place.key_path[:-1]
        child = repath(value, (*base, *parts)) if len(parts) > 1 else value
        for depth in range(len(parts) - 1, 0, -1):
            child = Entry({parts[depth]: child}, replace(value.place, key_path=(*base, *parts[:depth])))
        yield parts[0], child


def _agree(normalized: dict[str, Entry], key: str, entry: Entry) -> None:
    prior = normalized.get(key)
    normalized[key] = entry if prior is None else compose(prior, entry, (key,))


def _literal_data(entry: Entry) -> None:
    value = entry.value
    if isinstance(value, str) and "$" in value:
        if not _variable_name(value):
            raise refuse("placeholder", "a variable cannot be part of a value", entry.place)
    if isinstance(value, dict):
        for item in value.values():
            _literal_data(item)
    elif isinstance(value, tuple):
        for item in value:
            _literal_data(item)


def _attributes(entry: Entry, *, in_blueprint: bool = False) -> Entry:
    if (
        not in_blueprint
        and isinstance(entry.value, dict)
        and all(
            isinstance(key, str)
            and key
            and "." not in key
            and isinstance(leaf.value, str)
            and "$" not in leaf.value
            for key, leaf in cast(Mapping[object, Entry], entry.value).items()
        )
    ):
        return entry
    normalized: dict[str, Entry] = {}
    for key, value in expanded_fields(entry, "attrs"):
        if isinstance(value.value, dict):
            value = _attributes(value, in_blueprint=in_blueprint)
        elif in_blueprint and value.value == "required":
            value = replace(value, agreement="required")
        else:
            text_tree(value)
            _literal_data(value)
        _agree(normalized, key, value)
    return replace(entry, value=normalized)


def _parameter_gaps(entry: Entry) -> Entry:
    if isinstance(entry.value, dict):
        return replace(entry, value={key: _parameter_gaps(value) for key, value in entry.value.items()})
    if entry.value == "required":
        return replace(entry, agreement="required")
    return entry


def parameter_statement(path: str, entry: Entry) -> Entry:
    if "$" in path:
        for step in field_steps(path):
            indexed = _INDEXED_STEP.fullmatch(step)
            if indexed is not None and (
                _variable_name(indexed[1])
                or any(
                    any(_variable_name(token) for token in term.split())
                    for term in indexed[2][1:-1].split("][")
                )
            ):
                raise refuse(
                    "missing-rule",
                    f"{path!r}: give each member's value in its own keyed record, "
                    "or name a coordinate, a range or the family in the path",
                    entry.place,
                    missing_rule="a variable in a parameter's path",
                )
    return entry if entry.agreement == "required" else replace(entry, agreement="parameter")


def condition_variable(entry: Entry) -> Entry | None:
    value = entry.value
    if isinstance(value, str):
        pieces = re.split(r"[/\[\]]", value)
        return entry if any(_variable_name(piece) for piece in pieces) else None
    children = value.values() if isinstance(value, dict) else value if isinstance(value, tuple) else ()
    for child in children:
        if variable := condition_variable(child):
            return variable
    return None


def match_position(kind: str, path: str) -> Cells:
    return condition_path(kind, path).position


def _single_condition_value(position: Cells) -> bool:
    constructor = position.get("con")
    if constructor == "OneOf":
        return all(
            _single_condition_value(expand(mapping(alternative["type"])))
            for alternative in cast(list[Cells], position["alternatives"])
        )
    return constructor == "Scalar" or (constructor == "Ref" and position.get("takes") != "many")


def _check_operand(position: Cells, entry: Entry) -> None:
    value = entry.value
    if isinstance(value, str) and _variable_name(value):
        return
    if isinstance(value, tuple):
        if end_position(position):
            if len(value) != 2:
                raise refuse("invalid-condition", "ends requires two conditions", entry.place)
            position = address_position(position)
        for item in value:
            _check_operand(position, item)
    elif isinstance(value, dict):
        if len(value) != 1 or not value.keys() <= CONDITION_OPERATORS:
            raise refuse(
                "invalid-condition", f"invalid match condition {number_repr(plain_value(entry))}", entry.place
            )
        operator, operand = next(iter(value.items()))
        if operator == "not":
            _check_operand(position, operand)
        elif operator == "exists":
            _check_scalar({"type": "flag"}, "", operator, operand, "condition")
        elif operator == "contains":
            if _single_condition_value(position):
                raise refuse(
                    "invalid-condition", "contains requires a field with several values", entry.place
                )
        elif not (isinstance(operand.value, str) and _variable_name(operand.value)):
            _check_number(operand, "comparison operand")
    elif position.get("con") in {"Ref", "Sel"} and not isinstance(value, str):
        raise refuse("type", "condition must name an address", entry.place)
    else:
        scalar = value_position(position, entry) if position.get("otherwise") else position
        _check_scalar(scalar, "", "operand", entry, "condition")


def _check_match_operand(kind: str, path: str, operand: Entry, resolved: ConditionPath) -> None:
    if field_steps(path)[0] in {"address", "holder"} or (kind and not resolved.alternatives):
        raise refuse("invalid-condition", f"match has no field {path!r}", operand.place, elements=(path,))
    if resolved.position or not resolved.alternatives:
        _check_operand(resolved.position, operand)
        return
    failures: list[Refusal] = []
    for alternative in resolved.alternatives:
        try:
            _check_operand(alternative, operand)
        except Refused as error:
            failures.extend(error.refusals)
        else:
            return
    raise Refused(failures)


def check_match_operands(entry: Entry, kind: str = "") -> None:
    refusals: list[Refusal] = []
    ordinary_failure = False
    for written, operand in match_paths(entry, kind=kind):
        path = ".".join(written)
        steps = field_steps(path)
        if steps != written:
            key_path = operand.place.key_path
            prefix, remaining = len(key_path), len(steps)
            while prefix and remaining and isinstance(key := key_path[prefix - 1], str):
                supplied = field_steps(key)
                if steps[max(0, remaining - len(supplied)) : remaining] != supplied:
                    break
                remaining -= len(supplied)
                prefix -= 1
            if not remaining:
                operand = repath(operand, (*key_path[:prefix], *steps))
        resolved = condition_path(kind, path)
        if not ordinary_failure:
            try:
                _check_match_operand(kind, path, operand, resolved)
            except Refused as error:
                refusals.extend(error.refusals)
                ordinary_failure = True
    if refusals:
        raise Refused(refusals)


def agree_match_operands(entry: Entry, kind: str) -> Entry:
    """Fold repeated paths in each conjunctive match."""
    if isinstance(entry.value, tuple):
        return replace(entry, value=tuple(agree_match_operands(branch, kind) for branch in entry.value))
    normalized: dict[str, Entry] = {}
    repeated = pending = False
    for path, operand in match_leaves(entry, kind=kind):
        prior = normalized.get(path)
        if prior is None:
            normalized[path] = operand
            continue
        repeated = True
        if equivalent(prior, operand):
            continue
        if any(binding_uses(prior)) or any(binding_uses(operand)):
            pending = True
            continue
        raise refuse("stated-twice", f"conflicting conditions for {path!r}", operand.place)
    return replace(entry, value=normalized) if repeated and not pending else entry


def _condition(entry: Entry, kind: str = "", *, root: bool = False) -> Entry:
    check_match_operands(entry, kind)
    if isinstance(entry.value, tuple):
        return replace(entry, value=tuple(_condition(item, kind, root=root) for item in entry.value))
    if not isinstance(entry.value, dict):
        return entry

    def operand(value: Entry, rooted: bool) -> Entry:
        if isinstance(value.value, str):
            return _reference(value, "condition", root=rooted)
        if isinstance(value.value, tuple):
            return replace(value, value=tuple(operand(item, rooted) for item in value.value))
        if isinstance(value.value, dict) and value.value.keys() == {"not"}:
            return replace(value, value={"not": operand(value.value["not"], rooted)})
        return value

    typed: dict[tuple[str, ...], Entry] = {}
    normalized: dict[str, Entry] = {}
    for written, value in match_paths(entry, kind=kind):
        path = ".".join(written)
        resolved = condition_path(kind, path)
        position = resolved.position
        if address_position(position) and (not position.get("distinct") or end_position(position)):
            value = operand(value, root)
            if position.get("compare") == "ends" and isinstance(value.value, tuple):
                value = replace(value, ends=True)
        typed[written] = value
        normalized[path] = value
    if len(typed) != len(normalized):
        # Keep the typed operands until both values of a repeated path are known.
        def written_shape(node: Entry, path: tuple[str, ...]) -> Entry:
            if (value := typed.get(path)) is not None:
                return value
            return replace(
                node,
                value={
                    key: written_shape(child, (*path, key)) for key, child in fields(node, "match").items()
                },
            )

        return agree_match_operands(replace(written_shape(entry, ()), agreement="match"), kind)
    if normalized.keys() != entry.value.keys():
        remember_authored(entry)
    return replace(entry, value=normalized, agreement="match")


def address_text(address: AddressParts, bindings: Mapping[str, int | str] | None = None) -> str:
    absolute, steps = address

    def bound(term: str | int) -> str | int:
        return (
            bindings.get(term[1:], term)
            if bindings is not None and isinstance(term, str) and term.startswith("$")
            else term
        )

    def spelling(term: str | int) -> str:
        value = bound(term)
        return value if isinstance(value, str) else number_repr(value)

    def term_text(term: IndexTerm) -> str:
        if isinstance(term, tuple):
            return f"{number_repr(term[0])}..{number_repr(term[1])}"
        if isinstance(term, CountingForm):
            ordinal = "*" if term.ordinal is None else spelling(term.ordinal)
            size = number_repr(term.size)
            if term.cyclic:
                return f"position {ordinal} in cycles of {size}"
            return f"group {ordinal} of size {size}"
        return spelling(term)

    def indices(index: StepIndex) -> str:
        terms = (index,) if isinstance(index, int) else index or ()
        return "".join(f"[{term_text(term)}]" for term in terms)

    return ("/" if absolute else "") + "/".join(spelling(name) + indices(index) for name, index in steps)


def substitute_address(entry: Entry, bindings: Mapping[str, Entry]) -> Entry:
    assert entry.address is not None
    absolute, steps = entry.address

    def index_value(token: object) -> int | str | None:
        if not isinstance(token, str) or not _variable_name(token):
            return None
        supplied = bindings.get(token[1:])
        if supplied is None:
            return None
        coordinate = expansion_coordinate(supplied.value)
        if coordinate is None:
            raise refuse("type", f"{token} must supply an index", entry.place)
        if isinstance(coordinate, str) and _DIGITS.fullmatch(coordinate):
            return decimal_integer(coordinate)
        return coordinate

    def substitute_index(term: IndexTerm) -> IndexTerm:
        if isinstance(term, CountingForm):
            ordinal = index_value(term.ordinal)
            if ordinal is None:
                return term
            if not isinstance(ordinal, int):
                raise refuse("type", "a counting ordinal must be an integer", entry.place)
            return replace(term, ordinal=ordinal)
        coordinate = index_value(term)
        return term if coordinate is None else coordinate

    written: list[tuple[str, StepIndex]] = []
    for name, index in steps:
        if _variable_name(name) and (supplied := bindings.get(name[1:])) is not None:
            if not isinstance(supplied.value, str):
                raise refuse(
                    "binding-not-allowed", f"{name} is an index and cannot name a step", supplied.place
                )
            if not valid_name(supplied.value):
                raise refuse("invalid-expand", f"{supplied.value!r} cannot name a step", supplied.place)
            name = supplied.value
        if isinstance(index, tuple):
            terms = tuple(substitute_index(term) for term in index)
            index = terms[0] if len(terms) == 1 and isinstance(terms[0], int) else terms
        written.append((name, index))
    address = (absolute, tuple(written))
    return replace(entry, value=address_text(address), address=address)


def _reference(
    entry: Entry, label: str, *, root: bool = False, options: Cells | None = None, target: str = ""
) -> Entry:
    if isinstance(entry.value, str):
        original = entry
        text = entry.value
        if root and text.startswith("/"):
            text = text.removeprefix("/")
            entry = replace(entry, value=text)
        if entry is not original:
            remember_authored(original)
        entry, address = _read_named_pattern(entry, address_parts(entry, label), label)
        if not _NUMERIC_ADDRESS_ALIAS.search(text):
            return replace(entry, address=address, agreement="reference")
        text = address_text(address)
        remember_authored(original)
        return replace(entry, value=text, address=address, agreement="reference")
    if isinstance(entry.value, tuple):
        return replace(
            entry,
            value=tuple(
                _reference(item, label, root=root, options=options, target=target) for item in entry.value
            ),
            agreement="reference",
        )
    if isinstance(entry.value, dict):
        body = text_map(entry, label)
        if target == "links" and full_link_reference(entry):
            return replace(
                entry,
                value={
                    field: _reference(value, label, root=root, target="links" if field == "link" else "nodes")
                    for field, value in body.items()
                },
                agreement="reference",
            )
        if options is None:
            options = selection_options()
        if "from" in body:
            raise selection_from_refusal(body, takes_links=target == "links" or "links" in body)
        if not (entry.value.keys() <= options.keys() | _MODEL_FIELDS):
            raise refuse("unknown-key", f"{label}: invalid selection", entry.place)
        members = dict(selection_members(entry, (target,) if target else ()))
        for key, operand in members.items():
            if isinstance(operand.value, dict) and not is_reference(operand, key):
                if key == "links" and "from" in operand.value:
                    raise selection_from_refusal(operand.value, takes_links=True)
                raise refuse("type", f"{label}: {key} requires an address or selection", operand.place)
        paths = {
            key: _reference(value, label, root=root, options=options, target=target or key)
            if key in members
            else _condition(value, target, root=root)
            if key == "match"
            else value
            for key, value in entry.value.items()
        }
        return replace(entry, value=paths, agreement="reference")
    raise refuse("type", f"{label} must name an address", entry.place)


def _whole_number(entry: Entry, field: str, label: str) -> Entry:
    raw = entry.value
    if type(raw) is int:
        return entry
    if isinstance(raw, (float, Fraction)):
        if (exact := model_number(raw)).denominator == 1:
            remember_authored(entry)
            return replace(entry, value=int(exact))
        missing = f"a {field} that is not whole"
        raise refuse("missing-rule", f"{label}: {missing} ({raw})", entry.place, missing_rule=missing)
    raise refuse("type", f"{label} must be a number", entry.place)


def check_count(entry: Entry, label: str, in_blueprint: bool) -> Entry:
    if entry.value == "required":
        if not in_blueprint:
            raise refuse("type", f"{label} is required only in a blueprint", entry.place)
        return entry
    if isinstance(entry.value, str) and _variable_name(entry.value):
        raise refuse("binding-not-allowed", "a bound column cannot supply count", entry.place)
    count = _whole_number(entry, "count", label)
    assert type(count.value) is int
    if count.value < 0:
        missing = "a member population for a count below zero"
        raise refuse(
            "missing-rule",
            f"{label}: {missing} ({number_repr(count.value)})",
            entry.place,
            missing_rule=missing,
        )
    return count


def _check_number(entry: Entry, label: str) -> None:
    if isinstance(entry.value, bool) or not isinstance(entry.value, (int, float, Fraction)):
        raise refuse("type", f"{label} must be a finite number", entry.place)


def _expand(entry: Entry, spec: Cells, *, root: bool = False) -> Entry:
    body = fields(entry, "expand")
    declared = mapping(spec["fields"])
    for key, value in body.items():
        if key not in declared:
            raise refuse("invalid-expand", f"unknown expand key {key!r}", value.place, elements=(key,))
    mode = body.get("mode")
    if mode is not None and mode.value not in names(mapping(declared["mode"])["allowed"]):
        raise refuse("invalid-expand", "expand mode must be zip or cartesian", mode.place)
    variables = body.get("vars")
    if variables is None:
        raise refuse("invalid-expand", "expand requires vars", entry.place)
    columns: dict[str, Entry] = {}
    if isinstance(variables.value, dict):
        raise refuse("type", "expand.vars requires an ordered list of single-column maps", variables.place)
    if not isinstance(variables.value, tuple):
        raise refuse("type", "expand.vars requires a list of columns", variables.place)
    alternatives = mapping(mapping(mapping(declared["vars"])["item"])["value"])
    for column in variables.value:
        named = text_map(column, "expand column")
        if len(named) != 1:
            raise refuse("invalid-expand", "write just one variable per expand column", column.place)
        ((variable, values),) = named.items()
        if variable in columns:
            raise refuse(
                "stated-twice", f"expand repeats column {variable!r}", columns[variable].place, values.place
            )
        if not valid_name(variable):
            raise refuse("invalid-expand", f"invalid expansion variable {variable!r}", values.place)
        _check_named_binding(variable, "an expand column", values.place)
        if isinstance(values.value, dict):
            position = value_position(alternatives, values)
            kinds = values.value.keys() & RULE_KINDS
            if len(kinds) != 1:
                raise refuse("selection-kind", "a grouped column requires one selection kind", values.place)
            if missing := set(names(position["required_options"])) - values.value.keys():
                raise refuse("presence", f"a grouped column requires {min(missing)}", values.place)
            options = mapping(position["options"])
            group_by = values.value["group_by"]
            _check_scalar(expand(mapping(options["group_by"])), "", "group_by", group_by, "grouped column")
            target = next(iter(kinds))
            assert isinstance(group_by.value, str)
            field_read = condition_path(target, group_by.value)
            if not field_read.alternatives and group_by.value not in derived(target):
                raise refuse(
                    "invalid-condition",
                    f"{target} has no field {group_by.value!r}",
                    group_by.place,
                    elements=(group_by.value,),
                )
            columns[variable] = _reference(
                values, "grouped column", root=root, options=options, target=target
            )
            continue
        if not isinstance(values.value, tuple):
            raise refuse("invalid-expand", f"expected a list of values for {variable!r}", values.place)
        for item in values.value:
            value = item.value
            if expansion_coordinate(value) is None:
                item_schema = mapping(value_position(alternatives, values)["item"])
                raise refuse(
                    cast(str, item_schema["refusal"]),
                    f"invalid expansion coordinate {plain_value(item)!r}",
                    item.place,
                )
        columns[variable] = values
    remember_authored(entry)
    return replace(entry, value={**body, "vars": replace(variables, value=columns)}, agreement="expansion")


def _check_writable(spec: Cells, value: Entry, label: str) -> None:
    if spec.get("read_as") == "refused":
        rule = cast(str, spec["refusal"])
        raise refuse(rule, f"{label} may not be written", value.place)


_WRITING_HOLDERS: ContextVar[tuple[str, ...] | None] = ContextVar("_WRITING_HOLDERS", default=None)


def _declared_start(scope: object, target: str) -> bool:
    holders = _WRITING_HOLDERS.get()
    return (
        address_start(
            scope,
            target,
            ((kind, True) for kind in (holders or ())),
            deferred=True if holders is None and scope != "root" else None,
        )
        is None
    )


def address_key(key: str, position: Cells, place: Place, *, root: bool) -> str:
    """Read a key in its declared position; a free key keeps its spelling."""
    if position.get("con") not in {"Ref", "Sel"}:
        return key
    absolute, steps = address_parts(Entry(key, place), "map key")
    return address_text((absolute and not root, steps))


def scoped_map_key(key: str, position: Cells, place: Place) -> str:
    if not isinstance(cast(object, key), str) or position.get("con") not in {"Ref", "Sel"}:
        return key
    target = str(position.get("target", "")).split(".")[-1]
    return address_key(key, position, place, root=_declared_start(position.get("scope"), target))


def received_reference(kind: str, key: str, value: Entry, label: str) -> Entry:
    rule = receiver(kind, key)
    if rule is None:
        return _reference(value, label)
    root = _declared_start(rule.scope, rule.target)
    normalized = _reference(value, label, root=root, target=rule.target)
    agreement = rule.agreement
    if agreement == "reference" and isinstance(value.value, dict):
        agreement = "selection"
    return replace(normalized, agreement=agreement)


def substituted_field(
    kind: str,
    key: str,
    value: Entry,
    label: str,
) -> Entry:
    """Type a supplying value in the receiving record's scope."""
    token = _WRITING_HOLDERS.set(None)
    try:
        if "." in key:
            steps = field_steps(key)
            for depth in range(1, len(steps)):
                parent = ".".join(steps[:depth])
                _check_writable(field_spec(kind, parent), value, parent)
            return _typed_value(kind, key, value, label, field_spec(kind, key))
        problems: list[Refusal] = []
        record = _record(Entry({key: value}, value.place), kind, label, refusals=problems)
        if problems:
            raise Refused(problems)
        return fields(record, label)[key]
    finally:
        _WRITING_HOLDERS.reset(token)


_WRITTEN_OTHERWISE = {
    ("failures", "expand_groups"): (
        "Only what a set names fails, not the domains around it. For a shared risk write domains: <address>, "
        "and for one port alone links: <address>. In place of any: 1 over links, write a mode for each "
        "link. Its weight is the weight_by value of the link, or 1 without weight_by, and its failures are "
        "the failure domains that hold the link, or the link itself if there are none"
    )
}


def _unknown_word(
    rule: str, message: str, word: str, known: Iterable[str], place: Place, kind: str = ""
) -> Refused:
    if advice := _WRITTEN_OTHERWISE.get((kind, word)):
        return Refused((Refusal(rule, f"{message}. {advice}", (place,), args={"name": word}),))
    closest = get_close_matches(word, sorted(known), n=1, cutoff=0.85)
    args = {"name": word}
    if closest:
        args["suggestion"] = closest[0]
        message += f". Did you mean {closest[0]!r}?"
    return Refused((Refusal(rule, message, (place,), args=args),))


def _field_words(kind: str) -> set[str]:
    schema = kind_cells("links" if kind == "link_members" else kind)
    known = {
        *mapping(schema.get("fields", {})),
        *mapping(schema.get("refers", {})),
        *HOLDS.get(kind, ()),
        *(field for field in generic_fields() if field_spec(kind, field)),
    }
    return {
        name
        for name in known
        if field_spec(kind, name).get("read_as") != "refused"
        and (kind not in CONTAINERS or name in HOLDS[kind])
        and (name not in HOLDS["blueprints"] or name in HOLDS.get(kind, ()) or kind not in KINDS)
    }


def _record(
    entry: Entry,
    kind: str,
    label: str,
    *,
    in_blueprint: bool = False,
    refusals: list[Refusal],
    overlay: bool = False,
) -> Entry:
    normalized: dict[str, Entry] = {}
    if kind_cells(kind).get("holds_like") == "instance":
        for key, value in expanded_fields(entry, label):
            _agree(normalized, key, replace(value, agreement="blueprint-field"))
        return replace(entry, value=normalized)
    for key, value in expanded_fields(entry, label):
        try:
            spec = field_spec(kind, key)
            if not spec and key not in HOLDS.get(kind, ()) and kind_cells(kind):
                raise _unknown_word(
                    UNDECLARED_KEY_REFUSAL,
                    f"{label}: undeclared field {key!r}",
                    key,
                    _field_words(kind),
                    value.place,
                    kind,
                )
            if kind in CONTAINERS and key not in HOLDS[kind]:
                raise refuse("invalid-holder", f"{label} cannot hold {key}", value.place)
            if (
                kind in KINDS
                and key in HOLDS["blueprints"]
                and key not in HOLDS.get(kind, ())
                and not (
                    address_position(spec)
                    and isinstance(value.value, dict)
                    and value.value.keys() <= {key, *_SELECTION_KEYS}
                )
                and not is_reference(value, key)
            ):
                if (
                    key == "links"
                    and address_position(spec)
                    and isinstance(value.value, dict)
                    and "from" in value.value
                ):
                    raise selection_from_refusal(value.value, takes_links=True)
                raise refuse("invalid-holder", f"{label} cannot hold {key}", value.place)
            if in_blueprint and value.value == "required" and key not in {"blueprint", "attrs", "params"}:
                _agree(normalized, key, replace(value, agreement="required"))
                continue
            if key in HOLDS.get(kind, ()):
                if kind in CONTAINERS or not is_reference(value, key):
                    outer = _WRITING_HOLDERS.get()
                    holders = () if kind in CONTAINERS else (kind, *(outer or ()))
                    value = _named(value, key, in_blueprint=in_blueprint, refusals=refusals, holders=holders)
                    value = replace(value, agreement="holding")
                elif not isinstance(value.value, (str, tuple, dict)) or key in mapping(
                    kind_cells(kind).get("refers", {})
                ):
                    value = received_reference(kind, key, value, f"{label} {key}")
                else:
                    raise refuse(
                        "missing-rule",
                        "a holding key holds records by name: a list, an address or a map with `match` "
                        "names no record here. Write each held record under its name, "
                        "or use a domain to group records that exist",
                        value.place,
                        missing_rule="a reference under a holding key",
                    )

            else:
                if spec.get("required") and spec.get("beside_expand"):
                    count_label = f"{label} {key}" if label == "parameter" else f"{label}: {key}"
                    value = check_count(value, count_label, in_blueprint)
                elif spec.get("compare") == "expansion":
                    if overlay:
                        raise refuse(
                            "invalid-expand", "a keyed member record cannot declare expand", value.place
                        )
                    value = _expand(value, spec, root=_WRITING_HOLDERS.get() == ())
                else:
                    value = _typed_value(kind, key, value, label, spec, in_blueprint=in_blueprint)
            if key == "params" and isinstance(value.value, dict):
                if in_blueprint:
                    value = _parameter_gaps(value)
                value = replace(
                    value,
                    value={
                        name: parameter_statement(name, item)
                        for name, item in fields(value, "params").items()
                    },
                )
            _agree(normalized, key, value)
        except Refused as error:
            refusals.extend(error.refusals)
    return replace(entry, value=normalized)


def failure_shape(
    body: Mapping[str, Entry], role: Cells, place: Place, label: str, *, inline: bool = False
) -> list[Refusal]:
    needs = names(role["requires"])
    issues: list[Refusal] = []
    policy_fields = role_states("failures", "policy")
    if role["role"] == "group":
        for name in sorted(body.keys() - generic_fields().keys() - HOLDS["failures"]):
            issues.append(
                Refusal(
                    "rule-refused",
                    "a group holds records: write the policy beside its sets, "
                    "or its sets inline in its modes",
                    (body[name].place,),
                )
            )
    elif role["role"] == "policy":
        for name in sorted(body.keys() - policy_fields - HOLDS["failures"]):
            issues.append(
                Refusal(
                    "rule-refused",
                    f"{label} cannot state {name}. Move it to a failure set in a mode's failures list",
                    (body[name].place,),
                )
            )
    if "one_selection" in needs and len(body.keys() & set(relation_fields("failures"))) != 1:
        issues.append(
            Refusal("presence", f"{label} requires one of nodes, links, domains or physical", (place,))
        )
    if "one_pick_or_singleton" in needs:
        if "from" in body and "links" not in body:
            issues.append(
                Refusal("wrong-kind", "Write from only with a selection of links", (body["from"].place,))
            )
        picks = sorted(body.keys() & set(names(role["picks"])))
        if len(picks) > 1:
            issues.append(
                Refusal(
                    "rule-refused",
                    f"{label}: write only one of any or probability",
                    (place,) if inline else tuple(body[name].place for name in picks),
                )
            )
        weight = body.get("weight_by")
        any_pick = body.get("any")
        if weight is not None and (any_pick is None or any_pick.value == "all"):
            issues.append(Refusal("rule-refused", "write weight_by with any: k", (weight.place,)))
    return issues


def _spec_shape(spec: Cells, value: object) -> bool:
    constructor = spec.get("con")
    if constructor in {"Ref", "Sel"}:
        return (
            isinstance(value, str)
            or (
                isinstance(value, dict)
                and bool(cast(dict[str, Entry], value).keys() & (_MODEL_FIELDS | _SELECTION_KEYS))
            )
            or isinstance(value, tuple)
        )
    scalar = spec.get("type")
    if scalar and isinstance(value, str) and _variable_name(value) and spec.get("binding") != []:
        return True
    if scalar == "flag":
        return isinstance(value, bool)
    if scalar in {"number", "integer"}:
        return type(value) in (int, float, Fraction)
    if scalar in {"text", "name", "path", "enum"}:
        return isinstance(value, str)
    return True


def _record_shape(spec: Cells, raw: dict[str, Entry]) -> bool:
    candidates = mapping(spec.get("fields", {}))
    return raw.keys() <= candidates.keys() and all(
        value.agreement == "required" or _spec_shape(expand(mapping(candidates[key])), value.value)
        for key, value in raw.items()
    )


def _shape(spec: Cells, value: Entry) -> str:
    raw = value.value
    if not isinstance(raw, dict) and (otherwise := spec.get("otherwise")):
        return cast(str, otherwise)
    if isinstance(raw, str):
        return "string"
    if isinstance(raw, tuple):
        return "list"
    if isinstance(raw, bool):
        return "flag"
    if isinstance(raw, (int, float, Fraction)):
        return "number"
    for alternative in cast(list[Cells], spec["alternatives"]):
        shape = alternative["shape"]
        if shape == "map_values" and raw.keys() & {"values", "every", "period", "start"}:
            return "map_values"
        if shape == "map_spec":
            if _record_shape(expand(mapping(alternative["type"])), raw):
                return "map_spec"
        if shape == "map_by_end":
            choice = expand(mapping(alternative["type"]))
            item = expand(mapping(choice["value"]))
            if all(
                value.agreement == "required"
                or isinstance(value.value, dict)
                and _record_shape(item, value.value)
                for value in raw.values()
            ):
                return "map_by_end"
        if shape == "map_table" and "table" in raw:
            return "map_table"
        if shape == "map_selector" and raw.keys() & (_MODEL_FIELDS | _SELECTION_KEYS):
            return "map_selector"
    return "map"


def value_position(spec: Cells, value: Entry) -> Cells:
    if spec.get("con") != "OneOf":
        return spec
    return _alternative_position(spec, _shape(spec, value))


def _alternative_position(spec: Cells, shape: str) -> Cells:
    for alternative in cast(list[Cells], spec["alternatives"]):
        if alternative["shape"] == shape:
            return expand(mapping(alternative["type"]))
    return {}


def equipment_leaves(
    position: Cells, entry: Entry, path: tuple[str, ...] = (), *, records: bool = False
) -> Iterator[tuple[tuple[str, ...], Entry, Cells]]:
    if position.get("con") == "OneOf":
        alternatives = cast(list[Cells], position["alternatives"])
        chosen = next((part for part in alternatives if part["shape"] == entry.alternative), None)
        position = value_position(position, entry) if chosen is None else expand(mapping(chosen["type"]))
    if equipment_reference(position):
        yield path, entry, position
    elif position.get("con") == "Record" and isinstance(entry.value, dict):
        if records and "requires_sibling" in position:
            yield path, entry, position
        fields = mapping(position.get("fields", {}))
        for key, child in entry.value.items():
            if key in fields:
                yield from equipment_leaves(
                    expand(mapping(fields[key])), child, (*path, key), records=records
                )
    elif position.get("con") == "Map" and isinstance(entry.value, dict):
        item = expand(mapping(position["value"]))
        for key, child in entry.value.items():
            yield from equipment_leaves(item, child, (*path, key), records=records)


def common_position(positions: list[tuple[str, Cells]], value: Entry) -> tuple[str, Cells] | None:
    """Construct a common form from the registry cells at reached positions."""
    specs = [position for _, position in positions]
    if not specs:
        return None

    def consensus(alternatives: list[Cells], entry: Entry) -> Cells:
        selected = [value_position(spec, entry) for spec in alternatives]
        if not all(selected):
            return {"con": "Authored"}
        keys = {
            "con",
            "use",
            "compare",
            "order",
            "combine",
            "scope",
            "target",
            "read_as",
            "key",
            "length",
        }
        candidates = [{key: cell for key, cell in part.items() if key in keys} for part in selected]
        common = common_cells(candidates)
        if not common:
            return {"con": "Authored"}
        result = dict(common)
        compare = {spec.get("compare") for spec in alternatives}
        if len(compare) != 1:
            return {"con": "Authored"}
        (choice,) = compare
        if choice is not None:
            result["compare"] = choice
        if isinstance(entry.value, dict) and result.get("con") in {"Record", "Map", "Free"}:
            result["form_children"] = {
                name: consensus([child_field(part, name) for part in selected], item)
                for name, item in entry.value.items()
            }
        if isinstance(entry.value, tuple) and result.get("con") == "Seq":
            item_specs = [expand(mapping(part["item"])) for part in selected]
            result["form_items"] = tuple(consensus(item_specs, item) for item in entry.value)
            result["item"] = common_cells(item_specs)
        return result

    if len(positions) == 1:
        (position,) = positions
        return position
    common = consensus(specs, value)
    return None if common.get("con") == "Authored" else ("", common)


def _typed_value(
    kind: str,
    key: str,
    value: Entry,
    label: str,
    spec: Cells,
    *,
    in_blueprint: bool = False,
    keep_operand_spelling: bool = False,
) -> Entry:
    _check_writable(spec, value, key)
    if value.agreement == "required":
        return value
    if in_blueprint and value.value == "required":
        return replace(value, agreement="required")
    if spec.get("read_as") == "generic":
        if kind in view_sections():
            text_tree(value)
        return value
    if spec.get("type") == "text" and spec.get("target") == "questions":
        if not isinstance(value.value, str):
            raise refuse(
                "invalid-question", "Write one producing placement address in forwarding.from", value.place
            )
        if _variable_name(value.value):
            return value
        try:
            return replace(_reference(value, key, target="questions"), agreement="written-reference")
        except Refused as error:
            raise refuse(
                "invalid-question", f"{label} {key}: write a question address", value.place
            ) from error
    constructor = spec.get("con")
    if constructor == "Free":
        return _attributes(value, in_blueprint=in_blueprint)
    if constructor == "Opaque":
        text_tree(value)
        return replace(value, agreement="opaque")
    if spec.get("use") == "Condition":
        return _condition(value)
    if constructor == "OneOf":
        shape = _shape(spec, value)
        if position := _alternative_position(spec, shape):
            typed = _typed_value(kind, key, value, label, position, in_blueprint=in_blueprint)
            return replace(typed, alternative=shape)
        if isinstance(value.value, str) and _variable_name(value.value):
            return value
        raise refuse("type", f"{label} {key}: invalid value shape {shape}", value.place)
    if constructor in {"Ref", "Sel"}:
        if spec.get("target") == "blueprints":
            if not isinstance(value.value, str) or not valid_name(value.value):
                raise refuse("type", f"{label} must name a blueprint", value.place)
            return value
        target = spec.get("target")
        targets = names(cast(object, target)) if isinstance(target, list) else (cast(str, target),)
        targets = tuple(name.split(".")[-1] for name in targets)
        rule = receiver(kind, key)
        options: Cells | None = None
        if isinstance(value.value, (dict, tuple)):
            options = mapping(spec.get("options", selection_options()))
            selector = mapping(spec.get("selector", {}))
            if selector.get("read_as") == "refused":
                stem = key.rsplit(".", 1)[-1]
                detail = f"a selection in {stem}" if stem == "prefer" else f"a selection as a {stem} entry"
                raise refuse(
                    "missing-rule",
                    f"{detail}: name each entry by its address",
                    value.place,
                    missing_rule=detail,
                )
        if isinstance(value.value, dict):
            selectors = set(targets)
            assert options is not None
            problems: list[Refusal] = []
            if "links" in selectors and full_link_reference(value):
                wire = _reference(value, label, root=spec.get("scope") == "root", target="links")
                return replace(wire, agreement=rule.agreement) if rule is not None else wire
            if "from" in value.value:
                raise selection_from_refusal(value.value, takes_links="links" in selectors)
            bad = value.value.keys() - (selectors | options.keys())
            for name in bad:
                if not isinstance(cast(object, name), str):
                    try:
                        text_key(name, value.value[name].place)
                    except Refused as error:
                        problems.extend(error.refusals)
            unknown = sorted(name for name in bad if isinstance(cast(object, name), str))
            if unknown:
                name = unknown[0]
                problems.append(
                    Refusal(
                        "unknown-key",
                        f"{label} {key}: invalid selection key {name!r}",
                        (value.value[name].place,),
                    )
                )
            if problems:
                raise Refused(problems)
        root = _declared_start(spec.get("scope"), (targets[0] if len(targets) == 1 else ""))
        resolved_kind = "" if rule is None else rule.target
        read = _reference(
            value,
            f"{label} {key}",
            root=root and not keep_operand_spelling and not in_blueprint,
            options=options,
            target=resolved_kind,
        )
        if rule is not None:
            return replace(read, agreement=rule.agreement)
        return replace(read, agreement="written-reference")
    if constructor == "Seq":
        items = value.value
        length = spec.get("length")
        if spec.get("singleton") and not isinstance(items, tuple):
            remember_authored(value)
            items = (value,)
        if not isinstance(items, tuple) or (length is not None and length != len(items)):
            if kind == "results" and key in {"forwarding", "forwarding.next_hops", "case.circuits"}:
                example = {
                    "forwarding": "[{node, domain, destination, next_hops}]",
                    "forwarding.next_hops": "[{link: ab, weight: 1}]",
                    "case.circuits": "[{link: ab, carriers: {carrier: 1}}]",
                }[key]
                raise refuse("type", f"Write {key} as a list, for example {example}", value.place)
            message = (
                f"{label} {key} must have two addresses" if length == 2 else f"{label} {key} requires a list"
            )
            raise refuse("type", message, value.place)
        item = expand(mapping(spec["item"]))
        # Ordered, resolved references to simple names already have their
        # final spelling. The sequence schema still determines agreement.
        if (
            item.get("con") == "Ref"
            and item.get("read_as") == "resolved"
            and item.get("scope") == "holder"
            and spec.get("order") == "kept"
            and not in_blueprint
            and NAMED_VALUES.get() is None
            and (destination := receiver(kind, key)) is not None
            and destination.agreement in {"ends", "reference"}
            and all(
                isinstance(part.value, str)
                and valid_name(part.value)
                and not part.suppliers
                and not part.others
                for part in items
            )
        ):
            literal = tuple(
                Entry(
                    part.value,
                    part.place,
                    (False, ((cast(str, part.value), None),)),
                    agreement=destination.agreement,
                )
                for part in items
            )
            if end_position(spec):
                return replace(value, value=literal, ends=True)
            return replace(value, value=literal, agreement=destination.agreement)
        if (
            spec.get("compare") == "ends"
            and item.get("con") in {"Ref", "Sel"}
            and item.get("read_as") == "resolved"
            and all(isinstance(child.value, str) for child in items)
        ):
            address_label = f"{label} {key}"
            root_scope = item.get("scope") == "root"
            addresses: list[Entry] = []
            for child in items:
                child, (absolute, steps) = _read_named_pattern(
                    child, address_parts(child, address_label), address_label
                )
                addresses.append(replace(child, address=(root_scope or absolute, steps), agreement="ends"))
            return replace(value, value=tuple(addresses), ends=True)
        normalized = tuple(
            _typed_value(
                kind,
                key,
                child,
                label,
                item,
                keep_operand_spelling=(
                    in_blueprint
                    or keep_operand_spelling
                    or mapping(spec.get("column", {})).get("form") == "ordered_relation"
                ),
            )
            for child in items
        )
        if end_position(spec):
            return replace(value, value=normalized, ends=True)
        if spec.get("order") == "ignored":
            remember_authored(value)
            normalized = tuple(sorted(normalized, key=lambda item: number_repr(plain_value(item))))
        if spec.get("combine") == "deferred_union":
            return replace(value, value=normalized, agreement="union")
        if address_position(spec):
            rule = receiver(kind, key)
            return replace(value, value=normalized, agreement=rule.agreement if rule else "written-reference")
        return replace(value, value=normalized)
    if constructor in {"Record", "Map"}:
        if kind == "results" and key == "forwarding.next_hops" and not isinstance(value.value, dict):
            raise refuse(
                "type", "Write each next hop as a link reference, for example {link: ab}", value.place
            )
        if kind == "results" and key == "model" and not isinstance(value.value, dict):
            raise refuse("type", "Write model as {digest: ...}, with optional producer", value.place)
        body = fields(value, f"{label} {key}")
        children: dict[str, Entry] = {}
        items = expanded_fields(value, f"{label} {key}") if constructor == "Record" else body.items()
        key_position: Cells = expand(mapping(spec["key"])) if constructor == "Map" else {}
        for child, written in items:
            if not isinstance(cast(object, child), str) and not numeric_key(key_position):
                text_key(child, written.place)
            position = child_field(spec, child) if constructor == "Record" else expand(mapping(spec["value"]))
            child_path = f"{key}.{child}" if constructor == "Record" else key
            if UNDECLARED_KEY_REFUSAL and not position:
                if kind == "health" and key == "require":
                    raise refuse(
                        UNDECLARED_KEY_REFUSAL,
                        f"{label}: a policy judges which elements are up, not {child}. Write min_up or "
                        "min_passing in require. A question bounds traffic, and a gate can name it",
                        written.place,
                    )
                candidates = (
                    name
                    for name in mapping(spec.get("fields", {}))
                    if child_field(spec, name).get("read_as") != "refused"
                )
                raise _unknown_word(
                    UNDECLARED_KEY_REFUSAL,
                    f"{label}: undeclared field {child_path!r}",
                    child,
                    candidates,
                    written.place,
                    kind,
                )
            written_key = scoped_map_key(child, key_position, written.place)
            key_address = None
            if key_position.get("con") in {"Ref", "Sel"} and "$" in written_key:
                key_entry = Entry(written_key, written.place)
                key_entry, key_address = _read_named_pattern(
                    key_entry, address_parts(key_entry, "map key"), "map key", key=True
                )
                written_key = cast(str, key_entry.value)
            typed = (
                written
                if spec.get("defining") and key_position.get("type") == "path"
                else _typed_value(kind, child_path, written, label, position, in_blueprint=in_blueprint)
            )
            if key_address is not None:
                typed = replace(typed, key_address=key_address)
            _agree(children, written_key, typed)
        if constructor == "Record":
            for child, position in mapping(spec.get("fields", {})).items():
                required_position = expand(mapping(position))
                other = required_position.get("required_without")
                needed = (
                    other not in children if isinstance(other, str) else required_position.get("required")
                )
                if child not in children and needed:
                    message = f"{label} {key} must state {child}"
                    if other == "as_path_prepend":
                        message += ", or as_path_prepend under bgp"
                    if required_position.get("con") == "Seq":
                        message += f". Write {child}: [] for an empty list"
                    raise refuse("presence", message, value.place)
        if spec.get("use") in {"ScaleSeries", "SigmaSeries"}:
            series, every, period = (children.get(part) for part in ("values", "every", "period"))
            if series is not None and series.value == ():
                raise refuse("range", f"{label} {key} requires at least one value", series.place)
            if (
                series is not None
                and isinstance(series.value, tuple)
                and every is not None
                and isinstance(every.value, (int, float, Fraction))
                and period is not None
                and isinstance(period.value, (int, float, Fraction))
                and len(series.value) * model_number(every.value) != model_number(period.value)
            ):
                raise refuse("range", f"{label} {key}: period must equal len(values) × every", period.place)
        if (role := spec.get("role")) is not None and isinstance(record_kind := spec.get("kind"), str):
            role_spec = record_role(record_kind, children, False, name=cast(str, role))
            if record_role(record_kind, children, False)["role"] != role:
                raise refuse(
                    "wrong-kind",
                    "write a failure set's address or an inline set in a mode",
                    value.place,
                )
            if issues := failure_shape(
                children, role_spec, value.place, f"inline failure {role}", inline=True
            ):
                raise Refused(issues)
        return replace(value, value=children)
    if isinstance(value.value, str):
        _literal_data(value)
    return _check_scalar(spec, kind, key, value, label)


def _selection_read(value: Entry, keys: tuple[str, ...]) -> Place | None:
    if isinstance(value.value, dict):
        if any(key in value.value for key in keys):
            return value.place
        for item in value.value.values():
            if place := _selection_read(item, keys):
                return place
    elif isinstance(value.value, tuple):
        for item in value.value:
            if place := _selection_read(item, keys):
                return place
    return None


def _check_scalar(spec: Cells, kind: str, key: str, value: Entry, label: str) -> Entry:
    raw = value.value
    if isinstance(raw, str) and _variable_name(raw):
        return value
    scalar = spec.get("type")
    if scalar == "sha256":
        if not isinstance(raw, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", raw):
            raise refuse(
                "type",
                f"{label} {key}: write sha256: followed by 64 lowercase hexadecimal digits",
                value.place,
            )
        return value
    if scalar == "digest_value":
        text_tree(value)
    if scalar == "integer" and spec.get("out_of_range") == "missing-rule":
        whole_label = f"{label} {key}" if label == "parameter" else f"{label}: {key}"
        return _whole_number(value, key, whole_label)
    if scalar in {"integer", "number"}:
        seed_hint = (
            "write seed as a whole number of 0 or more" if kind == "questions" and key == "seed" else None
        )
        if seed_hint is not None and not (
            isinstance(raw, (int, float, Fraction))
            and not isinstance(raw, bool)
            and model_number(raw).denominator == 1
        ):
            raise refuse("type", seed_hint, value.place)
        _check_number(value, f"{label} {key}")
        assert isinstance(raw, (int, float, Fraction))
        bounds = mapping(spec.get("range", {}))
        # Decimal conversion cannot change the sign of a finite model number.
        if scalar == "number" and bounds == {"min": 0} and raw >= 0:
            return value
        number = model_number(raw)
        low = cast(int | float, bounds.get("min", float("-inf")))
        high = cast(int | float, bounds.get("max", float("inf")))
        exclusive = bounds.get("min_exclusive", False)
        if (
            not low <= number <= high
            or exclusive
            and number == low
            or scalar == "integer"
            and number.denominator != 1
        ):
            if seed_hint is not None:
                raise refuse("range", seed_hint, value.place)
            limit = (
                f"a whole number from {low} to {high}"
                if scalar == "integer" and "min" in bounds and "max" in bounds
                else f"a whole number of at least {low}"
                if scalar == "integer" and low > 0
                else "a whole nonnegative number"
                if scalar == "integer"
                else f"a number above {low} and at most {high}"
                if exclusive and "max" in bounds
                else f"a number from {low} to {high}"
                if "min" in bounds and "max" in bounds
                else "a finite positive number"
                if exclusive and low == 0
                else "a nonnegative number"
                if low == 0
                else f"a number of at least {low}"
            )
            raise refuse("range", f"{label} {key} must be {limit}", value.place)
        if scalar == "integer" and isinstance(raw, (float, Fraction)):
            whole_label = f"{label} {key}" if label == "parameter" else f"{label}: {key}"
            return _whole_number(value, key, whole_label)
    elif scalar == "flag" and not isinstance(raw, bool):
        raise refuse("type", f"{label} {key} must be a boolean", value.place)
    elif scalar == "enum":
        allowed = names(spec["allowed"])
        if isinstance(raw, str) and raw in allowed:
            return value
        stated = number_repr(plain_value(value))
        message = (
            f"{label}: undeclared question type {stated}"
            if kind == "questions" and key == "type"
            else f"{label} {key}: invalid value {stated}"
        )
        if isinstance(raw, str):
            message += ". Write one of: " + ", ".join(allowed)
        rule = cast(str, spec.get("refusal", "type"))
        raise refuse(rule, message, value.place, missing_rule=message if rule == "missing-rule" else None)
    elif scalar == "share" and not (isinstance(raw, str) and _SHARE.fullmatch(raw) and share(raw) <= 1):
        raise refuse(
            "type",
            f"{label} {key}: write a whole number, or a share from 0% to 100% such as 75%",
            value.place,
        )
    elif scalar in {"path", "text", "name"} and not isinstance(raw, str):
        raise refuse("type", f"{label} {key} must be text", value.place)
    return value


def projected_path(kind: str, root: str, value: RecordValue, steps: tuple[str, ...]) -> RecordValue | None:
    position = field_spec(kind, root)
    if position.get("con") != "OneOf":
        for step in steps:
            if not isinstance(value, Mapping) or step not in value:
                return None
            value = value[step]
        return value
    place = Place("<column>")
    entry = producer_entry(value, place, [])
    for step in steps:
        selected = value_position(position, entry)
        position = child_field(selected, step)
        if not position or not isinstance(entry.value, dict) or step not in entry.value:
            return None
        entry = entry.value[step]
    return plain_value(entry)


def supplied_value(kind: str, key: str, value: Entry, position: Cells) -> Entry:
    return _typed_value(kind, key, value, "bound value", position)


def blueprint_field_path(path: tuple[str, ...]) -> bool:
    """Allow a marked blueprint gap on a record or in its facet."""
    return len(path) >= 2


def assignment_leaves(entry: Entry, kind: str, prefix: str = "") -> Iterator[tuple[str, Entry]]:
    for key, value in fields(entry, "set").items():
        path = f"{prefix}.{key}" if prefix else key
        position = field_spec(kind, path)
        tag_map = field_spec(kind, field_steps(path)[0]).get("con") == "Free"
        if (
            isinstance(value.value, dict)
            and value.value
            and (tag_map or position.get("con") == "Record" and position.get("override") != "whole")
            and all(isinstance(cast(object, name), str) for name in value.value)
        ):
            yield from assignment_leaves(value, kind, path)
        else:
            yield path, value


DIRECTIONAL_FIELDS = frozenset({"capacity", "metric", "delay"})


def direction_key_variables(body: Mapping[str, Entry]) -> set[str]:
    """Names used as address variables in sending-end map keys."""
    variables: set[str] = set()
    for name in sorted(DIRECTIONAL_FIELDS):
        if (value := body.get(name)) is not None and isinstance(value.value, dict):
            for key, entry in value.value.items():
                if entry.key_address is not None:
                    variables.update(referenced_variables(Entry(key, entry.place, entry.key_address)))
    return variables


def _symmetric_end_captures(entry: Entry) -> Iterator[str]:
    if entry.ends:
        # A predicate on an unordered pair can capture from either end.
        for name, role, _ in binding_uses(entry):
            if role == "index":
                yield name
        return
    raw = entry.value
    for child in raw.values() if isinstance(raw, dict) else raw if isinstance(raw, tuple) else ():
        yield from _symmetric_end_captures(child)


def _rule(entry: Entry) -> Entry:
    body = text_map(entry, "rule")
    for special in sorted(body.keys() & _RULE_FIELDS.keys() - {"selector", "set", "expand", "match"}):
        _check_writable(mapping(_RULE_FIELDS[special]), body[special], special)
    not_said = mapping(_RULE_SELECTOR["not_said_keys"])
    for key, value in body.items():
        if key in names(not_said["keys"]):
            missing = f"selecting {key} in a rule"
            raise refuse(cast(str, not_said["refusal"]), missing, value.place, missing_rule=missing)
        if key not in RULE_KINDS and key not in _RULE_FIELDS.keys() - {"selector"}:
            raise _unknown_word(
                "unknown-key",
                f"undeclared rule key {key!r}",
                key,
                (RULE_KINDS - set(names(not_said["keys"])))
                | {
                    candidate
                    for candidate, cells in _RULE_FIELDS.items()
                    if candidate != "selector" and mapping(cells).get("read_as") != "refused"
                },
                value.place,
            )
    kinds = body.keys() & RULE_KINDS
    if len(kinds) != 1:
        raise refuse("selection-kind", "a rule must write one selection kind", entry.place)
    kind = next(iter(kinds))
    setting = body.get("set")
    if setting is None:
        raise refuse("presence", "a rule must state set", entry.place)
    selection_token = _RULE_SELECTION.set(True)
    try:
        selector = _reference(
            replace(entry, value={key: body[key] for key in (kind, "match") if key in body}),
            "rule selection",
            root=True,
            target=kind,
        )
    finally:
        _RULE_SELECTION.reset(selection_token)
    normalized: dict[str, Entry] = {}
    for key, value in expanded_fields(setting, "rule set"):
        spec = field_spec(kind, key)
        if not spec and key not in HOLDS.get(kind, ()) and key not in derived(kind):
            known = (
                name
                for name in _field_words(kind)
                if not field_spec(kind, name).get("defining")
                and (name not in HOLDS.get(kind, ()) or address_position(field_spec(kind, name)))
                and kind_cells(kind).get("authority") != "producer"
            )
            raise _unknown_word(
                "unknown-key", f"undeclared {kind} field {key!r}", key, known, value.place, kind
            )
        computed = key in derived(kind) and (not spec or spec.get("read_as") == "refused")
        if spec.get("defining") or computed or kind_cells(kind).get("authority") == "producer":
            refused = (
                value
                if spec.get("defining") or computed
                else next(assignment_leaves(replace(setting, value={key: value}), kind))[1]
            )
            raise refuse(SETTABLE_REFUSAL, f"{key} may not be set by a rule", refused.place)
        if key in HOLDS.get(kind, ()) and not address_position(spec) and not is_reference(value, key):
            raise refuse("not-settable", "a rule makes no records", value.place)
        value = _typed_value(kind, key, value, "rule set", spec)
        _agree(normalized, key, value)
    result = {**fields(selector, "rule selection"), "set": replace(setting, value=normalized)}
    columns: set[str] = set()
    if expansion := body.get("expand"):
        result["expand"] = _expand(expansion, expand(mapping(_RULE_FIELDS["expand"])), root=True)
        columns.update(fields(fields(result["expand"], "expand")["vars"], "expansion columns"))
    selectors: dict[str, list[Place]] = {}
    captured: set[str] = set()
    for name, role, place in binding_uses(selector):
        if role == "address" and name not in columns:
            raise refuse(
                "unbound-variable",
                f"unbound variable ${name} in a step name. "
                "Define it in `vars` or bind it in an `expand.vars` column",
                place,
            )
        selectors.setdefault(name, []).append(place)
        if role in {"address", "index"}:
            captured.add(name)
    used: set[str] = set()
    for path, value in assignment_leaves(result["set"], kind):
        for name, role, place in binding_uses(value):
            used.add(name)
            if name in columns:
                require_binding_role("column", role, place, name)
            elif name in captured:
                require_binding_role("selection_variable", role, place, name)
            elif not (kind == "links" and path in DIRECTIONAL_FIELDS and role in {"index", "address"}):
                raise refuse(
                    "unbound-variable",
                    f"unbound variable ${name}. Define it in `vars` or bind it in an `expand.vars` column",
                    place,
                )
    paired: set[str] = set(_symmetric_end_captures(selector)) if selectors else set()
    for name, places in selectors.items():
        if name not in columns and name not in used and name not in paired and len(places) == 1:
            raise refuse("unbound-variable", f"${name} is written only once", places[0])
    remember_authored(entry)
    return replace(entry, value=result)


def normalize_document(entry: Entry, refusals: list[Refusal], *, library: bool = False) -> Entry:
    sections: dict[str, Entry] = {}
    for key, value in fields(entry, "document").items():
        try:
            key = text_key(key, value.place)
            if library and key not in LIBRARY_SECTIONS:
                raise _unknown_word(
                    str(LIBRARY["refusal"]),
                    f"undeclared library section {key!r}",
                    key,
                    LIBRARY_SECTIONS,
                    value.place,
                )
            if key not in TOP_LEVEL:
                raise _unknown_word("unknown-key", f"undeclared section {key!r}", key, TOP_LEVEL, value.place)
            if key == "rules":
                if not isinstance(value.value, tuple):
                    raise refuse("type", "rules must be a list", value.place)
                rules: list[Entry] = []
                for item in value.value:
                    try:
                        rules.append(_rule(item))
                    except Refused as error:
                        refusals.extend(error.refusals)
                sections[key] = replace(value, value=tuple(rules), agreement="rules")
            elif key in CONTAINERS or key == "units":
                sections[key] = _record(value, key, key, refusals=refusals)
            elif key == "vars":
                sections[key] = value
            else:
                sections[key] = _named(value, key, refusals=refusals)
        except Refused as error:
            refusals.extend(error.refusals)
    return replace(entry, value=sections)


def address_parts(entry: Entry, label: str) -> AddressParts:
    address = entry.value
    if not isinstance(address, str):
        raise refuse("type", f"{label} must name an address", entry.place)
    return address.startswith("/"), tuple(
        _step(step, entry, label) for step in address.removeprefix("/").split("/")
    )


AddressOrder = tuple[tuple[str, tuple[tuple[int, int | str], ...]], ...]


def address_order(address: str) -> AddressOrder:
    """Order resolved addresses step by step, with numeric indices before named ones."""
    result: list[tuple[str, tuple[tuple[int, int | str], ...]]] = []
    for step in address.split("/"):
        name, _, indices = step.partition("[")
        result.append((name, tuple(map(index_order, indices[:-1].split("]["))) if indices else ()))
    return tuple(result)

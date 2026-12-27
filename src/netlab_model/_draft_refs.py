"""Read authored reference tokens without expanding a model or a study."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import cast

from ._edits import Reference, ReferenceReport
from ._field_rules import condition_path
from ._grammar import address_parts, full_link_reference, selection_members
from ._name_operands import NameOperand, name_operands, name_targets, selection_name_operands
from ._records import (
    Document,
    Entry,
    KeyPath,
    Place,
    Refusal,
    Refused,
    document_source,
    parse_document,
)
from ._schema import (
    HOLDS,
    SECTION_PATHS,
    Cells,
    address_start,
    field,
)


def _base(name: str) -> str:
    return name.partition("[")[0]


def _items(entry: Entry | None) -> Mapping[str, Entry]:
    if entry is not None and isinstance(entry.value, dict):
        values = cast(Mapping[object, Entry], entry.value)
        return {key: item for key, item in values.items() if isinstance(key, str)}
    return {}


def _sequence(entry: Entry | None) -> tuple[Entry, ...]:
    return entry.value if entry is not None and isinstance(entry.value, tuple) else ()


@dataclass(frozen=True, slots=True)
class _Record:
    kind: str
    address: str
    parent: KeyPath
    key: str
    entry: Entry


# These settings are addressed by name but are outside the Model schema.
_STUDY_FIELDS = {
    "placement": "questions",
    "max_scale": "questions",
    "time": "questions",
    "failure_study": "failures",
    "max_scale_study": "failures",
    "time_study": "failures",
    "campaign": "campaigns",
    "maintenance_plan": "maintenance",
    "health_policy": "health",
}


def _is_holding(kind: str, section: str, body: Entry) -> bool:
    if section not in HOLDS.get(kind, ()) or not isinstance(body.value, dict):
        return False
    if kind == "blueprints" or section == "nodes" or kind in {"nodes", "physical", "links"}:
        return True
    return all(isinstance(item.value, dict) for item in body.value.values()) and not (
        body.value.keys() & {section, "match"}
    )


def _declarations(root: Entry, parent: KeyPath) -> Iterator[_Record]:
    def visit(kind: str, at: KeyPath, key: str, entry: Entry, address: str) -> Iterator[_Record]:
        record = _Record(kind, address, at, key, entry)
        yield record
        for name, body in _items(entry).items():
            if _is_holding(kind, name, body):
                for child, value in _items(body).items():
                    yield from visit(name, (*at, kind, _base(key)), child, value, f"{address}/{_base(child)}")

    for path in SECTION_PATHS:
        container, _, section = path.partition(".")
        if container in {"vars", "units", "rules", "results"}:
            continue
        body = _items(root).get(container)
        if section:
            body = _items(body).get(section)
        else:
            section = container
        for key, entry in _items(body).items():
            yield from visit(section, parent, key, entry, _base(key))


class _Draft:
    def __init__(self, root: Entry, kind: str, address: str, unread: list[Refusal]):
        self.kind = kind
        self.address = address
        self.unread = unread
        self.found: dict[Reference, None] = {}
        self.homes = [root]
        self.recipe = _sequence(_items(root).get("recipe"))
        for step in self.recipe:
            if add := _items(step).get("add"):
                self.homes.append(add)
                if written := _items(add).get("file"):
                    unread.append(
                        Refusal("external-input", "The add file is outside this document", (written.place,))
                    )
        self.records = [record for home in self.homes for record in _declarations(home, ())]
        self.children: dict[tuple[KeyPath, str], list[_Record]] = defaultdict(list)
        self.blueprints: dict[KeyPath, str] = {}
        for record in self.records:
            self.children[record.parent, record.kind].append(record)
            if (anchor := _items(record.entry).get("blueprint")) is not None and isinstance(
                anchor.value, str
            ):
                self.blueprints[self._key(record)] = anchor.value
        self.variables: dict[str, list[Entry]] = defaultdict(list)
        for home in self.homes:
            for key, entry in _items(_items(home).get("vars")).items():
                self.variables[key].append(entry)
        self.study = _items(_items(root).get("study"))
        for axis, options in _items(self.study.get("vars")).items():
            for choice in (*_sequence(options), *_items(options).values()):
                if isinstance(choice.value, dict):
                    for key, entry in choice.value.items():
                        self.variables[key].append(entry)
                else:
                    self.variables[axis].append(choice)

    @staticmethod
    def _key(record: _Record) -> KeyPath:
        return (*record.parent, record.kind, _base(record.key))

    def _inner(self, parent: KeyPath, kind: str) -> Iterator[_Record]:
        yield from self.children.get((parent, kind), ())
        if blueprint := self.blueprints.get(parent):
            yield from self.children.get((("blueprints", blueprint.removeprefix("/")), kind), ())

    def _deep(self, parent: KeyPath, kind: str, active: frozenset[KeyPath]) -> Iterator[KeyPath]:
        if parent in active:
            return
        yield parent
        for record in self._inner(parent, kind):
            yield from self._deep(self._key(record), kind, active | {parent})

    def _matches(self, record: _Record) -> bool:
        return record.kind == self.kind and record.address == self.address

    def _say(
        self,
        entry: Entry,
        owner: str,
        name: str,
        field_name: str,
        *,
        key: bool = False,
        span: tuple[int, int] | None = None,
        selector: bool = False,
        certain: bool = True,
    ) -> None:
        form = "key" if key else "selector" if selector else "literal"
        self.found[Reference(owner, name, field_name, entry.place, form, span, certain)] = None

    def operand(
        self,
        entry: Entry,
        target: str,
        holder: KeyPath,
        owner: str,
        name: str,
        field_name: str,
        *,
        key: bool = False,
        certain: bool = True,
        active: frozenset[str] = frozenset(),
    ) -> None:
        if isinstance(entry.value, tuple):
            for child in entry.value:
                self.operand(child, target, holder, owner, name, field_name, certain=certain, active=active)
            return
        if isinstance(entry.value, dict):
            if target == "links" and full_link_reference(entry):
                for part, child in entry.value.items():
                    self.operand(
                        child,
                        "links" if part == "link" else "nodes",
                        holder,
                        owner,
                        name,
                        field_name,
                        certain=certain,
                        active=active,
                    )
                return
            for child_target, child in selection_members(entry):
                if target == "any" or child_target == target:
                    self.operand(
                        child, child_target, holder, owner, name, field_name, certain=certain, active=active
                    )
            return
        text = entry.value
        if not isinstance(text, str):
            return
        if text.startswith("$"):
            variable = text.removeprefix("$")
            choices = self.variables.get(variable)
            if variable in active or not choices:
                self.unread.append(
                    Refusal("unresolved-variable", f"Cannot read the value of {text}", (entry.place,))
                )
                return
            for child in choices:
                self.operand(
                    child, target, holder, owner, name, field_name, certain=False, active=active | {variable}
                )
            return
        if target not in {self.kind, "links"}:
            return
        if target == "links" and self.kind not in {"links", "nodes"}:
            return
        try:
            absolute, parts = address_parts(entry, field_name)
        except Refused as error:
            self.unread.extend(error.refusals)
            return
        chains = ((),) if absolute else (holder,)
        offset = int(absolute)
        for index, ((step, _), written) in enumerate(
            zip(parts, text.removeprefix("/").split("/"), strict=True)
        ):
            last = index == len(parts) - 1
            tree = "nodes" if target == "links" and not last else target
            is_wild = step in {"*", "**"}
            if step == "**":
                chains = tuple(
                    dict.fromkeys(item for parent in chains for item in self._deep(parent, tree, frozenset()))
                )
            if step == "**" and not last:
                offset += len(written) + 1
                continue
            records = [
                record
                for parent in chains
                for record in self._inner(parent, tree)
                if is_wild or _base(record.key) == step
            ]
            if any(self._matches(record) for record in records):
                identities = {self._key(record) for record in records}
                self._say(
                    entry,
                    owner,
                    name,
                    field_name,
                    key=key,
                    selector=is_wild,
                    span=None if is_wild else (offset, offset + len(step)),
                    certain=certain and len(identities) == 1 and not is_wild,
                )
            chains = tuple(dict.fromkeys(map(self._key, records)))
            offset += len(written) + 1

    def _holder(self, record: _Record, target: str, scope: object) -> KeyPath:
        parents = (
            (cast(str, record.parent[i]), record.parent[: i + 2])
            for i in range(len(record.parent) - 2, -1, -2)
        )
        return address_start(scope, target, parents) or ()

    def values(self, operands: Iterator[NameOperand], record: _Record, name: str) -> None:
        for use in operands:
            targets = name_targets(use.position)
            if use.position.get("population") == "question_group_or_health":
                targets = self._gate_targets(use.entry)
            pairs = (
                selection_members(use.entry)
                if targets == ("any",)
                else tuple((target, use.entry) for target in targets)
            )
            for target, operand in pairs:
                self.operand(
                    operand,
                    target,
                    self._holder(record, target, use.position.get("scope")),
                    record.kind,
                    record.address,
                    name,
                    key=use.key,
                    certain=len(targets) == 1,
                )

    def value(self, entry: Entry, position: Cells, record: _Record, name: str) -> None:
        try:
            self.values(name_operands(entry, position), record, name)
        except Refused as error:
            self.unread.extend(error.refusals)

    def _gate_targets(self, entry: Entry) -> tuple[str, ...]:
        if not isinstance(entry.value, str) or entry.value.startswith("$"):
            return ("questions", "health")
        address = entry.value.removeprefix("/")
        return tuple(
            kind
            for kind in ("questions", "health")
            if any(
                candidate.address == address and (kind == "health" or "questions" in _items(candidate.entry))
                for candidate in self.records
                if candidate.kind == kind
            )
        )

    def read(self) -> None:
        for record in self.records:
            if self._matches(record):
                self._say(
                    record.entry,
                    record.kind,
                    record.address,
                    "address",
                    key=True,
                    span=(0, len(_base(record.key))),
                )
            body = _items(record.entry)
            for name, entry in body.items():
                if _is_holding(record.kind, name, entry):
                    continue
                if name == "params" and self.kind in {"nodes", "links", "physical"}:
                    blueprint = (
                        record.key if record.kind == "blueprints" else self.blueprints.get(self._key(record))
                    )
                    if blueprint:
                        for key, child in _items(entry).items():
                            head, _, _ = key.partition(".")
                            self.operand(
                                Entry(head, child.place),
                                self.kind,
                                ("blueprints", blueprint),
                                record.kind,
                                record.address,
                                name,
                                key=True,
                            )
                else:
                    self.value(entry, field(record.kind, name), record, name)
        for name, target in _STUDY_FIELDS.items():
            if entry := self.study.get(name):
                self.operand(entry, target, (), "study", "", name)
        for step in self.recipe:
            if equipment := _items(step).get("equipment"):
                for name in ("platforms", "optics", "fabric_optics"):
                    for child in _items(_items(equipment).get(name)).values():
                        self.operand(child, "components", (), "recipe", "equipment", name)
        for home in self.homes:
            for rule in _sequence(_items(home).get("rules")):
                body = _items(rule)
                record = _Record("rules", "", (), "", rule)
                for target, entry in selection_members(rule):
                    self.operand(entry, target, (), "rules", "", target)
                    try:
                        self.values(selection_name_operands(rule, (target,)), record, target)
                    except Refused as error:
                        self.unread.extend(error.refusals)
                    for name, value in _items(body.get("set")).items():
                        self.value(value, field(target, name), record, name)
                    for name, value in body.items():
                        if name not in {target, "set"} and (
                            position := condition_path(target, name).position
                        ):
                            self.value(value, position, record, name)


def draft_references(
    source: Document | Entry | bytes | str, kind: str, address: str, name: str
) -> ReferenceReport:
    unread: list[Refusal] = []
    if isinstance(source, Entry):
        root = source
    elif isinstance(source, Document):
        root, _, _ = document_source(source)
    else:
        completed: dict[str, Entry] = {}
        try:
            data = source.encode() if isinstance(source, str) else source
            root = parse_document(data, name, unread, completed_root=completed)
        except UnicodeEncodeError as error:
            return ReferenceReport((), (Refusal("invalid-utf8", str(error)),))
        except Refused as error:
            root = Entry(completed, Place(name))
            unread.extend(error.refusals)
    draft = _Draft(root, kind, address.removeprefix("/"), unread)
    draft.read()
    return ReferenceReport(tuple(draft.found), tuple(dict.fromkeys(unread)))

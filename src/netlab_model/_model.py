"""Public model construction, equality, selection and serialization."""

from __future__ import annotations

import marshal
import operator
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import InitVar, dataclass, field, replace
from fractions import Fraction
from hashlib import sha256
from os import PathLike
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any, Generic, Literal, SupportsIndex, TypeVar, cast

import numpy as np

from ._assembly import assemble_tables
from ._blueprints import check_blueprint_parameters, check_blueprints, member_index_scope
from ._canonical import FlatComparison, authored_records, may_share_path, named_declarations
from ._canonical import declarations as declaration_snapshot
from ._columns import (
    Absent,
    NumericColumn,
    PlaceIndex,
    PlaceTable,
    Relation,
    RowsLike,
    State,
    ValueColumn,
    immutable,
    value_column,
)
from ._composition import Composition
from ._cost import equipment_refusals
from ._dependencies import declaration_sections, grouped
from ._evaluation import Evaluation
from ._failures import FailureReader, FailureRecords, FailureSet
from ._flat import FlatRows, json_entry, model_entry, records
from ._flow_ends import grouped_flow_refusals
from ._grammar import (
    KINDS,
    NAMED_VALUES,
    NamedRead,
    NamedValues,
    _record,  # pyright: ignore[reportPrivateUsage]
    conditional_selection,
    failure_shape,
    member_key,
    named_value_read,
    named_values,
    normalize_document,
    replacement_refusal,
    report_named_read,
    supplied_value,
    unreplaced_file_places,
)
from ._holding import capacity_presence
from ._integer_text import model_number, number_repr
from ._link_directions import SelectedDirections
from ._maintenance import MaintenancePlan, read_maintenance
from ._members import check_expansion
from ._projections import Projection, project
from ._question_reading import TableIngress, question_refusals, unit_refusals
from ._records import (
    Document,
    DocumentValue,
    Entry,
    FilePlaces,
    FrozenMap,
    Index,
    KeyPath,
    Place,
    RecordValue,
    Refusal,
    Refused,
    authored_values,
    compose,
    document_source,
    fields,
    file_places,
    member_agreement_scope,
    ordered_refusals,
    owned_value,
    parse_document,
    part_entry,
    place_order,
    plain_value,
    producer_entry,
    read_entry,
    refuse,
    require_document_reader,
    write_value,
)
from ._resolution import held
from ._routing import mesh_selection_refusals, publish_routing
from ._row_reader import is_plain
from ._schema import LIBRARY, LIBRARY_SECTIONS, READING, mapping, record_role, relation_fields
from ._schema import field as field_spec
from ._schema import names as schema_names
from ._sections import changing_fields, excluded_field_refusals, member_selection, projected_fields
from ._selection import select_typed
from ._session import checked_build, checking, compact_document
from ._size import DEFAULT_MAX_ROWS, TooLarge, checked_max_rows, row_limit
from ._tables import LinkTable, Rows, Table, holding_nodes
from ._time_results import (
    TimeRunResult,
    TimeStudy,
    capture_records,
    diagnostic_null,
    read_time_rows,
    time_studies,
)
from ._traffic import DemandLabels, demand_labels, followed_demands
from ._unread import UnreadField, unread_warnings
from ._unrouted import UnroutedLinkWarning, unrouted_link_warnings
from ._warnings import QuantityWarning, UnpairedLinkEnds, quantity_warnings

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Stated(Generic[T]):
    """A written value and its place."""

    value: T
    place: Place


@dataclass(frozen=True, slots=True)
class Units:
    """The units and the resolution that a model writes, and the units in force."""

    rate: Stated[RecordValue] | Absent
    resolution: Stated[RecordValue] | Absent
    precision: Stated[RecordValue] | Absent
    length: Stated[RecordValue] | Absent
    time: Stated[RecordValue] | Absent = Absent()

    @property
    def effective_rate(self) -> str:
        """The unit of rates, `Gb/s` when the model states none."""
        return cast(str, self.rate.value) if isinstance(self.rate, Stated) else "Gb/s"

    @property
    def effective_length(self) -> Literal["km", "m"]:
        """The unit of lengths, `km` when the model states none."""
        return cast(Literal["km", "m"], self.length.value) if isinstance(self.length, Stated) else "km"

    @property
    def effective_time(self) -> Literal["s", "ms"]:
        """The unit of times, `s` when the model states none."""
        return cast(Literal["s", "ms"], self.time.value) if isinstance(self.time, Stated) else "s"


@dataclass(frozen=True, slots=True)
class _Source:
    name: str
    data: bytes
    producer: bool = False
    library: bool = False
    # Values supplied in place of written ones, each with its path in this document and marshalled. In a path,
    # a map key is text and a sequence position a whole number.
    overrides: tuple[tuple[tuple[str | int, ...], bytes], ...] = ()
    part: KeyPath = ()


@dataclass(frozen=True, slots=True)
class Source:
    """One input a model or its recorded results were read from, as the module parsed it.

    `name` is the file's path, the name given to `read_document`, or `<records#N>` for a producer's mapping,
    whose `data` is `None`. `data` is the bytes parsed, of which `part` is the key path read when a document
    part was built. `overrides` gives each value supplied by `with_vars` or `with_seed`, at its key path, in
    place of the written one.
    """

    name: str
    data: bytes | None
    library: bool
    part: KeyPath
    overrides: tuple[tuple[KeyPath, DocumentValue], ...]


def _public_source(source: _Source) -> Source:
    overrides = tuple(
        (
            tuple(Index(step) if isinstance(step, int) else step for step in path),
            cast(DocumentValue, owned_value(marshal.loads(encoded))),
        )
        for path, encoded in source.overrides
    )
    return Source(
        source.name, None if source.producer else source.data, source.library, source.part, overrides
    )


def _with_overrides(
    entry: Entry, overrides: Iterable[tuple[tuple[str | int, ...], bytes]], refusals: list[Refusal]
) -> Entry:
    for path, encoded in overrides:
        entry = _replaced(entry, path, marshal.loads(encoded), refusals)
    return entry


def _replaced(entry: Entry, path: tuple[str | int, ...], value: object, refusals: list[Refusal]) -> Entry:
    if not path:
        return producer_entry(value, entry.place, refusals)
    step, rest = path[0], path[1:]
    if isinstance(step, int):
        items = cast(tuple[Entry, ...], entry.value)
        changed = _replaced(items[step], rest, value, refusals)
        return replace(entry, value=(*items[:step], changed, *items[step + 1 :]))
    body = cast(dict[str, Entry], entry.value)
    return replace(entry, value={**body, step: _replaced(body[step], rest, value, refusals)})


def _unreached(entry: Entry, path: tuple[object, ...]) -> Entry | None:
    """Return the entry that stops a walk down `path`, such as a variable read; None if `path` is written."""
    for step in path:
        value = entry.value
        if isinstance(step, int) and isinstance(value, tuple) and step < len(value):
            entry = value[step]
        elif isinstance(step, str) and isinstance(value, dict) and step in value:
            entry = value[step]
        else:
            return entry
    return None


def _source_entry(source: _Source, refusals: list[Refusal]) -> Entry:
    if source.producer:
        entry = producer_entry(marshal.loads(source.data), Place(source.name), refusals)  # pyright: ignore[reportAny]
    else:
        entry = part_entry(parse_document(source.data, source.name, refusals), source.part)
    return _with_overrides(entry, source.overrides, refusals) if source.overrides else entry


@dataclass(frozen=True, slots=True, weakref_slot=True)
class _StatementInputs:
    documents: tuple[Entry, ...]
    originals: Mapping[int, Entry]
    compound_vars: bool


_EDIT_FIELDS = frozenset({"seed", "resolution"})
_QUESTION_STRUCTURE = frozenset({"questions", "expand", "blueprint", "params", "match", "count", "override"})


def _names_questions(entry: Entry) -> bool:
    if isinstance(entry, FlatRows):
        return False
    value = entry.value
    if isinstance(value, dict):
        if any("questions" in key for key in value if isinstance(cast(object, key), str)):
            return True
        if any(
            _names_questions(child)
            for child in value.values()
            if isinstance(child.value, (dict, tuple)) or child.others
        ):
            return True
    elif isinstance(value, tuple):
        if any(
            _names_questions(child)
            for child in value
            if isinstance(child.value, (dict, tuple)) or child.others
        ):
            return True
    return any(map(_names_questions, entry.others))


@dataclass(frozen=True, slots=True)
class _WrittenStatements:
    comparison: FlatComparison
    authored: bytes
    write_refusals: tuple[Refusal, ...]


@dataclass(frozen=True, slots=True)
class _StatementSnapshot:
    comparison: bytes
    authored: bytes
    write_refusals: tuple[Refusal, ...]


@dataclass(frozen=True, slots=True)
class _EditableStatements:
    inputs: _StatementInputs
    written: _WrittenStatements | _StatementSnapshot


@dataclass(frozen=True, slots=True, eq=False)
class Model:
    """A built model: a table for each section, its sources, places and warnings."""

    _tables: InitVar[Mapping[str, Table]]
    nodes: Table = field(init=False)
    links: LinkTable = field(init=False)
    link_members: Table = field(init=False)
    demands: Table = field(init=False)
    questions: Table = field(init=False)
    physical: Table = field(init=False)
    domains: Table = field(init=False)
    failures: Table = field(init=False)
    maintenance: Table = field(init=False)
    campaigns: Table = field(init=False)
    health: Table = field(init=False)
    components: Table = field(init=False)
    results: Table = field(init=False)
    units: Units
    _places: PlaceTable
    _sources: tuple[_Source, ...]
    _units_place: Place | None
    _failure_records: FailureRecords = field(repr=False)
    _maintenance_plans: Mapping[int, MaintenancePlan] = field(repr=False)
    _demand_labels: DemandLabels = field(repr=False)
    _followed_demands: Mapping[int, tuple[Entry, ...]] = field(repr=False)
    _table_ingress: Mapping[int, tuple[TableIngress, ...]] = field(repr=False)
    _statements: _StatementInputs | _WrittenStatements | _StatementSnapshot | _EditableStatements = field(
        repr=False
    )
    _named_reads: tuple[NamedRead, ...] = field(repr=False)
    _unpaired_warnings: tuple[UnpairedLinkEnds, ...] = field(
        default=(), compare=False, repr=False, kw_only=True
    )
    _max_rows: int = field(default=DEFAULT_MAX_ROWS, repr=False)
    _document_digest: str | tuple[Refusal, ...] | None = field(init=False, default=None, repr=False)
    _digest_lock: RLock = field(init=False, default_factory=RLock, repr=False)
    _view_digest: str | None = field(init=False, default=None, repr=False)

    def __post_init__(self, _tables: Mapping[str, Table]) -> None:
        # The tables are assembled together, so none can be supplied or replaced on its own.
        for kind in KINDS:
            object.__setattr__(self, kind, _tables[kind])

    @property
    def _edit_inputs(self) -> _StatementInputs | None:
        inputs = self._statements
        if isinstance(inputs, _EditableStatements):
            return inputs.inputs
        if (
            isinstance(inputs, _StatementInputs)
            and len(self._sources) == len(inputs.documents) == 1
            and not self._sources[0].part
            and not inputs.compound_vars
            and self.questions
        ):
            return inputs
        return None

    def _init_digest_cache(self) -> None:
        """Initialize derived fields on a model restored without the constructor."""
        object.__setattr__(self, "_unpaired_warnings", ())
        object.__setattr__(self, "_max_rows", DEFAULT_MAX_ROWS)
        object.__setattr__(self, "_document_digest", None)
        object.__setattr__(self, "_digest_lock", RLock())
        object.__setattr__(self, "_view_digest", None)
        object.__setattr__(self.links, "_holding_nodes", holding_nodes(self.links, self.link_members))

    @property
    def warnings(self) -> tuple[UnpairedLinkEnds | QuantityWarning | UnreadField | UnroutedLinkWarning, ...]:
        """Return structured diagnostics about the model."""
        return (
            *self._unpaired_warnings,
            *quantity_warnings(self),
            *unread_warnings(self),
            *unrouted_link_warnings(self),
        )

    def _answer_document_digest(self) -> str:
        cached = self._document_digest
        if cached is None:
            with self._digest_lock:
                cached = self._document_digest
                if cached is None:
                    try:
                        write_model(self)
                    except Refused as error:
                        first, *rest = error.refusals
                        guidance = "An answer needs the written model's digest."
                        object.__setattr__(
                            self,
                            "_document_digest",
                            (replace(first, message=f"{first.message}. {guidance}"), *rest),
                        )
                    cached = self._document_digest
                    assert cached is not None
        if isinstance(cached, tuple):
            raise Refused(cached)
        return cached

    @property
    def sources(self) -> tuple[Source, ...]:
        """Return the inputs the model was read from, the model document first."""
        return tuple(_public_source(source) for source in self._sources)

    @property
    def places(self) -> tuple[Place, ...]:
        """Return every place the declarations were read from, in place-ID order."""
        return tuple(self._places[code] for code in range(len(self._places.source)))

    @property
    def question_studies(self) -> Relation | None:
        """Return the failure rows that each question selects, or None if no question selects failures."""
        return self._failure_records.studies.get("questions")

    @property
    def vars(self) -> Mapping[str, DocumentValue]:
        """Return the top-level named values as the composed declarations write them, read-only."""
        with self._digest_lock:
            snapshot = self._written_statements()
        declared = cast(Mapping[str, RecordValue], authored_records(snapshot.authored))
        return cast(Mapping[str, DocumentValue], owned_value(declared.get("vars", {})))

    @property
    def kinds(self) -> tuple[str, ...]:
        """Return the table kinds in model order."""
        return KINDS

    def tables(self) -> dict[str, Table]:
        """Return the model tables keyed by kind."""
        return {kind: cast(Table, getattr(self, kind)) for kind in KINDS}

    def with_vars(self, changes: Mapping[str, object]) -> Model:
        """Return a model in which the values in `changes` replace named values of the same names.

        Each is replaced in the document that defines it and checked where it is used. A name that no document
        defines is refused. This model does not change.
        """
        if not changes:
            return self
        pending = dict(changes)
        if (edited := self._edit_question_vars(pending)) is not None:
            return edited
        entries: list[Entry] = []
        sources: list[_Source] = []
        issues: list[Refusal] = []
        for source in self._sources:
            entry = _source_entry(source, issues)
            body = fields(entry, "document")
            if (section := body.get("vars")) is not None:
                definitions = fields(section, "vars")
                applied: dict[tuple[str | int, ...], bytes] = {}
                for name in sorted(definitions.keys() & pending.keys()):
                    issues_here: list[Refusal] = []
                    try:
                        supplied = producer_entry(pending.pop(name), definitions[name].place, issues_here)
                    except Refused as error:
                        issues.extend(
                            replacement_refusal(issue, (name,)) for issue in (*issues_here, *error.refusals)
                        )
                        continue
                    if issues_here:
                        issues.extend(replacement_refusal(issue, (name,)) for issue in issues_here)
                    else:
                        applied["vars", name] = marshal.dumps(cast(Any, plain_value(supplied)))
                if applied:
                    entry = _with_overrides(entry, applied.items(), issues)
                    source = replace(source, overrides=tuple({**dict(source.overrides), **applied}.items()))
            sources.append(source)
            entries.append(entry)
        if pending:
            names = ", ".join(f"${name}" for name in sorted(pending))
            raise refuse("unbound-variable", f"no vars definition for {names}")
        if issues:
            raise Refused(issues)
        return _load(entries, tuple(sources), issues, self._max_rows)

    def with_seed(self, question: str, seed: int) -> Model:
        """Return a model in which a drawn question draws with `seed`.

        The seed is replaced where it is written, on the question or in the rule that sets it. One that other
        questions or fields share is refused. This model does not change.
        """
        hint = "with_seed: write seed as a whole number of 0 or more"
        if isinstance(seed, bool):
            raise refuse("type", hint)
        try:
            value = operator.index(cast(SupportsIndex, seed))
        except TypeError:
            raise refuse("type", hint) from None
        if value < 0:
            raise refuse("range", hint)
        table = self.questions
        if type(question) is not str:
            raise refuse("type", "with_seed: name the question by its address (text)")
        selected = table.rows((question,))
        if len(selected) != 1:
            raise refuse(
                "invalid-question", f"with_seed: {question!r} must name one question", elements=(question,)
            )
        row = int(selected[0])
        record = self.place(int(cast(NumericColumn, table.column("place")).ints[row]))
        column = table.column("seed")
        index = int(column.place[row])
        if table.column("is_group").value_at(row) or index < 0:
            raise refuse(
                "invalid-question",
                f"with_seed: question {question!r} writes no seed; only a drawn question has one",
                record,
                elements=(question,),
            )
        place = self.place(index)
        written = cast(list[int], column.place.tolist())
        sharing = tuple(
            table.addresses[other] for other, at in enumerate(written) if at == index and other != row
        )
        if sharing:
            names = ", ".join(repr(name) for name in sharing)
            raise refuse(
                "invalid-question",
                f"with_seed: question {question!r} shares its written seed with {names}",
                place,
                elements=(question, *sharing),
            )
        # Only a seed field is replaced, on the question or in the rule that sets it: a variable's value may
        # set other fields too. Expanded questions sharing one field were refused above.
        steps = place.key_path
        own = (place.source, steps) == (record.source, (*record.key_path, "seed"))
        ruled = (
            len(steps) == 4
            and steps[0] == "rules"
            and isinstance(steps[1], Index)
            and steps[2:] == ("set", "seed")
        )
        if not own and not ruled:
            raise refuse(
                "invalid-question",
                f"with_seed: question {question!r} reads its seed from a value other fields can read; "
                "write seed on the question to replace it",
                place,
                elements=(question,),
            )
        if sum(source.name == place.source for source in self._sources) != 1:
            raise refuse("invalid-question", f"with_seed: several sources are named {place.source!r}", place)
        path = tuple(step.position if isinstance(step, Index) else step for step in place.key_path)
        if own and not any(read[0] == place for read in self._named_reads):
            override = {cast(tuple[str | int, ...], path): marshal.dumps(value)}
            if (edited := self._edit_questions({place: value}, override, self._named_reads)) is not None:
                return edited
        issues: list[Refusal] = []
        entries: list[Entry] = []
        sources: list[_Source] = []
        for source in self._sources:
            entry = _source_entry(source, issues)
            if source.name == place.source:
                if (blocked := _unreached(entry, path)) is not None:
                    del entry
                    raise refuse(
                        "invalid-question",
                        f"with_seed: question {question!r} is written through {blocked.value!r}; "
                        "write seed on the question to replace it",
                        blocked.place,
                        elements=(question,),
                    )
                path = cast(tuple[str | int, ...], path)
                entry = _replaced(entry, path, value, issues)
                overrides = {**dict(source.overrides), path: marshal.dumps(value)}
                source = replace(source, overrides=tuple(overrides.items()))
            entries.append(entry)
            del entry
            sources.append(source)
        if issues:
            raise Refused(issues)
        return _load(entries, tuple(sources), issues, self._max_rows)

    def _edit_question_vars(self, changes: Mapping[str, object]) -> Model | None:
        inputs = self._edit_inputs
        if inputs is None or not changes or any(type(name) is not str for name in changes):
            return None
        body = fields(inputs.documents[0], "document")
        if (section := body.get("vars")) is None:
            return None
        definitions = fields(section, "vars")
        numbers: dict[str, int | float] = {}
        overrides: dict[tuple[str | int, ...], bytes] = {}
        for name in sorted(changes):
            value = changes[name]
            old = definitions.get(name)
            if old is None or type(old.value) not in (int, float) or type(value) not in (int, float):
                return None
            number = cast(int | float, value)
            numbers[name] = number
            overrides["vars", name] = marshal.dumps(number)
        targets: dict[Place, int | float] = {}
        reads: list[NamedRead] = []
        used: set[str] = set()
        for place, name, text, overridden in self._named_reads:
            if name in numbers:
                number = numbers[name]
                if place in targets:
                    return None
                targets[place] = number
                used.add(name)
                text, overridden = number_repr(number), True
            reads.append((place, name, text, overridden))
        if used != numbers.keys():
            return None
        return self._edit_questions(targets, overrides, tuple(reads))

    def _edit_questions(
        self,
        targets: Mapping[Place, int | float],
        overrides: Mapping[tuple[str | int, ...], bytes],
        reads: tuple[NamedRead, ...],
    ) -> Model | None:
        inputs = self._edit_inputs
        if inputs is None:
            return None
        document = inputs.documents[0]
        body = fields(document, "document")
        section = body.get("questions")
        if section is None or section.others or not isinstance(section.value, dict):
            return None
        questions = dict(section.value)
        if any(
            not isinstance(record.value, dict)
            or record.others
            or record.key_address is not None
            or "[" in name
            or not _QUESTION_STRUCTURE.isdisjoint(record.value)
            for name, record in questions.items()
        ):
            return None
        table = self.questions
        updates: dict[str, dict[int, RecordValue]] = {}
        originals = dict(inputs.originals)
        for place, value in targets.items():
            path = place.key_path
            if len(path) != 3 or path[0] != "questions":
                return None
            name, key = path[1:]
            if not isinstance(name, str) or not isinstance(key, str) or key not in _EDIT_FIELDS:
                return None
            if key == "seed" and type(value) is not int:
                return None
            record = questions.get(name)
            if record is None:
                return None
            record_body = fields(record, "question")
            entry = record_body.get(key)
            if entry is None or entry.place != place or entry.others or type(entry.value) not in (int, float):
                return None
            original = originals.get(id(entry.place))
            if path in overrides and original is not None and isinstance(original.value, str):
                return None
            column = table._columns.get(key)  # pyright: ignore[reportPrivateUsage]
            if (
                not isinstance(column, ValueColumn) or column.entries is not None or key in table._effective  # pyright: ignore[reportPrivateUsage]
            ):
                return None
            rows = table.rows((name,))
            if len(rows) != 1:
                return None
            row = int(rows[0])
            at = int(column.place[row])
            if at < 0 or self.place(at) != place or column.state[row] != State.STATED:
                return None
            issues: list[Refusal] = []
            try:
                raw = producer_entry(value, entry.place, issues)
                supplied = supplied_value("questions", key, raw, field_spec("questions", key))
            except Refused:
                return None
            if issues:
                return None
            updates.setdefault(key, {})[row] = plain_value(supplied)
            questions[name] = replace(record, value={**record_body, key: supplied})
            if path in overrides:
                originals.pop(id(entry.place), None)
        if any(_names_questions(entry) for key, entry in body.items() if key not in {"questions", "vars"}):
            return None
        columns: dict[str, ValueColumn] = {}
        for key, changes in updates.items():
            column = cast(ValueColumn, table.column(key))
            values = [
                changes.get(row, column.value_at(row)) if state == State.STATED else None
                for row, state in enumerate(column.state)
            ]
            columns[key] = value_column(values, column.place)
        document = replace(document, value={**body, "questions": replace(section, value=questions)})
        document = _with_overrides(document, ((p, v) for p, v in overrides.items() if p[0] == "vars"), [])
        source = self._sources[0]
        source = replace(source, overrides=tuple({**dict(source.overrides), **overrides}.items()))
        tables = self.tables()
        tables["questions"] = table._with_fields(columns=columns)  # pyright: ignore[reportPrivateUsage]
        return replace(
            self,
            _tables=tables,
            _sources=(source,),
            _statements=_StatementInputs((document,), FrozenMap(originals), False),
            _named_reads=reads,
        )

    def _report_named_refusals(self, error: Refused) -> Refused:
        if not self._named_reads:
            return error
        reported = tuple(report_named_read(issue, self._named_reads) for issue in error.refusals)
        if reported == error.refusals:
            return error
        named = Refused(reported)
        named.context = error.context
        return named

    def _file_places(self, places: Iterable[Place]) -> FilePlaces:
        authored = unreplaced_file_places(file_places(places), self._named_reads)
        if len(authored) <= 1:
            return authored
        order = {source.name: i for i, source in enumerate(self._sources)}
        for place in authored:
            order.setdefault(place.source, len(order))
        return FilePlaces(sorted(authored, key=lambda place: place_order(place, order)))

    def place(self, id: int) -> Place:
        """Return the source place for a place ID."""
        return self._places[id]

    def places_at(self, ids: RowsLike) -> tuple[Place, ...]:
        """Return the source places of the given IDs in the requested order."""
        return self._places.select(ids)

    def named_value_places(self) -> tuple[tuple[Place, Place], ...]:
        """Return pairs of written variable uses and their variable declarations.

        Values supplied through ``with_vars`` have no written declaration for
        this reading. Only the captured model inputs are consulted.
        """
        reads = tuple((use, name) for use, name, _, replaced in self._named_reads if not replaced)
        if not reads:
            return ()
        names = {name for _, name in reads}
        definitions: dict[str, Place] = {}
        for source in self._sources:
            written = fields(_source_entry(source, []), "document")
            if variables := written.get("vars"):
                for name, value in fields(variables, "vars").items():
                    if name in names:
                        definitions[name] = value.place
        return tuple((use, definitions[name]) for use, name in reads if name in definitions)

    def link_capacity_place(self, link: int, sender: int) -> Place:
        """Return where the capacity of row `link` is written for the direction from node row `sender`."""
        from ._link_directions import LinkDirections, resolved_maps

        column = self.links.column("capacity")
        site = self.place(int(column.place[link]))
        if not isinstance(column, ValueColumn) or not isinstance(column.value_at(link), Mapping):
            return site

        def remember(wire: int, node: int, where: Place) -> None:
            nonlocal site
            if (wire, node) == (link, sender):
                site = where

        resolved_maps(
            column,
            "capacity",
            LinkDirections(self.links, self.nodes),
            self.link_members,
            self.place,
            [],
            on_direction=remember,
        )
        return site

    __hash__ = None  # pyright: ignore[reportAssignmentType]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Model):
            return NotImplemented
        return (
            self is other
            or self._same_file_sources(other)
            or self._statement_snapshot().comparison == other._statement_snapshot().comparison
        )

    def _same_file_sources(self, other: Model) -> bool:
        return len(self._sources) == len(other._sources) and all(
            not left.producer
            and not right.producer
            and left.library == right.library
            and left.data == right.data
            and left.overrides == right.overrides
            and left.part == right.part
            for left, right in zip(self._sources, other._sources, strict=True)
        )

    def _statement_snapshot(self) -> _StatementSnapshot:
        with self._digest_lock:
            written = self._written_statements()
            if isinstance(written, _StatementSnapshot):
                return written
            snapshot = _StatementSnapshot(
                written.comparison.complete(written.authored), written.authored, written.write_refusals
            )
            self._remember_statements(snapshot)
            return snapshot

    def _remember_statements(self, written: _WrittenStatements | _StatementSnapshot) -> None:
        inputs = self._edit_inputs
        cached = written if inputs is None else _EditableStatements(inputs, written)
        object.__setattr__(self, "_statements", cached)

    def _written_statements(self) -> _WrittenStatements | _StatementSnapshot:
        snapshot = self._statements
        if isinstance(snapshot, _EditableStatements):
            return snapshot.written
        if isinstance(snapshot, _StatementInputs):
            # Typing a blueprint can split a dotted key while building the
            # snapshot. Carry its written value to the new place in this copy.
            originals = dict(snapshot.originals) if self._named_reads else None
            token = authored_values.set(originals)
            try:
                with member_index_scope():
                    comparison, authored, refusals = declaration_snapshot(
                        snapshot.documents, snapshot.originals if originals is None else originals
                    )
            finally:
                authored_values.reset(token)
            if snapshot.compound_vars:
                assert isinstance(comparison, bytes)
                issues: list[Refusal] = []
                written = tuple(_source_entry(source, issues) for source in self._sources)
                if issues:
                    raise Refused(issues)
                comparison, authored, refusals = named_declarations(written, comparison)
            names = [source.name for source in self._sources]
            ordered = ordered_refusals(refusals, names)
            snapshot = (
                _WrittenStatements(comparison, authored, ordered)
                if isinstance(comparison, FlatComparison)
                else _StatementSnapshot(comparison, authored, ordered)
            )
            # Publish the complete immutable result. Concurrent first calls may compute the same snapshot.
            self._remember_statements(snapshot)
        return snapshot


def _assemble(
    declarations: Entry,
    sources: tuple[_Source, ...],
    names: Sequence[str],
    statements: _StatementInputs,
    dynamic: bool,
    named: NamedValues,
) -> Model:
    sections = fields(declarations, "document")
    places = PlaceIndex(names)
    blueprints = held(sections, "blueprints")
    refusals = check_blueprints(blueprints, (entry for _, _, entry in declaration_sections(declarations)))
    refusals.extend(unit_refusals(held(sections, "units")))
    check_blueprint_parameters(declarations, blueprints, refusals)
    if refusals:
        raise Refused(ordered_refusals(refusals, names))
    composition = Composition(declarations, refusals)
    planned = declarations
    if blueprints or dynamic:
        try:
            planned = composition.document(declarations)
        except Refused as error:
            refusals.extend(error.refusals)
        if not dynamic:
            dynamic = _check_expansions(planned, refusals)
        if refusals:
            raise Refused(ordered_refusals(refusals, names))
        dynamic |= composition.grouped_shapes
    evaluation = Evaluation(planned, places, names, composition) if dynamic else None
    if evaluation is not None:
        state = evaluation.execute()
    else:
        state = assemble_tables(fields(planned, "document"), places, refusals)
    if not refusals:
        refusals.extend(excluded_field_refusals(state.tables, places))
    if not refusals:
        refusals.extend(equipment_refusals(state.tables, places))
    if not refusals:
        state.read_physical()
        state.read_carriers(refusals)
    if not refusals:
        links = cast(LinkTable, state.tables["links"])
        refusals.extend(capacity_presence(links, places))
        state.sum_holders(refusals)
        state.read_metric(refusals)
        state.resolve_delay_keys(refusals)
    if not refusals:
        state.finish(refusals, () if evaluation is None else evaluation.segment_assignments())
    if not refusals:
        state.contain_domains(refusals)
    labels: DemandLabels = ({}, {})
    ingress: dict[int, tuple[TableIngress, ...]] = {}
    if not refusals:
        labels = demand_labels(state.tables, places, refusals)
        refusals.extend(question_refusals(state.tables, state.fills, state.layouts, places, ingress))
        refusals.extend(grouped_flow_refusals(state.tables, places))
    if not refusals:
        publish_routing(state.tables, places, refusals)
    maintenance: Mapping[int, MaintenancePlan] = MappingProxyType({})
    failure_records = None
    if not refusals:
        failure_reader = FailureReader(state.tables, state.fills, state.layouts, refusals)
        failure_records = failure_reader.read()
        maintenance = read_maintenance(state.tables, state.fills, state.layouts, refusals)
    if refusals:
        cycles: set[Refusal] = set()
        unique: list[Refusal] = []
        for issue in ordered_refusals(refusals, names):
            if issue.rule == "cycle":
                if issue in cycles:
                    continue
                cycles.add(issue)
            unique.append(issue)
        raise Refused(unique)
    assert failure_records is not None
    tables = state.tables
    units_fields = held(sections, "units")

    def unit(name: str) -> Stated[RecordValue] | Absent:
        entry = units_fields.get(name)
        return Absent() if entry is None else Stated(owned_value(plain_value(entry)), entry.place)

    units = Units(unit("rate"), unit("resolution"), unit("precision"), unit("length"), unit("time"))
    units_entry = sections.get("units")
    placement_units = any(
        isinstance(value, Stated) for value in (units.rate, units.resolution, units.precision)
    )
    model = Model(
        _tables=tables,
        units=units,
        _places=places.freeze(),
        _failure_records=failure_records,
        _maintenance_plans=maintenance,
        _sources=sources,
        _units_place=units_entry.place if placement_units and units_entry is not None else None,
        _demand_labels=labels,
        _followed_demands=followed_demands(
            state.fills["questions"], state.layouts["questions"], changing_fields(tables)
        ),
        _table_ingress=MappingProxyType(ingress),
        _statements=statements,
        _named_reads=named.diagnostics(),
        _unpaired_warnings=state.network.warnings(),
        _max_rows=int(row_limit.get()),
    )
    if issues := mesh_selection_refusals(model):
        raise Refused(ordered_refusals(issues, names))
    from ._bgp import drain_refusals, policy_refusals
    from ._campaigns import campaign_refusals
    from ._health import health_refusals
    from ._requires import requires_refusals
    from ._time import time_model_refusals

    # Every reader of consequences reads what nodes require, so they are checked first.
    if issues := requires_refusals(model):
        raise Refused(ordered_refusals(issues, names))
    if issues := [
        *health_refusals(model),
        *campaign_refusals(model),
        *time_model_refusals(model),
        *drain_refusals(model),
        *policy_refusals(model),
    ]:
        # A campaign or a plan that reads a broken health policy meets the same refusal again.
        raise Refused(ordered_refusals(list(dict.fromkeys(issues)), names))
    return model


def _named_values(
    entries: Iterable[Entry], sources: tuple[_Source, ...], refusals: list[Refusal]
) -> NamedValues:
    return named_values(
        entries,
        refusals,
        libraries=frozenset(source.name for source in sources if source.library),
        overrides=frozenset(
            str(path[1]) for source in sources for path, _ in source.overrides if path[0] == "vars"
        ),
    )


def _supply(entry: Entry, named: NamedValues) -> Entry:
    if not named.definitions or not isinstance(entry.value, dict):
        return entry
    return replace(
        entry,
        value={key: value if key == "vars" else named.supply(value) for key, value in entry.value.items()},
    )


def bind_sections(document: Mapping[str, object]) -> dict[str, DocumentValue]:
    """Return sections of a model with the values of their `vars` filled in, to insert into another document.

    The definitions that address patterns read are kept, and variables bound inside the sections stay as
    written. The grammar is checked, including conflicts between bindings. References and row limits are
    checked when the whole document is built.
    """
    issues: list[Refusal] = []
    entry = producer_entry(document, Place("<records#1>"), issues)
    named = _named_values((entry,), (), issues)
    if issues:
        raise Refused(issues)
    binding = NAMED_VALUES.set(named if named.definitions else None)
    originals = authored_values.set(None)
    try:
        supplied = _supply(entry, named)
        normalize_document(supplied, issues)
        if issues:
            raise Refused(issues)
    finally:
        authored_values.reset(originals)
        NAMED_VALUES.reset(binding)
    result = cast(dict[str, DocumentValue], plain_value(supplied))
    result.pop("vars", None)
    patterns = {name for names in named.patterns.values() for name in names}
    if patterns:
        result["vars"] = {
            name: cast(DocumentValue, plain_value(value))
            for name, value in named.definitions.items()
            if name in patterns
        }
    return result


def _load(
    entries: list[Entry],
    sources: tuple[_Source, ...],
    refusals: list[Refusal],
    max_rows: int = DEFAULT_MAX_ROWS,
) -> Model:
    if checking():
        return checked_build(lambda: _load_entries(entries.copy(), sources, refusals.copy(), max_rows))
    return _load_entries(entries, sources, refusals, max_rows)


def _load_entries(
    entries: list[Entry], sources: tuple[_Source, ...], refusals: list[Refusal], max_rows: int
) -> Model:
    names = [source.name for source in sources]
    before = len(refusals)
    named = _named_values(entries, sources, refusals)
    if len(refusals) > before:
        raise Refused(ordered_refusals(refusals, names))
    binding = NAMED_VALUES.set(named if named.definitions else None)
    originals: dict[int, Entry] = {}
    authored = authored_values.set(originals)
    admission = row_limit.set(max_rows)
    try:
        # The written `$name` is kept for writing the model, and the value supplied for it is validated.
        for index, entry in enumerate(entries):
            try:
                entry = _supply(entry, named)
                entries[index] = normalize_document(entry, refusals, library=sources[index].library)
            except Refused as error:
                refusals.extend(error.refusals)
        if not named.definitions:
            authored_values.set(None)
        if not refusals and any(source.library for source in sources):
            _check_library_definitions(entries, sources, refusals)
        if refusals:
            raise Refused(ordered_refusals(refusals, names))
        documents = iter(entries)
        declarations = next(documents, Entry({}, Place("<records#1>")))
        for entry in documents:
            declarations = compose(declarations, entry, refusals=refusals)
        dynamic = _check_expansions(declarations, refusals)
        if refusals:
            raise Refused(ordered_refusals(refusals, names))
        statements = _StatementInputs(tuple(entries), FrozenMap(originals), named.compound)
        entries.clear()
        with member_index_scope(), member_agreement_scope():
            model = _assemble(declarations, sources, names, statements, dynamic, named)
    except (Refused, TooLarge) as error:
        if named.reads:
            reads = named.diagnostics()
            raise Refused(tuple(report_named_read(issue, reads) for issue in error.refusals)) from error
        if isinstance(error, TooLarge):
            raise Refused(error.refusals) from None
        raise
    finally:
        row_limit.reset(admission)
        authored_values.reset(authored)
        NAMED_VALUES.reset(binding)
    if statements.compound_vars or may_share_path(statements.documents):
        snapshot = model._written_statements()  # pyright: ignore[reportPrivateUsage]
        if snapshot.write_refusals:
            raise Refused(snapshot.write_refusals)
    return model


def _check_expansions(entry: Entry, refusals: list[Refusal]) -> bool:
    body = entry.value
    if not isinstance(body, dict):
        return False
    rules = body.get("rules")
    dynamic = rules is not None and rules.agreement == "rules" and bool(rules.value)
    expand = body.get("expand")
    if expand is not None and expand.agreement == "expansion":
        dynamic |= bool(grouped(expand))
        try:
            check_expansion(expand, count=body.get("count"))
        except Refused as error:
            refusals.extend(error.refusals)
    if (ends := body.get("ends")) is not None and ends.ends:
        dynamic |= any(conditional_selection(item) for item in (ends, *ends.others))
    for value in body.values():
        if value.agreement in {"reference", "selection", "union"} and (
            "match" in body or any(conditional_selection(item) for item in (value, *value.others))
        ):
            dynamic = True
            break
    for value in body.values():
        if isinstance(value.value, dict) and (value is not expand or value.agreement != "expansion"):
            dynamic |= _check_expansions(value, refusals)
        elif value.agreement == "rules":
            for rule in cast(tuple[Entry, ...], value.value):
                _check_expansions(rule, refusals)
    return dynamic


def _check_library_definitions(
    entries: Sequence[Entry], sources: Sequence[_Source], refusals: list[Refusal]
) -> None:
    definitions: dict[tuple[str, str], dict[int, list[Place]]] = {}
    for index, (entry, source) in enumerate(zip(entries, sources, strict=True)):
        if index and not source.library:
            continue
        for section, value in fields(entry, "document").items():
            if section not in LIBRARY_SECTIONS or section == "vars":
                continue
            for name, record in fields(value, section).items():
                family, _ = member_key(name, record)
                definitions.setdefault((section, family), {}).setdefault(index, []).append(record.place)
    for (section, family), owners in definitions.items():
        if len(owners) > 1:
            places = tuple(place for records in owners.values() for place in records)
            refusals.append(
                Refusal(str(LIBRARY["repeated"]), f"{section}.{family} is defined in several files", places)
            )


def read_model(
    path: str | PathLike[str],
    libraries: Iterable[str | PathLike[str]] = (),
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
) -> Model:
    """Read a model from a YAML file and the library files whose definitions it uses."""
    return _read_documents((path, *libraries), libraries=True, max_rows=checked_max_rows(max_rows))


def _read_documents(
    paths: Iterable[str | PathLike[str]], *, libraries: bool = False, max_rows: int = DEFAULT_MAX_ROWS
) -> Model:
    entries: list[Entry] = []
    sources: list[_Source] = []
    refusals: list[Refusal] = []
    paths = tuple(paths)
    for index, written_path in enumerate(paths):
        path = Path(written_path)
        name = str(path)
        library = libraries and index > 0
        require_document_reader(name)
        try:
            entry, raw = read_entry(path, refusals, compact=json_entry if len(paths) == 1 else None)
        except Refused as error:
            entries.append(Entry({}, Place(name)))
            sources.append(_Source(name, b"", library=library))
            refusals.extend(error.refusals)
        else:
            entries.append(entry)
            sources.append(_Source(name, raw, library=library))
            del entry
    return _load(entries, tuple(sources), refusals, max_rows)


def build_model(
    document: Mapping[T, object] | Document,
    libraries: Iterable[Mapping[T, object]] = (),
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
) -> Model:
    """Build a model from a mapping or a `Document`, with its libraries of definitions as mappings."""
    written = tuple(libraries)
    if any(isinstance(library, Document) for library in written):
        raise TypeError("libraries must be mappings: a Document is accepted only as the model document")
    return _build((document, *written), libraries=True, max_rows=checked_max_rows(max_rows))


@dataclass(frozen=True, slots=True)
class Results:
    """Recorded forwarding tables and time runs, read apart from the model they belong to."""

    _model: Model = field(repr=False)
    time_runs: tuple[TimeRunResult, ...] = ()
    _time_records: Mapping[str, RecordValue] = field(default_factory=dict[str, RecordValue], repr=False)

    @property
    def time_studies(self) -> tuple[TimeStudy, ...]:
        """Group recorded time runs by model, question, study and task."""
        return time_studies(self.time_runs, self._time_records)

    @property
    def results(self) -> Table:
        """Return the table of recorded results."""
        return self._model.results

    @property
    def sources(self) -> tuple[Source, ...]:
        """Return the input the results were read from."""
        return self._model.sources


def _results_sections(entry: Entry, source: str, issues: list[Refusal]) -> dict[str, Entry]:
    position = mapping(READING["results"])
    allowed = schema_names(position["holds"])
    for key, value in fields(entry, "results document").items():
        if key not in allowed:
            issues.append(
                Refusal(
                    str(position["refusal"]),
                    f"Write only results in this document; remove {key!r}",
                    (value.place,),
                )
            )
    if issues:
        raise Refused(ordered_refusals(issues, (source,)))
    return fields(entry, "results document")


def _load_results_entry(entry: Entry, source: _Source, issues: list[Refusal], max_rows: int) -> Results:
    body = _results_sections(entry, source.name, issues)
    forwarding = replace(entry, value={key: item for key, item in body.items() if key != "time_runs"})
    return _load_results(forwarding, body, source, max_rows)


def _load_results(entry: Entry, written: Mapping[str, object], source: _Source, max_rows: int) -> Results:
    """Read a results document: `entry` has its forwarding records, and `written` its `time_runs`."""
    model = _load([entry], (source,), [], checked_max_rows(max_rows))
    timed = ()
    if "time_runs" in written:
        timed = read_time_rows(written["time_runs"], model.results, source.name)
    return Results(model, timed, capture_records(model.results, timed))


def build_results(document: Mapping[T, object], *, max_rows: int = DEFAULT_MAX_ROWS) -> Results:
    """Read recorded results from a mapping."""
    source = _Source("<results#1>", b"", producer=True)
    issues: list[Refusal] = []

    def normalized(part: object) -> Entry:
        return producer_entry(part, Place(source.name), issues, nullable=diagnostic_null)

    body = cast(object, document)
    if (
        type(body) is not dict
        or not all(type(key) is str for key in cast(dict[object, object], body))
        or not is_plain(cast(dict[str, object], body).get("time_runs"))
    ):
        return _load_results_entry(normalized(document), source, issues, max_rows)
    written = cast(dict[str, object], body)
    try:
        rest = normalized({key: value for key, value in written.items() if key != "time_runs"})
        _results_sections(rest, source.name, issues)
        return _load_results(rest, written, source, max_rows)
    except Refused:
        # Values that no document can hold are told first and together, wherever they stand.
        issues.clear()
        _results_sections(normalized(written), source.name, issues)
        raise


def read_results(path: str | PathLike[str], *, max_rows: int = DEFAULT_MAX_ROWS) -> Results:
    """Read recorded results from a file."""
    filename = Path(path)
    require_document_reader(str(filename))
    issues: list[Refusal] = []
    entry, raw = read_entry(filename, issues, nullable=diagnostic_null)
    return _load_results_entry(entry, _Source(str(filename), raw), issues, max_rows)


def _build(
    documents: Sequence[Mapping[T, object] | Document],
    *,
    libraries: bool = False,
    max_rows: int = DEFAULT_MAX_ROWS,
) -> Model:
    entries: list[Entry] = []
    sources: list[_Source] = []
    refusals: list[Refusal] = []
    for index, document in enumerate(documents):
        source = f"<records#{index + 1}>"
        library = libraries and index > 0
        if isinstance(document, Document):
            entry, data, part = document_source(document, packed=len(documents) == 1)
            entries.append(entry)
            sources.append(_Source(entry.place.source, data, library=library, part=part))
            del entry
            continue
        try:
            reader = model_entry if len(documents) == 1 else producer_entry
            entry = reader(document, Place(source), refusals)
        except Refused as error:
            entries.append(Entry({}, Place(source)))
            sources.append(_Source(source, b"", producer=True, library=library))
            refusals.extend(error.refusals)
        else:
            entries.append(entry)
            sources.append(
                _Source(
                    source, marshal.dumps(cast(Any, records(entry, document))), producer=True, library=library
                )
            )
            del entry
    return _load(entries, tuple(sources), refusals, max_rows)


def model_document(model: Model) -> dict[str, DocumentValue]:
    """Return the composed declarations as new plain maps, lists and scalars, as `write_model` writes them."""
    with model._digest_lock:  # pyright: ignore[reportPrivateUsage]
        snapshot = model._written_statements()  # pyright: ignore[reportPrivateUsage]
    if snapshot.write_refusals:
        raise Refused(snapshot.write_refusals)
    return cast(dict[str, DocumentValue], authored_records(snapshot.authored))


def write_model(model: Model, *, compact: bool = False) -> str:
    """Return the model as YAML text, or as compact JSON.

    The text includes the library definitions, and a model read from it equals this one.
    """
    if compact:
        return compact_document(model_document(model))
    with model._digest_lock:  # pyright: ignore[reportPrivateUsage]
        text = write_value(cast(RecordValue, model_document(model)))
        if model._document_digest is None:  # pyright: ignore[reportPrivateUsage]
            object.__setattr__(
                model, "_document_digest", "sha256:" + sha256(text.encode("utf-8")).hexdigest()
            )
        return text


def select(model: Model, selection: object) -> Rows:
    """Return the rows that a selection, written with its section key, finds in the model."""
    refusals: list[Refusal] = []
    entry = producer_entry(selection, Place("<selection>"), refusals)
    if refusals:
        raise Refused(refusals)
    return select_typed(model.tables(), entry)


def failure_pool(model: Model, selection: object, *, allow_empty: bool = False) -> Rows:
    """Return the rows that a failure set with this selection would draw from.

    A selection that finds nothing is refused, or gives no rows with `allow_empty`.
    """
    place = Place("<selection>")
    sources = model._sources  # pyright: ignore[reportPrivateUsage]
    source_names = (place.source, *(source.name for source in sources))
    refusals: list[Refusal] = []
    named = None
    token = NAMED_VALUES.set(None)
    try:
        entry = producer_entry(selection, place, refusals)
        if refusals:
            raise Refused(refusals)
        if named_value_read(entry):
            named = _named_values((_source_entry(source, refusals) for source in sources), sources, refusals)
            if refusals:
                raise Refused(refusals)
            NAMED_VALUES.set(named)
            entry = named.supply(entry)
        body = fields(_record(entry, "failures", "failure pool", refusals=refusals), "failure pool")
        if refusals:
            raise Refused(refusals)
        keys = relation_fields("failures")
        for field in sorted(body.keys() - {*keys, "match", "from"}):
            raise refuse("unknown-key", f"{field} is not a selection field", body[field].place)
        operands: dict[str, RecordValue] = {}
        for field in projected_fields("failures", body):
            operand = project(body[field], None, field, kind="failures")
            assert not isinstance(operand, Projection)
            operands[field] = operand
        role = record_role("failures", body, False, name="set")
        if issues := failure_shape(body, role, entry.place, "failure pool"):
            raise Refused(issues)
        (kind,) = (key for key in keys if key in body)
        try:
            rows = member_selection("failures", kind, None, body, body[kind], model.tables(), {}, {})
        except Refused as error:
            if not allow_empty or [issue.rule for issue in error.refusals] != ["selection-finds-nothing"]:
                raise
            rows = np.empty(0, np.int64)
        if sender := body.get("from"):
            SelectedDirections(model.links, model.nodes).resolve(rows, sender, operands["from"])
            if not len(rows):
                # No link is there to refuse a sender that is not its end.
                try:
                    model.nodes.row(cast(str, operands["from"]))
                except Refused as error:
                    raise Refused(
                        [replace(issue, places=(sender.place,)) for issue in error.refusals]
                    ) from error
        return Rows(kind, immutable(rows, np.int64))
    except Refused as error:
        issues = ordered_refusals(error.refusals, source_names)
        if named is not None and named.reads:
            reads = named.diagnostics()
            issues = tuple(report_named_read(issue, reads, record=place) for issue in issues)
        raise Refused(issues) from error
    finally:
        NAMED_VALUES.reset(token)


@dataclass(frozen=True, slots=True)
class PolicySet:
    """A failure set that a mode of a policy fails, as the model resolved it.

    `pick` is `"any"` or `"probability"` with its `amount`, or `None` when every member fails. `effect` is
    `None` when the set takes its mode's effect. `chances` gives each member's own chance in the order of
    `members` when `amount` is `"steady_state"`. `name` is the address of a set that the mode names, or
    `None` for one written in the mode.
    """

    members: Rows
    pick: str | None
    amount: int | Fraction | str | None
    effect: str | None
    chances: tuple[int | Fraction, ...] | None = None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyMode:
    """One mode of a failure policy: its exact weight, its effect and the sets it fails, in written order."""

    weight: int | Fraction
    effect: str
    failures: tuple[PolicySet, ...]


def failure_policy(model: Model, name: str) -> tuple[PolicyMode, ...]:
    """Return the modes of a failure policy as the model resolved them, in written order."""
    if type(name) is not str:
        raise refuse("type", "failure_policy: name the policy by its address (text)")
    table = model.failures
    selected = table.rows((name,))
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    row = int(selected[0]) if len(selected) == 1 else -1
    if row not in records.policies:
        places = (model.place(int(cast(NumericColumn, table.column("place")).ints[row])),) if row >= 0 else ()
        raise refuse(
            "wrong-kind", f"failure_policy: {name!r} names no failure policy", *places, elements=(name,)
        )

    def resolved(written: int | FailureSet) -> PolicySet:
        named = isinstance(written, int)
        failure = records.sets[written] if named else written
        amount = failure.amount
        exact = model_number(amount) if isinstance(amount, (int, float, Fraction)) else amount
        # A fresh read-only array each time: the caller cannot reshape the model's own pool.
        members = immutable(np.array(failure.pool, dtype=np.int64), np.int64)
        return PolicySet(
            Rows(failure.kind, members),
            failure.pick,
            exact,
            failure.effect,
            failure.chances,
            table.addresses[written] if named else None,
        )

    return tuple(
        PolicyMode(model_number(mode.weight), mode.effect, tuple(resolved(item) for item in mode.failures))
        for mode in records.policies[row].modes
    )

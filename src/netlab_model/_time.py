"""Bind the facts and authored changes of a time question."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from fractions import Fraction
from functools import cache, partial
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, TypeVar, cast

from ._availability import AvailabilityLimit
from ._campaigns import (
    BoundCampaigns,
    TimedCampaign,
    TimedField,
    TimedTarget,
    bind_campaigns,
    bind_values,
    campaign_rows,
)
from ._columns import NumericColumn, State, ValueColumn
from ._consequences import CauseRow, Consequences, Picked
from ._demand_draws import has_drawn_scale
from ._health import (
    BoundReader,
    HealthBound,
    HealthGroup,
    HealthPolicy,
    Rank,
    StateReader,
    rank_reader,
)
from ._integer_text import model_number
from ._link_directions import DirectedFailure
from ._maintenance import DrainActions, Phase, Target, TaskIdentity, plan_rows, selected_kind
from ._question_reading import (
    QUESTION_LIMITS,
    question_group,
    question_reference,
    reference_place,
    written_entry,
    written_field,
)
from ._random import Law
from ._records import (
    Index,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    producer_entry,
    refuse,
)
from ._selection import select_demands, select_typed
from ._studies import StudyPlan, StudySet, plans, study_plan, unique_pick
from ._time_facts import (
    Duration,
    ElementKind,
    durations,
    element_name,
    fact_place,
    required_fact,
    written_duration,
)
from ._value_faults import (
    OutageForm,
    TimedFault,
    ValueReader,
    ValueSource,
    followed_conditions,
    follows,
    read_law,
    start_condition,
    unchanged_carriers,
)
from ._values import rank_value

if TYPE_CHECKING:
    from ._forwarding import ForwardingModel
    from ._model import Model

_TARGETS = ("nodes", "links", "physical")


@dataclass(frozen=True, slots=True)
class FailureProcess:
    kind: ElementKind
    row: int
    uptime: Duration
    repair: Duration


@dataclass(frozen=True, slots=True)
class TimedTask:
    """The work of a plan on one element. `rank` has None for a field of `order` that the element lacks."""

    identity: TaskIdentity
    rank: Rank
    duration: Number
    phases: tuple[Phase, ...]
    model: str | None = dataclass_field(default=None, compare=False, repr=False)
    cause: CauseRow | None = dataclass_field(default=None, compare=False, repr=False)
    # The position in the request's targets of the element that the task changes for campaigns.
    target: int | None = None
    # What the plan's `require` asks of the element before its task starts.
    bounds: tuple[HealthBound, ...] = dataclass_field(default=(), compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class Window:
    """When whole tasks may run. With a `period` the window opens again after each one."""

    start: Number
    end: Number
    period: Number | None = None


@dataclass(frozen=True, slots=True)
class TimedPlan:
    """A plan's tasks. `gate` names static questions, `gate_policies` positions in the request's health.

    At most `max_parallel` tasks are under way together. The tasks of a plan with `campaign` start only when
    campaigns need them, and can start again.
    """

    name: str
    tasks: tuple[TimedTask, ...]
    windows: tuple[Window, ...] | None
    gate: tuple[str, ...]
    gate_policies: tuple[int, ...] = ()
    max_parallel: int | None = None
    campaign: bool = False


@dataclass(frozen=True, slots=True)
class TimeRequest:
    """What a time question asks of a simulator, in the model's time unit."""

    unit: Literal["ms", "s"]
    horizon: Number
    outages: tuple[TimedFault, ...]
    processes: tuple[FailureProcess, ...]
    health: tuple[HealthPolicy, ...]
    # The groups of all policies, and the limits of all domains. Tasks and policies name them by position.
    groups: tuple[HealthGroup, ...]
    limits: tuple[AvailabilityLimit, ...]
    maintenance: tuple[TimedPlan, ...]
    task_alone: bool
    # How long a run must stay without events, within its coverage, before it counts as settled.
    quiet_time: Number
    # When every task must be over. A solver does not need it: the module compares it with the tasks of a run.
    finish_by: Number | None = None
    # What campaigns change: the elements, their fields, and the campaigns in order of start and address.
    targets: tuple[TimedTarget, ...] = ()
    fields: tuple[TimedField, ...] = ()
    campaigns: tuple[TimedCampaign, ...] = ()
    value_sources: tuple[ValueSource, ...] = dataclass_field(default=(), compare=False, repr=False)
    # The identity of the model that produced the request; its timers are read only on that model.
    model: str | None = dataclass_field(default=None, compare=False, repr=False)

    @property
    def separate(self) -> bool:
        """Whether every draw of the question is a run of its own."""
        return (
            bool(self.processes)
            or any(campaign.drawn for campaign in self.campaigns)
            or any(source.drawn for source in self.value_sources)
        )

    def notices(self, covered: Number) -> Iterator[tuple[Number, Picked, Number, Number | None]]:
        """What a run learns of its outages before `covered`: when, the cause, its start and its end.

        A repair at the horizon or later has no end here, since the run does not reach it.
        """
        for fault in self.outages:
            if fault.known_from is None or fault.start >= self.horizon or fault.known_from >= covered:
                continue
            for cause in fault.causes:
                yield fault.known_from, cause, fault.start, fault.end if fault.end < self.horizon else None

    def detection_time(self, model: Model, node: int) -> Number:
        """Return how long the router takes to notice a lost adjacency, or refuse if it is not written."""
        check_producer(self.model, model, "detection_time: the time request")
        return model_number(cast(Number, required_fact(model, model.nodes, node, "detection_time")))

    def fib_update_time(self, model: Model, node: int) -> Number:
        """Return how long the node takes to install new routes, or refuse if it is not written."""
        check_producer(self.model, model, "fib_update_time: the time request")
        return model_number(cast(Number, required_fact(model, model.nodes, node, "fib_update_time")))

    def open_r_timers(self, model: Model, domain: int) -> dict[str, Number]:
        """Return the Open/R timers that the domain writes, by field and in the model's time unit."""
        check_producer(self.model, model, "Open/R timers: the time request")
        timers: dict[str, Number] = {}
        for field in (
            "hold_time",
            "route_delete_delay",
            "linkflap_initial_backoff",
            "linkflap_max_backoff",
            "link_down_delay",
            "link_up_delay",
            "adjacency_delay",
            "hello_time",
            "fastinit_hello_time",
            "debounce_max",
        ):
            column = model.domains.get_column(field)
            if column is not None and column.state[domain] == State.STATED:
                timers[field] = model_number(cast(Number, column.value_at(domain)))
        return timers

    def spf_delay(self, model: Model, domain: int) -> Number:
        """Return how long the domain waits before it computes routes, or refuse if it is not written."""
        check_producer(self.model, model, "spf_delay: the time request")
        return model_number(cast(Number, required_fact(model, model.domains, domain, "spf_delay")))


def _windows(model: Model, row: int) -> tuple[Window, ...] | None:
    table = model.maintenance
    raw = written_field(table, row, "windows")
    if raw is None:
        return None
    windows: list[Window] = []
    for i, item in enumerate(cast(tuple[Mapping[str, Number], ...], raw)):
        start, end = model_number(item["start"]), model_number(item["end"])
        if end <= start:
            raise refuse(
                "range",
                "A window's end must be after its start",
                fact_place(model, table, row, "windows", (Index(i), "end")),
            )
        period = model_number(item["period"]) if "period" in item else None
        if period is not None and period < end - start:
            raise refuse(
                "range",
                f"A window of {end - start} cannot open every {period}. Write a longer period",
                fact_place(model, table, row, "windows", (Index(i), "period")),
            )
        windows.append(Window(start, end, period))
    return tuple(windows)


def _gate(model: Model, row: int) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """The static questions and the health policies that a plan's gate names."""
    questions: dict[str, None] = {}
    policies: dict[int, None] = {}
    for i, name in enumerate(cast(tuple[str, ...], written_field(model.maintenance, row, "gate") or ())):
        place = fact_place(model, model.maintenance, row, "gate", (Index(i),))
        address = name.removeprefix("/")
        group = question_group(model.questions, name)
        policy = model.health.addresses.index(address) if address in model.health.addresses else None
        if group is not None and policy is not None:
            raise refuse(
                "invalid-question",
                f"Gate {name!r} names both a question group and a health policy. Rename one of them",
                place,
                model.place(int(cast(NumericColumn, model.questions.column("place")).ints[group])),
                model.place(int(cast(NumericColumn, model.health.column("place")).ints[policy])),
                elements=(name,),
            )
        if policy is not None:
            policies[policy] = None
        else:
            questions.update(dict.fromkeys(_gate_questions(model, name, place)))
    return tuple(questions), tuple(policies)


def _gate_questions(model: Model, name: str, place: Place) -> tuple[str, ...]:
    table = model.questions
    if question_group(table, name) is None:
        raise refuse(
            "invalid-question",
            f"Gate {name!r} must name a question group or a health policy",
            place,
            elements=(name,),
        )
    members = tuple(
        item
        for row, item in enumerate(table.addresses)
        if item.startswith(name.removeprefix("/") + "/") and not table.column("is_group").value_at(row)
    )
    for member in members:
        row = table.addresses.index(member)
        if written_field(table, row, "type") == "loss_over_time" or all(
            written_field(table, row, field) is None for field in QUESTION_LIMITS
        ):
            raise refuse(
                "invalid-question",
                f"Gate {name!r}: {member!r} has no static bound",
                place,
                elements=(name, member),
            )
        if (conflict := base_conflict(model, row)) is not None:
            field, at = conflict
            raise refuse(
                "invalid-question",
                f"Gate {name!r}: {member!r} writes {field}; a gate question is asked on the run's state, "
                "so it writes no maintenance, forwarding.from or scale from another question",
                place,
                at,
                elements=(name, member),
            )
    return members


def base_conflict(model: Model, row: int) -> tuple[str, Place] | None:
    """Name the written field that would give a question a state or an answer besides its base."""
    table = model.questions
    for field in ("maintenance", "at"):
        if written_field(table, row, field) is not None:
            return field, fact_place(model, table, row, field)
    for field, label in (("forwarding", "forwarding.from"), ("scale", "scale from another question")):
        if question_reference(table, row, field) is not None:
            return label, reference_place(table, row, field, fact_place(model, table, row, field))
    return None


def _bind_plans(
    model: Model,
    question: int,
    raw: RecordValue | None,
    state: Callable[[], StateReader],
    bound: BoundCampaigns,
    identity: str | None = None,
) -> tuple[TimedPlan, ...]:
    """Bind the plans that a question names and those of its campaigns, in address order.

    A task alone starts at zero, so its windows, gate and limits are not read.
    """
    place = fact_place(model, model.questions, question, "maintenance")
    lone = isinstance(raw, Mapping)
    statement = written_entry(model.questions, question, "maintenance")
    named = () if raw is None else plan_rows(model, raw, place, statement=statement)
    reader = _PlanReader(model, state, identity)
    plans: list[TimedPlan] = []
    for row in sorted((*named, *bound.work)):
        if row in bound.work:
            numbers = bound.work[row]
            targets: list[_Work] = [(bound.targets[i].kind, bound.targets[i].row, i) for i in numbers]
        else:
            kind = selected_kind(model, row, place)
            plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
            targets = [(kind, target, None) for target in plan.targets]
        plans.append(reader.read(row, targets, lone))
    return tuple(plans)


# An element, and its position among the targets of campaigns if one of them needs the work.
_Work = tuple[Target, int | DirectedFailure, int | None]


class _PlanReader:
    def __init__(self, model: Model, state: Callable[[], StateReader], identity: str | None) -> None:
        self.model = model
        self.identity = identity
        self.actions = DrainActions(model)
        self.state = state

    def bounds(
        self, row: int, name: str, kind: Target, rows: tuple[int, ...]
    ) -> dict[int, tuple[HealthBound, ...]]:
        reader = BoundReader(self.state().elements, self.model.maintenance, "Maintenance plan")
        return reader.bounds(row, name, kind, rows)

    def read(
        self,
        row: int,
        targets: Sequence[_Work],
        lone: bool,
    ) -> TimedPlan:
        model, table = self.model, self.model.maintenance
        name = table.addresses[row]
        phases = model._maintenance_plans[row].phases  # pyright: ignore[reportPrivateUsage]
        duration = model_number(cast(Number, required_fact(model, table, row, "duration")))
        for i, phase in enumerate(phases):
            if phase.after >= duration:
                raise refuse(
                    "range",
                    f"Maintenance plan {name!r}: a phase after {phase.after} starts when the task of "
                    f"{duration} is over",
                    fact_place(model, table, row, "phases", (Index(i), "after")),
                    elements=(name,),
                )
        gate, policies = ((), ()) if lone else _gate(model, row)
        by_kind: dict[Target, list[int]] = {}
        for kind, target, _ in targets:
            by_kind.setdefault(kind, []).append(
                target.selected.link if isinstance(target, DirectedFailure) else target
            )
        readers = {kind: () if lone else rank_reader(model, table, row, kind) for kind in by_kind}
        required = not lone and written_field(table, row, "require") is not None
        bounds = {
            kind: self.bounds(row, name, kind, tuple(dict.fromkeys(rows)))
            for kind, rows in by_kind.items()
            if required
        }
        tasks: list[TimedTask] = []
        for kind, target, number in targets:
            element = target.selected.link if isinstance(target, DirectedFailure) else target
            tasks.append(
                TimedTask(
                    self.actions.expand(name, kind, target)[0],
                    tuple(rank_value(read(element)) for read in readers[kind]),
                    duration,
                    phases,
                    self.identity,
                    (name, kind, target),
                    number,
                    bounds[kind][element] if required else (),
                )
            )
        most = None if lone else cast("int | None", written_field(table, row, "max_parallel"))
        return TimedPlan(
            name,
            tuple(tasks),
            None if lone else _windows(model, row),
            gate,
            policies,
            most,
            any(number is not None for _, _, number in targets),
        )


def _bind_work(
    model: Model,
    row: int,
    raw: RecordValue | None,
    state: Callable[[], StateReader],
    horizon: Number,
    identity: str | None = None,
) -> tuple[tuple[TimedPlan, ...], BoundCampaigns, tuple[ValueSource, ...]]:
    """The maintenance and the campaigns of a question, and the failures that follow the campaigns."""
    named = written_field(model.questions, row, "campaigns")
    if named and isinstance(raw, Mapping):
        raise refuse(
            "rule-refused",
            "Each task alone starts at zero, and the work of campaigns does not. Ask for them in separate "
            "questions",
            fact_place(model, model.questions, row, "maintenance"),
            fact_place(model, model.questions, row, "campaigns"),
        )
    place = fact_place(model, model.questions, row, "maintenance")
    statement = written_entry(model.questions, row, "maintenance")
    own = () if raw is None else plan_rows(model, raw, place, statement=statement)
    bound, sources = _bind_values(model, row, state, own, horizon) if named else (BoundCampaigns(), ())
    if bound.campaigns:
        _check_gates(model, row, sorted({*own, *bound.work}), bound)
    return _bind_plans(model, row, raw, state, bound, identity), bound, sources


def _check_gates(model: Model, question: int, plan_numbers: Iterable[int], bound: BoundCampaigns) -> None:
    """Refuse a gate question that selects by a value of the start which the run changes."""
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    demands = model._followed_demands  # pyright: ignore[reportPrivateUsage]
    checked: set[str] = set()
    drawn_demands = partial(select_demands, model.tables())
    for plan in plan_numbers:
        for i, name in enumerate(cast(tuple[str, ...], written_field(model.maintenance, plan, "gate") or ())):
            if name in checked or question_group(model.questions, name) is None:
                continue
            checked.add(name)
            place = fact_place(model, model.maintenance, plan, "gate", (Index(i),))
            for member in _gate_questions(model, name, place):
                row = model.questions.addresses.index(member)
                found = [
                    first
                    for study in plans(model.failures, records, "questions", row)
                    for mode in study.modes
                    if mode.weight > 0
                    for item in mode.sets
                    if (first := start_condition(model, bound, item.pick)) is not None
                ]
                for selection in demands.get(row, ()):
                    found += followed_conditions(model, selection, "demands", bound, drawn_demands)
                if found:
                    condition, read = found[0]
                    raise refuse(
                        "not-implemented",
                        f"Gate {name!r}: {member!r} selects by {'.'.join(read.steps)!r}, which campaigns "
                        "of the run change. The gate asks about the network of the moment, and of what "
                        "campaigns set it knows only the capacities that failure sets match. Select by name "
                        "or by a field that stays",
                        condition.place,
                        place,
                        fact_place(model, model.questions, question, "campaigns"),
                        elements=(name, member),
                    )


def _check_deadline(model: Model, row: int, deadline: Number, horizon: Number, has_work: bool) -> None:
    name = element_name(model.questions, row)
    place = fact_place(model, model.questions, row, "finish_by")
    if not has_work:
        raise refuse(
            "presence",
            f"question {name!r}: finish_by is the deadline of maintenance. Write maintenance or campaigns",
            place,
            elements=(name,),
        )
    if model_number(deadline) > model_number(horizon):
        raise refuse(
            "range",
            f"question {name!r}: finish_by {deadline} must not exceed the horizon {horizon}; "
            "a run does not show what ends after it",
            place,
            elements=(name,),
        )


def time_model_refusals(model: Model) -> list[Refusal]:
    issues: list[Refusal] = []
    for kind in _TARGETS:
        table = model.tables()[kind]
        for field in ("time_to_failure", "time_to_repair"):
            if (column := table.get_column(field)) is None:
                continue
            for row in map(int, (column.state == State.STATED).nonzero()[0]):
                try:
                    written_duration(model, table, row, field)
                except Refused as error:
                    issues.extend(error.refusals)
    if (windows := model.maintenance.get_column("windows")) is not None:
        for row in map(int, (windows.state == State.STATED).nonzero()[0]):
            try:
                _windows(model, row)
            except Refused as error:
                issues.extend(error.refusals)
    questions = model.questions
    if not len(questions):
        return issues
    types = questions.column("type")
    if not isinstance(types, ValueColumn) or "loss_over_time" not in types.pool:
        return issues
    code = types.pool.index("loss_over_time")

    @cache
    def state() -> StateReader:
        return StateReader(Consequences(model), None)

    for row in map(int, ((types.state == State.STATED) & (types.codes == code)).nonzero()[0]):
        try:
            horizon = required_fact(model, questions, row, "horizon")
            quiet = written_field(questions, row, "quiet_time")
            if quiet is not None and model_number(cast(Number, quiet)) >= model_number(cast(Number, horizon)):
                name = element_name(questions, row)
                raise refuse(
                    "range",
                    f"question {name!r}: quiet_time {quiet} must be less than the horizon {horizon}; "
                    "no run could stay quiet that long within it",
                    fact_place(model, questions, row, "quiet_time"),
                    elements=(name,),
                )
            raw = written_field(questions, row, "maintenance")
            if (deadline := written_field(questions, row, "finish_by")) is not None:
                work = raw is not None or bool(campaign_rows(model, row))
                _check_deadline(model, row, cast(Number, deadline), cast(Number, horizon), work)
            if raw is not None or written_field(questions, row, "campaigns"):
                _bind_work(model, row, raw, state, model_number(cast(Number, horizon)))
        except Refused as error:
            issues.extend(error.refusals)
    # Several questions can name one plan, whose windows are also checked without any question.
    return list(dict.fromkeys(issues))


# The last digest taken, with the bytes it was taken of: a simulator checks one model's identity at every
# timer it reads, and hashing a large model each time would cost more than the reads.
_last_identity: tuple[bytes, str] | None = None


def model_identity(model: Model) -> str | None:
    """Identify a model as model equality does; a model whose statements are refused has none."""
    global _last_identity
    try:
        written = model._statement_snapshot().comparison  # pyright: ignore[reportPrivateUsage]
    except Refused:
        return None
    last = _last_identity
    if last is not None and last[0] is written:
        return last[1]
    identity = "sha256:" + sha256(written).hexdigest()
    _last_identity = written, identity
    return identity


def check_producer(producer: str | None, model: Model, what: str) -> None:
    """Refuse a model other than the one that produced `what`, before any of its rows is read.

    Rows are positions in one model: the same row of another model, or of the model with another seed, can
    name another element or draw another history. An equal model, such as the same file read again, is
    accepted.
    """
    if producer is None or producer != model_identity(model):
        raise ValueError(f"{what} comes from another model; ask this model for it")


def _outages(
    model: Model, row: int, horizon: Number, bound: BoundCampaigns, identity: str | None
) -> tuple[TimedFault, ...]:
    """The outages at fixed times, whose elements do not depend on what campaigns set."""
    result: list[TimedFault] = []
    for item in _written_outages(model, row):
        if _follows(model, item, bound):
            continue
        name = item.name
        start, end = _outage_period(item, horizon)
        site = item.place("failures")
        try:
            pick = model._failure_records.sets[model.failures.addresses.index(name)]  # pyright: ignore[reportPrivateUsage]
        except (ValueError, KeyError) as error:
            raise refuse(
                "invalid-question", f"Outage {name!r} must name one failure set", site, elements=(name,)
            ) from error
        chosen = unique_pick(StudySet(name, pick))
        if chosen is None:
            raise refuse(
                "invalid-question",
                f"Outage {name!r} leaves a choice; name a set with one outcome",
                site,
                elements=(name,),
            )
        if not chosen and pick.written is not None:
            raise refuse(
                "selection-finds-nothing",
                f"Outage {name!r}: no element matches the values at the start, and the question has no "
                "campaign that changes them",
                site,
                elements=(name,),
            )
        for cause in chosen:
            check_drop_target(model, cause, site)
        known = None
        if "notice" in item.body:
            notice = model_number(cast(Number, item.body["notice"]))
            known = model_number(max(Fraction(0), Fraction(start) - Fraction(notice)))
        result.append(TimedFault(start, end, chosen, model=identity, known_from=known))
    return tuple(result)


@dataclass(frozen=True, slots=True)
class _Outage:
    """One item of `outages`. `place` finds the place of one of its fields."""

    name: str
    body: Mapping[str, RecordValue]
    place: Callable[..., Place]


def _written_outages(model: Model, row: int) -> Iterator[_Outage]:
    table = model.questions
    raw = cast(tuple[Mapping[str, RecordValue], ...], written_field(table, row, "outages") or ())
    for i, item in enumerate(raw):

        def place(*path: str, index: int = i) -> Place:
            return fact_place(model, table, row, "outages", (Index(index), *path))

        yield _Outage(cast(str, item["failures"]).removeprefix("/"), item, place)


def _outage_period(item: _Outage, horizon: Number) -> tuple[Number, Number]:
    if "start" not in item.body:
        raise refuse(
            "presence",
            f"Outage {item.name!r} must state start",
            item.place("start"),
            elements=(item.name,),
        )
    start = model_number(cast(Number, item.body["start"]))
    end = model_number(cast(Number, item.body.get("end", horizon)))
    if end <= start:
        raise refuse("range", "An outage's end must be after its start", item.place("end"))
    return start, end


def _follows(model: Model, item: _Outage, bound: BoundCampaigns) -> bool:
    """Whether an outage depends on the values that the question's campaigns set."""
    if stated := [field for field in ("while", "after", "time_to_repair") if field in item.body]:
        if not bound.fields:
            raise refuse(
                "rule-refused",
                f"Outage {item.name!r}: {stated[0]} follows the values that campaigns set. "
                "Write campaigns, or only start and end",
                item.place(stated[0]),
                elements=(item.name,),
            )
        return True
    if not bound.fields:
        return False
    try:
        studies = _outage_studies(model, item)
    except Refused:
        # The outage at a fixed time says what is wrong with its name.
        return False
    return any(follows(study, bound) for study in studies)


def _outage_studies(model: Model, item: _Outage) -> tuple[StudyPlan, ...]:
    """The policies and sets under a name: one, or every member of a family or group."""
    table, records = model.failures, model._failure_records  # pyright: ignore[reportPrivateUsage]
    try:
        rows = [int(row) for row in table.rows((item.name,))]
    except Refused:
        rows = []
    found: list[int] = []
    for row in rows:
        if table.column("failure_kind").value_at(row) == "group":
            inside = table.addresses[row] + "/"
            found.extend(
                other
                for other, name in enumerate(table.addresses)
                if name.startswith(inside) and table.column("failure_kind").value_at(other) != "group"
            )
        else:
            found.append(row)
    if not found:
        raise refuse(
            "invalid-question",
            f"Outage {item.name!r} must name a failure set, a policy or a family of them",
            item.place("failures"),
            elements=(item.name,),
        )
    return tuple(study_plan(table, records, row) for row in dict.fromkeys(found))


def _outage_form(model: Model, row: int, item: _Outage, horizon: Number) -> OutageForm:
    """Read which of the forms of a failure by value an outage has."""
    body = item.body

    def law(field: str) -> Number | Law:
        values = cast(Mapping[str, RecordValue], body[field])
        return read_law(values, f"Outage {item.name!r}, {field}", lambda key: item.place(field, key))

    def no(field: str, why: str) -> None:
        if field in body:
            raise refuse(
                "rule-refused", f"Outage {item.name!r}: {why}", item.place(field), elements=(item.name,)
            )

    no("notice", "only an outage at a fixed time can be announced, not a failure by value. Leave out notice")
    if "while" in body:
        no("end", "with while: matches the failure ends when the value changes, so leave out end")
        no("time_to_repair", "write either while: matches or time_to_repair, not both")
        after = law("after") if "after" in body else 0
        if "start" in body:
            no("after", "write either start or after, not both")
            return OutageForm(model_number(cast(Number, body["start"])), 0, None)
        return OutageForm(None, after, None)
    if "after" in body or "time_to_repair" in body:
        for field in ("start", "end"):
            no(field, f"after counts from the installation, so leave out {field}")
        if "time_to_repair" not in body:
            raise refuse(
                "presence",
                f"Outage {item.name!r}: write while: matches if the failure lasts as long as the value, or "
                "time_to_repair if it is repaired",
                item.place("after"),
                elements=(item.name,),
            )
        return OutageForm(None, law("after") if "after" in body else 0, law("time_to_repair"))
    start, end = _outage_period(item, horizon)
    return OutageForm(start, 0, model_number(Fraction(end) - Fraction(start)))


def _bind_values(
    model: Model, row: int, state: Callable[[], StateReader], own: Iterable[int], horizon: Number
) -> tuple[BoundCampaigns, tuple[ValueSource, ...]]:
    """Bind the campaigns of a question and the failures that follow their values."""
    own = tuple(own)
    bound, sources = _value_sources(
        model, row, lambda extra: bind_campaigns(model, row, state(), own, horizon, extra), horizon
    )
    if bound.campaigns:
        _check_draws(model, row, bound, sources)
    return bound, sources


T = TypeVar("T")


def sources_over(
    model: Model, row: int, reach: Mapping[tuple[str, str], tuple[Iterable[str], Iterable[RecordValue]]]
) -> tuple[ValueSource, ...]:
    """The failures by value of a time question for elements that can have each of the given values."""
    horizon = model_number(cast(Number, required_fact(model, model.questions, row, "horizon")))
    # They are bound once more if an element that no campaign takes has a value already.
    given = {field: (_listed(addresses), _listed(values)) for field, (addresses, values) in reach.items()}
    return _value_sources(model, row, lambda extra: bind_values(model, given, extra), horizon)[1]


def _listed(items: Iterable[T]) -> tuple[T, ...]:
    """What a caller gives, to be read more than once. One text is one item."""
    return cast(tuple[T, ...], (items,)) if isinstance(items, str) else tuple(items)


def _value_sources(
    model: Model, row: int, bind: Callable[[Iterable[tuple[str, int]]], BoundCampaigns], horizon: Number
) -> tuple[BoundCampaigns, tuple[ValueSource, ...]]:
    """Read the outages that follow values. `bind` numbers the elements, with the ones it is given."""
    bound = bind(())
    if not bound.fields:
        return bound, ()
    chosen = [
        (item, _outage_studies(model, item), _outage_form(model, row, item, horizon))
        for item in _written_outages(model, row)
        if _follows(model, item, bound)
    ]
    others = unchanged_carriers((study for _, studies, _ in chosen for study in studies), bound)
    if others:
        bound = bind(others)
    reader = ValueReader(model, bound)
    sources: list[ValueSource] = []
    for item, studies, form in chosen:
        found = [reader.source(study, form, item.place("failures")) for study in studies]
        if not any(source.cases for source in found):
            raise refuse(
                "selection-finds-nothing",
                f"Outage {item.name!r}: no element matches with any value that the campaigns can give it",
                item.place("failures"),
                elements=(item.name,),
            )
        for source in found:
            for cause in source.causes():
                check_drop_target(model, cause, item.place("failures"))
            sources.append(source)
    return bound, tuple(sources)


def _check_draws(model: Model, row: int, bound: BoundCampaigns, sources: Sequence[ValueSource]) -> None:
    table = model.questions
    name = element_name(table, row)
    drawn = [f"campaign {campaign.name!r}" for campaign in bound.campaigns if campaign.drawn]
    drawn += [f"outage {source.name!r}" for source in sources if source.drawn]
    counted = written_field(table, row, "iterations") is not None
    if drawn and not counted:
        raise refuse(
            "presence",
            f"question {name!r}: {drawn[0]} is drawn in each run. Write iterations and seed",
            fact_place(model, table, row, "campaigns"),
            elements=(name,),
        )
    if (
        counted
        and not drawn
        and all(written_field(table, row, field) is None for field in ("failures", "random_failures"))
    ):
        demands = table.relation("demands").targets_at(row)
        if not has_drawn_scale(model.demands, demands):
            raise refuse(
                "presence",
                f"question {name!r}: nothing in it is drawn. Leave out iterations and seed",
                fact_place(model, table, row, "iterations"),
                elements=(name,),
            )


def _processes(model: Model, row: int) -> tuple[FailureProcess, ...]:
    table = model.questions
    raw = written_field(table, row, "random_failures")
    if raw is None:
        return ()
    place = fact_place(model, table, row, "random_failures")
    entry = written_entry(table, row, "random_failures")
    if entry is None:
        issues: list[Refusal] = []
        entry = producer_entry(raw, place, issues)
        if issues:
            raise Refused(issues)
    selected = select_typed(model.tables(), entry)
    if not len(selected.rows):
        raise refuse("selection-finds-nothing", "random_failures finds no elements", place)
    kind = cast(ElementKind, selected.kind)
    elements = model.tables()[kind]
    rows = tuple(map(int, selected.rows))
    uptimes = durations(model, elements, rows, "time_to_failure")
    repairs = durations(model, elements, rows, "time_to_repair")
    # An element whose rate is zero never fails, so it has no process to run.
    return tuple(
        FailureProcess(kind, row, uptime, repair)
        for row in rows
        if (uptime := uptimes[row]) is not None and (repair := repairs[row]) is not None
    )


def check_drop_target(model: Model, pick: Picked, site: Place) -> None:
    effect, (failure, kind, target) = pick
    if effect != "drop" or kind != "domains":
        return
    assert isinstance(target, int)
    domain = model.domains.addresses[target]
    hint = "Omit the empty domain from the time question"
    elements = (failure, domain)
    for section in _TARGETS:
        members = model.domains.relation(f"contains_{section}").targets_at(target)
        if len(members):
            table = model.tables()[section]
            concrete = table.addresses[int(members[0])]
            whole = ", any: all" if len(table.rows((concrete,))) > 1 else ""
            hint = f"Name the concrete targets instead, for example {{{section}: [{concrete!r}]{whole}}}"
            elements = (*elements, concrete)
            break
    raise refuse(
        "not-implemented",
        f"Time failure {failure!r} cannot drop domain {domain!r}. {hint}",
        site,
        elements=elements,
    )


def check_time_routing(model: Model, policy: ForwardingModel) -> None:
    """Check selected time-question scopes before asking for controller or node timers."""
    if policy.domain is None:
        return
    name = model.domains.addresses[policy.domain]
    if policy.mesh is None:
        if policy.routing in {"shortest_paths", "open_r", "bgp"}:
            return
        scope = "this scope"
        advice = (
            "Write shortest_paths, open_r or bgp here. A centralized_te mesh of the domain can run over it"
        )
    else:
        if policy.routing == "centralized_te":
            return
        name = f"{name}/{policy.mesh}"
        scope = "a mesh"
        advice = "Write centralized_te"
    raise refuse(
        "not-implemented",
        f"{name}: NetLab-Sim does not implement {policy.routing} for {scope}. {advice}",
        policy.place(("routing",)),
        elements=(name,),
    )


def time_request(model: Model, row: int, studies: tuple[StudyPlan, ...]) -> TimeRequest:
    table = model.questions
    identity = model_identity(model)
    horizon = model_number(cast(Number, required_fact(model, table, row, "horizon")))
    quiet = written_field(table, row, "quiet_time")
    quiet_time = 0 if quiet is None else model_number(cast(Number, quiet))
    deadline = written_field(table, row, "finish_by")
    unit = model.units.effective_time
    if studies:
        site = fact_place(model, table, row, "failures")
        for study in studies:
            for mode in study.modes:
                if mode.weight <= 0:
                    continue
                for item in mode.sets:
                    pick = item.pick
                    if pick.kind != "domains" or (pick.effect or mode.effect) != "drop" or pick.amount == 0:
                        continue
                    for i, target in enumerate(pick.pool):
                        if pick.weights is None or pick.weights[i] > 0:
                            check_drop_target(model, ("drop", (item.name, "domains", int(target))), site)
    raw = written_field(table, row, "maintenance")
    alone = isinstance(raw, Mapping)
    state = StateReader(Consequences(model), identity)
    maintenance, bound, sources = _bind_work(model, row, raw, lambda: state, horizon, identity)
    outages = _outages(model, row, horizon, bound, identity)
    processes = _processes(model, row)
    return TimeRequest(
        unit,
        horizon,
        outages,
        processes,
        state.policies,
        state.groups,
        state.limits,
        maintenance,
        alone,
        quiet_time,
        None if deadline is None else model_number(cast(Number, deadline)),
        bound.targets,
        bound.fields,
        bound.campaigns,
        sources,
        model=identity,
    )

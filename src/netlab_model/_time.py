"""Bind the facts and authored changes of a time question."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, cast

from ._availability import Limit
from ._columns import NumericColumn, State, ValueColumn
from ._consequences import CauseRow, Consequences, Picked
from ._health import HealthGroup, HealthPolicy, Rank, StateReader, rank_reader, rank_value
from ._integer_text import model_number
from ._link_directions import DirectedFailure
from ._maintenance import DrainActions, Phase, TaskIdentity, plan_rows
from ._question_reading import (
    DEMAND_BOUNDS,
    question_group,
    question_reference,
    reference_place,
    written_entry,
    written_field,
)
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
from ._selection import select_typed
from ._studies import StudyPlan, StudySet, unique_pick
from ._time_facts import (
    Duration,
    ElementKind,
    durations,
    element_name,
    fact_place,
    required_fact,
    stated_entry,
    written_duration,
)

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
class TimedFault:
    """A fault active from `start` to `end`. `model` identifies the model that produced it."""

    start: Number
    end: Number
    causes: tuple[Picked, ...]
    expand_groups: bool = False
    model: str | None = dataclass_field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class TimedTask:
    """One element's work. `rank` holds `None` for a field of `order` that the element does not state."""

    identity: TaskIdentity
    rank: Rank
    duration: Number
    phases: tuple[Phase, ...]
    model: str | None = dataclass_field(default=None, compare=False, repr=False)
    cause: CauseRow | None = dataclass_field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class Window:
    """When whole tasks may run. With a `period` the window opens again after each one."""

    start: Number
    end: Number
    period: Number | None = None


@dataclass(frozen=True, slots=True)
class TimedPlan:
    """A plan's tasks. `gate` names static questions, `gate_policies` positions in the request's health."""

    name: str
    tasks: tuple[TimedTask, ...]
    windows: tuple[Window, ...] | None
    gate: tuple[str, ...]
    gate_policies: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class TimeRequest:
    """Inputs to a simulator, in the model's time unit."""

    unit: Literal["ms", "s"]
    horizon: Number
    outages: tuple[TimedFault, ...]
    processes: tuple[FailureProcess, ...]
    health: tuple[HealthPolicy, ...]
    # The groups of all policies, and the limits of all domains. Tasks and policies name them by position.
    groups: tuple[HealthGroup, ...]
    limits: tuple[Limit, ...]
    maintenance: tuple[TimedPlan, ...]
    task_alone: bool
    # How long a run must stay without events, within its coverage, before it counts as settled.
    quiet_time: Number
    # When every task must be over. A solver does not need it: the module compares it with the tasks of a run.
    finish_by: Number | None = None
    # The identity of the model that produced the request; its timers are read only on that model.
    model: str | None = dataclass_field(default=None, compare=False, repr=False)

    def detection_time(self, model: Model, node: int) -> Number:
        """Read the live router's timer when observing a lost adjacency."""
        check_producer(self.model, model, "detection_time: the time request")
        return model_number(cast(Number, required_fact(model, model.nodes, node, "detection_time")))

    def fib_update_time(self, model: Model, node: int) -> Number:
        """Read the node's timer when there is a routing table to install."""
        check_producer(self.model, model, "fib_update_time: the time request")
        return model_number(cast(Number, required_fact(model, model.nodes, node, "fib_update_time")))

    def open_r_timers(self, model: Model, domain: int) -> dict[str, Number]:
        """Written Open/R overrides in the domain's time unit."""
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
        """Read the domain's timer when routing changes."""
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
            written_field(table, row, field) is None for field in (*DEMAND_BOUNDS, "max_utilization")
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
    model: Model, question: int, raw: RecordValue, identity: str | None = None
) -> tuple[TimedPlan, ...]:
    """Bind the plans a question names. A task alone starts at zero, so its windows and gate are not read."""
    place = fact_place(model, model.questions, question, "maintenance")
    lone = isinstance(raw, Mapping)
    table = model.maintenance
    actions = DrainActions(model)
    statement = written_entry(model.questions, question, "maintenance")
    plans: list[TimedPlan] = []
    for row in plan_rows(model, raw, place, statement=statement):
        plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
        name = table.addresses[row]
        duration = model_number(cast(Number, required_fact(model, table, row, "duration")))
        for i, phase in enumerate(plan.phases):
            if phase.after >= duration:
                raise refuse(
                    "range",
                    f"Maintenance plan {name!r}: a phase after {phase.after} starts when the task of "
                    f"{duration} is over",
                    fact_place(model, table, row, "phases", (Index(i), "after")),
                    elements=(name,),
                )
        gate, policies = ((), ()) if lone else _gate(model, row)
        readers = () if lone else rank_reader(model, table, row, plan.kind)
        tasks: list[TimedTask] = []
        for target in plan.targets:
            element = target.selected.link if isinstance(target, DirectedFailure) else target
            tasks.append(
                TimedTask(
                    actions.expand(name, plan.kind, target)[0],
                    tuple(rank_value(read(element)) for read in readers),
                    duration,
                    plan.phases,
                    identity,
                    (name, plan.kind, target),
                )
            )
        windows = None if lone else _windows(model, row)
        plans.append(TimedPlan(name, tuple(tasks), windows, gate, policies))
    return tuple(plans)


def _check_deadline(model: Model, row: int, deadline: Number, horizon: Number, has_work: bool) -> None:
    name = element_name(model.questions, row)
    place = fact_place(model, model.questions, row, "finish_by")
    if not has_work:
        raise refuse(
            "presence",
            f"question {name!r}: finish_by is the deadline of maintenance. Write maintenance",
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
                _check_deadline(model, row, cast(Number, deadline), cast(Number, horizon), raw is not None)
            if raw is not None:
                _bind_plans(model, row, raw)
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


def _outages(model: Model, row: int, horizon: Number, identity: str | None) -> tuple[TimedFault, ...]:
    table = model.questions
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    raw = cast(tuple[Mapping[str, RecordValue], ...], written_field(table, row, "outages") or ())
    result: list[TimedFault] = []
    for i, item in enumerate(raw):
        path = (Index(i),)
        name = cast(str, item["failures"]).removeprefix("/")
        start = model_number(cast(Number, item["start"]))
        end = model_number(cast(Number, item.get("end", horizon)))
        if end <= start:
            raise refuse(
                "range",
                "An outage's end must be after its start",
                fact_place(model, table, row, "outages", (*path, "end")),
            )
        try:
            pick = records.sets[model.failures.addresses.index(name)]
        except (ValueError, KeyError) as error:
            raise refuse(
                "invalid-question",
                f"Outage {name!r} must name one failure set",
                fact_place(model, table, row, "outages", (*path, "failures")),
                elements=(name,),
            ) from error
        chosen = unique_pick(StudySet(name, pick))
        site = fact_place(model, table, row, "outages", (*path, "failures"))
        if chosen is None:
            raise refuse(
                "invalid-question",
                f"Outage {name!r} leaves a choice; name a set with one outcome",
                site,
                elements=(name,),
            )
        for cause in chosen:
            check_drop_target(model, cause, site)
        result.append(TimedFault(start, end, chosen, model=identity))
    return tuple(result)


def _processes(model: Model, row: int) -> tuple[FailureProcess, ...]:
    table = model.questions
    raw = written_field(table, row, "random_failures")
    if raw is None:
        return ()
    place = fact_place(model, table, row, "random_failures")
    entry = stated_entry(table, row, "random_failures")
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
        "release-1",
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
    else:
        if policy.routing == "centralized_te":
            return
        name = f"{name}/{policy.mesh}"
        scope = "a mesh"
    raise refuse(
        "release-1",
        f"{name}: NetLab-Sim does not implement {policy.routing} for {scope}",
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
    from ._model import Stated

    unit = cast(Literal["s", "ms"], model.units.time.value) if isinstance(model.units.time, Stated) else "s"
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
    maintenance = () if raw is None else _bind_plans(model, row, raw, identity)
    state = StateReader(Consequences(model), identity)
    outages, processes = _outages(model, row, horizon, identity), _processes(model, row)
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
        model=identity,
    )

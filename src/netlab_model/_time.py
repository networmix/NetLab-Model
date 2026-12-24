"""Bind the facts and authored changes of a time question."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from fractions import Fraction
from functools import cache
from hashlib import sha256
from itertools import combinations
from typing import TYPE_CHECKING, Literal, cast

from ._columns import NumericColumn, State, ValueColumn
from ._consequences import Picked
from ._integer_text import model_number
from ._link_directions import DirectedFailure
from ._maintenance import DrainActions, ExpandedTask, PlanState, TaskIdentity, plan_limits, plan_rows
from ._question_reading import (
    DEMAND_BOUNDS,
    question_reference,
    reference_place,
    written_entry,
    written_field,
)
from ._records import (
    Entry,
    Index,
    KeyPath,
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
from ._tables import LinkTable, Table
from ._traffic import group_label_reader

if TYPE_CHECKING:
    from ._forwarding import ForwardingModel
    from ._model import Model

ElementKind = Literal["nodes", "links", "physical"]
Distribution = Literal["exponential", "constant", "lognormal", "weibull"]
RankValue = str | Number | bool
_RANK_TYPES = (str, int, float, Fraction, bool)
_TARGETS = ("nodes", "links", "physical")


@dataclass(frozen=True, slots=True)
class Duration:
    mean: Number
    distribution: Distribution
    parameter: Number | None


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
    identity: TaskIdentity
    duration: Number
    rank: tuple[RankValue | None, ...]
    drain: PlanState | None
    actions: ExpandedTask = dataclass_field(repr=False)
    model: str | None = dataclass_field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class TimedPlan:
    name: str
    tasks: tuple[TimedTask, ...]
    limits: tuple[tuple[int, tuple[int, ...]], ...]
    windows: tuple[tuple[Number, Number], ...] | None
    gate: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TimeRequest:
    """Inputs to a simulator, in the model's time unit."""

    unit: Literal["ms", "s"]
    horizon: Number
    outages: tuple[TimedFault, ...]
    processes: tuple[FailureProcess, ...]
    maintenance: tuple[TimedPlan, ...]
    task_alone: bool
    # How long a run must stay without events, within its coverage, before it counts as settled.
    quiet_time: Number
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


def _entry(table: Table, row: int, field: str) -> Entry | None:
    column = table.get_column(field)
    if isinstance(column, ValueColumn) and column.entries is not None:
        codes, entries = column.entries
        if (code := int(codes[row])) >= 0:
            return entries[code]
    return None


def fact_place(model: Model, table: Table, row: int, field: str = "", path: KeyPath = ()) -> Place:
    entry = _entry(table, row, field)
    if entry is not None:
        for step in path:
            if isinstance(step, Index) and isinstance(entry.value, tuple):
                entry = entry.value[step.position]
            elif isinstance(step, str) and isinstance(entry.value, dict) and step in entry.value:
                entry = entry.value[step]
            else:
                break
        else:
            return entry.place
    column = table.get_column(field) if field and written_field(table, row, field) is not None else None
    site = cast(NumericColumn, table.column("place")).ints[row] if column is None else column.place[row]
    base = model.place(int(site))
    suffix = (field,) if field and column is None else ()
    return replace(base, key_path=(*base.key_path, *suffix, *path))


def _identity(table: Table, row: int) -> str:
    return table.identity(row) if isinstance(table, LinkTable) else table.addresses[row]


def required_fact(model: Model, table: Table, row: int, field: str) -> RecordValue:
    if (value := written_field(table, row, field)) is not None:
        return value
    name = _identity(table, row)
    raise refuse(
        "missing-fact", f"Write {field} on {name!r}", fact_place(model, table, row, field), elements=(name,)
    )


def _duration(model: Model, table: Table, row: int, field: str, raw: RecordValue) -> Duration:
    value = cast(Mapping[str, RecordValue], raw)
    family = cast(Distribution, value.get("distribution", "exponential"))
    name = _identity(table, row)
    parameter = None
    for key, distribution in (("shape", "weibull"), ("sigma", "lognormal")):
        if family == distribution:
            if key not in value:
                raise refuse(
                    "missing-fact",
                    f"{field} on {name!r}: write {key} for {family}",
                    fact_place(model, table, row, field, (key,)),
                    elements=(name,),
                )
            parameter = model_number(cast(Number, value[key]))
        elif key in value:
            raise refuse(
                "rule-refused",
                f"{field} on {name!r}: {key} is only for {distribution}, not {family}",
                fact_place(model, table, row, field, (key,)),
                elements=(name,),
            )
    return Duration(model_number(cast(Number, value["mean"])), family, parameter)


def _windows(model: Model, row: int) -> tuple[tuple[Number, Number], ...] | None:
    table = model.maintenance
    raw = written_field(table, row, "windows")
    if raw is None:
        return None
    windows: list[tuple[Number, Number]] = []
    for i, item in enumerate(cast(tuple[Mapping[str, Number], ...], raw)):
        start, end = model_number(item["start"]), model_number(item["end"])
        if end <= start:
            raise refuse(
                "range",
                "A window's end must be after its start",
                fact_place(model, table, row, "windows", (Index(i), "end")),
            )
        windows.append((start, end))
    return tuple(windows)


def _gate(model: Model, name: str, place: Place) -> tuple[str, ...]:
    table = model.questions
    group = name.removeprefix("/")
    if group not in table.addresses or not table.column("is_group").value_at(table.addresses.index(group)):
        raise refuse(
            "invalid-question", f"Gate {name!r} must name one question group", place, elements=(name,)
        )
    members = tuple(
        item
        for row, item in enumerate(table.addresses)
        if item.startswith(group + "/") and not table.column("is_group").value_at(row)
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
    if written_field(table, row, "maintenance") is not None:
        return "maintenance", fact_place(model, table, row, "maintenance")
    for field, label in (("forwarding", "forwarding.from"), ("scale", "scale from another question")):
        if question_reference(table, row, field) is not None:
            return label, reference_place(table, row, field, fact_place(model, table, row, field))
    return None


def _rank_problem(left: tuple[RankValue | None, ...], right: tuple[RankValue | None, ...]) -> str | None:
    if not left or not right:
        return "missing ranks"
    for a, b in zip(left, right):
        if a is None or b is None:
            return "missing ranks"
        numeric = type(a) in (int, float, Fraction) and type(b) in (int, float, Fraction)
        if type(a) is not type(b) and not numeric:
            return "incomparable ranks"
        if a != b:
            return None
    return "tied ranks" if len(left) == len(right) else "incomparable ranks"


@dataclass(frozen=True, slots=True)
class _Plan:
    row: int
    duration: Number
    ranks: tuple[tuple[RankValue | None, ...], ...]
    gate: tuple[str, ...]
    limits: tuple[tuple[int, tuple[int, ...]], ...]


def _bind_plans(model: Model, question: int, raw: RecordValue) -> tuple[_Plan, ...]:
    place = fact_place(model, model.questions, question, "maintenance")
    lone = isinstance(raw, Mapping)
    plans: list[_Plan] = []
    membership: list[tuple[int, int, str]] = []
    competing: list[list[tuple[int, int, str]]] = []
    gated = False
    table = model.maintenance
    tables = model.tables()
    statement = written_entry(model.questions, question, "maintenance")
    for row in plan_rows(model, raw, place, statement=statement):
        plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
        duration = model_number(cast(Number, required_fact(model, table, row, "duration")))
        gate_name = None if lone else cast(str | None, written_field(table, row, "gate"))
        gate = () if gate_name is None else _gate(model, gate_name, fact_place(model, table, row, "gate"))
        gated |= gate_name is not None
        tasks: list[tuple[int, int, str]] = []
        limits = () if lone else plan_limits(model, plan)
        if not lone:
            for i, target in enumerate(plan.targets):
                record = target.selected.link if isinstance(target, DirectedFailure) else target
                name = _identity(tables[plan.kind], record)
                if isinstance(target, DirectedFailure):
                    name += f" from {model.nodes.addresses[target.selected.from_]}"
                tasks.append((len(plans), i, name))
            for cap, buckets in limits:
                sizes = Counter(buckets)
                groups: dict[int, list[tuple[int, int, str]]] = {}
                for task, bucket in zip(tasks, buckets, strict=True):
                    if sizes[bucket] > cap:
                        groups.setdefault(bucket, []).append(task)
                competing.extend(groups.values())
            membership.extend(tasks)
        plans.append(_Plan(row, duration, ((),) * len(plan.targets), gate, limits))

    @cache
    def order(plan_index: int) -> tuple[Callable[[int], RecordValue | None], ...]:
        row = plans[plan_index].row
        plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
        paths = cast(tuple[str, ...], written_field(table, row, "order") or ())
        site = fact_place(model, table, row, "order")
        return tuple(group_label_reader(tables, field, site, plan.kind, allow_absent=True) for field in paths)

    @cache
    def rank(plan_index: int, task_index: int) -> tuple[RankValue | None, ...]:
        plan = model._maintenance_plans[plans[plan_index].row]  # pyright: ignore[reportPrivateUsage]
        target = plan.targets[task_index]
        row = target.selected.link if isinstance(target, DirectedFailure) else target
        values = tuple(read(row) for read in order(plan_index))
        return tuple(
            model_number(value)
            if isinstance(value, float)
            else value
            if isinstance(value, _RANK_TYPES)
            else None
            for value in values
        )

    ranks: dict[tuple[int, int], tuple[RankValue | None, ...]] = {}
    compared = (membership,) if gated else competing
    for group in compared:
        for (a, i, left), (b, j, right) in combinations(group, 2):
            rank_a, rank_b = rank(a, i), rank(b, j)
            if problem := _rank_problem(rank_a, rank_b):
                raise refuse(
                    "invalid-question",
                    f"Competing tasks {table.addresses[plans[a].row]}/{left} and "
                    f"{table.addresses[plans[b].row]}/{right}: {problem} {rank_a!r} and {rank_b!r}; "
                    "write distinct comparable order values",
                    place,
                    elements=(left, right),
                )
            ranks[a, i], ranks[b, j] = rank_a, rank_b
    return tuple(
        replace(plan, ranks=tuple(ranks.get((i, j), ()) for j in range(len(plan.ranks))))
        for i, plan in enumerate(plans)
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
                    _duration(model, table, row, field, cast(RecordValue, column.value_at(row)))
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
                name = _identity(questions, row)
                raise refuse(
                    "range",
                    f"question {name!r}: quiet_time {quiet} must be less than the horizon {horizon}; "
                    "no run could stay quiet that long within it",
                    fact_place(model, questions, row, "quiet_time"),
                    elements=(name,),
                )
            if (raw := written_field(questions, row, "maintenance")) is not None:
                _bind_plans(model, row, raw)
        except Refused as error:
            issues.extend(error.refusals)
    return issues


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
    entry = _entry(table, row, "random_failures")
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
    return tuple(
        FailureProcess(
            kind,
            target,
            _duration(
                model,
                elements,
                target,
                "time_to_failure",
                required_fact(model, elements, target, "time_to_failure"),
            ),
            _duration(
                model,
                elements,
                target,
                "time_to_repair",
                required_fact(model, elements, target, "time_to_repair"),
            ),
        )
        for target in map(int, selected.rows)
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
    maintenance: list[TimedPlan] = []
    if raw is not None:
        realize = DrainActions(model)
        for bound in _bind_plans(model, row, raw):
            plan = model._maintenance_plans[bound.row]  # pyright: ignore[reportPrivateUsage]
            name = model.maintenance.addresses[bound.row]
            tasks: list[TimedTask] = []
            for target, rank in zip(plan.targets, bound.ranks, strict=True):
                task = realize.task(name, plan, target)
                tasks.append(
                    TimedTask(
                        task[0],
                        bound.duration,
                        rank,
                        realize.state((task,)) if alone else None,
                        task,
                        model=identity,
                    )
                )
            maintenance.append(
                TimedPlan(
                    name,
                    tuple(tasks),
                    bound.limits,
                    None if alone else _windows(model, bound.row),
                    bound.gate,
                )
            )
    outages, processes = _outages(model, row, horizon, identity), _processes(model, row)
    return TimeRequest(
        unit, horizon, outages, processes, tuple(maintenance), alone, quiet_time, model=identity
    )

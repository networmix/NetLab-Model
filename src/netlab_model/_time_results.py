"""Read a simulator's time tables without rerunning the simulation."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Literal, Never, SupportsIndex, cast

from ._grammar import address_order
from ._integer_text import decimal_text, exact_number, read_fraction
from ._loads import LoadRoster, LoadSeries
from ._question_reading import written_field
from ._records import (
    Index,
    Number,
    Place,
    RecordValue,
    owned_value,
    refuse,
    value_key,
)
from ._result_outputs import case_index
from ._row_reader import read_rows, written_place
from ._schema import named_type
from ._tables import Table
from ._time_recovery import _OPERATIONS, check_recovery  # pyright: ignore[reportPrivateUsage]
from ._values import form_key

if TYPE_CHECKING:
    from ._given_table import BoundTable

Row = Mapping[str, RecordValue]
Exact = int | Fraction
Period = tuple[Exact, Exact]


def _write_exact(value: RecordValue) -> RecordValue:
    if isinstance(value, Fraction):
        if value.denominator == 1:
            return value.numerator
        return f"{decimal_text(value.numerator)}/{decimal_text(value.denominator)}"
    if isinstance(value, Mapping):
        return {key: _write_exact(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(_write_exact(item) for item in value)
    return value


@dataclass(frozen=True, slots=True)
class TimeRunResult:
    """The tables of one run in the units that the run states."""

    context: Row
    run: Row
    loss: tuple[Row, ...]
    downtime: tuple[Row, ...]
    peak: Row | None
    convergence: Row
    # Work and health transition rows include the effect of that event on the network.
    events: tuple[Row, ...]
    delivery: tuple[Row, ...] | None = None
    tables_at: tuple[Row, ...] | None = None
    loads: tuple[LoadSeries, ...] | None = None
    # One row per group of the health policies, then one per plan. Both are empty without a baseline.
    health: tuple[Row, ...] = ()
    tasks: tuple[Row, ...] = ()
    # One row per campaign, then one per field that campaigns set. The module derives both from the events.
    campaigns: tuple[Row, ...] = ()
    values: tuple[Row, ...] = ()
    # The routing changes of the run and the steps that led to them. None unless they were asked for.
    recovery: Row | None = None
    # The direction with the greatest share of its capacity in use, in each interval. None unless asked for.
    fullest: tuple[Row, ...] | None = None

    def record(self) -> dict[str, RecordValue]:
        """Return a document row, encoding exact amounts as fraction text.

        The row leaves out `loads`, whose directions only the study's `scopes` name.
        """
        record: dict[str, RecordValue] = {
            "context": self.context,
            "run": self.run,
            "loss": self.loss,
            "downtime": self.downtime,
            "convergence": self.convergence,
            "events": self.events,
        }
        for name, value in (
            ("peak", self.peak),
            ("delivery", self.delivery),
            ("tables_at", self.tables_at),
            ("recovery", self.recovery),
            ("fullest", self.fullest),
        ):
            if value is not None:
                record[name] = value
        if self.health:
            record["health"] = self.health
        if self.tasks:
            # A document row leaves out the end of an unfinished plan.
            record["tasks"] = tuple(
                {key: value for key, value in row.items() if key != "end" or cast(object, value) is not None}
                for row in self.tasks
            )
        if self.campaigns:
            record["campaigns"] = tuple(
                {key: value for key, value in row.items() if cast(object, value) is not None}
                for row in self.campaigns
            )
        if self.campaigns or self.values:
            record["values"] = self.values
        return {key: _write_exact(value) for key, value in record.items()}

    @property
    def covered(self) -> Period:
        return cast(Period, self.run["covered"])

    @property
    def lost_volume_unit(self) -> tuple[str, str]:
        """The rate unit and the time unit whose product measures a lost volume."""
        return cast(str, self.run["rate_unit"]), cast(str, self.run["time_unit"])


@dataclass(frozen=True, slots=True)
class TimeStudy:
    """The runs of one study of a time question, for one task if tasks are taken one at a time."""

    runs: tuple[TimeRunResult, ...]
    records: Row = field(default_factory=dict[str, RecordValue])
    bound_records: Mapping[str, BoundTable] = field(
        default_factory=dict[str, "BoundTable"], compare=False, repr=False, kw_only=True
    )
    scopes: tuple[LoadRoster, ...] | None = field(default=None, kw_only=True)

    @property
    def load_basis(self) -> Literal["traffic"] | None:
        """The basis of the runs' load series, or `None` without series."""
        return None if self.scopes is None else "traffic"

    def value(
        self,
        quantity: Literal["lost", "downtime", "peak", "stable_from"],
        case: SupportsIndex,
        *,
        occurrence: SupportsIndex | None = None,
        control: bool = False,
    ) -> Exact | tuple[Exact, ...] | None:
        """Return a quantity of one run over the time it covered.

        Give the `occurrence` if the case has several runs. `control` selects the undrawn control.
        """
        if quantity not in ("lost", "downtime", "peak", "stable_from"):
            raise ValueError(f"Unknown time quantity {quantity!r}")
        case = case_index(case)
        if occurrence is not None:
            occurrence = case_index(occurrence, "occurrence")
        if type(control) is not bool:
            raise ValueError(f"control is True or False, not {control!r}")
        if control and occurrence is not None:
            raise ValueError("An undrawn control has no occurrence")
        matches = tuple(
            run
            for run in self.runs
            if run.context["case"] == case
            and (occurrence is None or run.context.get("occurrence") == occurrence)
            and (not control or run.context.get("control") is True)
        )
        if len(matches) != 1:
            raise refuse(
                "invalid-result", f"Select one time run for case {case}; give its occurrence if needed"
            )
        run = matches[0]
        if run.run["status"] == "incomplete_baseline":
            return None
        if quantity == "lost":
            volumes = tuple(cast(Exact, row["volume"]) for row in run.loss if row["period"] == run.covered)
            return sum(volumes) if volumes else None
        if quantity == "downtime":
            return tuple(cast(Exact, row["duration"]) for row in run.downtime if row["period"] == run.covered)
        if quantity == "peak":
            return None if run.peak is None else cast(Exact, run.peak["utilization"])
        return cast(Exact | None, run.convergence.get("stable_from"))


@dataclass(frozen=True, slots=True)
class MaintenanceFinish:
    """How the maintenance of one study ended over its runs, without the undrawn control.

    `in_time` is the share of runs in which every task was over by `finish_by`, or `None` without a deadline.
    `unfinished` is the number of draws, or the chance of the cases of an exact study, in which a task was not
    over when coverage ended. A campaign must also be finished by the deadline, or displaced by a later one.
    """

    in_time: Fraction | None
    unfinished: Fraction | int


def group_intervals(
    events: Iterable[Mapping[str, Any]], end: Fraction | int
) -> tuple[list[list[object]], list[list[object]]]:
    """The intervals before `end` in which a group was broken, and in which each phase drained it."""

    def intervals(begin: str, finish: str) -> list[list[object]]:
        found: list[list[object]] = []
        opened: Mapping[str, Any] | None = None
        for event in (*(row for row in events if row["kind"] in (begin, finish)), {"instant": end}):
            if opened is not None and opened["instant"] < event["instant"]:
                phase = [opened["phase"]] if "phase" in opened else []
                found.append([opened["instant"], event["instant"], *phase])
            opened = event if event.get("kind") == begin else None
        return found

    events = tuple(events)
    return intervals("health_broken", "health_restored"), intervals("health_phase", "health_end")


def task_course(
    events: Iterable[Mapping[str, Any]], end: Fraction | int
) -> tuple[Fraction | int | None, Fraction | int | None, bool]:
    """When a task last started and when it ended, and whether a report at `end` says that it is not done.

    A task that starts and has neither an end nor a report was done exactly at the end of coverage.
    """
    start: Fraction | int | None = None
    ended: Fraction | int | None = None
    reported = False
    for event in events:
        kind, instant = event["kind"], event["instant"]
        running = start is not None and ended is None
        if kind == "task_start":
            follows = start is None
        elif kind in ("task_phase", "task_return", "task_end"):
            follows = running
        elif kind in ("task_still_running", "task_never_started"):
            follows = instant == end and running == (kind == "task_still_running") and ended is None
            reported = True
        else:
            continue
        if not follows:
            raise ValueError(f"{kind} at {instant} does not follow from the task's earlier events")
        if kind == "task_start":
            start = instant
        elif kind == "task_return":
            start = None
        elif kind == "task_end":
            ended = instant
    return start, ended, reported


@dataclass(frozen=True, slots=True)
class CampaignWork:
    """What campaigns did to one target through one plan, and what is left at the end.

    Each job has its start, its end or `None`, and the values it sets. An interrupted one has the values it
    would have set. A job is `running` at the end of coverage if a report there says so. `waiting` says that
    the target still needs work then.
    """

    jobs: tuple[tuple[Exact, Exact | None, Mapping[str, Any]], ...]
    interrupted: tuple[tuple[Exact, Exact, Mapping[str, Any]], ...]
    running: bool
    waiting: bool


def campaign_work(events: Iterable[Mapping[str, Any]], end: Exact) -> CampaignWork:
    """Follow the work of one task for campaigns. It can start again after an end or an interruption."""
    jobs: list[tuple[Exact, Exact | None, Mapping[str, Any]]] = []
    interrupted: list[tuple[Exact, Exact, Mapping[str, Any]]] = []
    active: tuple[Exact, Mapping[str, Any]] | None = None
    report: str | None = None
    queued = False
    for event in events:
        kind, instant = event["kind"], event["instant"]
        if kind in ("task_start", "task_wait"):
            follows = active is None
        elif kind == "task_withdrawn":
            follows = queued
        elif kind in ("task_phase", "task_return", "task_end", "task_interrupt"):
            follows = active is not None
        elif kind in ("task_still_running", "task_never_started"):
            follows = instant == end and (active is not None) == (kind == "task_still_running")
        else:
            continue
        if not follows or report is not None:
            raise ValueError(f"{kind} at {instant} does not follow from the task's earlier events")
        if kind in ("task_start", "task_end") and not event.get("set"):
            raise ValueError(f"{kind} at {instant} needs the values that the work sets")
        queued = kind in ("task_wait", "task_return")
        if kind == "task_start":
            active = instant, event["set"]
        elif kind in ("task_still_running", "task_never_started"):
            report = kind
        elif active is not None and kind != "task_phase":
            if kind == "task_end":
                if form_key(event["set"]) != form_key(active[1]):
                    raise ValueError(f"task_end at {instant} sets other values than its task_start")
                jobs.append((active[0], instant, active[1]))
            else:
                interrupted.append((active[0], instant, active[1]))
            active = None
    if queued:
        raise ValueError("a target that waits needs its task_start, task_withdrawn or task_never_started")
    if active is not None:
        jobs.append((active[0], None, active[1]))
    return CampaignWork(
        tuple(jobs), tuple(interrupted), report == "task_still_running", report == "task_never_started"
    )


def campaign_totals(works: Iterable[CampaignWork], end: Exact) -> dict[str, Any]:
    """The totals of a plan that campaigns use. The targets that wait at the end count as not started."""
    done = running = waiting = 0
    last: Exact = 0
    for work in works:
        waiting += work.waiting
        running += work.running
        for _, ended, _ in work.jobs[: len(work.jobs) - work.running]:
            done += 1
            last = max(last, end if ended is None else ended)
    return {
        "done": done,
        "not_started": waiting,
        "not_finished": running,
        "end": None if waiting or running else last,
    }


def _spans(marks: Iterable[tuple[Exact, tuple[object, ...] | None]], end: Exact) -> list[list[object]]:
    """Intervals of positive length, each from a mark with a value to the next mark or the end."""
    found: list[list[object]] = []
    opened: tuple[Exact, tuple[object, ...]] | None = None
    for instant, value in (*marks, (end, None)):
        if opened is not None and opened[0] < instant:
            found.append([opened[0], instant, *opened[1]])
        opened = None if value is None else (instant, value)
    return found


def campaign_course(
    name: str, start: Exact, stages: int, targets: int, events: Iterable[Mapping[str, Any]], end: Exact
) -> dict[str, Any]:
    """The row of one campaign: its stages, when it was sick or displaced, and how it stood at the end.

    `affected` counts the different targets that were unhealthy with its values, sick or not. The events name
    them, and an unhealthy target of a sick campaign is one of those.
    """
    opened: list[dict[str, Any]] = []
    sick: list[tuple[Exact, tuple[object, ...] | None]] = []
    affected: list[list[Exact]] = []
    displaced: list[tuple[Exact, tuple[object, ...] | None]] = []
    hurt: set[object] = set()
    ill = gone = False
    finished: Exact | None = None
    outcome, since = "not_started", None
    for event in events:
        kind, instant = event["kind"], event["instant"]
        position = len(opened) - 1
        follows = position >= 0 and outcome != "closed"
        named = {value_key(target) for target in event.get("targets", ())}
        if len(named) != len(event.get("targets", ())):
            raise ValueError(f"{kind} at {instant} names a target twice")
        if kind == "campaign_stage":
            follows = (
                event["stage"] == position + 1 < stages
                and not ill
                and not gone
                and outcome in ("not_started", "running")
                and (position >= 0 or instant == start)
            )
        elif kind == "campaign_finished":
            follows = outcome == "running" and event["stage"] == position == stages - 1 and not ill
        elif kind == "campaign_closed":
            follows &= ill and event["stage"] == position
        elif kind == "campaign_well":
            follows &= ill
        elif kind in ("campaign_displaced", "campaign_restored"):
            follows &= gone == (kind == "campaign_restored")
        elif kind == "campaign_sick":
            follows &= 0 < event["ill"] == len(named) <= event["of"] <= targets and named <= hurt
        elif kind == "campaign_affected":
            follows &= not gone and bool(named) and not named & hurt
            follows &= event["affected"] == len(hurt) + len(named) <= targets
        if not follows:
            raise ValueError(f"{kind} at {instant} does not follow from the campaign's earlier events")
        if kind == "campaign_stage":
            opened.append({"stage": event["stage"], "start": instant})
            outcome, since = "running", None
        elif kind == "campaign_finished":
            finished = instant if finished is None else finished
            outcome, since = "finished", instant
        elif kind == "campaign_closed":
            sick.append((instant, None))
            displaced.append((instant, None))
            outcome, since = "closed", instant
        elif kind == "campaign_displaced":
            displaced.append((instant, ()))
            gone, outcome, since = True, "displaced", instant
        elif kind == "campaign_restored":
            displaced.append((instant, None))
            gone, outcome, since = False, "running", None
        elif kind == "campaign_affected":
            hurt |= named
            affected.append([instant, event["affected"]])
        else:
            ill = kind == "campaign_sick"
            count = (event["ill"], event["of"]) if ill else None
            # Other targets in the same number are not a new interval.
            if not sick or sick[-1][1] != count:
                sick.append((instant, count))
    if not opened and start < end:
        raise ValueError(f"campaign {name!r} needs its campaign_stage at {start}")
    return {
        "campaign": name,
        "stages": opened,
        "sick": _spans(sick, end),
        "affected": affected,
        "displaced": _spans(displaced, end),
        "finished": finished,
        "outcome": outcome,
        "end": since,
    }


def value_steps(
    field: str,
    initial: Iterable[tuple[Mapping[str, Any], int]],
    changes: Iterable[tuple[Exact, Mapping[str, Any], Mapping[str, Any]]],
    end: Exact,
) -> dict[str, Any]:
    """How many targets hold each value of a field over time, and the most different values at once.

    `initial` counts the targets of each value at zero. A change gives its instant, the value a target had
    and the one it takes, in order of time. A step holds from its start until the next one.
    """
    forms: dict[str, Mapping[str, Any]] = {}
    counts: dict[str, int] = {}

    def add(form: Mapping[str, Any], count: int) -> None:
        key = form_key(form)
        forms.setdefault(key, form)
        counts[key] = counts.get(key, 0) + count

    for form, count in initial:
        add(form, count)
    steps: list[dict[str, Any]] = []

    def step(start: Exact, stop: Exact) -> None:
        held = [{**forms[key], "count": count} for key, count in counts.items() if count]
        if start == stop:
            return
        if steps and form_key(steps[-1]["counts"]) == form_key(held):
            steps[-1]["stop"] = stop
        else:
            steps.append({"start": start, "stop": stop, "counts": held})

    now: Exact = 0
    for instant, before, after in changes:
        step(now, instant)
        now = instant
        add(before, -1)
        add(after, 1)
    step(now, end)
    most = max((len(row["counts"]) for row in steps), default=0)
    return {
        "field": field,
        "steps": steps,
        "most": most,
        "most_time": sum(
            (row["stop"] - row["start"] for row in steps if len(row["counts"]) == most), start=Fraction(0)
        ),
    }


def field_values(
    initial: Mapping[str, Sequence[tuple[Mapping[str, Any], Sequence[object]]]],
    works: Iterable[tuple[object, CampaignWork]],
    end: Exact,
) -> list[dict[str, Any]]:
    """The row of each field, from the value of each target at zero and the work done on it.

    A target is a hashable key. One target takes one job at a time, whatever the plan.
    """
    held = {
        name: {target: form for form, targets in groups for target in targets}
        for name, groups in initial.items()
    }
    jobs: dict[object, list[tuple[Exact, Exact | None, Mapping[str, Any]]]] = {}
    broken: dict[object, list[tuple[Exact, Exact, Mapping[str, Any]]]] = {}
    for target, work in works:
        jobs.setdefault(target, []).extend(work.jobs)
        broken.setdefault(target, []).extend(work.interrupted)
    changes: dict[str, list[tuple[Exact, Mapping[str, Any], Mapping[str, Any]]]] = {
        name: [] for name in initial
    }

    def known(target: object, values: Mapping[str, Any]) -> None:
        for name in values:
            if target not in held.get(name, {}):
                raise ValueError(f"no campaign sets {name!r} on {target!r}")

    for target, done in jobs.items():
        spans = [(start, end if stop is None else stop) for start, stop, _ in (*broken[target], *done)]
        spans.sort()
        if any(stop > start for (_, stop), (start, _) in zip(spans, spans[1:])):
            raise ValueError(f"campaign work on {target!r} overlaps")
        for _, _, values in broken[target]:
            known(target, values)
        for _, stop, values in sorted(done, key=lambda job: job[0]):
            known(target, values)
            for name, form in values.items():
                if stop is not None:
                    changes[name].append((stop, held[name][target], form))
                    held[name][target] = form
    return [
        value_steps(
            name,
            [(form, len(targets)) for form, targets in groups],
            sorted(changes[name], key=lambda change: change[0]),
            end,
        )
        for name, groups in initial.items()
    ]


def maintenance_finish(
    runs: Iterable[tuple[Fraction | int, Sequence[Mapping[str, object]], Sequence[Mapping[str, object]]]],
    deadline: Fraction | int | None,
) -> MaintenanceFinish:
    """Weigh the plans and campaigns of each run. A run without rows measured nothing, so it finished nothing.

    A campaign that was closed is over, but it did not meet the deadline.
    """
    total: Fraction | int = 0
    in_time: Fraction | int = 0
    unfinished: Fraction | int = 0
    for weight, plans, campaigns in runs:
        ends = [cast(Exact | None, plan["end"]) for plan in plans]
        total += weight
        if not ends or None in ends or any(row["outcome"] in ("not_started", "running") for row in campaigns):
            unfinished += weight
        elif (
            deadline is not None
            and max(cast(list[Exact], ends)) <= deadline
            and all(
                row["outcome"] == "displaced"
                or row["outcome"] == "finished"
                and cast(Exact, row["finished"]) <= deadline
                for row in campaigns
            )
        ):
            in_time += weight
    share = None if deadline is None or not total else Fraction(in_time) / total
    return MaintenanceFinish(share, exact_number(Fraction(unfinished)))


def _group_key(context: Row) -> tuple[object, ...]:
    return tuple(
        value_key(context[key]) if key in context else None for key in ("model", "question", "study", "task")
    )


def leaf_key(row: Row) -> tuple[str, int]:
    leaf = cast(Row, row["leaf"])
    return cast(str, leaf["demand"]), cast(int, leaf["expansion"])


def with_convergence_reason(run: TimeRunResult) -> TimeRunResult:
    if run.convergence.get("stable_from") is not None or "reason" in run.convergence:
        return run
    reason = run.run.get("reason", run.run["status"])
    return replace(run, convergence=cast(Row, owned_value({**run.convergence, "reason": reason})))


def own_time_run(run: TimeRunResult) -> TimeRunResult:
    """Own the record fields and sequence of immutable load series of an in-process run."""
    return with_convergence_reason(
        replace(
            run,
            loads=None if run.loads is None else tuple(run.loads),
            **{
                part.name: owned_value(getattr(run, part.name))
                for part in fields(run)
                if part.name != "loads"
            },
        )
    )


def time_studies(runs: tuple[TimeRunResult, ...], records: Row) -> tuple[TimeStudy, ...]:
    groups: dict[object, list[TimeRunResult]] = {}
    for run in runs:
        group = _group_key(run.context)
        groups.setdefault(group, []).append(run)
    studies: list[TimeStudy] = []
    for group in groups.values():
        names = {
            cast(str, capture["table"]).removeprefix("/")
            for run in group
            for capture in run.tables_at or ()
            if "table" in capture
        }
        kept = {name: records[name] for name in sorted(names, key=address_order)}
        studies.append(TimeStudy(tuple(group), cast(Row, owned_value(kept))))
    return tuple(studies)


def capture_names(runs: Iterable[TimeRunResult]) -> set[str]:
    from ._answers_schema import Invalid

    names: set[str] = set()
    for i, run in enumerate(runs):
        for j, capture in enumerate(run.tables_at or ()):
            if "table" in capture:
                name = capture["table"]
                if not isinstance(name, str):
                    raise Invalid(("runs", i, "tables_at", j, "table"), "must be text")
                names.add(name.removeprefix("/"))
    return names


def capture_records(snapshots: Table, runs: tuple[TimeRunResult, ...]) -> Row:
    """Keep the resolved forwarding records actually named by the time runs."""
    names = capture_names(runs)
    records: dict[str, RecordValue] = {}
    for name in sorted(names, key=address_order):
        try:
            row = snapshots.addresses.index(name)
        except ValueError:
            raise refuse("invalid-result", f"No recorded forwarding table {name!r}") from None
        records[name] = {
            field: value
            for field in ("model", "case", "forwarding", "offers")
            if (value := written_field(snapshots, row, field)) is not None
        }
    return cast(Row, owned_value(records))


def capture_quantum(offers: Row) -> Fraction:
    try:
        raw = cast(str | Number, offers["q"])
        return read_fraction(raw)
    except (KeyError, ValueError, ZeroDivisionError, TypeError):
        return Fraction(0)


def _check_fullest(result: TimeRunResult, bad: Callable[..., Never]) -> None:
    """Refuse fullest directions that leave out a part of the run or disagree with its peak."""
    if result.fullest is None:
        return
    reached: Exact = 0
    greatest: tuple[Fraction, Exact, Row] | None = None
    for i, row in enumerate(result.fullest):
        start, end = cast(Period, row["interval"])
        if start != reached or end <= start:
            bad(
                "The fullest directions must follow one another without a gap",
                "fullest",
                Index(i),
                "interval",
            )
        reached = end
        stated = sum(name in row for name in ("direction", "load", "capacity", "ties"))
        if not stated:
            continue
        if stated < 4:
            bad(
                "Give direction, load, capacity and ties, or none of them if no direction has capacity",
                "fullest",
                Index(i),
            )
        load, capacity = cast(Exact, row["load"]), cast(Exact, row["capacity"])
        if not 0 <= load <= capacity or not capacity:
            bad("A load must not exceed its capacity, which must be positive", "fullest", Index(i), "load")
        share = Fraction(load) / capacity
        if greatest is None or share > greatest[0]:
            greatest = share, start, row
    if reached != result.covered[1]:
        bad("The fullest directions must cover the run exactly", "fullest")
    peak = result.peak
    if (
        peak is not None or greatest is not None
        if peak is None or greatest is None
        else (peak["utilization"], peak["start"], len(cast(tuple[Row, ...], peak["directions"])))
        != (*greatest[:2], cast(int, greatest[2]["ties"]) + 1)
        or not _same_direction(cast(tuple[Row, ...], peak["directions"])[0], greatest[2]["direction"])
    ):
        bad("The peak must be the greatest share among the fullest directions", "peak")


def _same_direction(one: Row, other: RecordValue) -> bool:
    """Whether two names of a direction agree in link, sender and, where both state it, receiver."""
    return all(
        cast(str, one[key]).removeprefix("/") == cast(str, value).removeprefix("/")
        for key, value in cast(Row, other).items()
        if key in one
    )


def _check_delivery(
    delivery: tuple[Row, ...],
    intervals: Mapping[object, list[Period]],
    result: TimeRunResult,
    bad: Callable[..., Never],
) -> None:
    """Check that delivery covers every leaf and gives the recorded loss and downtime."""
    covered = result.covered
    if any(value_key(row["leaf"]) not in intervals for row in result.loss):
        bad("Delivery is missing for a leaf with recorded loss", "delivery")
    for periods in intervals.values():
        reached = covered[0]
        for start, end in sorted(periods):
            if start != reached:
                bad(
                    "Overlapping delivery intervals for one leaf"
                    if start < reached
                    else "Delivery intervals for one leaf must cover the run without gaps",
                    "delivery",
                )
            reached = end
        if reached != covered[1]:
            bad("Delivery intervals for one leaf must cover the run without gaps", "delivery")

    volumes: dict[object, Exact] = dict.fromkeys(intervals, 0)
    deficits: dict[object, list[tuple[Exact, Exact, Exact]]] = {}
    shortages: dict[object, list[Period]] = {}
    for i, row in enumerate(delivery):
        offered, delivered = cast(Exact, row["offered"]), cast(Exact, row["delivered"])
        if delivered > offered:
            bad("Delivered rate exceeds the offered rate", "delivery", Index(i), "delivered")
        leaf = cast(Row, row["leaf"])
        demand = value_key(leaf["demand"])
        delta = offered - delivered
        dropped = cast(Mapping[str, Exact], row["loss"])
        if sum(dropped.values()) != delta:
            bad(
                "Delivery loss must account for the difference between offered and delivered",
                "delivery",
                Index(i),
                "loss",
            )
        if delta:
            start, end = cast(Period, row["interval"])
            key = value_key(leaf)
            volumes[key] += delta * (end - start)
            deficits.setdefault(key, []).append((start, end, delta))
            shortages.setdefault(demand, []).append((start, end))
    for i, row in enumerate(result.loss):
        leaf = value_key(row["leaf"])
        start, end = cast(Period, row["period"])
        volume = (
            volumes[leaf]
            if (start, end) == covered
            else sum(delta * max(0, min(end, b) - max(start, a)) for a, b, delta in deficits.get(leaf, ()))
        )
        if volume != row["volume"]:
            bad(
                "Lost volume must equal the volume lost in the delivery intervals", "loss", Index(i), "volume"
            )
    for shortage in shortages.values():
        merged: list[Period] = []
        for start, end in sorted(shortage):
            if merged and start <= merged[-1][1]:
                start, end = merged[-1][0], max(end, merged[-1][1])
                merged.pop()
            merged.append((start, end))
        shortage[:] = merged
    for i, row in enumerate(result.downtime):
        start, end = cast(Period, row["period"])
        duration = sum(
            max(0, min(end, b) - max(start, a)) for a, b in shortages.get(value_key(row["demand"]), ())
        )
        if duration != row["duration"]:
            bad("Downtime must equal the time with undelivered traffic", "downtime", Index(i), "duration")


def _check_run(
    result: TimeRunResult, site: Callable[..., Place], snapshots: Table | Mapping[str, RecordValue]
) -> TimeRunResult:
    from ._answers_schema import Invalid, check_recorded_event

    def bad(message: str, *path: str | Index) -> Never:
        raise refuse("invalid-result", message, site(*path))

    covered = result.covered
    horizon = cast(Exact, result.run["horizon"])
    if covered[0] != 0 or covered[1] > horizon:
        bad("Coverage must start at zero and end at or before the horizon", "run", "covered")
    if result.run["status"] in {"gate_refused", "disputed"} and "reason" not in result.run:
        bad("A refused gate or a disputed order must record its reason", "run", "reason")
    for name in ("health", "tasks", "campaigns", "values"):
        if result.run["status"] == "incomplete_baseline" and getattr(result, name):
            bad(f"A run without a baseline measures no {name}", name)
    if (
        result.run["status"] in {"converged", "deadline_exceeded"}
        and covered[1] != horizon
        or result.run["status"] == "incomplete_baseline"
        and covered[1] != 0
    ):
        bad("Recorded coverage does not match the run status", "run", "covered")
    if "occurrence" in result.context and result.context.get("control"):
        bad("A drawn occurrence cannot be an undrawn control", "context", "occurrence")

    coverage: dict[str, set[object]] = {"loss": set(), "downtime": set()}
    identified: dict[str, set[object]] = {"loss": set(), "downtime": set()}
    delivered: dict[object, list[Period]] = {}
    demands_with_loss: set[object] = set()
    demands_with_shortage: set[object] = set()
    for name, rows, key, time_field in (
        ("loss", result.loss, "leaf", "period"),
        ("downtime", result.downtime, "demand", "period"),
        ("delivery", result.delivery or (), "leaf", "interval"),
    ):
        keys: set[object] = set()
        for i, row in enumerate(rows):
            period = cast(Period, row[time_field])
            if not 0 <= period[0] < period[1] <= covered[1]:
                bad("A time row must have positive duration inside coverage", name, Index(i), time_field)
            subject = value_key(row[key])
            identity = (subject, period)
            if identity in keys:
                bad(f"Duplicate key in {name}", name, Index(i))
            keys.add(identity)
            if name == "delivery":
                delivered.setdefault(subject, []).append(period)
            else:
                identified[name].add(subject)
                if period == covered:
                    coverage[name].add(subject)
            if key == "leaf":
                identified["loss"].add(subject)
                demand = value_key(cast(Row, row["leaf"])["demand"])
                identified["downtime"].add(demand)
                if name == "loss" and period == covered:
                    demands_with_loss.add(demand)
            if name == "downtime":
                duration = cast(Exact, row["duration"])
                if duration > period[1] - period[0]:
                    bad("Downtime exceeds its period", name, Index(i), "duration")
                if duration > 0:
                    demands_with_shortage.add(subject)
    for name in ("loss", "downtime"):
        if identified[name] != coverage[name]:
            bad(f"Record one covered-period {name} row for each identified key", name)
    if not demands_with_shortage <= demands_with_loss:
        bad("A demand with positive downtime needs covered-period loss evidence", "loss")
    if result.delivery is not None:
        _check_delivery(result.delivery, delivered, result, bad)

    if (peak := result.peak) is not None:
        if not 0 <= cast(Exact, peak["start"]) < covered[1]:
            bad("The peak must be nonnegative and witnessed within coverage", "peak")
        directions = cast(tuple[Row, ...], peak["directions"])
        if not directions or len({value_key(row) for row in directions}) != len(directions):
            bad("Record each tied peak direction once", "peak", "directions")
        ordered = tuple(
            sorted(
                directions,
                key=lambda row: tuple(
                    address_order(cast(str, row[key])) for key in ("link", "from", "to") if key in row
                ),
            )
        )
        if directions != ordered:
            bad("Tied peak directions must be in typed address order", "peak", "directions")
    _check_fullest(result, bad)
    stable = cast(Exact | None, result.convergence.get("stable_from"))
    if stable is not None and (
        not 0 <= stable < covered[1] or covered[1] - stable < cast(Exact, result.run["quiet_time"])
    ):
        bad(
            "Convergence requires a positive covered stable interval of at least the quiet time",
            "convergence",
            "stable_from",
        )
    status = result.run["status"]
    if (
        status == "converged"
        and stable is None
        or status in {"deadline_exceeded", "incomplete_baseline"}
        and stable is not None
    ):
        bad("Convergence and run status disagree", "convergence", "stable_from")
    if (
        "last_fib_update" in result.convergence
        and cast(Exact, result.convergence["last_fib_update"]) >= covered[1]
    ):
        bad("Last FIB update must be inside coverage", "convergence", "last_fib_update")

    stop_reason = result.run.get("reason", status)
    result = with_convergence_reason(result)

    previous: tuple[Exact, int] | None = None
    subjects: set[object] = set()
    changes: set[tuple[Exact, int]] = set()
    references: list[tuple[int, tuple[Exact, int]]] = []
    terminal = {"task_never_started", "task_still_running", "stop"}
    observation = {
        "demand_change",
        "outage_notice",
        "health_broken",
        "health_restored",
        "health_wait",
        "task_wait",
        "tunnel_down",
        "tunnels_installed",
        "campaign_stage",
        "task_withdrawn",
        "campaign_sick",
        "campaign_affected",
        "campaign_well",
        "campaign_displaced",
        "campaign_restored",
        "campaign_closed",
        "campaign_finished",
    } | terminal
    for i, event in enumerate(result.events):
        key = cast(Exact, event["instant"]), cast(int, event["position"])
        kind = cast(str, event["kind"])
        try:
            check_recorded_event(event, kind)
        except Invalid as error:
            error.enter(i)
            error.enter("events")
            path = tuple(Index(step) if isinstance(step, int) else step for step in error.path)
            place = site(*path)
            # A missing field has its parent's line, with the path of the missing field.
            point = replace(place, key_path=(*place.key_path[:2], *path))
            raise refuse("invalid-result", str(error).removeprefix("answers /"), point) from error
        if key[0] > covered[1] or previous is not None and key < previous:
            bad("Events must be ordered by instant and position within coverage", "events", Index(i))
        if key[0] == covered[1] and kind not in terminal:
            bad("Only terminal task or stop reports can be at the end of coverage", "events", Index(i))
        if "work_effect" in event and (
            kind not in _OPERATIONS or event["work_effect"] == "carrier" and not kind.startswith("task_")
        ):
            bad("Only a work transition describes its network effect", "events", Index(i), "work_effect")
        if kind not in observation:
            if ("change" in event) == ("batch" in event):
                bad("Record an effective case change or refer to its batch, not both", "events", Index(i))
            if "change" in event:
                if key in changes:
                    bad("Ambiguous effective case changes at one position", "events", Index(i), "change")
                changes.add(key)
            else:
                references.append((i, (key[0], cast(int, event["batch"]))))
        if key != previous:
            subjects.clear()
        subject = value_key(event["element"])
        if subject in subjects:
            bad("Duplicate event key", "events", Index(i))
        subjects.add(subject)
        previous = key
    for i, reference in references:
        if reference not in changes:
            bad(
                "No effective case change at the referenced position in this instant",
                "events",
                Index(i),
                "batch",
            )

    if result.recovery is not None:
        check_recovery(
            result.recovery, covered[1], result.events, cast(Row | None, result.run.get("controller")), bad
        )
    offsets = cast(tuple[Exact, ...], result.run.get("requested_tables", ()))
    if len(set(offsets)) != len(offsets) or any(t >= horizon for t in offsets):
        bad("Request each distinct tables_at offset in [0, horizon)", "run", "requested_tables")
    captures = result.tables_at or ()
    captured = tuple(cast(Exact, row["instant"]) for row in captures)
    if len(set(captured)) != len(captured) or set(captured) != set(offsets):
        bad("Record one reading or refusal for every requested offset", "tables_at")
    for i, row in enumerate(captures):
        if ("table" in row) == ("reason" in row) or "table" in row and captured[i] >= covered[1]:
            bad(
                "Record an installed table within coverage or a reason it is unavailable",
                "tables_at",
                Index(i),
            )
        name = cast(str | None, row.get("table"))
        if captured[i] >= covered[1] and row.get("reason") != stop_reason:
            bad(
                "A capture outside coverage must report the run's stop reason",
                "tables_at",
                Index(i),
                "reason",
            )
        if name is None:
            continue
        key = name.removeprefix("/")
        if isinstance(snapshots, Table):
            try:
                position = snapshots.addresses.index(key)
            except ValueError:
                bad(f"No recorded forwarding table {name!r}", "tables_at", Index(i), "table")
            snapshot = {
                field: written_field(snapshots, position, field)
                for field in ("model", "forwarding", "offers")
            }
        else:
            if key not in snapshots:
                bad(f"No recorded forwarding table {name!r}", "tables_at", Index(i), "table")
            snapshot = cast(Row, snapshots[key])
        capture = cast(Row | None, snapshot.get("model"))
        if capture is None or capture.get("digest") != cast(Row, result.context["model"])["digest"]:
            bad(
                "The recorded forwarding table belongs to a different model or lacks its digest",
                "tables_at",
                Index(i),
                "table",
            )
        instant = capture.get("captured_at")
        if instant is None:
            bad("The recorded table lacks its capture offset", "tables_at", Index(i), "table")
        if read_fraction(cast(Number, instant)) != captured[i]:
            bad("The recorded table was captured at another offset", "tables_at", Index(i), "table")
        if snapshot.get("forwarding") is None:
            bad("The recorded table has no forwarding rows", "tables_at", Index(i), "table")
        offers = cast(Row | None, snapshot.get("offers"))
        if offers is None:
            bad(
                "A timed forwarding table needs a capture quantum and source offers",
                "tables_at",
                Index(i),
                "table",
            )
        else:
            quantum = capture_quantum(offers)
            if quantum <= 0 or "rows" not in offers:
                bad(
                    "A timed forwarding table needs a positive capture quantum and source offers",
                    "tables_at",
                    Index(i),
                    "table",
                )
    return result


def diagnostic_null(place: Place) -> bool:
    """Whether a null stands inside the reason of a run, of its convergence, of an event or of a capture."""
    path = place.key_path
    if len(path) < 5 or path[0] != "time_runs" or not isinstance(path[1], Index):
        return False
    return (
        path[2] in {"run", "convergence"}
        and path[3] == "reason"
        or len(path) >= 6
        and path[2] in {"events", "tables_at"}
        and isinstance(path[3], Index)
        and path[4] == "reason"
    )


def read_time_rows(
    written: object, snapshots: Table | Mapping[str, RecordValue], source: str
) -> tuple[TimeRunResult, ...]:
    """Read the `time_runs` of a results document, from plain data or an entry."""
    place = Place(source, key_path=("time_runs",))
    runs = read_rows("results", "time_runs", named_type("TimeRunResults"), written, source, diagnostic_null)
    seen: set[object] = set()
    occurrences: set[object] = set()
    sampled: dict[tuple[object, ...], bool] = {}
    rows: list[TimeRunResult] = []
    for i, raw in enumerate(cast(Iterator[Row], runs)):

        def site(*path: str | Index, run: Index = Index(i)) -> Place:
            return written_place(written, place, (run, *path))

        context = cast(Row, raw["context"])
        group = _group_key(context)
        occurrence = context.get("occurrence")
        key = (*group, context["case"], occurrence, context.get("control") is True)
        if key in seen or occurrence is not None and (*group, occurrence) in occurrences:
            raise refuse("invalid-result", "Duplicate time-run context or occurrence", site("context"))
        seen.add(key)
        if occurrence is not None:
            occurrences.add((*group, occurrence))
        result = TimeRunResult(
            context,
            cast(Row, raw["run"]),
            cast(tuple[Row, ...], raw["loss"]),
            cast(tuple[Row, ...], raw["downtime"]),
            cast(Row | None, raw.get("peak")),
            cast(Row, raw["convergence"]),
            cast(tuple[Row, ...], raw["events"]),
            cast(tuple[Row, ...] | None, raw.get("delivery")),
            cast(tuple[Row, ...] | None, raw.get("tables_at")),
            health=cast(tuple[Row, ...], raw.get("health", ())),
            tasks=tuple(
                cast(Row, owned_value(cast(RecordValue, {"end": None, **row})))
                for row in cast(tuple[Row, ...], raw.get("tasks", ()))
            ),
            campaigns=tuple(
                cast(Row, owned_value(cast(RecordValue, {"finished": None, "end": None, **row})))
                for row in cast(tuple[Row, ...], raw.get("campaigns", ()))
            ),
            values=cast(tuple[Row, ...], raw.get("values", ())),
            recovery=cast(Row | None, raw.get("recovery")),
            fullest=cast(tuple[Row, ...] | None, raw.get("fullest")),
        )
        result = _check_run(result, site, snapshots)
        if not key[-1]:
            per_occurrence = occurrence is not None
            if sampled.setdefault(group, per_occurrence) != per_occurrence:
                raise refuse(
                    "invalid-result",
                    "Do not mix sampled occurrences and aggregated counts",
                    site("context"),
                )
        rows.append(result)
    return tuple(rows)

"""Read a simulator's time tables without rerunning the simulation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Literal, SupportsIndex, cast

from ._columns import State
from ._grammar import address_order, supplied_value
from ._integer_text import decimal_text, exact_number
from ._loads import LoadRoster, LoadSeries
from ._records import (
    Entry,
    Index,
    KeyPath,
    Number,
    Place,
    RecordValue,
    owned_value,
    plain_value,
    refuse,
    value_key,
)
from ._result_outputs import case_index
from ._schema import Cells, child_field, expand, mapping, named_type
from ._tables import Table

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


def _read_exact(entry: Entry, spec: Cells) -> RecordValue:
    """Decode just the exact fields of a validated result row, keeping their places for refusals."""
    written = entry.value
    if spec.get("type") == "time_amount":
        if not isinstance(written, (int, float, str)) or isinstance(written, bool):
            raise refuse("type", "Write an exact amount as a number or fraction text", entry.place)
        try:
            ratio = Fraction(written)
        except (ValueError, ZeroDivisionError, OverflowError) as error:
            raise refuse("type", "Write an exact amount as a number or fraction text", entry.place) from error
        if ratio < 0 or spec.get("positive") and ratio == 0:
            limit = "positive" if spec.get("positive") else "nonnegative"
            raise refuse("range", f"Write a {limit} exact amount", entry.place)
        return ratio.numerator if ratio.denominator == 1 else ratio
    if isinstance(written, dict):
        if spec.get("con") == "Record":
            return {key: _read_exact(item, child_field(spec, key)) for key, item in written.items()}
        if spec.get("con") == "Map":
            position = expand(mapping(spec["value"]))
            return {key: _read_exact(item, position) for key, item in written.items()}
    if isinstance(written, tuple) and spec.get("con") == "Seq":
        position = expand(mapping(spec["item"]))
        return tuple(_read_exact(item, position) for item in written)
    return plain_value(entry)


@dataclass(frozen=True, slots=True)
class TimeRunResult:
    """One run's coordinates and time tables in their recorded units. The module writes the run's case."""

    context: Row
    run: Row
    loss: tuple[Row, ...]
    downtime: tuple[Row, ...]
    peak: Row | None
    convergence: Row
    events: tuple[Row, ...]
    delivery: tuple[Row, ...] | None = None
    tables_at: tuple[Row, ...] | None = None
    loads: tuple[LoadSeries, ...] | None = None
    # One row per group of the health policies, then one per plan. Both are empty without a baseline.
    health: tuple[Row, ...] = ()
    tasks: tuple[Row, ...] = ()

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
        for name, value in (("peak", self.peak), ("delivery", self.delivery), ("tables_at", self.tables_at)):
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
        return {key: _write_exact(value) for key, value in record.items()}

    @property
    def covered(self) -> Period:
        return cast(Period, self.run["covered"])

    @property
    def lost_volume_unit(self) -> tuple[str, str]:
        """Volume is quoted in rate-unit times time-unit, without conversion."""
        return cast(str, self.run["rate_unit"]), cast(str, self.run["time_unit"])


@dataclass(frozen=True, slots=True)
class TimeStudy:
    """One question and study, and one maintenance task when taken alone."""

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
        quantity: Literal["lost", "downtime", "peak", "convergence"],
        case: SupportsIndex,
        *,
        occurrence: SupportsIndex | None = None,
        control: bool = False,
    ) -> Exact | tuple[Exact, ...] | None:
        """Read a covered-period value. Supply the occurrence if the case has several runs."""
        if quantity not in ("lost", "downtime", "peak", "convergence"):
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
        return cast(Exact | None, run.convergence.get("start"))


@dataclass(frozen=True, slots=True)
class MaintenanceFinish:
    """How the maintenance of one study ended over its runs, without the undrawn control.

    `in_time` is the share of runs in which every task was over by `finish_by`, or `None` without a deadline.
    `unfinished` is the number of draws, or the chance of the cases of an exact study, in which a task was not
    over when coverage ended.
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


def maintenance_finish(
    runs: Iterable[tuple[Fraction | int, Sequence[Mapping[str, object]]]], deadline: Fraction | int | None
) -> MaintenanceFinish:
    """Weigh the plans of each run. A run without rows measured nothing, so it finished nothing."""
    total: Fraction | int = 0
    in_time: Fraction | int = 0
    unfinished: Fraction | int = 0
    for weight, plans in runs:
        ends = [cast(Exact | None, plan["end"]) for plan in plans]
        total += weight
        if not ends or None in ends:
            unfinished += weight
        elif deadline is not None and max(cast(list[Exact], ends)) <= deadline:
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


def _site(entry: Entry, path: KeyPath) -> Place:
    for key in path:
        if isinstance(key, Index) and isinstance(entry.value, tuple):
            entry = entry.value[key.position]
        elif isinstance(key, str) and isinstance(entry.value, dict) and key in entry.value:
            entry = entry.value[key]
        else:
            return entry.place
    return entry.place


def _snapshot_field(snapshots: Table, row: int, field: str) -> RecordValue | None:
    column = snapshots.get_column(field)
    return (
        cast(RecordValue, column.value_at(row))
        if column is not None and column.state[row] == State.STATED
        else None
    )


def capture_records(snapshots: Table, runs: tuple[TimeRunResult, ...]) -> Row:
    """Keep the resolved forwarding records actually named by the time runs."""
    names = {
        cast(str, capture["table"]).removeprefix("/")
        for run in runs
        for capture in run.tables_at or ()
        if "table" in capture
    }
    records: dict[str, RecordValue] = {}
    for name in sorted(names, key=address_order):
        row = snapshots.addresses.index(name)
        records[name] = {
            field: value
            for field in ("model", "case", "forwarding", "offers")
            if (value := _snapshot_field(snapshots, row, field)) is not None
        }
    return cast(Row, owned_value(records))


def capture_quantum(offers: Row) -> Fraction:
    try:
        raw = cast(str | Number, offers["q"])
        return Fraction(raw)
    except (KeyError, ValueError, ZeroDivisionError, TypeError):
        return Fraction(0)


def _check_run(result: TimeRunResult, entry: Entry, snapshots: Table) -> TimeRunResult:
    def bad(message: str, *path: str | Index) -> None:
        raise refuse("invalid-result", message, _site(entry, path))

    covered = result.covered
    horizon = cast(Exact, result.run["horizon"])
    if covered[0] != 0 or covered[1] > horizon:
        bad("Coverage must start at zero and end at or before the horizon", "run", "covered")
    if result.run["status"] in {"gate_refused", "disputed"} and "reason" not in result.run:
        bad("A refused gate or a disputed order must record its reason", "run", "reason")
    if result.run["status"] == "incomplete_baseline" and (result.health or result.tasks):
        bad(
            "A run without a baseline measures neither health nor tasks",
            "health" if result.health else "tasks",
        )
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
    for intervals in delivered.values():
        intervals.sort()
        if any(end > start for (_, end), (start, _) in zip(intervals, intervals[1:])):
            bad("Overlapping delivery intervals for one leaf", "delivery")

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
    stable = cast(Exact | None, result.convergence.get("start"))
    if stable is not None and (
        not 0 <= stable < covered[1] or covered[1] - stable < cast(Exact, result.run["quiet_time"])
    ):
        bad(
            "Convergence requires a positive covered stable interval of at least the quiet time",
            "convergence",
            "start",
        )
    status = result.run["status"]
    if (
        status == "converged"
        and stable is None
        or status in {"deadline_exceeded", "incomplete_baseline"}
        and stable is not None
    ):
        bad("Convergence and run status disagree", "convergence", "start")
    if (
        "last_fib_update" in result.convergence
        and cast(Exact, result.convergence["last_fib_update"]) >= covered[1]
    ):
        bad("Last FIB update must be inside coverage", "convergence", "last_fib_update")

    stop_reason = result.run.get("reason", result.run["status"])
    if stable is None and "reason" not in result.convergence:
        result = replace(
            result, convergence=cast(Row, owned_value({**result.convergence, "reason": stop_reason}))
        )

    previous: tuple[Exact, int] | None = None
    subjects: set[object] = set()
    changes: set[tuple[Exact, int]] = set()
    references: list[tuple[int, tuple[Exact, int]]] = []
    terminal = {"task_never_started", "task_still_running", "stop"}
    observation = {
        "demand_change",
        "health_broken",
        "health_restored",
        "health_wait",
        "task_wait",
        "tunnel_down",
        "tunnels_installed",
    } | terminal
    for i, event in enumerate(result.events):
        key = cast(Exact, event["instant"]), cast(int, event["position"])
        kind = cast(str, event["kind"])
        if key[0] > covered[1] or previous is not None and key < previous:
            bad("Events must be ordered by instant and position within coverage", "events", Index(i))
        if key[0] == covered[1] and kind not in terminal:
            bad("Only terminal task or stop reports can be at the end of coverage", "events", Index(i))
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
        try:
            position = snapshots.addresses.index(name.removeprefix("/"))
        except ValueError:
            raise refuse(
                "invalid-result",
                f"No recorded forwarding table {name!r}",
                _site(entry, ("tables_at", Index(i), "table")),
            ) from None
        capture = cast(Row | None, _snapshot_field(snapshots, position, "model"))
        if capture is None or capture.get("digest") != cast(Row, result.context["model"])["digest"]:
            bad(
                "The recorded forwarding table belongs to a different model or lacks its digest",
                "tables_at",
                Index(i),
                "table",
            )
        if _snapshot_field(snapshots, position, "forwarding") is None:
            bad("The recorded table has no forwarding rows", "tables_at", Index(i), "table")
        offers = cast(Row | None, _snapshot_field(snapshots, position, "offers"))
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


def read_time_rows(entry: Entry, snapshots: Table) -> tuple[TimeRunResult, ...]:
    spec = named_type("TimeRunResults")
    typed = supplied_value("results", "time_runs", entry, spec)
    item_spec = expand(mapping(spec["item"]))
    assert isinstance(typed.value, tuple)
    seen: set[object] = set()
    occurrences: set[object] = set()
    sampled: dict[tuple[object, ...], bool] = {}
    rows: list[TimeRunResult] = []
    for item in typed.value:
        raw = cast(Row, owned_value(_read_exact(item, item_spec)))
        context = cast(Row, raw["context"])
        group = _group_key(context)
        occurrence = context.get("occurrence")
        key = (*group, context["case"], occurrence, context.get("control") is True)
        if key in seen or occurrence is not None and (*group, occurrence) in occurrences:
            raise refuse(
                "invalid-result", "Duplicate time-run context or occurrence", _site(item, ("context",))
            )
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
        )
        result = _check_run(result, item, snapshots)
        if not key[-1]:
            per_occurrence = occurrence is not None
            if sampled.setdefault(group, per_occurrence) != per_occurrence:
                raise refuse(
                    "invalid-result",
                    "Do not mix sampled occurrences and aggregated counts",
                    _site(item, ("context",)),
                )
        rows.append(result)
    return tuple(rows)

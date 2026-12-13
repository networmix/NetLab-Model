"""Match a study's routed conditions to recorded forwarding tables."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from ._consequences import CaseRows, Cases
from ._given_table import BoundTable, Capture, TableBindings
from ._maintenance import PlanState
from ._records import Entry, Refusal, Refused, ordered_refusals

if TYPE_CHECKING:
    from ._placement import RequestStudy


def case_rows(cases: Cases, index: int) -> CaseRows:
    """Read the resolved effects of a target case."""
    return CaseRows(
        tuple(map(int, cases.nodes.targets_at(index))),
        tuple(map(int, cases.links.targets_at(index))),
        cases.circuits[index],
        cases.edges[index] if cases.edges else (),
        tuple(map(int, cases.drop_nodes.targets_at(index))),
        tuple(map(int, cases.drop_links.targets_at(index))),
        cases.drop_edges[index] if cases.drop_edges else (),
    )


def study_tables(
    bindings: TableBindings,
    operand: Entry,
    studies: Sequence[RequestStudy],
    states: Sequence[PlanState],
) -> tuple[tuple[BoundTable, ...], ...]:
    """Choose one verified snapshot for every routed condition."""
    model = bindings.model
    assert isinstance(operand.value, tuple)

    def capture(study: RequestStudy, index: int) -> Capture:
        rows = case_rows(study.cases, index)
        state = states[study.state]
        return Capture(replace(rows, drop_nodes=(), drop_links=(), drop_edges=()), state.soft, state.exclude)

    def edges(rows: Sequence[tuple[int, int]]) -> list[str]:
        return [f"{model.links.identity(w)} from {model.nodes.addresses[n]}" for w, n in rows]

    def describe(condition: Capture) -> str:
        down = condition.down
        parts = [
            *model.nodes.address(down.nodes),
            *(model.links.identity(w) for w in down.links),
            *edges(down.edges),
            *(
                f"{model.links.identity(wire)}: {count} circuits on {model.physical.addresses[carrier]}"
                for wire, carrier, count in down.circuits
            ),
        ]
        description = ", ".join(parts) or "healthy"
        for label, action in (("soft", condition.soft), ("hard", condition.hard)):
            drained = [
                *model.nodes.address(action.nodes),
                *(model.links.identity(w) for w in action.links),
                *edges(action.edges),
            ]
            if drained:
                description += f", {label} drain of {', '.join(drained)}"
        return description

    required = tuple(tuple(capture(s, i) for i in range(len(s.cases.causes))) for s in studies)
    snapshots = tuple(bindings.read(item) for item in operand.value)
    candidates: defaultdict[Capture, list[int]] = defaultdict(list)
    for i, snapshot in enumerate(snapshots):
        candidates[snapshot.capture].append(i)
    selected: set[int] = set()
    ambiguous: set[Capture] = set()
    issues: list[Refusal] = []
    missing: list[str] = []
    for study, conditions in zip(studies, required, strict=True):
        for i, condition in enumerate(conditions):
            hits = candidates[condition]
            label = f"{study.name or '~'} case {i}: {describe(condition)}"
            if not hits:
                missing.append(label)
            elif len(hits) > 1 and condition not in ambiguous:
                ambiguous.add(condition)
                names = tuple(str(operand.value[j].value) for j in hits)
                issues.append(
                    Refusal(
                        "stated-twice",
                        f"Tables {', '.join(names)} match {label}. List just one table for that case",
                        tuple(operand.value[j].place for j in hits),
                        names,
                    )
                )
            selected.update(hits)
    if missing:
        issues.append(
            Refusal(
                "presence",
                f"No table for {'; '.join(missing)}. List a table for each missing case",
                (operand.place,),
            )
        )
    if not issues:
        issues = [
            Refusal("rule-refused", "List only tables taken by the study's cases", (item.place,))
            for i, item in enumerate(operand.value)
            if i not in selected
        ]
    if issues:
        raise Refused(ordered_refusals(issues, (operand.place.source,)))
    tables = {snapshot.capture: bindings.bind(snapshot) for snapshot in snapshots}
    return tuple(tuple(tables[condition] for condition in conditions) for conditions in required)

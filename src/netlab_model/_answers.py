"""Project attached answers without inspecting an engine's native result."""

from __future__ import annotations

from collections import Counter
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from fractions import Fraction
from functools import cached_property, partial
from typing import Any, Literal, NotRequired, TypeAlias, TypedDict, TypeVar, cast

import numpy as np
from numpy.typing import NDArray

from ._answer_evidence import (
    CaseEvidence,
    ControllerTable,
    DeadCap,
    InputBound,
    LinkEvidence,
    PlacementRows,
    ProgrammedRouter,
    QuestionReference,
    RangeConstraint,
    RosterReference,
    RowEvidence,
    ScaleSearch,
    SourceWeight,
    SplitBound,
)
from ._answers_model import check_time_loads
from ._answers_schema import (
    AnswerError,
    Invalid,
    Object,
    PathKey,
    answer_field,
    answers_version,
    any_order,
    check_answers,
    check_gate_entry,
    check_time_answer,
    check_time_reason,
    copy_scalar_column,
    time_document_refusal,
)
from ._campaigns import campaign_outcomes, stated_fields
from ._columns import Absent
from ._consequences import CaseRows, Consequences, Picked
from ._delay_bounds import DelayWithin
from ._given_table import BoundTable, TableKey
from ._grammar import address_order
from ._integer_text import decimal_text, exact_number, read_fraction
from ._link_directions import DirectedFailure, LinkDirections
from ._loads import LoadLoss
from ._maintenance import ActionTargets, StateTask
from ._model import Model
from ._placement import (
    Answer,
    BoundRefused,
    GateCoordinates,
    InstalledBefore,
    Request,
    RequestStudy,
    Result,
    ScopeKey,
    Study,
    Violation,
    attach_sim_result,
    bind_size_limit,
    bind_time_runs,
    check_time_input,
    check_time_producers,
    check_time_request_runs,
    gate_coordinates,
    loss_limits,
    time_direction_rows,
)
from ._placement_document import pack_case, placement_column_names, placement_registry, recorded_column
from ._question_reading import LimitName
from ._records import Index, KeyPath, Number, Place, RecordValue, Refused, refuse, value_key
from ._replay import demand_leaves, flow_excused
from ._result_outputs import (
    OUTPUT_NAMES,
    CaseOutputs,
    DenseReading,
    DirectedEdge,
    MinCut,
    OutputPosition,
    OutputUnavailable,
    PairPlan,
    PoolIngress,
    TunnelFlow,
    TunnelHead,
    TunnelPlan,
    TunnelSource,
    whole_count,
)
from ._table_studies import case_rows
from ._time import TimeRequest
from ._time_cases import TimedRun
from ._time_results import TimeRunResult, TimeStudy, group_intervals, task_course
from ._value_faults import run_value_faults
from ._version import __version__
from ._view import view_digest

_T = TypeVar("_T")
_RATE_FIELDS = ("offered", "delivered", "lost_capacity", "lost_path", "excused")
_ELEMENT = {"nodes": "node", "physical": "physical", "domains": "domain"}


class _GateCase(TypedDict):
    state: Sequence[Sequence[object]]
    study: str | None
    case: int


class _GateViolation(_GateCase):
    bound: LimitName
    value: int | str | Sequence[int | str]
    limit: int | str
    key: NotRequired[int]
    edge: NotRequired[Mapping[str, str]]
    within: NotRequired[int | Sequence[int]]
    delivered: NotRequired[int]
    offered: NotRequired[int]


class GateViolations(TypedDict):
    """The limits that one gate question breaks. The scheduler adds `at`, the instant of the state."""

    question: str
    at: NotRequired[Number]
    violations: Sequence[_GateViolation]


class GateRefusal(TypedDict):
    """Why one gate question has no answer.

    A refusal of measured cases has `q` and `cases`. A refusal before any case was measured has `places`
    instead: each a key path to the refused statement in the model, list positions as integers. The scheduler
    adds `at`, the instant of the state it asked.
    """

    kind: Literal["gate_refused"]
    question: str
    at: NotRequired[Number]
    message: str
    q: NotRequired[int | str]
    cases: NotRequired[Sequence[_GateCase]]
    places: NotRequired[Sequence[Sequence[str | int]]]


GateResult: TypeAlias = tuple[GateViolations | GateRefusal, ...]


def _need(value: _T | None, what: str) -> _T:
    if value is None:
        raise AnswerError(f"missing {what}")
    return value


def _in_units(value: int | Fraction, q: Fraction) -> int:
    units = Fraction(value) / q
    return whole_count(units.numerator if units.denominator == 1 else None, "traffic units")


def _rational(value: int | Fraction) -> int | str:
    n, d = value.numerator, value.denominator
    return n if d == 1 else f"{decimal_text(n)}/{decimal_text(d)}"


def _object(value: object) -> Object:
    if not isinstance(value, Mapping):
        raise AnswerError("expected an evidence record")
    return dict(cast(Mapping[str, object], value))


def _sequence(value: object) -> Sequence[Any]:
    if not isinstance(value, (tuple, list)):
        raise AnswerError("expected a sequence of evidence records")
    return cast(Sequence[Any], value)


class _Projector:
    def __init__(self, model: Model) -> None:
        self.model = model
        self.topology = LinkDirections(model.links, model.nodes)
        self.multiple = Counter(model.links.addresses)
        self.nodes = model.nodes.addresses
        self.gate_coordinates: dict[tuple[str, str], GateCoordinates] = {}
        # The runs of a time answer name the same links again and again.
        self._links: dict[int, Object] = {}

    @cached_property
    def document_digest(self) -> str:
        return self.model._answer_document_digest()  # pyright: ignore[reportPrivateUsage]

    @cached_property
    def view_digest(self) -> str:
        return view_digest(self.model)

    @cached_property
    def consequences(self) -> Consequences:
        return Consequences(self.model)

    @staticmethod
    def index(row: object, size: int, label: str) -> int:
        index = whole_count(row, label)
        if index >= size:
            raise AnswerError(f"{label} {index} is out of range")
        return index

    def node(self, row: int) -> str:
        return self.nodes[self.index(row, len(self.nodes), "model node row")]

    def names(self, section: str, rows: Iterable[int]) -> list[str]:
        table = self.model.tables()[section]
        indices = tuple(self.index(row, len(table), f"{section} model row") for row in rows)
        if len(set(indices)) != len(indices):
            raise AnswerError(f"{section} model rows must be distinct")
        return [table.addresses[row] for row in indices]

    def address(self, section: str, value: object) -> str:
        table = self.model.tables()[section]
        if not isinstance(value, str) or value.removeprefix("/") not in table.addresses:
            raise AnswerError(f"unknown {section} address {value!r}")
        return value.removeprefix("/")

    def link(self, row: int) -> Object:
        row = self.index(row, len(self.model.links), "model link row")
        if (reference := self._links.get(row)) is None:
            reference = self._links[row] = self.model.links.reference(row)
        return dict(reference)

    def direction(self, row: int, sender: int) -> Object:
        row = self.index(row, len(self.model.links), "model link row")
        sender = self.index(sender, len(self.nodes), "sending node row")
        return self.model.links.reference(row, sender)

    def targets(self, targets: ActionTargets) -> Object:
        return {
            "nodes": self.names("nodes", targets.nodes),
            "links": [self.link(wire) for wire in targets.links],
            "edges": [self.direction(*edge) for edge in targets.edges],
        }

    def cause(self, pick: Picked) -> Object:
        effect, (failure, kind, row) = pick
        element: Object
        if isinstance(row, DirectedFailure):
            element = self.direction(row.selected.link, row.selected.from_)
        elif kind == "links":
            element = self.link(row)
        else:
            element = {_ELEMENT[kind]: self.names(kind, (row,))[0]}
        return {"failure": failure, "effect": effect, "element": element}

    def case_consequences(self, rows: CaseRows) -> Object:
        return {
            "down": self.targets(ActionTargets(rows.nodes, rows.links, rows.edges)),
            "drop": self.targets(ActionTargets(rows.drop_nodes, rows.drop_links, rows.drop_edges)),
            "circuits": [
                {"link": self.link(link), "carrier": self.names("physical", (carrier,))[0], "down": down}
                for link, carrier, down in rows.circuits
            ],
        }

    def direction_map(
        self, readings: Iterable[tuple[int, int, int | Fraction]], amount_key: str = "units"
    ) -> Object:
        result: Object = {}
        seen: set[tuple[int, int]] = set()
        for link, sender, value in readings:
            if (link, sender) in seen:
                raise AnswerError("wire directions must be distinct")
            seen.add((link, sender))
            if amount_key == "units":
                value = whole_count(value, "direction units")
            direction = self.direction(link, sender)
            name, start = direction["link"], direction["from"]
            if "to" in direction:
                result.setdefault(name, []).append({"from": start, "to": direction["to"], amount_key: value})
            else:
                result.setdefault(name, {})[start] = value
        return result

    def dense(self, value: DenseReading | OutputUnavailable, *, physical: bool) -> Object:
        if isinstance(value, OutputUnavailable):
            return {"unavailable": value.reason}
        links = self.direction_map(
            (link, sender, whole_count(value.values[side, i], "dense direction units"))
            for i, row in enumerate(value.link_rows)
            for link in (self.index(row, len(self.model.links), "dense model link row"),)
            for side, sender in enumerate(self.topology.rows(link))
        )
        if physical:
            if value.ingress:
                raise AnswerError("a physical reading must not contain pool ingress")
            return links
        reading: Object = {"links": links}
        if value.ingress:
            reading["pool_ingress"] = self.edge_amounts(value.ingress)
        return reading

    def edge_amounts(self, values: Iterable[tuple[object, int]]) -> list[Object]:
        return [
            {"edge": self.evidence(edge), "units": whole_count(units, "edge units")} for edge, units in values
        ]

    def evidence(self, value: object) -> object:
        """Encode closed records and model-row references, never an engine object."""
        if isinstance(value, LinkEvidence):
            return self.link(value.row)
        if isinstance(value, DirectedEdge):
            return self.direction(value.link, value.from_)
        if isinstance(value, PoolIngress):
            return {
                "sources": self.names("nodes", value.sources),
                "source": self.node(value.source),
                "tail": self.node(value.tail),
            }
        if isinstance(value, OutputUnavailable):
            return {"unavailable": value.reason}
        if isinstance(value, TunnelHead):
            if value.node is not None:
                if value.sources:
                    raise AnswerError("a tunnel head cannot be a node and a pool")
                return {"node": self.node(value.node)}
            return {"sources": self.names("nodes", value.sources)}
        if isinstance(value, TunnelSource):
            return {
                "source": self.evidence(value.source),
                "offered_units": value.offered,
                "admitted_units": value.admitted,
                "delivered_units": value.delivered,
                "source_drop_units": value.source_drops,
                "total_edge_drop_units": value.edge_drops,
            }
        if isinstance(value, TunnelFlow):
            return {
                "entry_id": value.entry_id,
                "head": self.evidence(value.head),
                "status": value.status,
                "assigned_units": value.assigned,
                "delivered_units": value.delivered,
                "total_edge_drop_units": value.total_edge_drops,
            }
        if isinstance(value, PairPlan):
            return {
                "head": self.evidence(value.head),
                "tail": self.node(value.tail),
                "design_demand_units": value.design_demand,
                "tunnel_count": value.tunnel_count,
                "tunnels_up": value.tunnels_up,
                "bandwidth_units": value.bandwidth,
            }
        if isinstance(value, TunnelPlan):
            return {
                "design_demand_units": value.design_demand,
                "pairs": self.evidence(value.pairs),
                "total_reserved_bandwidth_units": value.total_reserved_bandwidth,
                "total_planned_bandwidth_units": value.total_planned_bandwidth,
                "max_lossless_offer_units": value.max_lossless_offer,
                "headroom_penalty": value.headroom_penalty,
            }
        if isinstance(value, MinCut):
            return self.evidence(value.edges)
        if isinstance(value, tuple):
            return [self.evidence(item) for item in cast(tuple[object, ...], value)]
        if isinstance(value, Mapping):
            raise AnswerError("static solver evidence must use typed records")
        if is_dataclass(value) and not isinstance(value, type):
            optional = (
                ("link", "demand", "question")
                if isinstance(value, (InputBound, RangeConstraint))
                else ("link", "capacity_label")
                if isinstance(value, SplitBound)
                else ()
            )
            addresses = (
                (value.destination,)
                if isinstance(value, ControllerTable)
                else (value.destination, value.router)
                if isinstance(value, DeadCap)
                else (value.router,)
                if isinstance(value, ProgrammedRouter)
                else (value.source,)
                if isinstance(value, SourceWeight)
                else ()
            )
            for address in addresses:
                self.address("nodes", address)
            if isinstance(value, ProgrammedRouter) and any(
                self.node(member.edge.from_) != value.router for member in value.members
            ):
                raise AnswerError("a programmed member must send from its router")
            if isinstance(value, (InputBound, RangeConstraint, QuestionReference)):
                references = {
                    key: self.address(section, name)
                    for key, section in (("demand", "demands"), ("question", "questions"))
                    if (name := getattr(value, key, None)) is not None
                }
            elif isinstance(value, RosterReference):
                return {"demands": [self.address("demands", name) for name in value.demands]}
            else:
                references = {}
            return {
                field.name: references[field.name] if field.name in references else self.evidence(member)
                for field in fields(value)
                if (member := getattr(value, field.name)) is not None or field.name not in optional
            }
        return value

    def outputs(
        self, outputs: CaseOutputs | None, case: int, *, skip_cost: bool = False
    ) -> dict[OutputPosition | None, Object]:
        by_row: dict[OutputPosition | None, Object] = {}
        if outputs is None:
            return by_row
        for field in sorted(OUTPUT_NAMES):
            if skip_cost and field == "cost_distribution":
                continue
            value = outputs.read(field, case)
            if value is None:
                continue
            entries = (
                [((item.position, item.expansion), item.value) for item in value]
                if isinstance(value, tuple)
                else [(None, value)]
            )
            for position, item in entries:
                target = by_row.setdefault(position, {})
                if field in target:
                    raise AnswerError(f"duplicate {field} at row {position}")
                if isinstance(item, DenseReading):
                    target[field] = self.dense(item, physical=(position is None or field == "residual"))
                elif field == "drops_by_edge" and isinstance(item, tuple):
                    target[field] = self.edge_amounts(cast(tuple[tuple[object, int], ...], item))
                else:
                    target[field] = self.evidence(item)
        return by_row

    def row(
        self,
        evidence: RowEvidence,
        outputs: Object,
        sources: Sequence[str],
        destinations: Sequence[str],
        position: tuple[int, int],
        *,
        demand: str | None,
        excused: bool = False,
    ) -> Object:
        reading = evidence.result
        result: Object = dict(
            requested_units=reading.requested_units,
            offered_units=reading.offered_units,
            unadmitted_units=reading.unadmitted_units,
            total_cost=reading.total_cost,
            admitted_units=reading.admitted_units,
            delivered_units=reading.delivered_units,
            source_drop_units=reading.source_drop_units,
            edge_drop_units=reading.edge_drop_units,
            termination=reading.termination,
        )
        for field in ("call_delivered_units", "delivery_delta_units", "call_source_drop_units"):
            if (value := getattr(reading, field)) is not None:
                result[field] = self.evidence(value)
        if not isinstance(reading.call_undelivered_units, Absent):
            result["call_undelivered_units"] = self.evidence(reading.call_undelivered_units)
        for field, values in (
            ("call_edge_drops", reading.call_edge_drops),
            ("edge_drops", reading.edge_drops),
        ):
            if values is not None:
                result[field] = (
                    self.evidence(values)
                    if isinstance(values, OutputUnavailable)
                    else self.edge_amounts(values)
                )
        doc: Object = {
            "sources": sources,
            "destinations": destinations,
            "result": result,
            "pool": None if evidence.pool is None else {"sources": self.names("nodes", evidence.pool)},
        }
        if demand is None:
            doc["kind"] = "capacity"
            if evidence.shortfall_units is not None:
                doc["shortfall_units"] = self.evidence(evidence.shortfall_units)
        else:
            asked = _need(evidence.reference_request_units, "leaf reference request")
            doc.update(
                demand=demand,
                expansion=position[1],
                reference_request_units=asked,
                offered_units=0 if excused else asked,
                reference_shortfall_units=_need(
                    evidence.reference_shortfall_units, "leaf reference shortfall"
                ),
            )
        if evidence.edge_flows is not None:
            doc["edge_flows"] = self.dense(evidence.edge_flows, physical=False)
        for field in (
            "edge_reservations",
            "residual",
            "min_cut",
            "saturated_boundary_edges",
            "cost_distribution",
            "delay_distribution",
        ):
            if field in outputs:
                doc[field] = outputs[field]
        for field in ("by_source", "by_tunnel", "plan", "drops_by_edge"):
            if field in outputs:
                key = "edge_drops" if field == "drops_by_edge" else field
                if key in result and result[key] != outputs[field]:
                    raise AnswerError(f"conflicting {key} readings")
                result[key] = outputs[field]
        return doc

    def study_facts(self, request: Request, planned: RequestStudy) -> Object:
        """Write a static study's plan state and cases as the request planned them, without readings."""
        sources = planned.cases
        cases: list[Object] = []
        for case in range(len(sources.causes)):
            info: Object = {
                "index": case,
                **self.case_consequences(case_rows(sources, case)),
                "causes": [self.cause(pick) for pick in sources.causes[case]],
            }
            if sources.chances is not None:
                info["chance"] = sources.chances[case]
            info["cause_weights"] = [
                {"causes": list(indices), "weight": _ratio_text(weight)}
                for indices, weight in sources.cause_weights[case]
            ]
            if sources.occurrences is not None:
                info["occurrences"] = sources.occurrences[case]
                if sources.traces is not None and (trace := sources.traces[case]) is not None:
                    draw, mode, first = trace
                    info["trace"] = {"draw": draw, "mode": mode, "causes": [self.cause(row) for row in first]}
            if planned.demand_factors:
                info["demand_factors"] = _demand_factors(request, planned.demand_factors[case])
            cases.append(info)
        state = request.states[planned.state]
        doc: Object = {
            "name": planned.name,
            "kind": planned.kind,
            "state": [_task(self, task) for task in state.tasks],
            "drained": {"soft": self.targets(state.soft), "hard": self.targets(state.exclude)},
            "cases": cases,
        }
        if planned.kind == "drawn":
            doc.update(seed=planned.seed, iterations=planned.iterations)
        return doc

    def leaf_rows(
        self,
        study: Study,
        request: Request,
        case: int,
        rows: Sequence[RowEvidence],
        outputs: Mapping[OutputPosition | None, Object],
    ) -> list[Object]:
        leaves = request.leaves if request.type == "placement" else demand_leaves(request.demand_trees)
        demands = request.demand_names
        if len(leaves) != len(rows):
            raise AnswerError("solver row evidence does not match the delivery leaves")
        if outputs.keys() - {None, *((leaf.demand, leaf.expansion) for leaf in leaves)}:
            raise AnswerError("optional output names no delivery leaf")
        down = frozenset(map(int, study.cases.nodes.targets_at(case)))
        return [
            self.row(
                entry,
                outputs.get((leaf.demand, leaf.expansion), {}),
                self.names("nodes", leaf.source),
                self.names("nodes", leaf.destination),
                (leaf.demand, leaf.expansion),
                demand=demands[leaf.demand],
                excused=flow_excused(leaf.source, leaf.destination, down),
            )
            for leaf, entry in zip(leaves, rows, strict=True)
        ]

    def placement(
        self,
        study: Study,
        request: Request,
        case: int,
        evidence: CaseEvidence,
        outputs: Mapping[OutputPosition | None, Object],
        *,
        packed: Object | None = None,
    ) -> Object:
        result = study._result  # pyright: ignore[reportPrivateUsage]
        amounts = (
            None
            if packed is not None and evidence.scope_totals is not None
            else [
                {f"{name}_units": int(getattr(result, name)[case, i]) for name in _RATE_FIELDS}
                for i in range(len(request.demands.rows))
            ]
        )
        rows = _need(evidence.rows, "placement rows")
        totals = _need(evidence.totals, "placement totals")
        scopes: list[Object] = []
        scope_fields = ("offered_units", "delivered_units", "lost_capacity_units", "lost_path_units")
        scope_keys = study.scopes
        if evidence.scope_totals is not None:
            measured = dict(zip(request.scope_keys, evidence.scope_totals, strict=True))
            scope_sums = [dict(zip(scope_fields, measured[scope], strict=True)) for scope in scope_keys]
        else:
            assert amounts is not None
            scope_sums = [dict.fromkeys(scope_fields, 0) for _ in scope_keys]
            for values, scope_index in zip(amounts, study.scope_of, strict=True):
                for name in scope_fields:
                    scope_sums[scope_index][name] += values[name]
        for scope, sums in zip(scope_keys, scope_sums, strict=True):
            scope_row: Object = {"scope": {"kind": scope[0], "address": scope[1]}, **sums}
            if result.scope_from_a is not None:
                scope_row["loads"] = self.loads(study, request, case, scope=scope)
            scopes.append(scope_row)
        doc: Object = {
            "totals": self.evidence(totals),
            "dead_caps": self.evidence(_need(evidence.dead_caps, "dead cap reading")),
            "scopes": scopes,
        }
        if packed is None:
            assert amounts is not None
            names = request.demand_names
            doc["demands"] = [{"demand": name, **values} for name, values in zip(names, amounts, strict=True)]
            doc["rows"] = self.leaf_rows(study, request, case, rows, outputs)
        state = outputs.get(None, {})
        for field in ("edge_flows", "edge_reservations", "residual"):
            raw = getattr(evidence, field)
            if raw is not None:
                reading = self.dense(raw, physical=True)
                if field in state and reading != state[field]:
                    raise AnswerError(f"conflicting case {field} readings")
                doc[field] = reading
            elif field in state:
                doc[field] = state[field]
        return doc

    def loads(
        self,
        study: Study,
        request: Request,
        case: int,
        *,
        pair: int | None = None,
        scope: ScopeKey | None = None,
    ) -> Object:
        links = tuple(map(int, request.network.link_rows))
        readings = study.loads(case, links, pair=pair, scope=scope)
        return self.direction_map(
            (
                (link, node, value)
                for link, readings_for_link in zip(links, readings, strict=True)
                for node, value in readings_for_link.items()
            ),
            amount_key="value",
        )

    def scale(
        self,
        study: Study,
        request: Request,
        case: int,
        evidence: CaseEvidence,
        search: ScaleSearch,
        outputs: Mapping[OutputPosition | None, Object],
    ) -> Object:
        doc: Object = {
            "scale": study.value("scale", case),
            "stop_reason": search.stop_reason,
            "bound": search.bound,
            "best_probe": search.best_probe,
            "history": self.evidence(search.history),
        }
        if search.best_probe is None and (evidence.rows is not None or evidence.totals is not None):
            raise AnswerError("a search without a best probe cannot carry a best placement")
        if search.best_probe is not None:
            doc["rows"] = self.leaf_rows(
                study, request, case, _need(evidence.rows, "best placement rows"), outputs
            )
            doc["totals"] = self.evidence(_need(evidence.totals, "best placement totals"))
            if study._result.scope_from_a is not None:  # pyright: ignore[reportPrivateUsage]
                doc["scopes"] = [
                    {
                        "scope": {"kind": scope[0], "address": scope[1]},
                        "loads": self.loads(study, request, case, scope=scope),
                    }
                    for scope in study.scopes
                ]
        if search.probe_rows is not None:
            doc["probe_rows"] = [
                {
                    "index": row.index,
                    "rows": self.leaf_rows(study, request, case, row.rows, self.outputs(row.outputs, 0)),
                }
                for row in search.probe_rows
            ]
        return doc

    def replay(self, study: Study, request: Request, index: int, answer: Answer[Study | TimeStudy]) -> Object:
        supplied = study._result  # pyright: ignore[reportPrivateUsage]
        replay = _need(supplied.replay, "replay delivery readings")[index]
        table = supplied.tables[index]
        names = request.demand_names

        def quantities(position: int, values: Mapping[str, Sequence[int]], controlled: bool) -> Object:
            fields = ("offered", "delivered", "excused", "dropped")
            if controlled:
                fields += ("admitted", "unadmitted")
            return {f"{key}_units": whole_count(values[key][position], key) for key in fields}

        digest: Object = {
            "recorded_view": table.digest,
            "actual_view": answer.view_digest,
            "verified": table.digest == answer.view_digest,
        }
        if table.producer is not None:
            digest["producer"] = table.producer
        loads = study.loaded(index)
        distribution = study.output("delay_distribution", index)
        bins = (
            {(row.position, row.expansion): self.evidence(row.value) for row in distribution}
            if isinstance(distribution, tuple)
            else {}
        )
        return {
            "table": table.name,
            "digest_check": digest,
            "demands": [
                {"demand": name, **quantities(i, replay.demand, replay.admission[i] == "controlled")}
                for i, name in enumerate(names)
            ],
            "pairs": [
                {
                    "demand": names[leaf.demand],
                    "sources": [self.nodes[i] for i in leaf.source],
                    "destinations": [self.nodes[i] for i in leaf.destination],
                    **(
                        {"delay_distribution": bins[key]}
                        if (key := (leaf.demand, leaf.expansion)) in bins
                        else {}
                    ),
                    **quantities(
                        i,
                        {k: v[index] for k, v in supplied.leaf_amounts.items()},
                        replay.admission[leaf.demand] == "controlled",
                    ),  # pyright: ignore[reportArgumentType]
                }
                for i, leaf in enumerate(study.leaves)
            ],
            "most_loaded_wires": [
                {
                    **self.direction(link, node),
                    "load_units": _in_units(load, answer.q),
                    "configured": capacity,
                }
                for link, node, load, capacity in loads
            ],
            "edge_flows": self.direction_map(
                (int(link), int(sender), whole_count(values[index, j], "replay load units"))
                for j, link in enumerate(request.network.link_rows)
                for sender, values in zip(
                    self.topology.rows(int(link)),
                    (
                        _need(supplied.from_a, "replay forward loads"),
                        _need(supplied.from_b, "replay reverse loads"),
                    ),
                    strict=True,
                )
            ),
        }

    def placement_columns(
        self,
        study: Study,
        request: Request,
        case: int,
        rows: PlacementRows,
        reference: Object | None,
        registry: Object,
    ) -> Object:
        result = study._result  # pyright: ignore[reportPrivateUsage]
        down = frozenset(map(int, study.cases.nodes.targets_at(case)))
        offered = rows.reference
        if down:
            excused = np.asarray(
                [flow_excused(leaf.source, leaf.destination, down) for leaf in request.leaves],
                dtype=bool,
            )
            offered = offered.copy()
            offered[excused] = 0
        sources: Object = {
            **{f"demand.{name}_units": getattr(result, name)[case] for name in _RATE_FIELDS},
            **{f"delivery.{name}": column for name, column in rows.delivery.items()},
            "leaf.reference_request_units": rows.reference,
            "leaf.reference_shortfall_units": rows.shortfall,
            "leaf.offered_units": offered,
            "leaf.pool": rows.pools,
        }
        columns: Object = {}
        for name in placement_column_names():
            if name not in sources:
                columns[name] = {"unavailable": "not_recorded"}
                continue
            values = sources[name]
            expected = len(registry["demands" if name.startswith("demand.") else "leaves"])
            if len(values) != expected:
                raise AnswerError(f"wrong length in placement column {name!r}")
            if (
                reference is not None
                and name in reference
                and (
                    values is reference[name]
                    or (
                        values == reference[name]
                        if name == "leaf.pool"
                        else np.array_equal(values, reference[name])  # pyright: ignore[reportUnknownMemberType]
                    )
                )
            ):
                columns[name] = "control"
            elif name == "leaf.pool":
                columns[name] = {
                    "values": [
                        None if pool is None else {"sources": self.names("nodes", pool)} for pool in values
                    ]
                }
            else:
                columns[name] = {"values": values.tolist()}
        if case == 0 and reference is not None:
            reference.update(sources)
        return columns

    def static_study(
        self,
        study: Study,
        request: Request,
        answer: Answer[Study | TimeStudy],
        kind: str,
        *,
        compact: bool = False,
        selected: Mapping[int, NDArray[np.int64]] | None = None,
    ) -> Object:
        raw = study._result  # pyright: ignore[reportPrivateUsage]
        doc = self.study_facts(request, study._planned)  # pyright: ignore[reportPrivateUsage]
        registry = None
        control = None
        native_control: Object = {}
        scope_index = {scope: i for i, scope in enumerate(request.scope_keys)} if selected is not None else {}
        if compact and kind == "placement":
            registry = placement_registry(request)
            doc["registry"] = registry
            if selected and raw.scope_from_a is None:
                doc["selected_cases"] = sorted(selected)
        for case, info in enumerate(doc["cases"]):
            packed = None
            evidence = raw.evidence[case] if raw.evidence is not None else None
            if kind == "max_scale":
                offer = study.offer(case)
                info["offer"] = {"offered": offer.offered, "excused": offer.excused}
            if (diagnostic := study.failure(case)) is not None:
                if evidence is not None and any(
                    getattr(evidence, field.name) is not None for field in fields(evidence)
                ):
                    raise AnswerError("failed case cannot carry measurement or search evidence")
                info["failed"] = self.evidence(diagnostic)
            elif kind == "replay":
                info.update(self.replay(study, request, case, answer))
            else:
                evidence = _need(evidence, f"{kind} evidence for case {case}")
                options = raw.case_outputs
                costs = None if options is None else options.cost_distribution.get(case)
                control_costs = native_control.get("leaf.cost_distribution")
                column_cost = (
                    registry is not None
                    and isinstance(evidence.rows, PlacementRows)
                    and costs is not None
                    and (
                        costs is control_costs
                        or (
                            len(costs) == len(request.leaves)
                            and all(
                                cost.position == leaf.demand and cost.expansion == leaf.expansion
                                for cost, leaf in zip(costs, request.leaves, strict=True)
                            )
                        )
                    )
                )
                outputs = self.outputs(options, case, skip_cost=column_cost)
                if kind == "placement":
                    if (
                        registry is not None
                        and isinstance(evidence.rows, PlacementRows)
                        and not any(position is not None for position in outputs)
                    ):
                        packed = self.placement_columns(
                            study, request, case, evidence.rows, native_control, registry
                        )
                        if column_cost:
                            key = "leaf.cost_distribution"
                            assert costs is not None
                            if case == 0:
                                native_control[key] = costs
                            packed[key] = (
                                "control"
                                if case and costs == control_costs
                                else {"values": [self.evidence(cost.value) for cost in costs]}
                            )
                    elif column_cost:
                        outputs = self.outputs(options, case)
                    info.update(self.placement(study, request, case, evidence, outputs, packed=packed))
                    if selected is not None and case in selected and raw.scope_from_a is None:
                        counts = selected[case]
                        info["selected_loads"] = [
                            {
                                "scope": _load_scope(scope),
                                "nonzero_directions": int(np.count_nonzero(units)),  # pyright: ignore[reportUnknownMemberType]
                                "loads": self.direction_map(
                                    (
                                        (
                                            link,
                                            self.topology.rows(link)[int(side)],
                                            int(units[column, side]) * answer.q,
                                        )
                                        for column, side in zip(*np.nonzero(units), strict=True)
                                        for link in (request.network.link_rows.item(column),)
                                    ),
                                    amount_key="value",
                                ),
                            }
                            for scope in study.scopes
                            for units in (counts[scope_index[scope]],)
                        ]
                elif kind == "max_scale":
                    info.update(
                        self.scale(
                            study, request, case, evidence, _need(evidence.search, "scale search"), outputs
                        )
                    )
                elif kind == "max_flow":
                    rows = _need(evidence.rows, "capacity pairs")
                    if outputs.keys() - {(i, 0) for i in range(len(rows))}:
                        raise AnswerError("optional output names no capacity pair")
                    pairs: list[Object] = []
                    for i, ((sources, targets), entry) in enumerate(zip(study.pairs, rows, strict=True)):
                        row = self.row(entry, outputs.get((i, 0), {}), sources, targets, (i, 0), demand=None)
                        if raw.from_a is not None:
                            row["loads"] = (
                                {"unavailable": "inapplicable"}
                                if sources == targets
                                else self.loads(study, request, case, pair=i)
                            )
                        pairs.append(row)
                    info["pairs"] = pairs
            if raw.fullest is not None and diagnostic is None:
                fullest = raw.fullest[case]
                info["fullest"] = fullest and {
                    **self.direction(*fullest.edge),
                    "load_units": whole_count(fullest.load, "fullest load"),
                    "capacity_units": whole_count(fullest.capacity, "fullest capacity"),
                    "ties": fullest.ties,
                }
            if (groups := study.delay_within(case)) is not None:
                info["delay_within"] = [
                    {"key": group.key, **_group_counts(group)}
                    if isinstance(group, DelayWithin)
                    else self.evidence(group)
                    for group in groups
                ]
            if registry is not None:
                pack_case(info, registry, control, packed)
                if case == 0:
                    control = info["readings"]
        return doc

    def violation(self, witness: Violation) -> Object:
        value: Object = {
            "state": [_task(self, task) for task in witness.state],
            "study": witness.study,
            "case": witness.case,
            "bound": witness.bound,
            "value": witness.value,
            "limit": witness.limit,
        }
        if witness.key is not None:
            value["key"] = witness.key
        if witness.edge is not None:
            value["edge"] = self.direction(*witness.edge)
        return value

    def answer(
        self,
        request: Request,
        answer: Answer[Study | TimeStudy],
        here: PathKey,
        *,
        bound_time: bool = False,
    ) -> Object:
        question_type = request.type
        doc: Object = {
            "question": answer.question,
            "type": question_type,
            "solver": request.solver,
            "rate_unit": answer.rate_unit,
            "q": answer.q,
        }
        if question_type == "loss_over_time":
            check_time_producers(self.model, request)
            bind_size_limit(cast(Answer[TimeStudy], answer))
            here = (*here, "result", "studies")
            with answer_field(here):
                rows = [
                    _time_study(self, request, study, planned, answer.q, (*here, i), bound=bound_time)
                    for i, (study, planned) in enumerate(
                        zip(cast(tuple[TimeStudy, ...], answer.studies), request.studies, strict=True)
                    )
                ]
            result: Object = {"kind": question_type, "studies": rows, **_result_facts(request)}
            doc["result"] = result
            if "finish_by" in result:
                for row, finish in zip(rows, answer.maintenance_finish(), strict=True):
                    row["finish"] = {"in_time": finish.in_time, "unfinished": finish.unfinished}
            return doc
        if answer.load_size_limit is not None:
            raise ValueError("only a time answer carries a load size limit")
        kind = _result_kind(request)
        studies = cast(tuple[Study, ...], answer.studies)
        selected = answer.selected_loads
        projected = [
            self.static_study(
                study, request, answer, kind, compact=True, selected=None if selected is None else selected[i]
            )
            for i, study in enumerate(studies)
        ]
        result = {"kind": kind, "studies": projected, **_result_facts(request)}
        names = request.demand_names
        losses = [
            {
                "bound": field,
                "key": bound.key,
                "limit": bound.limit,
                "demands": [names[i] for i in bound.positions],
            }
            for field, bounds in loss_limits(request)
            for bound in bounds
        ]
        if losses:
            result["loss_bounds"] = losses
        if request.max_utilization is not None:
            result["max_utilization"] = request.max_utilization
        if request.delay_bounds:
            result["delay_percentile"] = request.delay_percentile
            result["delay_bounds"] = [
                {"key": group.key, "limit": group.limit, "demands": [names[i] for i in group.positions]}
                for group in request.delay_bounds
            ]
        if request.delay_bounds or any(
            recorded_column(case, "leaf.delay_distribution")
            if kind == "placement"
            else any("delay_distribution" in row for row in case.get("rows", case.get("pairs", ())))
            for study in projected
            for case in study["cases"]
        ):
            result["time_unit"] = request.network.units.time
        doc["result"] = result
        evidence = answer.evidence
        if kind == "replay":
            doc["units_report"] = (
                {
                    "q": answer.q,
                    "mode": "manual",
                    "precision": exact_number(request.network.units.precision),
                    "unavailable": "engine_preparation",
                }
                if request.network.units.resolution != "auto"
                else {"unavailable": "engine_preparation"}
            )
        else:
            evidence = _need(evidence, f"units report for {answer.question!r}")
            doc["units_report"] = self.evidence(evidence.units_report)
        if kind in {"placement", "replay", "max_scale"}:
            accounts: list[list[Object]] = []
            for study in studies:
                accounts.append(
                    [
                        {
                            "demand": name,
                            "declared": declared,
                            "resolved": resolved,
                            "discarded": discarded,
                            "reason": reason,
                        }
                        for name, declared, resolved, discarded, reason in zip(
                            names,
                            study.account("declared"),
                            study.account("resolved"),
                            study.account("discarded"),
                            study.discard_reasons,
                            strict=True,
                        )
                    ]
                )
            accounting = accounts[0] if accounts else []
            if any(other != accounting for other in accounts[1:]):
                raise AnswerError("inconsistent accounting across studies")
            if evidence is not None and evidence.discards is not None:
                for entry, discards in zip(accounting, evidence.discards, strict=True):
                    entry["discards"] = self.evidence(discards)
            result["accounting"] = accounting
        if evidence is not None:
            if evidence.controller is not None:
                result["controller"] = self.evidence(evidence.controller)
            if evidence.links is not None:
                self.names("links", evidence.links)
                result["links"] = [self.link(link) for link in evidence.links]
        if kind == "placement":
            result["scale"] = request.scale
        if kind == "max_scale":
            result["scale"] = answer.scalar
        if kind == "max_flow":
            doc["offer"] = None
        if any(
            "most_loaded_wires" in case
            or any("loads" in row for field in ("scopes", "pairs") for row in case.get(field, ()))
            for study in projected
            for case in study["cases"]
        ):
            doc["load_basis"] = answer.load_basis
        if answer.verdict is not None:
            doc.update(
                verdict=answer.verdict, violations=[self.violation(witness) for witness in answer.violating]
            )
        return doc


def _members(record: Object, allowed: set[str], what: str) -> None:
    if extra := record.keys() - allowed:
        raise AnswerError(f"unknown {what} member {min(extra)!r}")


def _wire(
    projector: _Projector,
    name: object,
    sender: object = None,
    receiver: object = None,
    *,
    ends: object = None,
    forwarding_only: bool = False,
) -> Object:
    if not isinstance(name, str):
        raise AnswerError("a wire needs a link address")
    name = name.removeprefix("/")
    links = projector.model.links
    if name not in projector.multiple:
        raise AnswerError(f"unknown wire {name!r}")
    names: tuple[str, ...] | None = None
    if ends is not None:
        endpoints = _sequence(ends)
        if len(endpoints) != 2 or any(not isinstance(end, str) for end in endpoints):
            raise AnswerError("wire ends must be two node addresses")
        names = tuple(end.removeprefix("/") for end in endpoints)
    if sender is None and ends is None and receiver is None:
        return {"link": name}
    if sender is None and receiver is not None or sender is not None and not isinstance(sender, str):
        raise AnswerError("a direction needs a sending end")
    start = sender.removeprefix("/") if isinstance(sender, str) else None
    if receiver is not None and not isinstance(receiver, str):
        raise AnswerError("a direction needs a receiving node address")
    end = receiver.removeprefix("/") if isinstance(receiver, str) else None
    candidates: list[int] = []
    for row in map(int, links.rows((name,))):
        if forwarding_only and links.column("forwards").value_at(row) is not True:
            continue
        a, b = projector.topology.names(row)
        if links.addresses[row] != name or names is not None and set(names) != {a, b}:
            continue
        if start is None or start == a and end in (None, b) or start == b and end in (None, a):
            candidates.append(row)
    if len(candidates) != 1:
        raise AnswerError(f"{name!r} does not name one wire with those ends and sender")
    if start is None:
        # A wire has one form in the document, whatever the solver wrote, so that its records compare.
        return projector.link(candidates[0])
    a, b = projector.topology.rows(candidates[0])
    return projector.direction(candidates[0], a if projector.node(a) == start else b)


def _nested_wire(wire: Object) -> tuple[object, object, object]:
    _members(wire, {"link", "from", "to"}, "wire")
    if any(not isinstance(wire.get(key), str) for key in ("link", "from", "to")):
        raise AnswerError("an expanded wire needs link, from and to addresses")
    return wire["link"], wire["from"], wire["to"]


def _task(
    projector: _Projector, value: StateTask | Sequence[Any], owner: str = "maintenance"
) -> list[object]:
    """Write a task's identity, or that of a health group, whose first item names its policy."""
    plan, kind, item, *effect = value
    address: object = item
    if not isinstance(plan, str) or plan not in projector.model.tables()[owner].addresses:
        raise AnswerError(f"unknown {owner} {'policy' if owner == 'health' else 'plan'} {plan!r}")
    if isinstance(address, str) and kind in ("links", "nodes", "physical", "domains"):
        if address not in projector.model.tables()[kind].addresses:
            raise AnswerError(f"unknown {kind} task target {address!r}")
    if isinstance(address, Mapping) and kind == "links":
        record = _object(cast(object, address))
        _members(record, {"link", "from", "to", "ends"}, "task wire")
        if "ends" in record and ("from" in record or "to" in record):
            raise AnswerError("a task target names either whole-wire ends or a direction")
        address = _wire(
            projector, record["link"], record.get("from"), record.get("to"), ends=record.get("ends")
        )
        if address.keys() == {"link"}:
            address = address["link"]
    return [plan, kind, address, *effect]


def _element(projector: _Projector, raw: object) -> Object:
    record = _object(raw)
    if "task" in record:
        _members(record, {"task"}, "element")
        return {"task": _task(projector, _sequence(record["task"]))}
    for plural, name in (("nodes", "node"), ("domains", "domain"), ("links", "link")):
        if plural in record:
            if name in record:
                raise AnswerError(f"duplicated {name} element")
            record[name] = record.pop(plural)
    if "link" in record:
        _members(record, {"link", "from", "to", "ends"}, "element")
        if isinstance(record["link"], Mapping):
            _members(record, {"link", "from"}, "expanded element")
            name, a, b = _nested_wire(_object(cast(object, record["link"])))
            return _wire(projector, name, record.get("from"), ends=(a, b))
        if "ends" in record and ("from" in record or "to" in record):
            raise AnswerError("an element uses either whole-wire ends or a direction")
        return _wire(projector, record["link"], record.get("from"), record.get("to"), ends=record.get("ends"))
    for name, section in (
        ("node", "nodes"),
        ("domain", "domains"),
        ("physical", "physical"),
        ("demand", "demands"),
    ):
        if name in record:
            _members(record, {name}, "element")
            address = record[name]
            if (
                not isinstance(address, str)
                or address.removeprefix("/") not in projector.model.tables()[section].addresses
            ):
                raise AnswerError(f"unknown {name} {address!r}")
            return {name: address.removeprefix("/")}
    return record


def _cause(projector: _Projector, raw: object) -> Object:
    record = _object(raw)
    _members(record, {"failure", "effect", "element"}, "cause")
    if isinstance(record.get("element"), Mapping):
        element = _object(record["element"])
        if "task" in element:
            raise AnswerError("a cause names a network element, not a task")
        record["element"] = _element(projector, element)
    return record


def _whole_change_rows(projector: _Projector, item: object) -> tuple[int, ...]:
    record = {"link": item} if isinstance(item, str) else _object(item)
    links = projector.model.links
    if record.keys() == {"links"}:
        # A selection explicitly takes the whole record, including held wires.
        name = projector.address("links", record["links"])
        return tuple(sorted(projector.consequences.forwarding_links(map(int, links.rows((name,))))))
    wire = _element(projector, record)
    _members(wire, {"link", "ends"}, "whole-wire change")
    name = projector.address("links", wire.get("link"))
    if "ends" in wire:
        a, b = wire["ends"]
        candidates = links.link_rows(((name, a, b),))
    else:
        candidates = links.rows((name,))
    forward = links.column("forwards")
    rows = tuple(
        row for row in map(int, candidates) if links.addresses[row] == name and forward.value_at(row) is True
    )
    if len(rows) != 1:
        raise AnswerError(
            f"{name!r} does not name one concrete wire; give its ends or select the whole record"
        )
    return rows


def _time_targets(projector: _Projector, raw: object, here: PathKey) -> Object:
    data = _object(raw)
    for field in ("nodes", "links", "edges"):
        if field not in data:
            continue

        at = (*here, field)
        with answer_field(at):
            parts: list[object] = []
            rows: list[int] = []
            for i, item in enumerate(_sequence(data[field])):
                with answer_field((*at, i)):
                    if field == "links":
                        rows.extend(_whole_change_rows(projector, item))
                    else:
                        parts.append(
                            projector.address("nodes", item)
                            if field == "nodes"
                            else _element(projector, item)
                        )
            identities = rows if field == "links" else [value_key(cast(RecordValue, item)) for item in parts]
            if len(set(identities)) != len(identities):
                raise ValueError(f"effective change {field} must be distinct")
            data[field] = [projector.link(row) for row in sorted(rows)] if field == "links" else parts
    return {"nodes": [], "links": [], "edges": [], **data}


def _time_circuits(projector: _Projector, raw: object) -> list[Object]:
    entries: list[Object] = []
    seen: set[tuple[int, str]] = set()
    for item in _sequence(raw):
        record = _object(item)
        _members(record, {"link", "carrier", "down"}, "circuit")
        ref = record.get("link")
        link = _element(projector, {"link": ref} if isinstance(ref, str) else ref)
        _members(link, {"link", "ends"}, "circuit wire")
        name, ends = link["link"], link.get("ends")
        rows = [
            int(row)
            for row in projector.model.links.rows((name,))
            if projector.model.links.addresses[row] == name
            and (ends is None or tuple(ends) == projector.topology.names(int(row)))
        ]
        if len(rows) != 1:
            raise AnswerError("a circuit change needs one concrete wire")
        wire = rows[0]
        carrier = projector.address("physical", record.get("carrier"))
        installed = {
            projector.model.physical.addresses[item.named]: item.count
            for item in projector.model.links.circuit_carriers(wire)
        }
        count = whole_count(record.get("down"), "circuits down")
        if carrier not in installed or count > installed[carrier]:
            raise AnswerError("circuit loss must name a carrier on the wire and fit its installed count")
        if (wire, carrier) in seen:
            raise AnswerError("circuit wire and carrier must be distinct")
        seen.add((wire, carrier))
        entries.append({"link": link, "carrier": carrier, "down": count})
    return entries


def _time_reason(raw: object) -> object:
    if not isinstance(raw, Mapping):
        return raw
    record = _object(cast(object, raw))
    if record.get("kind") == "gate" and isinstance(entries := record.get("checks"), (list, tuple)):
        checks: list[object] = []
        for item in cast(Sequence[object], entries):
            if not isinstance(item, Mapping):
                checks.append(item)
                continue
            check = _object(cast(object, item))
            if isinstance(violations := check.get("violations"), (list, tuple)):
                check["violations"] = [
                    _time_witness(witness) for witness in cast(Sequence[object], violations)
                ]
            checks.append(check)
        record["checks"] = checks
    return record


def _time_witness(raw: object) -> object:
    if not isinstance(raw, Mapping):
        return raw
    witness = _object(cast(object, raw))
    for field in ("value", "limit"):
        if isinstance(number := witness.get(field), float):
            witness[field] = exact_number(number)
    return witness


def _reasons(record: Object, here: PathKey) -> Object:
    if "reason" in record:
        with answer_field((*here, "reason")):
            record["reason"] = _time_reason(record["reason"])
    return record


def _interval(raw: object) -> tuple[Fraction, Fraction]:
    a, b = _sequence(raw)
    if any(type(value) not in (int, float, str, Fraction) for value in (a, b)):
        raise AnswerError("an authored interval needs exact amounts")
    start, end = read_fraction(a), read_fraction(b)
    if not 0 <= start <= end:
        raise AnswerError("invalid authored interval")
    return start, end


def _time_change(projector: _Projector, raw: object, here: PathKey) -> Object:
    change = _object(raw)
    for field in ("down", "drop"):
        if field in change:
            at = (*here, field)
            with answer_field(at):
                change[field] = _time_targets(projector, change[field], at)
    if "circuits" in change:
        with answer_field((*here, "circuits")):
            change["circuits"] = _time_circuits(projector, change["circuits"])
    if "drained" in change:
        at = (*here, "drained")
        with answer_field(at):
            change["drained"] = _time_drained(projector, change["drained"], at)
    return change


def _time_drained(projector: _Projector, raw: object, here: PathKey) -> Object:
    drains = _object(raw)
    for field in ("soft", "hard"):
        if field in drains:
            at = (*here, field)
            with answer_field(at):
                drains[field] = _time_targets(projector, drains[field], at)
    return drains


def _gate_evidence(
    projector: _Projector, request: Request, coordinates: GateCoordinates, evidence: Object, point: PathKey
) -> None:
    if evidence["study"] not in coordinates.cases:
        with answer_field((*point, "study")):
            raise ValueError("the gate question has no such study")
    if evidence["case"] >= coordinates.cases[evidence["study"]]:
        with answer_field((*point, "case")):
            raise ValueError("the gate study has no such case")
    assert request.time is not None
    # Gate evaluations can use the time request's proposed drains as their base.
    timed = {value_key(task.identity) for plan in request.time.maintenance for task in plan.tasks}
    state: set[object] = set()
    for i, item in enumerate(evidence["state"]):
        with answer_field((*point, "state", i)):
            key = value_key(cast(RecordValue, _task(projector, item)))
            if key in state:
                raise ValueError("a gate state must not repeat a task")
            state.add(key)
    static = state - timed
    if static and not any(
        static == {value_key(task) for task in allowed} - timed for allowed in coordinates.states
    ):
        with answer_field((*point, "state")):
            raise ValueError("the gate state does not identify a state of the request or gate question")
    if "bound" not in evidence:
        return
    if evidence["bound"] in coordinates.volumes:
        limits = coordinates.volumes[evidence["bound"]]
        with answer_field((*point, "key")):
            if evidence.get("key") not in limits:
                raise ValueError(f"the gate question has no {evidence['bound']} at this place")
        limit = limits[evidence.get("key")]
    elif evidence["bound"] == "max_delay":
        if evidence.get("key") not in coordinates.delay_keys:
            with answer_field((*point, "key")):
                raise ValueError("the gate question has no max_delay at this place")
        percentile = coordinates.delay_percentile
        assert percentile is not None
        limit = 1 - Fraction(percentile, 100)
    else:
        limit = coordinates.max_utilization
    if limit is None:
        with answer_field((*point, "bound")):
            raise ValueError("the gate question does not have this bound")
    if read_fraction(evidence["limit"]) != limit:
        with answer_field((*point, "limit")):
            raise ValueError("the limit differs from the gate question's bound")
    if evidence["bound"] == "max_utilization":
        edge = evidence["edge"]
        with answer_field((*point, "edge")):
            _wire(projector, edge["link"], edge["from"], edge.get("to"), forwarding_only=True)


def _group(projector: _Projector, request: Request, raw: object) -> list[object]:
    group = _task(projector, _sequence(raw), "health")
    assert request.time is not None
    if all(value_key(cast(RecordValue, group)) != value_key(row.identity) for row in request.time.groups):
        raise ValueError("the group does not identify a health group of this request")
    return group


def _bound_task(projector: _Projector, request: Request, raw: object) -> list[object]:
    task = _task(projector, _sequence(raw))
    assert request.time is not None
    if all(
        value_key(cast(RecordValue, task)) != value_key(bound.identity)
        for plan in request.time.maintenance
        if plan.name == task[0]
        for bound in plan.tasks
    ):
        raise ValueError("the task does not identify a bound task of this run")
    return task


def _bound_reason(projector: _Projector, request: Request, body: Object, path: PathKey) -> None:
    """Check the names that a wait or a stop takes from the request."""
    assert request.time is not None
    kind = body.get("kind")
    if kind == "limits":
        limit = body.get("domain"), body.get("of"), body.get("limit")
        if all(limit != (row.domain, row.kind, row.max_unavailable) for row in request.time.limits):
            with answer_field(path):
                raise ValueError("no domain of this request states this max_unavailable")
    elif kind == "campaign":
        if all(body.get("campaign") != campaign.name for campaign in request.time.campaigns):
            with answer_field((*path, "campaign")):
                raise ValueError(f"the question has no campaign {body.get('campaign')!r}")
    elif kind == "parallel":
        if all(
            (body.get("plan"), body.get("limit")) != (p.name, p.max_parallel)
            for p in request.time.maintenance
        ):
            with answer_field(path):
                raise ValueError("no plan of this request states this max_parallel")
    elif kind == "require":
        stated = {
            (bound.name, bound.index, bound.limit)
            for plan in request.time.maintenance
            for task in plan.tasks
            for bound in task.bounds
        }
        if (body.get("bound"), body.get("index"), body.get("limit")) not in stated:
            with answer_field(path):
                raise ValueError("no plan of this request states this bound in require")
    elif kind == "health" and "group" in body:
        with answer_field((*path, "group")):
            body["group"] = _group(projector, request, body["group"])
        if body.get("policy") != body["group"][0]:
            with answer_field((*path, "policy")):
                raise ValueError("the group belongs to another policy")
    elif kind == "order" and "members" in body:
        policies = {policy.name for policy in request.time.health}
        plans = {plan.name for plan in request.time.maintenance}
        groups = {value_key(group.identity) for group in request.time.groups}
        members: list[object] = []
        for i, raw in enumerate(_sequence(body["members"])):
            with answer_field((*path, "members", i)):
                name = _sequence(raw)[0]
                health = value_key(raw) in groups if name in plans else name in policies
                members.append((_group if health else _bound_task)(projector, request, raw))
        body["members"] = members


def _bound_gate_reason(
    projector: _Projector,
    request: Request,
    record: Object,
    here: PathKey,
    active_plans: set[str] | None = None,
) -> Object:
    record = _reasons(record, here)
    reason = record.get("reason")
    if not isinstance(reason, dict):
        return record
    body = cast(Object, reason)
    path = (*here, "reason")
    if body.get("kind") != "gate":
        _bound_reason(projector, request, body, path)
        return record
    check_time_reason(_encode(body), path)
    assert request.time is not None
    questions = {
        name
        for plan in request.time.maintenance
        if active_plans is None or plan.name in active_plans
        for name in plan.gate
    }
    for i, check in enumerate(body["checks"]):
        at = (*path, "checks", i)
        with answer_field((*at, "question")):
            name = check["question"]
            if name not in questions:
                raise ValueError(f"{name!r} is not a gate question of this request")
        measured = [
            (field, j, item)
            for field in ("violations", "cases")
            for j, item in enumerate(check.get(field, ()))
        ]
        # A refusal before any case was measured names no case: its shape and question are all to check.
        if not measured:
            continue
        with answer_field((*at, "question")):
            # What work installs, and with it the cases, depends on the question whose run asks.
            key = request.question, name
            if key not in projector.gate_coordinates:
                projector.gate_coordinates[key] = gate_coordinates(projector.model, name, request.time)
        coordinates = projector.gate_coordinates[key]
        for field, j, evidence in measured:
            _gate_evidence(projector, request, coordinates, evidence, (*at, field, j))
    return record


def _tunnel(projector: _Projector, request: Request, raw: object) -> Object:
    record = _object(raw)
    if ("mesh", record["mesh"]) not in request.scope_keys:
        raise ValueError(f"the question has no mesh {record['mesh']!r}")
    for field in ("head", "tail"):
        record[field] = _element(projector, {"node": record[field]})["node"]
    record["links"] = [_element(projector, link) for link in _sequence(record["links"])]
    return record


def _event_element(projector: _Projector, request: Request, raw: object, here: PathKey) -> Object:
    record = _object(raw)
    if "tunnel" in record:
        _members(record, {"tunnel"}, "element")
        return {"tunnel": _tunnel(projector, request, record["tunnel"])}
    if "campaign" in record:
        _members(record, {"campaign"}, "element")
        assert request.time is not None
        if all(record["campaign"] != campaign.name for campaign in request.time.campaigns):
            with answer_field((*here, "campaign")):
                raise ValueError(f"the question has no campaign {record['campaign']!r}")
        return record
    for name, read in (("group", _group), ("task", _bound_task)):
        if name in record:
            _members(record, {name}, "element")
            with answer_field((*here, name)):
                return {name: read(projector, request, record[name])}
    return _element(projector, record)


def _time_event(
    projector: _Projector,
    request: Request,
    raw: object,
    here: PathKey,
    running: dict[object, str],
    expected_task: RecordValue | None,
) -> Object:
    with answer_field(here):
        event = _object(raw)
    if "element" in event:
        with answer_field((*here, "element")):
            event["element"] = _event_element(projector, request, event["element"], (*here, "element"))
    task = event.get("element", {}).get("task")
    kind = event.get("kind")
    for field in ("removed", "added"):
        if field in event:
            at = (*here, field)
            with answer_field(at):
                event[field] = [_tunnel(projector, request, item) for item in _sequence(event[field])]
    if kind == "tunnel_down" and "cause" in event:
        with answer_field((*here, "cause")):
            event["cause"] = _element(projector, event["cause"])
        return event
    group = event.get("element", {}).get("group")
    if "breaches" in event and group is not None:
        assert request.time is not None
        limits = {
            (bound.name, bound.index, bound.limit)
            for row in request.time.groups
            if value_key(cast(RecordValue, row.identity)) == value_key(cast(RecordValue, group))
            for bound in row.bounds
        }
        breaches = [_object(row) for row in event["breaches"]]
        broken = [(row["bound"], row["index"], row["limit"]) for row in breaches]
        if (
            len(set(broken)) != len(broken)
            or not limits.issuperset(broken)
            or any(row["value"] >= row["limit"] for row in breaches)
        ):
            with answer_field((*here, "breaches")):
                raise ValueError("each breach is of another limit of the health policy, and below it")
    for prefix, name, owner in (("task_", "task", task), ("health_", "group", group)):
        if not isinstance(kind, str) or not kind.startswith(prefix):
            continue
        if owner is None:
            with answer_field((*here, "element", name)):
                raise ValueError(f"a {name} event needs its bound {name}")
        if isinstance(event.get("cause"), str) and event["cause"] != owner[0]:
            with answer_field((*here, "cause")):
                raise ValueError("the event's cause is the policy or plan of its element")
    if (
        task is not None
        and expected_task is not None
        and value_key(cast(RecordValue, task)) != value_key(expected_task)
    ):
        with answer_field((*here, "element", "task")):
            raise ValueError("the task does not match the study's task")
    active = None
    if kind in {"task_wait", "task_return"}:
        assert task is not None
        active = {task[0], *running.values()}
        if kind == "task_return":
            running.pop(value_key(cast(RecordValue, task)), None)
    elif task is not None:
        identity = value_key(cast(RecordValue, task))
        if kind == "task_start":
            running[identity] = task[0]
        elif kind == "task_end":
            running.pop(identity, None)
    event = _bound_gate_reason(projector, request, event, here, active)
    if isinstance(event.get("cause"), Mapping):
        cause = _object(event["cause"])
        at = (*here, "cause")
        if kind == "outage_notice":
            with answer_field(at):
                event["cause"] = _cause(projector, cause)
        elif kind in {"failed", "repaired"}:
            event["cause"] = cause
        elif "cause" in cause or kind in {"outage_start", "outage_end"}:
            # An outage's cause with its interval. The document contract diagnoses a missing part.
            if "cause" in cause:
                with answer_field((*at, "cause")):
                    cause["cause"] = _cause(projector, cause["cause"])
            if "interval" in cause:
                with answer_field((*at, "interval")):
                    cause["interval"] = _interval(cause["interval"])
            event["cause"] = cause
        else:
            with answer_field(at):
                event["cause"] = _cause(projector, cause)
    if "change" in event:
        at = (*here, "change")
        with answer_field(at):
            event["change"] = _time_change(projector, event["change"], at)
    return event


def _demand_factors(request: Request, factors: Sequence[int | Fraction]) -> Object:
    return {
        drawn.address: factor for drawn, factor in zip(request.demands.drawn_scales, factors, strict=True)
    }


def _drawn_scales(request: Request, names: Sequence[str]) -> list[Object]:
    return [
        {
            "address": scale.address,
            "distribution": "lognormal",
            "sigma": scale.sigma_at(scale.at, before=scale.before),
            "demands": [
                name
                for name, sources in zip(names, request.demands.drawn_by, strict=True)
                if index in sources
            ],
        }
        for index, scale in enumerate(request.demands.drawn_scales)
    ]


def _result_kind(request: Request) -> str:
    forwarding = request.forwarding
    recorded = (
        isinstance(forwarding, BoundTable)
        or isinstance(forwarding, InstalledBefore)
        and forwarding.table is not None
        or isinstance(forwarding, Mapping)
        and "table" in forwarding
    )
    return "replay" if recorded else request.type


def _result_facts(request: Request) -> Object:
    """Write what a result repeats from its question, besides its limits, scale and studies."""
    facts: Object = {}
    if drawn := request.demands.drawn_scales:
        facts["drawn_scales"] = _drawn_scales(request, request.demand_names)
    if (time := request.time) is not None:
        if time.campaigns:
            facts.update(_stated_campaigns(time))
        if time.finish_by is not None:
            facts["finish_by"] = time.finish_by
    elif _result_kind(request) == "max_scale":
        if drawn:
            facts["demand"] = "mean"
        if any(policy.options.get("traffic_matrix") == "forecast" for policy in request.forwarding_models):
            facts["traffic_matrix"] = "measured"
    return facts


def _time_facts(projector: _Projector, request: Request, planned: RequestStudy) -> Object:
    """Write the cases, draws and factors of a time study as the request planned them."""
    runs = [_time_case(projector, timed) for timed in planned.time_runs]
    facts: Object = {"runs": [{"case": case} for case in runs]}
    for row, factors in zip(facts["runs"], planned.demand_factors):
        row["demand_factors"] = _demand_factors(request, factors)
    if planned.kind == "drawn":
        facts.update(seed=planned.seed, iterations=planned.iterations)
    return facts


def planned_answer(request: Request) -> Object:
    """Write what a question fixes in its answer, whatever a solver measures."""
    projector = _Projector(request.model)
    study_facts = projector.study_facts if request.time is None else partial(_time_facts, projector)
    return cast(
        Object,
        _encode(
            {
                "solver": request.solver,
                "rate_unit": request.network.units.rate,
                "result": {
                    "kind": _result_kind(request),
                    **_result_facts(request),
                    "studies": [study_facts(request, planned) for planned in request.studies],
                },
            }
        ),
    )


def check_written_runs(
    request: Request, planned: RequestStudy, runs: tuple[TimeRunResult, ...], stated: Object, here: PathKey
) -> None:
    """Write the `runs` that were read from a time study again for its request, and compare the two.

    So each name, time and setting in them is one that the request has. A run does not read its load series.
    """
    projector = _Projector(request.model)
    bound = bind_time_runs(request, planned, runs, here, projector.view_digest, projector.document_digest)
    facts = _time_facts(projector, request, planned)["runs"]
    for i, (run, fact, given) in enumerate(zip(bound, facts, stated["runs"], strict=True)):
        at = (*here, "runs", i)
        written = _encode({**_time_run(projector, request, planned, i, run, fact["case"], at), **fact})
        for field in dict.fromkeys((*cast(Object, written), *given)):
            if field != "loads" and cast(Object, written).get(field) != given.get(field):
                raise Invalid((*at, field), f"differs from what question {request.question!r} gives")


def _time_case(projector: _Projector, timed: TimedRun) -> Object:
    """Write a run's source case as the request planned it: the static case of the causes active at zero."""
    case: Object = {
        **projector.case_consequences(timed.source.rows),
        "causes": [projector.cause(pick) for pick in timed.source.causes],
    }
    if timed.chance is not None:
        case["chance"] = timed.chance
    else:
        case["count"] = _need(timed.count, "planned draw count")
    return case


def _failure_causes(
    projector: _Projector, time: TimeRequest, planned: RequestStudy, timed: TimedRun, kinds: Container[str]
) -> set[object]:
    """What makes elements fail in this run, for the kinds of causes that its events name."""
    found: set[object] = set()
    # Nothing is drawn in the control run, so no random process acts in it.
    if "process" in kinds and timed.occurrence is not None:
        for process in time.processes:
            element = projector.cause(("down", ("", process.kind, process.row)))["element"]
            found.add(value_key(("process", element)))
    picks: list[tuple[str, Picked]] = []
    if "case" in kinds:
        picks += [("case", pick) for pick in timed.initial.causes]
    if "value" in kinds:
        faults = run_value_faults(time.value_sources, planned.seed, timed.occurrence, time.model)
        picks += [("value", pick) for fault in faults for pick in fault.causes]
    for kind, pick in picks:
        record = projector.cause(pick)
        found.add(value_key((kind, record["failure"], record["element"])))
    return found


def _check_calendar(
    projector: _Projector,
    request: Request,
    planned: RequestStudy,
    timed: TimedRun,
    events: Sequence[Object],
    here: PathKey,
) -> None:
    """Check that outages start and end as the question says, and that this run has what makes elements fail.

    An event that is left out is not noticed.
    """
    assert request.time is not None
    failures = [
        (i, event, cast("Mapping[str, RecordValue]", event["cause"]))
        for i, event in enumerate(events)
        if event.get("kind") in ("failed", "repaired") and isinstance(event.get("cause"), Mapping)
    ]
    if failures:
        kinds = {str(cause.get("kind")) for _, _, cause in failures}
        causes = _failure_causes(projector, request.time, planned, timed, kinds)
        for i, event, cause in failures:
            named = [cause[key] for key in ("kind", "failure") if key in cause]
            if value_key(cast(RecordValue, (*named, event.get("element")))) not in causes:
                with answer_field((*here, i, "cause")):
                    raise ValueError("nothing in this run makes the element fail in this way")
    calendar: Counter[object] = Counter()
    for fault in request.time.outages:
        for pick in fault.causes:
            cause = {"cause": projector.cause(pick), "interval": (fault.start, fault.end)}
            for kind, at in (("outage_start", fault.start), ("outage_end", fault.end)):
                calendar[value_key((kind, at, cast(RecordValue, cause)))] += 1
    for i, event in enumerate(events):
        kind, cause = event.get("kind"), cast("RecordValue", event.get("cause"))
        # The document contract diagnoses a missing part.
        if (
            kind not in ("outage_start", "outage_end")
            or not isinstance(cause, Mapping)
            or not {"cause", "interval"} <= cause.keys()
            or not {"failure", "effect", "element"} <= _object(cast(object, cause["cause"])).keys()
        ):
            continue
        key = value_key((kind, event["instant"], cast(RecordValue, cause)))
        if not calendar[key]:
            with answer_field((*here, i)):
                what = "starts" if kind == "outage_start" else "ends"
                raise ValueError(f"no outage of the question {what} here with this cause and interval")
        calendar[key] -= 1


def _time_run(
    projector: _Projector,
    request: Request,
    planned: RequestStudy,
    index: int,
    run: TimeRunResult,
    case: Object,
    here: PathKey,
) -> Object:
    context = _object(run.context)
    if context.get("control") is False:
        del context["control"]
    if "task" in context:
        with answer_field((*here, "context", "task")):
            context["task"] = _task(projector, _sequence(context["task"]))
    metadata = _bound_gate_reason(projector, request, _object(run.run), (*here, "run"))
    convergence = _bound_gate_reason(
        projector, request, {"stable_from": None, **run.convergence}, (*here, "convergence")
    )
    running: dict[object, str] = {}
    projected: Object = {
        "run": metadata,
        "loss": run.loss,
        "downtime": run.downtime,
        "context": context,
        "case": case,
        "convergence": convergence,
        "events": [
            _time_event(projector, request, event, (*here, "events", i), running, context.get("task"))
            for i, event in enumerate(run.events)
        ],
    }
    _check_calendar(
        projector, request, planned, planned.time_runs[index], projected["events"], (*here, "events")
    )
    assert request.time is not None
    announced = Counter(
        value_key(cast(RecordValue, (at, projector.cause(pick), start, end)))
        for at, pick, start, end in request.time.notices(run.covered[1])
    )
    if announced != Counter(
        value_key((event["instant"], event.get("cause"), event.get("start"), event.get("end")))
        for event in projected["events"]
        if event.get("kind") == "outage_notice"
    ):
        with answer_field((*here, "events")):
            raise ValueError("each element of an announced outage needs its own outage_notice")
    outcomes: tuple[list[Object], ...] = [], [], [], []
    if run.run.get("status") != "incomplete_baseline":
        with answer_field((*here, "events")):
            outcomes = _run_outcomes(request, projected["events"], run.covered[1], context.get("task"))
    supplied = tuple(
        [_object(row) for row in rows] for rows in (run.health, run.tasks, run.campaigns, run.values)
    )
    for i, row in enumerate(supplied[0]):
        if "group" in row:
            with answer_field((*here, "health", i, "group")):
                row["group"] = _group(projector, request, row["group"])
    for field, rows, expected in zip(
        ("health", "tasks", "campaigns", "values"), supplied, outcomes, strict=True
    ):
        given, derived = _encode(rows), _encode(expected)
        if any_order(given) != any_order(derived):
            with answer_field((*here, field)):
                raise ValueError(f"recorded {given!r}, but the run's events give {derived!r}")
        if rows:
            projected[field] = rows
    if run.peak is not None:
        with answer_field((*here, "peak", "directions")):
            wires = time_direction_rows(
                request, cast(Iterable[Mapping[str, RecordValue]], run.peak["directions"]), "peak"
            )
            if len(set(wires)) != len(wires):
                raise refuse("invalid-result", "Record each tied peak direction once")
            directions = [projector.direction(*wire) for wire in wires]
        directions.sort(
            key=lambda item: tuple(address_order(item[key]) for key in ("link", "from", "to") if key in item)
        )
        projected["peak"] = {**run.peak, "directions": directions}
    if run.delivery is not None:
        projected["delivery"] = run.delivery
    if run.fullest is not None:
        with answer_field((*here, "fullest")):
            projected["fullest"] = _time_fullest(projector, request, run.fullest)
    if run.tables_at is not None:
        captures: list[Object] = []
        for i, entry in enumerate(run.tables_at):
            at = (*here, "tables_at", i)
            with answer_field(at):
                capture = _bound_gate_reason(projector, request, _object(entry), at)
                if "table" in capture:
                    capture["table"] = capture["table"].removeprefix("/")
                    capture["status"] = "recorded"
                else:
                    capture["status"] = (
                        "not_replayable" if capture["instant"] < run.covered[1] else "not_captured"
                    )
            captures.append(capture)
        projected["tables_at"] = captures
    if run.recovery is not None:
        projected["recovery"] = run.recovery
    if run.loads is not None:
        projected["loads"] = [
            {
                "scope": _load_scope(series.scope),
                "directions": [{"intervals": intervals} for intervals in series.directions],
                "loop_intervals": series.loop_intervals,
                "loss": None if series.loss is None else [_project_loss(row) for row in series.loss],
            }
            for series in run.loads
        ]
    return projected


def _time_fullest(
    projector: _Projector, request: Request, rows: Sequence[Mapping[str, RecordValue]]
) -> list[Object]:
    """Name the fullest directions of a run as the rest of the document names them."""
    given = {
        value_key(row["direction"]): cast(Mapping[str, RecordValue], row["direction"])
        for row in rows
        if "direction" in row
    }
    wires = time_direction_rows(request, given.values(), "fullest direction")
    named = {key: projector.direction(*wire) for key, wire in zip(given, wires, strict=True)}
    return [
        {**row, "direction": named[value_key(row["direction"])]} if "direction" in row else {**row}
        for row in rows
    ]


def _stated_campaigns(time: TimeRequest) -> Object:
    """What the campaigns of a question were to do, and the values their targets had at zero."""
    return {
        "campaigns": [
            {
                "campaign": campaign.name,
                "start": exact_number(Fraction(campaign.start)),
                "stages": len(campaign.stages),
                "targets": len(campaign.targets),
                "plans": [time.maintenance[plan].name for plan in campaign.plans],
                "set": {
                    time.fields[position].name: dict(time.fields[position].forms[value])
                    for position, value in campaign.set
                },
            }
            for campaign in time.campaigns
        ],
        "fields": [
            {
                "field": name,
                "initial": [
                    {**form, "targets": [[target.kind, target.name] for target in targets]}
                    for form, targets in groups
                ],
            }
            for name, groups in stated_fields(time).items()
        ],
    }


def _run_outcomes(
    request: Request, events: Sequence[Object], end: Fraction | int, alone: object
) -> tuple[list[Object], ...]:
    """Derive the rows of groups, plans, campaigns and fields from the events and the reports at the end.

    A task whose duration ends exactly with the coverage is done, although no event can say so. A task still
    running there needs its report.
    """
    assert request.time is not None
    histories: dict[object, list[Object]] = {}
    for event in events:
        element = event.get("element", {})
        if (owner := element.get("group", element.get("task"))) is not None:
            key = "group" in element, value_key(cast(RecordValue, owner))
            histories.setdefault(key, []).append(event)

    health: list[Object] = []
    for group in request.time.groups:
        broken, drained = group_intervals(histories.get((True, value_key(group.identity)), ()), end)
        health.append({"group": list(group.identity), "broken": broken, "drained": drained})
    campaigns, values, work = campaign_outcomes(request.time, events, end)
    tasks: list[Object] = []
    for plan in request.time.maintenance:
        if plan.campaign:
            tasks.append(work[plan.name])
            continue
        counts = {"done": 0, "not_started": 0, "not_finished": 0}
        last: Fraction | int = 0
        for task in plan.tasks:
            if alone is not None and value_key(cast(RecordValue, alone)) != value_key(task.identity):
                continue
            try:
                start, ended, reported = task_course(
                    histories.get((False, value_key(task.identity)), ()), end
                )
            except ValueError as error:
                raise ValueError(f"task {task.identity!r}: {error}") from error
            due = None if start is None else start + Fraction(task.duration)
            if ended != (due if due is not None and due < end else None):
                raise ValueError(
                    f"task {task.identity!r} needs its task_end at {due}, the end of its duration"
                    if due is not None and due < end
                    else f"task {task.identity!r} has a task_end at {ended}, but it does not end before {end}"
                )
            if due is not None and reported != (due > end):
                raise ValueError(
                    f"task {task.identity!r} is done at {end}, but a report there says it is not"
                    if reported
                    else f"task {task.identity!r} needs the report task_still_running at {end}"
                )
            if start is None:
                counts["not_started"] += 1
            elif start + Fraction(task.duration) > end:
                counts["not_finished"] += 1
            else:
                counts["done"] += 1
                last = max(last, start + Fraction(task.duration))
        if any(counts.values()):
            complete = counts["not_started"] == counts["not_finished"] == 0
            tasks.append({"plan": plan.name, **counts, "end": last if complete else None})
    return health, tasks, list(campaigns), list(values)


def _project_loss(row: LoadLoss) -> Object:
    places = {"out": row.out, "in": row.in_, "at": row.at}
    return {
        **{k: v for k, v in places.items() if v is not None},
        "cause": row.cause,
        "priority": row.priority,
        "intervals": row.intervals,
    }


def _load_scope(scope: ScopeKey) -> Object:
    kind, address = scope
    return {"kind": kind, "address": address}


def _time_study(
    projector: _Projector,
    request: Request,
    study: TimeStudy,
    planned: RequestStudy,
    q: Fraction,
    here: PathKey,
    *,
    bound: bool,
) -> Object:
    runs = study.runs
    if not bound:
        checked, runs = check_time_input(
            request, planned, study, q, here, projector.view_digest, projector.document_digest
        )
        (verified,) = checked.time_studies
        check_time_request_runs(request, planned, runs, q, here, verified.records)

    def capture_targets(targets: ActionTargets) -> list[Object]:
        return [
            *[{"nodes": node} for node in projector.names("nodes", targets.nodes)],
            *[capture_link(projector.link(wire)) for wire in targets.links],
            *[capture_link(projector.direction(*edge)) for edge in targets.edges],
        ]

    def capture_link(link: Object) -> Object:
        return {"links": link["link"], **{key: part for key, part in link.items() if key != "link"}}

    def forwarding(keys: tuple[TableKey, ...]) -> list[Object]:
        rows: list[Object] = []
        for key in keys:
            row: Object = {
                "node": projector.node(key.node),
                "domain": projector.names("domains", (key.domain,))[0],
                "destination": projector.node(key.destination),
            }
            if key.action == "next_hops":
                row["next_hops"] = [
                    {**projector.direction(wire, key.node), "weight": weight}
                    for wire, weight in zip(key.hops, key.weights, strict=True)
                ]
            elif key.action == "hand_to":
                row["hand_to"] = projector.names("domains", (_need(key.hand_to, "handoff domain"),))[0]
            else:
                row["action"] = key.action
            rows.append(row)
        return rows

    written_rows: dict[int, _EncodedCapturePart] = {}
    written_offers: dict[int, _EncodedCapturePart] = {}

    def record(snapshot: BoundTable) -> Object:
        rows_id = id(snapshot.keys)
        offers_id = id(snapshot.offers)
        rows: object = written_rows.get(rows_id)
        offers: object = written_offers.get(offers_id)
        if rows is None:
            rows = forwarding(snapshot.keys)
            if bound:
                written_rows[rows_id] = rows = _EncodedCapturePart(_encode(rows))
        if offers is None:
            values = _object(snapshot.offers)
            values["q"] = read_fraction(values["q"])
            offers = values
            if bound:
                written_offers[offers_id] = offers = _EncodedCapturePart(_encode(offers))
        model: Object = {"digest": snapshot.digest}
        if snapshot.producer is not None:
            model["producer"] = snapshot.producer
        if snapshot.captured_at is not None:
            model["captured_at"] = snapshot.captured_at
        condition = snapshot.capture
        down = condition.down
        circuits: dict[int, dict[str, int]] = {}
        for wire, carrier, count in down.circuits:
            circuits.setdefault(wire, {})[projector.names("physical", (carrier,))[0]] = count
        return {
            "model": model,
            "offers": offers,
            "forwarding": rows,
            "case": {
                "down": capture_targets(ActionTargets(down.nodes, down.links, down.edges)),
                "circuits": [
                    {
                        "link": (
                            projector.direction(wire, projector.topology.rows(wire)[0])
                            if projector.multiple[projector.link(wire)["link"]] > 1
                            else projector.link(wire)["link"]
                        ),
                        "carriers": carriers,
                    }
                    for wire, carriers in circuits.items()
                ],
                "drain": {"soft": capture_targets(condition.soft), "hard": capture_targets(condition.hard)},
            },
        }

    records: dict[str, Object] = {}
    with answer_field((*here, "records")):
        if study.records.keys() != study.bound_records.keys():
            raise ValueError("time captures must be attached before projection")
        for name, table in study.bound_records.items():
            with answer_field((*here, "records", name)):
                records[name] = record(table)
    if [
        (run.context["case"], run.context.get("occurrence"), run.context.get("control") is True)
        for run in runs
    ] != [(timed.case, timed.occurrence, timed.control) for timed in planned.time_runs]:
        with answer_field((*here, "runs")):
            raise ValueError("time runs must follow the request's planned runs")
    planned_facts = _time_facts(projector, request, planned)
    planned_runs = planned_facts.pop("runs")
    projected: Object = {
        "runs": [
            {**_time_run(projector, request, planned, i, run, facts["case"], (*here, "runs", i)), **facts}
            for i, (run, facts) in enumerate(zip(runs, planned_runs, strict=True))
        ],
        "records": records,
        **planned_facts,
    }
    if study.scopes is not None:
        projected["load_basis"] = study.load_basis
        projected["scopes"] = [roster.record() for roster in study.scopes]
    return projected


def _gate_request(request: Request) -> Request:
    if request.base is None:
        raise ValueError(f"answers: ask gate question {request.question!r} on the run's state with base=")
    return request


def gate_violations(answer: Answer[Study]) -> GateViolations:
    """Return the entry of a gate question whose answer, asked on a base, is violated."""
    if answer.verdict != "violated":
        raise ValueError("answers: a gate violation entry requires a violated answer")
    request = _gate_request(_need(answer.request, "attached gate request"))
    projector = _Projector(request.model)
    rows: list[Object] = []
    for witness in answer.violating:
        row = projector.violation(witness)
        if witness.bound == "max_delay":
            matching = next(
                study
                for study in answer.studies
                if study.name == witness.study and study.state == witness.state
            )
            group = next(
                entry
                for entry in matching.delay_within(witness.case) or ()
                if isinstance(entry, DelayWithin) and entry.key == witness.key
            )
            row.update(_group_counts(group))
        rows.append(row)
    entry: GateViolations = {
        "question": answer.question,
        "violations": cast(Sequence[_GateViolation], _encode(rows)),
    }
    check_gate_entry(entry)
    return entry


def _group_counts(group: DelayWithin) -> Object:
    return {"within": group.within, "delivered": group.delivered, "offered": group.offered}


def gate_reason(checks: GateResult) -> Mapping[str, RecordValue]:
    """Return the reason of a wait or stop from the questions that block it.

    Each entry needs `at`, the instant of the state that it is about.
    """
    reason = {"kind": "gate", "checks": checks}
    check_time_reason(_encode(reason))
    return cast(Mapping[str, RecordValue], reason)


def _model_path(place: Place, tables: Mapping[tuple[str, KeyPath], str]) -> tuple[str | int, ...]:
    def step_of(step: str | int | float | Index) -> str | int:
        return (
            step.position
            if isinstance(step, Index)
            else decimal_text(step)
            if type(step) is int
            else str(step)
        )

    path = tuple(map(step_of, place.key_path))
    # A counted results declaration states several tables under one key; name the one that was read.
    for (source, prefix), address in tables.items():
        if prefix and place.source == source and place.key_path[: len(prefix)] == prefix:
            return (*path[: len(prefix) - 1], address, *path[len(prefix) :])
    return path


def _evidence_message(error: Refused) -> str:
    # A person's terminal text may name source files; gate evidence names their statements by key path.
    message = "\n".join(issue.message for issue in error.refusals)
    for terminal, portable in error.context.portable.items():
        message = message.replace(terminal, portable)
    return message


def gate_refusal_reason(question: str, error: Refused) -> GateRefusal:
    """Return the entry of a gate question that has no answer.

    A `BoundRefused` keeps the quantum and the coordinates of its failed cases. Any other refusal came before
    a case was measured and keeps where it is in the model.
    """
    if not isinstance(error, BoundRefused):
        origin = error.context.origin
        if origin is None:
            raise ValueError(
                "answers: this refusal was not raised by ask; gate evidence records a refusal of "
                "ask(model, question, base=...)"
            )
        asked, based = origin
        if not based:
            raise ValueError(f"answers: ask gate question {asked!r} on the run's state with base=")
        if asked != question:
            raise ValueError(f"answers: the refusal belongs to {asked!r}, not {question!r}")
        tables = error.context.tables
        places = dict.fromkeys(
            _model_path(place, tables) for issue in error.refusals for place in issue.places
        )
        reason = {
            "kind": "gate_refused",
            "question": question,
            "message": _evidence_message(error),
            "places": [list(path) for path in places if path],
        }
        check_gate_entry(reason)
        return cast(GateRefusal, reason)
    if not error.cases:
        raise ValueError("answers: gate refusal has no attached case coordinates")
    request = _gate_request(error.studies[0]._request)  # pyright: ignore[reportPrivateUsage]
    if request.question != question:
        raise ValueError(f"answers: the refusal belongs to {request.question!r}, not {question!r}")
    projector = _Projector(request.model)
    cases: list[Object] = []
    for i, index in error.cases:
        study = error.studies[i]
        case: Object = {
            "state": [_task(projector, task) for task in study.state],
            "study": study.name,
            "case": index,
        }
        study.failure(index)
        cases.append(case)
    reason = _encode(
        {
            "kind": "gate_refused",
            "question": request.question,
            "q": error.studies[0]._q,  # pyright: ignore[reportPrivateUsage]
            "message": _evidence_message(error),
            "cases": cases,
        }
    )
    check_gate_entry(reason)
    return cast(GateRefusal, reason)


def _ratio_text(value: Fraction | int) -> str:
    return f"{decimal_text(value.numerator)}/{decimal_text(value.denominator)}"


@dataclass(frozen=True, slots=True)
class _EncodedCapturePart:
    value: object


def _encode(value: object) -> object:
    if isinstance(value, _EncodedCapturePart):
        return value.value
    if isinstance(value, Fraction):
        return _rational(value)
    if isinstance(value, Mapping):
        return {key: _encode(item) for key, item in cast(Mapping[str, object], value).items()}
    if isinstance(value, (list, tuple)):
        sequence = cast(Sequence[object], value)
        if (column := copy_scalar_column(sequence)) is not None:
            return column
        return [_encode(item) for item in sequence]
    return value


def check_attached_time(model: Model, request: Request, answer: Answer[TimeStudy], digest: str) -> None:
    """Check the same representation that export writes, without document provenance."""
    here = ("answers", 0)
    projected = _encode(_Projector(model).answer(request, answer, here, bound_time=True))
    check_time_answer(projected, digest, here)
    check_time_loads(model, cast(Object, projected), here)


def _unbased(request: Request) -> Request:
    if request.base is not None:
        raise ValueError(
            f"answers: {request.question!r} was asked on a base; it is gate evidence, not a document"
        )
    return request


def project_study(study: Study) -> Object:
    """Return the plan state and cases of an attached static study as an answers document writes them."""
    if not isinstance(study, Study):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("answers: project_study takes a static study; a time study's cases are in its runs")
    request = _unbased(study._request)  # pyright: ignore[reportPrivateUsage]
    planned = study._planned  # pyright: ignore[reportPrivateUsage]
    return cast(Object, _encode(_Projector(request.model).study_facts(request, planned)))


def project_placement_case(answer: Answer[Study], study: int, case: int) -> Object:
    """Project one attached placement for comparison, including in a subset of a study."""
    request = _need(answer.request, "attached request")
    if request.type != "placement" or answer.table is not None:
        raise ValueError("answers: comparison requires a computed placement")
    selected = answer.studies[study]
    readings = _Projector(request.model).static_study(selected, request, answer, "placement")
    return cast(Object, _encode(readings["cases"][case]))


def project_answers(
    model: Model,
    answers: Iterable[Answer[Study | TimeStudy]],
    *,
    versions: Mapping[str, str] | None = None,
    worst_loads: bool = False,
    check: bool = True,
) -> Object:
    """Return the answers document of attached answers of one model.

    `versions` has the version of each engine that answered. With `worst_loads`, a `max_scale` answer keeps
    the loads of its healthy case and of the cases that limit its scale, and drops the others.

    The finished document is checked as when it is read with the model, and against the requests. With
    `check=False` it is not: a caller that still works on the document gives its final form to
    `build_answers`, with the model.
    """
    return _project_answers(
        model, answers, versions=versions, bound_time=False, check=check, worst_loads=worst_loads
    )


def prepare_time_answer(
    request: Request,
    result: Result[TimeStudy],
    *,
    versions: Mapping[str, str],
) -> tuple[Answer[TimeStudy], Object]:
    """Attach a result of NetLab-Sim and write its document, without the checks of the finished document.

    Pass the document unchanged to `check_prepared_time_answer` before you use it or the answer.
    For the result of any other solver, use `attach` and `project_answers`.
    """
    model = request.model
    try:
        answer = attach_sim_result(model, request, result)
        document = _project_answers(model, (answer,), versions=versions, bound_time=True, check=False)
    except Invalid as error:
        raise time_document_refusal(request.question, error) from error
    return answer, document


def _project_answers(
    model: Model,
    answers: Iterable[Answer[Study | TimeStudy]],
    *,
    versions: Mapping[str, str] | None,
    bound_time: bool,
    check: bool,
    worst_loads: bool = False,
) -> Object:
    versions = versions or {}
    if "netlab-model" in versions:
        raise ValueError("answers: the module supplies its own version identity")
    projector = _Projector(model)
    digest = view_digest(model)
    parts: list[Object] = []
    requests: list[Request] = []
    for i, answer in enumerate(answers):
        request = _need(answer.request, "attached request")
        if request.model is not model or answer.view_digest != digest or request.question != answer.question:
            raise ValueError("answers: answer belongs to a different model or question")
        requests.append(_unbased(request))
        parts.append(projector.answer(requests[-1], answer, ("answers", i), bound_time=bound_time))
        if worst_loads and parts[-1]["result"]["kind"] == "max_scale":
            _keep_worst_loads(parts[-1])
    document = cast(
        Object,
        _encode(
            {
                "schema": answers_version(),
                "provenance": {
                    "view_digest": digest,
                    "versions": {"netlab-model": __version__, **versions},
                },
                "answers": parts,
            }
        ),
    )
    if check:
        check_answers(document, model, requests, captures_bound=bound_time)
    return document


def _keep_worst_loads(answer: Object) -> None:
    """Drop the loads of the cases of a `max_scale` answer that do not limit its scale."""
    retained = False
    for study in answer["result"]["studies"]:
        cases: list[Object] = study["cases"]
        healthy = cases[0].get("scale")
        keep: set[int] = set()
        if healthy is not None:
            judged = [
                case
                for case in cases[1:]
                if case.get("chance", case.get("occurrences"))
                and "scale" in case
                and case.get("stop_reason") != "unbounded"
            ]
            keep = {0}
            if all(case["scale"] is not None for case in judged):
                worst = min((case["scale"] for case in judged), default=healthy)
                if worst < healthy:
                    keep.update(case["index"] for case in judged if case["scale"] == worst)
        for case in cases:
            if case["index"] not in keep:
                case.pop("scopes", None)
            elif case.get("scopes"):
                retained = True
    if not retained:
        answer.pop("load_basis", None)

"""Compare a checked answers document with the model that its answers are for."""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from fractions import Fraction
from functools import cache
from typing import Never, cast

import numpy as np

from ._answers_schema import (
    Direction,
    Invalid,
    Object,
    PathKey,
    amount,
    check_fullest_loads,
    direction_key,
    kept_loads,
)
from ._consequences import CaseRows
from ._integer_text import model_number
from ._loads import LoadDirection, every_direction
from ._maintenance import ActionTargets
from ._model import Model
from ._open_capacities import FullestReader, UnitCounts
from ._placement import (
    Fullest,
    Request,
    ask,
    connected_parts,
    placement_coordinates,
    question_limits,
    resolved_network,
)
from ._placement_document import check_placement_registry, placement_registry
from ._records import Index, MissingInput, Number, Refused
from ._time_recovery import RecoveryTopology
from ._view import view_digest

_Limits = dict[tuple[str, int | None], tuple[Fraction | int, frozenset[str] | None]]


def check_model(model: Model, document: Object, requests: Sequence[Request] | None = None) -> None:
    """Refuse a document of another network, or one with other limits or capacities than the model has.

    A document alone shows only that its verdict follows from the limits and capacities it states. Give the
    `requests` of its answers if they are at hand, to compare their studies and cases too.
    """
    if document["provenance"]["view_digest"] != view_digest(model):
        raise Invalid(("provenance", "view_digest"), "the answers are for another network than the model")
    limits = _Written(model)
    topology: RecoveryTopology | None = None
    for i, answer in enumerate(document["answers"]):
        here: PathKey = ("answers", i)
        if answer["question"] not in model.questions.addresses:
            raise Invalid((*here, "question"), f"the model has no question {answer['question']!r}")
        if limits.setting(answer["question"], "type") != answer["type"]:
            raise Invalid((*here, "type"), "the question of the model has another type")
        request = None if requests is None else requests[i]
        if request is not None:
            _check_coordinates(answer["result"]["studies"], request, (*here, "result", "studies"))
        if answer["type"] == "loss_over_time":
            check_time_loads(model, answer, here)
            for j, study in enumerate(answer["result"]["studies"]):
                for k, run in enumerate(study["runs"]):
                    if "recovery" not in run:
                        continue
                    if topology is None:
                        topology = RecoveryTopology(model, connected_parts(resolved_network(model)))

                    def bad_recovery(message: str, *path: str | Index) -> Never:
                        point = (*here, "result", "studies", j, "runs", k)
                        raise Invalid(
                            (*point, *(part.position if isinstance(part, Index) else part for part in path)),
                            message,
                        )

                    topology.check(run["recovery"], run["events"], bad_recovery)
            for at, check in _gate_checks(answer["result"], (*here, "result")):
                limits.check_gate(check, at)
        else:
            limits.check(answer, here)
            request = (
                _check_placement_registry(model, answer, here, request)
                if answer["result"]["kind"] == "placement"
                else None
            )
            _Capacities(model, amount(answer["q"])).check(answer["result"], (*here, "result"), request)


def _check_coordinates(studies: list[Object], request: Request, here: PathKey) -> None:
    """Refuse an answer without exactly the studies, and the cases or runs, that its question asks for."""
    if len(studies) != len(request.studies):
        raise Invalid(here, f"the question asks for {len(request.studies)} studies")
    for i, (study, planned) in enumerate(zip(studies, request.studies, strict=True)):
        timed = request.type == "loss_over_time"
        field = "runs" if timed else "cases"
        size = len(planned.time_runs if timed else planned.cases.causes)
        if len(study[field]) != size:
            raise Invalid((*here, i, field), f"the question asks for {size} {field}")


def _check_placement_registry(
    model: Model, answer: Object, here: PathKey, request: Request | None
) -> Request | None:
    question = answer["question"]
    try:
        if request is None:
            request = ask(model, question)
        expected = placement_registry(request)
    except MissingInput:
        # A document for one question need not contain the answer it took its scale from.
        request = None
        expected = placement_registry(placement_coordinates(model, question))
    except Refused as error:
        raise Invalid((*here, "question"), f"the model refuses its placement question: {error}") from None
    for i, study in enumerate(answer["result"]["studies"]):
        at = (*here, "result", "studies", i, "registry")
        check_placement_registry(study["registry"], expected, at, f"model question {question!r}")
    return request


def check_time_loads(model: Model, answer: Object, here: PathKey) -> None:
    """Compare the fullest directions of each run with its load series, if these have every direction."""
    for i, study in enumerate(answer["result"]["studies"]):
        for k, roster in enumerate(cast(list[Object], study.get("scopes") or [])):
            if not any("fullest" in run for run in study["runs"]):
                continue
            listed = frozenset(
                LoadDirection(one["link"], one["from"], one["to"]) for one in roster["directions"]
            )
            if listed != every_direction(model):
                continue
            for j, run in enumerate(study["runs"]):
                if "fullest" in run:
                    at = (*here, "result", "studies", i, "runs", j, "fullest")
                    check_fullest_loads(run["fullest"], run["loads"][k], roster, at, whole=True)


class _Written:
    """The limits of the questions of a model, each found once."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.limits = cache(self._limits)

    def setting(self, question: str, field: str) -> object | None:
        return self.model.questions.value(field, self.model.questions.row(question))

    def _limits(self, question: str) -> _Limits:
        demands = self.model.demands
        return {
            (limit.bound, limit.key): (
                limit.limit,
                None if limit.rows is None else frozenset(demands.address(limit.rows)),
            )
            for limit in question_limits(self.model, question)
        }

    def percentile(self, question: str) -> Fraction:
        written = self.setting(question, "delay_percentile")
        return Fraction(100) if written is None else Fraction(model_number(cast(Number, written)))

    def check(self, answer: Object, here: PathKey) -> None:
        """Compare the limits that a static answer states, with their demands, with those of its question."""
        result, question, at = answer["result"], answer["question"], (*here, "result")
        stated: _Limits = {
            (group.get("bound", "max_delay"), group["key"]): (
                amount(group["limit"]),
                frozenset(group["demands"]),
            )
            for group in (*result.get("loss_bounds", ()), *result.get("delay_bounds", ()))
        }
        if "max_utilization" in result:
            stated["max_utilization", None] = amount(result["max_utilization"]), None
        written = self.limits(question)
        for key in dict.fromkeys((*written, *stated)):
            if written.get(key) != stated.get(key):
                bound, place = key
                field = {"max_utilization": bound, "max_delay": "delay_bounds"}.get(bound, "loss_bounds")
                item = bound if place is None else f"item {place} of {bound}"
                raise Invalid((*at, field), f"{item} is not the one that question {question!r} has")
        if "delay_percentile" in result and amount(result["delay_percentile"]) != self.percentile(question):
            raise Invalid((*at, "delay_percentile"), f"question {question!r} has another percentile")

    def check_gate(self, check: Object, path: PathKey) -> None:
        """Compare the limits that a gate found broken with those of the question it asked."""
        question = check["question"]
        if question not in self.model.questions.addresses:
            raise Invalid((*path, "question"), f"the model has no question {question!r}")
        for i, broken in enumerate(check.get("violations", ())):
            bound = broken["bound"]
            limit, _ = self.limits(question).get((bound, broken.get("key")), (None, None))
            if limit is not None and bound == "max_delay":
                # A broken delay limit compares the late share of the traffic with the share that may be late.
                limit = 1 - self.percentile(question) / 100
            if limit != amount(broken["limit"]):
                raise Invalid((*path, "violations", i, "limit"), f"question {question!r} has another {bound}")


def _gate_checks(result: Object, path: PathKey) -> Iterator[tuple[PathKey, Object]]:
    """The answers of gate questions that the runs of a time answer quote."""
    for i, study in enumerate(result["studies"]):
        for j, run in enumerate(study["runs"]):
            at = (*path, "studies", i, "runs", j)
            entries = [((*at, "run"), run["run"])]
            entries += [((*at, "events", k), event) for k, event in enumerate(run["events"])]
            for place, entry in entries:
                reason: object = entry.get("reason")
                if isinstance(reason, dict) and (gate := cast(Object, reason)).get("kind") == "gate":
                    for k, check in enumerate(gate["checks"]):
                        yield (*place, "reason", "checks", k), check


class _Capacities:
    """Find the fullest directions of an answer again from the network and what each case takes away."""

    def __init__(self, model: Model, q: Fraction) -> None:
        network = resolved_network(model)
        self.model, self.q = model, q
        self.reader = FullestReader(model, network, q)
        self.node = cache(model.nodes.row)
        self.carrier = cache(model.physical.row)
        self.link = cache(self._link)
        # The fullest direction and the loads name the directions of the network again and again.
        self.edges: dict[Direction, tuple[int, int]] = {
            direction_key(cast(Object, model.links.reference(link, node))): (link, node)
            for link, node in self.reader.places
        }

    def _link(self, name: str, ends: tuple[str, str] | None) -> int:
        links = self.model.links
        return links.row(name) if ends is None else int(links.link_rows([(name, *ends)])[0])

    def links(self, references: Iterable[Object]) -> tuple[int, ...]:
        return tuple(
            self.link(item["link"], tuple(item["ends"]) if "ends" in item else None) for item in references
        )

    def targets(self, stated: Object) -> ActionTargets:
        return ActionTargets(
            tuple(map(self.node, stated["nodes"])),
            self.links(stated["links"]),
            tuple(
                (
                    self.link(item["link"], (item["from"], item["to"]) if "to" in item else None),
                    self.node(item["from"]),
                )
                for item in stated["edges"]
            ),
        )

    def case(self, stated: Object) -> CaseRows:
        down, drop = self.targets(stated["down"]), self.targets(stated["drop"])
        circuits = stated["circuits"]
        lost = self.links(entry["link"] for entry in circuits)
        return CaseRows(
            down.nodes,
            down.links,
            tuple(
                (link, self.carrier(entry["carrier"]), entry["down"])
                for link, entry in zip(lost, circuits, strict=True)
            ),
            down.edges,
            drop.nodes,
            drop.links,
            drop.edges,
        )

    def edge(self, direction: Direction, path: PathKey) -> tuple[int, int]:
        if (edge := self.edges.get(direction)) is None:
            raise Invalid(path, f"link {direction[0]!r} forwards nothing from {direction[1]!r}")
        return edge

    def loads(self, traffic: Mapping[Direction, int | Fraction], path: PathKey) -> UnitCounts:
        loads = np.zeros(len(self.reader.places), dtype=object)
        for direction, units in traffic.items():
            loads[self.reader.places[self.edge(direction, path)]] = units
        return loads

    def check(self, result: Object, path: PathKey, request: Request | None = None) -> None:
        """Compare every load that the answer keeps, and the fullest directions, with the capacities."""
        metrics = None
        if (
            request is not None
            and len(request.leaves) == 1
            and request.forwarding is None
            and len(request.forwarding_models) == 1
            and request.forwarding_models[0].routing == "shortest_paths"
        ):
            network = request.network
            metrics = {
                (int(link), int(sender)): model_number(metric)
                for ends, costs in ((network.a, network.metric.from_a), (network.b, network.metric.from_b))
                for link, sender, metric in zip(network.link_rows, ends, costs.values(), strict=True)
            }
        for i, study in enumerate(result["studies"]):
            drained = self.targets(study["drained"]["hard"])
            for j, case in enumerate(study["cases"]):
                at = (*path, "studies", i, "cases", j)
                kept = {
                    place: (self.loads(loads.units, place), loads.whole)
                    for place, loads in kept_loads(case, result["kind"], self.q, at)
                }
                if not kept and "fullest" not in case:
                    continue
                units = self.reader.left(self.case(case), drained)
                for place, (load, _) in kept.items():
                    self.reader.check_loads(load, units, str(Invalid(place, "the case")))
                loads, whole = kept.get(at, (None, True))
                if (
                    metrics is not None
                    and loads is not None
                    and whole
                    and not any(study["drained"]["soft"].values())
                    and case["totals"]["feasible"]
                    and "rows" in case
                    and case["rows"].keeps("cost_distribution")
                ):
                    row = case["rows"][0]
                    cost = row.get("cost_distribution")
                    if (
                        row["pool"] is None
                        and cost is not None
                        and cost.get("cost_domain") == "physical_network"
                    ):
                        stated_cost = sum(
                            bin["physical_path_cost"] * bin["delivered_units"] for bin in cost["bins"]
                        )
                        measured_cost = sum(
                            metrics[wire] * loads[place] for wire, place in self.reader.places.items()
                        )
                        if stated_cost != measured_cost:
                            raise Invalid(
                                (*at, "rows", 0, "cost_distribution"),
                                "path cost disagrees with the measured flows",
                            )
                if "fullest" not in case:
                    continue
                fullest: Object | None = case["fullest"]
                stated = None
                if fullest is not None:
                    edge = self.edge(direction_key(fullest), (*at, "fullest"))
                    stated = Fullest(edge, fullest["load_units"], fullest["capacity_units"], fullest["ties"])
                label = str(Invalid((*at, "fullest"), "the case"))
                self.reader.check(stated, loads, units, label, whole=whole)

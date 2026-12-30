"""Compare a checked answers document with the model that its answers are for."""

from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from functools import cache
from operator import add
from typing import cast

import numpy as np

from ._answers_schema import (
    Direction,
    Invalid,
    Object,
    PathKey,
    amount,
    answer_field,
    check_fullest_loads,
    direction_key,
    kept_loads,
    loaded_directions,
)
from ._columns import FlagColumn
from ._consequences import CaseRows
from ._given_table import BoundTable
from ._integer_text import exact_number, model_number
from ._loads import LoadDirection, every_direction
from ._maintenance import ActionTargets
from ._model import Model
from ._open_capacities import FullestReader, UnitCounts
from ._placement import (
    Fullest,
    InstalledBefore,
    Request,
    ask,
    ask_stated,
    capacity_pairs,
    case_down,
    question_limits,
    resolved_network,
    scale_demands,
)
from ._placement_document import PlacementRowView, check_placement_registry, placement_registry
from ._records import Number
from ._replay import DemandUnplaced, demand_leaves, offer_units
from ._scale_proof import CaseDemand, scale_offer
from ._view import view_digest

_Limits = dict[tuple[str, int | None], tuple[Fraction | int, frozenset[str] | None]]


# What the question of an answer fixes, and so what the answer has in common with `planned_answer`.
_ANSWER_FACTS = ("solver", "rate_unit")
_RESULT_FACTS = (
    "kind",
    "drawn_scales",
    "demand",
    "traffic_matrix",
    "campaigns",
    "fields",
    "finish_by",
)
_STUDY_FACTS = ("name", "kind", "state", "drained", "seed", "iterations")
_CASE_FACTS = (
    "index",
    "down",
    "drop",
    "circuits",
    "causes",
    "chance",
    "cause_weights",
    "occurrences",
    "trace",
)
_RUN_FACTS = ("case", "demand_factors")


def answer_requests(model: Model, document: Object, requests: Sequence[Request] | None) -> list[Request]:
    """Ask each question of a document of this model again, or take the `requests` of its answers.

    A question can take its scale from an answer that the document lacks. The scale that the document states
    is then used.
    """
    if document["provenance"]["view_digest"] != view_digest(model):
        raise Invalid(("provenance", "view_digest"), "the answers are for another network than the model")
    asked: list[Request] = []
    for i, answer in enumerate(document["answers"]):
        here: PathKey = ("answers", i)
        question = answer["question"]
        if question not in model.questions.addresses:
            raise Invalid((*here, "question"), f"the model has no question {question!r}")
        if model.questions.value("type", model.questions.row(question)) != answer["type"]:
            raise Invalid((*here, "type"), "the question of the model has another type")
        if requests is not None:
            asked.append(requests[i])
            continue
        with answer_field((*here, "question")):
            if answer["type"] == "loss_over_time":
                asked.append(ask(model, question))
            else:
                scale = answer["result"].get("scale")
                stated = None if scale is None else amount(scale)
                asked.append(ask_stated(model, question, stated, Fraction(amount(answer["q"]))))
    return asked


def check_model(model: Model, document: Object, requests: Sequence[Request]) -> None:
    """Compare a document with the `requests` of its answers, and with the limits and capacities of the model.

    A document alone shows only that its verdict follows from the limits and capacities it states.
    """
    limits = _Written(model)
    for i, (answer, request) in enumerate(zip(document["answers"], requests, strict=True)):
        here: PathKey = ("answers", i)
        _check_facts(answer, request, here)
        if answer["type"] == "loss_over_time":
            check_time_loads(model, answer, here)
        else:
            limits.check(answer, here)
            _check_rows(answer["result"], request, (*here, "result"))
            _check_offers(answer, request, (*here, "result"))
            _Directions(request, answer["result"]["kind"]).check(answer["result"], (*here, "result"))
            capacities = _Capacities(model, amount(answer["q"]))
            _check_units(answer["units_report"], request, capacities, (*here, "units_report"))
            capacities.check(answer["result"], (*here, "result"), request)


def _check_facts(answer: Object, request: Request, here: PathKey) -> None:
    """Compare the studies, cases, causes, draws and scales of an answer with those its question asks for."""
    from ._answers import planned_answer

    asked = f"question {request.question!r}"

    def compare(stated: Object, planned: Object, fields: Iterable[str], path: PathKey) -> None:
        for field in fields:
            if stated.get(field) != (wanted := planned.get(field)):
                given = f"must be {wanted!r}" if isinstance(wanted, str | int) else "differs"
                raise Invalid((*path, field), f"{given}, by {asked}")

    def count(stated: Sequence[object], planned: Sequence[object], path: PathKey) -> None:
        if len(stated) != len(planned):
            raise Invalid(path, f"{asked} asks for {len(planned)} {path[-1]}")

    planned = planned_answer(request)
    result, expected = answer["result"], planned["result"]
    compare(answer, planned, _ANSWER_FACTS, here)
    at: PathKey = (*here, "result")
    compare(result, expected, _RESULT_FACTS, at)
    if "scale" in result and result["kind"] == "placement" and amount(result["scale"]) != request.scale:
        raise Invalid((*at, "scale"), f"must be {request.scale}, by {asked}")
    if result.get("time_unit", unit := request.network.units.time) != unit:
        raise Invalid((*at, "time_unit"), f"must be {unit!r}, by {asked}")
    count(result["studies"], expected["studies"], (*at, "studies"))
    forwarding = request.forwarding
    table_at_hand = not (isinstance(forwarding, Mapping) and isinstance(forwarding["table"], str))
    timed = request.time is not None
    rows, fields = ("runs", _RUN_FACTS) if timed else ("cases", (*_CASE_FACTS, "demand_factors"))
    for i, (study, wanted) in enumerate(zip(result["studies"], expected["studies"], strict=True)):
        place = (*at, "studies", i)
        # Without failures of its own, a replay takes the elements that are down or drained from its table.
        known = table_at_hand or wanted.get("name") is not None
        compare(
            study,
            wanted if known else {**wanted, "drained": study["drained"]},
            ("seed", "iterations") if timed else _STUDY_FACTS,
            place,
        )
        count(study[rows], wanted[rows], (*place, rows))
        for j, (row, case) in enumerate(zip(study[rows], wanted[rows], strict=True)):
            if not known:
                case = {**case, **{field: row[field] for field in ("down", "drop", "circuits")}}
            compare(row, case, fields, (*place, rows, j))


def _check_rows(result: Object, request: Request, here: PathKey) -> None:
    """Compare the demands and the ends of each row, and the forwarding scopes, with the question."""
    nodes = request.model.nodes.addresses
    names = request.demand_names
    if "accounting" in result and [row["demand"] for row in result["accounting"]] != list(names):
        raise Invalid((*here, "accounting"), f"question {request.question!r} asks for other demands")
    expected = placement_registry(request)
    if result["kind"] == "placement":
        for i, study in enumerate(result["studies"]):
            at = (*here, "studies", i, "registry")
            check_placement_registry(study["registry"], expected, at, f"model question {request.question!r}")
        return
    ends = (
        [(None, None, *pair) for pair in capacity_pairs(request)]
        if result["kind"] == "max_flow"
        else [
            (
                names[leaf.demand],
                None if result["kind"] == "replay" else leaf.expansion,
                tuple(nodes[i] for i in leaf.source),
                tuple(nodes[i] for i in leaf.destination),
            )
            for leaf in demand_leaves(request.demand_trees)
        ]
    )

    def check(rows: Sequence[Object], path: PathKey) -> None:
        if len(rows) != len(ends):
            raise Invalid(path, f"question {request.question!r} asks for {len(ends)} pairs")
        for k, (row, end) in enumerate(zip(rows, ends, strict=True)):
            stated = (
                row.get("demand"),
                row.get("expansion"),
                tuple(row["sources"]),
                tuple(row["destinations"]),
            )
            if stated != end:
                raise Invalid((*path, k), f"question {request.question!r} asks for another pair here")

    for i, study in enumerate(result["studies"]):
        for j, case in enumerate(study["cases"]):
            at = (*here, "studies", i, "cases", j)
            for field in ("rows", "pairs"):
                if field in case:
                    check(case[field], (*at, field))
            for k, probe in enumerate(case.get("probe_rows", ())):
                check(probe["rows"], (*at, "probe_rows", k, "rows"))
            if "scopes" in case and [row["scope"] for row in case["scopes"]] != expected["scopes"]:
                raise Invalid((*at, "scopes"), f"question {request.question!r} has other forwarding scopes")


def _check_offers(answer: Object, request: Request, here: PathKey) -> None:
    """Compare what the demands ask in each case, or at each probe of a scale, with their rates."""
    result, q = answer["result"], Fraction(amount(answer["q"]))
    asked = f"question {request.question!r}"
    if result["kind"] == "max_scale":
        resolution = request.scale_resolution
        assert resolution is not None
        demands = scale_demands(request)
        for i, (study, planned) in enumerate(zip(result["studies"], request.studies, strict=True)):
            for j, case in enumerate(study["cases"]):
                probes = case.get("history", ())
                down = case_down(planned, j)
                offer = scale_offer(demands, down)
                for field, rate in (("offered", offer.offered), ("excused", offer.excused)):
                    if amount(case["offer"][field]) != rate:
                        at = (*here, "studies", i, "cases", j, "offer", field)
                        raise Invalid(at, f"must be {rate}, by {asked}")
                demand = CaseDemand(resolution, request.scale_up_to, q, demands, down)
                for k, probe in enumerate(probes):
                    if probe.get("totals") is None:
                        continue
                    units = demand.asked(amount(probe["scale"]))
                    if probe["totals"]["reference_request_units"] != units:
                        at = (
                            *here,
                            "studies",
                            i,
                            "cases",
                            j,
                            "history",
                            k,
                            "totals",
                            "reference_request_units",
                        )
                        raise Invalid(at, f"must be {units}, by {asked}")
    elif result["kind"] in ("placement", "replay"):
        fixed = not request.demands.drawn_scales and request.demands.profiles is None
        wanted: list[int] | None = None
        for i, study in enumerate(result["studies"]):
            for j, case in enumerate(study["cases"]):
                if "failed" in case:
                    continue
                if wanted is None or not fixed:
                    wanted = [
                        0 if isinstance(tree, DemandUnplaced) else offer_units(rate, q)
                        for rate, tree in zip(request.case_amounts(i, j), request.demand_trees, strict=True)
                    ]
                rows = cast(Sequence[Object], case["demands"])
                offered, excused = (
                    rows.column(name) if isinstance(rows, PlacementRowView) else [row[name] for row in rows]
                    for name in ("offered_units", "excused_units")
                )
                given = [*map(add, offered, excused)]
                if given != wanted:
                    raise Invalid(
                        (*here, "studies", i, "cases", j), f"{asked} asks for other amounts of its demands"
                    )


class _Directions:
    """The links that forward in a question, with their directions, as its readings name them."""

    def __init__(self, request: Request, result_kind: str) -> None:
        from ._answers import _encode  # pyright: ignore[reportPrivateUsage]

        network = request.network
        names = request.model.links
        self.nodes = request.model.nodes.addresses
        self.links: list[Object] = []
        self.ends: dict[str, set[tuple[str, str | None]]] = {}
        self.capacities: dict[Direction, int | Fraction] = {}
        self.forwarding = request.forwarding
        for i, (link, a, b) in enumerate(zip(network.link_rows, network.a, network.b, strict=True)):
            self.links.append(cast(Object, _encode(names.reference(int(link)))))
            for sender, capacity in ((a, network.capacity.from_a), (b, network.capacity.from_b)):
                direction = direction_key(cast(Object, names.reference(int(link), int(sender))))
                name, start, end = direction
                self.ends.setdefault(name, set()).add((start, end))
                if result_kind == "replay":
                    self.capacities[direction] = model_number(capacity.value_at(i))
        # The senders of each link whose name no other link has.
        self.senders = {
            name: {start for start, _ in sides}
            for name, sides in self.ends.items()
            if all(end is None for _, end in sides)
        }

    def check(self, result: Object, path: PathKey) -> None:
        """Refuse a reading of a direction or a source that the question does not have.

        An answer that lists its links has each of them in every reading by link.
        """
        whole = "links" in result
        if whole and result["links"] != self.links:
            raise Invalid((*path, "links"), "the links are not those of the model")
        for i, study in enumerate(result["studies"]):
            for j, case in enumerate(study["cases"]):
                at = (*path, "studies", i, "cases", j)
                self._maps(case, whole, at)
                if "table" in case:
                    self._table(case, at)
                for k, wire in enumerate(case.get("most_loaded_wires", ())):
                    if amount(wire["configured"]) != self.capacities.get(direction_key(wire)):
                        raise Invalid(
                            (*at, "most_loaded_wires", k, "configured"), "the model gives another capacity"
                        )
                for k, scope in enumerate(case.get("scopes", ())):
                    self._maps(scope, whole, (*at, "scopes", k))
                for field in ("rows", "pairs"):
                    if field in case:
                        self._rows(case[field], whole, (*at, field))
                for k, probe in enumerate(case.get("probe_rows", ())):
                    self._rows(probe["rows"], whole, (*at, "probe_rows", k, "rows"))

    def _table(self, case: Object, path: PathKey) -> None:
        """Compare the recorded table that a case replays with that of the question."""
        given = self.forwarding
        if isinstance(given, InstalledBefore):
            given = given.table
        same = True
        if isinstance(given, BoundTable):
            check = case["digest_check"]
            stated = case["table"], check["recorded_view"], check.get("producer")
            same = stated == (given.name, given.digest, given.producer)
        elif isinstance(given, Mapping):
            tables: object = given["table"]
            same = case["table"] in ((tables,) if isinstance(tables, str) else cast(Sequence[str], tables))
        if not same:
            raise Invalid((*path, "table"), "the question replays another table")

    def _maps(self, holder: Object, whole: bool, path: PathKey, nested: frozenset[str] = frozenset()) -> None:
        for field in ("edge_flows", "edge_reservations", "residual", "loads"):
            reading = cast(Object, holder.get(field) or {})
            if not reading or isinstance(reading.get("unavailable"), str):
                continue
            links = cast(Object, reading["links"] if field in nested else reading)
            if whole and links.keys() != self.ends.keys():
                raise Invalid((*path, field), "the links are not those of the answer")
            for name, stated in links.items():
                if isinstance(stated, dict):
                    same = cast(Object, stated).keys() == self.senders.get(name)
                else:
                    sides = [(row["from"], row["to"]) for row in cast(list[Object], stated)]
                    known = self.ends.get(name, ())
                    same = len(sides) == len(known) and set(sides) == known
                if not same:
                    raise Invalid((*path, field, name), "the directions are not those of the model")

    def _rows(self, rows: Sequence[Object], whole: bool, path: PathKey) -> None:
        if isinstance(rows, PlacementRowView) and not rows.keeps_names():
            return
        for i, row in enumerate(rows):
            at = (*path, i)
            self._maps(row, whole, at, frozenset({"edge_flows", "edge_reservations"}))
            result: Object = row.get("result", {})
            sources = _listed(result, "by_source")
            if sources and [one["source"].get("node") for one in sources] != row["sources"]:
                raise Invalid((*at, "result", "by_source"), "the sources are not those of the pair")
            if any(one["head"]["node"] not in self.nodes for one in _listed(result, "by_tunnel")):
                raise Invalid((*at, "result", "by_tunnel"), "the model has no node with the name of a head")
            named = [
                (field, edge)
                for field in ("min_cut", "saturated_boundary_edges")
                for edge in _listed(row, field)
            ]
            named += [
                (field, one["edge"])
                for field in ("edge_drops", "call_edge_drops")
                for one in _listed(result, field)
            ]
            for field, edge in named:
                if "link" in edge and direction_key(edge)[1:] not in self.ends.get(edge["link"], ()):
                    raise Invalid((*at, field), f"link {edge['link']!r} has no such direction")


def _listed(holder: Object, field: str) -> list[Object]:
    """The entries of a reading, or none if it is unavailable or was not asked for."""
    value: object = holder.get(field)
    return cast(list[Object], value) if isinstance(value, list) else []


def check_time_loads(model: Model, answer: Object, here: PathKey) -> None:
    """Compare the load series of a time answer with the links and nodes of the model.

    The fullest directions of a run follow from its series if these have every direction.
    """
    every = every_direction(model)
    for i, study in enumerate(answer["result"]["studies"]):
        at = (*here, "result", "studies", i)
        for k, roster in enumerate(cast(list[Object], study.get("scopes") or [])):
            listed = frozenset(
                LoadDirection(one["link"], one["from"], one["to"]) for one in roster["directions"]
            )
            if not listed <= every:
                raise Invalid((*at, "scopes", k, "directions"), "a direction is not one of the model")
            for j, run in enumerate(study["runs"]):
                for loss in run["loads"][k].get("loss") or ():
                    if "at" in loss and loss["at"] not in model.nodes.addresses:
                        raise Invalid(
                            (*at, "runs", j, "loads", k, "loss"), f"the model has no node {loss['at']!r}"
                        )
                if listed == every and "fullest" in run:
                    point = (*at, "runs", j, "fullest")
                    check_fullest_loads(run["fullest"], run["loads"][k], roster, point, whole=True)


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

    def whole(self) -> UnitCounts:
        """The capacity of every direction before any failure, in units."""
        return self.reader.left(CaseRows(), ActionTargets())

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

    def _residuals(
        self,
        case: Object,
        kind: str,
        kept: Mapping[PathKey, tuple[UnitCounts, bool]],
        units: UnitCounts,
        path: PathKey,
    ) -> None:
        """Compare the capacity left free with the capacity and, where all loads are kept, with the load.

        That of a row belongs to its own calculation and can leave out what others carry.
        """
        readings: list[tuple[object, PathKey, tuple[PathKey, ...]]] = [(case.get("residual"), path, (path,))]
        if kind == "max_flow":
            for i, pair in enumerate(case.get("pairs", ())):
                at = (*path, "pairs", i)
                readings.append((pair.get("residual"), at, ((*at, "edge_flows"), (*at, "loads"))))
        else:
            probes = [(probe, (*path, "probe_rows", k)) for k, probe in enumerate(case.get("probe_rows", ()))]
            for part, at in ((case, path), *probes):
                rows = cast(Sequence[Object], part.get("rows", ()))
                if isinstance(rows, PlacementRowView):
                    column = cast(Sequence[object], rows.column("residual") or ())
                else:
                    column = [row.get("residual") for row in rows]
                readings += [(value, (*at, "rows", i), ()) for i, value in enumerate(column)]
        for residual, at, places in readings:
            if not isinstance(residual, dict):
                continue
            directions = cast(Object, residual)
            if isinstance(directions.get("unavailable"), str):
                continue
            at = (*at, "residual")
            free = self.loads(loaded_directions(directions), at)
            if (free > units).any():
                raise Invalid(at, "is above the capacity")
            for place in places:
                loads, whole = kept.get(place, (None, False))
                if whole and loads is not None and (free != units - loads).any():
                    raise Invalid(at, "disagrees with the capacity and the load")

    def check(self, result: Object, path: PathKey, request: Request) -> None:
        """Compare every load that the answer keeps, and the fullest directions, with the capacities."""
        metrics = None
        if (
            len(request.leaves) == 1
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
                units = self.reader.left(self.case(case), drained)
                for place, (load, _) in kept.items():
                    self.reader.check_loads(load, units, str(Invalid(place, "the case")))
                self._residuals(case, result["kind"], kept, units, at)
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


def _check_units(report: Object, request: Request, capacities: _Capacities, path: PathKey) -> None:
    """Compare the network that a units report describes with that of the question."""
    units = request.network.units
    mode = "auto" if units.resolution == "auto" else "manual"
    if report.get("mode", mode) != mode:
        raise Invalid((*path, "mode"), f"must be {mode!r}, by the model")
    if "precision" in report and amount(report["precision"]) != exact_number(units.precision):
        raise Invalid((*path, "precision"), "the model asks for another precision")
    if "augmented_capacity_sum_units" not in report:
        return
    whole = capacities.whole()
    if (split := report["split_bound"]) is not None:
        stated = split["nodes"], split["directed_links"]
        nodes = int(cast(FlagColumn, request.model.nodes.column("is_leaf")).values.sum())
        if stated != (nodes, len(whole)):
            raise Invalid(
                (*path, "split_bound"), f"the network has {nodes} nodes and {len(whole)} directed links"
            )
    # The sources that share the tunnels of a mesh enter it by edges that the network does not have.
    pooled = any(len(leaf.source) > 1 for leaf in request.leaves)
    total, own = report["augmented_capacity_sum_units"], sum(whole.tolist())
    if total < own or (total > own and not pooled):
        raise Invalid(
            (*path, "augmented_capacity_sum_units"), f"the links of the network have {own} units of capacity"
        )

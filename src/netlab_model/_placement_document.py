"""Ordered placement readings in the answers document."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from copy import deepcopy
from functools import cache
from typing import Any, cast, overload

from ._answers_schema import (
    Check,
    Invalid,
    Object,
    PathKey,
    _checker,  # pyright: ignore[reportPrivateUsage]
    _path_cost_bins,  # pyright: ignore[reportPrivateUsage]
    _placed,  # pyright: ignore[reportPrivateUsage]
    _pool_row,  # pyright: ignore[reportPrivateUsage]
    _schema,  # pyright: ignore[reportPrivateUsage]
    amount,
)
from ._grammar import address_order
from ._placement import Request

_LEAF_KEYS = ("demand", "expansion", "sources", "destinations")
_NOT_RECORDED = {"unavailable": "not_recorded"}
_FAILED = {"unavailable": "failed"}


@cache
def _readings() -> dict[str, tuple[Object, bool]]:
    defs = _schema()["$defs"]
    fields: dict[str, tuple[Object, bool]] = {}
    for prefix, definition, exclude in (
        ("demand", "Demand", ("demand",)),
        ("leaf", "PlacementRow", (*_LEAF_KEYS, "result")),
        ("delivery", "DeliveryCore", ()),
        ("delivery", "DeliveryDetails", ()),
        ("case", "PlacementReading", ("readings", "totals", "scopes")),
    ):
        shape = defs[definition]
        required = shape.get("required", ())
        fields.update(
            (f"{prefix}.{name}", (body, name in required))
            for name, body in shape["properties"].items()
            if name not in exclude
        )
    fields["case.selected_loads"] = ({"$ref": "#/$defs/PlacementSelectedLoads"}, False)
    return fields


def placement_registry(request: Request) -> Object:
    demands = request.demand_names
    scopes = sorted(request.scope_keys, key=lambda key: (key[0], address_order(key[1])))
    positions = {key: i for i, key in enumerate(scopes)}
    nodes = request.model.nodes.addresses
    return {
        "demands": list(demands),
        "leaves": [
            {
                "demand": demands[leaf.demand],
                "expansion": leaf.expansion,
                "sources": [nodes[row] for row in leaf.source],
                "destinations": [nodes[row] for row in leaf.destination],
            }
            for leaf in request.leaves
        ],
        "scopes": [{"kind": kind, "address": address} for kind, address in scopes],
        "scope_of": [positions[request.scope_keys[i]] for i in request.demands.forwarding],
    }


def check_placement_registry(stated: Object, expected: Object, path: PathKey, origin: str) -> None:
    for field in ("demands", "leaves", "scopes", "scope_of"):
        actual, wanted = stated[field], expected[field]
        if actual == wanted:
            continue
        at = (*path, field)
        if len(actual) == len(wanted):
            position = next(i for i, (a, b) in enumerate(zip(actual, wanted, strict=True)) if a != b)
            at = (*at, position)
            if field == "leaves":
                key = next(key for key in _LEAF_KEYS if actual[position][key] != wanted[position][key])
                at = (*at, key)
        raise Invalid(at, f"placement registry {field} disagrees with {origin}")


def _columns(case: Object, registry: Object, packed: Object | None) -> Object:
    """Extract whole readings from one projected case."""
    if "failed" in case:
        return dict.fromkeys(_readings(), _FAILED)
    if packed is None:
        demands = case.pop("demands")
        leaves = case.pop("rows")
        if [row["demand"] for row in demands] != registry["demands"] or [
            {key: row[key] for key in _LEAF_KEYS} for row in leaves
        ] != registry["leaves"]:
            raise ValueError("answers: placement case differs from its ordered registry")
        groups = {"demand": demands, "leaf": leaves, "delivery": [leaf["result"] for leaf in leaves]}
        readings: Object = {}
        for name, (_, required) in _readings().items():
            group, field = name.split(".", 1)
            if group != "case":
                values = [row[field] if required else row.get(field, _NOT_RECORDED) for row in groups[group]]
                readings[name] = _own(values, required)
    else:
        readings = packed
    for name in _readings():
        group, field = name.split(".", 1)
        if group == "case":
            readings[name] = {"values": [case.pop(field)]} if field in case else _NOT_RECORDED
    return readings


def _own(values: list[object], required: bool) -> Object:
    return {"values": values} if required or any(item != _NOT_RECORDED for item in values) else _NOT_RECORDED


def placement_column_names() -> tuple[str, ...]:
    return tuple(name for name in _readings() if not name.startswith("case."))


def pack_case(case: Object, registry: Object, control: Object | None, packed: Object | None) -> None:
    readings = _columns(case, registry, packed)
    if control is not None:
        for name, reading in readings.items():
            if isinstance(reading, dict) and "values" in reading and reading == control[name]:
                readings[name] = "control"
    case["readings"] = readings


def recorded_column(case: Object, name: str) -> bool:
    reading = case["readings"][name]
    return reading != _NOT_RECORDED and reading != _FAILED


@cache
def _value_check(name: str) -> Check:
    return _checker(_readings()[name][0])


@cache
def _column_minimum(name: str) -> int | None:
    shape = _readings()[name][0]
    if shape.get("type") == "integer" and shape.keys() <= {"type", "minimum", "title", "description"}:
        return cast(int | None, shape.get("minimum"))
    return None


def _sparse_loads(scopes: list[Object], path: PathKey) -> None:
    for i, scope in enumerate(scopes):
        size = 0
        at = (*path, i)
        links: dict[str, Object | list[Object]] = scope["loads"]
        for link, loads in links.items():
            wire = (*at, "loads", link)
            if not loads:
                raise Invalid(wire, "omit a link with no nonzero direction")
            directions = (
                [((row["from"], row["to"]), row["value"]) for row in loads]
                if isinstance(loads, list)
                else list(loads.items())
            )
            if len({direction for direction, _ in directions}) != len(directions):
                raise Invalid(wire, "sparse load directions must be distinct")
            if any(amount(value) == 0 for _, value in directions):
                raise Invalid(wire, "omit explicit zero loads from sparse readings")
            size += len(directions)
        if size != scope["nonzero_directions"]:
            raise Invalid((*at, "nonzero_directions"), f"sparse loads give {size} nonzero directions")


def _resolve(case: Object, registry: Object, control: Object | None, path: PathKey, *, check: bool) -> Object:
    readings = case["readings"]
    if check and (missing := _readings().keys() - readings.keys()):
        raise Invalid((*path, min(missing)), "required placement reading is missing")
    if check and (extra := readings.keys() - _readings().keys()):
        raise Invalid((*path, min(extra)), "unknown placement reading")
    failed = "failed" in case
    result: Object = {}
    for name, (_, required) in _readings().items():
        reading = readings[name]
        group = name.partition(".")[0]
        if failed:
            if reading != _FAILED:
                raise Invalid((*path, name), "failed case cannot carry a measurement")
            continue
        if reading == _NOT_RECORDED:
            if required:
                raise Invalid((*path, name), "this measurement is required")
            continue
        if reading == "control":
            if control is None or name not in control:
                raise Invalid((*path, name), "no measured control column")
            result[name] = control[name]
            continue
        if "values" not in reading:
            raise Invalid((*path, name), "expected values, control or an unavailable reading")
        values = reading["values"]
        if check:
            size = 1 if group == "case" else len(registry["demands" if group == "demand" else "leaves"])
            if len(values) != size:
                raise Invalid((*path, name, "values"), "wrong column length")
            if control is not None and name in control and values == control[name]:
                raise Invalid((*path, name), "column equal to the control must reference it")
            if not required and all(item == _NOT_RECORDED for item in values):
                raise Invalid((*path, name), "a column with no values must be unavailable")
            minimum = _column_minimum(name)
            if minimum is None or set(map(type, values)) != {int} or min(values) < minimum:
                for position, item in enumerate(values):
                    if not required and group != "case" and item == _NOT_RECORDED:
                        continue
                    _placed(_value_check(name), item, (*path, name, "values", position))
            if name == "delivery.plan":
                for position, plan in enumerate(values):
                    if plan.get("total_planned_bandwidth_units") and not plan["pairs"]:
                        raise Invalid(
                            (*path, name, "values", position, "pairs"),
                            "a plan with positive planned bandwidth needs a pair",
                        )
            if name == "case.selected_loads":
                _sparse_loads(values[0], (*path, name, "values", 0))
        result[name] = values
    return result


_NAMING = frozenset(
    {
        "edge_flows",
        "edge_reservations",
        "residual",
        "min_cut",
        "saturated_boundary_edges",
        "edge_drops",
        "call_edge_drops",
        "by_source",
        "by_tunnel",
    }
)


class PlacementRowView(Sequence[Object]):
    """Reconstruct only the requested row in the study registry."""

    def __init__(self, identities: Sequence[Object], columns: Object, *, demands: bool) -> None:
        self._identities = identities
        self._fields = {
            name.partition(".")[2]: values
            for name, values in columns.items()
            if name.startswith("demand." if demands else "leaf.")
        }
        self._delivery = (
            None
            if demands
            else {
                name.partition(".")[2]: values
                for name, values in columns.items()
                if name.startswith("delivery.")
            }
        )

    @property
    def names(self) -> list[str]:
        """The demand of each row."""
        return [row["demand"] for row in self._identities]

    def keeps(self, name: str) -> bool:
        return name in self._fields

    def column(self, name: str, *, delivery: bool = False) -> Any:
        columns = self._delivery if delivery else self._fields
        return None if columns is None else columns.get(name)

    def covers(self, name: str, *, delivery: bool = False) -> bool | None:
        """Whether every row has this reading, or None if no row has it."""
        column = self.column(name, delivery=delivery)
        return None if column is None else _NOT_RECORDED not in column

    def keeps_names(self) -> bool:
        """Whether a row has a reading that names links or sources."""
        return bool(_NAMING & {*self._fields, *(self._delivery or ())})

    def shares_counts(self, control: PlacementRowView) -> bool:
        if self._delivery is None or control._delivery is None:
            return self._delivery is control._delivery and all(
                column is control._fields[name] for name, column in self._fields.items()
            )
        return all(
            self._fields[name] is control._fields[name]
            for name in ("reference_request_units", "reference_shortfall_units", "offered_units")
        ) and all(
            self._delivery.get(name) is control._delivery.get(name)
            for name in (
                "requested_units",
                "offered_units",
                "admitted_units",
                "delivered_units",
                "unadmitted_units",
                "source_drop_units",
                "edge_drop_units",
                "by_source",
                "by_tunnel",
            )
        )

    def __len__(self) -> int:
        return len(self._identities)

    @overload
    def __getitem__(self, position: int) -> Object: ...

    @overload
    def __getitem__(self, position: slice) -> list[Object]: ...

    def __getitem__(self, position: int | slice) -> Object | list[Object]:
        if isinstance(position, slice):
            return [self[index] for index in range(*position.indices(len(self)))]
        row = dict(self._identities[position])
        for name, column in self._fields.items():
            if (value := column[position]) != _NOT_RECORDED:
                row[name] = value
        if self._delivery is not None:
            row["result"] = {
                name: value
                for name, column in self._delivery.items()
                if (value := column[position]) != _NOT_RECORDED
            }
        return row


def _cases(study: Object, path: PathKey, *, check: bool) -> Iterator[Object]:
    registry = study["registry"]
    demands = [{"demand": name} for name in registry["demands"]]
    leaves = registry["leaves"]
    control = None
    selected = study.get("selected_cases", [])
    if check and (selected != sorted(set(selected)) or (selected and selected[-1] >= len(study["cases"]))):
        raise Invalid((*path, "selected_cases"), "selected cases must be distinct case indices in order")
    coverage = frozenset(selected)
    for i, case in enumerate(study["cases"]):
        at = (*path, "cases", i)
        if check and "selected_loads" in case:
            raise Invalid((*at, "selected_loads"), "write loads in readings.case.selected_loads")
        columns = _resolve(case, registry, control, (*at, "readings"), check=check)
        if check and ("case.selected_loads" in columns) != (i in coverage):
            raise Invalid(
                (*at, "readings", "case.selected_loads"),
                "selected loads disagree with the listed selected_cases",
            )
        if i == 0:
            control = columns
        dense = {name: value for name, value in case.items() if name != "readings"}
        if "failed" not in case:
            dense["demands"] = PlacementRowView(demands, columns, demands=True)
            dense["rows"] = PlacementRowView(leaves, columns, demands=False)
            for name, values in columns.items():
                if name.startswith("case."):
                    dense[name.partition(".")[2]] = values[0]
            if check and (
                {
                    "leaf.edge_flows",
                    "leaf.edge_reservations",
                    "delivery.edge_drops",
                    "delivery.call_edge_drops",
                }
                & columns.keys()
            ):
                for j, row in enumerate(dense["rows"]):
                    row_path = (*at, "rows", j)
                    _pool_row(row, row_path)
            costs = columns.get("leaf.cost_distribution")
            if check and costs is not None:
                delivered = columns["delivery.delivered_units"]
                if (
                    i == 0
                    or control is None
                    or not (
                        costs is control.get("leaf.cost_distribution")
                        and delivered is control.get("delivery.delivered_units")
                    )
                ):
                    for j, (cost, units) in enumerate(zip(costs, delivered, strict=True)):
                        if cost != _NOT_RECORDED:
                            _path_cost_bins(
                                cost["bins"], units, (*at, "rows", j, "cost_distribution", "bins")
                            )
        yield dense


def answer_view(answer: Object, *, here: PathKey | None = None) -> Object:
    """Return an answer of a checked document with its placement cases in rows, read on access."""
    result = answer["result"]
    if result["kind"] != "placement":
        return answer
    studies = [
        {
            **study,
            "cases": list(_cases(study, (*(here or ()), "result", "studies", i), check=here is not None)),
        }
        for i, study in enumerate(result["studies"])
    ]
    return {**answer, "result": {**result, "studies": studies}}


def unfold_case(answer: Object, study: int, case: int) -> Object:
    """Return a detached, ordinary JSON object for one case of a checked static answer."""
    result = answer["result"]
    if result["kind"] != "placement":
        return deepcopy(result["studies"][study]["cases"][case])
    stored = result["studies"][study]
    index = range(len(stored["cases"]))[case]
    subset = {
        **stored,
        "cases": stored["cases"][:1] if index == 0 else [stored["cases"][0], stored["cases"][index]],
    }
    unfolded = list(_cases(subset, (), check=False))[-1]
    for name in ("rows", "demands"):
        if name in unfolded:
            unfolded[name] = list(cast(Sequence[Object], unfolded[name]))
    return deepcopy(unfolded)

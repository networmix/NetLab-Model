"""Read the strict, versioned answers document."""

from __future__ import annotations

import json
import re
from array import array
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cache
from importlib.resources import files
from itertools import accumulate
from math import ceil, gcd
from os import PathLike
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, TypeAlias, TypeVar, cast

import numpy as np
from numpy.typing import NDArray

from ._answer_evidence import PlacementTotals, RangeRefusal, ScaleProbe, ScaleSearch
from ._delay_bounds import (
    Exact,
    ExactOrBounds,
    UnitsWithin,
    delay_counts,
    exceeds,
    fewer_at_wider_limit,
    late_share,
)
from ._grammar import AddressOrder, address_order
from ._integer_text import decimal_integer, read_fraction
from ._model import Model, Results, build_results
from ._question_reading import LOSS_BOUNDS, QUESTION_LIMITS
from ._records import Index, Place, RecordValue, Refused, refuse
from ._replay import flow_excused
from ._result_outputs import ForwardingFailure, check_owning_pool, check_pool_ends, pool_sources
from ._scale_proof import NoLimit, SearchRefusal, check_search, least_scale
from ._schema import child_field, expand, mapping, named_type
from ._time_results import (
    CampaignWork,
    campaign_course,
    campaign_totals,
    campaign_work,
    field_values,
    group_intervals,
    maintenance_finish,
    read_time_rows,
    task_course,
)
from ._values import form_key

if TYPE_CHECKING:
    from ._placement import Request, RequestStudy

Object: TypeAlias = dict[str, Any]
PathKey: TypeAlias = tuple[str | int, ...]
Members: TypeAlias = AbstractSet[str]
Check: TypeAlias = Callable[[object], Members]
_Checked = TypeVar("_Checked")
_NO_MEMBERS: Members = frozenset()
_SCALARS = (str, int, bool)
_COLUMN_SCALARS = frozenset((*_SCALARS, type(None)))


class Invalid(ValueError):
    def __init__(self, path: PathKey, message: str, *, matched: bool = True) -> None:
        self.path = path
        self.message = message
        self.rank = len(path), matched
        location = "/".join(str(key).replace("~", "~0").replace("/", "~1") for key in path)
        super().__init__(f"answers /{location}: {message}")

    def enter(self, key: str | int) -> None:
        """Put the place, found inside a member, under that member."""
        Invalid.__init__(self, (key, *self.path), self.message, matched=self.rank[1])


class AnswerError(ValueError):
    """A reason for refusing evidence before a document location is known."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(f"answers: {message}")

    def __reduce__(self) -> tuple[type[AnswerError], tuple[str]]:
        return type(self), (self.message,)


def _answer_place(path: PathKey) -> Place:
    return Place("answers", key_path=tuple(Index(key) if isinstance(key, int) else key for key in path))


def time_document_refusal(question: str, error: Invalid) -> Refused:
    return refuse("invalid-time-run", str(error), _answer_place(error.path), elements=(question,))


class answer_field:
    """Keep the document location when projection cannot resolve supplied evidence."""

    def __init__(self, path: PathKey) -> None:
        self.path = path

    def __enter__(self) -> None:
        pass

    def __exit__(
        self, _kind: type[BaseException] | None, error: BaseException | None, _traceback: TracebackType | None
    ) -> None:
        if isinstance(error, Invalid):
            return
        if isinstance(error, Refused):
            if any(place.source == "answers" for issue in error.refusals for place in issue.places):
                return
            place = _answer_place(self.path)
            raise Refused(
                tuple(replace(issue, places=(place, *issue.places)) for issue in error.refusals)
            ) from error
        if isinstance(error, KeyError):
            raise Invalid((*self.path, str(error.args[0])), "required field is missing") from error
        if isinstance(error, AnswerError):
            raise Invalid(self.path, error.message) from error
        if isinstance(error, (ValueError, TypeError)):
            raise Invalid(self.path, str(error)) from error


@cache
def _schema() -> Object:
    return cast(
        Object, json.loads(files("netlab_model").joinpath("ANSWERS.json").read_text(encoding="utf-8"))
    )


def amount(value: int | str) -> Fraction:
    return read_fraction(value)


def _exact_or_bounds(value: int | str | list[int | str]) -> ExactOrBounds:
    """A value, or the pair of its bounds in ascending order."""
    if not isinstance(value, list):
        return amount(value)
    least, most = map(amount, value)
    return least, most


def _same(value: object, expected: object) -> bool:
    return type(value) is type(expected) and value == expected


_ANSWER_TYPES = {
    "placement": "PlacementAnswer",
    "max_flow": "MaxFlowAnswer",
    "max_scale": "MaxScaleAnswer",
    "loss_over_time": "TimeAnswer",
}
_KINDS = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}


def _placed(check: Callable[[object], _Checked], value: object, path: PathKey) -> _Checked:
    """Check a value that stands at `path`."""
    try:
        return check(value)
    except Invalid as error:
        for key in reversed(path):
            error.enter(key)
        raise


# The checks below take a value and say what is wrong at a place inside it. Each record and list
# on the way up adds its own step, so a value that is right costs no place.
def _checker(shape: Object) -> Check:
    """Turn a shape into its check, which returns the member names that the shape evaluated."""
    if link := shape.get("$ref"):
        return _reference(cast(str, link).removeprefix("#/$defs/"))
    if shape.get("format") == "recorded-amount":
        return _recorded_amount
    if options := shape.get("anyOf"):
        return _choice(options, shape.get("title"))
    if components := shape.get("allOf"):
        return _together([_checker(component) for component in components], shape)
    inside: dict[type, Check] = {dict: _members(shape), list: _items(shape)}
    if "minLength" in shape or "pattern" in shape:
        inside[str] = _text(shape)
    if "minimum" in shape:
        inside[int] = _at_least(shape["minimum"])
    kind = shape.get("type")
    due = _KINDS[kind] if kind else None

    def typed(value: object) -> Members:
        stated = cast(type, type(value))
        if due is not None and stated is not due:
            raise Invalid((), f"expected {kind}")
        check = inside.get(stated)
        return check(value) if check else _NO_MEMBERS

    def listed(value: object) -> Members:
        if "const" in shape and not _same(value, shape["const"]):
            raise Invalid((), f"expected {shape['const']!r}")
        if "enum" in shape and not any(_same(value, item) for item in shape["enum"]):
            raise Invalid((), f"expected one of {shape['enum']!r}")
        return typed(value)

    return listed if "const" in shape or "enum" in shape else typed


@cache
def _document_check() -> Check:
    return _checker(_schema())


@cache
def _definition(name: str) -> Check:
    return _checker(_schema()["$defs"][name])


@cache
def _row_field(name: str) -> Check:
    return _checker(_schema()["$defs"]["PlacementRow"]["properties"][name])


_capture_checks: ContextVar[dict[tuple[str, int], Members] | None] = ContextVar(
    "capture_checks", default=None
)


def _reference(name: str) -> Check:
    if name in {"TimeReason", "TimeEvent"}:
        return _by_kind(name)

    def follow(value: object) -> Members:
        return _definition(name)(value)

    if name in {"CaptureForwardingRows", "CaptureOffers"}:

        def capture(value: object) -> Members:
            checks = _capture_checks.get()
            if checks is None:
                return follow(value)
            key = name, id(value)
            if key not in checks:
                checks[key] = follow(value)
            return checks[key]

        return capture

    def fraction(value: object) -> Members:
        members = _definition(name)(value)
        if type(value) is str:
            n, d = map(decimal_integer, value.split("/"))
            if d == 1 or gcd(n, d) != 1:
                raise Invalid((), "write a whole integer or reduced fraction")
        return members

    def answer(value: object) -> Members:
        # The declared type chooses the branch, so a diagnosis never depends on key order.
        declared = None
        if isinstance(value, dict):
            record = cast(Object, value)
            stated = record.get("type")
            declared = _ANSWER_TYPES.get(stated) if isinstance(stated, str) else None
            if declared == "PlacementAnswer" and isinstance(record.get("result"), dict):
                # Both variants can name NetGraph. Diagnose the one the result actually claims.
                declared = "ReplayAnswer" if record["result"].get("kind") == "replay" else declared
        return _definition(declared or name)(cast(object, value))

    def traffic(value: object) -> Members:
        members = _definition(name)(value)
        record = cast(Object, value)
        if name == "PoolIngress":
            with answer_field(("sources",)):
                pool_sources(record["sources"], record["source"])
        if name == "DirectionalUnits":
            _pool_amounts(record.get("pool_ingress", ()), ("pool_ingress",))
        if name in {"PlacementRow", "CapacityPair"}:
            _pool_row(record, ())
        if name == "PlacementRow" and "cost_distribution" in record:
            _path_costs(record, ("cost_distribution", "bins"))
        return members

    if name in {"Rational", "NonnegativeAmount", "PositiveAmount", "Decimal"}:
        return fraction
    if name in {"PoolIngress", "DirectionalUnits", "PlacementRow", "CapacityPair"}:
        return traffic
    return answer if name == "Answer" else follow


@cache
def _by_kind(name: str) -> Check:
    """Report a bad payload in the selected variant, not a mismatch with another tag."""

    @cache
    def variants() -> dict[str, Check]:
        result: dict[str, Check] = {}
        for candidate in _schema()["$defs"][name]["anyOf"]:
            tag = candidate.get("properties", {}).get("kind", {})
            check = _checker(candidate)
            for kind in [tag["const"]] if "const" in tag else tag.get("enum", ()):
                result.setdefault(kind, check)
        return result

    def check(value: object) -> Members:
        if not isinstance(value, dict):
            return _definition(name)(value)
        record = cast(Object, value)
        kind = record.get("kind")
        if isinstance(kind, str) and (variant := variants().get(kind)):
            return variant(record)
        if "kind" not in record:
            raise Invalid(("kind",), "required field is missing")
        if name == "TimeReason":
            raise Invalid(("kind",), "unknown reason kind")
        raise Invalid(("kind",), f"expected one of {list(variants())!r}")

    return check


def _kinds(shape: Object) -> set[type]:
    """The types a value of this shape can have."""
    if link := shape.get("$ref"):
        return _kinds(_schema()["$defs"][cast(str, link).removeprefix("#/$defs/")])
    if options := shape.get("anyOf"):
        return set[type]().union(*map(_kinds, options))
    if kind := shape.get("type"):
        return {_KINDS[kind]}
    return set(_KINDS.values())


def _choice(options: Sequence[Object], expected: str | None = None) -> Check:
    checks = [_checker(option) for option in options]

    def relevance(error: Invalid) -> tuple[int, bool, int]:
        # A tuple variant that got past its discriminator gives a more useful item error.
        first = error.path[0] if error.path else None
        return (*error.rank, first if isinstance(first, int) else -1)

    @cache
    def possible(kind: type) -> list[Check]:
        return [check for check, option in zip(checks, options, strict=True) if kind in _kinds(option)]

    def choose(value: object) -> Members:
        for check in possible(type(value)):
            try:
                return check(value)
            except Invalid:
                continue
        errors: list[Invalid] = []
        try:
            for check in checks:
                try:
                    return check(value)
                except Invalid as error:
                    errors.append(error)
            error = max(errors, key=relevance)
            if expected is not None and len(error.path) <= 1 and not error.rank[1]:
                raise Invalid((), f"expected {expected}", matched=False)
            raise error
        finally:
            # The tracebacks point back to this frame.
            errors.clear()

    return choose


def _together(checks: Sequence[Check], shape: Object) -> Check:
    closed = shape.get("unevaluatedProperties") is False

    def check(value: object) -> Members:
        members = set[str]().union(*[component(value) for component in checks])
        if closed and isinstance(value, dict):
            for key in cast(Object, value):
                if key not in members:
                    raise Invalid((key,), "unknown field")
        return members

    return check


def _dependent_fields(record: Mapping[str, object], required: Mapping[str, Sequence[str]]) -> None:
    for key, dependencies in required.items():
        if key in record:
            for dependency in dependencies:
                if dependency not in record:
                    raise Invalid((dependency,), f"required field when {key!r} is present")


def _members(shape: Object) -> Check:
    least = shape.get("minProperties", 0)
    properties: Object = shape.get("properties", {})
    checks = {key: _checker(position) for key, position in properties.items()}
    required: Sequence[str] = shape.get("required", ())
    dependent: Mapping[str, Sequence[str]] = shape.get("dependentRequired", {})
    extra = shape.get("additionalProperties", True)
    others = _checker(cast(Object, extra)) if isinstance(extra, dict) else None

    def check(value: object) -> Members:
        record = cast(Object, value)
        if len(record) < least:
            raise Invalid((), "write at least one field")
        for key in required:
            if key not in record:
                matched = not properties.keys().isdisjoint(record)
                raise Invalid((key,), "required field is missing", matched=matched)
        if dependent:
            _dependent_fields(record, dependent)
        key = ""
        try:
            for key, item in record.items():
                if inner := checks.get(key, others):
                    inner(item)
                elif extra is False:
                    raise Invalid((), "unknown field")
        except Invalid as error:
            error.enter(key)
            raise
        return record.keys() & checks.keys() if others is None else record.keys()

    return check


def _items(shape: Object) -> Check:
    least, most = shape.get("minItems", 0), shape.get("maxItems")
    first = [_checker(position) for position in shape.get("prefixItems", ())]
    rest = _checker(shape["items"]) if "items" in shape else None

    def check(value: object) -> Members:
        values = cast(list[object], value)
        if len(values) < least or most is not None and len(values) > most:
            raise Invalid((), "wrong array length")
        index = 0
        try:
            for index, item in enumerate(values):
                if inner := first[index] if index < len(first) else rest:
                    inner(item)
        except Invalid as error:
            error.enter(index)
            raise
        return _NO_MEMBERS

    return check


def _text(shape: Object) -> Check:
    least = shape.get("minLength", 0)
    pattern = re.compile(shape["pattern"]) if "pattern" in shape else None

    def check(value: object) -> Members:
        text = cast(str, value)
        if len(text) < least:
            raise Invalid((), "text must not be empty")
        if pattern is not None and not pattern.fullmatch(text):
            raise Invalid((), "text has the wrong format")
        return _NO_MEMBERS

    return check


def _at_least(minimum: int) -> Check:
    def check(value: object) -> Members:
        if cast(int, value) < minimum:
            raise Invalid((), f"expected at least {minimum}")
        return _NO_MEMBERS

    return check


def _recorded_amount(value: object) -> Members:
    if type(value) in (str, int, float, Fraction):
        try:
            read_fraction(cast(str | int | float | Fraction, value))
            return _NO_MEMBERS
        except (ValueError, ArithmeticError):
            pass
    raise Invalid((), "expected a number or fraction text")


def _event_alias(shape: Object, singular: str, plural: str) -> Object:
    return {
        **shape,
        "properties": {
            plural if key == singular else key: child for key, child in shape["properties"].items()
        },
        "required": [plural if key == singular else key for key in shape["required"]],
    }


def _recorded_event_shape(shape: Object) -> Object:
    """Keep the answers shape while allowing values that the projector resolves later."""
    if link := shape.get("$ref"):
        name = cast(str, link).removeprefix("#/$defs/")
        if name == "FieldValue":
            # A solver can give the written value itself. The projection describes that value.
            return {}
        if name == "Rational":
            return {"format": "recorded-amount"}
        definition = cast(Object, _schema()["$defs"][name])
        result = _recorded_event_shape(definition)
        if name in {"Link", "DirectedLink"}:
            # The projector can resolve an expanded wire before writing its canonical ends.
            direction = _schema()["$defs"]["DirectedLink"]["properties"]
            expanded = {
                "type": "object",
                "properties": {
                    "link": {
                        "type": "object",
                        "properties": direction,
                        "required": ["link", "from", "to"],
                        "additionalProperties": False,
                    },
                    "from": direction["from"],
                },
                "required": result["required"],
                "additionalProperties": False,
            }
            return {
                "anyOf": [
                    result,
                    expanded,
                    _event_alias(result, "link", "links"),
                    _event_alias(expanded, "link", "links"),
                ]
            }
        if name == "Element":
            result["title"] = "a network element"
            alternatives = cast(list[Object], result["anyOf"])
            for position in tuple(alternatives):
                for singular, plural in (("node", "nodes"), ("domain", "domains")):
                    if singular in position.get("properties", {}):
                        alternatives.append(_event_alias(position, singular, plural))
        if name == "TimeChange":
            # Other effects can be recorded alongside the projected network targets.
            result["additionalProperties"] = True
        if name == "Targets":
            # Projecting a whole wire resolves bare addresses and fills out the empty groups.
            result.pop("required", None)
            links = result["properties"]["links"]
            links["items"] = {"anyOf": [links["items"], {"$ref": "#/$defs/Address"}]}
        if name == "CircuitLoss":
            properties = result["properties"]
            properties["link"] = {"anyOf": [properties["link"], {"$ref": "#/$defs/Address"}]}
        return result
    result = dict(shape)
    for key in ("anyOf", "allOf", "prefixItems"):
        if key in shape:
            result[key] = [_recorded_event_shape(child) for child in shape[key]]
    if "properties" in shape:
        result["properties"] = {
            key: _recorded_event_shape(child) for key, child in shape["properties"].items()
        }
    for key in ("items", "additionalProperties"):
        if isinstance(child := shape.get(key), dict):
            result[key] = _recorded_event_shape(cast(Object, child))
    return result


_TYPED_CAUSES = ("#/$defs/OutageCause", "#/$defs/FailureSource")


_EventChecks = tuple[dict[str, Check], tuple[str, ...], Mapping[str, Sequence[str]]]


@cache
def _recorded_event_checks() -> tuple[dict[str, Check], dict[str, _EventChecks]]:
    run = expand(mapping(named_type("TimeRunResults")["item"]))
    event = expand(mapping(child_field(run, "events")["item"]))
    fields: dict[str, list[Object]] = {
        key: [] for key, cell in mapping(event["fields"]).items() if mapping(cell).get("answers_event")
    }
    choices: dict[str, _EventChecks] = {}
    for variant in _schema()["$defs"]["TimeEvent"]["anyOf"]:
        properties = cast(Object, variant["properties"])
        checks: dict[str, Check] = {}
        for key in fields.keys() & properties.keys():
            shape = _recorded_event_shape(properties[key])
            if shape not in fields[key]:
                fields[key].append(shape)
            # Binding an element to its event's task or health policy is checked in attach.
            if key != "element":
                checks[key] = _checker(shape)
        # A recorded work or health cause can be omitted. An outage and a failure carry what caused them,
        # and a tunnel installation carries the lists read by routing recovery.
        required = tuple(
            key
            for key in variant["required"]
            if key in fields and (key != "cause" or properties[key].get("$ref") in _TYPED_CAUSES)
        )
        for kind in properties["kind"]["enum"]:
            choices[kind] = checks, required, variant.get("dependentRequired", {})
    fallback = {
        key: _choice(shapes, "an event element" if key == "element" else None)
        for key, shapes in fields.items()
    }
    return fallback, choices


def _recorded_event_value(value: RecordValue) -> object:
    if isinstance(value, Mapping):
        return {key: _recorded_event_value(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_recorded_event_value(item) for item in value]
    return value


def check_recorded_event(event: Mapping[str, RecordValue], kind: str) -> None:
    """Check fields the time-row grammar reads without projecting their values."""
    fields, choices = _recorded_event_checks()
    checks, required, dependent = choices.get(kind, ({}, (), {}))
    for key in required:
        if key not in event:
            raise Invalid((key,), "required field is missing")
    if dependent:
        _dependent_fields(event, dependent)
    if "campaigns" in event and "campaigns" not in checks:
        raise Invalid(("campaigns",), "unknown field")
    for key, default in fields.items():
        if key not in event:
            continue
        value = event[key]
        if (
            key == "element"
            and kind in ("task_never_started", "task_still_running")
            and isinstance(value, str)
        ):
            # A terminal task report can give its address as text.
            continue
        _placed(checks.get(key, default), _recorded_event_value(value), (key,))


def _pool_amounts(readings: Sequence[Object], path: PathKey) -> None:
    seen: set[tuple[frozenset[str], str, str]] = set()
    for i, reading in enumerate(readings):
        edge = reading["edge"]
        if "sources" not in edge:
            continue
        key = frozenset(cast(list[str], edge["sources"])), edge["source"], edge["tail"]
        if key in seen:
            raise Invalid((*path, i, "edge"), "duplicate pool entrance")
        seen.add(key)


def _pool_row(row: Object, path: PathKey) -> None:
    def bind(amounts: object, at: PathKey) -> None:
        if not isinstance(amounts, list):
            return
        readings = cast(list[Object], amounts)
        for i, reading in enumerate(readings):
            edge = reading["edge"]
            if "sources" in edge:
                with answer_field((*at, i, "edge")):
                    check_pool_ends(edge["sources"], edge["tail"], row["sources"], row["destinations"])
                    pool = row["pool"]
                    check_owning_pool(edge["sources"], None if pool is None else pool["sources"])

    for field in ("edge_flows", "edge_reservations"):
        if field in row:
            bind(row[field].get("pool_ingress"), (*path, field, "pool_ingress"))
    for field in ("edge_drops", "call_edge_drops"):
        readings = row["result"].get(field)
        at = (*path, "result", field)
        if isinstance(readings, list):
            _pool_amounts(cast(list[Object], readings), at)
        bind(cast(object, readings), at)


def _path_costs(row: Object, path: PathKey) -> None:
    """Delivered units by path cost: ascending distinct costs, nonempty bins, the row's delivery in all."""
    _path_cost_bins(row["cost_distribution"]["bins"], row["result"]["delivered_units"], path)


def _path_cost_bins(bins: list[Object], delivered: int, path: PathKey) -> None:
    for i, entry in enumerate(bins):
        if i and entry["cost"] <= bins[i - 1]["cost"]:
            raise Invalid((*path, i, "cost"), "path costs must be distinct and ascending")
        if entry["delivered_units"] == 0:
            raise Invalid((*path, i, "delivered_units"), "a path cost bin must deliver units")
    if sum(entry["delivered_units"] for entry in bins) != delivered:
        raise Invalid(path, "path cost bins must add up to the row's delivered units")


class _Members(dict[str, object]):
    """A JSON object as read, with the first member name it repeats."""

    repeated: str | None = None


def _pairs(pairs: list[tuple[str, object]]) -> _Members:
    result = _Members()
    for key, value in pairs:
        if key in result and result.repeated is None:
            result.repeated = key
        result[key] = value
    return result


def _plain(value: object, path: PathKey = ()) -> object:
    """Copy JSON data. `path` is where the value stands."""
    return _placed(_copy, value, path)


def copy_scalar_column(value: Sequence[object]) -> list[object] | None:
    """Detach a plain list or tuple of immutable JSON values."""
    kind = type(value)
    if kind is not list and kind is not tuple:
        return None
    detached = list(value)
    return detached if _COLUMN_SCALARS.issuperset(map(type, detached)) else None


def _copy(value: object) -> object:
    if value is None or type(value) in _SCALARS:
        return value
    if isinstance(value, Mapping):
        if isinstance(value, _Members) and value.repeated is not None:
            raise Invalid((value.repeated,), f"duplicate JSON member {value.repeated!r}")
        result: Object = {}
        for key, item in cast(Mapping[object, object], value).items():
            if not isinstance(key, str):
                raise Invalid((), "object keys must be strings")
            try:
                result[key] = item if type(item) in _SCALARS else _copy(item)
            except Invalid as error:
                error.enter(key)
                raise
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        sequence = cast(Sequence[object], value)
        if (column := copy_scalar_column(sequence)) is not None:
            return column
        items: list[object] = []
        try:
            for item in sequence:
                items.append(item if type(item) in _SCALARS else _copy(item))
        except Invalid as error:
            error.enter(len(items))
            raise
        return items
    raise Invalid((), "expected JSON data without floating-point values")


def _freeze(value: object) -> object:
    if isinstance(value, list):
        return tuple(_freeze(item) for item in cast(list[object], value))
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in cast(Object, value).items()))
    return value


def _violation(witness: Object, path: PathKey) -> object:
    value = _exact_or_bounds(witness["value"])
    least, most = value if isinstance(value, tuple) else (value, value)
    if isinstance(value, tuple) and not least < most:
        raise Invalid(
            (*path, "value"), "the bounds of a value need ascending order; write an exact value as one"
        )
    if not 0 <= amount(witness["limit"]) < least:
        raise Invalid((*path, "value"), "a violation needs a value above its nonnegative limit")
    return (
        _freeze(witness["state"]),
        witness["study"],
        witness["case"],
        witness["bound"],
        witness.get("key"),
    )


def _reason(reason: object, path: PathKey, since: object = None) -> None:
    """Check a reason. `since` is the instant of the event that gives it, None for a reason to stop."""
    if not isinstance(reason, dict):
        return
    record = cast(Object, reason)
    if record.get("kind") == "order":
        stated, other = ("instant", "at") if since is None else ("at", "instant")
        if stated not in record or other in record:
            raise Invalid(
                (*path, stated),
                "a stop records the `instant` of a disputed order, and a wait records it as `at`",
            )
    if since is not None:
        forecasts = [((*path, "at"), record["at"])] if "at" in record else []
        forecasts += [
            ((*path, "checks", i, "at"), check["at"]) for i, check in enumerate(record.get("checks", ()))
        ]
        for at, instant in forecasts:
            if amount(instant) < amount(cast(int | str, since)):
                raise Invalid(at, "a forecast cannot precede the event that records it")
    if record.get("kind") != "gate":
        return
    questions: set[str] = set()
    for i, check in enumerate(record["checks"]):
        at = (*path, "checks", i)
        question = check["question"]
        if question in questions:
            raise Invalid((*at, "question"), "duplicate gate question")
        questions.add(question)
        _gate_check(check, at)


def _gate_check(record: Object, path: PathKey) -> None:
    if "violations" in record:
        seen_breaks: set[object] = set()
        for i, entry in enumerate(record["violations"]):
            at = (*path, "violations", i)
            key = _violation(entry, at)
            if entry["bound"] == "max_delay":
                with answer_field(at):
                    within, _, offered = delay_counts(entry["within"], entry["delivered"], entry["offered"])
                if _exact_or_bounds(entry["value"]) != late_share(within, offered):
                    raise Invalid((*at, "value"), "violation contradicts the gate delay counts")
            if key in seen_breaks:
                raise Invalid(at, "duplicate gate violation")
            seen_breaks.add(key)
        return
    places: set[object] = set()
    for i, place in enumerate(record.get("places", ())):
        if (key := tuple(cast(Sequence[object], place))) in places:
            raise Invalid((*path, "places", i), "duplicate refusal place")
        places.add(key)
    seen: set[object] = set()
    for i, case in enumerate(record.get("cases", ())):
        at = (*path, "cases", i)
        key = _freeze(case["state"]), case["study"], case["case"]
        if key in seen:
            raise Invalid(at, "duplicate refused gate case")
        seen.add(key)


def check_gate_entry(value: object) -> None:
    """Check one produced callback entry before returning it to the caller."""
    path = ("gate",)
    data = cast(Object, _plain(value, path))
    # The scheduler adds the instant of the state it asked about.
    _placed(_definition("GateCheck"), {"at": 0, **data}, path)
    _gate_check(data, path)


def check_time_reason(value: object, path: PathKey = ("reason",)) -> None:
    """Check a produced gate diagnostic before returning it to a simulator."""
    data = _plain(value, path)
    _placed(_by_kind("TimeReason"), data, path)
    _reason(data, path)


def read_time_study(runs: object, records: object, here: PathKey) -> Results:
    """Read shared time invariants, placing diagnostics under the public study fields."""
    with _study_site(here):
        return build_results({"time_runs": runs, "results": records})


@contextmanager
def _study_site(here: PathKey) -> Generator[None]:
    try:
        yield
    except Refused as error:
        if isinstance(issue := error.__cause__, Invalid):
            (place,) = error.refusals[0].places
            run = cast(Index, place.key_path[1]).position
            raise Invalid((*here, "runs", run, *issue.path), issue.message) from error
        root = _answer_place(here)

        def place_in_study(place: Place) -> Place:
            path = place.key_path
            if not path:
                return root
            field = {"time_runs": "runs", "results": "records"}.get(str(path[0]), path[0])
            return replace(root, key_path=(*root.key_path, field, *path[1:]))

        raise Refused(
            tuple(
                replace(issue, places=tuple(map(place_in_study, issue.places)) or (root,))
                for issue in error.refusals
            )
        ) from error


def _case_weight(case: Object, context: Object, run: PathKey, drawn: bool) -> Fraction:
    """Read a run's exact chance or draw count, which follows from the run's coordinates."""
    here = (*run, "case")
    if ("count" in case) != drawn:
        raise Invalid(here, "do not mix exact case chances and draw counts")
    weight = Fraction(case["count"]) if drawn else amount(case["chance"])
    if not drawn and not 0 <= weight <= 1:
        raise Invalid((*here, "chance"), "case chance must be in [0, 1]")
    if context.get("control") and weight:
        raise Invalid(here, "an undrawn control must have zero weight")
    if "occurrence" in context:
        if not drawn:
            raise Invalid((*run, "context", "occurrence"), "an occurrence belongs to a drawn study")
        if weight != 1:
            raise Invalid((*here, "count"), "a drawn occurrence counts once")
    return weight


def _load_roster(roster: Object, here: PathKey) -> None:
    """Check that a scope's directions are distinct and in address order."""
    seen: set[tuple[str, str, str]] = set()
    previous = None
    for i, direction in enumerate(roster["directions"]):
        key = direction["link"], direction["from"], direction["to"]
        if key in seen:
            raise Invalid((*here, "directions", i), "duplicate load direction")
        seen.add(key)
        order = tuple(map(address_order, key))
        if previous is not None and order < previous:
            raise Invalid((*here, "directions", i), "load directions must be in address order")
        previous = order


def _exact(value: int | str) -> int | Fraction:
    # Integers are most of a series, and much cheaper to compare than fractions.
    return value if isinstance(value, int) else amount(value)


def _direction_order(direction: Object, keys: Iterable[str]) -> tuple[AddressOrder, ...]:
    """The place of a direction in address order, by those of its names that are among `keys`."""
    return tuple(address_order(direction[key]) for key in ("link", "from", "to") if key in keys)


def check_fullest_loads(
    rows: list[Object], series: Object, roster: Object, here: PathKey, *, whole: bool = False
) -> None:
    """Refuse a fullest direction that the run's load series contradict.

    They can leave out some links, and then other directions can be as full. A `whole` roster has them all.
    """
    starts = [_exact(row["interval"][0]) for row in rows]
    ends = [_exact(row["interval"][1]) for row in rows]
    stated = [(_exact(row["load"]), _exact(row["capacity"])) if "load" in row else None for row in rows]
    # How the number of other directions with the share of a row changes, the first of them, and the rows
    # whose own direction has a series.
    changes: list[dict[int | Fraction, int]] = [{start: 0} for start in starts]
    first: dict[int, Object] = {}
    named: set[int] = set()
    for wire, direction in zip(roster["directions"], series["directions"], strict=True):
        for start, end, value, capacity in (map(_exact, reading) for reading in direction["intervals"]):
            if not capacity:
                continue
            for i in range(bisect_right(starts, start) - 1, bisect_left(starts, end)):
                known = stated[i]
                if known is None:
                    raise Invalid((*here, i), "an interval with capacity needs its fullest direction")
                ahead = value * known[1] - known[0] * capacity
                if ahead > 0:
                    raise Invalid((*here, i), "the load series have a fuller direction")
                if all(wire[key] == name for key, name in rows[i]["direction"].items()):
                    if (value, capacity) != known:
                        raise Invalid((*here, i), "the load series give this direction another load")
                    named.add(i)
                elif not ahead:
                    first.setdefault(i, wire)
                    row = changes[i]
                    since = max(start, starts[i])
                    row[since] = row.get(since, 0) + 1
                    if end < ends[i]:
                        row[end] = row.get(end, 0) - 1
    for i, row in enumerate(changes):
        if stated[i] is None:
            continue
        direction: Object = rows[i]["direction"]
        if i in first and _direction_order(first[i], direction) < _direction_order(direction, direction):
            raise Invalid((*here, i, "direction"), "the first direction with this share stands for all")
        # Others can take turns within a row, so they are counted at each time.
        counts = [*accumulate(step for _, step in sorted(row.items()))]
        ties = rows[i]["ties"]
        if max(counts) > ties:
            raise Invalid((*here, i, "ties"), "the load series have more directions with this share")
        if whole and (i not in named or min(counts) < ties):
            raise Invalid((*here, i, "ties"), "the load series have fewer directions with this share")


def _load_series(
    series: Object, roster: Object, covered: list[int | str], q: int | Fraction, here: PathKey
) -> None:
    """Check one run's series against the study's roster, the run's coverage and the answer's quantum."""
    if series["scope"] != roster["scope"]:
        raise Invalid((*here, "scope"), "load scope differs from the study's")
    directions: list[Object] = series["directions"]
    if len(directions) != len(roster["directions"]):
        raise Invalid((*here, "directions"), "loads need one entry for each direction of the study's scope")
    first, last = map(_exact, covered)
    for i, direction in enumerate(directions):
        reached, previous = first, None
        for j, row in enumerate(direction["intervals"]):
            start, end, value, capacity = map(_exact, row)
            wrong = None
            if start != reached or end <= start:
                wrong = "load intervals must follow one another without a gap, each of positive length"
            elif value > capacity:
                wrong = "a load must not exceed its capacity"
            elif value % q or capacity % q:
                wrong = "loads and capacities must be multiples of the answer's quantum"
            elif previous == (value, capacity):
                wrong = "neighbouring load intervals with equal amounts must be merged"
            if wrong is not None:
                raise Invalid((*here, "directions", i, "intervals", j), wrong)
            reached, previous = end, (value, capacity)
        if reached != last:
            raise Invalid((*here, "directions", i, "intervals"), "load intervals must cover the run exactly")
    reached = None
    loops: list[tuple[int | Fraction, int | Fraction]] = []
    for i, (start, end) in enumerate(map(_exact, period) for period in series["loop_intervals"]):
        if start < first or end <= start or end > last or (reached is not None and start <= reached):
            raise Invalid(
                (*here, "loop_intervals", i),
                "loop intervals must be ordered, nonempty, merged and inside the run's coverage",
            )
        reached = end
        loops.append((start, end))

    if series["loss"] is not None:
        _load_losses(series["loss"], directions, loops, first, last, q, (*here, "loss"))


def _load_losses(
    rows: list[Object],
    directions: list[Object],
    loops: list[tuple[int | Fraction, int | Fraction]],
    first: int | Fraction,
    last: int | Fraction,
    q: int | Fraction,
    here: PathKey,
) -> None:
    previous: tuple[int, int | AddressOrder, str, int] | None = None
    bounds: dict[tuple[str, int], dict[int | Fraction, int | Fraction]] = {}
    paths: dict[tuple[str, int], PathKey] = {}
    loop_starts = [start for start, _ in loops]
    for i, row in enumerate(rows):
        at = (*here, i)
        locations = [(order, key) for order, key in enumerate(("out", "in", "at")) if key in row]
        if len(locations) != 1:
            raise Invalid(at, "write exactly one of out, in or at")
        ((order, side),) = locations
        place, cause = row[side], row["cause"]
        if side != "at" and place >= len(directions):
            raise Invalid((*at, side), "loss names no direction in this scope")
        if (
            cause in {"capacity", "down"}
            and side != "out"
            or cause in {"hard_drain", "no_route"}
            and side == "out"
            or cause == "loop"
            and side != "in"
        ):
            raise Invalid((*at, side), f"{cause} loss cannot occur at {side}")
        key = (order, address_order(place) if side == "at" else place, cause, row["priority"])
        if previous is not None and key <= previous:
            raise Invalid(at, "loss rows must be unique and in location, cause and priority order")
        previous = key
        reached, last_value = first, None
        changes = None
        if side != "at":
            kind = "in" if side == "in" else cause if cause == "capacity" else "blocked"
            bound = (kind, place)
            changes = bounds.setdefault(bound, defaultdict(int))
            paths.setdefault(bound, (*at, "intervals"))
        for j, interval in enumerate(row["intervals"]):
            start, end, value = map(_exact, interval)
            point = (*at, "intervals", j)
            if start < reached or end <= start or end > last:
                raise Invalid(point, "loss intervals must be ordered, nonempty and inside the run coverage")
            if start == reached and value == last_value:
                raise Invalid(point, "neighbouring loss intervals with equal rates must be merged")
            if value % q:
                raise Invalid((*point, 2), "loss rates must be multiples of the answer's quantum")
            if cause == "loop":
                mark = bisect_right(loop_starts, start) - 1
                if mark < 0 or end > loops[mark][1]:
                    raise Invalid(point, "loop loss must be inside a loop interval")
            reached, last_value = end, value
            if changes is not None:
                changes[start] += value
                changes[end] -= value

    for bound, changes in bounds.items():
        kind, direction = bound
        events = iter(sorted(changes.items()))
        instant, delta = next(events)
        rate = 0
        for start, end, carried, capacity in (map(_exact, row) for row in directions[direction]["intervals"]):
            while instant <= start:
                rate += delta
                instant, delta = next(events, (last, 0))
            while True:
                if kind == "in" and rate > carried:
                    raise Invalid(paths[bound], f"input loss exceeds the load of direction {direction}")
                if kind == "capacity" and rate and carried != capacity:
                    raise Invalid(paths[bound], f"capacity loss requires full direction {direction}")
                if kind == "blocked" and rate and carried:
                    raise Invalid(
                        paths[bound], f"down or drop loss requires zero load on direction {direction}"
                    )
                if instant >= end:
                    break
                rate += delta
                instant, delta = next(events, (last, 0))


# The events after which a target can want another value than before.
_MOVES = frozenset(
    {"campaign_stage", "campaign_closed", "campaign_displaced", "campaign_restored", "campaign_well"}
)


class _Campaigns:
    """The campaigns and fields of a time answer, as its result states them."""

    def __init__(self, result: Object, here: PathKey) -> None:
        self.rows: list[Object] = result.get("campaigns", [])
        self.fields: dict[str, list[tuple[Object, list[object]]]] = {}
        self.uses = {row["campaign"]: set(cast(list[str], row["plans"])) for row in self.rows}
        self.plans = {plan for plans in self.uses.values() for plan in plans}
        if len({row["campaign"] for row in self.rows}) != len(self.rows):
            raise Invalid((*here, "campaigns"), "duplicate campaign")
        for i, row in enumerate(cast(list[Object], result.get("fields", []))):
            at = (*here, "fields", i)
            if row["field"] in self.fields:
                raise Invalid((*at, "field"), "duplicate field")
            groups = [
                (
                    {key: value for key, value in group.items() if key != "targets"},
                    [_freeze(target) for target in group["targets"]],
                )
                for group in row["initial"]
            ]
            targets = [target for _, group in groups for target in group]
            if len(set(targets)) != len(targets) or len({form_key(form) for form, _ in groups}) != len(
                groups
            ):
                raise Invalid((*at, "initial"), "each target has one initial value, and each value one row")
            if row["field"] == "capacity":
                for j, (form, group) in enumerate(groups):
                    self._capacity(form, (*at, "initial", j))
                    if any(cast(tuple[str, str], target)[0] != "links" for target in group):
                        raise Invalid((*at, "initial", j, "targets"), "only links have a capacity")
            self.fields[row["field"]] = groups
        # The values that each target can get: its own at zero, and what campaigns set.
        self.initial = {
            name: {target: form_key(form) for form, targets in groups for target in targets}
            for name, groups in self.fields.items()
        }
        self.sets: dict[str, set[object]] = {name: set() for name in self.fields}
        for i, row in enumerate(self.rows):
            for name, form in cast(dict[str, Object], row["set"]).items():
                if name not in self.sets:
                    raise Invalid((*here, "campaigns", i, "set", name), "the result states no such field")
                if "absent" in form:
                    raise Invalid((*here, "campaigns", i, "set", name), "a campaign gives a value")
                if name == "capacity":
                    self._capacity(form, (*here, "campaigns", i, "set", name))
                self.sets[name].add(form_key(form))
        self.targets = {target for groups in self.fields.values() for _, group in groups for target in group}
        for i, row in enumerate(self.rows):
            if row["targets"] > len(self.targets):
                raise Invalid((*here, "campaigns", i, "targets"), "the fields name fewer targets")
        if len(self.targets) > sum(row["targets"] for row in self.rows):
            raise Invalid((*here, "fields"), "the fields name more targets than the campaigns have")

    @staticmethod
    def _capacity(form: Object, at: PathKey) -> None:
        value = form.get("value", form.get("number"))
        number = type(value) is int if "value" in form else "number" in form
        if not number or amount(cast(int | str, value)) <= 0:
            raise Invalid(at, "a capacity is a number above zero")

    def check(
        self, run: Object, histories: Mapping[object, list[Object]], end: Fraction, at: PathKey
    ) -> None:
        """Check the campaigns and values of a run against its events."""
        self._events(run["events"], (*at, "events"))
        if not self.rows:
            return
        with answer_field((*at, "campaigns")):
            derived = [
                campaign_course(
                    row["campaign"],
                    amount(row["start"]),
                    row["stages"],
                    row["targets"],
                    histories.get(("campaign", row["campaign"]), ()),
                    end,
                )
                for row in self.rows
            ]
        if _exact_rows(run["campaigns"]) != _exact_rows(derived):
            raise Invalid((*at, "campaigns"), "the campaigns disagree with the run's events")
        with answer_field((*at, "values")):
            values = field_values(self.fields, self._works(histories, end), end)
        if _exact_rows(run["values"]) != _exact_rows(values):
            raise Invalid((*at, "values"), "the values disagree with the initial ones and the run's events")

    def _events(self, events: list[Object], at: PathKey) -> None:
        """Check that events name what the result states, and that campaigns explain waits and their ends."""
        sick: set[str] = set()
        worked: dict[str, set[object]] = {plan: set() for plan in sorted(self.plans)}
        # What happened at the present instant that can leave a waiting target without need for its work.
        now: Fraction | None = None
        moved = False
        freed: dict[object, set[str]] = {}
        returned: set[tuple[str, object]] = set()
        for j, event in enumerate(events):
            if (instant := amount(event["instant"])) != now:
                now, moved, freed = instant, False, {}
                returned.clear()
            if (task := event["element"].get("task")) is not None:
                plan, target, kind = task[0], _freeze(task[1:]), event["kind"]
                if isinstance(event.get("cause"), str) and event["cause"] != plan:
                    raise Invalid((*at, j, "cause"), "the cause of a task's event is its plan")
                if plan in self.plans:
                    if (
                        kind == "task_start"
                        and "set" in event
                        and (
                            not event["set"]
                            or any(plan not in self.uses.get(name, ()) for name in event["campaigns"])
                        )
                    ):
                        raise Invalid(
                            (*at, j, "campaigns"), "campaign work starts for campaigns that use its plan"
                        )
                    if target not in self.targets:
                        raise Invalid((*at, j, "element"), "no campaign of the result has this target")
                    worked[plan].add(target)
                    for name, form in cast(dict[str, Object], event.get("set", {})).items():
                        own = self.initial.get(name, {})
                        if target in own and form_key(form) not in {own[target], *self.sets[name]}:
                            raise Invalid(
                                (*at, j, "set", name),
                                "no campaign gives this value, and the target did not have it at zero",
                            )
                elif "set" in event or kind in ("task_interrupt", "task_withdrawn"):
                    raise Invalid((*at, j), "only the work of a campaign sets values or is interrupted")
                if kind in ("task_end", "task_interrupt", "task_return"):
                    freed.setdefault(target, set()).add(plan)
                    if kind == "task_return":
                        returned.add((plan, target))
                elif (
                    kind == "task_withdrawn"
                    and not moved
                    and (plan, target) not in returned
                    and not freed.get(target, set()) - {plan}
                ):
                    raise Invalid(
                        (*at, j),
                        "a target leaves the queue when a campaign changes, other work on it ends or its own "
                        "is returned, and the event of that comes first at the same instant",
                    )
            moved |= event["kind"] in _MOVES
            name = event["element"].get("campaign")
            if name is not None:
                if name not in self.uses:
                    raise Invalid((*at, j), "the event names a campaign that the result does not state")
                if any(_freeze(target) not in self.targets for target in event.get("targets", ())):
                    raise Invalid((*at, j, "targets"), "no campaign of the result has this target")
                if event["kind"] == "campaign_sick":
                    sick.add(name)
                elif event["kind"] in ("campaign_well", "campaign_closed"):
                    sick.discard(name)
                continue
            reason = event.get("reason")
            if not isinstance(reason, dict) or cast(Object, reason).get("kind") != "campaign":
                continue
            holder = cast(Object, reason)["campaign"]
            if holder not in sick or event["element"]["task"][0] not in self.uses[holder]:
                raise Invalid(
                    (*at, j, "reason"), "only a campaign that is sick and uses the plan can hold the job"
                )
        for plan, targets in worked.items():
            if len(targets) > sum(row["targets"] for row in self.rows if plan in self.uses[row["campaign"]]):
                raise Invalid(at, f"plan {plan!r} works on more targets than its campaigns have")

    def _works(
        self, histories: Mapping[object, list[Object]], end: Fraction
    ) -> Iterator[tuple[object, CampaignWork]]:
        for key, history in histories.items():
            name, identity = cast(tuple[str, tuple[object, ...]], key)
            if name == "task" and identity[0] in self.plans:
                yield identity[1:], campaign_work(history, end)


def any_order(value: object) -> object:
    """Rows to compare, with the counts of a field's values in one order."""
    if isinstance(value, list):
        return list(map(any_order, cast(list[object], value)))
    if isinstance(value, dict):
        return {
            key: sorted(map(form_key, cast(list[object], item)))
            if key == "counts" and isinstance(item, list)
            else any_order(item)
            for key, item in cast(Object, value).items()
        }
    return value


def _exact_rows(value: object, key: str = "") -> object:
    """Compare rows by exact amounts, and the counts of a field's values in any order."""
    if key == "counts":
        return sorted(map(form_key, cast(list[object], value)))
    if isinstance(value, list):
        return [_exact_rows(item, key) for item in cast(list[object], value)]
    if isinstance(value, dict):
        return {name: _exact_rows(item, name) for name, item in cast(Object, value).items()}
    if (
        key in {"start", "stop", "finished", "end", "most_time", "sick", "affected", "displaced"}
        and value is not None
    ):
        return value if isinstance(value, Fraction) else amount(cast(int | str, value))
    return value


def _check_capture_states(case: Object, run: Object, records: Object, here: PathKey) -> None:
    """Follow effective failure changes through each recorded capture offset."""
    captures = [(i, row) for i, row in enumerate(run.get("tables_at", ())) if row["status"] == "recorded"]
    if not captures:
        return
    down, drop, circuits = case["down"], case["drop"], case["circuits"]
    events = iter(event for event in run["events"] if "change" in event)
    event = next(events, None)
    for i, capture in sorted(captures, key=lambda item: amount(item[1]["instant"])):
        instant = amount(capture["instant"])
        while event is not None and amount(event["instant"]) <= instant:
            change = event["change"]
            down = change.get("down", down)
            drop = change.get("drop", drop)
            circuits = change.get("circuits", circuits)
            event = next(events, None)
        snapshot = records[capture["table"]].get("case", {})
        expected_nodes = set(down["nodes"])
        expected_links = {_freeze(link) for link in (*down["links"], *down["edges"])}
        nodes: set[str] = set()
        links: set[object] = set()
        for target in snapshot.get("down", ()):
            if isinstance(target, str):
                if target in expected_nodes:
                    nodes.add(target)
                else:
                    links.add(_freeze({"link": target}))
            elif "nodes" in target:
                nodes.add(target["nodes"])
            else:
                links.add(
                    _freeze({"link": target["links"], **{k: v for k, v in target.items() if k != "links"}})
                )
        lost_circuits = {(_freeze(row["link"]), row["carrier"], row["down"]) for row in circuits}
        recorded = {
            (_freeze({"link": row["link"]} if isinstance(row["link"], str) else row["link"]), carrier, count)
            for row in snapshot.get("circuits", ())
            for carrier, count in row["carriers"].items()
        }
        if (
            nodes != expected_nodes
            or links != expected_links
            or recorded != lost_circuits
            or any(drop.values())
        ):
            raise Invalid(
                (*here, "tables_at", i, "table"), "capture failures differ from the run at this offset"
            )


def _time(
    study: Object,
    answer: Object,
    digest: str,
    here: PathKey,
    metadata: dict[str, object],
    campaigns: _Campaigns,
    *,
    attached: bool,
    captures_bound: bool,
    request: Request | None,
    planned: RequestStudy | None,
) -> tuple[str, object, object]:
    drawn_scales = {scale["address"] for scale in answer["result"].get("drawn_scales", ())}
    records: Object = study["records"]
    scopes: list[Object] | None = study.get("scopes")
    if metadata.setdefault("scopes", scopes is not None) != (scopes is not None):
        raise Invalid((*here, "scopes"), "all studies of a question have load series, or none has")
    for i, roster in enumerate(scopes or ()):
        _load_roster(roster, (*here, "scopes", i))
    quantum = _exact(answer["q"])
    runs: list[Object] = []
    used: set[str] = set()
    context_keys: set[tuple[str, object, object]] = set()
    initial: dict[int, object] = {}
    weights: list[Fraction] = []
    for i, original in enumerate(study["runs"]):
        at = (*here, "runs", i)
        row: Object = {**original}
        context: Object = row["context"]
        meta: Object = row["run"]
        for field in ("horizon", "quiet_time", "rate_unit", "time_unit", "precision"):
            if metadata.setdefault(field, meta[field]) != meta[field]:
                raise Invalid((*at, "run", field), "runs of a question must share their metadata")
        if metadata.setdefault("controller", meta.get("controller")) != meta.get("controller"):
            raise Invalid((*at, "run", "controller"), "runs of a question must share their metadata")
        if ("loads" in row) != (scopes is not None):
            raise Invalid((*at, "loads"), "a run has load series exactly when its study has their scopes")
        for j, (series, roster) in enumerate(zip(row.pop("loads", ()), scopes or (), strict=True)):
            _load_series(series, roster, meta["covered"], quantum, (*at, "loads", j))
        case: Object = row.pop("case")
        _run_factors(row.pop("demand_factors", {}), drawn_scales, context, at)
        weights.append(_case_weight(case, context, at, "count" in study["runs"][0]["case"]))
        source = _freeze({key: value for key, value in case.items() if key not in ("chance", "count")})
        if initial.setdefault(context["case"], source) != source:
            raise Invalid((*at, "case"), "occurrences of one case must share its causes and consequences")
        if context["model"]["digest"] != digest or context["question"] != answer["question"]:
            raise Invalid((*at, "context"), "run belongs to a different question or view")
        model_key = context["model"]["document_digest"], context.get("study"), _freeze(context.get("task"))
        context_keys.add(model_key)
        if meta["rate_unit"] != answer["rate_unit"]:
            raise Invalid((*at, "run", "rate_unit"), "run rate unit differs from answer")
        convergence: Object = {**row["convergence"]}
        for field in ("run", "convergence"):
            _reason(row[field].get("reason"), (*at, field, "reason"))
        if meta["status"] == "gate_refused":
            stopped = cast(Object, meta["reason"]) if isinstance(meta.get("reason"), dict) else {}
            if stopped.get("kind") != "gate" or not any(
                check.get("kind") == "gate_refused" for check in stopped["checks"]
            ):
                raise Invalid((*at, "run", "reason"), "a refused gate needs an identified refused question")
        if meta["status"] == "disputed":
            stopped = cast(Object, meta["reason"]) if isinstance(meta.get("reason"), dict) else {}
            if stopped.get("kind") != "order" or amount(stopped["instant"]) != amount(meta["covered"][1]):
                raise Invalid(
                    (*at, "run", "reason"),
                    "a disputed run needs the order that stopped it at the end of coverage",
                )
        for j, event in enumerate(row["events"]):
            point = (*at, "events", j, "reason")
            reason = cast(object, event.get("reason"))
            if event["kind"] in {"task_wait", "task_return", "health_wait"} and not isinstance(reason, dict):
                raise Invalid(point, "a wait or a return needs its typed reason")
            if event["kind"] == "health_wait" and cast(Object, reason)["kind"] != "limits":
                raise Invalid(point, "a health policy waits only for limits")
            _reason(cast(object, reason), point, event["instant"])
        if "tasks" in row:
            # A result row leaves out the end of an unfinished plan.
            row["tasks"] = [{k: v for k, v in entry.items() if v is not None} for entry in row["tasks"]]
        if "campaigns" in row:
            row["campaigns"] = [
                {k: v for k, v in entry.items() if v is not None} for entry in row["campaigns"]
            ]
        if convergence["stable_from"] is None:
            if "reason" not in convergence:
                raise Invalid((*at, "convergence", "reason"), "unestablished convergence needs a reason")
            del convergence["stable_from"]
        row["convergence"] = convergence
        if "tables_at" in row:
            captures: list[Object] = []
            for j, capture in enumerate(row["tables_at"]):
                point = (*at, "tables_at", j)
                inside = amount(capture["instant"]) < amount(meta["covered"][1])
                tag = capture["status"]
                body = {key: value for key, value in capture.items() if key != "status"}
                _reason(body.get("reason"), (*point, "reason"))
                if tag == "recorded":
                    name: str = capture["table"]
                    if not inside or name not in records:
                        raise Invalid(point, "recorded capture needs an in-coverage snapshot from this study")
                    if amount(records[name]["offers"]["q"]) != amount(answer["q"]):
                        raise Invalid(point, "capture quantum differs from answer")
                    used.add(name)
                elif inside != (tag == "not_replayable"):
                    raise Invalid(point, "capture status disagrees with coverage")
                captures.append(body)
            row["tables_at"] = captures
        # Attachment already checked these same delivery, loss and downtime
        # tables together. Keep the delivery rows in the projected document.
        if attached:
            row.pop("delivery", None)
        runs.append(row)
    if len(context_keys) != 1:
        raise Invalid((*here, "runs"), "a time study needs runs of one model, study and task")
    if used != records.keys():
        raise Invalid((*here, "records"), "snapshot records must be referenced by this study")
    if captures_bound:
        with _study_site(here):
            checked_runs = read_time_rows(runs, records, "<results#1>")
    else:
        checked_runs = read_time_study(runs, records, here).time_runs
    for i, original in enumerate(study["runs"]):
        _check_capture_states(original["case"], original, records, (*here, "runs", i))
        if "fullest" in original:
            for series, roster in zip(original.get("loads", ()), scopes or (), strict=True):
                check_fullest_loads(original["fullest"], series, roster, (*here, "runs", i, "fullest"))
    if request is not None and planned is not None:
        if len(checked_runs) != len(planned.time_runs):
            raise Invalid((*here, "runs"), f"the question asks for {len(planned.time_runs)} runs")
        from ._answers import check_written_runs
        from ._placement import check_time_request_runs

        check_time_request_runs(request, planned, checked_runs, Fraction(quantum), here, records)
        check_written_runs(request, planned, checked_runs, study, here)
    drawn = "count" in study["runs"][0]["case"]
    if ("seed" in study) != drawn:
        raise Invalid(
            (*here, "seed"), "a drawn time study states its seed and iterations; an exact one, neither"
        )
    if drawn and sum(weights) != study["iterations"]:
        raise Invalid((*here, "iterations"), "iterations differ from the runs' draw counts")
    if not drawn and sum(weights) != 1:
        raise Invalid((*here, "runs"), "exact run probabilities must total one")
    contexts = [row["context"] for row in runs]
    _outcomes(study, campaigns, here)
    _finish(study, answer["result"].get("finish_by"), weights, here)
    if any("occurrence" in ctx for ctx in contexts):
        if not contexts[0].get("control") or contexts[0]["case"] != 0:
            raise Invalid((*here, "runs", 0), "the undrawn control must precede the occurrences")
        if [ctx.get("occurrence") for ctx in contexts[1:]] != list(range(len(contexts) - 1)):
            raise Invalid((*here, "runs"), "occurrences must be in draw order")
    elif [ctx["case"] for ctx in contexts] != list(range(len(contexts))):
        raise Invalid((*here, "runs"), "runs must be in case order")
    return next(iter(context_keys))


def _check_case_failures(run: Object, here: PathKey) -> None:
    """Check that failures of the case begin with the run and last, and that a control has no random one."""
    causes = {_freeze([cause["failure"], cause["element"]]) for cause in run["case"]["causes"]}
    for j, event in enumerate(run["events"]):
        if event["kind"] not in ("failed", "repaired"):
            continue
        if event["cause"]["kind"] == "process" and run["context"].get("control"):
            raise Invalid((*here, j, "cause"), "no random process acts in the control run")
        if event["cause"]["kind"] != "case":
            continue
        if _freeze([event["cause"]["failure"], event["element"]]) not in causes:
            raise Invalid((*here, j, "cause"), "the case of this run has no such failure")
        if event["kind"] == "repaired" or amount(event["instant"]):
            raise Invalid((*here, j), "a failure of the case begins at 0 and is not repaired")


def _check_outages(run: Object, here: PathKey) -> None:
    """Check that outages keep to their intervals, and that notices come first and stay in the run."""
    horizon = amount(run["run"]["horizon"])
    begun: set[object] = set()
    for j, event in enumerate(run["events"]):
        at = (*here, j)
        instant = amount(event["instant"])
        if event["kind"] in ("outage_start", "outage_end"):
            cause = event["cause"]
            if event["element"] != cause["cause"]["element"]:
                raise Invalid((*at, "element"), "an outage event is about the element of its cause")
            if instant != amount(cause["interval"][event["kind"] == "outage_end"]):
                raise Invalid((*at, "instant"), "an outage starts and ends with its interval")
            if event["kind"] == "outage_start":
                begun.add((_freeze(cause["cause"]), instant))
        elif event["kind"] == "outage_notice":
            start = amount(event["start"])
            if event["element"] != event["cause"]["element"]:
                raise Invalid((*at, "element"), "a notice is about the element of its cause")
            if start >= horizon:
                raise Invalid((*at, "start"), "a notice names no outage at the horizon or later")
            if instant > start or (_freeze(event["cause"]), start) in begun:
                raise Invalid(at, "an outage's notice comes before its start")
            if "end" in event and amount(event["end"]) <= start:
                raise Invalid((*at, "end"), "an outage ends after its start")
            if "end" in event and amount(event["end"]) >= horizon:
                raise Invalid((*at, "end"), "a notice names no repair at the horizon or later")


def _outcomes(study: Object, campaigns: _Campaigns, here: PathKey) -> None:
    """Check what automation and work did against the events of each run. No run leaves out a plan."""
    rosters: dict[str, object] = {}
    kept = {field for field in ("health", "tasks") for run in study["runs"] if field in run}
    if campaigns.rows:
        kept.add("tasks")
    for i, run in enumerate(study["runs"]):
        at = (*here, "runs", i)
        if run["run"]["status"] == "incomplete_baseline":
            continue
        for field in sorted(kept):
            rows: list[Object] = run.get(field, [])
            roster = [
                row["group"]
                if field == "health"
                # The work of campaigns depends on the run.
                else (row["plan"], row["done"] + row["not_started"] + row["not_finished"])
                if row["plan"] not in campaigns.plans
                else row["plan"]
                for row in rows
            ]
            if rosters.setdefault(field, roster) != roster:
                raise Invalid((*at, field), "the measured runs of a study keep the same groups and plans")
        _check_outages(run, (*at, "events"))
        _check_case_failures(run, (*at, "events"))
        end = amount(run["run"]["covered"][1])
        histories: dict[object, list[Object]] = {}
        alone = run["context"].get("task")
        for j, event in enumerate(run["events"]):
            element: Object = event["element"]
            if alone is not None and "task" in element and element["task"] != alone:
                raise Invalid(
                    (*at, "events", j, "element", "task"), "the task does not match the study's task"
                )
            for name in ("group", "task", "campaign"):
                if name in element:
                    key = name, _freeze(element[name])
                    histories.setdefault(key, []).append({**event, "instant": amount(event["instant"])})
        if "health" in kept:
            _health_rows(run["health"], histories, end, (*at, "health"))
        if "tasks" in kept:
            _task_rows(run.get("tasks", []), histories, end, (*at, "tasks"), campaigns.plans)
        if ("campaigns" in run) != bool(campaigns.rows):
            raise Invalid((*at, "campaigns"), "a run has campaigns exactly when its result states them")
        campaigns.check(run, histories, end, at)


def _health_rows(
    rows: list[Object], histories: Mapping[object, list[Object]], end: Fraction, at: PathKey
) -> None:
    keys = [("group", _freeze(row["group"])) for row in rows]
    if any(key not in keys for key in histories if cast(tuple[str, object], key)[0] == "group"):
        raise Invalid(at, "an event names a group without a row")
    for j, (row, key) in enumerate(zip(rows, keys, strict=True)):
        for field, derived in zip(("broken", "drained"), group_intervals(histories.get(key, ()), end)):
            stated = [[amount(start), amount(stop), *phase] for start, stop, *phase in row[field]]
            if stated != derived:
                raise Invalid((*at, j, field), "the intervals of a group disagree with the run's events")


def _task_rows(
    rows: list[Object],
    histories: Mapping[object, list[Object]],
    end: Fraction,
    at: PathKey,
    shared: set[str],
) -> None:
    """Check the totals of each plan against the course of each of its tasks. Campaigns use `shared` plans."""
    counts = {row["plan"]: {"done": 0, "not_started": 0, "not_finished": 0} for row in rows}
    if len(counts) != len(rows):
        raise Invalid(at, "duplicate plan")
    if not shared <= counts.keys():
        raise Invalid(at, "a plan of a campaign has no row")
    ends: dict[str, Fraction] = {}
    works: dict[str, list[CampaignWork]] = {plan: [] for plan in shared}
    for key, history in histories.items():
        name, _ = cast(tuple[str, object], key)
        if name != "task":
            continue
        identity = history[0]["element"]["task"]
        plan = identity[0]
        if plan not in counts:
            raise Invalid(at, "an event names a plan without a row")
        try:
            if plan in shared:
                works[plan].append(campaign_work(history, end))
                continue
            if any(
                "set" in event or event["kind"] in ("task_interrupt", "task_withdrawn") for event in history
            ):
                raise ValueError("only the work of a campaign sets values or is interrupted")
            start, ended, reported = task_course(history, end)
        except ValueError as error:
            raise Invalid(at, f"task {identity!r}: {error}") from error
        counts[plan]["not_started" if start is None else "not_finished" if reported else "done"] += 1
        ends[plan] = max(ends.get(plan, Fraction(0)), end if ended is None else Fraction(ended))
    for j, row in enumerate(rows):
        plan = row["plan"]
        stated = None if row.get("end") is None else amount(row["end"])
        if plan in shared:
            if {**row, "end": stated} != {"plan": plan, **campaign_totals(works[plan], end)}:
                raise Invalid(
                    (*at, j), "the totals of a plan disagree with the events and reports of the run"
                )
            continue
        # A task that never started may have no event at all.
        known = counts[plan]
        if (row["done"], row["not_finished"]) != (known["done"], known["not_finished"]) or (
            row["not_started"] < known["not_started"]
        ):
            raise Invalid((*at, j), "the totals of a plan disagree with the events and reports of the run")
        complete = row["not_started"] == row["not_finished"] == 0
        if stated != (ends.get(plan) if complete else None):
            raise Invalid(
                (*at, j, "end"), "a plan ends with its last task, and has no end while one is not done"
            )


def _finish(study: Object, deadline: int | str | None, weights: Sequence[Fraction], here: PathKey) -> None:
    """Derive again in how many runs the maintenance met its deadline."""
    if ("finish" in study) != (deadline is not None):
        raise Invalid((*here, "finish"), "a study says how work finished exactly when it has a deadline")
    if deadline is None:
        return
    weighed = [
        (
            weight,
            [{"end": None if row.get("end") is None else amount(row["end"])} for row in run.get("tasks", ())],
            [
                {**row, "finished": None if row["finished"] is None else amount(row["finished"])}
                for row in run.get("campaigns", ())
            ],
        )
        for weight, run in zip(weights, study["runs"], strict=True)
        if run["context"].get("control") is not True
    ]
    derived = maintenance_finish(weighed, amount(deadline))
    stated = study["finish"]
    if (amount(stated["in_time"]), amount(stated["unfinished"])) != (derived.in_time, derived.unfinished):
        raise Invalid((*here, "finish"), "the finish of maintenance disagrees with the tasks of the runs")


def _run_factors(factors: Object, addresses: set[str], context: Object, at: PathKey) -> None:
    """Match a run's factors with the drawn scales of its answer."""
    path = (*at, "demand_factors")
    if factors.keys() != addresses:
        raise Invalid(path, "a run needs one factor for each drawn scale")
    if not addresses:
        return
    if context.get("control") is True:
        if any(amount(factor) != 1 for factor in factors.values()):
            raise Invalid(path, "the control has the mean demand")
    elif "occurrence" not in context:
        raise Invalid((*at, "context", "occurrence"), "each draw of the demand is a run of its own")


def _time_answer(
    answer: Object,
    digest: str,
    here: PathKey,
    document_digest: str | None,
    *,
    attached: bool = False,
    captures_bound: bool = False,
    request: Request | None = None,
) -> str | None:
    studies: set[tuple[object, object]] = set()
    metadata: dict[str, object] = {}
    _distinct_scales(answer["result"].get("drawn_scales", []), (*here, "result"))
    campaigns = _Campaigns(answer["result"], (*here, "result"))
    path = (*here, "result", "studies")
    rows = answer["result"]["studies"]
    if request is not None and len(rows) != len(request.studies):
        raise Invalid(path, f"the question asks for {len(request.studies)} studies")
    for j, study in enumerate(rows):
        point = (*path, j)
        doc, name, task = _time(
            study,
            answer,
            digest,
            point,
            metadata,
            campaigns,
            attached=attached,
            captures_bound=captures_bound,
            request=request,
            planned=None if request is None else request.studies[j],
        )
        if (name, task) in studies:
            raise Invalid(point, "duplicate time study and task")
        studies.add((name, task))
        if document_digest is not None and doc != document_digest:
            raise Invalid(point, "time studies belong to different model documents")
        document_digest = doc
    return document_digest


def check_time_answer(projected: object, digest: str, here: PathKey) -> None:
    """Apply the document rules to one time answer before handing it back to its producer."""
    data = cast(Object, _plain(projected, here))
    _placed(_definition("TimeAnswer"), data, here)
    _time_answer(data, digest, here, None, attached=True)


def _sum(row: Object, path: PathKey, whole: str, *parts: str) -> None:
    """Refuse a count that is not the sum of its parts. A null count was not measured."""
    counts = [row.get(name) for name in (whole, *parts)]
    if None not in counts and counts[0] != sum(cast(list[int], counts[1:])):
        raise Invalid((*path, whole), f"{whole} must be the sum of {' and '.join(parts)}")


def _same_counts(stated: Object, derived: Mapping[str, int], path: PathKey, what: str) -> None:
    for field, units in derived.items():
        if stated.get(field) != units:
            name = field.removesuffix("_units").replace("_", " ")
            raise Invalid((*path, field), f"{name} units disagree with {what}, which give {units}")


def _add_up(rows: Sequence[Object], fields: Sequence[str]) -> dict[str, int]:
    return {field: sum(row.get(field) or 0 for row in rows) for field in fields}


def _delivery_counts(result: Object, path: PathKey) -> None:
    """Follow the units of one row from the request to delivery, also by source and by tunnel."""
    _sum(result, path, "requested_units", "admitted_units", "unadmitted_units")
    _sum(result, path, "admitted_units", "delivered_units", "source_drop_units", "edge_drop_units")
    for field, whole, parts in (
        ("by_source", "admitted_units", ("delivered_units", "source_drop_units", "total_edge_drop_units")),
        ("by_tunnel", "assigned_units", ("delivered_units", "total_edge_drop_units")),
    ):
        entries: object = result.get(field)
        # A row without a tunnel has no account by tunnel or by source.
        if not isinstance(entries, list) or not entries:
            continue
        accounts = cast(list[Object], entries)
        for i, entry in enumerate(accounts):
            _sum(entry, (*path, field, i), whole, *parts)
        if sum(entry["delivered_units"] for entry in accounts) != result["delivered_units"]:
            raise Invalid((*path, field), "the delivered units must add up to those of the row")


_DROPS = ("unadmitted_units", "source_drop_units", "edge_drop_units")


def _placed_rows(rows: Sequence[Object], down: frozenset[str], path: PathKey) -> None:
    """Check the counts of each placement row of a case whose nodes `down` failed.

    `reference_request_units` is what the row asked before the failures of its case, and `offered_units` what
    the case still offers of that. `requested_units` is what it sends: a failure that drops traffic leaves the
    paths of the healthy case, and only what these admitted is sent again.
    """
    for i, row in enumerate(rows):
        at, result = (*path, i), row["result"]
        _delivery_counts(result, (*at, "result"))
        requested, reference = result.get("requested_units"), row["reference_request_units"]
        delivery_offer = result["offered_units"]
        if delivery_offer is not None and delivery_offer != requested:
            raise Invalid((*at, "result", "offered_units"), "the delivery offer must equal the sent request")
        if requested is not None and requested > reference:
            raise Invalid(
                (*at, "result", "requested_units"), f"a row that asked {reference} units sends more"
            )
        shortfall = reference - result["delivered_units"]
        if row["reference_shortfall_units"] != shortfall:
            raise Invalid((*at, "reference_shortfall_units"), f"the row falls short by {shortfall} units")
        offered = 0 if flow_excused(row["sources"], row["destinations"], down) else reference
        if row["offered_units"] != offered:
            raise Invalid((*at, "offered_units"), f"the case offers {offered} units of this row")


def _placement_total_counts(rows: Sequence[Object]) -> dict[str, int]:
    """Add the placement rows, excluding released demand from the offer and its drops."""
    offered = [row for row in rows if row["offered_units"]]
    sums = {field: sum(row["result"][field] or 0 for row in offered) for field in _DROPS}
    sums["delivered_units"] = sum(row["result"]["delivered_units"] for row in rows)
    sums["reference_request_units"] = sum(row["offered_units"] for row in offered)
    return sums


def _placed_totals(rows: Sequence[Object], totals: Object, path: PathKey) -> None:
    _same_counts(totals, _placement_total_counts(rows), path, "the rows")
    _check_totals(totals, path)


def _check_totals(totals: Object, path: PathKey) -> None:
    request, delivered = totals["reference_request_units"], totals["delivered_units"]
    lost = sum(totals[field] for field in _DROPS)
    _sum(totals, path, "reference_request_units", "delivered_units", "reference_shortfall_units")
    if lost > totals["reference_shortfall_units"]:
        raise Invalid(
            (*path, "reference_shortfall_units"), f"the case loses {lost} units and cannot lack fewer"
        )
    if amount(totals["delivery_ratio"]) != (Fraction(delivered, request) if request else 1):
        raise Invalid((*path, "delivery_ratio"), "the ratio must be the delivered share of the request")
    if totals["feasible"] != (totals["reference_shortfall_units"] == 0):
        raise Invalid((*path, "feasible"), "a placement is feasible exactly when nothing falls short")


_SCOPE_COUNTS: tuple[str, ...] = (
    "offered_units",
    "delivered_units",
    "lost_capacity_units",
    "lost_path_units",
)


@dataclass(frozen=True, slots=True)
class _PlacementCounts:
    totals: dict[str, int]
    scopes: list[dict[str, int]]


def _unit_array(column: Sequence[int | None]) -> NDArray[Any]:
    """The counts of a column, as int64 if no sum of them can overflow, and otherwise as Python objects."""
    try:
        units = np.asarray(array("q", cast(Sequence[int], column)), dtype=np.int64)
    except (TypeError, OverflowError):
        return np.asarray(column, dtype=object)
    limit = 2**61 // max(len(units), 1)
    if len(units) and not -limit < units.min() <= units.max() < limit:
        return np.asarray(column, dtype=object)
    return units


class _PlacementColumns:
    """Validate whole measurements without allocating a mapping for each pair."""

    def __init__(self, registry: Object, resolved: Mapping[str, Fraction] | None, q: Fraction) -> None:
        names: list[str] = registry["demands"]
        leaves: list[Object] = registry["leaves"]
        positions = {name: index for index, name in enumerate(names)}
        self.demands = np.asarray([positions[row["demand"]] for row in leaves], dtype=np.intp)
        self.scopes = np.asarray(registry["scope_of"], dtype=np.intp)
        self.scope_count: int = len(registry["scopes"])
        self.reference = (
            None if resolved is None else _unit_array([ceil(resolved[name] / q) for name in names])
        )
        self.ends = tuple((row["sources"], row["destinations"]) for row in leaves)
        self.endpoints = frozenset(node for sides in self.ends for side in sides for node in side)

    def counts(self, case: Object, down: frozenset[str]) -> _PlacementCounts | None:
        rows, demands = case["rows"], case["demands"]
        if (
            rows.column("by_source", delivery=True) is not None
            or rows.column("by_tunnel", delivery=True) is not None
        ):
            return None
        fields = ("requested_units", "admitted_units", "delivered_units", *_DROPS)
        readings = [_unit_array(rows.column(field, delivery=True)) for field in fields]
        missing = np.asarray(None, dtype=object)
        if any(np.equal(units, missing).any() for units in readings):
            return None
        requested, admitted, delivered, unadmitted, source, edge = readings
        delivery_offer = _unit_array(rows.column("offered_units", delivery=True))
        reference = _unit_array(rows.column("reference_request_units"))
        offered = _unit_array(rows.column("offered_units"))
        excused = None
        if down:
            excused = np.asarray(
                [flow_excused(sources, destinations, down) for sources, destinations in self.ends],
                dtype=bool,
            )
            expected_offer = reference.copy()
            expected_offer[excused] = 0
        else:
            expected_offer = reference
        if not (
            (requested == admitted + unadmitted).all()
            and (admitted == delivered + source + edge).all()
            and (np.equal(delivery_offer, missing) | (delivery_offer == requested)).all()
            and (requested <= reference).all()
            and (reference - delivered == _unit_array(rows.column("reference_shortfall_units"))).all()
            and (offered == expected_offer).all()
        ):
            return None
        counts = {field: _unit_array(demands.column(field)) for field in _SCOPE_COUNTS}
        for field, column in (("offered_units", offered), ("delivered_units", delivered)):
            grouped = np.zeros(len(demands), dtype=column.dtype)
            np.add.at(grouped, self.demands, column)  # pyright: ignore[reportUnknownMemberType]
            if not (grouped == counts[field]).all():
                return None
        demand_excused = _unit_array(demands.column("excused_units"))
        if excused is not None:
            excused_by_demand = np.zeros(len(demands), dtype=reference.dtype)
            np.add.at(excused_by_demand, self.demands[excused], reference[excused])  # pyright: ignore[reportUnknownMemberType]
            if not (excused_by_demand == demand_excused).all():
                return None
        elif demand_excused.any():
            return None
        demand_offer = counts["offered_units"]
        if not (
            demand_offer
            == counts["delivered_units"] + counts["lost_capacity_units"] + counts["lost_path_units"]
        ).all() or (
            self.reference is not None and not (demand_offer + demand_excused == self.reference).all()
        ):
            return None
        grouped_scopes: list[dict[str, int]] = [{} for _ in range(self.scope_count)]
        for field, counts_for_field in counts.items():
            scope_values = np.zeros(self.scope_count, dtype=counts_for_field.dtype)
            np.add.at(scope_values, self.scopes, counts_for_field)  # pyright: ignore[reportUnknownMemberType]
            for scope, units in zip(grouped_scopes, scope_values.tolist(), strict=True):
                scope[field] = cast(int, units)
        kept = offered != 0
        totals = {field: int(units[kept].sum()) for field, units in zip(_DROPS, readings[3:], strict=True)}
        totals["delivered_units"] = int(delivered.sum())
        totals["reference_request_units"] = int(offered.sum())
        return _PlacementCounts(totals, grouped_scopes)


def _placement_counts(
    case: Object, resolved: Mapping[str, Fraction] | None, q: Fraction, registry: Object, path: PathKey
) -> _PlacementCounts:
    """Check all measured counts and derive totals independently of those on the wire."""
    rows: list[Object] = list(case["rows"])
    _placed_rows(rows, frozenset(case["down"]["nodes"]), (*path, "rows"))
    by_demand: defaultdict[str, list[Object]] = defaultdict(list)
    for i, row in enumerate(rows):
        delivery = row["result"]
        if delivery.get("by_source") == [] and delivery["delivered_units"]:
            raise Invalid(
                (*path, "rows", i, "result", "by_source"), "an empty source account cannot deliver units"
            )
        by_demand[row["demand"]].append(row)
    grouped = [dict.fromkeys(_SCOPE_COUNTS, 0) for _ in registry["scopes"]]
    scope_of = cast(list[int], registry["scope_of"])
    for i, (scope, demand) in enumerate(zip(scope_of, case["demands"], strict=True)):
        at, name = (*path, "demands", i), demand["demand"]
        leaves = by_demand[name]
        sums = {
            "offered_units": sum(row["offered_units"] for row in leaves),
            "delivered_units": sum(row["result"]["delivered_units"] for row in leaves),
            "excused_units": sum(row["reference_request_units"] - row["offered_units"] for row in leaves),
        }
        _same_counts(demand, sums, at, "the leaves")
        _sum(demand, at, *_SCOPE_COUNTS)
        if resolved is not None:
            units = ceil(resolved[name] / q)
            if demand["offered_units"] + demand["excused_units"] != units:
                raise Invalid((*at, "excused_units"), f"the demand must offer or excuse {units} units")
        for field in _SCOPE_COUNTS:
            grouped[scope][field] += demand[field]
    return _PlacementCounts(_placement_total_counts(rows), grouped)


def _placed_case(
    case: Object, registry: Object, counts: _PlacementCounts, q: Fraction, path: PathKey
) -> None:
    _same_counts(case["totals"], counts.totals, (*path, "totals"), "the rows")
    _check_totals(case["totals"], (*path, "totals"))
    scopes = cast(list[Object], case["scopes"])
    if [row["scope"] for row in scopes] != registry["scopes"]:
        raise Invalid((*path, "scopes"), "the scopes differ from the study roster")
    for i, (scope, sums) in enumerate(zip(scopes, counts.scopes, strict=True)):
        _same_counts(scope, sums, (*path, "scopes", i), "the demands of the scope")
    _placed_loads(case, q, path)
    if "selected_loads" in case and isinstance(case["selected_loads"], list):
        from ._placement_document import PlacementRowView

        rows = case["rows"]
        if isinstance(rows, PlacementRowView) and rows.keeps("edge_flows"):
            names: list[str] = registry["demands"]
            positions: list[int] = registry["scope_of"]
            scope_of = dict(zip(names, positions, strict=True))
            groups: list[list[Object]] = [[] for _ in scopes]
            for row in rows:
                groups[scope_of[row["demand"]]].append(row)
            selected = cast(list[Object], case["selected_loads"])
            for i, (reading, members) in enumerate(zip(selected, groups, strict=True)):
                loaded = KeptLoads(loaded_directions(reading["loads"], q), True)
                expected = _kept_flows(members)
                if expected is not None and loaded.contradicts(expected):
                    raise Invalid(
                        (*path, "selected_loads", i, "loads"),
                        "selected loads disagree with the flows of the scope",
                    )


@dataclass(frozen=True, slots=True)
class KeptLoads:
    """The units that a document gives for each direction in one placement.

    No flow is negative. If the document leaves some of them out, `whole` is false and what it gives for a
    direction is a lower bound of the load there.
    """

    units: dict[Direction, int | Fraction]
    whole: bool

    def contradicts(self, other: KeptLoads) -> bool:
        """Whether two readings of one placement cannot both be true."""
        if self.whole and other.whole:
            return self.units != other.units
        if not self.whole and not other.whole:
            return False
        known, all_of_it = (other, self) if self.whole else (self, other)
        return any(units > all_of_it.units.get(direction, 0) for direction, units in known.units.items())

    def joined(self, other: KeptLoads) -> KeptLoads:
        """What two readings of one placement say together."""
        if self.whole or other.whole:
            return self if self.whole else other
        units = dict(self.units)
        for direction, known in other.units.items():
            units[direction] = max(known, units.get(direction, 0))
        return KeptLoads(units, False)


def _kept_flows(rows: Sequence[Object]) -> KeptLoads | None:
    """The flows that the rows of one placement keep, or None if no row keeps any."""
    from ._placement_document import PlacementRowView

    if isinstance(rows, PlacementRowView) and rows and not rows.keeps("edge_flows"):
        return None
    parts: list[Object] = []
    for row in rows:
        flow: Object | None = row.get("edge_flows")
        if flow is not None and not isinstance(flow.get("unavailable"), str):
            parts.append(flow["links"])
    if rows and not parts:
        return None
    return KeptLoads(_add_loads(map(loaded_directions, parts)), len(parts) == len(rows))


def _case_loads(case: Object, q: Fraction, path: PathKey) -> KeptLoads | None:
    """The loads of the placement of a case, or None if it does not say any.

    Rows, scopes, selected loads, the whole case and a replay can each give them, and must agree.
    """
    kept: KeptLoads | None = None

    def add(found: KeptLoads | None, field: str, message: str) -> None:
        nonlocal kept
        if found is None:
            return
        if kept is not None and kept.contradicts(found):
            raise Invalid((*path, field), message)
        kept = found if kept is None else kept.joined(found)

    if "edge_flows" in case:
        kept = KeptLoads(loaded_directions(case["edge_flows"]), True)
    elif "most_loaded_wires" in case:
        # Without all of its flows, a replay names only the directions with the greatest loads.
        wires = case["most_loaded_wires"]
        kept = KeptLoads({direction_key(wire): wire["load_units"] for wire in wires}, False)
    if "rows" in case:
        message = "the flows of the rows must add up to those of the case"
        add(_kept_flows(case["rows"]), "edge_flows", message)
    for field in ("scopes", "selected_loads"):
        scopes = case.get(field)
        if not isinstance(scopes, list) or not any("loads" in scope for scope in cast(list[Object], scopes)):
            continue
        scopes = cast(list[Object], scopes)
        if not all("loads" in scope for scope in scopes):
            raise Invalid((*path, field), "either every scope has loads or none")
        loads = KeptLoads(_add_loads(loaded_directions(scope["loads"], q) for scope in scopes), True)
        add(loads, field, "the loads of the scopes must add up to the flows of the rows")
    return kept


def _units_bounds(report: Object, path: PathKey) -> None:
    """Compare the quantum of a report with the bounds that it states."""
    met = True
    for name in ("input_bound", "split_bound"):
        if (bound := report.get(name)) is None:
            continue
        if bound["met"] != (amount(report["q"]) <= amount(bound["q_upper_bound"])):
            raise Invalid((*path, name, "met"), "disagrees with the quantum and its bound")
        met &= bound["met"]
    if report.get("target_met", met) != met:
        raise Invalid((*path, "target_met"), "must say whether both bounds are met")


def kept_loads(case: Object, kind: str, q: Fraction, path: PathKey) -> Iterator[tuple[PathKey, KeptLoads]]:
    """Every reading of loads in a case, that of its own placement first and at `path`.

    Each probe of a scale and each pair of a maximum flow has the network for itself.
    """
    if (own := _case_loads(case, q, path)) is not None:
        yield path, own
    for i, probe in enumerate(cast(list[Object], case.get("probe_rows", []))):
        if (flows := _kept_flows(probe["rows"])) is not None:
            yield (*path, "probe_rows", i), flows
    if kind != "max_flow":
        return
    for i, pair in enumerate(cast(list[Object], case.get("pairs", []))):
        if (flows := _kept_flows([pair])) is not None:
            yield (*path, "pairs", i, "edge_flows"), flows
        loads: Object | None = pair.get("loads")
        if loads is not None and not isinstance(loads.get("unavailable"), str):
            yield (*path, "pairs", i, "loads"), KeptLoads(loaded_directions(loads, q), True)


def _placed_loads(case: Object, q: Fraction, path: PathKey) -> None:
    """Compare the traffic on each direction, as rows, scopes and the whole case give it."""
    kept = _case_loads(case, q, path)
    # Without a reading of the loads nothing here can contradict the fullest direction.
    if kept is None or "fullest" not in case:
        return
    fullest: Object | None = case["fullest"]
    load = fullest["load_units"] if fullest else 0
    known = kept.units.get(direction_key(fullest), 0) if fullest else 0
    if load != known if kept.whole else load < known:
        raise Invalid((*path, "fullest", "load_units"), "the fullest direction carries another load")
    if kept.units and not load:
        raise Invalid((*path, "fullest"), "a case that carries traffic has a fullest direction with a load")


Direction: TypeAlias = tuple[str, str, str | None]


def direction_key(wire: Object) -> Direction:
    return wire["link"], wire["from"], wire.get("to")


def loaded_directions(links: Object, q: Fraction | None = None) -> dict[Direction, int | Fraction]:
    """The directions that carry traffic, in units. A quantum `q` converts rates into units."""
    loads: dict[Direction, int | Fraction] = {}
    for link, entry in links.items():
        rows = (
            [(sender, None, units) for sender, units in cast(Object, entry).items()]
            if isinstance(entry, dict)
            else [(row["from"], row["to"], row.get("units", row.get("value"))) for row in entry]
        )
        for sender, receiver, units in rows:
            if load := units if q is None else amount(units) / q:
                loads[link, sender, receiver] = load
    return loads


def _add_loads(parts: Iterable[Mapping[Direction, int | Fraction]]) -> dict[Direction, int | Fraction]:
    total: defaultdict[Direction, int | Fraction] = defaultdict(int)
    for part in parts:
        for direction, load in part.items():
            total[direction] += load
    return dict(total)


def _replayed(case: Object, path: PathKey) -> None:
    """Check the demands of a replay against its pairs, and its loads against each other."""
    fields = ("offered_units", "delivered_units", "excused_units", "dropped_units")
    by_demand: defaultdict[str, list[Object]] = defaultdict(list)
    for i, pair in enumerate(case["pairs"]):
        by_demand[pair["demand"]].append(pair)
        _replayed_counts(pair, (*path, "pairs", i))
    for i, demand in enumerate(case["demands"]):
        at = (*path, "demands", i)
        admission = tuple(field for field in ("admitted_units", "unadmitted_units") if field in demand)
        _same_counts(demand, _add_up(by_demand[demand["demand"]], fields + admission), at, "the pairs")
        _replayed_counts(demand, at)
    loads: list[tuple[Direction, int | Fraction]] = [
        (direction_key(wire), wire["load_units"]) for wire in case["most_loaded_wires"]
    ]
    at = (*path, "most_loaded_wires")
    if any(first[1] < second[1] for first, second in zip(loads, loads[1:])):
        raise Invalid(at, "the most loaded wires come first")
    if "edge_flows" in case and sorted(loads, key=str) != sorted(
        loaded_directions(case["edge_flows"]).items(), key=str
    ):
        raise Invalid(at, "the loads must be the flows of the directions that carry traffic")


def _replayed_counts(row: Object, path: PathKey) -> None:
    if "admitted_units" in row:
        _sum(row, path, "offered_units", "admitted_units", "unadmitted_units")
        _sum(row, path, "admitted_units", "delivered_units", "dropped_units")
    else:
        _sum(row, path, "offered_units", "delivered_units", "dropped_units")


def _accounts(accounts: list[Object], path: PathKey) -> dict[str, Fraction]:
    """Check what each demand declares, keeps and discards, and give the rate that it asks."""
    for i, row in enumerate(accounts):
        declared, resolved, discarded = (amount(row[name]) for name in ("declared", "resolved", "discarded"))
        if declared != resolved + discarded:
            raise Invalid((*path, i, "declared"), "declared must be the sum of resolved and discarded")
        if (row["reason"] is None) != (discarded == 0):
            raise Invalid((*path, i, "reason"), "a reason stands exactly where something was discarded")
    return {row["demand"]: amount(row["resolved"]) for row in accounts}


def _roster(rows: Sequence[Object], path: PathKey) -> set[str]:
    demands: set[str] = set()
    for i, row in enumerate(rows):
        if row["demand"] in demands:
            raise Invalid((*path, i, "demand"), "duplicate demand")
        demands.add(row["demand"])
    return demands


def _leaf_rows(rows: Sequence[Object], roster: set[str], path: PathKey) -> None:
    seen: set[tuple[str, int]] = set()
    for i, row in enumerate(rows):
        demand, expansion = row["demand"], row["expansion"]
        if demand not in roster:
            raise Invalid((*path, i, "demand"), "leaf demand is missing from its roster")
        if (demand, expansion) in seen:
            raise Invalid((*path, i), "duplicate delivery leaf")
        seen.add((demand, expansion))


def _delay_settings(result: Object, roster: set[str], path: PathKey) -> tuple[list[Object], Fraction | None]:
    groups: list[Object] = result.get("delay_bounds", [])
    stated = "delay_percentile" in result
    if bool(groups) != stated or groups and "time_unit" not in result:
        raise Invalid(path, "delay bounds need a percentile, time unit and groups")
    if not groups:
        return groups, None
    percentile = amount(result["delay_percentile"])
    if not 0 < percentile <= 100:
        raise Invalid((*path, "delay_percentile"), "delay percentile must be above 0 and at most 100")
    _bound_groups(tuple(enumerate(groups)), roster, (*path, "delay_bounds"))
    return groups, 1 - percentile / 100


def _bound_groups(groups: Sequence[tuple[int, Object]], roster: set[str], path: PathKey) -> None:
    """Check the numbered limits of one kind: one for all demands, or a list where each names its place."""
    for place, (i, group) in enumerate(groups):
        at = (*path, i)
        key = group["key"]
        names = set(group["demands"])
        if len(names) != len(group["demands"]) or not names <= roster:
            raise Invalid((*at, "demands"), "a bound must name distinct demands from the answer roster")
        if key is None:
            if len(groups) != 1 or names != roster:
                raise Invalid(at, "a single bound must cover the whole roster")
        elif key != place:
            raise Invalid((*at, "key"), f"the bounds of a list name their places in order, here {place}")
        elif not names:
            raise Invalid(at, "a bound in a list must cover at least one demand")


def _loss_breaks(
    case: Object, bounds: Sequence[Object], q: Fraction
) -> Iterator[tuple[str, int | None, Fraction, Fraction]]:
    """The loss bounds that this case breaks, in the order the answer lists them."""
    counts = _demand_units(case, "offered_units", "delivered_units", "excused_units")
    for bound in bounds:
        offered, delivered, excused = (
            sum(by_demand[name] for name in bound["demands"]) for by_demand in counts
        )
        value = (
            late_share(delivered, offered)
            if bound["bound"] == "max_loss_ratio"
            else q * (excused if bound["bound"] == "max_excused" else offered - delivered)
        )
        if value > amount(bound["limit"]):
            yield bound["bound"], bound["key"], value, amount(bound["limit"])


def _distinct_scales(drawn: Sequence[Object], path: PathKey) -> set[str]:
    addresses = {scale["address"] for scale in drawn}
    if len(addresses) != len(drawn):
        raise Invalid((*path, "drawn_scales"), "duplicate drawn scale")
    return addresses


def _check_drawn(result: Object, roster: set[str], path: PathKey) -> None:
    """Match the factors of each draw with the drawn scales that the answer lists."""
    drawn: list[Object] = result.get("drawn_scales", [])
    addresses = _distinct_scales(drawn, path)
    for i, scale in enumerate(drawn):
        if len(set(scale["demands"])) != len(scale["demands"]) or not roster.issuperset(scale["demands"]):
            raise Invalid(
                (*path, "drawn_scales", i, "demands"),
                "a drawn scale must name distinct demands from the answer roster",
            )
    if result["kind"] == "max_scale":
        return
    for i, study in enumerate(result["studies"]):
        if drawn and study["kind"] != "drawn":
            raise Invalid((*path, "studies", i, "kind"), "drawn demand needs a drawn study")
        for j, case in enumerate(study["cases"]):
            factors = case.get("demand_factors", {})
            at = (*path, "studies", i, "cases", j, "demand_factors")
            if factors.keys() != addresses:
                raise Invalid(at, "a case needs one factor for each drawn scale")
            if j == 0 and any(amount(factor) != 1 for factor in factors.values()):
                raise Invalid(at, "case 0 has the mean demand")
            if drawn and case["occurrences"] != (1 if j else 0):
                raise Invalid(
                    (*path, "studies", i, "cases", j, "occurrences"),
                    "case 0 is not a draw, and each draw of the demand is a case of its own",
                )
            if drawn and not j and "trace" in case:
                raise Invalid((*path, "studies", i, "cases", 0, "trace"), "case 0 is not a draw")
            if drawn and j and ("trace" not in case or case["trace"]["draw"] != j - 1):
                raise Invalid(
                    (*path, "studies", i, "cases", j, "trace"),
                    f"the cases must follow the draws, so this trace must name draw {j - 1}",
                )
        if drawn and len(study["cases"]) != study["iterations"] + 1:
            raise Invalid(
                (*path, "studies", i, "cases"), "drawn demand needs case 0 and one case for each iteration"
            )


def _some_row_has(rows: Sequence[Object], name: str) -> bool:
    from ._placement_document import PlacementRowView

    if isinstance(rows, PlacementRowView):
        return rows.keeps(name)
    return any(name in row for row in rows)


def _demand_units(case: Object, *fields: str) -> list[dict[str, int]]:
    """The named counts of a case, each by demand."""
    from ._placement_document import PlacementRowView

    rows: Sequence[Object] = case["demands"]
    if isinstance(rows, PlacementRowView):
        return [dict(zip(rows.names, rows.column(field), strict=True)) for field in fields]
    return [{row["demand"]: row[field] for row in rows} for field in fields]


def _delay_bins(case: Object, path: PathKey, timed: bool) -> dict[str, list[tuple[Fraction, int]]] | None:
    field = "rows" if "rows" in case else "pairs"
    rows: list[Object] = case.get(field, [])
    if not _some_row_has(rows, "delay_distribution"):
        return None
    if not timed:
        raise Invalid(path, "a delay distribution needs the placement time unit")
    by_demand: dict[str, list[tuple[Fraction, int]]] = {}
    for i, row in enumerate(rows):
        at = (*path, field, i, "delay_distribution")
        if "delay_distribution" not in row:
            raise Invalid(at, "a delay distribution must cover each delivery leaf")
        values: list[tuple[Fraction, int]] = []
        for j, entry in enumerate(row["delay_distribution"]["bins"]):
            delay = amount(entry["delay"])
            if values and delay <= values[-1][0]:
                raise Invalid((*at, "bins", j, "delay"), "path delays must be distinct and ascending")
            values.append((delay, entry["delivered_units"]))
        delivery = row["result"]["delivered_units"] if field == "rows" else row["delivered_units"]
        if sum(units for _, units in values) != delivery:
            raise Invalid(at, "delay bins must sum to the leaf's delivered units")
        by_demand.setdefault(row["demand"], []).extend(values)
    if field == "pairs":
        for row in case["demands"]:
            if sum(units for _, units in by_demand.get(row["demand"], ())) != row["delivered_units"]:
                raise Invalid(path, "delay bins must sum to the demand's delivered units")
    return by_demand


def _delay_breaks(
    case: Object, path: PathKey, groups: list[Object], limit: Fraction | None, eligible: bool, timed: bool
) -> list[tuple[object, ExactOrBounds]]:
    bins = _delay_bins(case, path, timed)
    entries: list[Object] | None = case.get("delay_within")
    at = (*path, "delay_within")
    if entries is None:
        if groups and eligible:
            raise Invalid(at, "a delay bound needs a reading for each judged case")
        return []
    if limit is None or len(entries) != len(groups):
        raise Invalid(at, "delay readings must match the bound groups")
    demand_rows: list[Object] = case["demands"]
    demand_delivered, demand_offered = _demand_units(case, "delivered_units", "offered_units")
    breaks: list[tuple[object, ExactOrBounds]] = []
    counts: list[tuple[tuple[str, ...], Exact, UnitsWithin]] = []
    for i, (entry, group) in enumerate(zip(entries, groups, strict=True)):
        here = (*at, i)
        names: list[str] = group["demands"]
        if "kind" in entry:
            demand = entry["demand"]
            if (
                eligible
                or bins is not None
                or not entry["message"].strip()
                or demand >= len(demand_rows)
                or demand_rows[demand]["demand"] not in names
            ):
                raise Invalid(here, "invalid delay refusal for this case and group")
            continue
        if entry["key"] != group["key"]:
            raise Invalid((*here, "key"), "delay readings must be in bound group order")
        with answer_field(here):
            within, delivered, offered = delay_counts(entry["within"], entry["delivered"], entry["offered"])
        counts.append((tuple(names), amount(group["limit"]), within))
        for field, measured, units in (
            ("delivered", delivered, demand_delivered),
            ("offered", offered, demand_offered),
        ):
            if sum(units[name] for name in names) != measured:
                raise Invalid((*here, field), f"delay {field} units disagree with the demands")
        if bins is not None and within != sum(
            units for name in names for delay, units in bins.get(name, ()) if delay <= amount(group["limit"])
        ):
            raise Invalid((*here, "within"), "delay counts disagree with the bins")
        late = late_share(within, offered)
        over = exceeds(late, limit)
        if eligible and over is None:
            raise Invalid((*here, "within"), "these bounds leave the limit of a judged case undecided")
        if eligible and over:
            breaks.append((entry["key"], late))
    if (fewer := fewer_at_wider_limit(counts)) is not None:
        wide = counts[fewer][1]
        raise Invalid(at, f"fewer units are within {wide} than within a tighter limit on the same demands")
    return breaks


def _utilization_break(
    case: Object, limit: Fraction | None, q: Fraction, path: PathKey
) -> tuple[Direction, Fraction] | None:
    """The direction that breaks a utilization limit in this case, with its share.

    The capacities of a replay are those before the failures of the case, so they only bound the ones in
    force: no loaded direction can be less full than it would be with all of its capacity.
    """
    if "failed" in case:
        if "fullest" in case:
            raise Invalid((*path, "fullest"), "a case without a placement has no fullest direction")
        return None
    if "fullest" not in case:
        if limit is None:
            return None
        raise Invalid(
            (*path, "fullest"), "each measured case needs its fullest direction for a utilization limit"
        )
    fullest: Object | None = case["fullest"]
    share = Fraction(fullest["load_units"], fullest["capacity_units"]) if fullest else Fraction(0)
    load = fullest["load_units"] if fullest else 0
    if not load and any(demand["delivered_units"] for demand in case["demands"]):
        raise Invalid((*path, "fullest"), "a case that delivers traffic has a loaded fullest direction")
    if "most_loaded_wires" in case:
        loaded = {direction_key(wire): wire for wire in case["most_loaded_wires"]}
        key = direction_key(fullest) if fullest else None
        if load != (loaded[key]["load_units"] if key in loaded else 0):
            raise Invalid((*path, "fullest", "load_units"), "the fullest direction carries another load")
        for direction, wire in loaded.items():
            capacity = amount(wire["configured"]) // q
            if fullest and direction == key and fullest["capacity_units"] > capacity:
                raise Invalid((*path, "fullest", "capacity_units"), "the fullest direction has less capacity")
            if wire["load_units"] > share * capacity:
                raise Invalid((*path, "fullest"), f"{direction[0]!r} from {direction[1]!r} is fuller")
    if limit is not None and share > limit:
        assert fullest is not None
        return direction_key(fullest), share
    return None


def _static(answer: Object, result: Object, digest: str, here: PathKey) -> None:
    from ._placement_document import check_placement_registry

    coordinates: dict[object, tuple[int, Object]] = {}
    seen_studies: set[object] = set()
    scales: list[tuple[str | None, Fraction | None]] = []
    verdict = "verdict" in answer
    roster = _roster(result.get("accounting", []), (*here, "result", "accounting"))
    resolved = _accounts(result.get("accounting", []), (*here, "result", "accounting"))
    asked = sum(resolved.values())
    groups, delay_limit = _delay_settings(result, roster, (*here, "result"))
    if groups and not verdict:
        raise Invalid(here, "delay bounds need a verdict")
    _check_drawn(result, roster, (*here, "result"))
    loss_bounds: list[Object] = result.get("loss_bounds", [])
    if loss_bounds and not verdict:
        raise Invalid(here, "loss bounds need a verdict")
    for name in LOSS_BOUNDS:
        chosen = [(i, bound) for i, bound in enumerate(loss_bounds) if bound["bound"] == name]
        _bound_groups(chosen, roster, (*here, "result", "loss_bounds"))
    utilization = amount(result["max_utilization"]) if "max_utilization" in result else None
    if utilization is not None and (not verdict or utilization < 0):
        raise Invalid(
            (*here, "result", "max_utilization"), "a utilization limit needs a verdict and cannot be negative"
        )
    fill_breaks: list[tuple[object, ...]] = []
    loss_breaks: list[tuple[object, ...]] = []
    delay_breaks: list[tuple[object, object, ExactOrBounds, Fraction]] = []
    first_registry = None
    for i, study in enumerate(result["studies"]):
        location = (*here, "result", "studies", i)
        identity = _freeze(study["state"]), study["name"]
        if identity in seen_studies:
            raise Invalid(location, "duplicate study and plan state")
        seen_studies.add(identity)
        placement_columns = None
        if result["kind"] == "placement":
            names = [entry["demand"] for entry in result["accounting"]]
            registry = study["registry"]
            if first_registry is None:
                first_registry = registry
            else:
                check_placement_registry(registry, first_registry, (*location, "registry"), "the first study")
            if registry["demands"] != names:
                raise Invalid((*location, "registry", "demands"), "registry differs from the ordered demands")
            _leaf_rows(registry["leaves"], roster, (*location, "registry", "leaves"))
            scopes = [(row["kind"], row["address"]) for row in registry["scopes"]]
            if scopes != sorted(set(scopes), key=lambda key: (key[0], address_order(key[1]))):
                raise Invalid(
                    (*location, "registry", "scopes"), "scopes must be distinct and in address order"
                )
            if len(registry["scope_of"]) != len(names) or any(
                index >= len(scopes) for index in registry["scope_of"]
            ):
                raise Invalid(
                    (*location, "registry", "scope_of"), "each demand needs a scope from the roster"
                )
            placement_columns = _PlacementColumns(
                registry, None if "drawn_scales" in result else resolved, amount(answer["q"])
            )
        if not study["cases"]:
            raise Invalid((*location, "cases"), "study has no base case")
        weight: Fraction = Fraction()
        control_counts: _PlacementCounts | None = None
        control_down: frozenset[str] = frozenset()
        for j, case in enumerate(study["cases"]):
            at = (*location, "cases", j)
            if case["index"] != j:
                raise Invalid((*at, "index"), f"expected case index {j}")
            coordinates[(*identity, j)] = (i, case)
            mass = amount(case.get("chance", case.get("occurrences", 0)))
            _cause_weights(case, mass, (*at, "cause_weights"))
            if "selected_loads" in case:
                _selected_loads(case, result["kind"], (*at, "selected_loads"))
            if "chance" in case and not 0 <= mass <= 1:
                raise Invalid((*at, "chance"), "chance is outside [0, 1]")
            weight += mass
            eligible = j == 0 or mass > 0
            if verdict and eligible:
                if "failed" in case:
                    raise Invalid((*at, "failed"), "a verdict needs a measured eligible case")
            names = roster
            if result["kind"] == "placement" and "failed" not in case:
                assert placement_columns is not None
                control = study["cases"][0]
                registry = study["registry"]
                q = amount(answer["q"])
                down = placement_columns.endpoints.intersection(case["down"]["nodes"])
                if (
                    control_counts is not None
                    and down == control_down
                    and case["rows"].shares_counts(control["rows"])
                    and case["demands"].shares_counts(control["demands"])
                ):
                    counts = control_counts
                else:
                    counts = placement_columns.counts(case, down) or _placement_counts(
                        case, None if "drawn_scales" in result else resolved, q, registry, at
                    )
                    if j == 0:
                        control_counts = counts
                        control_down = down
                _placed_case(case, registry, counts, q, at)
            elif result["kind"] == "replay" and "demands" in case:
                names = _roster(case["demands"], (*at, "demands"))
                if names != roster:
                    raise Invalid((*at, "demands"), "case demands differ from the answer roster")
                _replayed(case, at)
            if "history" in case:
                _search(case, amount(answer["q"]), at)
                _leaf_rows(case.get("rows", []), roster, (*at, "rows"))
                for k, probe in enumerate(case.get("probe_rows", ())):
                    _leaf_rows(probe["rows"], roster, (*at, "probe_rows", k, "rows"))
            if result["kind"] == "max_scale":
                _scale_offer(case, asked, at)
            if "digest_check" in case:
                check = case["digest_check"]
                if check["actual_view"] != digest or check["verified"] != (check["recorded_view"] == digest):
                    raise Invalid((*at, "digest_check"), "replay verification contradicts the view digests")
                for k, pair in enumerate(case["pairs"]):
                    if pair["demand"] not in names:
                        raise Invalid((*at, "pairs", k, "demand"), "pair demand is missing from its roster")
            if loss_bounds and eligible:
                loss_breaks.extend(
                    ((*identity, j), *entry) for entry in _loss_breaks(case, loss_bounds, amount(answer["q"]))
                )
            filled = _utilization_break(case, utilization, amount(answer["q"]), at)
            if filled is not None and eligible:
                fill_breaks.append(((*identity, j), *filled, utilization))
            for name, value in _delay_breaks(case, at, groups, delay_limit, eligible, "time_unit" in result):
                assert delay_limit is not None
                delay_breaks.append(((*identity, j), name, value, delay_limit))
            if result["kind"] == "max_scale" and eligible:
                factor = case.get("scale")
                scales.append((case.get("stop_reason"), None if factor is None else amount(factor)))
            if result["kind"] != "max_scale" and case.get("failed", {}).get("kind") == "search":
                raise Invalid((*at, "failed", "kind"), "only a max_scale case fails its search")
            for k, pair in enumerate(case.get("pairs", ()) if result["kind"] == "max_flow" else ()):
                pair_at = (*at, "pairs", k)
                _delivery_counts(pair["result"], (*pair_at, "result"))
                sources = set(cast(list[str], pair["sources"]))
                destinations = set(cast(list[str], pair["destinations"]))
                if len(sources) != len(pair["sources"]) or len(destinations) != len(pair["destinations"]):
                    raise Invalid(pair_at, "capacity pair ends must be distinct")
                if sources != destinations:
                    _placed(_definition("Delivery"), pair["result"], (*pair_at, "result"))
                    for field in (
                        "edge_flows",
                        "edge_reservations",
                        "residual",
                        "min_cut",
                        "saturated_boundary_edges",
                    ):
                        if field in pair:
                            _placed(_row_field(field), pair[field], (*pair_at, field))
                    if "cost_distribution" in pair:
                        at = (*pair_at, "cost_distribution")
                        _placed(_definition("CapacityCostDistribution"), pair["cost_distribution"], at)
                    for field in ("loads", "shortfall_units"):
                        reading = cast(object, pair.get(field))
                        if isinstance(reading, Mapping) and isinstance(
                            cast(Mapping[str, object], reading).get("unavailable"), str
                        ):
                            raise Invalid(
                                (*pair_at, field), "only a diagonal pair has this inapplicable output"
                            )
                    continue
                for field in (
                    "requested_units",
                    "offered_units",
                    "unadmitted_units",
                    "admitted_units",
                    "delivered_units",
                    "source_drop_units",
                    "edge_drop_units",
                    "total_cost",
                ):
                    if pair["result"][field] not in (0, None):
                        raise Invalid(
                            (*pair_at, "result", field),
                            "a diagonal pair has zero capacity and no nonzero delivery data",
                        )
                for record, record_at, fields in (
                    (
                        pair,
                        pair_at,
                        (
                            "loads",
                            "edge_flows",
                            "edge_reservations",
                            "residual",
                            "min_cut",
                            "saturated_boundary_edges",
                            "cost_distribution",
                            "shortfall_units",
                        ),
                    ),
                    (
                        pair["result"],
                        (*pair_at, "result"),
                        (
                            "by_source",
                            "by_tunnel",
                            "plan",
                            "edge_drops",
                            "call_edge_drops",
                            "call_delivered_units",
                            "call_undelivered_units",
                            "call_source_drop_units",
                            "delivery_delta_units",
                        ),
                    ),
                ):
                    for field in fields:
                        if field in record and record[field] != {"unavailable": "inapplicable"}:
                            raise Invalid((*record_at, field), "a diagonal pair has no such measurement")
        expected_weight = 1 if study["kind"] == "exact" else study["iterations"]
        if weight != expected_weight:
            raise Invalid((*location, "cases"), f"case weights must total {expected_weight}")
    if result["kind"] == "max_scale":
        actual = result["scale"]
        try:
            expected = least_scale(scales)
        except NoLimit as error:
            raise Invalid((*here, "result", "scale"), str(error)) from None
        if (None if actual is None else amount(actual)) != expected:
            raise Invalid((*here, "result", "scale"), "answer scale must be the least judged case scale")
    has_loads = any(
        "most_loaded_wires" in case
        or any("loads" in row for field in ("scopes", "pairs") for row in case.get(field, ()))
        for _, case in coordinates.values()
    )
    if has_loads != ("load_basis" in answer):
        raise Invalid((*here, "load_basis"), "write the traffic basis exactly when the answer carries loads")
    violations: list[Object] = answer.get("violations", [])
    if "verdict" in answer and bool(violations) != (answer["verdict"] == "violated"):
        raise Invalid((*here, "violations"), "breaks must agree with the verdict")
    previous = (-1, -1, -1)
    used: set[object] = set()
    stated_delay: list[tuple[object, object, ExactOrBounds, Fraction]] = []
    stated_loss: list[tuple[object, ...]] = []
    stated_fill: list[tuple[object, ...]] = []
    for i, witness in enumerate(violations):
        at = (*here, "violations", i)
        case_index = witness["case"]
        key = _freeze(witness["state"]), witness["study"], case_index
        match = coordinates.get(key)
        if match is None or "failed" in match[1]:
            raise Invalid(at, "violation must name a measured case of this answer")
        measured = match[1]
        if case_index != 0 and not amount(measured.get("chance", measured.get("occurrences", 0))):
            raise Invalid(at, "violation must name an eligible case")
        limits = _exact_or_bounds(witness["value"]), amount(witness["limit"])
        if witness["bound"] in LOSS_BOUNDS:
            stated_loss.append((key, witness["bound"], witness.get("key"), *limits))
        elif witness["bound"] == "max_delay":
            stated_delay.append((key, witness.get("key"), *limits))
        else:
            stated_fill.append((key, direction_key(witness["edge"]), *limits))
        order = match[0], case_index, QUESTION_LIMITS.index(witness["bound"])
        if order < previous:
            raise Invalid(at, "violations are not in the order of studies, cases and limits")
        witness_key = _violation(witness, at)
        if witness_key in used:
            raise Invalid(at, "duplicate violation")
        used.add(witness_key)
        previous = order
    if stated_loss != loss_breaks:
        raise Invalid((*here, "violations"), "loss violations disagree with the measured losses")
    if stated_fill != fill_breaks:
        raise Invalid(
            (*here, "violations"), "utilization violations disagree with the fullest directions of the cases"
        )
    if stated_delay != delay_breaks:
        raise Invalid((*here, "violations"), "delay violations disagree with the measured delay counts")


def _directions(links: Object) -> dict[tuple[str, str, str | None], int] | None:
    readings: dict[tuple[str, str, str | None], int] = {}
    for link, entry in links.items():
        if isinstance(entry, dict):
            for sender, units in cast(Object, entry).items():
                readings[link, sender, None] = units
        else:
            for direction in cast(list[Object], entry):
                key = link, direction["from"], direction["to"]
                if key in readings:
                    return None
                readings[key] = direction["units"]
    return readings


def _agree_directions(left: Object, right: Object, *, wrapped: bool) -> bool:
    # "unavailable" can also be a model link address. Only the string is a marker.
    if isinstance(left.get("unavailable"), str) or isinstance(right.get("unavailable"), str):
        return left == right
    a = _directions(left["links"] if wrapped else left)
    b = _directions(right["links"] if wrapped else right)
    return (
        a is not None
        and a == b
        and (
            not wrapped
            or "pool_ingress" not in left
            or "pool_ingress" not in right
            or left["pool_ingress"] == right["pool_ingress"]
        )
    )


def _agree_rows(first: list[Object], second: list[Object]) -> bool:
    if len(first) != len(second):
        return False
    for a, b in zip(first, second, strict=True):
        # Only the row, the delivery, and the directional wrapper have optional readings.
        for field in a.keys() & b.keys():
            if field == "result":
                left, right = a[field], b[field]
                if any(left[key] != right[key] for key in left.keys() & right.keys()):
                    return False
            elif field in {"edge_flows", "edge_reservations", "residual"}:
                if not _agree_directions(a[field], b[field], wrapped=field != "residual"):
                    return False
            elif a[field] != b[field]:
                return False
    return True


def _totals(raw: Object) -> PlacementTotals:
    return PlacementTotals(
        raw["reference_request_units"],
        raw["delivered_units"],
        raw["unadmitted_units"],
        raw["source_drop_units"],
        raw["edge_drop_units"],
        raw["reference_shortfall_units"],
        amount(raw["delivery_ratio"]),
        raw["feasible"],
    )


def _probe(raw: Object) -> ScaleProbe:
    totals, refusal, failure = raw["totals"], raw["range_refusal"], raw["failure"]
    return ScaleProbe(
        raw["index"],
        amount(raw["scale"]),
        raw["outcome"],
        None if totals is None else _totals(totals),
        None
        if refusal is None
        else RangeRefusal(
            refusal["label"],
            refusal["reason"],
            refusal["message"],
            amount(refusal["value"]),
            amount(refusal["q"]),
            refusal["units"],
        ),
        None
        if failure is None
        else ForwardingFailure(failure["kind"], failure["message"], failure["in_source"]),
    )


def _scale_offer(case: Object, asked: Fraction | int, at: PathKey) -> None:
    """A case offers or excuses all that the demands ask. Every multiple fits only if it offers nothing."""
    offered, excused = amount(case["offer"]["offered"]), amount(case["offer"]["excused"])
    if offered + excused != asked:
        raise Invalid((*at, "offer"), f"a case offers or excuses the whole resolved rate of {asked}")
    stop = case.get("stop_reason")
    if offered and stop == "unbounded" or not offered and stop in ("resolution", "offer_range"):
        raise Invalid((*at, "offer", "offered"), f"stop {stop!r} contradicts an offer of {offered}")
    totals = (probe["totals"] for probe in case["history"])
    if not offered and any(units is not None and units["reference_request_units"] for units in totals):
        raise Invalid((*at, "offer", "offered"), "a probe asks for units, and the case offers nothing")


def _search(case: Object, q: Fraction, at: PathKey) -> None:
    """Check a case's search as an attached result's, short of what only the model can compute."""
    probes = tuple(_probe(probe) for probe in case["history"])
    bound = case["bound"]
    search = ScaleSearch(
        case["stop_reason"], case["best_probe"], probes, bound=None if bound is None else amount(bound)
    )
    factor = None if case["scale"] is None else amount(case["scale"])
    try:
        check_search(
            search,
            factor,
            q,
            totals=_totals(case["totals"]) if "totals" in case else None,
            placement="rows" in case,
            demand=None,
        )
    except SearchRefusal as error:
        raise Invalid((*at, *error.path), str(error)) from None
    for j, probe in enumerate(case["history"]):
        if probe["totals"] is not None:
            _check_totals(probe["totals"], (*at, "history", j, "totals"))
    # A published best probe carries its placement.
    if search.best_probe is not None and ("rows" not in case or "totals" not in case):
        raise Invalid(at, "the best probe's placement needs its rows and totals")
    down = frozenset[str](case["down"]["nodes"])
    if "rows" in case:
        _placed_rows(case["rows"], down, (*at, "rows"))
        _placed_totals(case["rows"], case["totals"], (*at, "totals"))
        _placed_loads(case, q, at)
    elif "scopes" in case:
        raise Invalid((*at, "scopes"), "a case without a scale has no placement and no loads")
    seen: set[int] = set()
    for j, row in enumerate(case.get("probe_rows", ())):
        i: int = row["index"]
        if i >= len(probes):
            raise Invalid((*at, "probe_rows", j, "index"), "no probe at this index")
        if i == search.best_probe and not _agree_rows(case["rows"], row["rows"]):
            raise Invalid((*at, "probe_rows", j), "retained rows disagree with the best placement")
        if i in seen or probes[i].outcome not in {"feasible", "infeasible", "below_resolution"}:
            raise Invalid((*at, "probe_rows"), "probe rows must identify distinct measured probes")
        totals = case["history"][i]["totals"]
        _placed_rows(row["rows"], down, (*at, "probe_rows", j, "rows"))
        _placed_totals(row["rows"], totals, (*at, "history", i, "totals"))
        seen.add(i)


def _selected_loads(case: Object, kind: str, path: PathKey) -> None:
    if kind not in {"placement", "max_scale"}:
        raise Invalid(path, "selected loads need a measured placement")
    readings = case["selected_loads"]
    if isinstance(readings, dict):
        return
    if "failed" in case or "rows" not in case:
        raise Invalid(path, "selected loads need a measured placement")
    names = [(row["scope"]["kind"], row["scope"]["address"]) for row in readings]
    if len(set(names)) != len(names):
        raise Invalid(path, "selected load scopes must be distinct")
    if "scopes" in case:
        scopes = [(row["scope"]["kind"], row["scope"]["address"]) for row in case["scopes"]]
        if names != scopes or any("loads" in row for row in case["scopes"]):
            raise Invalid(path, "selected loads must correspond to the placement's scopes")
        if kind == "placement":
            for i, (reading, scope) in enumerate(zip(readings, case["scopes"], strict=True)):
                if reading["loads"] and scope["offered_units"] == 0:
                    raise Invalid((*path, i, "loads"), "a scope with no offered units carries no load")


def _cause_weights(case: Object, mass: Fraction, path: PathKey) -> None:
    total = Fraction()
    previous: tuple[int, ...] | None = None
    for i, group in enumerate(case["cause_weights"]):
        indices = tuple(group["causes"])
        if indices != tuple(sorted(set(indices))) or (previous is not None and indices <= previous):
            raise Invalid((*path, i, "causes"), "cause sets and their indices must be sorted and distinct")
        if indices and indices[-1] >= len(case["causes"]):
            raise Invalid((*path, i, "causes"), "cause index is outside the case's causes")
        previous = indices
        numerator, denominator = map(decimal_integer, group["weight"].split("/"))
        if gcd(numerator, denominator) != 1 or ("occurrences" in case and denominator != 1):
            raise Invalid((*path, i, "weight"), "expected a reduced fraction or a whole occurrence count")
        total += Fraction(numerator, denominator)
    if total != mass:
        raise Invalid(path, "cause weights must sum to the case's weight")


def answers_version() -> str:
    """The version of the answers documents that this package reads and writes."""
    return cast(str, _schema()["properties"]["schema"]["const"])


def build_answers(document: Mapping[str, object], *, model: Model | None = None) -> Object:
    """Check a program's own answers document and return a copy. Exact numbers keep their written form.

    With the `model` that the answers are for, all that its questions fix must be the same in the answers: the
    studies and cases, the ends of rows and pairs, names, units, scales, limits and capacities.
    """
    data = cast(Object, _plain(document))
    check_answers(data, model)
    return data


def check_answers(
    data: Object,
    model: Model | None,
    requests: Sequence[Request] | None = None,
    *,
    captures_bound: bool = False,
) -> None:
    """Refuse a document whose form is wrong, or whose readings disagree with each other or the `model`.

    `requests` are those that its answers were made for, in the same order, if they are at hand.
    `captures_bound` permits freshly projected snapshots to use the table parts already bound to the model.
    """
    version = answers_version()
    if data.get("schema", version) != version:
        raise Invalid(
            ("schema",),
            f"the document is {data['schema']!r}, and this NetLab-Model reads {version!r} only",
        )
    from ._placement_document import answer_view

    checks = _capture_checks.set({} if captures_bound else None)
    try:
        _document_check()(data)
    finally:
        _capture_checks.reset(checks)
    asked = None
    if model is not None:
        from ._answers_model import answer_requests

        asked = answer_requests(model, data, requests)
    viewed: list[Object] = []
    digest: str = data["provenance"]["view_digest"]
    needed = {"netlab-model"}
    questions: set[str] = set()
    document_digest: str | None = None
    for i, answer in enumerate(data["answers"]):
        here: PathKey = ("answers", i)
        if answer["question"] in questions:
            raise Invalid((*here, "question"), "duplicate question")
        questions.add(answer["question"])
        if amount(answer["q"]) <= 0:
            raise Invalid((*here, "q"), "quantum must be positive")
        if (solver := answer["solver"]) == "netgraph":
            needed.update(("ngraph", "netgraph-core"))
        elif solver == "netlab-sim":
            needed.add("netlab-sim")
        answer = answer_view(answer, here=here)
        viewed.append(answer)
        result = answer["result"]
        if solver == "netlab-sim":
            document_digest = _time_answer(
                answer,
                digest,
                here,
                document_digest,
                captures_bound=captures_bound,
                request=None if asked is None else asked[i],
            )
        else:
            report = answer["units_report"]
            if "q" in report and amount(report["q"]) != amount(answer["q"]):
                raise Invalid((*here, "units_report", "q"), "units report quantum differs from answer")
            _units_bounds(report, (*here, "units_report"))
            _static(answer, result, digest, here)
    if needed != data["provenance"]["versions"].keys():
        raise Invalid(("provenance", "versions"), f"expected exactly {', '.join(sorted(needed))}")
    if model is not None and asked is not None:
        from ._answers_model import check_model

        check_model(model, {**data, "answers": viewed}, asked)


def check_prepared_time_answer(request: Request, document: Object) -> None:
    """Check the finished document that `prepare_time_answer` returned, before it is used or written."""
    try:
        check_answers(document, request.model, (request,), captures_bound=True)
    except Invalid as error:
        raise time_document_refusal(request.question, error) from error


def read_answers(path: str | PathLike[str], *, model: Model | None = None) -> Object:
    """Read a JSON answers document and check it as `build_answers` does."""
    data = json.loads(
        Path(path).read_text(encoding="utf-8"), object_pairs_hook=_pairs, parse_int=decimal_integer
    )
    return build_answers(data, model=model)

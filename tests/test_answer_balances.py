"""Change each count of a ready document that the other counts determine, and expect a refusal."""

import json
from collections.abc import Iterator
from copy import deepcopy
from fractions import Fraction
from typing import Any, cast

import pytest
from _placement_rows import rows, with_rows
from test_answers_contract import case
from test_answers_path_cost import placement
from test_fullest_direction import _document as replay  # pyright: ignore[reportPrivateUsage]

import netlab_model as n

_COUNTS = {
    "requested_units",
    "admitted_units",
    "unadmitted_units",
    "offered_units",
    "delivered_units",
    "excused_units",
    "dropped_units",
    "source_drop_units",
    "edge_drop_units",
    "lost_capacity_units",
    "lost_path_units",
    "reference_request_units",
    "reference_shortfall_units",
    "delivery_ratio",
    "feasible",
    "declared",
    "resolved",
    "discarded",
    "load_units",
    "units",
}


def _places(value: Any, path: tuple[str | int, ...] = ()) -> Iterator[tuple[str | int, ...]]:
    if isinstance(value, dict):
        for key, item in cast(dict[str, Any], value).items():
            if key in ("edge_flows", "loads"):
                yield from ((*path, key, link, end) for link, ends in item.items() for end in ends)
            elif key in _COUNTS and isinstance(item, int | str):
                yield *path, key
            else:
                yield from _places(item, (*path, key))
    elif isinstance(value, list):
        for i, item in enumerate(cast(list[Any], value)):
            yield from _places(item, (*path, i))


def _changed(value: Any) -> object:
    if isinstance(value, bool):
        return not value
    raised = Fraction(value) + 1
    return int(raised) if raised.denominator == 1 else str(raised)


def _placement_with_flows() -> dict[str, Any]:
    document = placement()
    q = Fraction(document["answers"][0]["q"])
    cases = rows(document)
    for measured in cases:
        (scope,) = measured["scopes"]
        measured["edge_flows"] = {
            link: {end: int(Fraction(load) / q) for end, load in ends.items()}
            for link, ends in scope["loads"].items()
        }
    return with_rows(document, cases)


@pytest.mark.parametrize("make", [_placement_with_flows, replay])
def test_a_count_that_the_others_contradict_is_refused(make: Any) -> None:
    document = make()
    n.build_answers(document)
    result = deepcopy(document["answers"][0]["result"])
    result["studies"][0]["cases"] = rows(document)
    places = [place for place in _places(result) if place[-1] != "limit"]
    assert len(places) > 15
    accepted: list[tuple[str | int, ...]] = []
    for place in places:
        bad = deepcopy(document)
        measured = deepcopy(result)
        holder = measured
        for key in place[:-1]:
            holder = holder[key]
        holder[place[-1]] = _changed(holder[place[-1]])
        try:
            bad["answers"][0]["result"] = measured
            n.build_answers(with_rows(bad, measured["studies"][0]["cases"]))
        except ValueError:
            continue
        accepted.append(place)
    assert not accepted, json.dumps(accepted[:5])


def test_the_refusal_names_the_count_and_the_rule() -> None:
    document = placement()
    case(document)["totals"]["source_drop_units"] += 1
    with pytest.raises(
        ValueError, match=r"cases/0/totals/source_drop_units: source drop units disagree with the rows"
    ):
        n.build_answers(document)

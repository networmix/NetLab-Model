"""Drawn failures follow `random.Random` value by value, however many elements a set has."""

from collections import Counter
from decimal import FloatOperation, localcontext
from fractions import Fraction
from math import inf, log
from random import Random
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import numpy as np
import pytest

import netlab_model as n
from netlab_model._random import log_weight, seeded_stream
from netlab_model._studies import _DrawRule  # pyright: ignore[reportPrivateUsage]


def _model(failure: dict[str, Any], count: int = 40, **question: object) -> n.Model:
    return n.build_model(
        {
            "units": {"time": "s"},
            "physical": {
                f"c{i}": {"length": 1 + i % 7, "time_to_repair": {"mean": 1 + i, "distribution": "constant"}}
                for i in range(count)
            },
            "rules": [
                {
                    "physical": "**",
                    "set": {"time_to_failure": {"mean": 100, "distribution": "exponential"}},
                }
            ],
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 9}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
            "failures": {"cut": {"physical": "**", **failure}},
            "questions": {
                "q": {
                    "type": "placement",
                    "demands": "d",
                    "failures": "cut",
                    "iterations": 300,
                    "seed": 5,
                    **question,
                }
            },
        }
    )


def _drawn(model: n.Model) -> Counter[frozenset[str]]:
    """How often each set of elements failed together."""
    (study,) = n.ask(model, "q").studies
    found: Counter[frozenset[str]] = Counter()
    for causes, weights in zip(study.cases.causes, study.cases.cause_weights, strict=True):
        for group, weight in weights:
            rows = [cast(int, causes[i][1][2]) for i in group]
            found[frozenset(model.physical.addresses[row] for row in rows)] += int(weight)
    return found


@pytest.mark.parametrize("probability", [0, 1, 0.1, 1e-9, "steady_state"])
def test_each_element_compares_its_own_value_with_its_chance(probability: float | str) -> None:
    model = _model({"probability": probability})
    names = model.physical.addresses
    if isinstance(probability, str):
        repair = {name: 1 + int(name[1:]) for name in names}
        chances = [Fraction(repair[name], 100 + repair[name]) for name in names]
    else:
        chances = [Fraction(str(probability))] * len(names)
    expected: Counter[frozenset[str]] = Counter()
    for draw in range(300):
        stream = seeded_stream((5, draw))
        stream.random()  # The mode of the study.
        expected[
            frozenset(name for name, chance in zip(names, chances, strict=True) if stream.random() < chance)
        ] += 1
    assert _drawn(model) == expected


def test_a_chance_equal_to_the_drawn_value_does_not_fail() -> None:
    values = [stream.random() for stream in [Random(3)] for _ in range(4)]
    tiny = Fraction(1, 2**80)
    chances = (Fraction(values[0]), Fraction(values[1]) + tiny, Fraction(values[2]) - tiny, Fraction(1))
    pick = _pick(4, chances=chances)
    stream = Random(3)
    assert _DrawRule.from_pick(pick).select(stream) == (1, 3)
    # The next set of the draw goes on where this one stopped.
    after = Random(3)
    for _ in range(4):
        after.random()
    assert stream.random() == after.random()


def _pick(size: int, **fields: object) -> Any:
    return SimpleNamespace(
        **{"pool": range(size), "pick": "any", "amount": 1, "chances": None, "weights": None, **fields}
    )


@pytest.mark.parametrize("amount", [0, 1, 3])
@pytest.mark.parametrize("law", ["equal", "lengths", "zeros", "beyond floats"])
def test_a_weighted_pick_takes_the_least_scores(amount: int, law: str) -> None:
    laws: dict[str, list[int | float | Fraction]] = {
        "equal": [1] * 200,
        "lengths": [0.5 + i % 9 for i in range(200)],
        "zeros": [i % 3 for i in range(200)],
        "beyond floats": [Fraction(10) ** (i % 5 * 200 - 400) for i in range(200)],
    }
    weights = tuple(laws[law])
    rule = _DrawRule.from_pick(_pick(200, amount=amount, weights=weights))
    for seed in range(100):
        stream, reference = Random(seed), Random(seed)
        scores = [
            (log(-log(value)) - log_weight(weight) if (value := reference.random()) else inf, i)
            for i, weight in enumerate(weights)
            if weight
        ]
        assert rule.select(stream) == tuple(sorted(i for _, i in sorted(scores)[:amount]))
        assert stream.random() == reference.random()


@pytest.mark.parametrize("shift, first", [(Fraction(1, 10**40), 1), (-Fraction(1, 10**40), 0)])
def test_a_weighted_pick_compares_a_close_pair_with_50_digits(shift: Fraction, first: int) -> None:
    # log(1/4) is twice log(1/2), so 1/2 and 1/4 tie at the weights 1 and 2. Floats cannot see the shift.
    rule = _DrawRule.from_pick(_pick(2, weights=(1, 2 + shift)))
    stream = Mock()
    stream.randbytes.return_value = b"".join(
        word.to_bytes(4, "little") for upper in (1 << 26, 1 << 25) for word in (upper << 5, 0)
    )
    # The precision that the caller has set for decimals plays no part.
    with localcontext(prec=3):
        assert rule.select(stream) == (first,)


def test_a_weighted_pick_runs_where_the_caller_forbids_floats_in_decimals() -> None:
    # Draw 0 of seed 2, after its number for the mode. Its scores are close enough to be compared as decimals.
    stream = seeded_stream((2, 0))
    stream.random()
    rule = _DrawRule.from_pick(_pick(2, weights=(1, 0.9361178025)))
    with localcontext() as context:
        context.traps[FloatOperation] = True
        assert rule.select(stream) == (1,)


def test_a_weighted_pick_does_not_depend_on_the_last_digits_of_a_logarithm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    weights = tuple(Fraction(1 + i % 5, 7) * Fraction(10) ** (i % 3 * 10) for i in range(300))

    def draws() -> list[tuple[int, ...]]:
        rule = _DrawRule.from_pick(_pick(300, amount=5, weights=weights))
        return [rule.select(Random(seed)) for seed in range(300)]

    expected = draws()
    exact: Any = np.log
    noise: Any = np.random.default_rng(1)

    def rough(values: Any) -> Any:
        found = exact(values)
        return found * (1 + 1e-12 * noise.uniform(-1, 1, found.shape))

    monkeypatch.setattr(np, "log", rough)
    assert draws() == expected


def test_a_weighted_pick_reads_weights_below_the_normal_floats() -> None:
    # As floats, both weights are the smallest positive one, and the first would win at equal numbers.
    rule = _DrawRule.from_pick(_pick(2, weights=(Fraction(3, 10**324), Fraction(6, 10**324))))
    stream = Mock()
    stream.randbytes.return_value = (1 << 31).to_bytes(4, "little").join([b"", bytes(4), bytes(4)])
    assert rule.select(stream) == (1,)

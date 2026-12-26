"""Laws and seeded draws shared by Model studies."""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from math import exp, gamma, isfinite, log, log1p
from random import Random
from statistics import NormalDist
from sys import float_info
from typing import Literal, cast

from ._integer_text import model_number
from ._records import Number, RecordValue, Refused

Distribution = Literal["exponential", "constant", "lognormal", "weibull"]
Exact = int | Fraction
Seed = int | tuple[Literal["gate"], int]

_NORMAL = NormalDist()


@dataclass(frozen=True, slots=True)
class Law:
    """An arithmetic mean and a distribution, with shape for Weibull or sigma for lognormal."""

    mean: Number
    distribution: Distribution
    parameter: Number | None


def distribution_parameter(
    fields: Mapping[str, RecordValue],
    family: Distribution,
    refusal: Callable[[str, str, str], Refused],
) -> Exact | None:
    """Read the parameter that belongs to the distribution, after scalar validation."""
    parameter = None
    for key, distribution in (("shape", "weibull"), ("sigma", "lognormal")):
        if family == distribution:
            if key not in fields:
                raise refusal("missing-fact", f"write {key} for {family}", key)
            parameter = model_number(cast(Number, fields[key]))
        elif key in fields:
            raise refusal("rule-refused", f"{key} is only for {distribution}, not {family}", key)
    return parameter


def gate_seed(seed: int) -> Seed:
    """The root of the draws of a question asked on a run's state: whatever the seeds, no run shares it."""
    return "gate", seed


def seeded_stream(key: tuple[Seed, int] | tuple[Seed, int, tuple[str, ...]]) -> Random:
    """Encode the seed, index and any element identity as a compact UTF-8 JSON array."""
    return Random(json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode())


def draw_value(law: Law, stream: Random) -> float:
    """Draw a value; a constant or zero mean leaves the stream untouched."""
    mean = float(law.mean)
    if not isfinite(mean) or law.mean > 0 and not mean:
        raise ValueError("unrepresentable mean")
    if law.distribution == "constant" or not mean:
        return mean
    uniform = stream.random()
    while not uniform:
        uniform = stream.random()
    if law.distribution == "lognormal":
        assert law.parameter is not None
        sigma = float(law.parameter)
        return exp(log(mean) - sigma * sigma / 2 + sigma * _NORMAL.inv_cdf(uniform))
    e = -log1p(-uniform)
    if law.distribution == "weibull":
        assert law.parameter is not None
        shape = float(law.parameter)
        return (mean / gamma(1 + 1 / shape)) * e ** (1 / shape)
    return e * mean


def log_weight(weight: Number) -> float:
    """The logarithm of a positive weight, also of one outside the range of binary64."""
    try:
        if weight >= float_info.min:
            return log(weight)
    except OverflowError:
        pass
    # Below its normal range binary64 has few digits left, so the exact fraction is used there too.
    ratio = Fraction(model_number(weight))
    return log(ratio.numerator) - log(ratio.denominator)

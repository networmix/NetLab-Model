"""Seed the random streams used by studies."""

import json
from math import exp
from random import Random
from statistics import NormalDist

_NORMAL = NormalDist()


def seeded_stream(key: tuple[int, int] | tuple[int, int, tuple[str, ...]]) -> Random:
    """Encode the seed, index and any element identity as a compact UTF-8 JSON array."""
    return Random(json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode())


def unit_lognormal(stream: Random, sigma: float) -> float:
    """Draw a lognormal number of mean one, where sigma is the standard deviation of its logarithm."""
    uniform = stream.random()
    while not uniform:
        uniform = stream.random()
    return exp(sigma * _NORMAL.inv_cdf(uniform) - sigma * sigma / 2)

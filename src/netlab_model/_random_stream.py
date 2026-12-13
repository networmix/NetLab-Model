"""Seed the random streams used by studies."""

import json
from random import Random


def seeded_stream(key: tuple[int, int] | tuple[int, int, tuple[str, ...]]) -> Random:
    """Encode the seed, index and any element identity as a compact UTF-8 JSON array."""
    return Random(json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode())

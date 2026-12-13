"""Check the stored values of a build and the first read and write of its document.

Run with python -m workloads.build_values PATH_TO_STUDY_JSON.
"""

from __future__ import annotations

import json
import marshal
import sys
from collections.abc import Mapping
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import numpy as np

import netlab_model as n
from netlab_model._columns import PlaceTable
from netlab_model._stored import _inventory  # pyright: ignore[reportPrivateUsage]


def digest(*parts: bytes) -> str:
    """Frame the parts so that changing a boundary also changes the hash."""
    result = sha256()
    for part in parts:
        result.update(len(part).to_bytes(8, "little"))
        result.update(part)
    return result.hexdigest()


class StoredValues:
    """Hash each field by value, independent of object sharing, with caches excluded."""

    def __init__(self) -> None:
        self.classes = _inventory()[0]
        self.memo: dict[int, str] = {}

    def fields(self, obj: object) -> dict[str, str]:
        spec = self.classes[type(obj).__name__]
        assert type(obj) is spec.cls
        result: dict[str, str] = {}
        for name in spec.values:
            if name in spec.snapshot:
                assert isinstance(obj, n.Model)
                item = obj._statement_snapshot()  # pyright: ignore[reportPrivateUsage]
            elif isinstance(obj, PlaceTable) and name == "paths":
                item = tuple(obj.paths)
            elif name == "_attr_bundles":
                item = tuple(getattr(obj, name))
            else:
                item = getattr(obj, name)
            if name == "data" and isinstance(item, bytes) and not getattr(obj, "producer", False):
                result[name] = digest(b"y", item)
            else:
                result[name] = self.value(item)
        return result

    def value(self, value: object) -> str:
        if value is None:
            return digest(b"n")
        if isinstance(value, str):
            return digest(b"s", value.encode())
        if isinstance(value, bool):
            return digest(b"b", b"1" if value else b"0")
        if isinstance(value, int):
            return digest(b"i", str(value).encode())
        if isinstance(value, float):
            return digest(b"f", repr(value).encode())
        if isinstance(value, Fraction):
            return digest(b"q", f"{value.numerator}/{value.denominator}".encode())
        if isinstance(value, bytes):
            # Producer sources and statement snapshots are marshalled. Reference
            # numbers in the encoding can differ for equal input values.
            return digest(b"Y", repr(marshal.loads(value)).encode())
        if isinstance(value, tuple):
            return digest(b"t", *(self.value(item).encode() for item in cast(tuple[object, ...], value)))
        if isinstance(value, range):
            return digest(b"r", repr((value.start, value.stop, value.step)).encode())
        if isinstance(value, (dict, MappingProxyType)):
            pairs = cast(Mapping[object, object], value).items()
            tag = b"d" if isinstance(value, dict) else b"m"
            return digest(
                tag, *(digest(self.value(k).encode(), self.value(v).encode()).encode() for k, v in pairs)
            )
        if isinstance(value, np.ndarray):
            # A column can issue temporary views whose object IDs are reused.
            array = cast(np.ndarray[Any, np.dtype[Any]], value)
            assert not array.dtype.hasobject
            return digest(b"a", array.dtype.str.encode(), repr(array.shape).encode(), array.tobytes())
        identity = id(value)
        if identity not in self.memo:
            parts = [b"o", type(value).__name__.encode()]
            for name, child in self.fields(value).items():
                parts.extend((name.encode(), child.encode()))
            self.memo[identity] = digest(*parts)
        return self.memo[identity]


def written_digest(model: n.Model) -> str:
    written = n.write_model(model).encode()
    result = "sha256:" + sha256(written).hexdigest()
    assert model._answer_document_digest() == result  # pyright: ignore[reportPrivateUsage]
    return result


def subset(document: dict[str, Any], step: int) -> dict[str, Any]:
    """Keep every kth corridor and its physical dependencies, in their original order."""
    physical = document["physical"]
    corridors = [key for key in physical if key.startswith("corridor-")]
    keep = {key for key in physical if not key.startswith(("corridor-", "segment-", "access-", "junction-"))}
    for key in corridors[::step]:
        keep.add(key)
        keep.update(physical[key]["segments"])
        keep.update(end.lstrip("/") for end in physical[key]["ends"])
    for key in list(keep):
        if key.startswith(("access-", "segment-")):
            keep.update(end.lstrip("/") for end in physical[key]["ends"])
    dropped = set(corridors) - keep
    return {
        **document,
        "physical": {key: value for key, value in physical.items() if key in keep},
        "rules": [
            rule
            for rule in document["rules"]
            if not any(path.split("/")[1] in dropped for path in rule["set"].get("via", {}))
        ],
    }


def check_document(document: dict[str, Any], expected: dict[str, str]) -> None:
    model = n.build_model(document)
    snapshot = json.dumps(n.model_document(model), separators=(",", ":")).encode()
    values = {
        "document": sha256(snapshot).hexdigest(),
        "written": written_digest(model),
        "view": n.view_digest(model),
        **StoredValues().fields(model),
    }
    for field in sorted(expected.keys() | values.keys()):
        assert expected[field] == values[field], (field, expected[field], values[field])


if __name__ == "__main__":
    path = Path(sys.argv[1])
    study = json.loads(path.read_bytes())
    expectations = json.loads(Path(__file__).with_suffix(".json").read_bytes())
    for step in (23, 7, 1):
        check_document(study if step == 1 else subset(study, step), expectations[str(step)])
        print(f"Every {step} corridor(s) passed", flush=True)
    loaded = n.read_model(path)
    full = expectations["1"]
    assert (
        sha256(json.dumps(n.model_document(loaded), separators=(",", ":")).encode()).hexdigest()
        == full["document"]
    )
    assert written_digest(loaded) == full["written"]
    assert n.view_digest(loaded) == full["view"]
    print("Full model file passed", flush=True)

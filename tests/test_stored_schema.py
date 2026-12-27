"""The stored form's schema (`STORED.json`) names every class and field a model's state holds, with its home.

The walk covers every statement example that reads and every case's model that reads, by both of the shared
runner's routes, before and after selection and digest. Caches are skipped and statements are taken as their
snapshot. It fails on a class or a field
the state reaches that the schema does not name, on a value the stored form has no encoding for, and on a
mapping key that is an object of a class the schema does not make inline; and on a class or a field the schema
names that the code does not have."""

import dataclasses
import importlib
import json
from collections.abc import Iterator, Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _composition_inputs import compose_files
from test_fields_cases import _Texts  # pyright: ignore[reportPrivateUsage]

import netlab_model
from netlab_model import Model, Refused, read_model, select, view_digest
from netlab_model._columns import PackedAttributes, PackedPaths

_DATA = Path(__file__).parent / "data"
_SCHEMA = cast(dict[str, Any], json.loads(Path(netlab_model.__file__).with_name("STORED.json").read_text()))
_CLASSES = cast(dict[str, dict[str, Any]], _SCHEMA["classes"])
_HOMES = {"value", "cache", "snapshot"}
# Restored to defaults by the Model loader, outside the stored format.
_TRANSIENT = {"Model": {"_max_rows", "_unpaired_warnings"}}
_SCALARS = frozenset((type(None), bool, int, float, Fraction, str, bytes, range))
_SOURCES = [
    pytest.param("statement", "files", id="statement"),
    *(
        pytest.param(path.name, route, id=f"{path.stem}-{route}")
        for path in sorted(_DATA.glob("cases-*.yaml"))
        for route in ("files", "records")
    ),
]


def _statement_models() -> Iterator[tuple[str, Model]]:
    root = _DATA / "statement"
    for line in (_DATA / "statement-sweep.jsonl").read_text().splitlines():
        sweep = cast(dict[str, Any], json.loads(line))
        if sweep["rows"] is not None:
            names = cast(list[str], sweep["inputs"])
            yield "+".join(names), compose_files([root / name for name in names])
    yield "ladder.yaml", read_model(root / "ladder.yaml", libraries=[root / "ladder-library.yaml"])


def _case_models(name: str, route: str, directory: Path) -> Iterator[tuple[str, Model]]:
    """each case's model (its first document, with its libraries) that reads by the route"""
    for number, case in enumerate(
        cast(list[dict[str, Any]], yaml.safe_load((_DATA / name).read_text())["cases"])
    ):
        docs = (cast(list[str], case["docs"])[0], *cast(list[str], case.get("libraries", ())))
        texts = _Texts(docs, tuple(range(len(docs))), directory / str(number))
        try:
            model = texts.run(route)
        except Refused:
            continue
        yield f"{name}:{case['id']}", model


class _Walk:
    def __init__(self) -> None:
        self.problems: dict[str, str] = {}
        self._seen: set[int] = set()
        self._held: list[object] = []

    def problem(self, key: str, where: str) -> None:
        self.problems.setdefault(key, where)

    def model(self, model: Model, where: str) -> None:
        self._seen.clear()
        self._held.clear()
        self.value(model, where)

    def value(self, value: object, where: str) -> None:
        if type(value) in _SCALARS or id(value) in self._seen:
            return
        self._seen.add(id(value))
        self._held.append(value)
        if isinstance(value, np.ndarray):
            array = cast(np.ndarray[Any, np.dtype[Any]], value)
            if array.dtype.hasobject:
                self.problem(f"an array of dtype {array.dtype}", where)
        elif isinstance(value, (MappingProxyType, dict)):
            for key, item in cast(Mapping[object, object], value).items():
                self.key(key, where)
                self.value(item, f"{where}[{key!r}]")
        elif isinstance(value, (tuple, PackedPaths, PackedAttributes)):
            for index, item in enumerate(cast(Sequence[object] | PackedPaths | PackedAttributes, value)):
                self.value(item, f"{where}[{index}]")
        elif dataclasses.is_dataclass(value) and not isinstance(value, type):
            self.object(value, where)
        else:
            self.problem(f"no encoding for a {type(value).__name__}", where)

    def key(self, key: object, where: str) -> None:
        if dataclasses.is_dataclass(key) and not isinstance(key, type):
            name = type(key).__name__
            if not _CLASSES.get(name, {}).get("inline", False):
                self.problem(f"a mapping key of {name}, a class not inline", where)
            self.value(key, f"{where} key")
        elif isinstance(key, tuple):
            for item in cast(tuple[object, ...], key):
                self.key(item, where)
        elif type(key) not in _SCALARS:
            self.problem(f"a mapping key of type {type(key).__name__}", where)

    def object(self, value: object, where: str) -> None:
        cls = type(value)
        name, module = cls.__name__, cls.__module__.rsplit(".", 1)[-1]
        spec = _CLASSES.get(name)
        if spec is None:
            self.problem(f"the class {module}.{name} is not in the schema", where)
            return
        if spec["module"] != module:
            self.problem(f"the class {name} is in {module}, the schema says {spec['module']}", where)
        homes = cast(dict[str, dict[str, str]], spec["fields"])
        for item in dataclasses.fields(cast(Any, value)):
            home = homes.get(item.name, {}).get("home")
            if home is None and item.name in _TRANSIENT.get(name, ()):
                continue
            if home is None:
                self.problem(f"the field {name}.{item.name} is not in the schema", where)
            elif home == "snapshot":
                snapshot = cast(Model, value)._statement_snapshot()  # pyright: ignore[reportPrivateUsage]
                self._held.append(snapshot)
                self.value(snapshot, f"{where}.{item.name}")
            elif home == "value":
                child: object = getattr(value, item.name)
                if isinstance(child, np.ndarray) and not item.name.startswith("_") and name != "PlaceTable":
                    # Public columns must never expose the object storing shape and dtype.
                    assert not child.flags.writeable, (name, item.name)
                    assert child is not getattr(value, item.name), (name, item.name)
                self.value(cast(object, child), f"{where}.{item.name}")


def test_the_schema_names_what_the_code_has() -> None:
    wrong: list[str] = []
    for name, spec in _CLASSES.items():
        cls = getattr(importlib.import_module(f"netlab_model.{spec['module']}"), name, None)
        if not isinstance(cls, type) or not dataclasses.is_dataclass(cls):
            wrong.append(f"{spec['module']}.{name}: no such dataclass")
            continue
        homes = cast(dict[str, dict[str, str]], spec["fields"])
        fields = {item.name for item in dataclasses.fields(cls)} - _TRANSIENT.get(name, set())
        if fields != set(homes):
            only_code, only_schema = sorted(fields - set(homes)), sorted(set(homes) - fields)
            wrong.append(f"{name}: only the code has {only_code}, only the schema {only_schema}")
        wrong.extend(
            f"{name}.{field}: home {home['home']}"
            for field, home in homes.items()
            if home["home"] not in _HOMES
        )
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(("source", "route"), _SOURCES)
def test_every_class_and_field_a_model_holds_is_in_the_schema(
    source: str, route: str, tmp_path: Path
) -> None:
    walk = _Walk()
    models = _statement_models() if source == "statement" else _case_models(source, route, tmp_path)
    count = 0
    for where, model in models:
        walk.model(model, where)
        for kind in model.kinds:
            select(model, {kind: "**"})
        try:
            view_digest(model)
        except Refused as error:
            # A readable model can have a reference with no view encoding.
            assert error.refusals[0].rule == "missing-rule", where
        walk.model(model, f"{where} after selection and digest")
        count += 1
    assert count, source
    assert not walk.problems, "\n".join(
        f"{problem} (first at {where})" for problem, where in walk.problems.items()
    )

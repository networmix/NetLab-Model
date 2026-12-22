"""A question edit has the full build's meaning and can share only read-only tables."""

import gc
import json
import marshal
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from threading import Barrier
from typing import Any
from weakref import ref

import pytest

import netlab_model as n
from netlab_model._model import _load, _source_entry, _StatementInputs  # pyright: ignore[reportPrivateUsage]


def _document() -> dict[str, Any]:
    return {
        "vars": {"step": 0.01},
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {"ab": {"ends": ["a", "b"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "failures": {"any": {"links": "**", "any": 1}},
        "questions": {
            "most": {"type": "max_scale", "demands": "d", "resolution": "$step"},
            "placed": {"type": "placement", "demands": "d", "failures": "any", "iterations": 2, "seed": 11},
        },
    }


def _full(model: n.Model, path: tuple[str, ...], value: float | int) -> n.Model:
    (source,) = model._sources  # pyright: ignore[reportPrivateUsage]
    overrides = {**dict(source.overrides), path: marshal.dumps(value)}
    changed = replace(source, overrides=tuple(overrides.items()))
    return _load([_source_entry(changed, [])], (changed,), [])


@pytest.mark.parametrize("as_file", [False, True])
def test_question_edits_match_full_build(as_file: bool) -> None:
    document = _document()
    document["questions"]["placed"]["seed"] = 11.0
    base = n.build_model(n.read_document(json.dumps(document), name="model.json") if as_file else document)
    n.write_model(base)
    seeded = base.with_seed("placed", 12)
    full_seed = _full(base, ("questions", "placed", "seed"), 12)
    edited = seeded.with_vars({"step": 0.02})
    full = _full(full_seed, ("vars", "step"), 0.02)

    for candidate, rebuilt in ((seeded, full_seed), (edited, full)):
        assert candidate.nodes is base.nodes and candidate.links is base.links
        assert rebuilt.nodes is not base.nodes
        assert candidate.places == rebuilt.places
        assert candidate.sources == rebuilt.sources
        assert n.write_model(candidate) == n.write_model(rebuilt)
        assert n.model_document(candidate) == n.model_document(rebuilt)
        assert n.view_digest(candidate) == n.view_digest(rebuilt)
        for question in candidate.questions.addresses:
            actual = n.ask(candidate, question)
            expected = n.ask(rebuilt, question)
            assert actual.scale_resolution == expected.scale_resolution
            assert tuple(study.seed for study in actual.studies) == tuple(
                study.seed for study in expected.studies
            )
    assert n.ask(edited, "most").scale_resolution == Fraction(1, 50)
    assert n.ask(seeded, "placed").studies[0].seed == 12
    written: Any = n.model_document(seeded)
    assert type(written["questions"]["placed"]["seed"]) is int
    assert written["questions"]["placed"]["seed"] == 12
    assert n.ask(base, "placed").studies[0].seed == 11


def test_overlapping_question_ranges_keep_the_full_refusal() -> None:
    document = _document()
    questions = document["questions"]
    questions["most"]["count"] = 2
    del questions["most"]["resolution"]
    questions["most[1]"] = {"resolution": "$step"}
    questions["most[1..2]"] = {"resolution": 0.01}
    base = n.build_model(document)
    with pytest.raises(n.Refused) as reference:
        _full(base, ("vars", "step"), 0.02)
    with pytest.raises(n.Refused) as edited:
        base.with_vars({"step": 0.02})
    assert edited.value.refusals == reference.value.refusals
    assert edited.value.refusals[0].rule == "stated-twice"


@pytest.mark.parametrize("shape", ["compound", "indexed"])
def test_seed_writes_only_the_questions_own_field(shape: str) -> None:
    document = _document()
    questions = document["questions"]
    placed = questions["placed"]
    if shape == "compound":
        document["vars"]["body"] = placed
        questions["placed"] = "$body"
        name = "placed"
    else:
        placed["count"] = 1
        name = "placed[1]"
        questions[name] = {"seed": placed.pop("seed")}
    base = n.build_model(document)
    with pytest.raises(n.Refused) as edited:
        base.with_seed(name, 12)
    assert edited.value.refusals[0].rule == "invalid-question"
    assert n.ask(base, name).studies[0].seed == 11


@pytest.mark.parametrize("shape", ["no questions", "rule", "group_by", "blueprint", "library"])
def test_other_consumers_assemble_again(shape: str) -> None:
    document = _document()
    libraries: list[dict[str, Any]] = []
    grouped = {"expand": {"vars": [{"s": {"questions": "placed", "group_by": "seed"}}]}}
    if shape == "no questions":
        del document["questions"]
        document["network"]["links"]["ab"]["capacity"] = "$step"
    elif shape == "rule":
        document["rules"] = [{"questions": "placed", "set": {"iterations": 2}}]
        del document["questions"]["placed"]["iterations"]
    elif shape == "group_by":
        document["network"]["nodes"]["rack"] = grouped
    elif shape == "blueprint":
        document["blueprints"] = {"Rack": grouped}
        document["network"]["nodes"]["rack"] = {"blueprint": "Rack"}
    else:
        libraries.append({"vars": document.pop("vars")})
    base = n.build_model(document, libraries)
    edited = base.with_vars({"step": 0.02})
    assert edited.nodes is not base.nodes
    if shape == "no questions":
        assert edited.links.column("capacity").value_at(0) == 0.02
    else:
        assert n.ask(edited, "most").scale_resolution == Fraction(1, 50)
    if shape in {"group_by", "blueprint"}:
        seeded = base.with_seed("placed", 12)
        assert seeded.nodes is not base.nodes
        assert list(seeded.nodes.addresses) != list(base.nodes.addresses)


def test_dropped_edits_release_their_inputs() -> None:
    base = n.build_model(_document())
    variant = base
    retired: list[ref[_StatementInputs]] = []
    for seed in range(50):
        variant = variant.with_seed("placed", seed)
        assert variant.nodes is base.nodes
        inputs = variant._edit_inputs  # pyright: ignore[reportPrivateUsage]
        assert inputs is not None
        retired.append(ref(inputs))
        del inputs
    del variant
    gc.collect()
    assert all(probe() is None for probe in retired)


def test_question_edits_can_fill_shared_indexes_in_parallel(tmp_path: Path) -> None:
    document = _document()
    document["network"]["nodes"]["rack"] = {"expand": {"vars": [{"x": ["p", "q"]}]}}
    base = n.build_model(document)
    left = base.with_seed("placed", 12)
    right = base.with_vars({"step": 0.02})
    assert left.nodes is right.nodes is base.nodes
    gate = Barrier(8)

    def read(model: n.Model) -> tuple[list[int], int | None, int | Fraction | None]:
        gate.wait(timeout=5)
        rows = [int(row) for row in model.nodes.rows(("rack[q]",))]
        return rows, n.ask(model, "placed").studies[0].seed, n.ask(model, "most").scale_resolution

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(read, (left, right) * 4))
    assert results == [([3], 12, Fraction(1, 100)), ([3], 11, Fraction(1, 50))] * 4

    path = tmp_path / "edited.zip"
    n.save_model(left, path)
    stored = n.load_model(path)
    assert n.write_model(stored) == n.write_model(left)
    assert n.ask(stored.with_seed("placed", 14), "placed").studies[0].seed == 14

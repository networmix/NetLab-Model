"""One step, two model assemblies on the sampled builds."""

from itertools import count
from typing import Any, cast

import numpy as np
import pytest

import netlab_model as n
from netlab_model import _model, _session  # pyright: ignore[reportPrivateUsage]


def test_short_recipes_share_sampling_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("NETLAB_CHECK_EVERY_BUILD", raising=False)
    monkeypatch.setattr(_session, "_builds", count(1))
    calls = 0
    original = _model._load_entries  # pyright: ignore[reportPrivateUsage]

    def record(*args: Any) -> n.Model:
        nonlocal calls
        calls += 1
        return original(*args)

    monkeypatch.setattr(_model, "_load_entries", record)
    for i in range(1, 34):
        if i == 16:
            monkeypatch.setenv("NETLAB_CHECK_EVERY_BUILD", "0")
        with n.build_session():
            n.build_model({})
        assert calls == i + i // 32
    monkeypatch.setenv("NETLAB_CHECK_EVERY_BUILD", "1")
    n.build_model({})
    assert calls == 35
    with n.build_session():
        with n.build_session():
            n.build_model({})
        n.build_model({})
    assert calls == 39


def test_discrepancy_aborts_even_if_job_errors_are_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETLAB_CHECK_EVERY_BUILD", "1")
    first = n.read_document(b"physical: {a: {}}", name="first")
    second = n.read_document(b"\nphysical: {a: {}}", name="second")
    models = iter((n.build_model(first), n.build_model(second)))

    def next_model(*_: Any) -> n.Model:
        return next(models)

    monkeypatch.setattr(_model, "_load_entries", next_model)
    with pytest.raises(_session.BuildMismatch, match="places"), n.build_session():
        try:
            n.build_model({})
        except Exception:
            pytest.fail("the mismatch became a failed row")


def test_refusals_keep_order_and_places(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETLAB_CHECK_EVERY_BUILD", "1")
    doc: dict[str, object] = {"foo": {}, "bar": {}}
    with pytest.raises(n.Refused) as original:
        n.build_model(doc)
    with pytest.raises(n.Refused) as checked, n.build_session():
        n.build_model(doc)
    issues = original.value.refusals
    assert checked.value.refusals == issues and len(issues) == 2
    orders = iter((issues, issues[::-1]))

    def refuse(*_: Any) -> n.Model:
        raise n.Refused(next(orders))

    monkeypatch.setattr(_model, "_load_entries", refuse)
    with pytest.raises(_session.BuildMismatch, match="refusals"), n.build_session():
        n.build_model(doc)


def test_comparison_preserves_types_bytes_and_order() -> None:
    same = _session._same  # pyright: ignore[reportPrivateUsage]
    assert not same({1: True}, {1.0: True})
    assert not same({"a": 1, "b": 2}, {"b": 2, "a": 1})
    assert not same([0], [False])
    assert not same((-0.0,), (0.0,))
    assert not same(np.array([1], dtype="i4"), np.array([1], dtype="u4"))
    assert not same(np.array([0.0]), np.array([-0.0]))
    assert not same(np.array([1]), np.array([[1]]))


def test_compact_sections_keep_types_order_and_document_encoding() -> None:
    from netlab_model._records import CompactSections, DocumentValue, write_compact_model

    sections = CompactSections()
    doc: dict[str, Any] = {"physical": {"α": {"attrs": {"t": "e-2\u2029"}}}, "vars": {"k": -0.0}}
    assert sections.write(doc) == '{"physical":{"α":{"attrs":{"t":"e-2\\u2029"}}},"vars":{"k":-0.0}}'
    first = sections.previous["physical"]
    for value in (0.0, False, 0, 1, 1.0, 1e-12):
        doc["vars"]["k"] = value
        assert sections.write(doc) == write_compact_model(cast(DocumentValue, doc))
        assert sections.previous["physical"] is first
    for extra in ({1: "int"}, {1.0: "float"}, {"x": 1 << 1900}, {"x" * 1025: True}, {}):
        doc["vars"] = extra
        assert sections.write(doc) == write_compact_model(cast(DocumentValue, doc))
    doc["physical"] = {"b": {}, "a": {}}
    sections.write(doc)
    doc["physical"] = {"a": {}, "b": {}}
    assert sections.write(doc) == '{"physical":{"a":{},"b":{}},"vars":{}}'
    assert sections.write(dict(reversed(doc.items()))) == '{"vars":{},"physical":{"a":{},"b":{}}}'
    assert sections.write({}) == "{}"


def test_compact_corruption_is_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    from netlab_model._records import CompactSections

    monkeypatch.setenv("NETLAB_CHECK_EVERY_BUILD", "1")

    def corrupted(*_: Any) -> str:
        return "{}"

    monkeypatch.setattr(CompactSections, "write", corrupted)
    with pytest.raises(_session.BuildMismatch, match="compact JSON"), n.build_session():
        n.build_model({"physical": {"a": {}}})


def test_relation_refusal_does_not_depend_on_temporary_object_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETLAB_CHECK_EVERY_BUILD", "1")
    with n.build_session(), pytest.raises(n.Refused) as refused:
        n.build_model({"physical": {"a": {}, "s": {"ends": ["missing", "a"]}}})
    issue = refused.value.refusals[0]
    assert issue.rule == "name-does-not-resolve"
    assert issue.places[0].key_path == ("physical", "s", "ends", n.Index(0))

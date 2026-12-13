"""Time one fresh-process operation on the counted holding fabric."""

from __future__ import annotations

import argparse
import gc
import json
import resource
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

import netlab_model
from netlab_model import Model, build_model, read_model, write_model


def document(pods: int) -> dict[str, object]:
    return {
        "network": {
            "nodes": {"core": {"count": 4}, "pod": {"count": pods, "nodes": {"agg": {"count": 4}}}},
            "links": {
                "up": {
                    "expand": {"vars": [{"k": list(range(1, (pods) + 1))}]},
                    "ends": ["pod[$k]", "core"],
                    "links": {"w": {"ends": ["pod[$k]/agg[$j]", "core[$j]"], "capacity": 100}},
                }
            },
        }
    }


def verify(model: Model, pods: int) -> None:
    links = model.links
    assert len(links) == 8 * pods
    rows = np.arange(len(links), dtype=np.int64).reshape(pods, 8)
    holders, held = rows[:, :4], rows[:, 4:]
    parent = links.column("held_by").ints
    assert (parent[holders] == -1).all() and np.array_equal(parent[held], holders)
    forwards = links.column("forwards").values
    assert forwards[held].all() and not forwards[holders].any()
    assert (links.column("capacity").ints[held] == 100).all()
    assert (links.column("capacity").state[holders] == 0).all()
    assert (links.effective("capacity").value.state == 1).all()
    core = np.arange(4, dtype=np.int64)
    pod = (4 + 5 * np.arange(pods, dtype=np.int64))[:, None]
    a, b = (links.column(name).targets for name in ("end_a", "end_b"))
    assert (a[holders] == core).all() and (a[held] == core).all()
    assert (b[holders] == pod).all() and (b[held] == pod + 1 + core).all()


def order_document(pods: int) -> dict[str, object]:
    return {
        "network": {
            "nodes": {"core": {}, "pod": {"count": pods}},
            "links": {
                "up": {
                    "expand": {"vars": [{"k": list(range(1, (pods) + 1))}]},
                    "ends": ["pod[$k]", "core"],
                    "links": {"w": {}, "v": {"capacity": 50}},
                },
            },
        },
        "rules": [{"links": "up/w", "set": {"capacity": 50}}],
    }


def verify_order(model: Model, pods: int) -> None:
    links = model.links
    assert len(links) == 3 * pods
    holders, v, w = np.arange(3 * pods, dtype=np.int64).reshape(pods, 3).T
    parent = links.column("held_by").ints
    assert (parent[holders] == -1).all()
    assert np.array_equal(parent[v], holders) and np.array_equal(parent[w], holders)
    capacity = links.effective("capacity")
    assert capacity.value.decode(holders) == [100] * pods
    assert capacity.value.decode(v) == [50] * pods and capacity.value.decode(w) == [50] * pods


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("read", "equal", "write", "order"))
    parser.add_argument("--pods", type=int, default=125_000)
    parser.add_argument("--gc-off", action="store_true")
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    options = parser.parse_args()
    if options.pods < 1:
        parser.error("--pods must be positive")
    source = options.source.resolve()
    assert Path(netlab_model.__file__).resolve() == source / "netlab_model/__init__.py"
    if options.gc_off:
        gc.disable()
    records = order_document(options.pods) if options.operation == "order" else document(options.pods)

    if options.operation in {"read", "order"}:
        start = perf_counter()
        model = build_model(records)
        seconds = perf_counter() - start
    else:
        model = build_model(records)
        if options.operation == "equal":
            other = build_model(document(options.pods))
            start = perf_counter()
            equal = model == other
            seconds = perf_counter() - start
            assert equal
        else:
            start = perf_counter()
            written = write_model(model)
            seconds = perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if options.operation == "order":
        verify_order(model, options.pods)
    else:
        verify(model, options.pods)
    if options.operation == "write":
        with TemporaryDirectory() as directory:
            path = Path(directory) / "holding.yaml"
            path.write_text(written, encoding="utf-8")
            restored = read_model(path)
        verify(restored, options.pods)
        for original, reread in ((model.nodes, restored.nodes), (model.links, restored.links)):
            assert all(a == b for a, b in zip(original.addresses, reread.addresses, strict=True))
    print(
        json.dumps(
            {
                "operation": options.operation,
                "gc": "on" if gc.isenabled() else "off",
                "seconds": seconds,
                "rss_bytes": rss if sys.platform == "darwin" else 1024 * rss,
                "rows": len(model.links),
                "source": str(source),
            }
        )
    )


if __name__ == "__main__":
    main()

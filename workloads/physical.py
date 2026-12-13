"""Verify and time a full records read of the chains and circuits workloads."""

from __future__ import annotations

import argparse
import gc
import json
import resource
import sys
from pathlib import Path
from time import perf_counter
from typing import Literal

import netlab_model as nm

Mode = Literal[
    "one",
    "many",
    "unknown",
    "circuits",
    "refinement",
    "course-many",
    "course-one",
    "course-shared",
    "children",
]


def courses(mode: Mode, n: int) -> dict[str, object]:
    physical: dict[str, object] = {}
    routes = n if mode == "course-many" else 1
    per_route = {"course-many": 4, "course-one": n, "course-shared": 1}[mode]
    width = n if mode == "course-shared" else 3
    for route in range(routes):
        names = [f"p{route}-{i}" for i in range(per_route * width + 1)]
        pieces: list[str] = []
        physical.update((name, {}) for name in names)
        for part in range(per_route):
            course = f"c{route}-{part}"
            segments: list[str] = []
            for i in range(part * width, (part + 1) * width):
                segment = f"s{route}-{i}"
                physical[segment] = {"ends": names[i : i + 2], "length": 1}
                segments.append(segment)
            physical[course] = {"segments": segments}
            pieces.append(course)
        physical[f"path{route}"] = (
            {"count": n, "segments": pieces} if mode == "course-shared" else {"segments": pieces}
        )
    return {"physical": physical}


def document(mode: Mode, n: int) -> dict[str, object]:
    if mode in {"course-many", "course-one", "course-shared"}:
        return courses(mode, n)
    physical: dict[str, object] = {}
    if mode == "children":
        physical.update({"a": {}, "b": {}})
        physical.update((f"j{i}", {}) for i in range(n + 1))
        physical.update((f"s{i}", {"ends": [f"j{i}", f"j{i + 1}"], "length": 1}) for i in range(n))
        physical["first"] = {"ends": ["a", "j0"], "length": 1}
        physical["last"] = {"ends": [f"j{n}", "b"], "length": 1}
        physical["route"] = {
            "ends": ["a", "b"],
            "segments": ["first", *(f"s{i}" for i in range(n)), "last"],
            "physical": {f"port{k}": {"ends": ["/a", "/b"]} for k in range(n)},
        }
        return {
            "physical": physical,
            "network": {"nodes": {"device": {}}},
            "rules": [{"nodes": "device", "set": {"attrs.seen": True}}],
        }
    if mode == "unknown":
        physical.update((f"place{i}", {}) for i in range(n + 1))
        physical.update((f"duct[{i}]", {"ends": [f"place{i - 1}", f"place{i}"]}) for i in range(1, n + 1))
        physical["duct"] = {"count": n}
        physical["path"] = {"segments": [f"duct[{i}]" for i in range(1, n + 1)]}
        return {"physical": physical}
    if mode == "refinement":
        return {
            "physical": {
                "west": {"physical": {"p": {"count": n}}},
                "east": {"physical": {"q": {"count": n}}},
                "duct": {
                    "ends": ["west", "east"],
                    "physical": {
                        "rail": {
                            "expand": {"vars": [{"k": list(range(1, (n) + 1))}]},
                            "ends": ["/west/p[$k]", "/east/q[$k]"],
                            "length": 8,
                        },
                    },
                },
            },
            "network": {
                "nodes": {
                    "a": {"expand": {"vars": [{"k": list(range(1, (n) + 1))}]}, "location": "west/p[$k]"},
                    "b": {"expand": {"vars": [{"k": list(range(1, (n) + 1))}]}, "location": "east/q[$k]"},
                },
                "links": {
                    "wire": {
                        "expand": {"vars": [{"k": list(range(1, (n) + 1))}]},
                        "ends": ["a[$k]", "b[$k]"],
                        "via": "duct/rail[$k]",
                        "capacity": 10,
                    }
                },
            },
        }
    if mode == "circuits":
        return {
            "physical": {"r1": {}, "r2": {}, "f": {"count": 4, "ends": ["r1", "r2"], "length": 5}},
            "network": {
                "nodes": {
                    "a": {"count": n, "location": "r1"},
                    "b": {"count": n, "location": "r2"},
                },
                "links": {
                    "l": {
                        "ends": ["a[$k]", "b[$k]"],
                        "capacity": 40,
                        "via": {f"f[{i}]": 1 for i in range(1, 5)},
                    },
                },
            },
        }
    paths, width = (1, n) if mode == "one" else (n, 10)
    for path in range(paths):
        prefix = "" if mode == "one" else f"{path}-"
        names = [f"p{prefix}{i}" for i in range(width + 1)]
        segments = [f"s{prefix}{i}" for i in range(1, width + 1)]
        physical.update((name, {}) for name in names)
        for i, segment in enumerate(segments, 1):
            physical[segment] = {
                "ends": names[i - 1 : i + 1],
                "length": i % 7 + 1 if mode == "one" else i,
            }
        physical["path" if mode == "one" else f"path{path}"] = {
            "ends": [names[0], names[-1]],
            "segments": segments,
        }
    return {"physical": physical}


def verify(model: nm.Model, mode: Mode, n: int) -> None:
    if mode in {"course-many", "course-one", "course-shared"}:
        names = (
            [f"path0[{i}]" for i in range(1, n + 1)]
            if mode == "course-shared"
            else [f"path{i}" for i in range(n if mode == "course-many" else 1)]
        )
        rows = model.physical.rows(names)
        lengths = model.physical.effective("length")
        distance = {"course-many": 12, "course-one": 3 * n, "course-shared": n}[mode]
        assert lengths.value.decode(rows) == [distance] * len(names)
        assert model.physical.effective("ends").value.decode(rows) == [
            (f"p{i if mode == 'course-many' else 0}-0", f"p{i if mode == 'course-many' else 0}-{distance}")
            for i in range(len(names))
        ]
        if mode == "course-shared":
            places = lengths.places
            assert (places.places[rows] == places.places[rows[0]]).all()
            assert len(places.targets_at(int(rows[0]))) == n
    elif mode == "children":
        ports = model.physical.rows(f"route/port{k}" for k in range(n))
        assert model.physical.effective("ends").value.decode(ports) == [("a", "b")] * n
        assert model.physical.effective("length").value.decode(model.physical.rows(["route"])) == [n + 2]
        assert model.nodes.column("attrs.seen").decode(model.nodes.rows(["device"])) == [True]
    elif mode == "refinement":
        links = model.links
        assert len(links) == n
        routes = links.relation("runs_over")
        assert routes.offsets.tolist() == list(range(n + 1))
        assert model.physical.address(routes.targets) == [f"duct/rail[{i}]" for i in range(1, n + 1)]
        assert model.physical.effective("length").value.decode(routes.targets) == [8] * n
    elif mode == "circuits":
        links = model.links
        assert len(links) == n
        assert links.effective("capacity").value.decode(range(n)) == [40] * n
        routes = links.relation("runs_over")
        carriers = model.physical.rows(f"f[{i}]" for i in range(1, 5)).tolist()
        assert routes.offsets.tolist() == list(range(0, 4 * (n + 1), 4))
        assert routes.targets.tolist() == carriers * n
        assert model.physical.effective("length").value.decode(carriers) == [5] * 4
    elif mode == "unknown":
        (row,) = model.physical.rows(["path"]).tolist()
        assert model.physical.effective("ends").value.decode([row]) == [("place0", f"place{n}")]
        assert model.physical.effective("length").value.decode([row]) == [nm.Absent()]
        segments = model.physical.relation("segments").targets_at(row)
        assert model.physical.address(segments) == [f"duct[{i}]" for i in range(1, n + 1)]
    elif mode == "one":
        row = model.physical.rows(["path"])
        assert model.physical.effective("length").value.decode(row) == [
            sum(i % 7 + 1 for i in range(1, n + 1))
        ]
        assert model.physical.effective("ends").value.decode(row) == [("p0", f"p{n}")]
    else:
        rows = model.physical.rows(f"path{i}" for i in range(n))
        assert model.physical.effective("length").value.decode(rows) == [55] * n
        assert model.physical.effective("ends").value.decode(rows) == [
            (f"p{i}-0", f"p{i}-10") for i in range(n)
        ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=(
            "one",
            "many",
            "unknown",
            "circuits",
            "refinement",
            "course-many",
            "course-one",
            "course-shared",
            "children",
        ),
    )
    parser.add_argument("n", type=int)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    parser.add_argument("--gc-off", action="store_true")
    options = parser.parse_args()
    if options.n < 1:
        parser.error("n must be positive")
    source = options.source.resolve()
    assert Path(nm.__file__).resolve() == source / "netlab_model/__init__.py"
    records = document(options.mode, options.n)
    if options.gc_off:
        gc.disable()
    start = perf_counter()
    model = nm.build_model(records)
    elapsed = perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    verify(model, options.mode, options.n)
    print(
        json.dumps(
            {
                "mode": options.mode,
                "n": options.n,
                "seconds": elapsed,
                "gc": "off" if options.gc_off else "on",
                "rss_bytes": rss if sys.platform == "darwin" else 1024 * rss,
                "source": str(source),
            }
        )
    )


if __name__ == "__main__":
    main()

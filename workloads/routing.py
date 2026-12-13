"""Time decoding the routing pairs and walking the routers of a fabric."""

import argparse
import json
import resource
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

from domains import document
from generate import SIZES

import netlab_model
from netlab_model import Absent, build_model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pods", type=int)
    parser.add_argument("--meetings", action="store_true")
    args = parser.parse_args()
    assert (
        Path(netlab_model.__file__).resolve()
        == Path(__file__).resolve().parents[1] / "src/netlab_model/__init__.py"
    )
    size = {**SIZES["large"], "pods": args.pods}
    records = document(size, domains=True)
    start = perf_counter()
    model = build_model(records)
    read_seconds = perf_counter() - start
    start = perf_counter()
    rows = range(len(model.links))
    a, b, reason = (model.links.column(name).decode(rows) for name in ("pair_a", "pair_b", "pair_reason"))
    routers = model.domains.relation("routers")
    router_count = sum(len(routers.targets_at(row)) for row in range(len(model.domains)))
    counts = Counter(reason)
    paired = sum(isinstance(left, str) and isinstance(right, str) for left, right in zip(a, b, strict=True))
    pairs_seconds = perf_counter() - start
    meeting_seconds = None
    if args.meetings:
        start = perf_counter()
        meets, exchanges = (model.domains.relation(name) for name in ("meets", "exchanges"))
        meeting_count = sum(len(meets.targets_at(row)) for row in range(len(model.domains)))
        meeting_seconds = perf_counter() - start
        assert not meeting_count and not len(exchanges.targets)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    pods, racks, aggs, spines, copies = (size[key] for key in ("pods", "racks", "aggs", "spines", "copies"))
    backbone, per_pod = pods * aggs * spines, racks * aggs * copies
    assert paired == pods * per_pod
    assert counts == {"member-link": pods * per_pod, "unresolved-end": backbone}
    assert router_count == pods * (racks + aggs)
    assert a[:backbone] == b[:backbone] == [Absent()] * backbone
    for pod in range(pods):
        start = backbone + pod * per_pod
        expected = [f"pod[{pod + 1}]"] * per_pod
        assert a[start : start + per_pod] == b[start : start + per_pod] == expected
        router_row = pod * (racks + 1)
        expected_routers = [
            f"fab/pod[{pod + 1}]/{kind}[{index}]"
            for kind, count in (("agg", aggs), ("rack", racks))
            for index in range(1, count + 1)
        ]
        assert model.nodes.address(routers.targets_at(router_row)) == expected_routers
    print(
        json.dumps(
            {
                "pods": pods,
                "read_s": read_seconds,
                "pairs_s": pairs_seconds,
                **({"meetings_s": meeting_seconds} if args.meetings else {}),
                "paired": paired,
                "routers": router_count,
                "peak_bytes": peak if sys.platform == "darwin" else peak * 1024,
            }
        )
    )


if __name__ == "__main__":
    main()

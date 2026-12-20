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
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    pods, racks, aggs, spines, copies = (size[key] for key in ("pods", "racks", "aggs", "spines", "copies"))
    uplinks, per_pod = aggs * spines, racks * aggs * copies
    backbone = pods * uplinks
    assert paired == pods * per_pod
    assert counts == {"member-link": pods * per_pod, "unresolved-end": backbone}
    assert router_count == pods * (racks + aggs)
    # Each backbone wire leaves a pod for a spine outside every routing domain.
    assert b[:backbone] == [Absent()] * backbone
    assert reason[:backbone] == ["unresolved-end"] * backbone
    for pod in range(pods):
        domain = f"pod[{pod + 1}]"
        assert a[pod * uplinks : (pod + 1) * uplinks] == [domain] * uplinks
        start = backbone + pod * per_pod
        assert a[start : start + per_pod] == b[start : start + per_pod] == [domain] * per_pod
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
                "paired": paired,
                "routers": router_count,
                "peak_bytes": peak if sys.platform == "darwin" else peak * 1024,
            }
        )
    )


if __name__ == "__main__":
    main()

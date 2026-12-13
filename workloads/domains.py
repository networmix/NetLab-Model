"""Time a fabric read with or without domains and verify their containment."""

from __future__ import annotations

import argparse
import json
import resource
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import yaml
from generate import SIZES, write_blocks

import netlab_model
from netlab_model import Model, build_model


def document(size: dict[str, int], *, domains: bool) -> dict[str, object]:
    with TemporaryDirectory() as directory:
        fabric = Path(directory) / "fabric.yaml"
        write_blocks(fabric, size)
        network = yaml.safe_load(fabric.read_bytes())["network"]
    rule = yaml.safe_load(Path(__file__).with_name("rule.yaml").read_bytes())
    model = {"network": network, **rule}
    if domains:
        model["domains"] = {
            "pod": {"count": size["pods"], "nodes": "fab/pod[$k]", "transit": False},
            "pod[$p]": {
                "domains": {"rack": {"count": size["racks"], "nodes": "fab/pod[$p]/rack[$r]", "failure": {}}}
            },
        }
    return model


def verify(model: Model, size: dict[str, int], *, domains: bool) -> None:
    pods, racks, aggs, spines, copies = (size[key] for key in ("pods", "racks", "aggs", "spines", "copies"))
    up_per_pod = racks * aggs * copies
    backbone = pods * aggs * spines
    assert len(model.links) == backbone + pods * up_per_pod
    if not domains:
        assert not len(model.domains)
        return
    assert len(model.domains) == pods * (1 + racks)
    nodes, links, physical, held = (
        model.domains.relation(f"contains_{kind}") for kind in ("nodes", "links", "physical", "domains")
    )
    assert not len(physical.targets)
    assert not physical.state.any()
    for pod in range(pods):
        owner = pod * (1 + racks)
        node = 1 + pod * (1 + aggs + racks)
        wire = backbone + pod * up_per_pod
        np.testing.assert_array_equal(nodes.targets_at(owner), np.arange(node, node + 1 + aggs + racks))
        np.testing.assert_array_equal(links.targets_at(owner), np.arange(wire, wire + up_per_pod))
        np.testing.assert_array_equal(held.targets_at(owner), np.arange(owner + 1, owner + racks + 1))
        for j in range(racks):
            rack = owner + 1 + j
            assert nodes.targets_at(rack).tolist() == [node + 1 + aggs + j]
            assert not len(links.targets_at(rack)) and not len(held.targets_at(rack))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shape", choices=("plain", "domains"))
    parser.add_argument("pods", type=int)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    args = parser.parse_args()
    assert Path(netlab_model.__file__).resolve() == args.source.resolve() / "netlab_model/__init__.py"
    size = {**SIZES["large"], "pods": args.pods}
    has_domains = args.shape == "domains"
    records = document(size, domains=has_domains)
    start = perf_counter()
    model = build_model(records)
    elapsed = perf_counter() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    verify(model, size, domains=has_domains)
    print(
        json.dumps(
            {
                "shape": args.shape,
                "pods": args.pods,
                "read_s": elapsed,
                "peak_bytes": peak if sys.platform == "darwin" else peak * 1024,
            }
        )
    )


if __name__ == "__main__":
    main()

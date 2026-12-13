"""Write the two YAML spellings of the fabric."""

import argparse
import json
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parent
SIZES = json.loads((ROOT / "sizes.json").read_text())
WIDTHS = (2, 8, 32, 128)


def pod_domains(pods: int, racks: int) -> dict[str, object]:
    """Give each pod a routing domain containing one failure domain per rack."""
    return {
        "pod": {"count": pods, "transit": False},
        "pod[$p]": {
            "nodes": "fab/pod[$p]",
            "domains": {
                "rack": {"count": racks, "failure": {}},
                "rack[$r]": {"nodes": "fab/pod[$p]/rack[$r]"},
            },
        },
    }


def write_blocks(path: Path, size: dict[str, int]) -> None:
    p, r, a, s, c = (size[key] for key in ("pods", "racks", "aggs", "spines", "copies"))
    with path.open("w") as out:
        out.write("network:\n  nodes:\n    fab:\n      nodes:\n")
        out.write(f"        spine: {{count: {s}}}\n")
        out.write(f"        pod:\n          count: {p}\n")
        out.write(f"          nodes: {{rack: {{count: {r}}}, agg: {{count: {a}}}}}\n")
        out.write("          links:\n")
        out.write(
            f"            up: {{count: {c}, ends: [rack, agg], capacity: 100, attrs: {{kind: edge}}}}\n"
        )
        out.write("      links:\n")
        write_tail(out, p)


def write_tail(out: TextIO, pods: int) -> None:
    out.write("        fabric: {ends: [pod/agg, spine], capacity: 400}\n")
    out.write(
        "demands:\n  cross: {source: 'fab/pod[1]/rack[1]', "
        f"destination: 'fab/pod[{pods}]/agg[1]', rate: 1}}\n"
    )
    out.write("questions:\n  fit: {type: placement, demands: cross}\n")


def write_fragmented(path: Path, size: dict[str, int]) -> None:
    p, r, a, s, c = (size[key] for key in ("pods", "racks", "aggs", "spines", "copies"))
    with path.open("w") as out:
        out.write("network:\n  nodes:\n    fab:\n      nodes:\n")
        out.write(f"        spine: {{count: {s}}}\n")
        out.write(f"        pod: {{count: {p}, nodes: {{rack: {{count: {r}}}, agg: {{count: {a}}}}}}}\n")
        out.write("      links:\n")
        for pod in range(1, p + 1):
            for rack in range(1, r + 1):
                out.write(
                    f"        up-{pod}-{rack}: {{count: {c}, ends: "
                    f"['pod[{pod}]/rack[{rack}]', 'pod[{pod}]/agg'], "
                    "capacity: 100, attrs: {kind: edge}}\n"
                )
        write_tail(out, p)


def write_chain(path: Path, steps: int) -> None:
    with path.open("w") as out:
        out.write("network:\n  nodes:\n    a: {}\n    b: {}\n")
        for step in range(1, steps + 1):
            out.write(
                f"    n-{step}: {{expand: {{vars: [{{tag: {{links: w-{step - 1}, "
                "group_by: attrs.stage}}]}}\n"
            )
        out.write("  links:\n    w-0: {ends: [a, b], capacity: 1}\n")
        for step in range(1, steps + 1):
            out.write(
                f"    w-{step}: {{ends: [a, {{nodes: n-{step}, match: {{forwards: true}}}}], capacity: 1}}\n"
            )
        out.write("rules:\n")
        for step in range(steps):
            out.write(f"  - {{links: w-{step}, set: {{attrs.stage: stage-{step}, metric: 7}}}}\n")


def write_wide(path: Path, width: int, *, per_pod: bool) -> None:
    lines = ["network:", "  links:"]
    for pod in range(1, width + 1):
        site = f"fab/pod[{pod}]"
        tagged = f"{{nodes: '{site}/agg', match: {{attrs.role: ingress}}}}"
        lines.append(f"    wide-{pod}: {{ends: ['{site}/rack[1]', {tagged}], capacity: 1}}")
    lines.append("rules:")
    indices = (str(pod) for pod in range(1, width + 1)) if per_pod else (f"1..{width}",)
    for index in indices:
        lines.append(f"  - {{nodes: 'fab/pod[{index}]/agg', set: {{attrs.role: ingress}}}}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    for name, size in SIZES.items():
        write_blocks(args.directory / f"{name}-blocks.yaml", size)
        write_fragmented(args.directory / f"{name}-records.yaml", size)
    for steps in (1, 10, 40, 160):
        write_chain(args.directory / f"chain-{steps}.yaml", steps)
    for width in WIDTHS:
        for form in ("one", "per-pod"):
            write_wide(args.directory / f"wide-{width}-{form}.yaml", width, per_pod=form == "per-pod")


if __name__ == "__main__":
    main()
